import assert from "node:assert/strict";
import "./qa-middle-gap.test.mjs";
import test from "node:test";
import { createLineStore } from "../src/chat-lines.mjs";
import { arrivalSplit } from "../src/chat-detached.mjs";
import { newTurnIds } from "../src/chat-states.mjs";
import { canSync, createSyncCursor, evaluateTail, mergeNewTurns, planTailSync, pollDelay, syncConversation, syncLineOnce } from "../src/chat-sync.mjs";
import { readFileSync } from "node:fs";

const u = (turn_id, content = `q-${turn_id}`) => ({ role: "user", content, turn_id });
const a = (turn_id, content = `a-${turn_id}`) => ({ role: "assistant", content, turn_id });
const turn = id => [u(id), a(id)];

test("a turn written from outside is appended after the known ones", () => {
  const local = [...turn("t1"), ...turn("t2")];
  const { messages, added } = mergeNewTurns(local, [...turn("t1"), ...turn("t2"), ...turn("t3")]);
  assert.equal(added, 1);
  assert.deepEqual(messages.map(m => m.turn_id), ["t1", "t1", "t2", "t2", "t3", "t3"]);
  assert.equal(messages[0], local[0], "existing message objects are reused, so nothing re-renders");
});

test("nothing new: the same array comes back", () => {
  const local = [...turn("t1"), ...turn("t2")];
  const result = mergeNewTurns(local, [...turn("t1"), ...turn("t2")]);
  assert.equal(result.messages, local);
  assert.equal(result.added, 0);
});

test("a turn streamed in this tab is not duplicated when the server returns it (local user message has no turn_id)", () => {
  const local = [...turn("t1"), { role: "user", content: "hello" }, a("t2", "streamed answer")];
  const result = mergeNewTurns(local, [...turn("t1"), u("t2", "hello"), a("t2", "saved answer")]);
  assert.equal(result.messages, local);
  assert.equal(result.added, 0);
});

test("a local user message still waiting for its answer is replaced by the saved turn, not repeated", () => {
  const local = [...turn("t1"), { role: "user", content: "hello" }];
  const { messages, added } = mergeNewTurns(local, [...turn("t1"), u("t2", "hello"), a("t2")]);
  assert.equal(added, 1);
  assert.deepEqual(messages.map(m => `${m.role}:${m.turn_id ?? "-"}`), ["user:t1", "assistant:t1", "user:t2", "assistant:t2"]);
});

test("several new turns keep the server order; tool rows are dropped", () => {
  const { messages } = mergeNewTurns(turn("t1"), [...turn("t1"), u("t2"), { role: "tool", content: "{}", turn_id: "t2" }, a("t2"), a("push-1", "reminder")]);
  assert.deepEqual(messages.map(m => m.turn_id), ["t1", "t1", "t2", "t2", "push-1"]);
});

test("an assistant-only turn (reminder / push) is merged", () => {
  const { messages, added } = mergeNewTurns(turn("t1"), [...turn("t1"), a("r1", "提醒")]);
  assert.equal(added, 1);
  assert.equal(messages.at(-1).content, "提醒");
});

test("no overlap with the fetched window: leave the transcript alone", () => {
  const local = turn("t1");
  const result = mergeNewTurns(local, [...turn("t8"), ...turn("t9")]);
  assert.equal(result.messages, local);
  assert.equal(result.gap, true);
});

test("an empty transcript takes the whole window", () => {
  assert.equal(mergeNewTurns([], [...turn("t1")]).added, 1);
});

test("planTailSync: never merges into a streaming, testing or restoring line", () => {
  const tail = [...turn("t1"), ...turn("t2")];
  for (const patch of [{ state: "sending" }, { state: "testing" }, { state: "restoring" }, { restoring: true }]) {
    const store = createLineStore();
    store.update("bot:1", { conversationId: "c1", messages: turn("t1"), ...patch });
    assert.equal(planTailSync(store.get("bot:1"), tail, "c1"), null, JSON.stringify(patch));
  }
});

test("planTailSync: ignores a reply for another conversation", () => {
  const store = createLineStore();
  store.update("bot:1", { conversationId: "c1", messages: turn("t1") });
  assert.equal(planTailSync(store.get("bot:1"), [...turn("t1"), ...turn("t2")], "c2"), null);
});

