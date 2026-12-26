// 收藏: the owner's bookmarked turns live on the server (every device sees the same ones).  This file holds the pure parts and the page's
// view of them: one store, keyed to who is signed in, that never lets a slow reply or a rapid double press leave a wrong mark behind.
// A guest keeps the old per-browser bookmarks and never touches the server.  Bookmarks made before the server existed stay readable in
// this browser until the owner moves them with 导入本机收藏 (never automatically, so a bookmark removed elsewhere cannot come back).
import { readAllBookmarkedTurns, readBookmarkedTurns, removeBookmarkedTurn, writeBookmarkedTurns } from "./question-rail.mjs";

export const BOOKMARK_PAGE = 50;
const MAX_SYNC_PAGES = 10;
const FAILURE = "收藏暂时不可用，请稍后重试。";

export const bookmarkKey = (conversationId, turnId) => `${conversationId}\n${turnId}`;

const text = value => (typeof value === "string" ? value : "");

/** One page of GET /agent-chat/bookmarks: rows without a conversation or turn are dropped. */
export function normalizeBookmarkPage(payload) {
  const rows = Array.isArray(payload?.items) ? payload.items : [];
  const items = rows.filter(row => text(row?.conversation_id) && text(row.turn_id)).map(row => ({
    conversationId: row.conversation_id, turnId: row.turn_id, botId: text(row.bot_id) || null, question: text(row.question), createdAt: text(row.created_at), savedAt: text(row.saved_at),
  }));
  return { items, hasMore: payload?.has_more === true };
}

export function bookmarkListQuery({ q = "", conversationId = "", offset = 0, limit = BOOKMARK_PAGE } = {}) {
  const params = new URLSearchParams({ limit: String(limit), offset: String(Math.max(0, Math.trunc(offset) || 0)) });
  const words = text(q).trim().slice(0, 200);
  if (words) params.set("q", words);
  if (conversationId) params.set("conversation_id", conversationId);
  return params.toString();
}

/** A later page appended to what is shown, without the same turn twice. */
export function appendBookmarks(shown, page) {
  const seen = new Set(shown.map(item => bookmarkKey(item.conversationId, item.turnId)));
  return [...shown, ...page.filter(item => !seen.has(bookmarkKey(item.conversationId, item.turnId)))];
}

/**
 * `api` is { list({ conversationId, offset, limit }) -> { items, hasMore }, put(conversationId, turnId) -> { saved }, remove(...) -> { saved } }.
 * `getScope()` names who is signed in (null for a guest); when it changes, everything held here is dropped and late replies are ignored.
 */
