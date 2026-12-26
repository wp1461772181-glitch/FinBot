// What the history search leaves behind for the chat page: a jump in progress, the turn it landed on, and a note.
// A bot's page is mounted anew for each bot, so this lives outside any page; the page that is mounted picks it up.

const state = { jump: null, focus: null, notice: "" };
const listeners = new Set();
let snapshot = { ...state };
const emit = () => { snapshot = { ...state }; listeners.forEach((fn) => fn()); };

export const historyJumpStore = {
  subscribe(fn) { listeners.add(fn); return () => { listeners.delete(fn); }; },
  get: () => snapshot,
  /** Start a jump (replaces one in progress: the newest hit wins). */
  start(jump) { state.jump = jump; state.focus = null; state.notice = ""; emit(); },
  patch(change) { if (state.jump) { state.jump = { ...state.jump, ...change }; emit(); } },
  /** The jump is over; `focus` names the turn it landed on ({ turnId, conversationId, createdAt, title }). */
  land(focus) { state.jump = null; state.focus = focus; state.notice = ""; emit(); },
  end(notice = "") { state.jump = null; state.focus = null; state.notice = notice; emit(); },
  setNotice(notice) { state.notice = notice; emit(); },
  clearFocus() { state.focus = null; emit(); },
  clear() { state.jump = null; state.focus = null; state.notice = ""; emit(); },
};
