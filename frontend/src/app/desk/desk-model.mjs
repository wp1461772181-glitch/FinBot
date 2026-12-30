// The desk's state machine (phase 5.0): which live view (inline card in the thread, or the right panel's 任务/持仓/记忆 view) is the conversation's
// current reference, which row is selected in it, and what may be published as the chat's workspace hint.  Pure functions only: Desk.tsx keeps
// the React state and the DOM.  No row data is ever stored here, only ids the card itself reports.

export const DESK_KINDS = ["routines", "portfolio", "memory"];
export const DESK_VIEWS = ["overview", ...DESK_KINDS];
const SEEN_MAX = 200;
const FOLLOWING = 4; // Node.DOCUMENT_POSITION_FOLLOWING

export const isDeskKind = (value) => typeof value === "string" && DESK_KINDS.includes(value);
export const isDeskView = (value) => typeof value === "string" && DESK_VIEWS.includes(value);

/** Whether `next` is the same line as `prev`.  A conversation that gets its id on the first turn (null -> id) is still the same line. */
export function sameScope(prev, next) {
  if (!prev || !next) return prev === next;
  if ((prev.botId ?? null) !== (next.botId ?? null)) return false;
  const was = prev.conversationId ?? null;
  return was === null ? true : was === (next.conversationId ?? null);
}

export const EMPTY_DESK = Object.freeze({ scope: null, active: null, selection: null, carry: false, dismissed: [], seen: [], lost: null });
export const initialDesk = () => EMPTY_DESK;

/** The key a view's hints are sent under: one per view, so a stale card can be told from the active one. */
export function activeKey(active) {
  if (!active) return null;
  return active.surface === "inline" ? `inline:${active.viewId}` : "panel";
}

const sameActive = (a, b) => Boolean(a && b) && a.surface === b.surface && a.kind === b.kind && (a.surface === "panel" || a.viewId === b.viewId);

function rebase(state, scope) {
  if (state.scope && scope && sameScope(state.scope, scope)) {
    return (state.scope.conversationId ?? null) === (scope.conversationId ?? null) ? state : { ...state, scope };
  }
  return { ...EMPTY_DESK, scope: scope ?? null };
}

const without = (list, value) => (list.includes(value) ? list.filter((item) => item !== value) : list);
const cleared = (state, extra = {}) => ({ ...state, active: null, selection: null, carry: false, ...extra });

/**
 * Actions (each carries the line's `scope`; one from another line starts the state over):
 *  inline-seen   {viewId, kind, latest}  an inline card mounted; the latest one of a fresh answer or a restore becomes the current reference
 *  inline-gone   {viewId}                 an inline card unmounted
 *  activate      {target, selection?}     the reader used a card: it becomes the current reference
 *  expand        {kind, from}             an inline card was opened in the panel: the selection goes with it
 *  panel         {signal}                 what the panel shows now (panelSignal)
 *  carry                                  keep the panel's context after the phone drawer closes (带回对话)
 *  dismiss                                the chip was removed
 */
export function deskReducer(previous, action) {
  const state = rebase(previous, action.scope);
  switch (action.type) {
    case "inline-seen": {
      const { viewId, kind } = action;
      if (typeof viewId !== "string" || !viewId || !isDeskKind(kind)) return state;
      const known = state.seen.includes(viewId);
      const seen = known ? state.seen : [...state.seen, viewId].slice(-SEEN_MAX);
      const allowed = Boolean(action.latest) && !state.dismissed.includes(viewId) && (!known || state.lost === viewId) && state.active?.surface !== "panel";
      if (!allowed) return known ? state : { ...state, seen };
      return { ...state, seen, lost: null, active: { surface: "inline", viewId, kind }, selection: null, carry: false };
    }
    case "inline-gone":
      if (state.active?.surface === "inline" && state.active.viewId === action.viewId) return cleared(state, { lost: action.viewId });
      return state;
    case "activate": {
      const { target } = action;
      if (!target || !isDeskKind(target.kind)) return state;
      const same = sameActive(state.active, target);
      const selection = action.selection !== undefined ? action.selection : same ? state.selection : null;
      const dismissed = target.surface === "inline" ? without(state.dismissed, target.viewId) : state.dismissed;
      if (same && selection === state.selection && !state.carry && dismissed === state.dismissed) return state;
      return { ...state, active: target, selection, dismissed, carry: false };
    }
    case "expand": {
      if (!isDeskKind(action.kind)) return state;
      const keep = sameActive(state.active, action.from) && state.selection;
      return { ...state, active: { surface: "panel", kind: action.kind }, selection: keep || null, carry: false };
    }
    case "panel": {
      const { signal } = action;
      if (isDeskKind(signal)) {
        if (state.active?.surface === "panel" && state.active.kind === signal) return state.carry ? { ...state, carry: false } : state;
        return { ...state, active: { surface: "panel", kind: signal }, selection: null, carry: false };
      }
      if (state.active?.surface !== "panel") return state;
      if (signal === "closed" && state.carry) return state;
      return cleared(state);
    }
    case "carry":
      return state.active?.surface === "panel" && !state.carry ? { ...state, carry: true } : state;
    case "dismiss": {
      if (!state.active) return state;
      const dismissed = state.active.surface === "inline" && !state.dismissed.includes(state.active.viewId) ? [...state.dismissed, state.active.viewId] : state.dismissed;
      return cleared(state, { dismissed });
    }
    default:
      return state;
  }
}

