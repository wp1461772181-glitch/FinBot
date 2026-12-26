import type { BookmarkStorage } from "./question-rail.mjs";

export type BookmarkItem = { conversationId: string; turnId: string; botId: string | null; question: string; createdAt: string; savedAt: string };
export type BookmarkPage = { items: BookmarkItem[]; hasMore: boolean };
export type BookmarkApi = {
  list(query: { conversationId: string; offset: number; limit: number }): Promise<BookmarkPage>;
  put(conversationId: string, turnId: string): Promise<{ saved: boolean }>;
  remove(conversationId: string, turnId: string): Promise<{ saved: boolean }>;
};
export type BookmarkSnapshot = { owner: boolean; error: string; version: number };
export type BookmarkStore = {
  subscribe(fn: () => void): () => void;
  get(): BookmarkSnapshot;
  isSaved(conversationId: string | null, turnId: string | null | undefined): boolean;
  set(conversationId: string | null, turnId: string | null | undefined, want: boolean): Promise<boolean>;
  toggle(conversationId: string | null, turnId: string | null | undefined): Promise<boolean>;
  load(conversationId: string | null): Promise<void>;
  legacyPending(): { conversationId: string; turnId: string }[];
  migrateLegacy(): Promise<{ moved: number; failed: number }>;
  clearError(): void;
};
export const BOOKMARK_PAGE: number;
export function bookmarkKey(conversationId: string, turnId: string): string;
export function normalizeBookmarkPage(payload: unknown): BookmarkPage;
export function bookmarkListQuery(options?: { q?: string; conversationId?: string; offset?: number; limit?: number }): string;
export function appendBookmarks(shown: BookmarkItem[], page: BookmarkItem[]): BookmarkItem[];
export function createBookmarkStore(options: { api: BookmarkApi; getScope: () => string | null; storage: BookmarkStorage }): BookmarkStore;
