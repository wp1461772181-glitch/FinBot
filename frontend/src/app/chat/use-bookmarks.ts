import { useCallback, useEffect, useSyncExternalStore } from "react";
import { chatCredential, getChatMode } from "../../api/base";
import { listBookmarks, removeBookmark, saveBookmark } from "../../api/bookmarks";
import { createBookmarkStore, type BookmarkStore } from "../../bookmarks-store.mjs";

// One store for the whole page, so the rail, the phone outline and the 收藏 center always agree.  A guest gets a null scope: no requests.
let store: BookmarkStore | null = null;
export function bookmarkStore(): BookmarkStore {
  return store ??= createBookmarkStore({
    api: { list: query => listBookmarks(query), put: saveBookmark, remove: removeBookmark },
    getScope: () => (getChatMode() === "personal" ? `personal:${chatCredential()}` : null),
    storage: window.localStorage,
  });
}

/**
 * The bookmarks of one conversation (null: none, e.g. the center, which only needs `owner`, `error` and `set`).  They are read again when the
 * conversation changes and whenever the window regains focus, so a bookmark made on another device shows up.
 */
export function useBookmarks(conversationId: string | null) {
  const bookmarks = bookmarkStore(), snapshot = useSyncExternalStore(bookmarks.subscribe, bookmarks.get);
  useEffect(() => {
    if (!conversationId) return;
    const sync = () => { if (document.visibilityState !== "hidden") void bookmarks.load(conversationId); };
    sync();
    window.addEventListener("focus", sync);
    window.addEventListener("storage", sync);
    document.addEventListener("visibilitychange", sync);
    return () => { window.removeEventListener("focus", sync); window.removeEventListener("storage", sync); document.removeEventListener("visibilitychange", sync); };
  }, [bookmarks, conversationId]);
  const isSaved = useCallback((turnId: string | undefined) => bookmarks.isSaved(conversationId, turnId), [bookmarks, conversationId, snapshot.version]); // eslint-disable-line react-hooks/exhaustive-deps
  return { owner: snapshot.owner, error: snapshot.error, isSaved, toggle: (turnId: string) => bookmarks.toggle(conversationId, turnId), store: bookmarks };
}
