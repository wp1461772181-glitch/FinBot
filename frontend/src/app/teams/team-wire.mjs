// Pure wire helpers of the research-group client (no React, no fetch): what the server may send is cleaned here,
// and what the browser sends is checked here first, so a bad request never leaves the page.  Types: team-wire.d.mts.

// "chat" is the everyday conversation (and the default of a new room); the other five are explicit tasks, kept as they were.
export const MODES = ["chat", "host", "parallel", "debate", "review", "free"];
export const MODE_PHRASE = { chat: "群聊", host: "主持讨论", parallel: "并行研究", debate: "辩论", review: "独立评审", free: "自由讨论" };
export const DEFAULT_MODE = "chat";
export const JOB_ACTIVITIES = ["listening", "typing", "researching"];
export const SCHEDULE_KINDS = ["off", "daily", "weekly", "filing", "price_above", "price_below"];
export const CONTROL_ACTIONS = ["pause", "resume", "stop", "retry", "summarize", "cancel_task"];
export const MEMBER_MIN = 2;
export const MEMBER_MAX = 6;
export const ROUNDS_MIN = 1;
export const ROUNDS_MAX = 3;
/** Most characters (code points, as the server counts them) of a member's 专业备忘. */
export const MEMO_MAX = 1200;
const ROUNDS_DEFAULT = 2;
const HOUR_DEFAULT = 9;
const MSG_KINDS = ["user", "plan", "report", "challenge", "summary", "system"];
const RUN_STATUSES = ["queued", "running", "paused", "stopped", "complete", "partial", "failed"];
const JOB_STATUSES = ["queued", "running", "complete", "failed", "stopped"];
const PRICE_KINDS = ["price_above", "price_below"];
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const isObject = (value) => typeof value === "object" && value !== null && !Array.isArray(value);
const text = (value, fallback = "") => (typeof value === "string" ? value : fallback);
const strings = (value) => (Array.isArray(value) ? value.filter((item) => typeof item === "string") : []);
const whole = (value, fallback) => (Number.isInteger(value) ? value : fallback);
const within = (value, low, high) => Number.isInteger(value) && value >= low && value <= high;
const pick = (list, value, fallback) => (list.includes(value) ? value : fallback);
const rows = (value, read) => (Array.isArray(value) ? value.map(read).filter((row) => row !== null) : []);
const uuids = (value) => Array.isArray(value) && value.every(isUuid);

export function isUuid(value) { return typeof value === "string" && UUID.test(value); }

export function stripPrivate(value) {
  if (Array.isArray(value)) return value.map(stripPrivate);
  if (!isObject(value)) return value;
  const clean = {};
  for (const [key, item] of Object.entries(value)) if (!key.startsWith("_")) clean[key] = stripPrivate(item);
  return clean;
}

export function defaultSchedule() {
  return { kind: "off", symbol: "", threshold: null, hour: HOUR_DEFAULT, weekday: 0, instruction: "" };
}

export function defaultConfig() {
  return { name: "", topic: "", host_id: "", members: [], mode: DEFAULT_MODE, rounds: ROUNDS_DEFAULT, temporary: false, schedule: defaultSchedule() };
}

function readSchedule(raw, temporary) {
  const base = defaultSchedule();
  if (!isObject(raw) || temporary) return base; // unknown or a scratch room: the safe default, no triggers
  const kind = pick(SCHEDULE_KINDS, raw.kind, "off");
  return {
    kind, symbol: text(raw.symbol), threshold: typeof raw.threshold === "number" && Number.isFinite(raw.threshold) ? raw.threshold : null,
    hour: within(raw.hour, 0, 23) ? raw.hour : base.hour, weekday: within(raw.weekday, 0, 6) ? raw.weekday : base.weekday, instruction: text(raw.instruction),
  };
}

function readSource(raw) {
  return isObject(raw) && typeof raw.url === "string" ? { title: text(raw.title), url: raw.url, excerpt: text(raw.excerpt) } : null;
}

function readMsg(raw) {
  if (!isObject(raw) || typeof raw.id !== "string" || !raw.id) return null;
  return {
    id: raw.id, run_id: typeof raw.run_id === "string" ? raw.run_id : null, kind: pick(MSG_KINDS, raw.kind, "system"),
    bot_id: typeof raw.bot_id === "string" ? raw.bot_id : null, author: text(raw.author), text: text(raw.text), created_at: text(raw.created_at),
    ...(isUuid(raw.task_id) ? { task_id: raw.task_id, task_title: text(raw.task_title) } : {}), mentions: strings(raw.mentions), quote_ids: strings(raw.quote_ids), sources: rows(raw.sources, readSource),
  };
}

