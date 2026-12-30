// Phase 5.0: the live views a chat answer can show (routines, portfolio, memory) and the hint the chat sends about what the reader sees in one.
//
//  - `workspace_view` ({ kind, display }) is what the server says about an answer: it is stored on the assistant message beside `memory_sources`.
//  - A hint (`WorkspaceHint`) is published by the visible view, kept in memory only (never in storage: it names the owner's private rows), and read once
//    when a normal message goes out.  It goes to the server as `workspace_context`: ids and a timestamp, no titles, no free text.  The server treats the
//    ids as hints, never as permission.
import { draftOwnerId, ensureDraftOwner } from "./chat-identity.mjs";

export const WORKSPACE_KINDS = Object.freeze(["routines", "portfolio", "memory"]);
export const WORKSPACE_DISPLAYS = Object.freeze(["inline", "panel"]);
/** A hint older than this (published, or read from the data) is not sent. */
export const WORKSPACE_HINT_TTL_MS = 30 * 60 * 1000;
export const WORKSPACE_HINT_MAX_IDS = 10;
/** A data timestamp this far ahead of this clock is not believed. */
const FUTURE_SKEW_MS = 5 * 60 * 1000;
const MAX_HINTS = 20;
/** `window` event: a live panel view came in on the foreground answer; detail `{ kind, botId }`. */
export const SHOW_WORKSPACE_EVENT = "finbot:show-workspace";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const SYMBOL = /^[A-Z0-9][A-Z0-9.\-]{0,14}$/;
const AS_OF = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|\+00:00)$/;

const isObject = value => typeof value === "object" && value !== null && !Array.isArray(value);
const isKind = value => typeof value === "string" && WORKSPACE_KINDS.includes(value);
const isDisplay = value => typeof value === "string" && WORKSPACE_DISPLAYS.includes(value);

/** `{ kind, display }` from the server's event or a stored message; anything else (another kind, "page", extra shapes) is null. */
export function parseWorkspaceView(value) {
  if (!isObject(value) || !isKind(value.kind) || !isDisplay(value.display)) return null;
  return { kind: value.kind, display: value.display };
}

/** A restored message: an assistant message keeps a valid `workspace_view` (cleaned to its two fields); every other message carries none. */
export function withCleanWorkspaceView(message) {
  if (!isObject(message) || !("workspace_view" in message)) return message;
  const { workspace_view: raw, ...rest } = message, view = message.role === "assistant" ? parseWorkspaceView(raw) : null;
  return view ? { ...rest, workspace_view: view } : rest;
}

/** The kind to open in the panel for this view, or null.  Only an explicit "panel" on an answer that is live, in the foreground, for the owner: never a restored one. */
export function panelRequest(view, { live, foreground, personal } = {}) {
  const parsed = parseWorkspaceView(view);
  return parsed && parsed.display === "panel" && live === true && foreground === true && personal === true ? parsed.kind : null;
}

/** Tell the page (the shell listens) to show a kind in the panel.  False when nothing was sent. */
export function announceWorkspace(host, kind, botId) {
  if (!isKind(kind)) return false;
  try {
    host.dispatchEvent(new host.CustomEvent(SHOW_WORKSPACE_EVENT, { detail: { kind, botId: typeof botId === "string" && botId ? botId : null } }));
    return true;
  } catch { return false; }
}

function cleanId(kind, raw) {
  if (typeof raw !== "string") return null;
  if (kind === "portfolio") return SYMBOL.test(raw) ? raw : null;
  return UUID.test(raw) ? raw.toLowerCase() : null;
}

/** The data timestamp as canonical ISO UTC, or null when it is not one, is too old, or is ahead of this clock. */
function cleanAsOf(raw, now) {
  if (typeof raw !== "string" || !AS_OF.test(raw)) return null;
  const at = Date.parse(raw);
  if (!Number.isFinite(at) || now - at > WORKSPACE_HINT_TTL_MS || at - now > FUTURE_SKEW_MS) return null;
  return new Date(at).toISOString();
}

/**
 * The hint in its wire form, or null.  Fails closed: a kind, surface, id or timestamp that is not valid drops the whole hint.
 * Duplicate ids are removed (the first stays); more than ten keep the first ten (the order is the order on screen);
 * a selection that is not one of the ids is left out.
 */
