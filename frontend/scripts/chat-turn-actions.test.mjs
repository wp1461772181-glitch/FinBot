import assert from "node:assert/strict";
import test from "node:test";
import { loadDetached, saveDetached } from "../src/chat-detached.mjs";
import { answerNowNote, answerNowRequest, answerNowResult, backgroundPlan, backgroundTargets, dropDetachedIfSame, targetsKey, turnControlTarget } from "../src/chat-turn-actions.mjs";

const memoryStorage = () => {
  const map = new Map();
  return { map, getItem: k => (map.has(k) ? map.get(k) : null), setItem: (k, v) => map.set(k, String(v)), removeItem: k => map.delete(k) };
};
const handle = (extra = {}) => ({ dead: false, answer: true, conversationId: "c1", turnId: "t1", detachable: true, ...extra });

test("target: only a sending, watched, named turn", () => {
  assert.deepEqual(turnControlTarget({ state: "sending", archive: false, handle: handle() }), { conversationId: "c1", turnId: "t1", detachable: true });
  assert.equal(turnControlTarget({ state: "ready", archive: false, handle: handle() }), null);
  assert.equal(turnControlTarget({ state: "sending", archive: true, handle: handle() }), null);
  assert.equal(turnControlTarget({ state: "sending", archive: false, handle: null }), null);
  assert.equal(turnControlTarget({ state: "sending", archive: false, handle: handle({ dead: true }) }), null);
  assert.equal(turnControlTarget({ state: "sending", archive: false, handle: handle({ answer: false }) }), null);
  assert.equal(turnControlTarget({ state: "sending", archive: false, handle: handle({ turnId: undefined }) }), null);
  assert.equal(turnControlTarget({ state: "sending", archive: false, handle: handle({ conversationId: null }), fallbackConversationId: "c9" }).conversationId, "c9");
  assert.equal(turnControlTarget({ state: "sending", archive: false, handle: handle({ detachable: false }) }).detachable, false);
});

test("answer-now: request is a POST body of the turn id on the conversation path", () => {
  const r = answerNowRequest("/agent-chat/", "c/1", "t1");
  assert.equal(r.url, "/agent-chat/conversations/c%2F1/answer-now");
  assert.deepEqual(JSON.parse(r.body), { turn_id: "t1" });
});

test("answer-now: accepted, rejected, unreachable", () => {
  assert.deepEqual(answerNowResult(200, { accepted: true }), { accepted: true });
  assert.deepEqual(answerNowResult(200, { accepted: false }), { accepted: false, reason: "rejected" });
  assert.deepEqual(answerNowResult(409, null), { accepted: false, reason: "rejected" });
  assert.deepEqual(answerNowResult(500, { accepted: true }), { accepted: false, reason: "unreachable" });
  assert.deepEqual(answerNowResult(200, {}), { accepted: false, reason: "unreachable" });
  assert.deepEqual(answerNowResult(200, null), { accepted: false, reason: "unreachable" });
  assert.notEqual(answerNowNote({ accepted: true }), answerNowNote({ accepted: false, reason: "rejected" }));
  assert.notEqual(answerNowNote({ accepted: false, reason: "rejected" }), answerNowNote({ accepted: false, reason: "unreachable" }));
});

test("background plan: needs a detachable turn; writes a note for this turn once", () => {
  const target = { conversationId: "c1", turnId: "t1", detachable: true };
  const messages = [{ role: "user", client_key: "u1", content: "问题" }];
  assert.equal(backgroundPlan({ target: { ...target, detachable: false }, messages, userKey: "u1", marker: null, now: 5 }), null);
  assert.equal(backgroundPlan({ target: null, messages, userKey: "u1", marker: null, now: 5 }), null);
  const plan = backgroundPlan({ target, messages, userKey: "u1", marker: null, now: 5, mode: "personal" });
  assert.deepEqual(plan.record, { turnId: "t1", question: "问题", at: 5, mode: "personal" });
  assert.deepEqual(plan.background, { conversationId: "c1", turnId: "t1", reason: "manual", at: 5 });
  // the note the stream already wrote for this turn stays, with its own start time
  const kept = backgroundPlan({ target, messages, userKey: "u1", marker: { turnId: "t1", question: "问题", at: 2 }, now: 5 });
  assert.equal(kept.record, null);
  assert.equal(kept.background.at, 2);
  // a note of an older turn is replaced; a gone one too
  assert.equal(backgroundPlan({ target, messages, userKey: "u1", marker: { turnId: "t0", question: "x", at: 1 }, now: 5 }).record.turnId, "t1");
  assert.equal(backgroundPlan({ target, messages, userKey: "u1", marker: { turnId: "t1", question: "x", at: 1, gone: true }, now: 5 }).record.at, 5);
});

test("background plan: saved note round-trips through the detached store", () => {
  const storage = memoryStorage(), target = { conversationId: "c1", turnId: "t1", detachable: true };
  const plan = backgroundPlan({ target, messages: [], userKey: "u1", marker: null, now: 7, mode: "personal" });
  saveDetached(storage, "c1", plan.record);
  assert.equal(loadDetached(storage, "c1").turnId, "t1");
});

test("cleanup drops only the same turn of the same user", () => {
  const storage = memoryStorage();
  saveDetached(storage, "c1", { turnId: "t2", question: "q", at: 1, mode: "personal" });
  assert.equal(dropDetachedIfSame(storage, "c1", "t1", "personal"), false);
  assert.equal(dropDetachedIfSame(storage, "c1", "t2", "guest"), false);
  assert.equal(dropDetachedIfSame(storage, "c1", undefined, "personal"), false);
  assert.ok(loadDetached(storage, "c1"));
  assert.equal(dropDetachedIfSame(storage, "c1", "t2", "personal"), true);
  assert.equal(loadDetached(storage, "c1"), null);
  assert.equal(dropDetachedIfSame(storage, "c1", "t2", "personal"), false);
  saveDetached(storage, "c2", { turnId: "t3", question: "q", at: 1 });      // a note without an owner (written by the stream) is dropped for its turn
  assert.equal(dropDetachedIfSame(storage, "c2", "t3", "personal"), true);
});

test("watch targets: other lines with a background turn on their own conversation", () => {
  const bg = (conversationId) => ({ conversationId, turnId: "t", reason: "manual", at: 1 });
  const entries = [
    ["local", { background: bg("c0"), conversationId: "c0" }],
    ["bot:a", { background: bg("c1"), conversationId: "c1" }],
    ["bot:b", { background: null, conversationId: "c2" }],
    ["bot:c", { background: bg("c3"), conversationId: "other" }],
    ["bot:d", { background: { ...bg(null) }, conversationId: null }],
  ];
  assert.deepEqual(backgroundTargets(entries, "local"), [{ line: "bot:a", conversationId: "c1" }]);
  assert.deepEqual(backgroundTargets(entries, "bot:a"), [{ line: "local", conversationId: "c0" }]);
  assert.equal(targetsKey(backgroundTargets(entries, "local")), targetsKey([{ line: "bot:a", conversationId: "c1" }]));
  assert.deepEqual(backgroundTargets(undefined, "local"), []);
});
