import type { HistoryTurn } from "./api/history-search";

export const QUOTE_LIMITS: { question: number; answer: number; sources: number; title: number; sourceQuote: number; url: number; total: number; followup: number; min: number };
export function normalizeTurn(data: unknown): HistoryTurn | null;
export function turnFromMessages(messages: { turn_id?: string; role: string; content: string; status?: string; citations?: { title: string; quote?: string; source_url?: string | null }[] }[], turnId: string): HistoryTurn | null;
export function buildQuote(input: { question: string; answer: string; when?: string; label?: string; sources?: { title: string; quote: string; url: string }[] }, limits?: typeof QUOTE_LIMITS): { text: string; truncated: boolean; fits: boolean };
export function appendQuote(draft: string, quote: string): string;
export function quoteIntoDraft(draft: string, input: { question: string; answer: string; when?: string; label?: string; sources?: { title: string; quote: string; url: string }[] }, limits?: typeof QUOTE_LIMITS): { ok: boolean; draft: string; truncated: boolean };
export function quoteStillWanted(asked: { line: string; conversationId: string | null; token: number } | null, now: { line: string; conversationId: string | null; token: number }): boolean;
