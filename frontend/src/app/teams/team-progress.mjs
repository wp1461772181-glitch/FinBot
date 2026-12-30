// The pure rules of the team progress panel (投研群组 5.1-5.4): what a run's status allows, how its jobs group into rounds and members, how a failure reads,
// how the schedule is described and how the shared pin archive is filtered and validated.  No React, no clock, no network: the panel passes data in and
// shows what comes out.  Phrases are Chinese keys; the panel wraps each with t().

export const NOTE_MAX = 3000;
/** A note's symbol is empty or a US ticker like the note API accepts: AAPL, BRK.B, BF-B. */
export const SYMBOL_PATTERN = /^[A-Z]{1,5}(?:[.-][A-Z]{1,2})?$/;
export const SYMBOL_MAX = 8;
export const ERROR_MAX = 160;

/** Run status -> the badge kind (data-display.mjs) and the words. */
export const RUN_STATES = {
  queued: { kind: "neutral", phrase: "排队中" },
  running: { kind: "progress", phrase: "进行中" },
  paused: { kind: "action", phrase: "已暂停" },
  stopped: { kind: "neutral", phrase: "已停止" },
  complete: { kind: "success", phrase: "已完成" },
  partial: { kind: "action", phrase: "部分完成" },
  failed: { kind: "failure", phrase: "失败" },
};

export const JOB_STATES = {
  queued: { kind: "neutral", phrase: "等待中" },
  running: { kind: "progress", phrase: "进行中" },
  complete: { kind: "success", phrase: "已完成" },
  failed: { kind: "failure", phrase: "失败" },
  stopped: { kind: "neutral", phrase: "已停止" },
};

const IDLE_STATE = { kind: "neutral", phrase: "待命" };
const JOB_STATUSES = Object.keys(JOB_STATES);
const WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];

export function runState(status) {
  return RUN_STATES[status] ?? RUN_STATES.queued;
}

export function jobState(status) {
  return JOB_STATES[status] ?? JOB_STATES.queued;
}

const list = (value) => (Array.isArray(value) ? value : []);
const text = (value) => (typeof value === "string" ? value : "");

/** How many jobs are in each state, and the share that has reached an end (complete, failed or stopped). */
export function progressCounts(run) {
  const counts = { total: 0, queued: 0, running: 0, complete: 0, failed: 0, stopped: 0, percent: 0 };
  for (const job of list(run?.tasks)) {
    counts.total += 1;
    if (JOB_STATUSES.includes(job?.status)) counts[job.status] += 1;
    else counts.queued += 1;
  }
  const ended = counts.complete + counts.failed + counts.stopped;
  counts.percent = counts.total ? Math.round((ended / counts.total) * 100) : 0;
  return counts;
}

/** Which controls a run offers.  The server decides in the end; this only hides what can never apply. */
export function runActions(run) {
  const none = { pause: false, resume: false, stop: false, summarize: false };
  if (!run) return none;
  const status = run.status;
  const done = progressCounts(run).complete;
  return {
    pause: status === "queued" || status === "running",
    resume: status === "paused",
    stop: status === "queued" || status === "running" || status === "paused",
    summarize: done > 0 && (status === "running" || status === "paused" || status === "partial" || status === "stopped" || status === "failed"),
  };
}

export function isActive(run) {
  return run?.status === "queued" || run?.status === "running" || run?.status === "paused";
}

/** The control request body for a run; task_id and bot_id are only added when given. */
export function controlBody(action, run, extra = {}) {
  const body = { action, run_id: run.id };
  if (extra.task_id) body.task_id = extra.task_id;
  if (extra.bot_id) body.bot_id = extra.bot_id;
  return body;
}

/** The name to show for a bot: the owner's bot list first, then the author frozen on its last message, then a plain note that it is gone. */
export function botName(botId, bots, room) {
  const bot = list(bots).find((item) => item?.id === botId);
  if (bot?.name) return bot.name;
  const message = [...list(room?.messages)].reverse().find((item) => item?.bot_id === botId && text(item.author));
  return message ? message.author : "已移除的成员";
}

export function memberRole(botId, room) {
  return text(list(room?.members).find((member) => member?.bot_id === botId)?.role);
}

/** The members of the room with name, role, whether they host, and what they do in the run's current round. */
export function memberRows(room, bots) {
  const run = room?.run ?? null;
  const rank = { running: 5, failed: 4, queued: 3, complete: 2, stopped: 1 };
  return list(room?.members).map((member) => {
    const jobs = list(run?.tasks).filter((job) => job?.bot_id === member.bot_id && job.round === run.round);
    const top = jobs.reduce((best, job) => (!best || (rank[job.status] ?? 0) > (rank[best.status] ?? 0) ? job : best), null);
    const state = top ? jobState(top.status) : IDLE_STATE;
    return { bot_id: member.bot_id, name: botName(member.bot_id, bots, room), role: text(member.role), host: member.bot_id === room.host_id, status: top ? top.status : "idle", kind: state.kind, phrase: state.phrase };
  });
}

export function roundLabel(round) {
  const number = Math.max(1, Math.trunc(Number(round)) || 1);
  return { number, opening: number === 1 };
}