test("merging a new turn leaves the unsent draft and the status alone", () => {
  const store = createLineStore();
  store.update("bot:1", { conversationId: "c1", messages: turn("t1"), draft: "half-typed question", state: "ready", status: "ok" });
  const plan = planTailSync(store.get("bot:1"), [...turn("t1"), ...turn("t2")], "c1");
  assert.equal(plan.added, 1);
  store.update("bot:1", { messages: plan.messages });
  const line = store.get("bot:1");
  assert.equal(line.draft, "half-typed question");
  assert.equal(line.state, "ready");
  assert.equal(line.status, "ok");
  assert.equal(line.messages.length, 4);
});

test("pollDelay: 4 s while visible, slower when hidden, none for a stopped poller", () => {
  assert.equal(pollDelay({ hidden: false }), 4000);
  assert.ok(pollDelay({ hidden: true }) >= 30000);
  assert.equal(pollDelay({ hidden: false, failures: 2 }), 16000);
  assert.ok(pollDelay({ hidden: false, failures: 20 }) <= 60000);
});

test("5d-1: an answer this tab shows takes its number check when it lands; nothing else changes", async () => {
  const { mergeReconciliation } = await import("../src/chat-sync.mjs");
  const local = [{ role: "user", content: "q", turn_id: "t1" }, { role: "assistant", content: "a", turn_id: "t1" }];
  const check = { version: 1, figures: 2, flagged: [] };
  const server = [{ role: "user", content: "q", turn_id: "t1" }, { role: "assistant", content: "a", turn_id: "t1", reconciliation: check }];
  const { messages, updated } = mergeReconciliation(local, server);
  assert.equal(updated, 1);
  assert.deepEqual(messages[1].reconciliation, check);
  assert.equal(messages[0], local[0]);                        // the other object is the same one
  assert.equal(mergeReconciliation(messages, server).updated, 0);       // already there: left alone
  const plan = planTailSync({ state: "idle", conversationId: "c", messages: local }, server, "c");
  assert.ok(plan && plan.messages[1].reconciliation && plan.added === 0);
});

// ---- catching up on a long absence, versions, races ------------------------------------------------------------------------

const range = (from, to) => Array.from({ length: to - from + 1 }, (_, i) => `t${from + i}`);
const turnIdsOf = messages => messages.map(m => m.turn_id ?? "-");
const pairs = list => list.flatMap(id => [id, id]);
const lineFor = (messages, patch = {}) => ({ messages, state: "ready", restoring: false, conversationId: "c1", draft: "", ...patch });

/** The backend as the poll sees it: rows in order, `before` is the index of the first row of the page just read, the version moves with the rows. */
function fakeServer(turnIds, { versioned = true } = {}) {
  const server = {
    rows: turnIds.flatMap(turn), log: [],
    version: () => `v${server.rows.length}`,
    append: (...more) => { server.rows.push(...more.flatMap(turn)); },
    fetchPage: async ({ before, limit, poll, since }) => {
      server.log.push({ before, limit, poll, since });
      if (versioned && poll && since && since === server.version()) return { unchanged: true, version: server.version(), messages: [], hasMore: false, nextBefore: null };
      const end = before ?? server.rows.length, start = Math.max(0, end - limit);
      return { messages: server.rows.slice(start, end), hasMore: start > 0, nextBefore: start > 0 ? start : null, ...(versioned ? { version: server.version() } : {}) };
    },
  };
  return server;
}

/** The provider's side of one sync, on a plain line object: merge by evaluateTail, count what it did. */
function harness(server, initial, { line = "bot:1", conversationId = "c1" } = {}) {
  const h = { cursor: createSyncCursor(), line: initial, merged: 0, expired: 0, kinds: [] };
  h.run = (extra = {}) => syncLineOnce({
    cursor: h.cursor, line, conversationId, fetchPage: server.fetchPage, getLine: () => h.line,
    merge: tail => { const plan = evaluateTail(h.line, tail, conversationId); h.kinds.push(plan.kind); if (plan.kind === "merge") { h.merged += 1; h.line = { ...h.line, messages: plan.messages }; } return plan.kind; },
    expire: () => { h.expired += 1; }, ...extra,
  });
  h.version = () => h.cursor.peek(line).version;
  return h;
}

