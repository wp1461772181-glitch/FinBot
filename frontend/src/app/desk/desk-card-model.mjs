// The pure part of the desk card (a live view of 例行任务, 我的持仓 or 记忆 in the chat): which kinds there are and where each one's full page is, paging and searching a list of
// rows, the numbering of the visible page, the hint the chat sends about what the owner sees (a validated, bounded copy: the ids are only hints for the server, never capabilities),
// and the editable draft a row can start.  No React, no network: `scripts/desk-card.test.mjs` runs it.
import { paths } from "../../routes.mjs";

export const DESK_KINDS = ["routines", "portfolio", "memory"];

/** One entry per kind.  `title`, `noun`, `search` and `empty` are Chinese source strings: the card passes them through `t()`.  `href` is the kind's complete page (existing routes). */
export const DESK_REGISTRY = {
  routines: { title: "例行任务", noun: "任务", search: "搜索例行任务", empty: "还没有例行任务", idKind: "uuid", href: () => paths.routines() },
  portfolio: { title: "我的持仓", noun: "持仓", search: "搜索持仓", empty: "还没有持仓", idKind: "symbol", href: () => paths.portfolio() },
  memory: { title: "记忆", noun: "记忆", search: "搜索记忆", empty: "还没有记忆", idKind: "uuid", href: () => paths.assistant("memory") },
};

export const PAGE_SIZE = { inline: 4, panel: 8 };
/** The most ids one hint carries (the server accepts 1 to 10). */
export const HINT_MAX_IDS = 10;
/** A hint older than this (from the data's own read time) is no longer sent: the owner may be looking at a stale list.  The same 30 minutes the chat's publisher keeps a hint. */
export const HINT_TTL_MS = 30 * 60 * 1000;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const SYMBOL = /^[A-Z0-9][A-Z0-9.-]{0,19}$/;

export const isDeskKind = (value) => typeof value === "string" && DESK_KINDS.includes(value);

export function pageSizeFor(surface) {
  return surface === "panel" ? PAGE_SIZE.panel : PAGE_SIZE.inline;
}

/** Whether `id` has the shape the kind's server ids have (routines and memory: a UUID; portfolio: an upper-case symbol). */
export function isValidId(kind, id) {
  if (!isDeskKind(kind) || typeof id !== "string") return false;
  return DESK_REGISTRY[kind].idKind === "uuid" ? UUID.test(id) : SYMBOL.test(id);
}

const text = (value) => (typeof value === "string" ? value : "");

/** The rows whose title, detail, meta or badge contain every word of `query` (case-insensitive; an empty query keeps all).  The order is kept. */
export function searchRows(rows, query) {
  const words = text(query).toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return rows;
  return rows.filter((row) => {
    const hay = [row.title, row.detail, row.meta, row.badge].map(text).join("\n").toLowerCase();
    return words.every((word) => hay.includes(word));
  });
}

export function pageCount(total, size) {
  return Math.max(1, Math.ceil(Math.max(0, total) / Math.max(1, size)));
}

/** A 0-based page index brought into range (a search or a refresh can shorten the list under the owner). */
export function clampPage(page, total, size) {
  const last = pageCount(total, size) - 1;
  if (!Number.isFinite(page)) return 0;
  return Math.min(Math.max(0, Math.trunc(page)), last);
}

/** One page of `rows`: `items` in order, the clamped 0-based `page`, how many `pages`, the `total`, and the 1-based `first`/`last` row numbers of the whole list on this page (0 when empty). */
export function paginate(rows, page, size) {
  const total = rows.length, at = clampPage(page, total, size), start = at * size, items = rows.slice(start, start + size);
  return { items, page: at, pages: pageCount(total, size), total, first: items.length ? start + 1 : 0, last: start + items.length };
}

/** The number shown on a row: 1-based within the visible page (this is also what the owner says: "第2条"). */
export const rowNumber = (indexInPage) => indexInPage + 1;

/** The selection after a tap on `id`: tapping the selected row again clears it. */
export function toggleSelection(current, id) {
  return current === id ? null : id;
}

/** The selected row of the whole list, or undefined (the selection may refer to a row a refresh took away). */
export function selectedRow(rows, selection) {
  return selection ? rows.find((row) => row.id === selection) : undefined;
}

