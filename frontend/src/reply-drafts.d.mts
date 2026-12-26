import type { ReplyQuote } from "./api/conversations";
import type { DraftSlots } from "./draft-slots.mjs";

export type ReplyTicket = { line: string; epoch: number; quotes: readonly ReplyQuote[] };
export type ReplyDrafts = {
  quotes(line: string): readonly ReplyQuote[];
  other(line: string): number;
  add(line: string, quote: ReplyQuote): "added" | "duplicate" | "full" | "long";
  remove(line: string, index: number): void;
  clear(line: string): void;
  move(toLine: string): void;
  take(line: string): ReplyTicket | null;
  release(ticket: ReplyTicket | null | undefined): void;
  restore(ticket: ReplyTicket | null | undefined): void;
  /** Take in what the storage holds now (another tab wrote it, or the login changed). */
  refresh(): void;
  subscribe(listener: () => void): () => void;
};
export const MAX_QUOTES: number;
export const MAX_QUOTE_CHARS: number;
export function codepoints(text: string): number;
export function cleanQuote(value: unknown): ReplyQuote | null;
export function cleanQuotes(list: unknown): ReplyQuote[];
export function sameQuote(a: ReplyQuote, b: ReplyQuote): boolean;
export function withinLimits(list: readonly ReplyQuote[]): boolean;
export function wireQuotes(list: unknown, request?: { resume?: unknown; pendingRequestId?: string }): ReplyQuote[];
export function withCleanQuotes<T>(message: T): T;
export function messageQuotes(messages: readonly { reply_quotes?: unknown }[], index: number): ReplyQuote[];
export function turnQuotes(messages: readonly { role?: string; turn_id?: string; reply_quotes?: unknown }[], turnId: string): ReplyQuote[];
export function parseBasket(raw: string | null | undefined): { line: string; quotes: readonly ReplyQuote[] };
export function createReplyDrafts(options?: { owner?: () => string; slots?: DraftSlots }): ReplyDrafts;