test("evaluateTail tells ignored, gap, noop and merge apart; planTailSync keeps its old shape", () => {
  const local = [...turn("t1"), ...turn("t2")];
  assert.equal(evaluateTail(lineFor(local, { state: "sending" }), turn("t2"), "c1").kind, "ignored");
  assert.equal(evaluateTail(lineFor(local), turn("t2"), "c2").kind, "ignored");
  assert.equal(evaluateTail(lineFor(local), turn("t8"), "c1").kind, "gap");
  assert.equal(evaluateTail(lineFor(local), turn("t2"), "c1").kind, "noop");
  const merge = evaluateTail(lineFor(local), [...turn("t2"), ...turn("t3")], "c1");
  assert.equal(merge.kind, "merge");
  assert.equal(merge.added, 1);
  assert.equal(planTailSync(lineFor(local), turn("t8"), "c1"), null);
  assert.equal(canSync(lineFor(local, { restoring: true }), "c1"), false);
  assert.equal(canSync(lineFor(local), "c1"), true);
});

for (const [count, limits] of [[1, [6]], [3, [6, 20]], [6, [6, 20]], [60, [6, 20, 50, 50]]]) {
  test(`${count} new turn(s) from other devices are all merged, in order, once`, async () => {
    const local = range(1, 2).flatMap(turn), server = fakeServer(range(1, 2));
    server.append(...range(3, 2 + count));
    const result = await syncConversation({ fetchPage: server.fetchPage, getLine: () => lineFor(local), conversationId: "c1" });
    assert.equal(result.outcome, "window");
    assert.equal(result.complete, true);
    const plan = evaluateTail(lineFor(local), result.messages, "c1");
    assert.equal(plan.kind, "merge");
    assert.equal(plan.added, count);
    assert.deepEqual(turnIdsOf(plan.messages), pairs(range(1, 2 + count)));
    assert.equal(plan.messages[0], local[0], "known message objects are untouched");
    assert.deepEqual(server.log.map(r => r.limit), limits);
    assert.deepEqual(server.log[0], { before: null, limit: 6, poll: true, since: null });
    for (const r of server.log.slice(1)) { assert.equal(r.poll, undefined, "older pages are plain reads"); assert.equal(r.since, undefined); }
  });
}

test("a long absence keeps the draft, and tells the arrival, background and away logic what came", async () => {
  const store = createLineStore(), server = fakeServer(range(1, 2)), bg = { conversationId: "c1", turnId: "t5", reason: "dropped", at: Date.now() };
  server.append(...range(3, 10));
  store.update("bot:1", { conversationId: "c1", messages: range(1, 2).flatMap(turn), draft: "half-typed question", state: "ready", status: "ok", background: bg });
  const seen = {};
  const outcome = await syncLineOnce({
    cursor: createSyncCursor(), line: "bot:1", conversationId: "c1", fetchPage: server.fetchPage, getLine: () => store.get("bot:1"), expire: () => {},
    merge: tail => {
      const cur = store.get("bot:1"), plan = evaluateTail(cur, tail, "c1");
      if (plan.kind !== "merge") return plan.kind;
      seen.arrived = newTurnIds(cur.messages, plan.messages);
      seen.split = arrivalSplit({ arrived: seen.arrived, messages: plan.messages, ownTurnId: bg.turnId, background: cur.background });
      store.update("bot:1", { messages: plan.messages });
      if (seen.split.clearBackground) store.update("bot:1", { background: null, status: "" });
      return plan.kind;
    },
  });
  assert.equal(outcome, "ok");
  assert.deepEqual(seen.arrived, range(3, 10));
  assert.deepEqual(seen.split.away, ["t5"]);
  assert.deepEqual(seen.split.external, ["t3", "t4", "t6", "t7", "t8", "t9", "t10"]);
  assert.equal(seen.split.ownArrived, true);
  const line = store.get("bot:1");
  assert.equal(line.background, null);
  assert.equal(line.draft, "half-typed question");
  assert.equal(line.state, "ready");
  assert.deepEqual(turnIdsOf(line.messages), pairs(range(1, 10)));
});

