import assert from "node:assert/strict";
import test from "node:test";
import {
  MODES, MODE_PHRASE, DEFAULT_MODE, JOB_ACTIVITIES, MEMO_MAX, cleanConfig, configProblem, controlProblem, defaultConfig, isUuid, noteProblem, normalizeRoom, normalizeRooms, sendProblem, stripPrivate, teamErrorMessage,
} from "../src/app/teams/team-wire.mjs";

const id = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const config = (over = {}) => ({
  ...defaultConfig(), name: "半导体组", topic: "AI 芯片", host_id: id(1), members: [{ bot_id: id(1), role: "主持" }, { bot_id: id(2), role: "基本面" }], ...over,
});
const room = (over = {}) => ({ ...config(), id: id(9), version: 3, created_at: "2026-12-30T00:00:00Z", updated_at: "2026-12-30T00:00:00Z", messages: [], notes: [], run: null, last_trigger_at: null, ...over });

test("modes keep the contract order and Chinese labels, chat first and the five task modes intact", () => {
  assert.deepEqual(MODES, ["chat", "host", "parallel", "debate", "review", "free"]);
  assert.deepEqual(MODES.map((mode) => MODE_PHRASE[mode]), ["群聊", "主持讨论", "并行研究", "辩论", "独立评审", "自由讨论"]);
  assert.deepEqual(MODES.slice(1), ["host", "parallel", "debate", "review", "free"]);
  assert.equal(DEFAULT_MODE, "chat");
  assert.deepEqual(JOB_ACTIVITIES, ["listening", "typing", "researching"]);
});

test("the default config is a safe, unscheduled, permanent chat room of two rounds", () => {
  const base = defaultConfig();
  assert.equal(base.schedule.kind, "off");
  assert.equal(base.rounds, 2);
  assert.equal(base.temporary, false);
  assert.equal(base.mode, "chat");
});

test("every mode, old and new, reads back from a room and a run; a missing or unknown one keeps the legacy host", () => {
  for (const mode of MODES) {
    const cleaned = normalizeRoom(room({ mode, run: { id: "r1", status: "running", mode } }));
    assert.equal(cleaned.mode, mode);
    assert.equal(cleaned.run.mode, mode);
  }
  const legacy = room();
  delete legacy.mode;
  assert.equal(normalizeRoom(legacy).mode, "host");
  assert.equal(normalizeRoom(room({ mode: "salon", run: { id: "r1", mode: "salon" } })).mode, "host");
  assert.equal(normalizeRoom(room({ run: { id: "r1" } })).run.mode, "host");
});

test("job.activity is optional: kept when known, absent for old jobs and unknown values", () => {
  const jobs = (...activities) => activities.map((activity, i) => ({ id: `j${i}`, bot_id: id(2), status: "running", ...(activity === undefined ? {} : { activity }) }));
  const cleaned = normalizeRoom(room({ run: { id: "r1", status: "running", mode: "chat", tasks: jobs("listening", "typing", "researching", undefined, "dancing", 3, null) } }));
  const tasks = cleaned.run.tasks;
  assert.deepEqual(tasks.slice(0, 3).map((job) => job.activity), ["listening", "typing", "researching"]);
  for (const job of tasks.slice(3)) assert.equal("activity" in job, false);
  assert.deepEqual(Object.keys(tasks[3]).sort(), ["assignment", "bot_id", "error", "id", "round", "status"]);
});

test("a chat reply stays a plain report message with its quotes, and notes are untouched", () => {
  const cleaned = normalizeRoom(room({
    mode: "chat",
    messages: [{ id: "m2", kind: "report", bot_id: id(2), author: "基本面", text: "我不同意。", quote_ids: ["m1"], mentions: [id(1)], created_at: "t" }],
    notes: [{ id: "n1", text: "资料", symbol: "AAPL", message_id: "m2", created_at: "t" }],
  }));
  assert.equal(cleaned.messages[0].kind, "report");
  assert.deepEqual(cleaned.messages[0].quote_ids, ["m1"]);
  assert.deepEqual(cleaned.messages[0].mentions, [id(1)]);
  assert.equal(cleaned.notes[0].message_id, "m2");
});

test("private keys are stripped at every depth, arrays included", () => {
  const clean = stripPrivate({ a: 1, _x: 2, list: [{ _y: 1, b: 2 }], deep: { _z: { q: 1 }, ok: true } });
  assert.deepEqual(clean, { a: 1, list: [{ b: 2 }], deep: { ok: true } });
});

