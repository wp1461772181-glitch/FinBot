/** The chat header's search button and the shortcut ask the page for the history search on this window event. */
export const HISTORY_SEARCH_EVENT = "finbot:history-search";
export function openHistorySearch() { window.dispatchEvent(new Event(HISTORY_SEARCH_EVENT)); }