/** The jobs of a run grouped by round (ascending), each job with its bot's name and role, and a readable error. */
export function stageRows(room, bots) {
  const run = room?.run;
  const groups = new Map();
  for (const job of list(run?.tasks)) {
    const round = roundLabel(job.round).number;
    const row = { id: job.id, bot_id: job.bot_id, name: botName(job.bot_id, bots, room), role: memberRole(job.bot_id, room), assignment: text(job.assignment), status: job.status, ...jobState(job.status), error: job.status === "failed" || text(job.error) ? errorSummary(job.error) : null };
    if (!groups.has(round)) groups.set(round, []);
    groups.get(round).push(row);
  }
  return [...groups.keys()].sort((a, b) => a - b).map((round) => ({ round, opening: round === 1, current: round === roundLabel(run?.round).number, jobs: groups.get(round) }));
}

/** The names of the bots working right now (running jobs), or, when none runs, those next in line. */
export function liveNames(room, bots) {
  const jobs = list(room?.run?.tasks);
  const running = jobs.filter((job) => job?.status === "running");
  const pick = running.length ? running : jobs.filter((job) => job?.status === "queued");
  return { running: running.length > 0, names: [...new Set(pick.map((job) => botName(job.bot_id, bots, room)))] };
}

const ERROR_PATTERNS = [
  [/time(d)?\s*out|超时/i, "响应超时"],
  [/rate.?limit|too many|429|限流|频繁/i, "模型请求过于频繁"],
  [/401|403|unauthori[sz]ed|forbidden|api.?key|credential|认证|密钥|未配置/i, "模型或密钥不可用"],
  [/not.?found|404|removed|deleted|不存在|已删除|已移除/i, "成员或资料已不可用"],
  [/quota|budget|额度|余额|insufficient/i, "额度不足"],
  [/cancel|abort|中断|取消/i, "已被中断"],
];

/** A failure as {title, detail}: a short Chinese title for the usual causes, and the server's own words trimmed to one readable line. */
export function errorSummary(raw) {
  const whole = text(raw).replace(/\s+/g, " ").trim();
  if (!whole) return { title: "未能完成，原因未记录", detail: "" };
  const known = ERROR_PATTERNS.find(([pattern]) => pattern.test(whole));
  const detail = whole.length > ERROR_MAX ? `${whole.slice(0, ERROR_MAX).trimEnd()}…` : whole;
  return { title: known ? known[1] : "未能完成", detail };
}

/** The members a failed job can move to: everyone in the room now except the bot that failed. */
export function alternates(room, bots, job) {
  return list(room?.members).filter((member) => member?.bot_id !== job?.bot_id).map((member) => ({ bot_id: member.bot_id, name: botName(member.bot_id, bots, room), role: text(member.role) }));
}

const pad = (value) => String(value).padStart(2, "0");

/** The schedule as data for the panel to phrase: kind, the Beijing time, weekday, symbol and threshold.  A temporary room never triggers. */
export function scheduleView(room) {
  const schedule = room?.schedule ?? null;
  const kind = room?.temporary ? "temporary" : schedule?.kind ?? "off";
  const hour = Number.isInteger(schedule?.hour) ? Math.min(23, Math.max(0, schedule.hour)) : 0;
  const weekday = Number.isInteger(schedule?.weekday) ? Math.min(6, Math.max(0, schedule.weekday)) : 0;
  const threshold = typeof schedule?.threshold === "number" && Number.isFinite(schedule.threshold) ? schedule.threshold : null;
  return { kind, active: kind !== "off" && kind !== "temporary", time: `${pad(hour)}:00`, weekday: WEEKDAYS[weekday], symbol: text(schedule?.symbol).trim(), threshold, instruction: text(schedule?.instruction).trim(), last: room?.last_trigger_at ?? null };
}

/** The notes that match the query in their text or company symbol (case-insensitive, every word must match), newest first. */
export function filterNotes(notes, query) {
  const words = text(query).toLowerCase().split(/\s+/).filter(Boolean);
  const stamp = (note) => Date.parse(note?.created_at) || 0;
  return list(notes)
    .filter((note) => {
      const haystack = `${text(note?.text)} ${text(note?.symbol)}`.toLowerCase();
      return words.every((word) => haystack.includes(word));
    })
    .map((note, index) => ({ note, index }))
    .sort((a, b) => stamp(b.note) - stamp(a.note) || a.index - b.index)
    .map((item) => item.note);
}

/** What a note points back to: the message it was pinned from, with its author and a short excerpt, or that it is not in the record any more. */
export function noteOrigin(room, note) {
  if (!note?.message_id) return null;
  const message = list(room?.messages).find((item) => item?.id === note.message_id);
  if (!message) return { id: note.message_id, found: false, author: "", excerpt: "" };
  const flat = text(message.text).replace(/\s+/g, " ").trim();
  return { id: message.id, found: true, author: text(message.author), excerpt: flat.length > 120 ? `${flat.slice(0, 120).trimEnd()}…` : flat };
}

/** A new note as the form holds it -> {ok, body, error}: text trimmed and 1..3000 characters, symbol trimmed, upper-cased and empty or a US ticker (SYMBOL_PATTERN). */
export function noteDraft(textValue, symbolValue) {
  const body = text(textValue).trim();
  const symbol = text(symbolValue).trim().toUpperCase();
  const length = Array.from(body).length;
  let error = "";
  if (!length) error = "请先写下要保存的内容";
  else if (length > NOTE_MAX) error = "内容过长";
  else if (symbol && !SYMBOL_PATTERN.test(symbol)) error = "公司代码格式不正确";
  return { ok: !error, error, length, body: { text: body, symbol, message_id: null } };
}
