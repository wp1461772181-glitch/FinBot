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

// ---- Phase 5.5: chat is the default mode; task modes are a one-shot choice

test("chat is a valid mode and carries 1 round; the room's saved mode is never what a send uses", async () => {
  const { CHAT_MODE, EXPLICIT_MODES, pickedMode, sendSettings, modeUsesRounds } = await import("../src/app/teams/team-chat-model.mjs");
  assert.equal(CHAT_MODE, "chat");
  assert.deepEqual(EXPLICIT_MODES, ["host", "parallel", "debate", "review", "free"]);
  assert.equal(modeUsesRounds("chat"), false);
  assert.deepEqual(sendSettings({ mode: null, rounds: 3, run: null, active: false }), { mode: "chat", rounds: 1 });
  assert.deepEqual(sendSettings({ mode: undefined, rounds: 3, run: { mode: "debate", rounds: 3 }, active: false }), { mode: "chat", rounds: 1 }, "an old run's mode does not leak into the next line");
  assert.deepEqual(sendSettings({ mode: "chat", rounds: 2, run: null, active: false }), { mode: "chat", rounds: 1 });
  assert.deepEqual(sendSettings({ mode: "debate", rounds: 3, run: null, active: false }), { mode: "debate", rounds: 3 });
  assert.equal(pickedMode("chat"), null);
  assert.equal(pickedMode(null), null);
  assert.equal(pickedMode("nope"), null);
  assert.equal(pickedMode("review"), "review");
  const built = buildSend({ text: "大家怎么看", members, requestId: "r", ...sendSettings({ mode: null, rounds: 2, run: null, active: false }) });
  assert.deepEqual([built.ok, built.payload.mode, built.payload.rounds], [true, "chat", 1]);
});

test("an interjection into a running chat stays chat; into a running task mode keeps that mode", async () => {
  const { sendSettings } = await import("../src/app/teams/team-chat-model.mjs");
  assert.deepEqual(sendSettings({ mode: "debate", rounds: 3, run: { mode: "chat", rounds: 1 }, active: true }), { mode: "chat", rounds: 1 });
  assert.deepEqual(sendSettings({ mode: null, rounds: 1, run: { mode: "review", rounds: 2 }, active: true }), { mode: "review", rounds: 2 });
  assert.deepEqual(sendSettings({ mode: null, rounds: 1, run: { mode: "host", rounds: 2 }, active: true }), { mode: "host", rounds: 1 });
});

test("a draft's one-shot mode is gone once the draft is cleared (reset after send)", () => {
  const store = createDraftStore();
  store.write("a", { text: "x", quotes: [], chips: [], mode: "debate", rounds: 3 });
  assert.equal(store.read("a").mode, "debate");
  store.clear("a");
  assert.deepEqual(store.read("a"), { text: "", quotes: [], chips: [], mode: null, rounds: null });
});

test("reply quotes the whole message and aims at its member author, keeping chips already set", async () => {
  const { replyTo } = await import("../src/app/teams/team-chat-model.mjs");
  const msg = { id: "m1", author: "Quant", bot_id: C };
  const first = replyTo({ quotes: [], chips: [A] }, msg, members);
  assert.deepEqual(first.chips, [A, C]);
  assert.deepEqual(first.quotes, [{ message_id: "m1", author: "Quant", excerpt: "" }]);
  assert.equal(first.full, false);
  const again = replyTo(first, msg, members);
  assert.deepEqual(again.chips, [A, C], "no repeat");
  assert.equal(again.quotes.length, 1);
  // the quote reaches the wire as quote_ids and the aim as mentions
  const built = buildSend({ text: "同意", quotes: first.quotes, chips: first.chips, members, mode: "chat", rounds: 1, requestId: "r" });
  assert.deepEqual([built.payload.quote_ids, built.payload.mentions, built.payload.text], [["m1"], [A, C], "同意"]);
  // the owner's line, or a removed member's, only adds the quote
  assert.deepEqual(replyTo({ quotes: [], chips: [] }, { id: "u1", author: "我", bot_id: null }, members).chips, []);
  assert.deepEqual(replyTo({ quotes: [], chips: [] }, { id: "g1", author: "已移除", bot_id: "gone" }, members).chips, []);
  // at the quote limit the aim is still set and the caller is told
  let many = [];
  for (let i = 0; i < QUOTE_LIMIT; i += 1) many = addQuote(many, { message_id: `m${i}`, author: "x", excerpt: "" }).quotes;
  const full = replyTo({ quotes: many, chips: [] }, { id: "late", author: "Quant", bot_id: C }, members);
  assert.deepEqual([full.full, full.quotes.length, full.chips], [true, QUOTE_LIMIT, [C]]);
});

