import assert from "node:assert/strict";
import test from "node:test";
import { JUMP_DELAYS, NOTE_MAX, SYMBOL_PATTERN, alternates, botName, chatView, controlBody, errorSummary, excerptAround, filterNotes, highlightParts, historyAuthors, isChatRoom, jobActivity, liveNames, memberRows, noteDraft, noteKind, noteOrigin, progressCounts, runActions, runState, scheduleView, searchHistory, settleJump, splitLinks, stageRows } from "../src/app/teams/team-progress.mjs";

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

// ---- 5.5 群详情: a normal conversation (mode "chat") ----

const bots3 = [...bots, { id: C, name: "小风" }];
const chatRun = (tasks, extra = {}) => run("running", tasks, { mode: "chat", ...extra });
const act = (id, bot_id, status, activity, extra = {}) => job(id, bot_id, 1, status, { activity, ...extra });

test("chat room: the run's mode decides, the room's default only when there is no run", () => {
  assert.equal(isChatRoom(room(null, { mode: "chat" })), true);
  assert.equal(isChatRoom(room(chatRun([]), { mode: "host" })), true);
  assert.equal(isChatRoom(room(run("running", []), { mode: "chat" })), false, "a run switched to an explicit mode is not a conversation");
  assert.equal(isChatRoom(room(null, { mode: "debate" })), false);
  assert.equal(isChatRoom(room(null)), false);
  assert.equal(isChatRoom(null), false);
});

test("job activity: listening and researching are kept, anything else reads as typing", () => {
  assert.deepEqual(["listening", "typing", "researching", "x", undefined].map((activity) => jobActivity({ activity })), ["listening", "typing", "researching", "typing", "typing"]);
  assert.equal(jobActivity(null), "typing");
});

test("chat members: nobody hosts, typing and researching show, listening stays hidden", () => {
  const r = room(chatRun([act("a", A, "running", "listening"), act("b", B, "running", "typing"), act("c", C, "running", "researching"), act("d", C, "complete", "typing")]), { mode: "chat" });
  const rows = memberRows(r, bots3);
  assert.deepEqual(rows.map((m) => [m.name, m.host, m.status, m.activity, m.phrase]), [
    ["小主", false, "idle", "", "待命"],
    ["小财", false, "running", "typing", "正在输入"],
    ["小风", false, "running", "researching", "正在查资料"],
  ]);
  const queued = memberRows(room(chatRun([act("a", A, "queued", "typing")]), { mode: "chat" }), bots3);
  assert.deepEqual([queued[0].status, queued[0].phrase], ["idle", "待命"], "a draft that has not started is not a turn; nobody is shown as next");
  assert.deepEqual(memberRows(room(null, { mode: "chat" }), bots3).map((m) => [m.host, m.status]), [[false, "idle"], [false, "idle"], [false, "idle"]]);
});

test("explicit modes keep the host mark and per-round states, even in a room whose default is chat", () => {
  const r = room(run("running", [job("a", A, 1, "running")], { mode: "host" }), { mode: "chat" });
  assert.deepEqual(memberRows(r, bots3).map((m) => [m.host, m.status]), [[true, "running"], [false, "idle"], [false, "idle"]]);
  assert.deepEqual(chatView(r, bots3), { chat: false, activity: [], listening: 0, failures: [] });
});

test("chat view: who is typing or researching once each (researching first), failures always visible, listening hidden", () => {
  const r = room(chatRun([
    act("a", A, "running", "listening"),
    act("b", B, "running", "typing"),
    act("c", C, "running", "researching"),
    act("d", C, "running", "typing"),
    act("e", B, "failed", "typing", { error: "Request timed out" }),
    act("f", A, "failed", "listening", { error: "" }),
    act("g", B, "complete", "typing"),
  ]), { mode: "chat" });
  const view = chatView(r, bots3);
  assert.equal(view.chat, true);
  assert.deepEqual(view.activity.map((row) => [row.name, row.activity, row.phrase]), [["小风", "researching", "正在查资料"], ["小财", "typing", "正在输入"]]);
  assert.deepEqual(view.failures.map((row) => [row.id, row.name, row.status]), [["e", "小财", "failed"], ["f", "小主", "failed"]]);
  assert.equal(view.failures[0].error.title, "响应超时");
  assert.equal(view.failures[1].error.title, "未能完成，原因未记录");
  assert.deepEqual(chatView(room(null, { mode: "chat" }), bots3), { chat: true, activity: [], listening: 0, failures: [] });
});

