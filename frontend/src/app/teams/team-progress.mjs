// The pure rules of the team side panel (投研群组 5.1-5.5, 群详情): what a run's status allows, how its jobs group into rounds and members, how a failure
// reads, how the schedule is described, how the shared materials (notes) are filtered, linked and validated, how the local chat history is searched, and
// what the panel shows for a normal conversation (mode "chat": who is typing or researching, never a task dashboard or a leader).  No React, no clock,
// no network: the panel passes data in and shows what comes out.  Phrases are Chinese keys; the panel wraps each with t().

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

/** What a member is doing in a conversation (Job.activity).  A job without one that is running counts as typing. */
export const ACTIVITY_STATES = {
  typing: { kind: "progress", phrase: "正在输入" },
  researching: { kind: "progress", phrase: "正在查资料" },
};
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

/** A normal conversation: the run is in mode "chat", or, with no run yet, the room's default mode is.  A run switched to an explicit mode is not. */
export function isChatRoom(room) {
  const run = room?.run;
  return (run ? run.mode : room?.mode) === "chat";
}

/** "listening" | "typing" | "researching" for a job.  Anything else, or nothing, reads as typing. */
export function jobActivity(job) {
  const value = job?.activity;
  return value === "listening" || value === "researching" ? value : "typing";
}

/** Whether a run is working now (queued or running).  A paused or ended run has nobody typing, whatever its jobs still say. */
function isWorking(run) {
  return run?.status === "queued" || run?.status === "running";
}

/** A job from a round before the run's current one: its state is old news and is never shown as live. */
function isStale(job, run) {
  return typeof job?.round === "number" && typeof run?.round === "number" && job.round < run.round;
}

/**
 * The jobs of a working run that say something live about its members: queued or running, from the current round.  A finished job is invisible.
 * Every member decides for itself, so several jobs of different members run at once, and no job names who "goes next".
 */
function liveJobs(run) {
  if (!isWorking(run)) return [];
  return list(run.tasks).filter((job) => (job?.status === "running" || job?.status === "queued") && !isStale(job, run));
}

/**
 * In a conversation a member is shown as typing or researching only while a running job of theirs writes or researches.  A listening job (their own
 * decision) and a job that has not started never show per member: waiting is not a turn, and nobody is named as "next".
 */
function chatMember(run, botId) {
  const running = liveJobs(run).filter((job) => job.bot_id === botId && job.status === "running" && jobActivity(job) !== "listening");
  const top = running.find((job) => jobActivity(job) === "researching") ?? running[0] ?? null;
  if (top) return { status: "running", activity: jobActivity(top), ...ACTIVITY_STATES[jobActivity(top)] };
  return { status: "idle", activity: "", ...IDLE_STATE };
}

/** The members of the room with name, role, whether they host, and what they do in the run's current round.  In a conversation nobody hosts. */
export function memberRows(room, bots) {
  const run = room?.run ?? null;
  const rank = { running: 5, failed: 4, queued: 3, complete: 2, stopped: 1 };
  if (isChatRoom(room)) {
    return list(room?.members).map((member) => ({ bot_id: member.bot_id, name: botName(member.bot_id, bots, room), role: text(member.role), host: false, ...chatMember(run, member.bot_id) }));
  }
  return list(room?.members).map((member) => {
    const jobs = list(run?.tasks).filter((job) => job?.bot_id === member.bot_id && job.round === run.round);
    const top = jobs.reduce((best, job) => (!best || (rank[job.status] ?? 0) > (rank[best.status] ?? 0) ? job : best), null);
    const state = top ? jobState(top.status) : IDLE_STATE;
    return { bot_id: member.bot_id, name: botName(member.bot_id, bots, room), role: text(member.role), host: member.bot_id === (run?.coordinator_id || room.host_id), status: top ? top.status : "idle", kind: state.kind, phrase: state.phrase };
  });
}

export function roundLabel(round) {
  const number = Math.max(1, Math.trunc(Number(round)) || 1);
  return { number, opening: number === 1 };
}

function jobRow(job, room, bots) {
  return { id: job.id, bot_id: job.bot_id, name: botName(job.bot_id, bots, room), role: memberRole(job.bot_id, room), assignment: text(job.assignment), status: job.status, ...jobState(job.status), error: job.status === "failed" || text(job.error) ? errorSummary(job.error) : null };
}

