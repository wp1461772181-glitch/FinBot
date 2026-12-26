// Full history search (owner): the request the dialog sends, the page it gets back, and the guards that keep a late answer from overwriting a newer one.
// Pure: no DOM, no fetch.

export const SEARCH_KINDS = ["all", "user", "assistant", "file"];
export const PAGE_SIZE = 20;
export const MAX_QUERY = 200;

/** The words as the owner typed them: trimmed, inner whitespace collapsed, at most MAX_QUERY characters. */
export function normalizeQuery(value) {
  return String(value ?? "").replace(/\s+/g, " ").trim().slice(0, MAX_QUERY).trim();
}

/** "YYYY-MM-DD" when the text is a real calendar date, else "". */
export function isoDate(value) {
  const text = String(value ?? "").trim();
  if (!/^\d{4}-\d{2}-\d{2}$/.test(text)) return "";
  const date = new Date(`${text}T00:00:00Z`);
  return !Number.isNaN(date.valueOf()) && date.toISOString().slice(0, 10) === text ? text : "";
}

/**
 * The query string of GET /agent-chat/history/search.  `{ ok: false, reason }` for input that must not be sent
 * (reason: "empty" | "range"); a malformed date is dropped, not sent.
 */
export function searchQuery({ q, kind = "all", botId = "", after = "", before = "", offset = 0, limit = PAGE_SIZE } = {}) {
  const text = normalizeQuery(q);
  if (!text) return { ok: false, reason: "empty" };
  const from = isoDate(after), to = isoDate(before);
  if (from && to && from > to) return { ok: false, reason: "range" };
  const params = new URLSearchParams({ q: text, kind: SEARCH_KINDS.includes(kind) ? kind : "all" });
  if (botId) params.set("bot_id", String(botId));
  if (from) params.set("after", from);
  if (to) params.set("before", to);
  params.set("offset", String(Math.max(0, Math.trunc(Number(offset)) || 0)));
  params.set("limit", String(Math.min(50, Math.max(1, Math.trunc(Number(limit)) || PAGE_SIZE))));
  return { ok: true, query: params.toString() };
}

const str = (value) => (typeof value === "string" ? value : "");

/** A page of hits as the server sent it; a hit that cannot be opened (no conversation or turn) is dropped. */
export function normalizeSearchPage(data) {
  const raw = Array.isArray(data?.items) ? data.items : [];
  const items = raw.flatMap((item) => {
    const conversationId = str(item?.conversation_id), turnId = str(item?.turn_id);
    if (!conversationId || !turnId) return [];
    const role = item.role === "assistant" || item.role === "file" ? item.role : "user";
    return [{
      conversationId, turnId, botId: str(item.bot_id) || null, messageId: str(item.message_id),
      role, createdAt: str(item.created_at), title: str(item.title), snippet: str(item.snippet),
      ...(role === "file" ? { fileId: str(item.file_id) } : {}),
    }];
  });
  return { items, hasMore: data?.has_more === true };
}

/** The next page appended to the ones before; a hit already listed is not listed twice. */
export function appendHits(previous, next) {
  const seen = new Set(previous.map(hitKey));
  return [...previous, ...next.filter((hit) => !seen.has(hitKey(hit)))];
}

/** Files of one turn share a message id, so a file hit's key also carries its file id. */
export const hitKey = (hit) => `${hit.conversationId}:${hit.turnId}:${hit.messageId}:${hit.role}${hit.role === "file" && hit.fileId ? `:${hit.fileId}` : ""}`;

/** A snippet cut at the words searched for: [{ text, hit }].  Plain text only (the caller renders it as text), so nothing in a snippet can become markup. */
export function highlightParts(snippet, q) {
  const text = String(snippet ?? "");
  const terms = [...new Set(normalizeQuery(q).toLowerCase().split(" ").filter(Boolean))].sort((a, b) => b.length - a.length);
  if (!text || terms.length === 0) return text ? [{ text, hit: false }] : [];
  const lower = text.toLowerCase(), marked = new Array(text.length).fill(false);
  // (toLowerCase can change a string's length for a few letters: then the marks would drift, so show the text plain.)
  if (lower.length !== text.length) return [{ text, hit: false }];
  for (const term of terms) for (let at = lower.indexOf(term); at !== -1; at = lower.indexOf(term, at + term.length)) marked.fill(true, at, at + term.length);
  const parts = [];
  for (let i = 0; i < text.length; i++) {
    const last = parts[parts.length - 1];
    if (last && last.hit === marked[i]) last.text += text[i]; else parts.push({ text: text[i], hit: marked[i] });
  }
  return parts;
}

/** A counter for requests in the air: only the newest one may write its answer to the screen. */
export function createLatest() {
  let current = 0;
  return { next: () => ++current, isCurrent: (id) => id === current, cancel: () => { current++; } };
}
