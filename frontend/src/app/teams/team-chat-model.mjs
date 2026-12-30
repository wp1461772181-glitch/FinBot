// The pure part of the 投研群组 chat (TeamChat.tsx): who a line is addressed to, what a quote is, what goes on the wire, the
// stable request id, the per-room draft, the follow-the-bottom rule and the safe link rule.  No imports, so a test loads it alone.

export const TEXT_LIMIT = 6000;
export const QUOTE_LIMIT = 10;
export const EXCERPT_LIMIT = 500;
export const ROUNDS_MIN = 1;
export const ROUNDS_MAX = 3;
export const ALL_NAME = "所有人";
/** Ordinary conversation.  Every send is this mode unless the sender picked one of EXPLICIT_MODES for that one send. */
export const CHAT_MODE = "chat";
/** The task modes that stay available (one send at a time) behind the composer's "more" actions. */
export const EXPLICIT_MODES = ["host", "parallel", "debate", "review", "free"];
const MODES = [CHAT_MODE, ...EXPLICIT_MODES];

/** A link that may be opened: http(s) only, no embedded credentials.  Returns the normalised address, or "" for anything else. */
export function safeHref(url) {
  try {
    const parsed = new URL(String(url ?? "").trim());
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return "";
    if (parsed.username || parsed.password) return "";
    return parsed.href;
  } catch { return ""; }
}

/** The host of a safe link for the small print under a source; "" when the link is not safe. */
export function hostOf(url) {
  const href = safeHref(url);
  return href ? new URL(href).hostname.replace(/^www\./, "") : "";
}

const WORD = /[A-Za-z0-9_]/;

/** True when `rest` starts with `name` and, for a name that ends in a latin letter or digit, the next character is not one. */
function startsWithName(rest, name) {
  if (!name || !rest.toLowerCase().startsWith(name.toLowerCase())) return false;
  const next = rest.charAt(name.length);
  return !(WORD.test(name.charAt(name.length - 1)) && WORD.test(next));
}

/**
 * The @names written in a line.  `members` is [{ id, name }].  "@所有人" (or "@all") means every member; "@名字" a member by name, the
 * longest name first so "@张三丰" is not read as "@张三".  An @ that follows a letter, digit, dot or underscore (an e-mail) is not a mention.
 * @returns { ids: string[] (in order of appearance, no repeats), all: boolean }
 */
export function parseMentions(text, members) {
  const ids = [];
  let all = false;
  const names = [...members].filter(member => member.name).sort((a, b) => b.name.length - a.name.length);
  const source = String(text ?? "");
  for (let i = 0; i < source.length; i += 1) {
    if (source.charAt(i) !== "@" || (i > 0 && /[A-Za-z0-9_.]/.test(source.charAt(i - 1)))) continue;
    const rest = source.slice(i + 1);
    if (startsWithName(rest, ALL_NAME) || startsWithName(rest, "all")) { all = true; continue; }
    const hit = names.find(member => startsWithName(rest, member.name));
    if (hit && !ids.includes(hit.id)) ids.push(hit.id);
  }
  return { ids, all };
}

/** The bots a turn is aimed at: the chips plus the @names typed, in the room's member order, members only.  [] means nobody in particular. */
export function resolveTargets({ text, chips, members }) {
  const parsed = parseMentions(text, members);
  const wanted = new Set([...chips, ...parsed.ids]);
  return members.filter(member => parsed.all || wanted.has(member.id)).map(member => member.id);
}

/** Selected text as a draft excerpt: line ends unified, blanks collapsed, cut to EXCERPT_LIMIT with an ellipsis. */
export function cleanExcerpt(text) {
  const clean = String(text ?? "").replace(/\r\n?/g, "\n").split("\n").map(line => line.trimEnd()).join("\n").replace(/\n{3,}/g, "\n\n").trim();
  return clean.length > EXCERPT_LIMIT ? `${clean.slice(0, EXCERPT_LIMIT).trimEnd()}…` : clean;
}

/**
 * Add a quote: { message_id, author, excerpt }.  An empty excerpt quotes the whole message (only its id is sent); a selection keeps its
 * text as an excerpt as well.  The same message with the same excerpt is added once, and at most `limit` different messages are quoted.
 * @returns { quotes, added: boolean, full: boolean }
 */
