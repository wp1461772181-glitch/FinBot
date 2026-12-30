import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { composerKeyAction } from "../src/composer-keys.mjs";
import {
  EXCERPT_LIMIT, QUOTE_LIMIT, TEXT_LIMIT, accentFor, addQuote, buildSend, cleanExcerpt, clampRounds, composedLength, createDraftStore, createRequestIds,
  formatClock, hostOf, nearBottom, parseMentions, quoteBlock, quoteIds, removeQuote, resolveTargets, runSummary, safeHref, sendSignature, unseenCount,
} from "../src/app/teams/team-chat-model.mjs";

const A = "11111111-1111-4111-8111-111111111111", B = "22222222-2222-4222-8222-222222222222", C = "33333333-3333-4333-8333-333333333333";
const members = [{ id: A, name: "宏观" }, { id: B, name: "宏观老王" }, { id: C, name: "Quant" }];

test("links open only as http(s) without credentials", () => {
  assert.equal(safeHref("https://example.com/a?b=1"), "https://example.com/a?b=1");
  assert.equal(safeHref(" http://example.com "), "http://example.com/");
  for (const bad of ["javascript:alert(1)", "data:text/html,x", "file:///etc/hosts", "//example.com", "example.com", "", null, undefined, "https://user:pw@example.com/"]) assert.equal(safeHref(bad), "", String(bad));
  assert.equal(hostOf("https://www.example.com/x"), "example.com");
  assert.equal(hostOf("javascript:alert(1)"), "");
});

test("@names resolve to bot ids, longest name first, in order of appearance", () => {
  assert.deepEqual(parseMentions("@宏观老王 看看，再 @Quant 补充", members), { ids: [B, C], all: false });
  assert.deepEqual(parseMentions("@宏观 先说", members), { ids: [A], all: false });
  assert.deepEqual(parseMentions("@quant 和 @Quant", members).ids, [C]);
});

test("an @ inside a word or an e-mail, an unknown name, or a longer latin word is not a mention", () => {
  assert.deepEqual(parseMentions("写信给 a@宏观.com", members), { ids: [], all: false });
  assert.deepEqual(parseMentions("@没有这个人", members), { ids: [], all: false });
  assert.deepEqual(parseMentions("@Quantum 怎么看", members), { ids: [], all: false });
  assert.deepEqual(parseMentions("没有点名", members), { ids: [], all: false });
});

test("@所有人 means every member; chips add to typed names; unknown chips are dropped; order is the room's", () => {
  assert.deepEqual(resolveTargets({ text: "@所有人 都说说", chips: [], members }), [A, B, C]);
  assert.deepEqual(resolveTargets({ text: "@all", chips: [], members }), [A, B, C]);
  assert.deepEqual(resolveTargets({ text: "@Quant 你呢", chips: [A, "not-a-member"], members }), [A, C]);
  assert.deepEqual(resolveTargets({ text: "大家看看", chips: [], members }), []);
});

test("quotes: a whole message once, a selection once per text, at most ten messages", () => {
  let quotes = [];
  let r = addQuote(quotes, { message_id: A, author: "宏观", excerpt: "" });
  assert.equal(r.added, true); quotes = r.quotes;
  assert.equal(addQuote(quotes, { message_id: A, author: "宏观", excerpt: "" }).added, false);
  r = addQuote(quotes, { message_id: A, author: "宏观", excerpt: "毛利率回升" });
  assert.equal(r.added, true); quotes = r.quotes;
  assert.equal(addQuote(quotes, { message_id: A, author: "宏观", excerpt: "毛利率回升" }).added, false);
  assert.deepEqual(quoteIds(quotes), [A]);
  assert.equal(addQuote(quotes, { message_id: "", author: "", excerpt: "x" }).added, false);
  let many = [];
  for (let i = 0; i < QUOTE_LIMIT; i += 1) many = addQuote(many, { message_id: `m${i}`, author: "x", excerpt: "" }).quotes;
  assert.equal(many.length, QUOTE_LIMIT);
  const over = addQuote(many, { message_id: "m-new", author: "x", excerpt: "" });
  assert.deepEqual([over.added, over.full, over.quotes.length], [false, true, QUOTE_LIMIT]);
  // another selection from an already quoted message is still allowed at the limit; ids stay unique
  const again = addQuote(many, { message_id: "m0", author: "x", excerpt: "另一段" });
  assert.equal(again.added, true);
  assert.equal(quoteIds(again.quotes).length, QUOTE_LIMIT);
  assert.deepEqual(removeQuote(quotes, 0).map(q => q.excerpt), ["毛利率回升"]);
});