/** The 0-based page (of `size` rows) on which row `id` of `rows` is, or -1 when `id` is empty or not in the list: where a card opened with a selection first lands. */
export function pageOfRow(rows, id, size) {
  const at = id ? rows.findIndex((row) => row.id === id) : -1;
  return at < 0 ? -1 : Math.floor(at / Math.max(1, size));
}

/** `asOf` as an ISO UTC time ("2026-12-30T06:50:20.609Z"), or null when it is empty or not a time. */
export function normalizeAsOf(value) {
  if (typeof value !== "string" || !value.trim()) return null;
  const ms = Date.parse(value);
  return Number.isNaN(ms) ? null : new Date(ms).toISOString();
}

/** Whether the data read at `asOf` is older than the hint's lifetime at `now` (ms).  A time in the future, or one that is not a time, is not "expired" (the latter has no hint anyway). */
export function isExpired(asOf, now) {
  const iso = normalizeAsOf(asOf);
  return iso ? now - Date.parse(iso) > HINT_TTL_MS : false;
}

/** The milliseconds until `asOf`'s data expires (0 when it has). */
export function msUntilExpiry(asOf, now) {
  const iso = normalizeAsOf(asOf);
  return iso ? Math.max(0, Date.parse(iso) + HINT_TTL_MS - now) : 0;
}

/**
 * What the chat is told about the card: the kind, the surface, the ids of the rows on the visible page in the order shown (only the ones with a valid id, no repeats, at most ten),
 * the selected one when it is among them, and when the data was read.  No titles and no free text.  null when there is nothing valid to say: still loading, an error, no rows, an
 * unreadable time, or data that has expired.
 */
export function buildHint({ kind, surface, rows, selection, asOf, loading, error, now }) {
  if (!isDeskKind(kind) || (surface !== "inline" && surface !== "panel") || loading || error) return null;
  const when = normalizeAsOf(asOf);
  if (!when || (typeof now === "number" && isExpired(when, now))) return null;
  const ids = [];
  for (const row of rows) {
    if (isValidId(kind, row?.id) && !ids.includes(row.id)) ids.push(row.id);
    if (ids.length >= HINT_MAX_IDS) break;
  }
  if (!ids.length) return null;
  const hint = { kind, surface, ids, as_of: when };
  if (selection && ids.includes(selection)) hint.selected = selection;
  return hint;
}

/** A string that is the same for hints that say the same: the effect that publishes a hint depends on it, so a new array of equal ids does not publish again. */
export function hintKey(hint) {
  return hint ? JSON.stringify([hint.kind, hint.surface, hint.ids, hint.selected ?? null, hint.as_of]) : "";
}

/** A title as it goes into a draft: one line, no control characters, at most `max` characters. */
export function draftTitle(title, max = 60) {
  const plain = Array.from(text(title), (ch) => (ch.charCodeAt(0) < 32 || ch.charCodeAt(0) === 127 ? " " : ch)).join("");
  const one = plain.replace(/\s+/g, " ").trim();
  const chars = Array.from(one);
  return chars.length > max ? `${chars.slice(0, max - 1).join("")}…` : one;
}

/**
 * The draft after "追问" put `reference` (a line that names the row, e.g. "关于任务 #2「…」：") into it, or null when nothing should change.  The owner's words are never overwritten:
 * an empty draft becomes the reference, a draft that already has text gets it after a blank line, and one that already contains it is left alone.  Nothing is sent from here.
 */
export function mergeDraft(draft, reference) {
  const ref = text(reference).trim();
  if (!ref) return null;
  const current = text(draft);
  if (!current.trim()) return ref;
  if (current.includes(ref)) return null;
  return `${current.replace(/\s+$/, "")}\n\n${ref}`;
}

/** The text class of a row's tone (the up / down colours the other cards use; no tone is plain). */
export function toneClass(tone) {
  return tone === "positive" ? "text-up" : tone === "negative" ? "text-down" : "text-muted-foreground";
}

/** The text class of a row's badge: the tone (profit / loss) lives here; the meta line stays neutral. */
export function badgeToneClass(tone) {
  return tone === "positive" ? "text-up" : tone === "negative" ? "text-down" : "text-ink-2";
}
