export type ToolProgressEntry = { startedAt?: number; state?: "ready" | "failed"; elapsedMs?: number };
export type ToolProgressMap = Record<string, ToolProgressEntry>;
export type ToolProgressRow = { id: string; label: string; state: "running" | "ready" | "failed"; elapsedMs: number | null };

export function recordToolStart(progress: ToolProgressMap | undefined, callId: unknown, now: number): ToolProgressMap;
export function recordToolProgress(progress: ToolProgressMap | undefined, data: unknown): ToolProgressMap;
export function toolProgressRows(toolTrace: ReadonlyArray<{ call_id?: string; name?: string; status?: string }> | undefined, progress: ToolProgressMap | undefined, now: number): ToolProgressRow[];
export function toolProgressText(row: ToolProgressRow, seconds: string, t?: (text: string) => string): string;