test("a selected excerpt is cleaned and capped", () => {
  assert.equal(cleanExcerpt("  a  \r\n\r\n\r\n\r\nb \n"), "a\n\nb");
  const long = cleanExcerpt("字".repeat(EXCERPT_LIMIT + 50));
  assert.equal(long.length, EXCERPT_LIMIT + 1);
  assert.ok(long.endsWith("…"));
});

test("excerpts go into the text as Markdown quotes; whole-message quotes only into quote_ids", () => {
  const quotes = [{ message_id: A, author: "宏观", excerpt: "第一行\n第二行" }, { message_id: B, author: "老王", excerpt: "" }];
  assert.equal(quoteBlock(quotes), "> **宏观**\n> 第一行\n> 第二行\n\n");
  const built = buildSend({ text: "  请回应  ", quotes, chips: [], members, mode: "debate", rounds: 3, requestId: "r1" });
  assert.equal(built.ok, true);
  assert.deepEqual(built.payload, { text: "> **宏观**\n> 第一行\n> 第二行\n\n请回应", mentions: [], quote_ids: [A, B], mode: "debate", rounds: 3, request_id: "r1" });
});

test("@names inside a quoted excerpt are not read as mentions; the typed ones are", () => {
  const quotes = [{ message_id: A, author: "宏观", excerpt: "@Quant 说得不对" }];
  const built = buildSend({ text: "同意，@宏观老王 呢？", quotes, chips: [], members, mode: "host", rounds: 2, requestId: "r" });
  assert.deepEqual(built.payload.mentions, [B]);
});

test("a send is refused when empty, too long (counting excerpts), or malformed", () => {
  const base = { quotes: [], chips: [], members, mode: "host", rounds: 2, requestId: "r" };
  assert.deepEqual(buildSend({ ...base, text: "   " }), { ok: false, reason: "empty" });
  assert.deepEqual(buildSend({ ...base, text: "x".repeat(TEXT_LIMIT + 1) }), { ok: false, reason: "too_long" });
  assert.equal(buildSend({ ...base, text: "x".repeat(TEXT_LIMIT) }).ok, true);
  const quotes = [{ message_id: A, author: "a", excerpt: "y".repeat(100) }];
  assert.equal(buildSend({ ...base, quotes, text: "x".repeat(TEXT_LIMIT - 50) }).reason, "too_long");
  assert.ok(composedLength("x", quotes) > 100);
  assert.equal(buildSend({ ...base, text: "ok", mode: "nope" }).reason, "bad_mode");
  assert.equal(buildSend({ ...base, text: "ok", requestId: "" }).reason, "no_request");
});

test("rounds stay within 1..3", () => {
  assert.deepEqual([0, 1, 2, 3, 9, -4, 2.7].map(n => clampRounds(n)), [1, 1, 2, 3, 3, 1, 2]);
  assert.equal(clampRounds(Number.NaN, 2), 2);
  assert.equal(buildSend({ text: "x", members, mode: "host", rounds: 8, requestId: "r" }).payload.rounds, 3);
});

