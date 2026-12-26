import assert from "node:assert/strict";
import test from "node:test";
import { evaluateTail, mergeNewTurns, syncConversation, LIVE_LIMIT } from "../src/chat-sync.mjs";

const u = (turn_id, content = `q-${turn_id}`) => ({ role: "user", content, turn_id });
const a = (turn_id, content = `a-${turn_id}`) => ({ role: "assistant", content, turn_id });
const turn = id => [u(`t${id}`), a(`t${id}`)];
const turns = (...ids) => ids.flatMap(turn);
const range = (from, to) => Array.from({ length: to - from + 1 }, (_, i) => from + i);
const ids = messages => messages.map(m => m.turn_id ?? "-");
const turnIds = messages => [...new Set(messages.map(m => m.turn_id).filter(Boolean))];
const expectIds = list => list.map(n => `t${n}`);

/**
 * A server holding `history` (oldest first); `fetchPage` answers like the messages endpoint: `limit` counts whole turns (distinct turn_ids),
 * not messages, and the page is the newest `limit` turns before an index cursor (the index of the first message of the page just read).
 */
function server(history) {
  const calls = [];
  return {
    calls,
    async fetchPage(request) {
      calls.push(request);
      const end = request.before ?? history.length, seen = new Set();
      let start = end;
      while (start > 0) {
        const id = history[start - 1].turn_id;
        if (id && !seen.has(id)) { if (seen.size >= request.limit) break; seen.add(id); }
        start -= 1;
      }
      return { messages: history.slice(start, end), hasMore: start > 0, nextBefore: start, version: "v1" };
    },
  };
}
const lineOf = messages => ({ state: "idle", restoring: false, conversationId: "c1", messages });
const sync = (history, local, extra = {}) => {
  const s = server(history);
  return { s, run: () => syncConversation({ fetchPage: s.fetchPage, getLine: () => lineOf(local), conversationId: "c1", ...extra }) };
};
async function catchUp(history, local, extra) {
  const { s, run } = sync(history, local, extra);
  const result = await run();
  assert.equal(result.outcome, "window", JSON.stringify(result));
  return { s, result, plan: evaluateTail(lineOf(local), result.messages, "c1") };
}

for (const hole of [5, 6, 7, 120]) {
  test(`middle gap of ${hole} turns written elsewhere while offline is filled in server order`, async () => {
    const newest = hole + 1, local = turns(0, newest);
    const { s, result, plan } = await catchUp(turns(...range(0, newest)), local);
    assert.ok(result.pages >= 1, "older pages were read");
    assert.equal(plan.kind, "merge");
    assert.equal(plan.added, hole);
    assert.deepEqual(turnIds(plan.messages), expectIds(range(0, newest)));
    assert.equal(plan.messages.length, (newest + 1) * 2, "every turn exactly once, both sides");
    assert.deepEqual([plan.messages[0], plan.messages[1]], local.slice(0, 2), "the oldest local objects are untouched");
    assert.deepEqual(plan.messages.slice(-2), local.slice(2));
    assert.equal(plan.messages.at(-1), local.at(-1), "object identity of the newest local message is kept");
    assert.equal(plan.messages[0], local[0]);
    assert.equal(s.calls[0].poll, true);
    assert.ok(s.calls.slice(1).every(c => !c.poll && c.since === undefined && c.before !== null), "older pages are plain reads");
  });
}

test("the four-turn window of the report: local [0, 8], newest page holds the tail, the older page holds 0..2", async () => {
  const { plan } = await catchUp(turns(...range(0, 8)), turns(0, 8));
  assert.equal(plan.kind, "merge");
  assert.deepEqual(turnIds(plan.messages), expectIds(range(0, 8)));
});

