export type MemoryVia = "preload" | "recall" | "read";
export type MemorySource = { conversation_id: string; turn_id: string; bot_id: string | null; bot_name: string; date: string; role: "user" | "assistant" | ""; snippet: string; via: MemoryVia };
export type MemoryJumpHit = { conversationId: string; turnId: string; botId: string | null; messageId: string; role: "user" | "assistant"; createdAt: string; title: string; snippet: string };

export const MEMORY_SOURCE_LIMIT: number;
export const VIA_KEYS: Record<MemoryVia, string>;
export function memoryKey(item: Pick<MemorySource, "conversation_id" | "turn_id">): string;
export function normalizeMemorySource(raw: unknown): MemorySource | null;
export function normalizeMemorySources(items: unknown): MemorySource[];
export function mergeMemorySources(current: unknown, incoming: unknown): MemorySource[];
export function memoryJumpHit(item: MemorySource): MemoryJumpHit;
export function hasPreloadOnly(items: MemorySource[]): boolean;
