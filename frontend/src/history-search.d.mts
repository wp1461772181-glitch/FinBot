import type { HistoryHit, HistoryTurn } from "./api/history-search";

export const SEARCH_KINDS: string[];
export const PAGE_SIZE: number;
export const MAX_QUERY: number;
export function normalizeQuery(value: unknown): string;
export function isoDate(value: unknown): string;
export function searchQuery(input?: { q?: string; kind?: string; botId?: string; after?: string; before?: string; offset?: number; limit?: number }): { ok: true; query: string } | { ok: false; reason: "empty" | "range" };
export function normalizeSearchPage(data: unknown): { items: HistoryHit[]; hasMore: boolean };
export function appendHits(previous: HistoryHit[], next: HistoryHit[]): HistoryHit[];
export function hitKey(hit: HistoryHit): string;
export function highlightParts(snippet: string, q: string): { text: string; hit: boolean }[];
export function createLatest(): { next: () => number; isCurrent: (id: number) => boolean; cancel: () => void };
export type { HistoryTurn };