test("a turn this tab streamed itself (known, newer) is an anchor: the turns missed before it are backfilled in order, nothing is duplicated", async () => {
  // This tab missed t3/t4 (a sync failed), then streamed its own turn t5; others wrote t6..t12 meanwhile.
  const local = [...range(1, 2).flatMap(turn), { role: "user", content: "mine" }, a("t5", "streamed")];
  const server = fakeServer(range(1, 12));
  const result = await syncConversation({ fetchPage: server.fetchPage, getLine: () => lineFor(local), conversationId: "c1" });
  assert.equal(result.outcome, "window");
  const plan = evaluateTail(lineFor(local), result.messages, "c1");
  assert.equal(plan.kind, "merge");
  assert.equal(plan.added, 9, "t3, t4 and t6..t12");
  assert.deepEqual(turnIdsOf(plan.messages), [...pairs(range(1, 4)), "-", "t5", ...pairs(range(6, 12))]);
  assert.equal(plan.messages.length, 24, "every turn is one question and one answer");
  assert.equal(plan.messages.filter(m => m.turn_id === "t5").length, 1);
  assert.equal(plan.messages.filter(m => m.content === "q-t5").length, 0, "the saved copy of the question is not added next to the local one");
  assert.equal(plan.messages[8], local[4], "the question sent here is kept as it is, in front of its answer");
  assert.equal(plan.messages[9], local[5], "the streamed answer is kept as it is");
  assert.equal(plan.messages[0], local[0]);
});

test("a local question still waiting is replaced by its saved turn when that turn is found on an older page", async () => {
  const local = [...turn("t1"), { role: "user", content: "hello" }], server = fakeServer(["t1"]);
  server.rows.push(u("t2", "hello"), a("t2"), ...range(3, 9).flatMap(turn));
  const result = await syncConversation({ fetchPage: server.fetchPage, getLine: () => lineFor(local), conversationId: "c1" });
  const plan = evaluateTail(lineFor(local), result.messages, "c1");
  assert.equal(plan.messages.filter(m => m.content === "hello").length, 1);
  assert.deepEqual(turnIdsOf(plan.messages), pairs(range(1, 9)));
});

test("an unchanged answer skips the merge, still lets the background banner expire, and sends the version back", async () => {
  const server = fakeServer(range(1, 2)), h = harness(server, lineFor(range(1, 2).flatMap(turn)));
  assert.equal(await h.run(), "ok");
  assert.equal(server.log[0].since, null, "nothing to send before a version was read");
  assert.equal(h.version(), server.version());
  assert.equal(await h.run(), "ok");
  assert.equal(server.log[1].since, server.version());
  assert.equal(server.log[1].poll, true);
  assert.deepEqual(h.kinds, ["noop"], "the second read was unchanged: no merge was even evaluated");
  assert.equal(h.expired, 1, "background expiry still runs on an unchanged answer");
  server.append("t3");
  assert.equal(await h.run(), "ok");
  assert.equal(server.log[2].since, "v4", "the old version goes out and the server answers with the page");
  assert.equal(h.merged, 1);
  assert.equal(h.version(), "v6");
  assert.deepEqual(turnIdsOf(h.line.messages), pairs(range(1, 3)));
});

test("an old backend (no version, no unchanged) is polled in full every time and never sent a version", async () => {
  const server = fakeServer(range(1, 2), { versioned: false }), h = harness(server, lineFor(range(1, 2).flatMap(turn)));
  await h.run(); server.append("t3"); await h.run(); await h.run();
  assert.equal(h.version(), null);
  assert.deepEqual(server.log.map(r => r.since), [null, null, null]);
  assert.equal(h.merged, 1);
  assert.deepEqual(turnIdsOf(h.line.messages), pairs(range(1, 3)));
  assert.equal(h.expired, 0);
});

test("an old backend still catches up over several pages", async () => {
  const server = fakeServer(range(1, 2), { versioned: false }), h = harness(server, lineFor(range(1, 2).flatMap(turn)));
  server.append(...range(3, 30));
  assert.equal(await h.run(), "ok");
  assert.deepEqual(turnIdsOf(h.line.messages), pairs(range(1, 30)));
  assert.equal(h.version(), null);
});

test("an `unchanged` nobody asked for is not believed", async () => {
  const fetchPage = async () => ({ unchanged: true, version: "v9", messages: [], hasMore: false, nextBefore: null });
  const result = await syncConversation({ fetchPage, getLine: () => lineFor(turn("t1")), conversationId: "c1", since: null });
  assert.equal(result.outcome, "ignored");
  const h = harness({ fetchPage }, lineFor(turn("t1")));
  assert.equal(await h.run(), "ignored");
  assert.equal(h.version(), null);
});

