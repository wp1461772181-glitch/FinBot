// 投研群组 page model (5.1-5.5): pure helpers for the /teams page (no markup, no fetching).  Which room response wins, when to poll,
// how a copied or templated group is seeded, what a group's row and live indicator say.  Nothing here reads a clock, a window or a
// network: the page passes everything in.

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

/**
 * A room is polled this often while a run is queued or running, and this often while it is only waiting (a conversation that is quiet,
 * paused, or scheduled).  A hidden page is not polled at all.
 */
export const ACTIVE_POLL_MS = 1000;
export const IDLE_POLL_MS = 10000;
/** After the reader's own save the room is read at the active pace this many times even if no run shows yet (the run may start a moment later). */
export const GRACE_READS = 3;
/** The list of groups is re-read this often while one of them is running, and this often otherwise (only while the list itself is on screen). */
export const LIST_POLL_MS = 3000;
export const LIST_IDLE_POLL_MS = 30000;

/** The canonical (lower-case) id from an address segment, or "" when it is not a UUID. */
export function teamParam(raw) {
  const value = typeof raw === "string" ? raw.trim().toLowerCase() : "";
  return UUID.test(value) ? value : "";
}

/** The page's own address: the list, or one group. */
export function teamPath(id) {
  return id ? `/teams/${id}` : "/teams";
}

/** Whether the room has a run that is working now. */
export function isLive(room) {
  const status = room?.run?.status;
  return status === "queued" || status === "running";
}

/** Whether the room has a schedule that can fire (temporary rooms never do). */
export function isScheduled(room) {
  return Boolean(room) && !room.temporary && room.schedule?.kind !== undefined && room.schedule.kind !== "off";
}

/** Whether the room is a conversation (the chat mode, or a run that is one): it stays open to new messages, so it is read even when quiet. */
export function isChat(room) {
  return room?.mode === "chat" || room?.run?.mode === "chat";
}

/** Whether the room's run can still be stopped by the reader (it works, or it is paused). */
export function isStoppable(room) {
  const status = room?.run?.status;
  return status === "queued" || status === "running" || status === "paused";
}

/** The control that stops the room's run (through the page's one control action), or null when there is nothing to stop. */
export function stopBody(room) {
  return isStoppable(room) && room.run?.id ? { action: "stop", run_id: room.run.id } : null;
}

/** Back-off after failed reads: 2, 4, 8, 16, then 30 s. */
export function retryDelay(failures) {
  const n = Math.max(1, Math.floor(Number(failures) || 1));
  return Math.min(30000, 2000 * 2 ** (n - 1));
}

/**
 * How long to wait before the next read of a room, or null for "do not poll".  A hidden page does not poll (it reads again when it
 * shows).  After failures the wait grows, but only for a room that is on screen (a group that never loads is retried by hand).
 * `grace`: reads left at the active pace after the reader's own save, whatever the room shows.
 */
export function pollDelay(room, { hidden = false, failures = 0, grace = 0 } = {}) {
  if (!room || hidden) return null;
  if (failures > 0) return retryDelay(failures);
  if (isLive(room) || grace > 0) return ACTIVE_POLL_MS;
  if (isChat(room) || room.run?.status === "paused" || isScheduled(room)) return IDLE_POLL_MS;
  return null;
}

/** How long to wait before re-reading the list of groups, or null.  Quiet lists are read slowly so new activity (a dot) still shows. */
export function listDelay(rooms, { hidden = false, failures = 0 } = {}) {
  if (hidden || !Array.isArray(rooms)) return null;
  if (failures > 0) return retryDelay(failures);
  return rooms.some(isLive) ? LIST_POLL_MS : LIST_IDLE_POLL_MS;
}

/**
 * The small live indicator of the open room: "stale" when the last read failed, "live" while a run works, "idle" otherwise, "none" without a
 * room.  The page draws a dot and a short text from it.
 */
export function syncStatus(room, { stale = false } = {}) {
  if (!room) return "none";
  if (stale) return "stale";
  return isLive(room) ? "live" : "idle";
}

export const SYNC_PHRASE = { live: "实时同步中", idle: "已同步", stale: "同步中断，稍后自动重试", none: "" };

function stamp(value) {
  const time = typeof value === "string" ? Date.parse(value) : NaN;
  return Number.isFinite(time) ? time : 0;
}