/** What the panel shows: a kind (a live view is on screen), "away" (open on 概览 or another tab) or "closed". */
export function panelSignal({ open, tab, view, hasWorkspace, owner }) {
  if (!owner || !hasWorkspace || !open) return "closed";
  return tab === "workspace" && isDeskKind(view) ? view : "away";
}

/**
 * The kind a `finbot:show-workspace` event asks for, or null when it is not for this owner, this bot or this page.  `live` is whether a turn is
 * being answered right now (not a restore, not an archive being read): only then may a view open the panel by itself.  Absent counts as not live.
 */
export function liveEventKind(detail, { botId, owner, hasWorkspace, live }) {
  if (!live || !owner || !hasWorkspace || !detail || typeof detail !== "object") return null;
  if (!isDeskKind(detail.kind)) return null;
  if ((detail.botId ?? null) !== (botId ?? null)) return null;
  return detail.kind;
}

/** Whether `el` comes after every element in `others` in the document (the newest card of the thread). */
export function isLatest(el, others) {
  return others.every((other) => other === el || !(el.compareDocumentPosition(other) & FOLLOWING));
}

/**
 * What to do with a hint a card reports: "set", "clear" or "ignore".  Only the active view's own hint counts (a late one from a card that is no
 * longer active is ignored); a carried context has no card behind it, so a card that is gone cannot clear it.
 */
export function acceptHint({ active, carry, panelMounted }, owner, hint) {
  if (!active || !owner || activeKey(active) !== owner) return "ignore";
  if (hint === null || hint === undefined) return owner === "panel" && carry && !panelMounted ? "ignore" : "clear";
  return hint.kind === active.kind && hint.surface === active.surface ? "set" : "ignore";
}

/** A stable text for a hint, to tell a new one from a re-report of the same. */
export const hintKey = (hint) => (hint ? JSON.stringify([hint.kind, hint.surface, hint.ids, hint.selected ?? null, hint.as_of]) : "");

const pad2 = (n) => String(n).padStart(2, "0");

/** The time of day a data read happened, in the reader's zone, as 24-hour "14:57" (never "02:57 PM"); "" when the stamp is not a date. */
export function formatAsOf(asOf) {
  if (typeof asOf !== "string") return "";
  const date = new Date(asOf);
  if (Number.isNaN(date.getTime())) return "";
  return `${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
}

/** The names a stored message answers to; an inline card's view id is one of them (optionally followed by ":" and a suffix). */
const IDENTITY_FIELDS = ["id", "turn_id", "answer_key", "client_key"];

/**
 * Whether the inline card `viewId` belongs to the newest assistant message of the thread.  A card under an older answer is not the conversation's
 * implicit reference when a newer ordinary answer came after it; an id that names no message there is not one either.
 */
export function ownsLastAnswer(messages, viewId) {
  if (!Array.isArray(messages) || typeof viewId !== "string" || viewId === "") return false;
  let last = null;
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    if (messages[i] && messages[i].role === "assistant") { last = messages[i]; break; }
  }
  if (!last) return false;
  return IDENTITY_FIELDS.some((field) => {
    const own = last[field];
    return typeof own === "string" && own !== "" && (viewId === own || viewId.startsWith(`${own}:`));
  });
}

/** What the context chip says: the kind, the selected row's number (1-based, null when none), the read time, and whether the data is live. */
export function chipInfo({ active, hint, selection, carry }) {
  if (!active || !hint || hint.kind !== active.kind) return null;
  const selected = hint.selected ?? selection ?? null;
  const at = selected === null ? -1 : hint.ids.indexOf(selected);
  return { kind: hint.kind, number: at >= 0 ? at + 1 : null, asOf: formatAsOf(hint.as_of), live: !carry };
}
