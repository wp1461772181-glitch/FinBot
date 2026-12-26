import assert from "node:assert/strict";
import test from "node:test";
import {
  MEMORY_SOURCE_LIMIT, VIA_KEYS, hasPreloadOnly, memoryJumpHit, mergeMemorySources, normalizeMemorySource, normalizeMemorySources,
} from "../src/memory-sources.mjs";

const item = (over = {}) => ({ conversation_id: "c1", turn_id: "t1", bot_id: "b1", bot_name: "研究员", date: "2026-03-04", role: "assistant", snippet: "当时说过先观望", via: "recall", ...over });

test("a well-formed source is kept as it is", () => {
  assert.deepEqual(normalizeMemorySource(item()), item());
  assert.equal(normalizeMemorySource(item({ bot_id: null })).bot_id, null);
});

test("malformed input gives nothing, never throws", () => {
  for (const bad of [null, undefined, "x", 5, [], {}, item({ conversation_id: "" }), item({ turn_id: 7 }), item({ via: "other" }), item({ via: undefined })]) assert.equal(normalizeMemorySource(bad), null);
  for (const bad of [null, undefined, "x", {}, 3]) assert.deepEqual(normalizeMemorySources(bad), []);
  assert.deepEqual(normalizeMemorySources([null, 1, "a", item()]), [item()]);
});

test("bad optional fields are blanked, text is plain and capped", () => {
  const out = normalizeMemorySource(item({ date: "2026-02-31", role: "tool", bot_name: 5, snippet: "  a\u0000b\n\n<b>c</b>\u202e  " + "长".repeat(400) }));
  assert.equal(out.date, "");
  assert.equal(out.role, "");
  assert.equal(out.bot_name, "");
  assert.ok(out.snippet.startsWith("a b <b>c</b>"));
  assert.ok(!/[\u0000\u202e]/.test(out.snippet));
  assert.ok(out.snippet.length <= 160);
  assert.equal(normalizeMemorySource(item({ date: "2026-3-4" })).date, "");
});

test("duplicates collapse to one, keep the first place and the strongest via", () => {
  const out = normalizeMemorySources([item({ turn_id: "a", via: "preload" }), item({ turn_id: "b" }), item({ turn_id: "a", via: "read" }), item({ turn_id: "a", via: "recall" })]);
  assert.deepEqual(out.map(x => [x.turn_id, x.via]), [["a", "read"], ["b", "recall"]]);
  // the same turn id in another conversation is another source
  assert.equal(normalizeMemorySources([item(), item({ conversation_id: "c2" })]).length, 2);
});

test("the list is capped", () => {
  const many = Array.from({ length: 40 }, (_, i) => item({ turn_id: `t${i}` }));
  assert.equal(normalizeMemorySources(many).length, MEMORY_SOURCE_LIMIT);
});

test("events merge: repeated and stale (weaker) restatements change nothing", () => {
  let list = mergeMemorySources([], [item({ via: "preload" })]);
  list = mergeMemorySources(list, [item({ turn_id: "t2", via: "recall" })]);
  list = mergeMemorySources(list, [item({ via: "read" })]);
  list = mergeMemorySources(list, [item({ via: "preload" }), item({ turn_id: "t2", via: "preload" })]);
  assert.deepEqual(list.map(x => [x.turn_id, x.via]), [["t1", "read"], ["t2", "recall"]]);
  assert.deepEqual(mergeMemorySources(list, "bad"), list);
  assert.deepEqual(mergeMemorySources(undefined, undefined), []);
});

test("the jump hit carries the real conversation, turn and bot", () => {
  const hit = memoryJumpHit(normalizeMemorySource(item({ bot_id: null, role: "" })));
  assert.equal(hit.conversationId, "c1");
  assert.equal(hit.turnId, "t1");
  assert.equal(hit.botId, null);
  assert.equal(hit.role, "user");
  assert.equal(hit.createdAt, "");
});

test("only hints: the note must not say they were looked up", () => {
  assert.equal(hasPreloadOnly([]), false);
  assert.equal(hasPreloadOnly(normalizeMemorySources([item({ via: "preload" })])), true);
  assert.equal(hasPreloadOnly(normalizeMemorySources([item({ via: "preload" }), item({ turn_id: "t2" })])), false);
  assert.deepEqual(Object.keys(VIA_KEYS).sort(), ["preload", "read", "recall"]);
});