export function addQuote(quotes, entry, limit = QUOTE_LIMIT) {
  const next = { message_id: entry.message_id, author: entry.author ?? "", excerpt: cleanExcerpt(entry.excerpt) };
  if (!next.message_id) return { quotes, added: false, full: false };
  if (quotes.some(q => q.message_id === next.message_id && q.excerpt === next.excerpt)) return { quotes, added: false, full: false };
  const known = new Set(quotes.map(q => q.message_id));
  if (!known.has(next.message_id) && known.size >= limit) return { quotes, added: false, full: true };
  return { quotes: [...quotes, next], added: true, full: false };
}

export function removeQuote(quotes, index) { return quotes.filter((_, i) => i !== index); }

/** The wire's quote_ids: each quoted message once, in order, at most `limit`. */
export function quoteIds(quotes, limit = QUOTE_LIMIT) { return [...new Set(quotes.map(q => q.message_id))].slice(0, limit); }

/** The excerpts as Markdown quotes to put before the typed text ("" when only whole messages are quoted). */
export function quoteBlock(quotes) {
  return quotes.filter(q => q.excerpt).map(q => {
    const lines = q.excerpt.split("\n").map(line => `> ${line}`.trimEnd());
    return `${q.author ? `> **${q.author}**` + "\n" : ""}${lines.join("\n")}\n\n`;
  }).join("");
}

export function clampRounds(rounds, fallback = 2) {
  const n = Math.trunc(Number(rounds));
  return Number.isFinite(n) ? Math.max(ROUNDS_MIN, Math.min(ROUNDS_MAX, n)) : fallback;
}

/**
 * The body of a send, or the reason there is none.  The text on the wire is the excerpts (as Markdown quotes) then what was typed;
 * @names are read from what was typed only, never from a quoted excerpt.
 * @param input { text, quotes, chips, members, mode, rounds, requestId }
 * @returns { ok: true, payload } | { ok: false, reason: "empty" | "too_long" | "no_request" | "bad_mode" }
 */
export function buildSend({ text, quotes = [], chips = [], members, mode, rounds, requestId }) {
  const typed = String(text ?? "").trim();
  if (!typed) return { ok: false, reason: "empty" };
  if (!MODES.includes(mode)) return { ok: false, reason: "bad_mode" };
  if (!requestId) return { ok: false, reason: "no_request" };
  const full = `${quoteBlock(quotes)}${typed}`;
  if (full.length > TEXT_LIMIT) return { ok: false, reason: "too_long" };
  return { ok: true, payload: {
    text: full, mentions: resolveTargets({ text: typed, chips, members }), quote_ids: quoteIds(quotes),
    mode, rounds: clampRounds(rounds), request_id: requestId,
  } };
}

/** How many characters a send would carry (excerpts included), for the counter beside the box. */
export function composedLength(text, quotes) { return quoteBlock(quotes).length + String(text ?? "").trim().length; }

/**
 * The request id of a send.  The same content (room, text, targets, quotes, mode, rounds) keeps the id it was given, so a retry after a
 * failure that the server may have seen is the same request; changed content or a settled send gets a new one.
 */
export function createRequestIds(make) {
  let held = null;
  return {
    idFor(signature) {
      if (!held || held.signature !== signature) held = { signature, id: make() };
      return held.id;
    },
    settled() { held = null; },
  };
}

export function sendSignature(roomId, payload) {
  return JSON.stringify([roomId, payload.text, payload.mentions, payload.quote_ids, payload.mode, payload.rounds]);
}

/** An unsent draft per room, kept outside the component so polling, a closed drawer or a trip to another room does not lose it. */
export function createDraftStore() {
  const drafts = new Map();
  const blank = () => ({ text: "", quotes: [], chips: [], mode: null, rounds: null });
  return {
    read(roomId) { return drafts.get(roomId) ?? blank(); },
    write(roomId, draft) {
      if (!draft.text && !draft.quotes.length && !draft.chips.length && draft.mode === null && draft.rounds === null) drafts.delete(roomId);
      else drafts.set(roomId, draft);
    },
    clear(roomId) { drafts.delete(roomId); },
  };
}