test("the request id is kept while the content is the same, and new once it changes or the send settles", () => {
  let n = 0;
  const ids = createRequestIds(() => `id-${++n}`);
  const send = text => sendSignature("room", { text, mentions: [], quote_ids: [], mode: "host", rounds: 2 });
  const first = ids.idFor(send("你好"));
  assert.equal(ids.idFor(send("你好")), first, "a retry after a failure is the same request");
  assert.notEqual(ids.idFor(send("你好吗")), first, "edited content is a new request");
  const third = ids.idFor(send("你好吗"));
  ids.settled();
  assert.notEqual(ids.idFor(send("你好吗")), third, "after success the same words are a new message");
  assert.notEqual(sendSignature("a", { text: "x", mentions: [], quote_ids: [], mode: "host", rounds: 2 }), sendSignature("b", { text: "x", mentions: [], quote_ids: [], mode: "host", rounds: 2 }));
});

test("an unsent draft is kept per room and dropped once empty", () => {
  const store = createDraftStore();
  assert.deepEqual(store.read("a"), { text: "", quotes: [], chips: [], mode: null, rounds: null });
  store.write("a", { text: "半句话", quotes: [], chips: [B], mode: "review", rounds: null });
  store.write("b", { text: "另一间", quotes: [], chips: [], mode: null, rounds: null });
  assert.equal(store.read("a").text, "半句话");
  assert.equal(store.read("a").mode, "review");
  assert.equal(store.read("b").text, "另一间");
  store.write("a", { text: "", quotes: [], chips: [], mode: null, rounds: null });
  assert.equal(store.read("a").text, "");
  store.clear("b");
  assert.equal(store.read("b").text, "");
});

test("the reader is carried down only while at the end; new lines are counted otherwise", () => {
  assert.equal(nearBottom({ scrollHeight: 1000, scrollTop: 500, clientHeight: 500 }), true);
  assert.equal(nearBottom({ scrollHeight: 1000, scrollTop: 420, clientHeight: 500 }), true);
  assert.equal(nearBottom({ scrollHeight: 1000, scrollTop: 100, clientHeight: 500 }), false);
  const messages = [{ id: "1" }, { id: "2" }, { id: "3" }, { id: "4" }];
  assert.equal(unseenCount(messages, "2"), 2);
  assert.equal(unseenCount(messages, "4"), 0);
  assert.equal(unseenCount(messages, null), 4);
  assert.equal(unseenCount(messages, "gone"), 4);
  assert.equal(unseenCount([], "1"), 0);
});

test("run summary: active while queued, running or paused; counts finished jobs", () => {
  assert.equal(runSummary(null).active, false);
  const run = status => ({ status, round: 1, rounds: 2, tasks: [{ status: "complete" }, { status: "running" }, { status: "complete" }] });
  for (const status of ["queued", "running", "paused"]) assert.equal(runSummary(run(status)).active, true, status);
  for (const status of ["stopped", "complete", "partial", "failed"]) assert.equal(runSummary(run(status)).active, false, status);
  assert.deepEqual(runSummary(run("running")), { active: true, status: "running", round: 1, rounds: 2, done: 2, total: 3 });
});

test("clock: time only today, date and time for another day, empty for a bad value", () => {
  const now = new Date(2026, 11, 30, 15, 0);
  assert.equal(formatClock(new Date(2026, 11, 30, 9, 5).toISOString(), now), "09:05");
  assert.equal(formatClock(new Date(2026, 11, 29, 23, 40).toISOString(), now), "12月29日 23:40");
  assert.equal(formatClock("nonsense", now), "");
});

test("each member keeps one accent by position; a stranger gets the neutral line colour", () => {
  assert.notEqual(accentFor(members, A), accentFor(members, B));
  assert.equal(accentFor(members, A), accentFor(members, A));
  assert.equal(accentFor(members, null), "var(--line-strong)");
});

test("Enter sends, Shift+Enter and an IME confirmation do not", () => {
  const key = (extra) => composerKeyAction({ key: "Enter", shiftKey: false, isComposing: false, keyCode: 13, ...extra }, { composing: false, menuCount: 0 });
  assert.equal(key({}), "send");
  assert.equal(key({ shiftKey: true }), "none");
  assert.equal(key({ isComposing: true }), "none");
  assert.equal(key({ keyCode: 229 }), "none");
  assert.equal(composerKeyAction({ key: "Enter", shiftKey: false, isComposing: false, keyCode: 13 }, { composing: true, menuCount: 0 }), "none");
});