test("an unchanged answer for a line that went busy meanwhile is ignored and nothing is remembered", async () => {
  const server = fakeServer(range(1, 2)), h = harness(server, lineFor(range(1, 2).flatMap(turn)));
  await h.run();
  const before = h.version();
  assert.equal(await h.run({ fetchPage: async request => { const page = await server.fetchPage(request); h.line = { ...h.line, state: "sending" }; return page; } }), "ignored");
  assert.equal(h.expired, 0);
  assert.equal(h.version(), before, "the version is neither advanced nor cleared by an ignored reply");
});

test("a reset while the request is in the air (an answer started and ended) makes its version stale", async () => {
  const server = fakeServer(range(1, 2)), h = harness(server, lineFor(range(1, 2).flatMap(turn)));
  await h.run();
  const stale = request => server.fetchPage(request).then(page => { h.cursor.reset("bot:1"); return page; });
  assert.equal(await h.run({ fetchPage: stale }), "ignored", "an unchanged answer that predates the reset is not trusted");
  assert.equal(h.version(), null);
  server.append("t3");
  assert.equal(await h.run({ fetchPage: stale }), "ok", "a window is still merged (merging is by turn id) ...");
  assert.deepEqual(turnIdsOf(h.line.messages), pairs(range(1, 3)));
  assert.equal(h.version(), null, "... but its version is not kept");
  assert.equal(await h.run(), "ok");
  assert.equal(h.version(), server.version());
});

test("a reply for another conversation or a busy line moves no version", async () => {
  const server = fakeServer(range(1, 3)), local = range(1, 2).flatMap(turn);
  for (const patch of [{ conversationId: "c2" }, { state: "sending" }, { state: "testing" }, { state: "restoring" }, { restoring: true }]) {
    const h = harness(server, lineFor(local, patch));
    assert.equal(await h.run(), "ignored", JSON.stringify(patch));
    assert.equal(h.version(), null);
    assert.equal(h.line.messages, local);
  }
});

test("a turn still without its answer is not merged and its version is not kept, so the next poll sees it", async () => {
  const server = fakeServer(range(1, 2)), h = harness(server, lineFor(range(1, 2).flatMap(turn)));
  server.rows.push(u("t3"));                                  // written elsewhere, answer not saved yet
  assert.equal(await h.run(), "ok");
  assert.equal(h.merged, 0);
  assert.equal(h.version(), null);
  server.rows.push(a("t3"));
  assert.equal(await h.run(), "ok");
  assert.equal(server.log[1].since, null, "no version, so the server cannot answer unchanged");
  assert.deepEqual(turnIdsOf(h.line.messages), pairs(range(1, 3)));
  assert.equal(h.version(), server.version());
});

test("an answer's number check landing is merged and the version moves", async () => {
  const server = fakeServer(range(1, 2)), h = harness(server, lineFor(range(1, 2).flatMap(turn)));
  await h.run();
  server.rows[3] = { ...server.rows[3], reconciliation: { version: 1, figures: 1, flagged: [] } }; server.rows.push();
  server.rev = 1; server.version = () => `v${server.rows.length}.${server.rev}`;
  assert.equal(await h.run(), "ok");
  assert.ok(h.line.messages[3].reconciliation);
  assert.equal(h.version(), server.version());
});