test("normalizeRoom strips private keys, drops broken rows and defaults the rest", () => {
  const cleaned = normalizeRoom(room({
    _engine: { token_budget: 1 },
    messages: [{ id: "m1", kind: "report", text: "你好", _cursor: 4, sources: [{ title: "t", url: "https://a.example", excerpt: "e", _raw: 1 }, { title: "no url" }] }, { text: "no id" }, null],
    notes: [{ id: "n1", text: "记一笔" }, 7],
    run: { id: "r1", status: "weird", tasks: [{ id: "j1", status: "running", bot_id: id(2), _lease: 1 }, { nope: 1 }], _wake: 1 },
  }));
  assert.ok(cleaned);
  assert.equal("_engine" in cleaned, false);
  assert.equal(cleaned.messages.length, 1);
  assert.equal("_cursor" in cleaned.messages[0], false);
  assert.deepEqual(cleaned.messages[0].sources, [{ title: "t", url: "https://a.example", excerpt: "e" }]);
  assert.equal(cleaned.messages[0].author, "");
  assert.deepEqual(cleaned.messages[0].mentions, []);
  assert.deepEqual(cleaned.notes, [{ id: "n1", text: "记一笔", symbol: "", message_id: null, created_at: "" }]);
  assert.equal(cleaned.run.status, "failed");
  assert.equal(cleaned.run.tasks.length, 1);
  assert.equal("_lease" in cleaned.run.tasks[0], false);
});

test("normalizeRoom refuses what is not a room", () => {
  for (const bad of [null, "x", [], {}, { id: "a" }, { id: "a", version: "2" }, { id: "", version: 1 }]) assert.equal(normalizeRoom(bad), null);
});

test("a temporary room never reads back with a trigger, an unknown kind falls back to off", () => {
  const scratch = normalizeRoom(room({ temporary: true, schedule: { kind: "daily", symbol: "", threshold: null, hour: 9, weekday: 0, instruction: "x" } }));
  assert.equal(scratch.schedule.kind, "off");
  const odd = normalizeRoom(room({ schedule: { kind: "hourly", hour: 40, weekday: 9, threshold: "a" } }));
  assert.deepEqual(odd.schedule, { kind: "off", symbol: "", threshold: null, hour: 9, weekday: 0, instruction: "" });
});

test("normalizeRooms needs the teams list and skips broken entries", () => {
  assert.equal(normalizeRooms({}), null);
  assert.equal(normalizeRooms(null), null);
  assert.deepEqual(normalizeRooms({ teams: [room(), { id: 1 }] }).map((r) => r.id), [id(9)]);
});

test("a good config has no problem and a bad one names it in Chinese", () => {
  assert.equal(configProblem(config()), null);
  assert.match(configProblem(config({ name: "  " })), /名称/);
  assert.match(configProblem(config({ members: [{ bot_id: id(1), role: "" }] })), /2 到 6/);
  assert.match(configProblem(config({ members: Array.from({ length: 7 }, (_, i) => ({ bot_id: id(i + 1), role: "" })) })), /2 到 6/);
  assert.match(configProblem(config({ members: [{ bot_id: id(1), role: "" }, { bot_id: id(1), role: "" }] })), /重复/);
  assert.match(configProblem(config({ members: [{ bot_id: "x", role: "" }, { bot_id: id(2), role: "" }] })), /成员信息无效/);
  assert.match(configProblem(config({ host_id: id(5) })), /主持人/);
  assert.match(configProblem(config({ mode: "salon" })), /讨论方式/);
  assert.equal(configProblem(config({ mode: "chat" })), null);
  assert.equal(configProblem(config({ mode: "free" })), null);
  assert.match(configProblem(config({ rounds: 4 })), /1 到 3/);
  assert.match(configProblem(config({ rounds: 1.5 })), /1 到 3/);
});

test("schedules need what their kind needs, and a temporary room takes none", () => {
  const schedule = (over) => config({ schedule: { ...defaultConfig().schedule, instruction: "看一下", ...over } });
  assert.equal(configProblem(schedule({ kind: "daily", hour: 23 })), null);
  assert.match(configProblem(schedule({ kind: "daily", hour: 24 })), /0 到 23/);
  assert.match(configProblem(schedule({ kind: "weekly", weekday: 7 })), /哪一天/);
  assert.equal(configProblem(schedule({ kind: "weekly", weekday: 6 })), null);
  assert.match(configProblem(schedule({ kind: "filing", symbol: " " })), /股票代码/);
  assert.equal(configProblem(schedule({ kind: "filing", symbol: "600519" })), null);
  assert.match(configProblem(schedule({ kind: "price_above", symbol: "AAPL", threshold: null })), /价格/);
  assert.match(configProblem(schedule({ kind: "price_below", symbol: "AAPL", threshold: 0 })), /价格/);
  assert.equal(configProblem(schedule({ kind: "price_below", symbol: "AAPL", threshold: 12.5 })), null);
  assert.match(configProblem(schedule({ kind: "daily", instruction: " " })), /问题/);
  assert.match(configProblem({ ...schedule({ kind: "daily" }), temporary: true }), /临时群组/);
  assert.match(configProblem(schedule({ kind: "nope" })), /触发方式/);
});

