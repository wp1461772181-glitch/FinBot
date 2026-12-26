// Live refresh of an open conversation: turns written from outside this tab (a Telegram message, a reminder, a push)
// are pulled in by polling the newest few turns and appending the ones this tab has not seen.
// Merging is by turn id and append-only, so existing message objects are untouched (no re-render, no reflow) - except that an
// answer whose number check has since landed takes that one field (mergeReconciliation) - and
// nothing is ever merged into a line that is answering, restoring or testing.  The draft is never read or written here.
// When more turns were written elsewhere than the newest page holds, syncConversation reads older pages until the window reaches the oldest
// turn the line shows; turns missing between two shared turns are then placed in server order.

const VISIBLE_MS = 4000, HIDDEN_MS = 60000, MAX_BACKOFF_MS = 60000;
const BUSY = new Set(["sending", "testing", "restoring"]);

/** Delay before the next poll: 4 s while the page is visible, 60 s hidden, doubling (capped) after failures. */
export function pollDelay({ hidden = false, failures = 0 } = {}) {
  if (hidden) return HIDDEN_MS;
  return Math.min(VISIBLE_MS * 2 ** Math.max(0, Math.min(failures, 10)), MAX_BACKOFF_MS);
}

/** Turn id of every local message.  A user message sent from this tab has none yet; it takes the id of the answer after it. */
function localTurnIds(messages) {
  const ids = new Array(messages.length);
  let carry;
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.turn_id) { ids[i] = m.turn_id; carry = m.turn_id; }
    else if (m.role === "user") { ids[i] = carry; carry = undefined; }
    else ids[i] = undefined;
  }
  return ids;
}

function groupByTurn(messages) {
  const groups = [];
  for (const m of messages) {
    if ((m.role !== "user" && m.role !== "assistant") || !m.turn_id) continue;
    const last = groups.at(-1);
    if (last && last.id === m.turn_id) last.items.push(m);
    else groups.push({ id: m.turn_id, items: [m] });
  }
  return groups;
}

/**
 * @returns {{messages, added: number, gap: boolean}}  `messages` is `local` itself when nothing was added.
 * `gap`: the window has no usable anchor (no shared turn at all, or the first shared turn is not the first server group and this
 * transcript has older turns before it, so turns written while this tab was away may be missing before it); nothing can be placed safely
 * until older pages are read. An empty window has no gap.
 * Once the first shared turn is the first server group, or is the oldest local turn, turns missing between shared turns are inserted after
 * the shared turn that precedes them in server order, turns after the last shared one are appended, and server turns older than the
 * oldest local turn are never imported. Older local turns do not require fetching back to the oldest one when the first group is known.
 */
export function mergeNewTurns(local, serverTail) {
  const ids = localTurnIds(local), known = new Set(ids.filter(Boolean));
  const groups = groupByTurn(serverTail);
  let first = 0, last = -1;
  if (known.size) {
    const oldest = ids.find(Boolean);
    first = groups.findIndex(g => known.has(g.id));
    if (first < 0) return { messages: local, added: 0, gap: groups.length > 0 };
    if (first > 0 && groups[first].id !== oldest) return { messages: local, added: 0, gap: true };
    last = groups.findLastIndex(g => known.has(g.id));
  }
  const lastAt = new Map();                              // turn id -> index of its last local message
  ids.forEach((id, i) => { if (id) lastAt.set(id, i); });
  const inserts = new Map(), fresh = [];                 // local index -> groups to place right after it; groups after the last shared turn
  let anchor = -1, added = 0;
  for (let i = known.size ? first : 0; i < groups.length; i++) {
    const g = groups[i];
    if (known.has(g.id)) { anchor = lastAt.get(g.id); continue; }
    if (i > last) { fresh.push(g); continue; }
    inserts.set(anchor, [...(inserts.get(anchor) ?? []), ...g.items]); added += 1;
  }
  if (!fresh.length && !added) return { messages: local, added: 0, gap: false };
  let base = local;
  const tail = local.at(-1);
  if (fresh.length && tail && tail.role === "user" && !ids.at(-1)) {
    const head = fresh[0].items[0];
    if (head.role === "user" && head.content === tail.content) base = local.slice(0, -1);
  }
  const messages = [];
  base.forEach((m, i) => { messages.push(m); if (inserts.has(i)) messages.push(...inserts.get(i)); });
  messages.push(...fresh.flatMap(g => g.items));
  return { messages, added: added + fresh.length, gap: false };
}

/**
 * The number check of an answer lands a few seconds after it (5d-1): an answer this tab already shows takes the server's
 * `reconciliation` when it has none yet.  Only that field is copied, onto a new object for that message alone; every other
 * message object stays as it is.  @returns {{messages, updated: number}}
 */
