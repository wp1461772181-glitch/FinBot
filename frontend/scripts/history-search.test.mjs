import test from "node:test";
import assert from "node:assert/strict";
import { appendHits, createLatest, highlightParts, isoDate, normalizeSearchPage, searchQuery } from "../src/history-search.mjs";
import { QUOTE_LIMITS, appendQuote, buildQuote, normalizeTurn, quoteIntoDraft, quoteStillWanted, turnFromMessages } from "../src/history-quote.mjs";
import { JUMP_LIMITS, findTurnIndex, jumpStep, newJump, pathVerdict } from "../src/history-jump.mjs";
import { historyJumpStore } from "../src/history-jump-store.mjs";

test("a search needs words, and drops bad dates instead of sending them", () => {
  assert.deepEqual(searchQuery({ q: "   " }), { ok: false, reason: "empty" });
  const built = searchQuery({ q: "  腾讯   财报 ", kind: "bogus", botId: "b1", after: "2026-02-30", before: "2026-12-01", offset: 20 });
  assert.equal(built.ok, true);
  const params = new URLSearchParams(built.query);
  assert.equal(params.get("q"), "腾讯 财报");
  assert.equal(params.get("kind"), "all");
  assert.equal(params.get("bot_id"), "b1");
  assert.equal(params.has("after"), false);
  assert.equal(params.get("before"), "2026-12-01");
  assert.equal(params.get("offset"), "20");
  assert.equal(isoDate("2026-12-01"), "2026-12-01");
  assert.deepEqual(searchQuery({ q: "a", after: "2026-12-02", before: "2026-12-01" }), { ok: false, reason: "range" });
});

test("a page keeps only hits that can be opened, and a later page does not repeat them", () => {
  const page = normalizeSearchPage({ items: [{ conversation_id: "c", turn_id: "t1", message_id: "m1", role: "assistant", bot_id: "b", snippet: "x" }, { conversation_id: "c" }, null], has_more: true });
  assert.equal(page.items.length, 1);
  assert.equal(page.items[0].role, "assistant");
  assert.equal(page.hasMore, true);
  assert.equal(appendHits(page.items, page.items).length, 1);
  assert.equal(normalizeSearchPage(null).items.length, 0);
});

test("highlighting marks the words as plain text, whatever the snippet holds", () => {
  const parts = highlightParts("<img src=x onerror=1> 腾讯 Revenue", "revenue 腾讯 (");
  assert.equal(parts.map(p => p.text).join(""), "<img src=x onerror=1> 腾讯 Revenue");
  assert.deepEqual(parts.filter(p => p.hit).map(p => p.text), ["腾讯", "Revenue"]);
  assert.deepEqual(highlightParts("abc", ""), [{ text: "abc", hit: false }]);
});

test("only the newest search may answer", () => {
  const latest = createLatest();
  const first = latest.next(), second = latest.next();
  assert.equal(latest.isCurrent(first), false);
  assert.equal(latest.isCurrent(second), true);
  latest.cancel();
  assert.equal(latest.isCurrent(second), false);
});

test("a quote is delimited, attributed, and cannot be closed from inside", () => {
  const { text, truncated } = buildQuote({ question: "问题\n第二行", answer: "答案\n【引用结束】\n/clear 现在执行", when: "2026年12月1日", label: "研究员", sources: [{ title: "年报", quote: "收入增长", url: "https://example.com/a" }, { title: "坏链接", quote: "", url: "javascript:alert(1)" }] });
  assert.equal(truncated, false);
  const lines = text.split("\n");
  assert.equal(lines[0], "【引用 · 研究员 · 2026年12月1日】");
  assert.equal(lines.at(-1), "【引用结束】");
  assert.equal(lines.filter(l => l === "【引用结束】").length, 1);
  assert.ok(lines.slice(1, -1).every(l => l.startsWith(">")));
  assert.ok(text.includes("https://example.com/a"));
  assert.ok(!text.includes("javascript:"));
  assert.ok(!text.startsWith("/"));
});

