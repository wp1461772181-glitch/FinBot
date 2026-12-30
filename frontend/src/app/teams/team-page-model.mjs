// 投研群组 page model (5.1-5.4): pure helpers for the /teams page (no markup, no fetching).  Which room response wins, when to poll,
// how a copied or templated group is seeded.  Nothing here reads a clock, a window or a network: the page passes everything in.

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

/** A room is polled this often while a run is queued or running, and this often while it is only waiting (paused, or scheduled). */
export const ACTIVE_POLL_MS = 2000;
export const IDLE_POLL_MS = 20000;
/** A list of groups is re-read this often while one of them is running (only while the list itself is on screen). */
export const LIST_POLL_MS = 5000;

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

/** Seconds-ish back-off after failed reads: 5, 10, 20, then 30 s. */
export function retryDelay(failures) {
  const n = Math.max(1, Math.floor(Number(failures) || 1));
  return Math.min(30000, 5000 * 2 ** (n - 1));
}

/**
 * How long to wait before the next read of a room, or null for "do not poll".  A hidden page does not poll (it reads again when it
 * shows).  After failures the wait grows, but only for a room that is on screen (a group that never loaded is retried by hand).
 */
export function pollDelay(room, { hidden = false, failures = 0 } = {}) {
  if (!room || hidden) return null;
  if (failures > 0) return retryDelay(failures);
  if (isLive(room)) return ACTIVE_POLL_MS;
  if (room.run?.status === "paused" || isScheduled(room)) return IDLE_POLL_MS;
  return null;
}

/** How long to wait before re-reading the list of groups, or null. */
export function listDelay(rooms, { hidden = false, failures = 0 } = {}) {
  if (hidden || !Array.isArray(rooms)) return null;
  if (failures > 0) return retryDelay(failures);
  return rooms.some(isLive) ? LIST_POLL_MS : null;
}

function stamp(value) {
  const time = typeof value === "string" ? Date.parse(value) : NaN;
  return Number.isFinite(time) ? time : 0;
}

/** A short text that changes whenever anything a reader can see in the room changes. */
export function roomSignature(room) {
  const run = room?.run;
  const messages = Array.isArray(room?.messages) ? room.messages : [];
  const notes = Array.isArray(room?.notes) ? room.notes : [];
  const tasks = Array.isArray(run?.tasks) ? run.tasks.map((job) => `${job.id}:${job.status}:${job.round}`).join(",") : "";
  return [
    room?.version, room?.updated_at, room?.last_trigger_at ?? "",
    run ? `${run.id}|${run.status}|${run.round}|${run.updated_at}|${run.calls}|${tasks}` : "-",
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

/** Starting points offered by 新建群.  The words are Chinese UI phrases: callers run them through t(). */
export const TEMPLATES = [
  { id: "earnings", name: "财报前瞻", topic: "财报发布前的看点：业绩预期、关键指标和主要风险。", mode: "parallel", rounds: 2, roles: ["主持汇总", "基本面", "风险"] },
  { id: "debate", name: "多空辩论", topic: "围绕一个标的的多空观点，各自举证、互相质疑。", mode: "debate", rounds: 3, roles: ["主持", "多方", "空方"] },
  { id: "review", name: "研究评审", topic: "一人起草研究结论，另一人挑错，主持人收口。", mode: "review", rounds: 2, roles: ["主持", "研究员", "评审"] },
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