/** A short text that changes whenever anything a reader can see in the room changes. */
export function roomSignature(room) {
  const run = room?.run;
  const messages = Array.isArray(room?.messages) ? room.messages : [];
  const notes = Array.isArray(room?.notes) ? room.notes : [];
  const tasks = Array.isArray(run?.tasks) ? run.tasks.map((job) => `${job.id}:${job.status}:${job.round}:${job.activity ?? ""}`).join(",") : "";
  return [
    room?.version, room?.updated_at, room?.last_trigger_at ?? "", room?.mode ?? "",
    run ? `${run.id}|${run.status}|${run.mode ?? ""}|${run.round}|${run.updated_at}|${run.calls}|${tasks}` : "-",
    `${messages.length}:${messages.at(-1)?.id ?? ""}`, `${notes.length}:${notes.at(-1)?.id ?? ""}`,
  ].join("#");
}

/**
 * Which of two copies of the same room to keep: a response never takes the page back to an older version, and never replaces the current
 * object with an identical one (so a poll that finds nothing new draws nothing).  A different room (or none yet) is accepted as it is.
 */
export function acceptRoom(current, incoming) {
  if (!incoming) return current ?? null;
  if (!current || current.id !== incoming.id) return incoming;
  const have = Number(current.version), got = Number(incoming.version);
  if (Number.isFinite(have) && Number.isFinite(got) && have !== got) return got > have ? incoming : current;
  if (stamp(incoming.updated_at) < stamp(current.updated_at)) return current;
  return roomSignature(incoming) === roomSignature(current) ? current : incoming;
}

/** The list form of a room: no messages, no notes. */
export function summarize(room) {
  return { ...room, messages: [], notes: [] };
}

/** One room (just read or just saved) put into the list: in its place if it is there, else first. */
export function patchList(rooms, room) {
  const list = Array.isArray(rooms) ? rooms : [];
  const summary = summarize(room);
  const at = list.findIndex((item) => item.id === room.id);
  if (at < 0) return [summary, ...list];
  const kept = acceptRoom(list[at], summary);
  if (kept === list[at]) return list;
  return list.map((item, index) => (index === at ? kept : item));
}

/**
 * A freshly read list against the one on screen: an entry never goes back to an older version, and a group that was saved while the read
 * was under way (`keep`: its id) stays even when the read, begun earlier, does not know it.  Returns `prev` itself when nothing changed.
 */
export function mergeList(prev, incoming, keep = new Set()) {
  const before = Array.isArray(prev) ? prev : [];
  const byId = new Map(before.map((room) => [room.id, room]));
  const next = incoming.map((room) => { const old = byId.get(room.id); return old ? acceptRoom(old, room) : room; });
  const known = new Set(next.map((room) => room.id));
  const missing = before.filter((room) => keep.has(room.id) && !known.has(room.id));
  const merged = [...missing, ...next];
  return merged.length === before.length && merged.every((room, index) => room === before[index]) ? before : merged;
}

/**
 * Run one task at a time: while one is under way, `run` returns that same promise instead of starting another.  The task must not throw
 * (it reports its own failure); the gate opens again whenever it settles.
 */
export function singleFlight() {
  let current = null;
  return {
    busy: () => current !== null,
    run(task) {
      if (current) return current;
      const started = Promise.resolve().then(task).finally(() => { if (current === started) current = null; });
      current = started;
      return started;
    },
  };
}

// ---- seeds for a new group -------------------------------------------------------------------------------------------------------------

/** Never on: a copy or a template starts without a trigger, whatever the group it came from had. */
export function offSchedule() {
  return { kind: "off", symbol: "", threshold: null, hour: 9, weekday: 0, instruction: "" };
}

const NAME_BASE = 30;

/**
 * The configuration of a room as a seed for a new one (复制为新群): the same people, roles and way of working, a new name, and NO schedule
 * (a copy that fires on its own would be a second trigger nobody asked for).  Members whose bot is gone are left out.
 */
export function cloneSeed(room, botIds, suffix) {
  const known = new Set(botIds);
  const members = room.members.filter((member) => known.has(member.bot_id)).map((member) => ({ bot_id: member.bot_id, role: member.role }));
  const name = [...String(room.name ?? "")].slice(0, NAME_BASE).join("");
  return {
    name: suffix ? `${name} ${suffix}` : name,
    topic: room.topic,
    ...(room.model ? { model: room.model } : {}),
    host_id: members.some((member) => member.bot_id === room.host_id) ? room.host_id : (members[0]?.bot_id ?? ""),
    members,
    mode: room.mode,
    rounds: room.rounds,
    temporary: room.temporary,
    schedule: offSchedule(),
  };
}

