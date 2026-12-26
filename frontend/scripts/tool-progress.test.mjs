import assert from "node:assert/strict";
import test from "node:test";
import { recordToolProgress, recordToolStart, toolProgressRows, toolProgressText } from "../src/tool-progress.mjs";

const trace = (...items) => items.map(([call_id, name, status = "running"]) => ({ call_id, name, status }));

test("a tool_progress event sets that call's state and seconds, once per call_id", () => {
  let p = recordToolStart({}, "c1", 1000);
  p = recordToolProgress(p, { call_id: "c1", name: "search", elapsed_ms: 1800, status: "ready" });
  const same = recordToolProgress(p, { call_id: "c1", name: "search", elapsed_ms: 1800, status: "ready" });
  assert.equal(same, p);
  assert.deepEqual(Object.keys(p), ["c1"]);
  assert.equal(p.c1.state, "ready");
  assert.equal(p.c1.elapsedMs, 1800);
});

test("unusable progress events change nothing", () => {
  const p = { c1: { startedAt: 1 } };
  assert.equal(recordToolProgress(p, null), p);
  assert.equal(recordToolProgress(p, { call_id: "c1", elapsed_ms: 5, status: "running" }), p);
  assert.equal(recordToolProgress(p, { call_id: "c1", elapsed_ms: -1, status: "ready" }), p);
  assert.equal(recordToolProgress(p, { call_id: "c1", elapsed_ms: "x", status: "ready" }), p);
  assert.equal(recordToolProgress(p, { elapsed_ms: 5, status: "ready" }), p);
  assert.equal(recordToolStart(p, "c1", 99), p);
});

test("rows: one per running lookup; a lookup that has its result has none", () => {
  let p = recordToolStart(recordToolStart({}, "a", 1000), "b", 1000);
  p = recordToolProgress(p, { call_id: "a", elapsed_ms: 2500, status: "ready" });
  const rows = toolProgressRows(trace(["a", "search_docs"], ["b", "search_docs"], ["c", "search_docs", "complete"]), p, 4000);
  assert.deepEqual(rows.map(r => [r.id, r.state, r.elapsedMs]), [["a", "ready", 2500], ["b", "running", 3000]]);
  const after = toolProgressRows(trace(["a", "search_docs", "complete"], ["b", "search_docs"]), p, 4000);
  assert.deepEqual(after.map(r => r.id), ["b"]);
});

test("rows: kernel tools and repeated call ids are not rows; a failed read says failed", () => {
  let p = recordToolProgress({}, { call_id: "x", elapsed_ms: 900, status: "failed" });
  const rows = toolProgressRows(trace(["k", "plan"], ["x", "search_docs"], ["x", "search_docs"]), p, 0);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].state, "failed");
  assert.equal(toolProgressRows(undefined, undefined, 0).length, 0);
});

test("a progress event that arrives after the result changes no row", () => {
  const p = recordToolProgress({}, { call_id: "a", elapsed_ms: 100, status: "ready" });
  assert.deepEqual(toolProgressRows(trace(["a", "search_docs", "complete"]), p, 0), []);
});

test("text: label, state, seconds; seconds left out when unknown", () => {
  const row = { id: "a", label: "资料检索", state: "running", elapsedMs: 1200 };
  assert.equal(toolProgressText(row, "1.2"), "资料检索 · 查询中 · 1.2 秒");
  assert.equal(toolProgressText({ ...row, state: "failed" }, ""), "资料检索 · 没取到");
  assert.equal(toolProgressText({ ...row, state: "ready" }, "2.0", text => `[${text}]`), "[资料检索] · [已取回，整理中] · 2.0 [秒]");
});