export function createBookmarkStore({ api, getScope, storage }) {
  let scope = getScope(), generation = 0, error = "", version = 0, tick = 0, snapshot;
  let saved = new Map(), ops = new Map(), touched = new Map(), loading = new Map(), skipped = new Set(), migrating = null;
  const listeners = new Set(), legacyCache = new Map();
  const makeSnapshot = () => ({ owner: scope !== null, error, version });
  snapshot = makeSnapshot();

  function emit() { version += 1; legacyCache.clear(); snapshot = makeSnapshot(); listeners.forEach(fn => fn()); }

  // A changed sign-in drops what the last one saved.  Reading never notifies (it may happen during a render); actions do.
  function checkScope(silent) {
    const next = getScope();
    if (next === scope) return;
    scope = next; generation += 1; error = "";
    saved = new Map(); ops = new Map(); touched = new Map(); loading = new Map(); skipped = new Set(); migrating = null;
    if (silent) { legacyCache.clear(); snapshot = makeSnapshot(); } else emit();
  }

  function legacyOf(conversationId) {
    if (!legacyCache.has(conversationId)) legacyCache.set(conversationId, readBookmarkedTurns(storage, conversationId));
    return legacyCache.get(conversationId);
  }

  function settle(conversationId, turnId, isSaved) {
    const turns = new Set(saved.get(conversationId) ?? []);
    if (isSaved) turns.add(turnId); else turns.delete(turnId);
    saved.set(conversationId, turns);
    // Once the server has the answer the old local mark has done its job; keeping it could bring a removed bookmark back.
    if (legacyOf(conversationId).has(turnId)) removeBookmarkedTurn(storage, conversationId, turnId);
  }

  const messageOf = e => (e instanceof Error && e.message ? e.message : FAILURE);

  function isSaved(conversationId, turnId) {
    checkScope(true);
    if (!conversationId || !turnId) return false;
    const op = ops.get(bookmarkKey(conversationId, turnId));
    return op ? op.want : Boolean(saved.get(conversationId)?.has(turnId) || legacyOf(conversationId).has(turnId));
  }

  // The newest wish wins: while a request is out, a further press only records what is wanted and it is sent once the reply is in.
  async function run(conversationId, turnId, op, gen) {
    try {
      for (;;) {
        const sent = op.want;
        const reply = await (sent ? api.put : api.remove)(conversationId, turnId);
        if (gen !== generation) return op.confirmed;
        op.confirmed = reply.saved === true;
        if (op.want === sent) break;
      }
      settle(conversationId, turnId, op.confirmed);
      error = "";
    } catch (e) {
      if (gen !== generation) return op.confirmed;
      error = messageOf(e);
    }
    ops.delete(bookmarkKey(conversationId, turnId));
    emit();
    return op.confirmed;
  }

  /** Make a turn saved (or not).  Resolves with whether it ends up saved; a failure leaves the last confirmed state and sets `error`. */
  function set(conversationId, turnId, want) {
    checkScope(false);
    if (!conversationId || !turnId) return Promise.resolve(false);
    if (scope === null) {
      const turns = readBookmarkedTurns(storage, conversationId);
      if (want) turns.add(turnId); else turns.delete(turnId);
      writeBookmarkedTurns(storage, conversationId, turns);
      emit();
      return Promise.resolve(want);
    }
    const key = bookmarkKey(conversationId, turnId), before = isSaved(conversationId, turnId);
    error = "";
    tick += 1; touched.set(key, { conversationId, turnId, tick });
    const open = ops.get(key);
    if (open) { open.want = want; emit(); return open.done; }
    const op = { want, confirmed: before, done: null };
    ops.set(key, op);
    emit();
    op.done = run(conversationId, turnId, op, generation);
    return op.done;
  }

  /** Read one conversation's saved turns (all pages) from the server.  Marks pressed meanwhile are not overwritten by an older reply. */
  function load(conversationId) {
    checkScope(false);
    if (scope === null || !conversationId) return Promise.resolve();
    if (loading.has(conversationId)) return loading.get(conversationId);
    const gen = generation, started = tick;
    const job = (async () => {
      try {
        const turns = new Set();
        for (let page = 0, offset = 0; page < MAX_SYNC_PAGES; page += 1) {
          const result = await api.list({ conversationId, offset, limit: BOOKMARK_PAGE });
          if (gen !== generation) return;
          result.items.filter(item => item.conversationId === conversationId).forEach(item => turns.add(item.turnId));
          offset += result.items.length;
          if (!result.hasMore || !result.items.length) break;
        }
        const before = saved.get(conversationId) ?? new Set();
        for (const entry of touched.values()) {
          if (entry.conversationId !== conversationId || entry.tick <= started) continue;
          if (before.has(entry.turnId)) turns.add(entry.turnId); else turns.delete(entry.turnId);
        }
        saved.set(conversationId, turns);
        legacyOf(conversationId).forEach(turnId => { if (turns.has(turnId)) removeBookmarkedTurn(storage, conversationId, turnId); });
      } catch (e) {
        if (gen !== generation) return;
        error = messageOf(e);
      } finally {
        if (gen === generation) { loading.delete(conversationId); emit(); }
      }
    })();
    loading.set(conversationId, job);
    return job;
  }

  /** Browser-only bookmarks still waiting for 导入本机收藏 (the ones that failed to import are not offered again until the sign-in changes). */
  function legacyPending() {
    checkScope(true);
    return scope === null ? [] : readAllBookmarkedTurns(storage).filter(pair => !skipped.has(bookmarkKey(pair.conversationId, pair.turnId)));
  }

  /** The explicit move of browser-only bookmarks to the server.  A mark leaves the browser only once the server has it. */
  function migrateLegacy() {
    checkScope(false);
    if (scope === null) return Promise.resolve({ moved: 0, failed: 0 });
    if (migrating) return migrating;
    const gen = generation;
    migrating = (async () => {
      let moved = 0, failed = 0;
      for (const { conversationId, turnId } of legacyPending()) {
        if (ops.has(bookmarkKey(conversationId, turnId))) continue;
        try {
          const reply = await api.put(conversationId, turnId);
          if (gen !== generation) return { moved, failed };
          settle(conversationId, turnId, reply.saved === true);
          moved += 1;
        } catch (e) {
          if (gen !== generation) return { moved, failed };
          skipped.add(bookmarkKey(conversationId, turnId));
          failed += 1;
        }
      }
      migrating = null;
      emit();
      return { moved, failed };
    })();
    return migrating;
  }

  return {
    subscribe(fn) { listeners.add(fn); return () => { listeners.delete(fn); }; },
    get() { checkScope(true); return snapshot; },
    isSaved, set, load, legacyPending, migrateLegacy,
    toggle: (conversationId, turnId) => set(conversationId, turnId, !isSaved(conversationId, turnId)),
    clearError() { if (error) { error = ""; emit(); } },
  };
}