test("a quoted preview is one line, cut on a whole character", async () => {
  const { preview } = await import("../src/app/teams/team-chat-model.mjs");
  assert.equal(preview("  第一行\n\n 第二行  "), "第一行 第二行");
  assert.equal(preview("字".repeat(100), 80), `${"字".repeat(80)}…`);
  assert.equal(preview("😀".repeat(100), 10), `${"😀".repeat(10)}…`);
  assert.equal(preview(null), "");
});

test("consecutive lines of one speaker are grouped; a gap, another speaker or a system note breaks the group", async () => {
  const { sameSpeaker } = await import("../src/app/teams/team-chat-model.mjs");
  const at = minutes => new Date(Date.UTC(2026, 11, 30, 8, minutes)).toISOString();
  const line = (id, minutes, kind = "report") => ({ kind, bot_id: id, created_at: at(minutes) });
  assert.equal(sameSpeaker(line(A, 0), line(A, 2)), true);
  assert.equal(sameSpeaker(line(A, 0), line(A, 9)), false, "a long pause");
  assert.equal(sameSpeaker(line(A, 0), line(B, 1)), false);
  assert.equal(sameSpeaker(line(A, 0), line(null, 1, "user")), false);
  assert.equal(sameSpeaker(line(null, 0, "user"), line(null, 1, "user")), true);
  assert.equal(sameSpeaker(line(A, 0), line(A, 1, "system")), false);
  assert.equal(sameSpeaker(null, line(A, 1)), false);
  assert.equal(sameSpeaker(line(A, 5), line(A, 1)), false, "out of order");
  assert.equal(sameSpeaker({ kind: "report", bot_id: A, created_at: "bad" }, line(A, 1)), false);
});

test("activity summary: names only who types or researches, counts the listeners, never names a next speaker", async () => {
  const { activitySummary } = await import("../src/app/teams/team-chat-model.mjs");
  const run = (status, tasks, extra = {}) => ({ status, tasks, ...extra });
  const job = (bot_id, status, activity, extra = {}) => ({ bot_id, status, ...(activity ? { activity } : {}), ...extra });
  const quiet = { live: false, paused: false, groups: [], listening: 0 };
  assert.deepEqual(activitySummary(null, members), quiet);
  assert.deepEqual(activitySummary(run("running", [job(C, "running", "typing"), job(A, "queued", "listening"), job(B, "running", "researching")]), members), {
    live: true, paused: false, listening: 1,
    groups: [{ activity: "researching", ids: [B], shown: [B], more: 0 }, { activity: "typing", ids: [C], shown: [C], more: 0 }],
  }, "researching first, listeners only counted, no leader first");
  // the strongest job of a member wins, and a speaker is not also counted as a listener
  const mixed = activitySummary(run("running", [job(A, "running", "listening"), job(A, "running", "researching"), job(A, "running", "typing")]), members);
  assert.deepEqual([mixed.groups.map(g => [g.activity, g.ids]), mixed.listening], [[["researching", [A]]], 0]);
  // ended jobs are invisible; so is a run that is not live; a paused one only says it is paused
  assert.deepEqual(activitySummary(run("running", [job(A, "complete", "typing"), job(B, "failed", "typing"), job(C, "stopped", "listening")]), members), { ...quiet, live: true });
  for (const status of ["stopped", "complete", "partial", "failed"]) assert.deepEqual(activitySummary(run(status, [job(A, "running", "typing")]), members), quiet, status);
  assert.deepEqual(activitySummary(run("paused", [job(A, "running", "typing")]), members), { ...quiet, paused: true });
  // a draft that has not started is not a turn: nobody is shown as "next"
  assert.deepEqual(activitySummary(run("running", [job(A, "queued", "typing"), job(B, "queued", "researching"), job(C, "queued")]), members), { ...quiet, live: true });
  // a job of an earlier round and a job of someone who is not a member are stale
  assert.deepEqual(activitySummary(run("running", [job(A, "running", "typing", { round: 1 }), job(B, "running", "typing", { round: 2 })], { round: 2 }), members).groups.map(g => g.ids), [[B]]);
  assert.deepEqual(activitySummary(run("running", [job("stranger", "running", "typing"), job("stranger", "queued", "listening")]), members), { ...quiet, live: true });
  // an older server sends no activity: a running job is typing, a queued one shows nothing; an unknown word is not trusted
  const older = activitySummary(run("running", [job(A, "running"), job(B, "queued")]), members);
  assert.deepEqual([older.groups.map(g => [g.activity, g.ids]), older.listening], [[["typing", [A]]], 0]);
  assert.deepEqual(activitySummary(run("queued", [job(A, "running", "dancing")]), members).groups.map(g => g.activity), ["typing"]);
});

