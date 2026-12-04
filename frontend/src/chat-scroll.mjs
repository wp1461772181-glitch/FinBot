// Following a streaming answer: when the transcript sticks to the newest line and when it lets go.
// What lets go is the reader moving up, however little; the distance alone cannot tell (12-04: within 90px of the bottom counted as following, and a
// touchpad moves less than that between two pieces of new text, so the page pulled the reader back every time).

/** How far from the bottom (px) a reader on the way down counts as having reached it. */
export const FOLLOW_SLACK = 24;
/** Subpixel layout. */
const EPSILON = 1;

/** `metrics` is { scrollHeight, scrollTop, clientHeight } of the scroll box. */
export function distanceFromBottom(metrics) {
  return metrics.scrollHeight - metrics.scrollTop - metrics.clientHeight;
}

/**
 * Whether the page follows, from where the box was last seen (`last`) to where it is now.  Moving up lets go; reaching the bottom on the way down takes
 * hold again; anything else (new text below, a box of another size) leaves it as it was.  Text that got shorter above moves the box up by as much by
 * itself: that is not the reader.
 */
export function nextFollowing(following, last, now, slack = FOLLOW_SLACK) {
  const gap = distanceFromBottom(now);
  if (gap <= EPSILON) return true;
  const shrunk = Math.max(0, last.scrollHeight - now.scrollHeight);
  if (last.scrollTop - now.scrollTop > shrunk + EPSILON) return false;
  if (now.scrollTop - last.scrollTop > EPSILON && gap < slack) return true;
  return following;
}

/** The reader came down to the bottom after having let go: he wants the rest followed, past the answer's start. */
export function reachedBottom(was, is, last, now) {
  return !was && is && now.scrollTop - last.scrollTop > EPSILON;
}

/**
 * Where a followed box goes.  `answerTop` is the scrollTop that puts the newest answer's start at the top of the box (null: nothing to hold, the bottom is
 * the place).  An answer longer than the screen is held at its start (`hold`) so it is read from its first line (12-04, the owner); the reader is never
 * moved back up.
 */
export function pinPlan(metrics, answerTop) {
  const bottom = bottomScrollTop(metrics);
  if (answerTop === null || bottom - answerTop <= EPSILON) return { top: bottom, hold: false };
  return { top: Math.max(metrics.scrollTop, answerTop), hold: true };
}

/** The scrollTop that puts the bottom in view. */
export function bottomScrollTop(metrics) {
  return Math.max(0, metrics.scrollHeight - metrics.clientHeight);
}

/** After older messages were put above: the scrollTop that keeps the same line where it was. */
export function keepPositionAfterPrepend(before, afterScrollHeight) {
  return afterScrollHeight - before.scrollHeight + before.scrollTop;
}

/** The key of his newest message made in this tab (it changes when he sends one, not when older messages load). */
export function newestOwnKey(messages) {
  for (let i = messages.length - 1; i >= 0; i -= 1) if (messages[i].role === "user" && messages[i].client_key) return messages[i].client_key;
  return null;
}