/** The jobs of a run grouped by round (ascending), each job with its bot's name and role, and a readable error. */
export function stageRows(room, bots) {
  const run = room?.run;
  const groups = new Map();
  for (const job of list(run?.tasks)) {
    const round = roundLabel(job.round).number;
    const row = jobRow(job, room, bots);
    if (!groups.has(round)) groups.set(round, []);
    groups.get(round).push(row);
  }
  return [...groups.keys()].sort((a, b) => a - b).map((round) => ({ round, opening: round === 1, current: round === roundLabel(run?.round).number, jobs: groups.get(round) }));
}

/**
 * What the panel shows of a conversation: who is typing or researching right now (each member once, researching first), how many other members are only
 * listening (each deciding for themselves; a number, never names), and every failed job, so a failure is never hidden.  Nothing is "live" unless the run
 * is queued or running, and a job from an earlier round or one that has ended is skipped.  Empty outside a conversation.
 */
export function chatView(room, bots) {
  if (!isChatRoom(room)) return { chat: false, activity: [], listening: 0, failures: [] };
  const run = room?.run;
  const seen = new Map();
  const readers = new Set();
  const members = new Set(list(room?.members).map((member) => member?.bot_id));
  for (const job of liveJobs(run)) {
    const activity = jobActivity(job);
    if (activity === "listening") {
      if (members.has(job.bot_id)) readers.add(job.bot_id);
      continue;
    }
    if (job.status !== "running") continue;
    if (!seen.has(job.bot_id) || activity === "researching") seen.set(job.bot_id, { bot_id: job.bot_id, name: botName(job.bot_id, bots, room), activity, phrase: ACTIVITY_STATES[activity].phrase });
  }
  const order = list(room?.members).map((member) => member?.bot_id);
  const place = (row) => { const at = order.indexOf(row.bot_id); return at < 0 ? order.length : at; };
  const rank = (row) => (row.activity === "researching" ? 0 : 1);
  const activity = [...seen.values()].sort((a, b) => rank(a) - rank(b) || place(a) - place(b));
  const listening = [...readers].filter((id) => !seen.has(id)).length;
  return { chat: true, activity, listening, failures: list(run?.tasks).filter((job) => job?.status === "failed").map((job) => jobRow(job, room, bots)) };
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

const URL_PATTERN = /https?:\/\/[A-Za-z0-9\-._~:/?#[\]@!$&'()*+,;=%]+/gi;

function cleanLink(raw) {
  let link = raw.replace(/[.,;:!?'*]+$/, "");
  while (link.endsWith(")") && link.split(")").length > link.split("(").length) link = link.slice(0, -1).replace(/[.,;:!?'*]+$/, "");
  try {
    const url = new URL(link);
    return url.protocol === "http:" || url.protocol === "https:" ? { link, href: url.href } : null;
  } catch {
    return null;
  }
}

/** A material's text as parts: plain text and http(s) links ({type:"link", value, href}).  Only the shape of a URL is read; the text is never interpreted. */
export function splitLinks(value) {
  const source = text(value);
  const parts = [];
  let last = 0;
  for (const match of source.matchAll(URL_PATTERN)) {
    const found = cleanLink(match[0]);
    if (!found) continue;
    if (match.index > last) parts.push({ type: "text", value: source.slice(last, match.index) });
    parts.push({ type: "link", value: found.link, href: found.href });
    last = match.index + found.link.length;
  }
  if (last < source.length) parts.push({ type: "text", value: source.slice(last) });
  return parts;
}

/** "link" when the material holds a web link, else "text". */
export function noteKind(note) {
  return splitLinks(note?.text).some((part) => part.type === "link") ? "link" : "text";
}

/** The filters of the materials list: everything, text only, links only, or what was pinned from a message. */
export const NOTE_KINDS = [
  { value: "all", phrase: "全部资料" },
  { value: "text", phrase: "文字" },
  { value: "link", phrase: "链接" },
  { value: "pinned", phrase: "置顶消息" },
];

/** The notes that match the query in their text or company symbol (case-insensitive, every word must match) and the kind filter (default all), newest first. */
export function filterNotes(notes, query, kind = "all") {
  const words = text(query).toLowerCase().split(/\s+/).filter(Boolean);
  const stamp = (note) => Date.parse(note?.created_at) || 0;
  const wanted = (note) => kind === "pinned" ? Boolean(note?.message_id) : kind === "text" || kind === "link" ? noteKind(note) === kind : true;
  return list(notes)
    .filter((note) => {
      const haystack = `${text(note?.text)} ${text(note?.symbol)}`.toLowerCase();
      return wanted(note) && words.every((word) => haystack.includes(word));
    })
    .map((note, index) => ({ note, index }))
    .sort((a, b) => stamp(b.note) - stamp(a.note) || a.index - b.index)
    .map((item) => item.note);
}

export const HISTORY_LIMIT = 50;
const USER_KEY = "__user";
const SYSTEM_KEY = "__system";

function authorKey(message) {
  if (message?.bot_id) return message.bot_id;
  return message?.kind === "system" ? SYSTEM_KEY : USER_KEY;
}

function authorName(message, bots, room) {
  if (message?.bot_id) return { name: botName(message.bot_id, bots, room), phrase: false };
  if (message?.kind === "system") return { name: "系统", phrase: true };
  return text(message?.author) ? { name: message.author, phrase: false } : { name: "我", phrase: true };
}

/** Everyone who has a message in this room, once each in order of first message: {key, name, phrase}.  phrase is true when name is a fixed Chinese phrase. */
export function historyAuthors(room, bots) {
  const seen = new Map();
  for (const message of list(room?.messages)) {
    const key = authorKey(message);
    if (!seen.has(key)) seen.set(key, { key, ...authorName(message, bots, room) });
  }
  return [...seen.values()];
}

/** The words of a search box, lower-cased. */
export function queryWords(query) {
  return text(query).toLowerCase().split(/\s+/).filter(Boolean);
}

/** A one-line piece of the message around the first hit, at most about 120 characters, cut with "…". */
export function excerptAround(value, words, size = 120) {
  const flat = text(value).replace(/\s+/g, " ").trim();
  if (flat.length <= size) return flat;
  const lower = flat.toLowerCase();
  const hits = words.map((word) => lower.indexOf(word)).filter((index) => index >= 0);
  const first = hits.length ? Math.min(...hits) : 0;
  let start = Math.max(0, Math.min(first - 30, flat.length - size));
  let end = Math.min(flat.length, start + size);
  const low = (index) => { const code = flat.charCodeAt(index); return code >= 0xdc00 && code <= 0xdfff; };
  if (start > 0 && low(start)) start += 1;
  if (end < flat.length && low(end)) end -= 1;
  return `${start > 0 ? "…" : ""}${flat.slice(start, end).trim()}${end < flat.length ? "…" : ""}`;
}

/** A line cut into [{text, hit}] so the panel can mark the words that matched. */
export function highlightParts(value, words) {
  const source = text(value);
  const usable = [...new Set(words.filter(Boolean))].sort((a, b) => b.length - a.length);
  if (!usable.length) return source ? [{ text: source, hit: false }] : [];
  const escape = (word) => word.replace(/[.*+?^$|(){}[\]\\]/g, "\\$&");
  const pattern = new RegExp(`(${usable.map(escape).join("|")})`, "gi");
  return source.split(pattern).map((piece, index) => ({ text: piece, hit: index % 2 === 1 })).filter((part) => part.text !== "");
}

/**
 * A local search of the messages already in the room, newest first.  Every word must be in the message or its author's name; `author` (a key from
 * historyAuthors, or empty for everyone) narrows it.  Nothing is searched until there is a word or an author.
 */
export function searchHistory(room, bots, { query = "", author = "" } = {}, limit = HISTORY_LIMIT) {
  const words = queryWords(query);
  const active = words.length > 0 || Boolean(author);
  if (!active) return { active, words, total: 0, rows: [] };
  const hits = [];
  list(room?.messages).forEach((message, index) => {
    const body = text(message?.text);
    if (!message?.id || !body.trim()) return;
    const key = authorKey(message);
    if (author && key !== author) return;
    const who = authorName(message, bots, room);
    const haystack = `${body} ${who.name}`.toLowerCase();
    if (!words.every((word) => haystack.includes(word))) return;
    hits.push({ index, row: { id: message.id, key, author: who.name, phrase: who.phrase, created_at: text(message.created_at), excerpt: excerptAround(body, words) } });
  });
  const stamp = (row) => Date.parse(row.created_at) || 0;
  hits.sort((a, b) => stamp(b.row) - stamp(a.row) || b.index - a.index);
  return { active, words, total: hits.length, rows: hits.slice(0, Math.max(0, limit)).map((hit) => hit.row) };
}

/** Jumps back to a message once more after the side drawer has closed and the page has settled: `attempt` runs at each delay (ms) through `schedule`. */
export const JUMP_DELAYS = [60, 380];
export function settleJump({ attempt, schedule, delays = JUMP_DELAYS }) {
  delays.forEach((delay, index) => schedule(() => { attempt(index); }, delay));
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
