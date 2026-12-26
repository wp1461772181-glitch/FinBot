import assert from "node:assert/strict";
import test from "node:test";
import { HANDOFF_TTL_MS, MAX_DRAFT, RESEARCH_ACTIONS, createDraftInbox, firstTicker, normalizeTicker, pinTarget, placeDraft } from "../src/research-draft.mjs";

test("the four actions have a label and a draft that asks for sources; tracking asks for confirmation first", () => {
  assert.deepEqual(RESEARCH_ACTIONS.map(a => a.label), ["继续深入", "寻找反方证据", "持续跟踪", "与上次判断比较"]);
  for (const action of RESEARCH_ACTIONS) { assert.ok(action.prompt.length > 0 && action.prompt.length < 200); if (action.id !== "track") assert.match(action.prompt, /来源/); }
  assert.match(RESEARCH_ACTIONS.find(a => a.id === "track").prompt, /确认/);
});

test("an empty box takes the draft as it is", () => {
  assert.deepEqual(placeDraft("", "  问题  "), { kind: "set", text: "问题" });
  assert.deepEqual(placeDraft(" \n ", "问题"), { kind: "set", text: "问题" });
});

test("text the owner wrote stays, the draft follows after a blank line", () => {
  assert.deepEqual(placeDraft("我的想法  \n", "问题"), { kind: "append", text: "我的想法\n\n问题" });
});

test("a draft that is already in the box is not added twice", () => {
  assert.deepEqual(placeDraft("我的想法\n\n问题", "问题"), { kind: "same", text: "我的想法\n\n问题" });
  assert.deepEqual(placeDraft("abc", ""), { kind: "same", text: "abc" });
});

test("when it does not fit after the owner's text, the owner's text is left alone and the draft is offered alone", () => {
  const old = "字".repeat(MAX_DRAFT - 3);
  const result = placeDraft(old, "问题很长");
  assert.equal(result.kind, "long");
  assert.equal(result.text, "问题很长");
  assert.equal(placeDraft("字".repeat(MAX_DRAFT - 6), "问题").kind, "append");
  assert.ok(placeDraft("字".repeat(MAX_DRAFT - 6), "问题").text.length <= MAX_DRAFT);
});

test("a draft longer than the limit is cut to it", () => {
  assert.equal(placeDraft("", "字".repeat(MAX_DRAFT + 50)).text.length, MAX_DRAFT);
});

const inboxWith = (state) => createDraftInbox({ owner: () => state.owner, now: () => state.now });

test("the inbox hands a draft over once, to the login that put it there", () => {
  const state = { owner: "a", now: 0 }, inbox = inboxWith(state);
  assert.equal(inbox.put("  问题 "), true);
  assert.equal(inbox.take(), "问题");
  assert.equal(inbox.take(), null);
  inbox.put("问题");
  state.owner = "b";
  assert.equal(inbox.take(), null);
  state.owner = "a";
  assert.equal(inbox.take(), null);   // dropped when the other login looked, not kept for later
});

test("the inbox drops a draft nobody picked up in time, ignores empty ones, and a newer draft replaces an untaken one", () => {
  const state = { owner: "a", now: 0 }, inbox = inboxWith(state);
  assert.equal(inbox.put("   "), false);
  assert.equal(inbox.put(undefined), false);
  inbox.put("old");
  state.now = HANDOFF_TTL_MS + 1;
  assert.equal(inbox.take(), null);
  inbox.put("one"); inbox.put("two");
  assert.equal(inbox.take(), "two");
});

test("the inbox tells listeners about a new draft, even when an earlier draft is still in memory", () => {
  const state = { owner: "a", now: 0 }, inbox = inboxWith(state);
  let calls = 0;
  const stop = inbox.subscribe(() => { calls += 1; });
  const before = inbox.version();
  inbox.put("one"); inbox.put("two");
  assert.equal(calls, 2);
  assert.equal(inbox.version(), before + 2);
  stop(); inbox.put("three");
  assert.equal(calls, 2);
});

test("tickers: any case and spaces are accepted, anything else is not", () => {
  assert.equal(normalizeTicker(" aapl "), "AAPL");
  assert.equal(normalizeTicker("brk.b"), "BRK.B");
  for (const bad of ["", "AA PL", "TOOLONGX", "12", "苹果", null, 5]) assert.equal(normalizeTicker(bad), "");
  assert.equal(firstTicker("", undefined, "nvda", "AAPL"), "NVDA");
  assert.equal(firstTicker("?", null), "");
});

test("a pin needs a valid company and a finished answer's conversation and turn", () => {
  assert.deepEqual(pinTarget({ symbol: "aapl", conversationId: "c1", turnId: "t1" }), { symbol: "AAPL", body: { conversation_id: "c1", turn_id: "t1" } });
  assert.equal(pinTarget({ symbol: "", conversationId: "c1", turnId: "t1" }), null);
  assert.equal(pinTarget({ symbol: "AAPL", conversationId: null, turnId: "t1" }), null);
  assert.equal(pinTarget({ symbol: "AAPL", conversationId: "c1", turnId: "" }), null);
});