export function mergeReconciliation(local, serverTail) {
  const found = new Map();
  for (const m of serverTail) if (m.role === "assistant" && m.turn_id && m.reconciliation) found.set(m.turn_id, m.reconciliation);
  if (!found.size) return { messages: local, updated: 0 };
  let updated = 0;
  const messages = local.map(m => {
    if (m.role !== "assistant" || !m.turn_id || m.reconciliation || !found.has(m.turn_id)) return m;
    updated += 1;
    return { ...m, reconciliation: found.get(m.turn_id) };
  });
  return updated ? { messages, updated } : { messages: local, updated: 0 };
}

/** True when a reply for `conversationId` may be merged into this line now: it is not answering / restoring / testing and still shows that conversation. */
export function canSync(lineState, conversationId) {
  if (!lineState || BUSY.has(lineState.state) || lineState.restoring) return false;
  return Boolean(conversationId) && lineState.conversationId === conversationId;
}

/**
 * What a fetched window would do to one line right now:
 *  - `ignored`: the line is busy or shows another conversation; nothing may be applied and nothing may be remembered about this reply.
 *  - `gap`: the window shares no turn with the transcript, so the new turns cannot be placed (the caller reads older pages).
 *  - `noop`: the line is already up to date.
 *  - `merge`: `{messages, added}`; the caller applies only `messages`.
 */
export function evaluateTail(lineState, serverTail, conversationId) {
  if (!canSync(lineState, conversationId)) return { kind: "ignored" };
  const { messages: merged, added, gap } = mergeNewTurns(lineState.messages, serverTail);
  if (gap) return { kind: "gap" };
  const { messages, updated } = mergeReconciliation(merged, serverTail);
  return added || updated ? { kind: "merge", messages, added } : { kind: "noop" };
}

/**
 * Decide what a poll result does to one line.  Null = leave it alone: the line is answering / restoring / testing, or the reply
 * belongs to a different conversation than the line shows now.  Otherwise `{messages, added}`; the caller applies only `messages`.
 */
export function planTailSync(lineState, serverTail, conversationId) {
  const plan = evaluateTail(lineState, serverTail, conversationId);
  return plan.kind === "merge" ? { messages: plan.messages, added: plan.added } : null;
}

// ---- catching up on a long absence ---------------------------------------------------------------------------------------

/** A live poll asks for the newest few messages; an older page that closes a gap asks for 20, then 50 at a time. */
export const LIVE_LIMIT = 6, FIRST_OLDER_LIMIT = 20, OLDER_LIMIT = 50, MAX_OLDER_PAGES = 40;

/** Keep only whole turns: a turn_id whose group has no assistant line is dropped (its answer has not landed); messages without a turn_id stay. */
function wholeTurns(messages) {
  const list = Array.isArray(messages) ? messages : [];
  const answered = new Set();
  for (const m of list) if (m.turn_id && m.role === "assistant") answered.add(m.turn_id);
  return list.filter(m => !m.turn_id || answered.has(m.turn_id));
}

const failed = (reason, pages) => ({ outcome: "failed", reason, pages });
const ignored = reason => ({ outcome: "ignored", reason });

/**
 * One sync of an open conversation: the newest page, plus older pages while that page shares no turn with the line.
 *
 * `fetchPage({before, limit, poll?, since?})` resolves `{messages, hasMore, nextBefore, version?, unchanged?}` (it may throw; the error goes to the
 * caller).  Only the first request carries `poll: true` and `since`; older pages are plain reads.  `getLine()` is read after every await, and
 * `isCurrent()` says whether the caller still wants the answer (not stopped, not aborted, same line and conversation).
 *
 * Outcomes (an object with `outcome`):
 *  - `unchanged` `{version}`: the server says nothing moved since `since`; there is nothing to merge.
 *  - `window` `{messages, version, complete, pages}`: whole turns in order, oldest first, sharing a turn with the line (or the line has none).
 *    `complete` is false when a turn of the window has no answer yet (it is in flight); `version` is null for a backend that sends none.
 *  - `ignored` `{reason}`: the answer is not for this line any more (stale, busy, another conversation, `unchanged` that nobody asked for).
 *  - `failed` `{reason}`: older pages did not lead to a shared turn (`no-anchor`: history ran out, `stalled`: the cursor did not move or a page was empty,
 *    `limit`: too many pages).  Nothing may be merged.
 */