/**
 * Starting points offered by 新建群.  All of them are conversations (mode "chat"): no seat leads, so the roles are only what each person
 * brings.  The words are Chinese UI phrases: callers run them through t().
 */
export const TEMPLATES = [
  { id: "earnings", name: "财报前瞻", topic: "财报发布前的看点：业绩预期、关键指标和主要风险。", mode: "chat", rounds: 2, roles: ["基本面", "风险", "估值"] },
  { id: "debate", name: "多空辩论", topic: "围绕一个标的的多空观点，各自举证、互相质疑。", mode: "chat", rounds: 2, roles: ["多方", "空方", "观察员"] },
  { id: "review", name: "研究评审", topic: "把一份研究结论摆出来，大家一起挑错、补证据。", mode: "chat", rounds: 2, roles: ["研究员", "评审", "风险"] },
];

/** The bots a template may fill its seats with: visible ones, pinned first.  The reader reviews and changes them in the settings before saving. */
export function usableBots(bots) {
  const visible = (Array.isArray(bots) ? bots : []).filter((bot) => !bot.hidden);
  return [...visible.filter((bot) => bot.pinned), ...visible.filter((bot) => !bot.pinned)];
}

/** Whether a template can be offered: it needs two bots. */
export function templateReady(bots) {
  return usableBots(bots).length >= 2;
}

/** A template as a seed (names and roles through `t`), or null when there are not two bots to seat. */
export function templateSeed(template, bots, t = (text) => text) {
  const pool = usableBots(bots);
  const seats = Math.min(template.roles.length, pool.length);
  if (seats < 2) return null;
  const members = template.roles.slice(0, seats).map((role, index) => ({ bot_id: pool[index].id, role: t(role) }));
  return { name: t(template.name), topic: t(template.topic), host_id: members[0].bot_id, members, mode: template.mode, rounds: template.rounds, temporary: false, schedule: offSchedule() };
}

// ---- labels ----------------------------------------------------------------------------------------------------------------------------

const STATUS = {
  queued: { kind: "neutral", label: "排队中" },
  running: { kind: "progress", label: "研究中" },
  paused: { kind: "action", label: "已暂停" },
  stopped: { kind: "neutral", label: "已停止" },
  complete: { kind: "success", label: "已完成" },
  partial: { kind: "action", label: "部分完成" },
  failed: { kind: "failure", label: "未完成" },
};

/** The badge of a room's run ({kind, label} with a Chinese phrase to translate), or null when it has none. */
export function runBadge(room) {
  const status = room?.run?.status;
  return status && STATUS[status] ? STATUS[status] : null;
}

const TRIGGERS = { daily: "每日触发", weekly: "每周触发", filing: "新财报触发", price_above: "价格上破触发", price_below: "价格下破触发" };

/** The phrase for a room's schedule ("" when it has none that can fire). */
export function triggerLabel(room) {
  return isScheduled(room) ? (TRIGGERS[room.schedule.kind] ?? "") : "";
}

// ---- a group as a conversation: live activity, row preview, unread --------------------------------------------------------------------

/** What a bot is doing in a live run, as the page says it (Chinese phrases to translate; `{name}` is the bot's name). */
export const ACTIVITY_PHRASE = {
  typing: "{name} 正在输入",
  researching: "{name} 正在查资料",
  listening: "{name} 正在看消息",
  working: "{name} 正在研究",
};
const NAMELESS_PHRASE = "群里正在讨论";
/** Several members write or research at once: the first is named, the rest counted (`{n}` is the number of members, the named one included). */
export const MANY_PHRASE = "{name} 等 {n} 位正在发言";

/**
 * Who is doing what in a room whose run works now: {botId, activity, others} (activity is the job's own "typing" | "researching", or "working" for a
 * running job of an explicit mode that reports none), or null when nothing runs.  Only a running job names a bot, and typing comes before
 * researching; `others` counts the other members who write or work at the same time.  Members that only listen (each decides for itself) and jobs that
 * have not started are never named, so no one is shown as "next": with only those left the answer is {botId: null, activity: "listening" in a
 * conversation, "working" elsewhere}.  Jobs of an earlier round, and ended ones, are skipped.
 */
