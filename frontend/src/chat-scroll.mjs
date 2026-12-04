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