test("TeamChat never sends from a selection: only the form submit and Enter reach onSend", () => {
  const source = readFileSync(new URL("../src/app/teams/TeamChat.tsx", import.meta.url), "utf8");
  assert.equal((source.match(/onSend\(/g) ?? []).length, 1, "one call site");
  assert.match(source, /data-testid="team-quote-selection"[\s\S]{0,400}actions\.current\.quote\(/);
  assert.doesNotMatch(source, /selectionchange[\s\S]{0,300}submit\(/);
  assert.match(source, /maxLength=\{TEXT_LIMIT\}/);
});

test("a pinned note holds up to 3000 characters and a longer message ends in the explicit pointer, still within 3000", async () => {
  const { NOTE_LIMIT, pinText } = await import("../src/app/teams/team-chat-model.mjs");
  const tail = "…（已截断，完整内容见原消息）";
  assert.equal(NOTE_LIMIT, 3000);
  assert.equal(pinText("a".repeat(2500), tail), "a".repeat(2500));
  assert.equal(pinText(` ${"a".repeat(3000)} `, tail), "a".repeat(3000));
  const cut = pinText("b".repeat(3500), tail);
  assert.equal(cut.length, 3000);
  assert.ok(cut.endsWith(tail));
  assert.equal(pinText("😀".repeat(2000), tail).includes("\ud83d…"), false);
});

test("only free, review and debate take rounds; host and parallel send 1", async () => {
  const { modeUsesRounds, sendSettings } = await import("../src/app/teams/team-chat-model.mjs");
  for (const mode of ["free", "review", "debate"]) { assert.equal(modeUsesRounds(mode), true); assert.deepEqual(sendSettings({ mode, rounds: 3, run: null, active: false }), { mode, rounds: 3 }); }
  for (const mode of ["host", "parallel"]) { assert.equal(modeUsesRounds(mode), false); assert.deepEqual(sendSettings({ mode, rounds: 2, run: null, active: false }), { mode, rounds: 1 }); }
  const built = buildSend({ text: "你好", members, requestId: "r", ...sendSettings({ mode: "host", rounds: 2, run: null, active: false }) });
  assert.equal(built.payload.rounds, 1);
});

test("an interjection keeps the active run's own mode and rounds", async () => {
  const { sendSettings } = await import("../src/app/teams/team-chat-model.mjs");
  const run = { mode: "debate", rounds: 3 };
  assert.deepEqual(sendSettings({ mode: "host", rounds: 1, run, active: true }), { mode: "debate", rounds: 3 });
  assert.deepEqual(sendSettings({ mode: "host", rounds: 1, run, active: false }), { mode: "host", rounds: 1 });
});

test("the group-only model name is read when set and ignored otherwise", async () => {
  const { groupModelName } = await import("../src/app/teams/team-chat-model.mjs");
  assert.equal(groupModelName({ model_name: " gpt-x " }), "gpt-x");
  assert.equal(groupModelName({ model: "" }), "");
  assert.equal(groupModelName(null), "");
});

test("TeamChat hides the rounds selector outside free/review/debate, locks mode and rounds during a run, and shows topic and model", () => {
  const source = readFileSync(new URL("../src/app/teams/TeamChat.tsx", import.meta.url), "utf8");
  assert.match(source, /showRounds && <Select[^>]*disabled=\{run\.active\}/);
  assert.match(source, /<Select value=\{shownMode\} disabled=\{run\.active\}/);
  assert.match(source, /data-testid="team-chat-topic"/);
  assert.match(source, /data-testid="team-model"/);
  assert.match(source, /pinText\(m\.text/);
  assert.doesNotMatch(source, /slice\(0, 2000\)/);
});