test("cleanConfig trims, drops a stale threshold and unschedules a temporary room", () => {
  const cleaned = cleanConfig(config({
    name: " 组 ", topic: " t ", members: [{ bot_id: id(1), role: " 主持 " }, { bot_id: id(2), role: "" }],
    schedule: { kind: "daily", symbol: " 600519 ", threshold: 5, hour: 8, weekday: 0, instruction: " 看 " },
  }));
  assert.equal(cleaned.name, "组");
  assert.equal(cleaned.topic, "t");
  assert.equal(cleaned.members[0].role, "主持");
  assert.deepEqual(cleaned.schedule, { kind: "daily", symbol: "600519", threshold: null, hour: 8, weekday: 0, instruction: "看" });
  const scratch = cleanConfig(config({ temporary: true, schedule: { kind: "daily", symbol: "A", threshold: null, hour: 8, weekday: 0, instruction: "x" } }));
  assert.equal(scratch.schedule.kind, "off");
  assert.deepEqual(Object.keys(cleaned).sort(), ["host_id", "members", "mode", "name", "rounds", "schedule", "temporary", "topic"]);
  assert.equal(cleanConfig(config({ schedule: { kind: "price_above", symbol: "A", threshold: 9, hour: 9, weekday: 0, instruction: "x" } })).schedule.threshold, 9);
});

test("a message needs text, valid ids, a mode and 1 to 3 rounds", () => {
  const send = (over = {}) => ({ text: "你们怎么看？", mentions: [id(2)], quote_ids: [], mode: "debate", rounds: 2, request_id: id(7), ...over });
  assert.equal(sendProblem(send()), null);
  assert.match(sendProblem(send({ text: "  \n" })), /内容/);
  assert.match(sendProblem(send({ mentions: ["bob"] })), /无效/);
  assert.match(sendProblem(send({ quote_ids: [1] })), /无效/);
  assert.match(sendProblem(send({ request_id: "" })), /无效/);
  assert.match(sendProblem(send({ mode: "x" })), /讨论方式/);
  assert.equal(sendProblem(send({ mode: "chat" })), null);
  for (const mode of MODES) assert.equal(sendProblem(send({ mode })), null);
  assert.match(sendProblem(send({ rounds: 0 })), /1 到 3/);
});

test("control and note bodies are checked before they leave", () => {
  assert.equal(controlProblem({ action: "retry", run_id: id(1), task_id: id(2), bot_id: id(3) }), null);
  assert.equal(controlProblem({ action: "stop", run_id: id(1) }), null);
  assert.match(controlProblem({ action: "delete", run_id: id(1) }), /无效/);
  assert.match(controlProblem({ action: "stop", run_id: "r1" }), /无效/);
  assert.match(controlProblem({ action: "retry", run_id: id(1), task_id: "j" }), /无效/);
  assert.equal(noteProblem({ text: "记", symbol: "", message_id: null }), null);
  assert.equal(noteProblem({ text: "记", symbol: "AAPL", message_id: id(4) }), null);
  assert.match(noteProblem({ text: " ", symbol: "", message_id: null }), /笔记/);
  assert.match(noteProblem({ text: "记", symbol: "", message_id: "m" }), /无效/);
});

test("isUuid accepts the canonical form only", () => {
  assert.equal(isUuid(id(1)), true);
  assert.equal(isUuid("0000000000004000800000000001"), false);
  assert.equal(isUuid(null), false);
});

