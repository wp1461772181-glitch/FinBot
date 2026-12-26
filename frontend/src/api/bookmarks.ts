import { ApiError, agentPath, ownerHeaders } from "./base";
import { bookmarkListQuery, normalizeBookmarkPage, type BookmarkItem } from "../bookmarks-store.mjs";

export type Bookmark = BookmarkItem;

// 收藏 (owner only): /agent-chat/bookmarks.  Reads never change anything; PUT saves and DELETE unsaves, both idempotent.
async function call(path: string, method: "GET" | "PUT" | "DELETE", signal?: AbortSignal): Promise<unknown> {
  const response = await fetch(agentPath(path), { method, signal, cache: "no-store", headers: ownerHeaders() });
  if (!response.ok) throw new ApiError(response.status === 401 || response.status === 403 ? "登录个人聊天后才能使用收藏。" : response.status === 404 ? "这一轮已经找不到了。" : "收藏暂时不可用，请稍后重试。", response.status);
  return response.json().catch(() => null);
}

const turnPath = (conversationId: string, turnId: string) => `bookmarks/${encodeURIComponent(conversationId)}/${encodeURIComponent(turnId)}`;

/** One page of the owner's bookmarks across every bot (newest first); `conversationId` narrows it to one conversation. */
export async function listBookmarks(query: { q?: string; conversationId?: string; offset?: number; limit?: number }, signal?: AbortSignal): Promise<{ items: Bookmark[]; hasMore: boolean }> {
  return normalizeBookmarkPage(await call(`bookmarks?${bookmarkListQuery(query)}`, "GET", signal));
}

export async function saveBookmark(conversationId: string, turnId: string): Promise<{ saved: boolean }> {
  const reply = await call(turnPath(conversationId, turnId), "PUT") as { saved?: unknown } | null;
  return { saved: reply?.saved !== false };
}

export async function removeBookmark(conversationId: string, turnId: string): Promise<{ saved: boolean }> {
  const reply = await call(turnPath(conversationId, turnId), "DELETE") as { saved?: unknown } | null;
  return { saved: reply?.saved === true };
}