test("activity summary: many writers at once are listed in member order up to the cap and the rest counted", async () => {
  const { activitySummary } = await import("../src/app/teams/team-chat-model.mjs");
  const many = [A, B, C, "d", "e"].map(id => ({ id }));
  const tasks = ["e", C, "d", B, A].map(bot_id => ({ bot_id, status: "running", activity: "typing" }));
  const [group] = activitySummary({ status: "running", tasks }, many).groups;
  assert.deepEqual(group.ids, [A, B, C, "d", "e"], "the room's member order, not the order the jobs started");
  assert.deepEqual([group.shown, group.more], [[A, B, C], 2]);
  assert.deepEqual(activitySummary({ status: "running", tasks }, many, { max: 1 }).groups[0].shown, [A]);
  assert.deepEqual(activitySummary({ status: "running", tasks }, many, { max: 0 }).groups[0].shown, [A], "a cap below one still shows one name");
});

const chatSource = () => readFileSync(new URL("../src/app/teams/TeamChat.tsx", import.meta.url), "utf8");

test("TeamChat: no default report, host or progress clutter; the status bar only speaks of paused, partial or failed", () => {
  const source = chatSource();
  assert.match(source, /report: ""/, "a conversational reply has no label");
  assert.doesNotMatch(source, /t\("主持"\)/);
  assert.doesNotMatch(source, /host_id|person\.host/);
  assert.doesNotMatch(source, /t\("轮次"\)|t\("任务"\)|计划与进度/);
  assert.match(source, /NOTABLE_STATUS[^\n]*paused[^\n]*partial[^\n]*failed/);
});

test("TeamChat: the composer is chat by default, never from the room's saved mode, and the task modes sit behind 更多", () => {
  const source = chatSource();
  assert.doesNotMatch(source, /room\.mode/);
  assert.match(source, /sendSettings\(\{ mode: draft\.mode,/);
  assert.match(source, /data-testid="team-more"[^>]*aria-expanded=\{more\}/);
  assert.match(source, /\{more && <div id="team-more-panel"[\s\S]*?data-testid="team-mode"/);
  assert.match(source, /\["chat", \.\.\.EXPLICIT_MODES\]/);
  // after a successful send the draft (and its one-shot mode) is cleared and the panel closed
  assert.match(source, /drafts\.clear\(room\.id\);[^\n]*setMore\(false\)/);
});

test("TeamChat: a prominent stop through the required onStop prop, shown while the run is live, with interjection left open", () => {
  const source = chatSource();
  assert.match(source, /onStop: \(\) => Promise<boolean>/);
  assert.match(source, /\{run\.active && <div data-testid="team-activity"[\s\S]*?data-testid="team-stop"/);
  assert.match(source, /ok = await onStop\(\)/);
  assert.match(source, /const canSend = Boolean\(draft\.text\.trim\(\)\) && !tooLong && !sending && !busy;/, "a live run does not block sending");
  assert.match(source, /onProgress/);
});

test("TeamChat: replies, live activity and quoted-reply jumps are wired, and every message keeps the ids TeamProgress jumps to", () => {
  const source = chatSource();
  assert.match(source, /data-testid="team-reply"[^\n]*actions\.current\.reply\(m\)/);
  assert.match(source, /replyTo\(\{ quotes: draftRef\.current\.quotes, chips: draftRef\.current\.chips \}/);
  assert.match(source, /activitySummary\(room\.run, mentionable\)/);
  assert.doesNotMatch(source, /memberActivity/);
  assert.match(source, /data-testid="team-activity-item" data-activity=\{group\.activity\}/);
  assert.match(source, /data-testid="team-activity-listening" data-activity="listening"/);
  assert.match(source, /data-testid="team-quoted"[^\n]*actions\.current\.jump\(q\.id\)/);
  assert.equal((source.match(/id=\{`team-msg-\$\{m\.id\}`\}/g) ?? []).length, 2, "system and ordinary rows");
  assert.equal((source.match(/data-message-id=\{m\.id\}/g) ?? []).length, 2);
  assert.match(source, /getElementById\(`team-msg-\$\{id\}`\)/);
});

test("TeamChat: one status row, no leader copy, the empty help says every member decides and a coordinator is only temporary", () => {
  const source = chatSource();
  assert.equal((source.match(/data-testid="team-activity"/g) ?? []).length, 1, "one status row, not two indicators");
  assert.match(source, /\{run\.active && <div data-testid="team-activity"/);
  assert.match(source, /t\("直接发言，每位成员会各自看情况决定是否加入。用 @名字 点名，对方会先回答。"\)/);
  assert.match(source, /data-testid="team-chat-help"[^\n]*t\("没有固定的主持人。需要分工时，直接说出来，例如“请某某牵头整理”，只在这件事上临时协调。"\)/);
  assert.doesNotMatch(source, /大家会像群聊一样接话|下一位|轮到|nextSpeaker|next_speaker/);
  assert.doesNotMatch(source, /\.memo\b|\bmemo:/, "the owner-only member memo never shows in the chat");
  assert.match(source, /data-testid="team-stop"/, "stop stays");
});

test("TeamChat never reads message text to decide anything: no keyword or pattern tests on a message", () => {
  const source = chatSource();
  assert.doesNotMatch(source, /m\.text\.(?:match|includes|test|startsWith|search)\(|\.test\(m\.text/);
});