test("failures become Chinese sentences that never echo the server", () => {
  assert.match(teamErrorMessage(undefined, "send"), /网络/);
  assert.match(teamErrorMessage(401, "list"), /登录/);
  assert.match(teamErrorMessage(403, "send"), /登录/);
  assert.match(teamErrorMessage(404, "get"), /不存在/);
  assert.match(teamErrorMessage(409, "save"), /别处被修改/);
  assert.match(teamErrorMessage(409, "control"), /状态已变化/);
  assert.match(teamErrorMessage(422, "create"), /内容无效/);
  assert.match(teamErrorMessage(429, "send"), /太频繁/);
  assert.match(teamErrorMessage(503, "list"), /暂时不可用/);
  assert.equal(teamErrorMessage(418, "note"), "笔记操作失败，请重试。");
  for (const status of [undefined, 401, 404, 409, 422, 500, 418]) assert.doesNotMatch(teamErrorMessage(status, "send"), /Traceback|detail|SQL|undefined/);
});

test("a member's 专业备忘 is read only when the server sends text; the old shape stays without the key", () => {
  assert.equal(MEMO_MAX, 1200);
  const cleaned = normalizeRoom(room({ members: [{ bot_id: id(1), role: "a", memo: "备忘" }, { bot_id: id(2), role: "b" }, { bot_id: id(3), role: "c", memo: "" }, { bot_id: id(4), role: "d", memo: 5 }] }));
  assert.deepEqual(cleaned.members, [{ bot_id: id(1), role: "a", memo: "备忘" }, { bot_id: id(2), role: "b" }, { bot_id: id(3), role: "c", memo: "" }, { bot_id: id(4), role: "d" }]);
  assert.equal("memo" in cleaned.members[1], false);
});

test("cleanConfig trims the memo, keeps an explicit empty one to clear it and leaves it out when the member has none", () => {
  const sent = cleanConfig(config({ members: [{ bot_id: id(1), role: " a ", memo: "  先看现金流  " }, { bot_id: id(2), role: "b", memo: "   " }, { bot_id: id(3), role: "c" }] }));
  assert.deepEqual(sent.members, [{ bot_id: id(1), role: "a", memo: "先看现金流" }, { bot_id: id(2), role: "b", memo: "" }, { bot_id: id(3), role: "c" }]);
  assert.equal("memo" in sent.members[2], false);
  assert.deepEqual(cleanConfig(config()).members, [{ bot_id: id(1), role: "主持" }, { bot_id: id(2), role: "基本面" }]);
});

test("configProblem checks the memo: text only, at most 1200 characters once trimmed", () => {
  const withMemo = (memo) => config({ members: [{ bot_id: id(1), role: "a", memo }, { bot_id: id(2), role: "b" }] });
  assert.equal(configProblem(withMemo("好".repeat(MEMO_MAX))), null);
  assert.equal(configProblem(withMemo(`  ${"好".repeat(MEMO_MAX)}  `)), null);
  assert.equal(configProblem(withMemo("")), null);
  assert.match(configProblem(withMemo("😀".repeat(MEMO_MAX + 1))), /1200/);
  assert.match(configProblem(withMemo(7)), /成员信息无效/);
  assert.equal(configProblem(config()), null);
});


test("background work stays attached to its question and result across a room refresh", () => {
  const task = { id:id(2), bot_id:id(1), background:true, slot:2, origin_id:id(3), result_id:id(4), _question:"private", status:"complete" };
  const data = room({run:{id:id(7), mode:"chat", status:"paused", pause_reason:"usage", window_calls:192, tasks:[task]},
    messages:[{ id:id(4), kind:"report", task_id:id(2), task_title:"核对", text:"完成" }]});
  const r = normalizeRoom(data);
  assert.equal(r.run.tasks[0].origin_id, id(3));
  assert.equal(r.run.tasks[0].result_id, r.messages[0].id);
  assert.equal(r.messages[0].task_title, "核对");
  assert.equal(r.messages[0].task_id, r.run.tasks[0].id);
  assert.equal(r.run.pause_reason, "usage");
  assert.equal(r.run.window_calls, 192);
  assert.ok(!("_question" in r.run.tasks[0]));
  assert.equal(controlProblem({action:"cancel_task",run_id:id(7),task_id:id(2)}), null);
  assert.ok(controlProblem({action:"cancel_task",run_id:id(7)}));
});

test("room agreements retain provenance, stay out of configuration and never appear in scratch rooms", () => {
  const source = { kind: "topic", text: "以后本群讨论能源", message_id: id(55) };
  const raw = room({ group_memory: [{ ...source, extra: true }, { ...source, kind: "tool" }, null, { ...source, message_id: "" }] });
  assert.deepEqual(normalizeRoom(raw).group_memory, [source]);
  assert.ok(!("group_memory" in cleanConfig(normalizeRoom(raw))));
  assert.equal(normalizeRoom({ ...raw, temporary: true }).group_memory, undefined);
});
