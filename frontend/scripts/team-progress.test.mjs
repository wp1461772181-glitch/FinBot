import assert from "node:assert/strict";
import test from "node:test";
import { NOTE_MAX, SYMBOL_PATTERN, alternates, botName, controlBody, errorSummary, filterNotes, liveNames, memberRows, noteDraft, noteOrigin, progressCounts, runActions, runState, scheduleView, stageRows } from "../src/app/teams/team-progress.mjs";

const A = "11111111-1111-4111-8111-111111111111";
const B = "22222222-2222-4222-8222-222222222222";
const C = "33333333-3333-4333-8333-333333333333";
const job = (id, bot_id, round, status, extra = {}) => ({ id, bot_id, round, assignment: `任务${id}`, status, error: "", ...extra });
const room = (run, extra = {}) => ({
  id: "r1", host_id: A, temporary: false,
  members: [{ bot_id: A, role: "主持" }, { bot_id: B, role: "财务分析" }, { bot_id: C, role: "风控" }],
  messages: [{ id: "m1", bot_id: B, author: "财务官", text: "毛利率\n连续三个季度走低", kind: "report" }],
  notes: [], schedule: { kind: "off", symbol: "", threshold: null, hour: 8, weekday: 0, instruction: "" }, last_trigger_at: null,
  run, ...extra,
});
const run = (status, tasks, extra = {}) => ({ id: "run1", status, mode: "host", rounds: 2, round: 1, question: "q", targets: [], tasks, calls: 3, error: "", ...extra });
const bots = [{ id: A, name: "小主" }, { id: B, name: "小财" }];

test("run states: every status has a kind and Chinese phrase, unknown falls back to queued", () => {
  assert.deepEqual(["queued", "running", "paused", "stopped", "complete", "partial", "failed"].map((s) => runState(s).phrase), ["排队中", "进行中", "已暂停", "已停止", "已完成", "部分完成", "失败"]);
  assert.equal(runState("x").phrase, "排队中");
  assert.equal(runState("running").kind, "progress");
  assert.equal(runState("failed").kind, "failure");
});

test("counts: tasks by status and the share that has ended", () => {
  const counts = progressCounts(run("running", [job("a", A, 1, "complete"), job("b", B, 1, "failed"), job("c", C, 1, "running"), job("d", C, 2, "queued")]));
  assert.deepEqual(counts, { total: 4, queued: 1, running: 1, complete: 1, failed: 1, stopped: 0, percent: 50 });
  assert.equal(progressCounts(null).percent, 0);
  assert.equal(progressCounts(run("queued", [job("a", A, 1, "weird")])).queued, 1);
});

test("actions: pause only while moving, resume only when paused, summarize needs a finished job", () => {
  const some = [job("a", A, 1, "complete")];
  assert.deepEqual(runActions(run("running", some)), { pause: true, resume: false, stop: true, summarize: true });
  assert.deepEqual(runActions(run("paused", some)), { pause: false, resume: true, stop: true, summarize: true });
  assert.deepEqual(runActions(run("running", [job("a", A, 1, "running")])), { pause: true, resume: false, stop: true, summarize: false });
  assert.deepEqual(runActions(run("complete", some)), { pause: false, resume: false, stop: false, summarize: false });
  assert.equal(runActions(run("partial", some)).summarize, true);
  assert.deepEqual(runActions(null), { pause: false, resume: false, stop: false, summarize: false });
});

test("control body carries the run id and only the ids given", () => {
  assert.deepEqual(controlBody("pause", { id: "run1" }), { action: "pause", run_id: "run1" });
  assert.deepEqual(controlBody("retry", { id: "run1" }, { task_id: "t1" }), { action: "retry", run_id: "run1", task_id: "t1" });
  assert.deepEqual(controlBody("retry", { id: "run1" }, { task_id: "t1", bot_id: B }), { action: "retry", run_id: "run1", task_id: "t1", bot_id: B });
});

