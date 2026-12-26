// Jumping from a search hit to its real turn in the thread.  The turn may be older than what is loaded: the session's loadEarlier pages it in.
// This file only decides the next step from what the page shows; the hook that acts on it is app/chat/use-history-jump.ts.  Pure.

export const JUMP_LIMITS = { loads: 100, ms: 30000, noProgressMs: 600 };

/** The message that opens the turn (its question; an answer-only turn opens at the answer), or -1 when the turn is not loaded. */
export function findTurnIndex(messages, turnId) {
  if (!turnId) return -1;
  const user = messages.findIndex((m) => m?.turn_id === turnId && m.role === "user");
  return user !== -1 ? user : messages.findIndex((m) => m?.turn_id === turnId);
}

/** A jump to start: where the hit lives, and what is known of it. */
export function newJump(hit, { path, now }) {
  return {
    turnId: hit.turnId, conversationId: hit.conversationId, botId: hit.botId ?? null, createdAt: hit.createdAt ?? "", title: hit.title ?? "",
    startPath: path, expectedPath: path, arrived: false, opened: false, matched: false, loads: 0, loadingFrom: null, loadAt: 0, sawLoading: false, startedAt: now,
  };
}

/** What the address says about a jump: "arrived" (the page we asked for), "waiting" (still where we started), or "cancel" (the owner went somewhere else). */
export function pathVerdict(jump, pathname) {
  if (pathname === jump.expectedPath) return "arrived";
  return pathname === jump.startPath && !jump.arrived ? "waiting" : "cancel";
}

/**
 * The next step of a jump.  `view` is what the page shows now: { botId, conversationId, messages, historyHasMore, loadingEarlier, restoring, sending, archive }.
 * Returns { kind, patch? , index?, reason? }:
 *   wait     nothing to do yet
 *   open     open the hit's conversation (once)
 *   load     ask for older messages
 *   found    the turn is on the page at `index`
 *   stop     give up, with `reason` (timeout | busy | missing | no-progress | limit)
 *   cancel   the owner went elsewhere: leave everything as it is
 * `patch` is to be merged into the jump before the next step.
 */
export function jumpStep(jump, view, now) {
  if (view.archive) return { kind: "cancel" };
  const place = (view.botId ?? null) === jump.botId && view.conversationId === jump.conversationId;
  if (jump.matched && !place) return { kind: "cancel" };
  if (now - jump.startedAt > JUMP_LIMITS.ms) return { kind: "stop", reason: "timeout" };
  if (!place) {
    if (!jump.arrived || view.restoring || (view.botId ?? null) !== jump.botId) return { kind: "wait" };
    if (jump.botId === null) return { kind: "wait" }; // the conversation page opens it itself
    if (jump.opened) return { kind: "wait" };
    if (view.sending) return { kind: "stop", reason: "busy" };
    return { kind: "open", patch: { opened: true } };
  }
  const matchedPatch = jump.matched ? {} : { matched: true };
  if (view.restoring) return { kind: "wait", patch: matchedPatch };
  const index = findTurnIndex(view.messages, jump.turnId);
  if (index !== -1) return { kind: "found", index, patch: matchedPatch };
  if (view.loadingEarlier) return { kind: "wait", patch: { ...matchedPatch, sawLoading: true } };
  if (jump.loadingFrom !== null) {
    if (view.messages.length <= jump.loadingFrom && (jump.sawLoading || now - jump.loadAt > JUMP_LIMITS.noProgressMs)) return { kind: "stop", reason: "no-progress" };
    if (view.messages.length > jump.loadingFrom) return { kind: "wait", patch: { ...matchedPatch, loadingFrom: null, sawLoading: false } };
    return { kind: "wait", patch: matchedPatch };
  }
  if (!view.historyHasMore) return { kind: "stop", reason: "missing" };
  if (jump.loads >= JUMP_LIMITS.loads) return { kind: "stop", reason: "limit" };
  if (view.sending) return { kind: "stop", reason: "busy" };
  return { kind: "load", patch: { ...matchedPatch, loads: jump.loads + 1, loadingFrom: view.messages.length, loadAt: now, sawLoading: false } };
}