test("a newest local turn with no turn_id on its user message (sent here) keeps its pair and local objects", async () => {
  const sentHere = { role: "user", content: "最后一个问题" }, streamed = a("t8", "本地流式回答");
  const local = [...turn(0), sentHere, streamed];
  const { plan } = await catchUp([...turns(...range(0, 7)), u("t8", "最后一个问题"), a("t8", "保存的回答")], local);
  assert.equal(plan.kind, "merge");
  assert.deepEqual(turnIds(plan.messages), expectIds(range(0, 8)));
  assert.equal(plan.messages.length, 18, "the sent-here user message is not duplicated by the server copy");
  assert.equal(plan.messages.at(-2), sentHere);
  assert.equal(plan.messages.at(-1), streamed);
  assert.deepEqual(ids(plan.messages.slice(-4, -2)), ["t7", "t7"], "the missing turns sit before the pair, not inside it");
});

test("local-only messages stay and keep their relative order", async () => {
  const note = { role: "assistant", content: "本地提示：连接已恢复" };
  const local = [...turn(0), note, ...turn(8)];
  const { plan } = await catchUp(turns(...range(0, 8)), local);
  assert.equal(plan.kind, "merge");
  assert.equal(plan.messages.filter(m => m === note).length, 1);
  assert.ok(plan.messages.indexOf(note) > plan.messages.indexOf(local[1]));
  assert.ok(plan.messages.indexOf(note) < plan.messages.indexOf(local[3]), "still before the turn that followed it");
  assert.deepEqual(turnIds(plan.messages), expectIds(range(0, 8)));
});

test("holes between several shared turns are each filled and fresh turns after the last are appended", async () => {
  const local = turns(0, 4, 8);
  const { plan } = await catchUp(turns(...range(0, 10)), local);
  assert.equal(plan.kind, "merge");
  assert.equal(plan.added, 8, "six missing in between and two fresh");
  assert.deepEqual(turnIds(plan.messages), expectIds(range(0, 10)));
  for (const m of local) assert.ok(plan.messages.includes(m));
});

test("turns older than the oldest local turn are never imported", async () => {
  const local = turns(5, 9);
  const { plan } = await catchUp(turns(...range(0, 9)), local);
  assert.equal(plan.kind, "merge");
  assert.deepEqual(turnIds(plan.messages), expectIds(range(5, 9)));
  assert.equal(mergeNewTurns(local, turns(...range(0, 9))).gap, false, "a window reaching the oldest local turn is enough");
});

test("a window that does not reach the oldest local turn is a gap, even when it shares a newer turn", () => {
  const local = turns(0, 8);
  const result = mergeNewTurns(local, turns(...range(3, 8)));
  assert.equal(result.gap, true);
  assert.equal(result.messages, local);
  assert.equal(evaluateTail(lineOf(local), turns(...range(3, 8)), "c1").kind, "gap");
});

test("nothing is skipped when the newest turns are all this tab has seen: one request, no older pages", async () => {
  for (const local of [turns(8), turns(7, 8)]) {
    const { s, result, plan } = await catchUp(turns(...range(0, 8)), local);
    assert.equal(s.calls.length, 1);
    assert.equal(result.pages, 0);
    assert.equal(plan.kind, "noop");
  }
});

test("a tail that starts at the local oldest turn and has no hole does not load the history", async () => {
  const local = turns(6, 7, 8);
  const { s, plan } = await catchUp(turns(...range(0, 8)), local);
  assert.equal(s.calls.length, 1, "the newest page already reaches turn 6");
  assert.equal(s.calls[0].limit, LIVE_LIMIT);
  assert.equal(plan.kind, "noop");
});

test("a long contiguous local history whose newest six turns are known costs one poll, with or without one fresh turn", async () => {
  const local = turns(...range(0, 199));
  const same = await catchUp(turns(...range(0, 199)), local);
  assert.equal(same.s.calls.length, 1, "the 200-turn history is not read back");
  assert.equal(same.s.calls[0].limit, LIVE_LIMIT);
  assert.equal(same.result.pages, 0);
  assert.equal(same.result.messages.length, LIVE_LIMIT * 2, "the page holds the newest six whole turns");
  assert.equal(same.plan.kind, "noop");
  const fresh = await catchUp(turns(...range(0, 200)), local);
  assert.equal(fresh.s.calls.length, 1);
  assert.equal(fresh.plan.kind, "merge");
  assert.equal(fresh.plan.added, 1);
  assert.equal(fresh.plan.messages.length, 402);
  assert.equal(fresh.plan.messages[0], local[0]);
  assert.deepEqual(turnIds(fresh.plan.messages.slice(-4)), expectIds([199, 200]));
});

