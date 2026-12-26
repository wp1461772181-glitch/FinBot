export const MAX_DRAFT: number;
export const HANDOFF_TTL_MS: number;
export type ResearchAction = { id: "deeper" | "counter" | "track" | "compare"; label: string; prompt: string };
export const RESEARCH_ACTIONS: readonly ResearchAction[];
export type Placement = { kind: "set" | "append" | "same" | "long"; text: string };
export function placeDraft(current: string, prompt: string, max?: number): Placement;
export type DraftInbox = {
  put(prompt: string): boolean;
  take(): string | null;
  clear(): void;
  subscribe(listener: () => void): () => void;
  version(): number;
};
export function createDraftInbox(options?: { owner?: () => string; now?: () => number; ttl?: number }): DraftInbox;
export function normalizeTicker(value: unknown): string;
export function firstTicker(...candidates: unknown[]): string;
export function pinTarget(input: { symbol: unknown; conversationId?: string | null; turnId?: string | null }): { symbol: string; body: { conversation_id: string; turn_id: string } } | null;


export const MAX_TARGETS: number;
export type TargetReason = "question" | "answer" | "source" | "workspace";
export type TargetSuggestion = { symbol: string; selected: boolean; reasons: TargetReason[] };
export type TurnMessage = { role?: string; content?: string; turn_id?: string; [key: string]: unknown };
export function scanText(text: unknown, known?: ReadonlySet<string>): { marked: Map<string, number>; loose: Map<string, number> };
export function structuredSymbols(message: unknown): string[];
export function turnEvidence(messages: readonly TurnMessage[] | null | undefined, message: TurnMessage): { question: string; answer: string; structured: string[] };
export function suggestTargets(input?: { question?: string; answer?: string; structured?: readonly string[]; ambient?: readonly unknown[] }): TargetSuggestion[];
export function parseTickers(text: unknown): { symbols: string[]; invalid: string[] };
export function collectTargets(chosen: readonly string[], text: unknown): { symbols: string[]; invalid: string[]; tooMany: boolean };
export function pinTargets(input: { symbols: readonly string[]; conversationId?: string | null; turnId?: string | null }): { symbol: string; body: { conversation_id: string; turn_id: string } }[];
export function unsavedSymbols(symbols: readonly string[], results: Record<string, { ok: boolean } | undefined> | null | undefined): string[];