test("a cursor that does not move, an empty page, a history without the turn, or too many pages: nothing merged, no version", async () => {
  const local = turn("t1");
  const scripts = {
    stalled: [{ messages: turn("t9"), hasMore: true, nextBefore: 10 }, { messages: turn("t8"), hasMore: true, nextBefore: 10 }, { messages: turn("t7"), hasMore: true, nextBefore: 4 }],
    empty: [{ messages: turn("t9"), hasMore: true, nextBefore: 10 }, { messages: [], hasMore: true, nextBefore: 4 }],
    "no-anchor": [{ messages: turn("t9"), hasMore: true, nextBefore: 10 }, { messages: turn("t8"), hasMore: false, nextBefore: null }],
    "missing-cursor": [{ messages: turn("t9"), hasMore: true, nextBefore: null }],
    limit: [{ messages: turn("t9"), hasMore: true, nextBefore: 10 }, { messages: turn("t8"), hasMore: true, nextBefore: 8 }, { messages: turn("t7"), hasMore: true, nextBefore: 6 }],
  };
  const reasons = { stalled: "stalled", empty: "stalled", "no-anchor": "no-anchor", "missing-cursor": "no-anchor", limit: "limit" };
  for (const [name, pages] of Object.entries(scripts)) {
    let calls = 0;
    const fetchPage = async () => pages[calls++];
    const result = await syncConversation({ fetchPage, getLine: () => lineFor(local), conversationId: "c1", maxPages: 1 });
    // `limit` is the only script that needs the cap; the others stop on their own reason first (the cap is 1 page here, so stalled needs a 2nd page to be seen).
    if (name === "stalled") continue;
    assert.equal(result.outcome, "failed", name);
    assert.equal(result.reason, name === "limit" ? "limit" : reasons[name], name);
  }
  for (const name of ["stalled", "empty", "no-anchor", "missing-cursor"]) {
    let calls = 0;
    const fetchPage = async () => scripts[name][calls++];
    const h = harness({ fetchPage }, lineFor(local));
    assert.equal(await h.run(), "failed", name);
    assert.equal(h.merged, 0, name);
    assert.equal(h.line.messages, local, name);
    assert.equal(h.version(), null, name);
  }
  let calls = 0;
  const result = await syncConversation({ fetchPage: async () => scripts.stalled[calls++], getLine: () => lineFor(local), conversationId: "c1" });
  assert.deepEqual([result.outcome, result.reason, calls], ["failed", "stalled", 2], "it gives up as soon as the cursor stands still");
});

test("the number of older pages is capped", async () => {
  let calls = 0;
  const fetchPage = async () => { calls += 1; return { messages: turn(`t${100 - calls}`), hasMore: true, nextBefore: 1000 - calls }; };
  const result = await syncConversation({ fetchPage, getLine: () => lineFor(turn("t1")), conversationId: "c1", maxPages: 3 });
  assert.deepEqual([result.outcome, result.reason, calls], ["failed", "limit", 4]);
});

test("races: stale, aborted, busy or reopened while older pages are read", async () => {
  const pages = [{ messages: turn("t9"), hasMore: true, nextBefore: 10 }, { messages: turn("t8"), hasMore: true, nextBefore: 6 }, { messages: turn("t1"), hasMore: false, nextBefore: null }];
  const run = async ({ onFetch = () => {}, isCurrent, getLine }) => {
    let calls = 0;
    const result = await syncConversation({ fetchPage: async () => { const page = pages[calls++]; onFetch(calls); return page; }, getLine, conversationId: "c1", isCurrent });
    return { result, calls };
  };
  let out = await run({ getLine: () => lineFor(turn("t1")), isCurrent: () => false });
  assert.deepEqual([out.result.outcome, out.calls], ["ignored", 1], "no older page is asked for once the answer is not wanted");
  let fetched = 0;
  out = await run({ getLine: () => lineFor(turn("t1")), onFetch: n => { fetched = n; }, isCurrent: () => fetched < 2 });
  assert.deepEqual([out.result.outcome, out.calls], ["ignored", 2]);
  let line = lineFor(turn("t1"));
  out = await run({ getLine: () => line, onFetch: n => { if (n === 2) line = { ...line, state: "sending" }; } });
  assert.deepEqual([out.result.outcome, out.calls], ["ignored", 2], "the line began to answer: stop reading, merge nothing");
  line = lineFor(turn("t1"));
  out = await run({ getLine: () => line, onFetch: n => { if (n === 2) line = { ...line, conversationId: "c2" }; } });
  assert.deepEqual([out.result.outcome, out.calls], ["ignored", 2], "the line shows another conversation now");
  await assert.rejects(syncConversation({ fetchPage: async request => { if (request.before !== null) throw new DOMException("aborted", "AbortError"); return pages[0]; }, getLine: () => lineFor(turn("t1")), conversationId: "c1" }), { name: "AbortError" });
  await assert.rejects(syncConversation({ fetchPage: async () => { throw new Error("offline"); }, getLine: () => lineFor(turn("t1")), conversationId: "c1" }), /offline/);
});