export async function syncConversation({ fetchPage, getLine, conversationId, since = null, isCurrent = () => true, maxPages = MAX_OLDER_PAGES }) {
  const first = await fetchPage({ before: null, limit: LIVE_LIMIT, poll: true, since: since || null });
  if (!isCurrent()) return ignored("stale");
  const version = typeof first.version === "string" && first.version ? first.version : null;
  if (first.unchanged === true) {
    if (!since) return ignored("unasked-unchanged");     // an `unchanged` for a request that carried no version cannot be trusted
    return canSync(getLine(), conversationId) ? { outcome: "unchanged", version: version ?? since } : ignored("busy");
  }
  let raw = Array.isArray(first.messages) ? first.messages : [], hasMore = first.hasMore === true, cursor = Number.isFinite(first.nextBefore) ? first.nextBefore : null;
  let check = evaluateTail(getLine(), wholeTurns(raw), conversationId), pages = 0, lastUsed = null;
  while (check.kind === "gap") {
    if (!hasMore || cursor === null) return failed("no-anchor", pages);
    if (lastUsed !== null && cursor >= lastUsed) return failed("stalled", pages);
    if (pages >= maxPages) return failed("limit", pages);
    const page = await fetchPage({ before: cursor, limit: pages === 0 ? FIRST_OLDER_LIMIT : OLDER_LIMIT });
    if (!isCurrent()) return ignored("stale");
    const older = Array.isArray(page.messages) ? page.messages : [];
    if (!older.length) return failed("stalled", pages);
    pages += 1; lastUsed = cursor;
    raw = [...older, ...raw]; hasMore = page.hasMore === true; cursor = Number.isFinite(page.nextBefore) ? page.nextBefore : null;
    check = evaluateTail(getLine(), wholeTurns(raw), conversationId);
  }
  if (check.kind === "ignored") return ignored("busy");
  const messages = wholeTurns(raw);
  return { outcome: "window", messages, version, complete: messages.length === raw.length, pages };
}

/**
 * One sync of one line with the version bookkeeping: what the poll and the sync before a send both do.  `merge(messages)` applies a window to the line and
 * returns `evaluateTail`'s kind; `expire()` is the background banner's own timeout.  Resolves `ok` (the line is up to date as of what was read),
 * `failed` (older pages did not reach a shared turn: nothing merged, nothing remembered) or `ignored` (the reply no longer concerns the line).
 * The version moves only after a merge the line accepted, from a window with no turn still waiting for its answer, under a token no reset has made stale.
 */
export async function syncLineOnce({ cursor, line, conversationId, fetchPage, getLine, isCurrent = () => true, merge, expire }) {
  const token = cursor.begin(line, conversationId);
  const result = await syncConversation({ fetchPage, getLine, conversationId, since: token.since, isCurrent });
  if (!isCurrent() || result.outcome === "ignored") return "ignored";
  if (result.outcome === "failed") return "failed";
  if (result.outcome === "unchanged") {
    if (!cursor.valid(token) || !canSync(getLine(), conversationId)) return "ignored";    // busy or reopened while the request was in the air
    expire();
    cursor.commit(token, result.version);
    return "ok";
  }
  const kind = merge(result.messages);
  if (kind === "ignored" || kind === "gap") return "ignored";
  if (result.complete) cursor.commit(token, result.version);
  return "ok";
}

/**
 * The opaque version of the newest page the server last described to this page, per line, and only for the conversation it was read from.
 * A reply may move it only with the token it was asked under; any reset (a switch, a restore, an answer starting or ending) makes every
 * request already in the air stale, so its version is never stored.
 */
export function createSyncCursor() {
  const lines = new Map();
  const entry = line => { let e = lines.get(line); if (!e) { e = { epoch: 0, conversationId: null, version: null }; lines.set(line, e); } return e; };
  return {
    /** Start a request: `since` is what may be sent (null: nothing stored for this conversation). */
    begin(line, conversationId) { const e = entry(line); return { line, conversationId, epoch: e.epoch, since: conversationId && e.conversationId === conversationId ? e.version : null }; },
    valid(token) { return entry(token.line).epoch === token.epoch; },
    /** Remember `version` for the token's conversation.  False (and nothing stored) when the token is stale or the version is not a non-empty string. */
    commit(token, version) {
      const e = entry(token.line);
      if (e.epoch !== token.epoch || !token.conversationId || typeof version !== "string" || !version) return false;
      e.conversationId = token.conversationId; e.version = version; return true;
    },
    /** Forget one line (or every line without an argument) and make its requests in the air stale. */
    reset(line) { for (const e of line === undefined ? [...lines.values()] : [entry(line)]) { e.epoch += 1; e.conversationId = null; e.version = null; } },
    peek(line) { const e = entry(line); return { conversationId: e.conversationId, version: e.version }; },
  };
}