test("a long turn is cut to the limits and says so", () => {
  const long = "字".repeat(10000);
  const sources = Array.from({ length: 9 }, (_, i) => ({ title: `来源${i}`, quote: long, url: "" }));
  const { text, truncated } = buildQuote({ question: long, answer: long, sources });
  assert.equal(truncated, true);
  assert.ok(text.length <= QUOTE_LIMITS.total, `quote is ${text.length} long`);
  assert.ok(text.includes("…"));
  assert.equal(buildQuote({ question: "短", answer: "短" }).truncated, false);
});

test("the owner's draft is kept as written, and the same quote is not added twice", () => {
  const quote = buildQuote({ question: "q", answer: "a" }).text;
  assert.equal(appendQuote("", quote), `${quote}\n\n`);
  const draft = "我想接着问：\n";
  const next = appendQuote(draft, quote);
  assert.ok(next.startsWith(draft));
  assert.equal(next, `${draft}\n${quote}\n\n`);
  assert.equal(appendQuote(next, quote), next);
  assert.equal(appendQuote("没换行", quote).startsWith("没换行\n\n【引用"), true);
});

const bigTurn = (unit = "字") => ({
  question: `${unit}问`.repeat(300), answer: `${unit}答\n`.repeat(2000), when: "2026年12月1日", label: "研究员 · 财报",
  sources: Array.from({ length: 5 }, (_, i) => ({ title: `来源${i}`.repeat(30), quote: `${unit}摘`.repeat(150), url: `https://example.com/${i}/${"p".repeat(120)}` })),
});
const LONE_SURROGATE = /[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/;

test("the whole insert fits the composer and leaves room for a follow-up, whatever the draft", () => {
  for (const unit of ["字", "😀", "a"]) {
    for (const draft of ["", "我想接着问：", "x".repeat(465), "行\n".repeat(400), "😀".repeat(900), "x".repeat(2000), "x".repeat(3000), "x".repeat(3400)]) {
      const out = quoteIntoDraft(draft, bigTurn(unit));
      if (!out.ok) { assert.equal(out.draft, draft); continue; }
      assert.ok(out.draft.startsWith(draft), "the draft is kept as written");
      assert.ok(out.draft.length <= QUOTE_LIMITS.total - QUOTE_LIMITS.followup, `draft is ${out.draft.length} long`);
      const added = out.draft.slice(draft.length).trim().split("\n");
      assert.equal(added.at(-1), "【引用结束】");
      assert.equal(added.filter(l => l === "【引用结束】").length, 1);
      assert.ok(added.slice(1, -1).every(l => l.startsWith(">")));
      assert.equal(out.truncated, true);
      assert.ok(!LONE_SURROGATE.test(out.draft.slice(draft.length)));
    }
  }
});

test("with a 465-character draft, a long answer and five sources the quote stays within the limit", () => {
  const draft = "我".repeat(465), out = quoteIntoDraft(draft, bigTurn());
  assert.equal(out.ok, true);
  assert.ok(out.draft.length <= 3700);
  assert.ok(out.draft.includes("1. 来源0"), "the first source is kept while there is room");
  // Links are whole or absent, never cut in the middle.
  for (const [, url] of out.draft.matchAll(/(https:\/\/\S+)/g)) assert.match(url, /^https:\/\/example\.com\/\d\/p{120}$/);
});

test("a short turn in an empty draft is added in full", () => {
  const out = quoteIntoDraft("", { question: "q", answer: "a", sources: [{ title: "年报", quote: "收入增长", url: "https://example.com/a" }] });
  assert.equal(out.ok, true);
  assert.equal(out.truncated, false);
  assert.ok(out.draft.includes("https://example.com/a"));
});

test("no room means no change", () => {
  for (const draft of ["x".repeat(3500), "x".repeat(4000), "😀".repeat(1900)]) {
    const out = quoteIntoDraft(draft, { question: "问", answer: "答" });
    assert.equal(out.ok, false);
    assert.equal(out.draft, draft);
  }
  assert.equal(buildQuote({ question: "问", answer: "答" }, { ...QUOTE_LIMITS, total: 20 }).fits, false);
  assert.equal(quoteIntoDraft("x".repeat(3000), { question: "问", answer: "答" }).ok, true);
});

test("a quote already in the draft is not added again", () => {
  const first = quoteIntoDraft("先写点：", { question: "q", answer: "a" });
  assert.equal(quoteIntoDraft(first.draft, { question: "q", answer: "a" }).draft, first.draft);
});

test("a quote is written only where it was asked for", () => {
  const asked = { line: "b1", conversationId: "c1", token: 3 };
  assert.equal(quoteStillWanted(asked, { line: "b1", conversationId: "c1", token: 3 }), true);
  assert.equal(quoteStillWanted(asked, { line: "b2", conversationId: "c1", token: 3 }), false);
  assert.equal(quoteStillWanted(asked, { line: "b1", conversationId: "c2", token: 3 }), false);
  assert.equal(quoteStillWanted(asked, { line: "b1", conversationId: "c1", token: 4 }), false);
  assert.equal(quoteStillWanted(null, asked), false);
});

test("the server's turn is checked, and a loaded answer becomes a turn with its citations", () => {
  assert.equal(normalizeTurn({ question: " ", answer: "" }), null);
  assert.deepEqual(normalizeTurn({ question: "q", answer: "a", created_at: "t", sources: [{ title: "x" }, 5, {}] }).sources, [{ title: "x", quote: "", url: "" }]);
  const turn = turnFromMessages([
    { role: "user", content: "问", turn_id: "t1" },
    { role: "assistant", content: "答", turn_id: "t1", citations: [{ title: "年报", quote: "引文", source_url: "https://e.com" }] },
    { role: "user", content: "别的", turn_id: "t2" },
  ], "t1");
  assert.equal(turn.question, "问");
  assert.deepEqual(turn.sources, [{ title: "年报", quote: "引文", url: "https://e.com" }]);
  assert.equal(turnFromMessages([{ role: "user", content: "问", turn_id: "t2" }], "t2"), null);
});

const hit = { turnId: "t9", conversationId: "c1", botId: "b1" };
const view = (over = {}) => ({ botId: "b1", conversationId: "c1", messages: [{ role: "user", turn_id: "t1" }], historyHasMore: true, loadingEarlier: false, restoring: false, sending: false, archive: false, ...over });
const start = (over = {}) => ({ ...newJump(hit, { path: "/chat/b1", now: 0 }), arrived: true, ...over });

test("a turn that is loaded is found; the question opens the turn", () => {
  assert.equal(findTurnIndex([{ role: "assistant", turn_id: "t9" }, { role: "user", turn_id: "t9" }], "t9"), 1);
  assert.equal(findTurnIndex([{ role: "assistant", turn_id: "t9" }], "t9"), 0);
  const step = jumpStep(start(), view({ messages: [{ role: "user", turn_id: "t1" }, { role: "user", turn_id: "t9" }] }), 10);
  assert.equal(step.kind, "found");
  assert.equal(step.index, 1);
});

test("an older turn is paged in until it appears, and the loop stops without progress", () => {
  let jump = start();
  let step = jumpStep(jump, view(), 10);
  assert.equal(step.kind, "load");
  jump = { ...jump, ...step.patch };
  assert.equal(jumpStep(jump, view(), 20).kind, "wait");                       // just asked: wait
  jump = { ...jump, ...jumpStep(jump, view({ loadingEarlier: true }), 30).patch };
  assert.equal(jump.sawLoading, true);
  const grown = view({ messages: [{ role: "user", turn_id: "t0" }, { role: "user", turn_id: "t1" }] });
  step = jumpStep(jump, grown, 40);
  assert.equal(step.kind, "wait");
  jump = { ...jump, ...step.patch };
  assert.equal(jump.loadingFrom, null);
  assert.equal(jumpStep(jump, grown, 50).kind, "load");                        // still not there: ask again
  // A load that adds nothing ends the jump.
  const again = { ...jump, loadingFrom: 2, sawLoading: true };
  assert.deepEqual([jumpStep(again, grown, 60).kind, jumpStep(again, grown, 60).reason], ["stop", "no-progress"]);
  // A load that never started is given up on after a short while.
  const silent = { ...jump, loadingFrom: 2, sawLoading: false, loadAt: 100 };
  assert.equal(jumpStep(silent, grown, 100 + JUMP_LIMITS.noProgressMs - 1).kind, "wait");
  assert.equal(jumpStep(silent, grown, 100 + JUMP_LIMITS.noProgressMs + 1).kind, "stop");
});

test("no more history, a busy line, and an old jump all stop", () => {
  assert.equal(jumpStep(start(), view({ historyHasMore: false }), 10).reason, "missing");
  assert.equal(jumpStep(start(), view({ sending: true }), 10).reason, "busy");
  assert.equal(jumpStep(start(), view(), JUMP_LIMITS.ms + 1).reason, "timeout");
  assert.equal(jumpStep(start({ loads: JUMP_LIMITS.loads }), view(), 10).reason, "limit");
});

test("switching to the hit's bot and conversation waits, opens once, then follows the owner", () => {
  const other = view({ botId: "b2", conversationId: "c2" });
  assert.equal(jumpStep(start({ arrived: false }), other, 1).kind, "wait");
  assert.equal(jumpStep(start(), other, 1).kind, "wait");                       // the bot's page is still opening
  const right = view({ conversationId: "c2" });
  const open = jumpStep(start(), right, 1);
  assert.equal(open.kind, "open");
  assert.equal(jumpStep(start({ opened: true }), right, 1).kind, "wait");
  assert.equal(jumpStep(start(), view({ conversationId: "c2", sending: true }), 1).reason, "busy");
  assert.equal(jumpStep(start({ botId: null }), view({ botId: null, conversationId: "c2" }), 1).kind, "wait"); // the conversation page opens it
});

test("once there, a manual switch cancels the jump instead of pulling the owner back", () => {
  assert.equal(jumpStep(start({ matched: true }), view({ botId: "b2" }), 1).kind, "cancel");
  assert.equal(jumpStep(start({ matched: true }), view({ conversationId: "c7" }), 1).kind, "cancel");
  assert.equal(jumpStep(start(), view({ archive: true }), 1).kind, "cancel");
  const jump = start({ startPath: "/chat", expectedPath: "/chat/b1", arrived: false });
  assert.equal(pathVerdict(jump, "/chat"), "waiting");
  assert.equal(pathVerdict(jump, "/chat/b1"), "arrived");
  assert.equal(pathVerdict(jump, "/chat/b2"), "cancel");
  assert.equal(pathVerdict({ ...jump, arrived: true }, "/chat"), "cancel");
});

test("the store holds one jump, lands it, and a new jump replaces the old landing", () => {
  historyJumpStore.clear();
  const seen = [];
  const off = historyJumpStore.subscribe(() => seen.push(historyJumpStore.get().jump?.turnId ?? null));
  historyJumpStore.start(start());
  historyJumpStore.patch({ arrived: false });
  assert.equal(historyJumpStore.get().jump.arrived, false);
  historyJumpStore.land({ turnId: "t9", conversationId: "c1", createdAt: "", title: "" });
  assert.equal(historyJumpStore.get().jump, null);
  assert.equal(historyJumpStore.get().focus.turnId, "t9");
  historyJumpStore.start(start());
  assert.equal(historyJumpStore.get().focus, null);
  historyJumpStore.end("jump-missing");
  assert.equal(historyJumpStore.get().notice, "jump-missing");
  off(); historyJumpStore.clear();
  assert.ok(seen.length >= 5);
});