test("a stale, aborted or failed older page moves no version and merges nothing", async () => {
  const server = fakeServer(range(1, 2)), h = harness(server, lineFor(range(1, 2).flatMap(turn)));
  server.append(...range(3, 20));
  let calls = 0;
  const flaky = request => { calls += 1; if (calls === 2) throw new TypeError("network"); return server.fetchPage(request); };
  await assert.rejects(h.run({ fetchPage: flaky }), TypeError);
  assert.equal(h.merged, 0);
  assert.equal(h.version(), null);
  assert.equal(await h.run(), "ok", "the next poll starts over and completes");
  assert.deepEqual(turnIdsOf(h.line.messages), pairs(range(1, 20)));
});

test("the sync cursor: per line and conversation, moved only with a live token, with a non-empty string", () => {
  const cursor = createSyncCursor(), first = cursor.begin("a", "c1");
  assert.equal(first.since, null);
  assert.equal(cursor.commit(first, "v1"), true);
  assert.equal(cursor.begin("a", "c1").since, "v1");
  assert.equal(cursor.begin("a", "c2").since, null, "another conversation");
  assert.equal(cursor.begin("b", "c1").since, null, "another line");
  const stale = cursor.begin("a", "c1");
  cursor.reset("a");
  assert.equal(cursor.valid(stale), false);
  assert.equal(cursor.commit(stale, "v2"), false);
  assert.equal(cursor.begin("a", "c1").since, null);
  const live = cursor.begin("a", "c1");
  for (const bad of ["", null, undefined, 5]) assert.equal(cursor.commit(live, bad), false);
  assert.equal(cursor.begin("a", "c1").since, null);
  cursor.commit(live, "v3"); cursor.commit(cursor.begin("b", "c1"), "v4");
  cursor.reset();
  assert.deepEqual([cursor.begin("a", "c1").since, cursor.begin("b", "c1").since], [null, null]);
});

test("the version of one conversation is never sent for another on the same line", async () => {
  const server = fakeServer(range(1, 2)), cursor = createSyncCursor();
  const run = (conversationId, line) => syncLineOnce({ cursor, line: "bot:1", conversationId, fetchPage: server.fetchPage, getLine: () => line, merge: tail => evaluateTail(line, tail, conversationId).kind, expire: () => {} });
  await run("c1", lineFor(range(1, 2).flatMap(turn)));
  await run("c2", lineFor(range(1, 2).flatMap(turn), { conversationId: "c2" }));
  assert.deepEqual(server.log.map(r => r.since), [null, null]);
});

// ---- wiring (source checks, like the other provider tests) -------------------------------------------------------------------

const source = name => readFileSync(new URL(`../src/${name}`, import.meta.url), "utf8");

test("restoreAgentChat forwards poll / since only on request and honours unchanged only for a poll", () => {
  const api = source("api/conversations.ts");
  assert.match(api, /if \(poll\?\.poll\) \{ params\.set\("poll", "true"\); if \(poll\.since\) params\.set\("since", poll\.since\); \}/);
  assert.match(api, /const unchanged = Boolean\(poll\?\.poll\) && data\.unchanged === true/);
  assert.match(api, /limit=20, poll\?: RestorePoll\)/, "the signature stays compatible: poll is a new, last, optional argument");
  assert.equal((api.match(/params\.set\("poll"/g) ?? []).length, 1);
});

test("the provider asks for poll / since only in syncLine, which the live poll and the sync before a send share", () => {
  const provider = source("app/chat/ChatSessionProvider.tsx");
  assert.equal((provider.match(/poll: true/g) ?? []).length, 1);
  assert.equal((provider.match(/syncLine\(/g) ?? []).length, 3, "its definition, the poll and syncBeforeSend");
  assert.match(provider, /restoreAgentChat\(target, signal, true, before, limit, poll \? \{ poll: true, since \} : undefined\)/);
  assert.match(provider, /patch\.state !== undefined \|\| patch\.restoring !== undefined \|\| patch\.conversationId !== undefined\) syncCursor\.current\.reset\(line\)/);
  assert.match(provider, /syncCursor\.current\.reset\(prev\);syncCursor\.current\.reset\(line\)/);
  assert.match(provider, /else expireBackground\(line, target\);/);
  assert.match(provider, /后台那一轮一直没有结果出现，可能已被中断；需要的话可以再发一次。/);
});