test("a fresh turn written elsewhere is still appended from the newest page alone", async () => {
  const { s, plan } = await catchUp(turns(...range(0, 9)), turns(7, 8));
  assert.equal(s.calls.length, 1);
  assert.equal(plan.kind, "merge");
  assert.equal(plan.added, 1);
  assert.deepEqual(turnIds(plan.messages), expectIds([7, 8, 9]));
});

test("an empty line still takes the newest page without reading older ones", async () => {
  const { s, result } = await catchUp(turns(...range(0, 8)), []);
  assert.equal(s.calls.length, 1);
  assert.equal(result.pages, 0);
});

test("a number check that landed on a shared turn is still taken while the hole is filled", async () => {
  const check = { version: 1, figures: 2, flagged: [] };
  const history = turns(...range(0, 8));
  history[1] = { ...history[1], reconciliation: check };
  const { plan } = await catchUp(history, turns(0, 8));
  assert.equal(plan.kind, "merge");
  assert.deepEqual(plan.messages[1].reconciliation, check);
});

test("aborted while reading older pages: nothing is returned for the caller to apply", async () => {
  const local = turns(0, 8);
  let current = true;
  const s = server(turns(...range(0, 8)));
  const result = await syncConversation({
    fetchPage: async request => { const page = await s.fetchPage(request); if (request.before !== null) current = false; return page; },
    getLine: () => lineOf(local), conversationId: "c1", isCurrent: () => current,
  });
  assert.deepEqual(result, { outcome: "ignored", reason: "stale" });
  assert.equal(local.length, 4);
});

test("the line turning busy while older pages load ignores the answer", async () => {
  let busy = false;
  const s = server(turns(...range(0, 8)));
  const result = await syncConversation({
    fetchPage: async request => { if (request.before !== null) busy = true; return s.fetchPage(request); },
    getLine: () => ({ ...lineOf(turns(0, 8)), state: busy ? "sending" : "idle" }), conversationId: "c1",
  });
  assert.equal(result.outcome, "ignored");
});

test("no progress: a cursor that does not move fails as stalled and merges nothing", async () => {
  const history = turns(...range(0, 8));
  const result = await syncConversation({
    fetchPage: async request => request.before === null
      ? { messages: history.slice(-LIVE_LIMIT), hasMore: true, nextBefore: 10 }
      : { messages: history.slice(6, 10), hasMore: true, nextBefore: 10 },
    getLine: () => lineOf(turns(0, 8)), conversationId: "c1",
  });
  assert.equal(result.outcome, "failed");
  assert.equal(result.reason, "stalled");
});

test("history that never reaches the oldest local turn fails as no-anchor; the page limit fails as limit", async () => {
  const { run } = sync(turns(...range(1, 8)), turns(0, 8));
  const result = await run();
  assert.deepEqual([result.outcome, result.reason], ["failed", "no-anchor"]);
  const limited = await sync(turns(...range(0, 120)), turns(0, 120), { maxPages: 1 }).run();
  assert.deepEqual([limited.outcome, limited.reason, limited.pages], ["failed", "limit", 1]);
});

test("an unchanged answer and a first-page overlap still behave as before", async () => {
  const s = { fetchPage: async () => ({ unchanged: true, version: "v2", messages: [] }) };
  const result = await syncConversation({ fetchPage: s.fetchPage, getLine: () => lineOf(turns(0)), conversationId: "c1", since: "v1" });
  assert.deepEqual(result, { outcome: "unchanged", version: "v2" });
  const { plan } = await catchUp(turns(0, 1, 2), turns(0, 1));
  assert.equal(plan.added, 1);
});
