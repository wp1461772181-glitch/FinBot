// The quotes waiting to go out with the next question: ONE basket, bound to one chat line at a time.  In memory, and (when `slots` is given) kept in
// the browser for the signed-in owner so a reload brings it back.  Pure: the identity of the signed-in owner comes in as a function; a different owner (another login) never sees the basket of the one before.
//
// The basket changes line only on purpose: `move` (the explicit 带过来 button) or `add` on another line (the quote joins what was collected and
// the whole basket goes with it).  Nothing here sends anything.  A quote is a client snapshot of text the reader saw: as untrusted as pasted text.
import { parseJson } from "./draft-slots.mjs";
export const MAX_QUOTES = 10;
export const MAX_QUOTE_CHARS = 40000;
const ROLES = ["user", "assistant"], KINDS = ["selection", "message"];
const NONE = Object.freeze([]);

/** Unicode code points in a text (not UTF-16 units). */
export function codepoints(text) { return [...text].length; }

/** The wire shape of one quote (only its known fields, in a fixed order), or null when it is not a usable quote. */
export function cleanQuote(value) {
  if (!value || typeof value !== "object") return null;
  const { role, kind, text, turn_id: turn, conversation_id: conversation } = value;
  if (!ROLES.includes(role) || !KINDS.includes(kind) || typeof text !== "string" || !text.trim()) return null;
  return { role, kind, text, ...(typeof turn === "string" && turn ? { turn_id: turn } : {}), ...(typeof conversation === "string" && conversation ? { conversation_id: conversation } : {}) };
}
/** The usable quotes of a list, cleaned.  Nothing is cut: an entry is kept whole or dropped. */
export function cleanQuotes(list) { return Array.isArray(list) ? list.map(cleanQuote).filter(Boolean) : []; }

/** The same quote from the same place: every field alike, origin included. */
export function sameQuote(a, b) {
  return a.role === b.role && a.kind === b.kind && a.text === b.text && (a.turn_id ?? "") === (b.turn_id ?? "") && (a.conversation_id ?? "") === (b.conversation_id ?? "");
}
/** True when a list can go out as it is: at most MAX_QUOTES entries and MAX_QUOTE_CHARS code points of text in all. */
export function withinLimits(list) {
  return list.length <= MAX_QUOTES && list.reduce((sum, q) => sum + codepoints(q.text), 0) <= MAX_QUOTE_CHARS;
}

/** The quotes a request carries on the wire.  A resume or a pending-request answer names its turn, and the server restores that turn's original quotes itself: none are sent. */
export function wireQuotes(list, { resume, pendingRequestId } = {}) {
  return resume || pendingRequestId ? [] : cleanQuotes(list);
}

/** A restored message with its quotes cleaned; a message without usable quotes (or not the reader's) carries none. */
export function withCleanQuotes(message) {
  if (!message || typeof message !== "object" || !("reply_quotes" in message)) return message;
  const { reply_quotes: raw, ...rest } = message, quotes = message.role === "user" ? cleanQuotes(raw) : [];
  return quotes.length ? { ...rest, reply_quotes: quotes } : rest;
}
/** The quotes a thread's user message carries (by position): what 重试 sends again, whatever was in the basket since. */
export function messageQuotes(messages, index) { return cleanQuotes(Array.isArray(messages) ? messages[index]?.reply_quotes : undefined); }
/** The quotes of the question a failed turn answered: the user line of that turn, else the nearest one before the last message (as `recoveryPlan` finds it). */
export function turnQuotes(messages, turnId) {
  const list = Array.isArray(messages) ? messages : [];
  let user = list.findIndex(m => m.role === "user" && m.turn_id === turnId);
  if (user < 0) for (let i = list.length - 2; i >= 0; i -= 1) if (list[i].role === "user") { user = i; break; }
  return user >= 0 ? messageQuotes(list, user) : [];
}

/** The basket kept in a slot: `{ v: 1, line, quotes }` (the quotes with their origin).  Corrupt or over the limits: what fits is kept, whole entries only. */
export function parseBasket(raw) {
  const data = parseJson(raw), none = { line: "", quotes: NONE };
  if (!data || data.v !== 1 || typeof data.line !== "string" || !data.line) return none;
  const quotes = [];
  for (const quote of cleanQuotes(data.quotes)) {
    if (quotes.length < MAX_QUOTES && !quotes.some(q => sameQuote(q, quote)) && withinLimits([...quotes, quote])) quotes.push(quote);
  }
  return quotes.length ? { line: data.line, quotes } : none;
}
const encodeBasket = (line, quotes) => (quotes.length ? JSON.stringify({ v: 1, line, quotes }) : "");