export function sanitizeWorkspaceHint(hint, now = Date.now()) {
  if (!isObject(hint) || !isKind(hint.kind) || !isDisplay(hint.surface) || !Array.isArray(hint.ids) || hint.ids.length === 0 || hint.ids.length > 500) return null;
  const ids = [];
  for (const raw of hint.ids) {
    const id = cleanId(hint.kind, raw);
    if (!id) return null;
    if (!ids.includes(id)) ids.push(id);
  }
  const asOf = cleanAsOf(hint.as_of, now);
  if (!asOf) return null;
  const kept = ids.slice(0, WORKSPACE_HINT_MAX_IDS), selected = hint.selected === undefined ? null : cleanId(hint.kind, hint.selected);
  return { kind: hint.kind, surface: hint.surface, ids: kept, ...(selected && kept.includes(selected) ? { selected } : {}), as_of: asOf };
}

/** `{ workspace_context }` for a request body, or `{}`.  A resume, or an answer to a card, never carries one. */
export function workspaceContextField(hint, { resume, pendingRequestId, now = Date.now() } = {}) {
  if (resume || pendingRequestId) return {};
  const clean = sanitizeWorkspaceHint(hint, now);
  return clean ? { workspace_context: clean } : {};
}

const defaultStorage = () => { try { return globalThis.localStorage; } catch { return undefined; } };
const lineKey = (botId, conversationId) => JSON.stringify([botId, conversationId]);
const isLine = value => value === null || typeof value === "string";
const NOOP = () => {};

/**
 * A store of the hints the visible views publish: in memory, one per (bot, conversation), the newest wins.  Each hint belongs to the login that published it
 * (the opaque draft id of chat-identity.mjs): a guest, a signed-out page or another login gets none.
 */
export function createWorkspaceHints({ storage = defaultStorage, now = Date.now } = {}) {
  const map = new Map();
  const drop = key => { map.delete(key); };
  return {
    publish(botId, conversationId, hint) {
      if (!isLine(botId) || !isLine(conversationId)) return NOOP;
      const at = now(), clean = sanitizeWorkspaceHint(hint, at);
      let owner = "";
      try { const store = storage(); owner = store ? ensureDraftOwner(store) : ""; } catch { owner = ""; }
      if (!clean || !owner) return NOOP;
      for (const [other, entry] of map) if (at - entry.at > WORKSPACE_HINT_TTL_MS) drop(other);
      const key = lineKey(botId, conversationId), token = Symbol("hint");
      map.delete(key);
      map.set(key, { hint: clean, owner, at, token });
      while (map.size > MAX_HINTS) drop(map.keys().next().value);
      return () => { if (map.get(key)?.token === token) drop(key); };      // only the hint this call published
    },
    get(botId, conversationId) {
      if (!isLine(botId) || !isLine(conversationId)) return undefined;
      const key = lineKey(botId, conversationId), entry = map.get(key);
      if (!entry) return undefined;
      let owner = "";
      try { const store = storage(); owner = store ? draftOwnerId(store) : ""; } catch { owner = ""; }
      const at = now(), clean = at - entry.at <= WORKSPACE_HINT_TTL_MS && owner && owner === entry.owner ? sanitizeWorkspaceHint(entry.hint, at) : null;
      if (!clean) { drop(key); return undefined; }
      return clean;
    },
    clear() { map.clear(); },
  };
}

const hints = createWorkspaceHints();

/** A visible view's hint for this line.  The returned function takes back this hint only. */
export function publishWorkspaceHint(botId, conversationId, hint) { return hints.publish(botId, conversationId, hint); }
/** The hint of this line as it stands now (a copy), or undefined: none, expired, another login's, or a guest's. */
export function getWorkspaceHint(botId, conversationId) { return hints.get(botId, conversationId); }
export function clearWorkspaceHints() { hints.clear(); }

/**
 * The hint to send with this message, or undefined.  Only a regular message of the owner's foreground line carries one:
 * not an interjection, a retry, a resume or the answer to a card.
 */
export function workspaceHintForSend({ personal, interject, retry, resume, card, botId = null, conversationId = null } = {}, read = getWorkspaceHint) {
  if (personal !== true || interject || retry || resume || card) return undefined;
  return read(botId, conversationId);
}
