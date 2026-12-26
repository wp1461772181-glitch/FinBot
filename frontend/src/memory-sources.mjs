// The earlier conversations an answer looked at (owner only), shown apart from the financial sources.
// The server reports them as `memory_sources: [{ conversation_id, turn_id, bot_id, bot_name, date, role, snippet, via }]`
// (the SSE event `memory_sources` carries `{ items }`; a saved assistant message carries the same array).
// Everything here is untrusted display data: normalized, capped and de-duplicated.  Pure.

export const MEMORY_SOURCE_LIMIT = 12;
const MAX_ID = 80, MAX_NAME = 40, MAX_SNIPPET = 160;

/** Phrase keys (zh-CN catalogue) for how a memory reached the answer.  A hint is not a citation: the answer may not have used it. */
export const VIA_KEYS = {
  preload: "回答前提供的提示",
  recall: "检索到的往事",
  read: "已读原文",
};
// A turn that was read in full outranks one that was only found, which outranks a hint handed over in advance.
const VIA_RANK = { preload: 1, recall: 2, read: 3 };

const CONTROL = /[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2066-\u2069]/g;
const text = (value, max) => (typeof value === "string" ? value.replace(CONTROL, " ").replace(/\s+/g, " ").trim().slice(0, max) : "");
const validDate = (value) => {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return "";
  const d = new Date(`${value}T00:00:00Z`);
  return Number.isNaN(d.getTime()) || d.toISOString().slice(0, 10) !== value ? "" : value;
};

/** The identity of a memory source: one turn of one conversation. */
export function memoryKey(item) {
  return `${item.conversation_id}|${item.turn_id}`;
}

/** One well-formed source, or null. */
export function normalizeMemorySource(raw) {
  if (!raw || typeof raw !== "object") return null;
  const conversation_id = text(raw.conversation_id, MAX_ID), turn_id = text(raw.turn_id, MAX_ID);
  if (!conversation_id || !turn_id || !Object.hasOwn(VIA_RANK, raw.via)) return null;
  return {
    conversation_id, turn_id,
    bot_id: text(raw.bot_id, MAX_ID) || null,
    bot_name: text(raw.bot_name, MAX_NAME),
    date: validDate(raw.date),
    role: raw.role === "user" || raw.role === "assistant" ? raw.role : "",
    snippet: text(raw.snippet, MAX_SNIPPET),
    via: raw.via,
  };
}

/** Keep only well-formed sources: no duplicates (the strongest `via` wins, the first position stays), at most MEMORY_SOURCE_LIMIT. */
export function normalizeMemorySources(items) {
  if (!Array.isArray(items)) return [];
  const byKey = new Map();
  for (const raw of items) {
    const item = normalizeMemorySource(raw);
    if (!item) continue;
    const key = memoryKey(item), had = byKey.get(key);
    if (!had) byKey.set(key, item);
    else if (VIA_RANK[item.via] > VIA_RANK[had.via]) byKey.set(key, item);
  }
  return [...byKey.values()].slice(0, MEMORY_SOURCE_LIMIT);
}

/** The sources so far plus what a later event brings (events may repeat or restate earlier ones). */
export function mergeMemorySources(current, incoming) {
  return normalizeMemorySources([...(Array.isArray(current) ? current : []), ...(Array.isArray(incoming) ? incoming : [])]);
}

/** The shape the history jump takes (HistorySearch's jumpTo).  The date alone is not a time, so createdAt stays empty. */
export function memoryJumpHit(item) {
  return {
    conversationId: item.conversation_id, turnId: item.turn_id, botId: item.bot_id ?? null, messageId: "",
    role: item.role || "user", createdAt: "", title: "", snippet: item.snippet,
  };
}

/** Whether the list holds a hint the owner may want to know was only offered, not looked up (the note under the list). */
export function hasPreloadOnly(items) {
  return items.length > 0 && items.every((item) => item.via === "preload");
}
