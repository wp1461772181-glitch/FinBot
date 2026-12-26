import type { HistoryHit, HistoryTurn } from "./api/history-search";
import type { ReplyQuote } from "./api/conversations";

export const QUOTE_LIMITS: { question: number; answer: number; sources: number; title: number; sourceQuote: number; url: number; total: number; followup: number; min: number };
export function normalizeTurn(data: unknown): HistoryTurn | null;
export function turnFromMessages(messages: { turn_id?: string; role: string; content: string; status?: string; citations?: { title: string; quote?: string; source_url?: string | null }[] }[], turnId: string): HistoryTurn | null;
export function buildQuote(input: { question: string; answer: string; when?: string; label?: string; sources?: { title: string; quote: string; url: string }[] }, limits?: typeof QUOTE_LIMITS): { text: string; truncated: boolean; fits: boolean };
export function appendQuote(draft: string, quote: string): string;
export function quoteIntoDraft(draft: string, input: { question: string; answer: string; when?: string; label?: string; sources?: { title: string; quote: string; url: string }[] }, limits?: typeof QUOTE_LIMITS): { ok: boolean; draft: string; truncated: boolean };
export function quoteStillWanted(asked: { line: string; conversationId: string | null; token: number; owner?: string } | null, now: { line: string; conversationId: string | null; token: number; owner?: string }): boolean;
export function snippetQuote(input: { role: string | undefined; text: string | undefined; turnId: string | undefined; conversationId: string | undefined }): ReplyQuote | null;
export function hitSnippetQuote(hit: Pick<HistoryHit, "role" | "snippet" | "turnId" | "conversationId">): ReplyQuote | null;
export function memorySnippetQuote(item: { role?: string; snippet?: string; turn_id?: string; conversation_id?: string }): ReplyQuote | null;
export function answerQuote(input: { answer: string; turnId: string | undefined; conversationId: string | null | undefined }): { ok: true; quote: ReplyQuote } | { ok: false; reason: "empty" | "origin" | "long" };