/** Whether the reader is at the end of the thread (so a new line should carry them down) rather than reading something above. */
export function nearBottom(box, slack = 96) {
  return box.scrollHeight - box.scrollTop - box.clientHeight <= slack;
}

/** How many lines came after the last one the reader has seen (the 新消息 button). */
export function unseenCount(messages, seenId) {
  if (!messages.length) return 0;
  if (!seenId) return messages.length;
  const at = messages.findIndex(m => m.id === seenId);
  return at < 0 ? messages.length : messages.length - at - 1;
}

/** The run as one line: { active, round, rounds, done, total }.  A run that is over, or none, is not active. */
export function runSummary(run) {
  if (!run) return { active: false, status: null, round: 0, rounds: 0, done: 0, total: 0 };
  const jobs = Array.isArray(run.tasks) ? run.tasks : [];
  return {
    active: run.status === "queued" || run.status === "running" || run.status === "paused",
    status: run.status, round: run.round, rounds: run.rounds,
    done: jobs.filter(job => job.status === "complete").length, total: jobs.length,
  };
}

/** The most a note may hold (the server's limit; a message can be longer). */
export const NOTE_LIMIT = 3000;

/** The text of a pinned note: whole up to `limit`; longer gets `suffix` (the ellipsis and the pointer to the original) and still fits `limit`. */
export function pinText(text, suffix, limit = NOTE_LIMIT) {
  const whole = String(text ?? "").trim();
  if (whole.length <= limit) return whole;
  const tail = String(suffix ?? "…");
  const keep = Math.max(0, limit - tail.length);
  let head = whole.slice(0, keep);
  const last = head.charCodeAt(head.length - 1);
  if (last >= 0xd800 && last <= 0xdbff) head = head.slice(0, -1);
  return `${head.trimEnd()}${tail}`.slice(0, limit);
}

/** Only these modes run more than the one independent stage, so only they take a number of rounds. */
export function modeUsesRounds(mode) { return mode === "free" || mode === "review" || mode === "debate"; }

/** The one-shot explicit mode the sender picked, or null for ordinary chat (nothing picked, or "chat" itself). */
export function pickedMode(mode) { return EXPLICIT_MODES.includes(mode) ? mode : null; }

/**
 * The mode and rounds a send carries.  `mode` is only what the sender picked for this one send (null = nothing, i.e. chat), never the
 * room's saved mode: a conversation line is chat even in a room made before chat existed.  While a run is queued, running or paused
 * an interjection keeps the run's own mode (chat, or the explicit mode that run was started in) and rounds; otherwise the picked mode,
 * with chat, host and parallel always 1 (the server ignores rounds there).
 */
export function sendSettings({ mode, rounds, run, active }) {
  if (active && run && MODES.includes(run.mode)) return { mode: run.mode, rounds: modeUsesRounds(run.mode) ? clampRounds(run.rounds) : 1 };
  const chosen = pickedMode(mode) ?? CHAT_MODE;
  return { mode: chosen, rounds: modeUsesRounds(chosen) ? clampRounds(rounds) : 1 };
}

/** A shortened one-line preview of a message (whitespace collapsed, cut on a whole character, ellipsis when cut). */
export function preview(text, limit = 80) {
  const flat = String(text ?? "").replace(/\s+/g, " ").trim();
  const chars = Array.from(flat);
  return chars.length > limit ? `${chars.slice(0, limit).join("").trimEnd()}…` : flat;
}

/**
 * 回复: answer one message directly.  The whole message is quoted (so the reply shows its context) and, when a member wrote it, that
 * member is aimed at (added to the chips already there).  A message by the owner or a removed member only adds the quote.
 * @returns { quotes, chips, full: boolean }  `full` when the quote limit stopped the quote (the aim is still set).
 */
export function replyTo({ quotes, chips }, msg, members) {
  const added = addQuote(quotes, { message_id: msg.id, author: msg.author, excerpt: "" });
  const known = msg.bot_id && members.some(member => member.id === msg.bot_id);
  const aimed = known && !chips.includes(msg.bot_id) ? [...chips, msg.bot_id] : chips;
  return { quotes: added.quotes, chips: aimed, full: added.full };
}