export function liveActivity(room) {
  if (!isLive(room)) return null;
  const run = room.run;
  const stale = (job) => typeof job?.round === "number" && typeof run?.round === "number" && job.round < run.round;
  const jobs = Array.isArray(run?.tasks) ? run.tasks.filter((job) => job?.status === "running" && job.activity !== "listening" && !stale(job)) : [];
  const rank = (job) => (job.activity === "typing" ? 0 : job.activity === "researching" ? 1 : 2);
  const job = [...jobs].sort((a, b) => rank(a) - rank(b))[0];
  if (!job) return { botId: null, activity: run?.mode === "chat" ? "listening" : "working", others: 0 };
  const others = new Set(jobs.map((item) => item.bot_id ?? null));
  others.delete(job.bot_id ?? null);
  return { botId: job.bot_id ?? null, activity: job.activity === "typing" || job.activity === "researching" ? job.activity : "working", others: others.size };
}

/** The phrase (to translate; `{name}` and `{n}` to fill) for an activity; a plain one when no bot is named, and a counted one when several are busy. */
export function activityPhrase(activity, named = true) {
  if (!named) return NAMELESS_PHRASE;
  if (activity && typeof activity === "object" && activity.others > 0) return MANY_PHRASE;
  return ACTIVITY_PHRASE[activity?.activity ?? activity] ?? ACTIVITY_PHRASE.working;
}

const PREVIEW_MAX = 80;

/** One line of text: markdown marks and line breaks gone, runs of spaces folded, cut to `max` characters with an ellipsis. */
export function oneLine(value, max = PREVIEW_MAX) {
  const flat = String(value ?? "").replace(/[`*_>#~|]+/g, " ").replace(/\s+/g, " ").trim();
  const chars = [...flat];
  return chars.length > max ? `${chars.slice(0, max).join("").trimEnd()}…` : flat;
}

/** The newest message a reader would call part of the talk (not a system notice), or null.  A list read carries none; the open room does. */
export function lastMessage(room) {
  const messages = Array.isArray(room?.messages) ? room.messages : [];
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message && message.kind !== "system" && oneLine(message.text)) return message;
  }
  return null;
}

/**
 * The second line of a group's row: the newest message ("who: text") when the room carries one, else the topic.
 * Returns {kind: "message" | "topic" | "none", who, text}.
 */
export function rowPreview(room) {
  const message = lastMessage(room);
  if (message) return { kind: "message", who: message.kind === "user" ? "" : String(message.author ?? ""), text: oneLine(message.text), from: message.kind === "user" ? "user" : "bot" };
  const topic = oneLine(room?.topic);
  return topic ? { kind: "topic", who: "", text: topic, from: "none" } : { kind: "none", who: "", text: "", from: "none" };
}

const SEEN_MAX = 200;

function time(value) {
  const parsed = typeof value === "string" ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? parsed : 0;
}

/** The stored "last seen" stamps ({groupId: ISO time}) from the text kept in the browser; anything unreadable is an empty record. */
export function parseSeen(raw) {
  try {
    const value = JSON.parse(String(raw ?? ""));
    if (!value || typeof value !== "object" || Array.isArray(value)) return {};
    const out = {};
    for (const [id, stamp] of Object.entries(value)) if (UUID.test(id) && time(stamp)) out[id] = stamp;
    return out;
  } catch {
    return {};
  }
}

/** The record as text to keep: the newest 200 groups only. */
export function serializeSeen(seen) {
  const entries = Object.entries(seen).sort((a, b) => time(b[1]) - time(a[1])).slice(0, SEEN_MAX);
  return JSON.stringify(Object.fromEntries(entries));
}

/** The record with a group seen up to `stamp`; the same object when that is not newer than what it holds (and for a bad id or stamp). */
export function markSeen(seen, id, stamp) {
  if (!UUID.test(String(id)) || !time(stamp) || time(seen[id]) >= time(stamp)) return seen;
  return { ...seen, [id]: stamp };
}

/** Groups never seen before count as seen as of now (a first visit is not "new activity").  The same object when there is nothing to add. */
export function baselineSeen(seen, rooms) {
  let next = seen;
  for (const room of Array.isArray(rooms) ? rooms : []) if (!(room.id in next)) next = markSeen(next, room.id, room.updated_at);
  return next;
}

/** Whether a group has activity newer than what the reader last saw there. */
export function isUnread(room, seen) {
  const at = seen?.[room?.id];
  return Boolean(at) && time(room.updated_at) > time(at);
}

/** The members of a room, in order, whose bot is known: `[{member, bot}]`.  Members whose bot is gone are left out. */
export function knownMembers(room, bots) {
  const list = Array.isArray(bots) ? bots : [];
  const out = [];
  for (const member of Array.isArray(room?.members) ? room.members : []) {
    const bot = list.find((item) => item?.id === member.bot_id);
    if (bot) out.push({ member, bot });
  }
  return out;
}
