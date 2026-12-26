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