/** The same speaker twice within `gapMs` and neither a system note: the second line needs no new avatar and name. */
export function sameSpeaker(prev, msg, gapMs = 5 * 60 * 1000) {
  if (!prev || !msg || prev.kind === "system" || msg.kind === "system") return false;
  if ((prev.kind === "user") !== (msg.kind === "user")) return false;
  if (msg.kind !== "user" && (!msg.bot_id || prev.bot_id !== msg.bot_id)) return false;
  const gap = new Date(msg.created_at).getTime() - new Date(prev.created_at).getTime();
  return Number.isFinite(gap) && gap >= 0 && gap <= gapMs;
}

const ACTIVITY_RANK = { researching: 3, typing: 2, listening: 1 };
const SPEAKING = ["researching", "typing"];

/**
 * What the members are doing right now, for the one status row under the chat.  Every member decides for itself whether to join, so jobs of different
 * members run side by side: some only listen (their own decision), some type, some research.  The row names the ones who type or research (researching
 * first, then typing, each in the room's member order, at most `max` names per kind and the rest counted) and only counts the listeners, without names.
 * It never names an "up next": a job that has not started, a finished job, a job of an earlier round and a job of someone who is not a member are skipped.
 * A paused run says so; a run that is over, or none, says nothing.  A job from an older server without `activity` counts as typing once it runs.
 * @returns { live, paused, groups: [{ activity, ids, shown, more }], listening }
 */
export function activitySummary(run, members, { max = 3 } = {}) {
  const none = { live: false, paused: false, groups: [], listening: 0 };
  if (!run || !Array.isArray(run.tasks)) return none;
  if (run.status === "paused") return { ...none, paused: true };
  if (run.status !== "queued" && run.status !== "running") return none;
  const known = new Set(members.map(member => member.id));
  const best = new Map();
  for (const job of run.tasks) {
    if (job.status !== "queued" && job.status !== "running") continue;
    if (!known.has(job.bot_id)) continue;
    if (typeof job.round === "number" && typeof run.round === "number" && job.round < run.round) continue;
    const given = ACTIVITY_RANK[job.activity] ? job.activity : job.status === "running" ? "typing" : "";
    if (!given || (given !== "listening" && job.status !== "running")) continue;
    if ((ACTIVITY_RANK[best.get(job.bot_id)] ?? 0) < ACTIVITY_RANK[given]) best.set(job.bot_id, given);
  }
  const cap = Math.max(1, Math.trunc(Number(max)) || 1);
  const groups = SPEAKING.map(activity => {
    const ids = members.filter(member => best.get(member.id) === activity).map(member => member.id);
    return { activity, ids, shown: ids.slice(0, cap), more: Math.max(0, ids.length - cap) };
  }).filter(group => group.ids.length > 0);
  const listening = members.filter(member => best.get(member.id) === "listening").length;
  return { live: true, paused: false, groups, listening };
}

/** The name of a model set for this group alone ("" when the group uses each member's own). */
export function groupModelName(room) {
  if (!room || typeof room !== "object") return "";
  for (const key of ["model_name", "model_label", "model"]) {
    const value = room[key];
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  return "";
}

/** "09:05" for today, "12月29日 09:05" for another day (reader's time zone).  "" for a bad time. */
export function formatClock(iso, now = new Date()) {
  const when = new Date(iso);
  if (Number.isNaN(when.getTime())) return "";
  const pad = n => String(n).padStart(2, "0");
  const clock = `${pad(when.getHours())}:${pad(when.getMinutes())}`;
  const sameDay = when.getFullYear() === now.getFullYear() && when.getMonth() === now.getMonth() && when.getDate() === now.getDate();
  return sameDay ? clock : `${when.getMonth() + 1}月${when.getDate()}日 ${clock}`;
}

/** The accent of the n-th member: a chart colour of the theme (both themes define them); the last is the opinion colour. */
export const ACCENTS = ["var(--series-1, var(--accent))", "var(--series-2, var(--success))", "var(--series-3, var(--action))", "var(--series-4, var(--opinion))", "var(--series-5, var(--down))", "var(--opinion, var(--accent))"];
export function accentFor(members, botId) {
  const at = members.findIndex(member => member.id === botId);
  return at < 0 ? "var(--line-strong)" : ACCENTS[at % ACCENTS.length];
}