test("names: the owner's bot list, then the frozen author, then a note that the member is gone", () => {
  const r = room(null);
  assert.equal(botName(B, bots, r), "小财");
  assert.equal(botName(B, [], r), "财务官");
  assert.equal(botName(C, [], r), "已移除的成员");
});

test("members: role, host mark and the state in the current round", () => {
  const r = room(run("running", [job("a", A, 1, "complete"), job("b", B, 1, "running"), job("c", B, 1, "failed"), job("d", C, 2, "queued")], { round: 1 }));
  const rows = memberRows(r, bots);
  assert.deepEqual(rows.map((m) => [m.name, m.role, m.host, m.status]), [["小主", "主持", true, "complete"], ["小财", "财务分析", false, "running"], ["已移除的成员", "风控", false, "idle"]]);
  assert.equal(rows[2].phrase, "待命");
  assert.deepEqual(memberRows(room(null), bots).map((m) => m.status), ["idle", "idle", "idle"]);
});

test("stages: jobs group by round in order, the current round is marked, a failure gets a summary", () => {
  const r = room(run("running", [job("c", C, 2, "queued"), job("a", A, 1, "complete"), job("b", B, 1, "failed", { error: "HTTP 429 rate limit exceeded" })], { round: 2 }));
  const stages = stageRows(r, bots);
  assert.deepEqual(stages.map((s) => [s.round, s.opening, s.current, s.jobs.length]), [[1, true, false, 2], [2, false, true, 1]]);
  const failed = stages[0].jobs.find((j) => j.id === "b");
  assert.equal(failed.name, "小财");
  assert.equal(failed.role, "财务分析");
  assert.equal(failed.error.title, "模型请求过于频繁");
  assert.equal(stages[0].jobs.find((j) => j.id === "a").error, null);
  assert.deepEqual(stageRows(room(null), bots), []);
});

test("live names: who is speaking, else who is next, each once", () => {
  assert.deepEqual(liveNames(room(run("running", [job("a", A, 1, "running"), job("b", A, 1, "running"), job("c", B, 1, "queued")])), bots), { running: true, names: ["小主"] });
  assert.deepEqual(liveNames(room(run("running", [job("a", A, 1, "complete"), job("c", B, 1, "queued")])), bots), { running: false, names: ["小财"] });
  assert.deepEqual(liveNames(room(null), bots), { running: false, names: [] });
});

test("errors: usual causes get a short title, long text is cut to one line, empty is said plainly", () => {
  assert.equal(errorSummary("Request timed out after 60s").title, "响应超时");
  assert.equal(errorSummary("401 Unauthorized").title, "模型或密钥不可用");
  assert.equal(errorSummary("bot not found").title, "成员或资料已不可用");
  assert.equal(errorSummary("insufficient quota").title, "额度不足");
  assert.equal(errorSummary("odd\n  failure").detail, "odd failure");
  assert.equal(errorSummary("odd failure").title, "未能完成");
  assert.deepEqual(errorSummary(""), { title: "未能完成，原因未记录", detail: "" });
  const long = errorSummary("x".repeat(500)).detail;
  assert.equal(long.length, 161);
  assert.ok(long.endsWith("…"));
});

test("alternates: every current member except the failed bot", () => {
  assert.deepEqual(alternates(room(null), bots, { bot_id: B }).map((m) => m.bot_id), [A, C]);
  assert.deepEqual(alternates(null, bots, { bot_id: B }), []);
});

test("schedule: off by default, temporary never triggers, each kind carries its parts", () => {
  assert.equal(scheduleView(room(null)).kind, "off");
  assert.equal(scheduleView(room(null)).active, false);
  const temp = scheduleView(room(null, { temporary: true, schedule: { kind: "daily", hour: 9, weekday: 0, symbol: "", threshold: null, instruction: "" } }));
  assert.deepEqual([temp.kind, temp.active], ["temporary", false]);
  const weekly = scheduleView(room(null, { schedule: { kind: "weekly", hour: 7, weekday: 6, symbol: " aapl ", threshold: null, instruction: " 看财报 " }, last_trigger_at: "2026-12-30T01:00:00Z" }));
  assert.deepEqual([weekly.kind, weekly.active, weekly.time, weekly.weekday, weekly.symbol, weekly.instruction, weekly.last], ["weekly", true, "07:00", "周日", "aapl", "看财报", "2026-12-30T01:00:00Z"]);
  const price = scheduleView(room(null, { schedule: { kind: "price_above", hour: 99, weekday: -3, symbol: "X", threshold: 12.5, instruction: "" } }));
  assert.deepEqual([price.time, price.weekday, price.threshold], ["23:00", "周一", 12.5]);
});

