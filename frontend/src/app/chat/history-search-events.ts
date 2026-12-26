/** The chat header's search button and the shortcut ask the page for the history search on this window event. */
export const HISTORY_SEARCH_EVENT = "finbot:history-search";
export function openHistorySearch() { window.dispatchEvent(new Event(HISTORY_SEARCH_EVENT)); }
/** A reference under an answer asks the page to jump to the original turn (HistorySearch does the jump); detail is a HistoryHit. */
export const HISTORY_JUMP_EVENT = "finbot:history-jump";
export function requestHistoryJump(hit: unknown) { window.dispatchEvent(new CustomEvent(HISTORY_JUMP_EVENT, { detail: hit })); }