test("chat view: listeners are a count, not names; speakers are not counted twice; stale, queued-draft and ended jobs are skipped", () => {
  const r = room(chatRun([
    act("a", A, "running", "listening"),
    act("b", B, "queued", "listening"),
    act("c", C, "running", "typing"),
    act("d", C, "running", "listening"),
    act("e", A, "complete", "listening"),
  ]), { mode: "chat" });
  const view = chatView(r, bots3);
  assert.deepEqual([view.activity.map((row) => row.name), view.listening], [["小风"], 2]);
  // a queued draft is not "typing", an earlier round's job is stale, and a stopped or paused run shows nothing live
  const stale = room(chatRun([act("a", A, "running", "typing", { round: 1 }), act("b", B, "queued", "typing"), act("c", C, "running", "listening", { round: 1 })], { round: 2 }), { mode: "chat" });
  assert.deepEqual(chatView(stale, bots3), { chat: true, activity: [], listening: 0, failures: [] });
  for (const status of ["paused", "stopped", "complete", "failed"]) {
    const over = chatView(room(run(status, [act("a", A, "running", "typing"), act("b", B, "running", "listening")], { mode: "chat" }), { mode: "chat" }), bots3);
    assert.deepEqual([status, over.activity, over.listening], [status, [], 0]);
  }
  // a listener that is not (or no longer) a member is not counted
  assert.equal(chatView(room(chatRun([act("a", "gone", "running", "listening")]), { mode: "chat" }), bots3).listening, 0);
});

test("chat view: several members write or research at once and are all named, with no order implying a turn", () => {
  const r = room(chatRun([act("a", C, "running", "typing"), act("b", A, "running", "typing"), act("c", B, "running", "researching")]), { mode: "chat" });
  assert.deepEqual(chatView(r, bots3).activity.map((row) => [row.name, row.activity]), [["小财", "researching"], ["小主", "typing"], ["小风", "typing"]], "researching first, then the room's member order (not the order jobs started)");
});

test("a failed member job stays visible with its retry data, even when its run is paused or its round is old", () => {
  const r = room(run("paused", [act("a", B, "failed", "typing", { error: "429 rate limit", round: 1 })], { mode: "chat", round: 2 }), { mode: "chat" });
  const view = chatView(r, bots3);
  assert.deepEqual(view.failures.map((row) => [row.id, row.status, row.error.title]), [["a", "failed", "模型请求过于频繁"]]);
  assert.deepEqual(alternates(r, bots3, { bot_id: B }).map((row) => row.bot_id), [A, C]);
});

test("the member rows never carry a member's owner-only memo", () => {
  const r = room(chatRun([]), { mode: "chat", members: [{ bot_id: A, role: "主持", memo: "只有群主可见" }, { bot_id: B, role: "财务", memo: "x" }] });
  for (const row of memberRows(r, bots3)) assert.deepEqual(Object.keys(row).filter((key) => /memo/i.test(key) || String(row[key]).includes("只有群主可见")), []);
});