/** `slots` (draft-slots.mjs) keeps the basket across page loads; without it the basket lives in memory only. */
export function createReplyDrafts({ owner = () => "", slots } = {}) {
  const read = () => { const raw = slots?.get("quotes") ?? ""; return { ...parseBasket(raw), raw }; };
  let state = { owner: owner(), epoch: 0, ...read() };
  const listeners = new Set();
  const notify = () => listeners.forEach(fn => fn());

  // Every write starts here: a changed owner starts over with that owner's own basket; the same owner takes in what another tab stored meanwhile.
  function current() {
    const who = owner();
    if (state.owner !== who) state = { owner: who, epoch: state.epoch + 1, ...read() };
    else if (slots && (slots.get("quotes") ?? "") !== state.raw) state = { ...state, ...read() };
    return state;
  }
  function put(line, quotes) {
    const kept = quotes.length ? { line, quotes } : { line: "", quotes: NONE };
    slots?.set("quotes", encodeBasket(kept.line, kept.quotes));
    // `raw` is what the storage really holds now: a refused write is not mistaken for another tab's change
    state = { ...state, ...kept, raw: slots ? slots.get("quotes") ?? "" : "" };
    notify();
  }
  const live = () => owner() === state.owner || (current(), true);

  /** The quotes of one line (the same array until it changes; empty when the basket is on another line). */
  function quotes(line) { live(); return state.line === line ? state.quotes : NONE; }
  /** How many quotes wait on some other line (what 带过来 would bring here). */
  function other(line) { live(); return state.line !== line ? state.quotes.length : 0; }
  /** Take in what the storage holds now (another tab wrote it, or the login changed). */
  function refresh() { const before = state; current(); if (state !== before) notify(); }

  /** Add a quote at the end.  "duplicate": the same quote is already there (or it has no text); "full": already MAX_QUOTES; "long": too much text. */
  function add(line, quote) {
    current();
    const item = cleanQuote(quote);
    if (!item || state.quotes.some(q => sameQuote(q, item))) return "duplicate";
    if (state.quotes.length >= MAX_QUOTES) return "full";
    const next = [...state.quotes, item];
    if (!withinLimits(next)) return "long";
    put(line, next);
    return "added";
  }
  function remove(line, index) {
    current();
    if (state.line === line && state.quotes[index]) put(line, state.quotes.filter((_, i) => i !== index));
  }
  function clear(line) { current(); if (state.line === line) put(line, NONE); }
  /** Bring the basket to another line (the explicit button). */
  function move(toLine) {
    current();
    if (state.quotes.length && state.line !== toLine) put(toLine, state.quotes);
  }

  /** The quotes this line is about to send, as a ticket for `release` / `restore` (null: none).  The basket itself is not touched. */
  function take(line) {
    current();
    return state.line === line && state.quotes.length ? { line, epoch: state.epoch, quotes: state.quotes } : null;
  }
  /** The message went out: the ticket's quotes leave the basket; quotes added since stay.  Nothing happens if the basket moved to another line or login. */
  function release(ticket) {
    if (!ticket || current().epoch !== ticket.epoch || state.line !== ticket.line) return;
    const left = state.quotes.filter(q => !ticket.quotes.some(sent => sameQuote(sent, q)));
    if (left.length !== state.quotes.length) put(ticket.line, left);
  }
  /** The message did not go out: its quotes come back in front of those added since (none doubled).  Over the limits is allowed here; the send checks.
   *  Newer quotes waiting on another line are left alone: nothing is merged into them, and the failed line's quotes do not join them. */
  function restore(ticket) {
    if (!ticket || current().epoch !== ticket.epoch) return;
    if (state.quotes.length && state.line !== ticket.line) return;
    const back = ticket.quotes.filter(q => !state.quotes.some(have => sameQuote(have, q)));
    if (back.length) put(ticket.line, [...back, ...state.quotes]);
  }
  function subscribe(fn) { listeners.add(fn); return () => { listeners.delete(fn); }; }

  return { quotes, other, add, remove, clear, move, take, release, restore, refresh, subscribe };
}