test("notes: search by symbol or text, every word must match, newest first", () => {
  const notes = [
    { id: "1", text: "毛利率下滑", symbol: "AAPL", message_id: null, created_at: "2026-12-01T00:00:00Z" },
    { id: "2", text: "估值偏高 aapl", symbol: "", message_id: null, created_at: "2026-12-03T00:00:00Z" },
    { id: "3", text: "现金流稳健", symbol: "600519", message_id: "m1", created_at: "2026-12-02T00:00:00Z" },
  ];
  assert.deepEqual(filterNotes(notes, "").map((n) => n.id), ["2", "3", "1"]);
  assert.deepEqual(filterNotes(notes, "aapl").map((n) => n.id), ["2", "1"]);
  assert.deepEqual(filterNotes(notes, "AAPL 毛利").map((n) => n.id), ["1"]);
  assert.deepEqual(filterNotes(notes, "600519").map((n) => n.id), ["3"]);
  assert.deepEqual(filterNotes(notes, "没有"), []);
  assert.deepEqual(filterNotes(undefined, "x"), []);
});

test("note origin: the quoted message with a one-line excerpt, or a plain 'gone'", () => {
  const r = room(null);
  assert.equal(noteOrigin(r, { message_id: null }), null);
  assert.deepEqual(noteOrigin(r, { message_id: "m1" }), { id: "m1", found: true, author: "财务官", excerpt: "毛利率 连续三个季度走低" });
  assert.deepEqual(noteOrigin(r, { message_id: "zz" }), { id: "zz", found: false, author: "", excerpt: "" });
  const long = noteOrigin(room(null, { messages: [{ id: "m9", author: "a", text: "字".repeat(300) }] }), { message_id: "m9" }).excerpt;
  assert.equal(Array.from(long).length, 121);
});

test("note draft: trimmed text 1..3000, symbol upper-cased and empty or a US ticker, message_id null", () => {
  assert.deepEqual(noteDraft("  结论  ", " aapl "), { ok: true, error: "", length: 2, body: { text: "结论", symbol: "AAPL", message_id: null } });
  assert.equal(noteDraft("   ", "").ok, false);
  assert.equal(noteDraft("   ", "").error, "请先写下要保存的内容");
  assert.equal(noteDraft("a".repeat(NOTE_MAX), "").ok, true);
  assert.deepEqual([noteDraft("a".repeat(NOTE_MAX + 1), "").ok, noteDraft("a".repeat(NOTE_MAX + 1), "").error], [false, "内容过长"]);
  assert.equal(noteDraft("字".repeat(NOTE_MAX), "").ok, true);
  assert.equal(noteDraft(undefined, undefined).ok, false);
});

test("note symbol: same rule as the note API, [A-Z]{1,5}([.-][A-Z]{1,2})? or empty", () => {
  for (const good of ["", "A", "AAPL", "GOOGL", "brk.b", "BF-B", "ABCDE.AB"]) assert.equal(noteDraft("x", good).ok, true, good);
  assert.equal(noteDraft("x", "brk.b").body.symbol, "BRK.B");
  for (const bad of ["600519", "ABCDEF", "BRK.", "BRK.ABC", "BRK..B", "A B", "AAPL1", "BRK.B.C", "苹果", ".B", "A_B"]) {
    const draft = noteDraft("x", bad);
    assert.deepEqual([bad, draft.ok, draft.error], [bad, false, "公司代码格式不正确"]);
  }
  assert.ok(SYMBOL_PATTERN.test("MSFT") && !SYMBOL_PATTERN.test("msft"));
});