function readNote(raw) {
  if (!isObject(raw) || typeof raw.id !== "string" || !raw.id) return null;
  return { id: raw.id, text: text(raw.text), symbol: text(raw.symbol), message_id: typeof raw.message_id === "string" ? raw.message_id : null, created_at: text(raw.created_at) };
}

function readJob(raw) {
  if (!isObject(raw) || typeof raw.id !== "string" || !raw.id) return null;
  const job = { id: raw.id, bot_id: text(raw.bot_id), round: whole(raw.round, 1), assignment: text(raw.assignment), status: pick(JOB_STATUSES, raw.status, "failed"), error: text(raw.error) };
  if (JOB_ACTIVITIES.includes(raw.activity)) job.activity = raw.activity; // optional: absent for old jobs and for any unknown value
  if (raw.background === true) {
    job.background = true;
    job.slot = whole(raw.slot, 0);
    if (isUuid(raw.origin_id)) job.origin_id = raw.origin_id;
    if (isUuid(raw.result_id)) job.result_id = raw.result_id;
  }
  return job;
}

function readRun(raw) {
  if (!isObject(raw) || typeof raw.id !== "string" || !raw.id) return null;
  return {
    id: raw.id, status: pick(RUN_STATUSES, raw.status, "failed"), mode: pick(MODES, raw.mode, "host"), rounds: whole(raw.rounds, ROUNDS_DEFAULT), round: whole(raw.round, 1),
    question: text(raw.question), targets: strings(raw.targets), tasks: rows(raw.tasks, readJob), created_at: text(raw.created_at), updated_at: text(raw.updated_at),
    error: text(raw.error), calls: whole(raw.calls, 0),
    ...(typeof raw.pause_reason === "string" ? { pause_reason: raw.pause_reason } : {}),
    ...(Number.isInteger(raw.window_calls) ? { window_calls: raw.window_calls } : {}),
    ...(isUuid(raw.coordinator_id) ? { coordinator_id: raw.coordinator_id } : {}),
  };
}

// memo is the owner's per-member 专业备忘: kept when the server sends a string (even ""), absent for the old shape.
function readMember(raw) {
  if (!isObject(raw) || typeof raw.bot_id !== "string") return null;
  return typeof raw.memo === "string" ? { bot_id: raw.bot_id, role: text(raw.role), memo: raw.memo } : { bot_id: raw.bot_id, role: text(raw.role) };
}

/** A member as the server takes it: text trimmed; memo only when the member carries one, and "" is kept because it clears a saved memo. */
function cleanMember(member) {
  const clean = { bot_id: member.bot_id, role: member.role.trim() };
  if (typeof member.memo === "string") clean.memo = member.memo.trim();
  return clean;
}

export function normalizeRoom(payload) {
  const raw = stripPrivate(payload);
  if (!isObject(raw) || typeof raw.id !== "string" || !raw.id || !Number.isInteger(raw.version)) return null;
  const temporary = raw.temporary === true;
  const memory = temporary ? [] : rows(raw.group_memory, m =>
    isObject(m) && ["topic", "style", "watch", "terms"].includes(m.kind) && isUuid(m.message_id) && text(m.text).trim()
      ? { kind: m.kind, message_id: m.message_id, text: m.text } : null);
  return {
    ...(memory.length ? { group_memory: memory } : {}),
    ..."model" in raw ? {model: text(raw.model).trim()||null} : {},
    name: text(raw.name), topic: text(raw.topic), host_id: text(raw.host_id), members: rows(raw.members, readMember), mode: pick(MODES, raw.mode, "host"),
    rounds: within(raw.rounds, ROUNDS_MIN, ROUNDS_MAX) ? raw.rounds : ROUNDS_DEFAULT, temporary, schedule: readSchedule(raw.schedule, temporary),
    id: raw.id, version: raw.version, created_at: text(raw.created_at), updated_at: text(raw.updated_at), messages: rows(raw.messages, readMsg), notes: rows(raw.notes, readNote),
    run: readRun(raw.run), last_trigger_at: typeof raw.last_trigger_at === "string" ? raw.last_trigger_at : null,
  };
}

export function normalizeRooms(payload) {
  if (!isObject(payload) || !Array.isArray(payload.teams)) return null;
  return payload.teams.map(normalizeRoom).filter((room) => room !== null);
}

export function cleanConfig(config) {
  const temporary = config.temporary === true;
  const schedule = temporary ? defaultSchedule() : { ...config.schedule, symbol: config.schedule.symbol.trim(), instruction: config.schedule.instruction.trim() };
  if (!PRICE_KINDS.includes(schedule.kind)) schedule.threshold = null;
  return {
    ..."model" in config ? {model: config.model == null ? null : String(config.model).trim()||null} : {},
    name: config.name.trim(), topic: config.topic.trim(), host_id: config.host_id, mode: config.mode, rounds: config.rounds, temporary,
    members: config.members.map(cleanMember), schedule,
  };
}