test("TeamProgress: the listening line replaces the idle line, one status area, no next-speaker wording in a conversation", async () => {
  const { readFileSync } = await import("node:fs");
  const source = readFileSync(new URL("../src/app/teams/TeamProgress.tsx", import.meta.url), "utf8");
  assert.match(source, /data-testid="team-chat-listening"/);
  assert.match(source, /chat\.listening > 0/);
  assert.match(source, /data-testid="team-chat-idle"/);
  assert.match(source, /data-testid=\{`team-job-retry-\$\{job\.id\}`\}/, "retry is kept");
  assert.match(source, /data-testid="team-run-stop"|ctl\("team-run-stop"/, "stop is kept");
  assert.equal((source.match(/team-chat-activity"/g) ?? []).length, 1, "one activity list");
  assert.doesNotMatch(source, /\.memo\b/);
});

test("chat keeps the run controls: pause, resume, stop, summarize come from the same rules", () => {
  const r = room(chatRun([act("a", B, "complete", "typing"), act("b", C, "running", "typing")]), { mode: "chat" });
  assert.deepEqual(runActions(r.run), { pause: true, resume: false, stop: true, summarize: true });
  assert.deepEqual(controlBody("retry", r.run, { task_id: "x", bot_id: B }), { action: "retry", run_id: "run1", task_id: "x", bot_id: B });
});

// ---- materials: the group's notes as text, links and pins ----

test("links: only http(s) URLs are links, trailing punctuation is left out, other text is kept in order", () => {
  assert.deepEqual(splitLinks("看 https://example.com/a?b=1。另见 http://x.org/p."), [
    { type: "text", value: "看 " },
    { type: "link", value: "https://example.com/a?b=1", href: "https://example.com/a?b=1" },
    { type: "text", value: "。另见 " },
    { type: "link", value: "http://x.org/p", href: "http://x.org/p" },
    { type: "text", value: "." },
  ]);
  assert.deepEqual(splitLinks("(https://x.org/a_(b))"), [{ type: "text", value: "(" }, { type: "link", value: "https://x.org/a_(b)", href: "https://x.org/a_(b)" }, { type: "text", value: ")" }]);
  assert.deepEqual(splitLinks("javascript:alert(1) ftp://a.b"), [{ type: "text", value: "javascript:alert(1) ftp://a.b" }]);
  assert.deepEqual(splitLinks(""), []);
  assert.deepEqual(splitLinks(undefined), []);
  assert.equal(noteKind({ text: "读 https://a.com" }), "link");
  assert.equal(noteKind({ text: "没有链接" }), "text");
});

test("notes filter by kind: all, text, link, pinned, and still by words", () => {
  const notes = [
    { id: "1", text: "文字资料", symbol: "", message_id: null, created_at: "2026-12-01T00:00:00Z" },
    { id: "2", text: "财报 https://a.com/q4", symbol: "AAPL", message_id: null, created_at: "2026-12-03T00:00:00Z" },
    { id: "3", text: "置顶结论", symbol: "", message_id: "m1", created_at: "2026-12-02T00:00:00Z" },
  ];
  assert.deepEqual(filterNotes(notes, "").map((n) => n.id), ["2", "3", "1"]);
  assert.deepEqual(filterNotes(notes, "", "all").map((n) => n.id), ["2", "3", "1"]);
  assert.deepEqual(filterNotes(notes, "", "link").map((n) => n.id), ["2"]);
  assert.deepEqual(filterNotes(notes, "", "text").map((n) => n.id), ["3", "1"]);
  assert.deepEqual(filterNotes(notes, "", "pinned").map((n) => n.id), ["3"]);
  assert.deepEqual(filterNotes(notes, "aapl", "link").map((n) => n.id), ["2"]);
  assert.deepEqual(filterNotes(notes, "aapl", "text"), []);
});

// ---- history search ----

const history = () => room(null, {
  mode: "chat",
  messages: [
    { id: "h1", bot_id: B, author: "财务官", kind: "report", text: "毛利率\n连续三个季度走低", created_at: "2026-12-01T01:00:00Z" },
    { id: "h2", bot_id: null, author: "", kind: "user", text: "你们怎么看 AAPL 的毛利率", created_at: "2026-12-01T02:00:00Z" },
    { id: "h3", bot_id: C, author: "风控官", kind: "report", text: "风险在于库存", created_at: "2026-12-01T03:00:00Z" },
    { id: "h4", bot_id: null, author: "", kind: "system", text: "已暂停", created_at: "2026-12-01T04:00:00Z" },
    { id: "h5", bot_id: B, author: "财务官", kind: "report", text: "   ", created_at: "2026-12-01T05:00:00Z" },
    { id: "", bot_id: B, author: "财务官", kind: "report", text: "没有编号", created_at: "2026-12-01T06:00:00Z" },
  ],
});

test("history authors: each author once in order of first message, bots by current name", () => {
  assert.deepEqual(historyAuthors(history(), bots), [
    { key: B, name: "小财", phrase: false },
    { key: "__user", name: "我", phrase: true },
    { key: C, name: "风控官", phrase: false },
    { key: "__system", name: "系统", phrase: true },
  ]);
  assert.deepEqual(historyAuthors(null, bots), []);
});

test("history search: nothing until there is a word or an author, then newest first", () => {
  const r = history();
  assert.deepEqual(searchHistory(r, bots, {}), { active: false, words: [], total: 0, rows: [] });
  assert.deepEqual(searchHistory(r, bots, { query: "   " }).active, false);
  assert.deepEqual(searchHistory(r, bots, { query: "毛利率" }).rows.map((row) => row.id), ["h2", "h1"]);
  assert.deepEqual(searchHistory(r, bots, { query: "aapl" }).rows.map((row) => row.id), ["h2"], "case-insensitive");
  assert.deepEqual(searchHistory(r, bots, { query: "小财 走低" }).rows.map((row) => row.id), ["h1"], "the author's name counts as text");
  assert.deepEqual(searchHistory(r, bots, { query: "毛利率 库存" }).rows, [], "every word must match");
});

test("history search: the author filter alone, with words, and the limit", () => {
  const r = history();
  assert.deepEqual(searchHistory(r, bots, { author: C }).rows.map((row) => row.id), ["h3"]);
  assert.deepEqual(searchHistory(r, bots, { author: "__user", query: "毛利率" }).rows.map((row) => row.id), ["h2"]);
  assert.deepEqual(searchHistory(r, bots, { author: B, query: "库存" }).rows, []);
  assert.deepEqual(searchHistory(r, bots, { author: "__system" }).rows.map((row) => [row.id, row.author, row.phrase]), [["h4", "系统", true]]);
  const limited = searchHistory(r, bots, { query: "毛利率" }, 1);
  assert.deepEqual([limited.total, limited.rows.map((row) => row.id)], [2, ["h2"]]);
  assert.deepEqual(searchHistory(r, bots, { author: B }).rows.map((row) => row.id), ["h1"], "empty messages and messages without id are skipped");
});

test("history excerpt: short text is one line, long text is cut around the first hit", () => {
  assert.equal(excerptAround("a  b\nc", []), "a b c");
  const long = `${"前".repeat(100)}关键${"后".repeat(100)}`;
  const cut = excerptAround(long, ["关键"]);
  assert.ok(cut.startsWith("…") && cut.endsWith("…") && cut.includes("关键"));
  assert.equal(Array.from(cut).length, 122);
  const none = excerptAround("字".repeat(300), ["x"]);
  assert.ok(!none.startsWith("…") && none.endsWith("…"));
});

test("history highlight: the matched words are marked, regex characters are literal", () => {
  assert.deepEqual(highlightParts("毛利率下滑 毛利", ["毛利"]), [{ text: "毛利", hit: true }, { text: "率下滑 ", hit: false }, { text: "毛利", hit: true }]);
  assert.deepEqual(highlightParts("a.b axb", ["a.b"]), [{ text: "a.b", hit: true }, { text: " axb", hit: false }]);
  assert.deepEqual(highlightParts("x", []), [{ text: "x", hit: false }]);
  assert.deepEqual(highlightParts("", []), []);
});

// ---- jump after the drawer closes ----

test("jump: the scroll is tried again after the drawer has had time to close", () => {
  const scheduled = [];
  const tried = [];
  settleJump({ attempt: (index) => tried.push(index), schedule: (work, delay) => scheduled.push({ work, delay }) });
  assert.deepEqual(scheduled.map((item) => item.delay), JUMP_DELAYS);
  assert.deepEqual(tried, [], "nothing runs before the delays");
  scheduled.forEach((item) => item.work());
  assert.deepEqual(tried, [0, 1]);
  assert.ok(JUMP_DELAYS[0] > 0 && JUMP_DELAYS[1] > JUMP_DELAYS[0]);
});

test("a delegated chair appears on that workflow without changing the room default", () => {
  const room = { mode: "chat", members: [{bot_id: "a"}, {bot_id: "b"}], host_id: "a",
    run: { mode: "host", status: "running", coordinator_id: "b", tasks: [] } };
  assert.deepEqual(memberRows(room, []).map(row => row.host), [false, true]);
  room.run.mode = "chat";
  assert.deepEqual(memberRows(room, []).map(row => row.host), [false, false]);
});