function scheduleProblem(schedule, temporary) {
  if (!isObject(schedule) || !SCHEDULE_KINDS.includes(schedule.kind)) return "触发方式无效，请重新选择。";
  if (schedule.kind === "off") return null;
  if (temporary) return "临时群组不能设置定时或触发，请先保存为长期群组。";
  if ((schedule.kind === "daily" || schedule.kind === "weekly") && !within(schedule.hour, 0, 23)) return "触发时间须为 0 到 23 点（北京时间）。";
  if (schedule.kind === "weekly" && !within(schedule.weekday, 0, 6)) return "请选择每周的哪一天。";
  if (schedule.kind !== "daily" && schedule.kind !== "weekly" && !text(schedule.symbol).trim()) return "请填写要关注的股票代码。";
  if (PRICE_KINDS.includes(schedule.kind) && !(typeof schedule.threshold === "number" && Number.isFinite(schedule.threshold) && schedule.threshold > 0)) return "请填写大于 0 的价格。";
  if (!text(schedule.instruction).trim()) return "请写触发时要讨论的问题。";
  return null;
}

export function configProblem(config) {
  if (!text(config.name).trim()) return "请填写群组名称。";
  const members = Array.isArray(config.members) ? config.members : [];
  if (members.length < MEMBER_MIN || members.length > MEMBER_MAX) return `群组需要 ${MEMBER_MIN} 到 ${MEMBER_MAX} 位成员（含主持人）。`;
  if (!members.every((member) => isObject(member) && isUuid(member.bot_id) && typeof member.role === "string")) return "成员信息无效，请重新选择。";
  if (members.some((member) => member.memo !== undefined && typeof member.memo !== "string")) return "成员信息无效，请重新选择。";
  if (members.some((member) => typeof member.memo === "string" && [...member.memo.trim()].length > MEMO_MAX)) return `专业备忘最多 ${MEMO_MAX} 个字。`;
  if (new Set(members.map((member) => member.bot_id.toLowerCase())).size !== members.length) return "同一个 bot 不能重复加入。";
  if (!members.some((member) => member.bot_id === config.host_id)) return "请从成员里选一位主持人。";
  if (!MODES.includes(config.mode)) return "讨论方式无效，请重新选择。";
  if (!within(config.rounds, ROUNDS_MIN, ROUNDS_MAX)) return `讨论轮数须为 ${ROUNDS_MIN} 到 ${ROUNDS_MAX} 轮。`;
  return scheduleProblem(config.schedule, config.temporary === true);
}

export function sendProblem(body) {
  if (!text(body.text).trim()) return "请输入要发送的内容。";
  if (!uuids(body.mentions) || !uuids(body.quote_ids) || !isUuid(body.request_id)) return "发送内容无效，请刷新页面后重试。";
  if (!MODES.includes(body.mode)) return "讨论方式无效，请重新选择。";
  if (!within(body.rounds, ROUNDS_MIN, ROUNDS_MAX)) return `讨论轮数须为 ${ROUNDS_MIN} 到 ${ROUNDS_MAX} 轮。`;
  return null;
}

export function controlProblem(body) {
  const optional = (value) => value === undefined || isUuid(value);
  if (body.action === "cancel_task" && !isUuid(body.task_id)) return "这个操作无效，请刷新页面后重试。";
  if (!CONTROL_ACTIONS.includes(body.action) || !isUuid(body.run_id) || !optional(body.task_id) || !optional(body.bot_id)) return "这个操作无效，请刷新页面后重试。";
  return null;
}

export function noteProblem(body) {
  if (!text(body.text).trim()) return "请输入笔记内容。";
  if (typeof body.symbol !== "string" || !(body.message_id === null || isUuid(body.message_id))) return "笔记内容无效，请刷新页面后重试。";
  return null;
}

const FAILURE = {
  list: "群组列表暂时无法读取。", get: "群组暂时无法读取。", create: "创建失败，请重试。", save: "保存失败，请重试。",
  send: "发送失败，请重试。", control: "操作失败，请重试。", note: "笔记操作失败，请重试。",
};

export function teamErrorMessage(status, scope) {
  if (!status) return "网络连接失败，请检查网络后重试。";
  if (status === 401 || status === 403) return "登录个人聊天后才能使用投研群组。";
  if (status === 404) return "这个群组不存在，可能已被移除。";
  if (status === 409) return scope === "save" ? "群组已在别处被修改，请刷新后再保存。" : "群组状态已变化，请刷新后重试。";
  if (status === 400 || status === 422) return "填写的内容无效，请检查后重试。";
  if (status === 413) return "内容太长，请精简后重试。";
  if (status === 429) return "操作太频繁，请稍后再试。";
  if (status >= 500) return "服务暂时不可用，请稍后重试。";
  return FAILURE[scope] ?? "操作失败，请重试。";
}
