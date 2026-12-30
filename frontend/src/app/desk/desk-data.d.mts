export type DeskRowData = { id: string; title: string; detail: string; meta: string; badge?: string; tone?: "positive" | "negative" | "neutral" };
export type DeskKind = "routines" | "portfolio" | "memory";
export type DeskRead<T = unknown> = { raw: T; asOf: string };
export type DeskStore = {
  read<T>(key: string, load: (signal: AbortSignal) => Promise<T>, options?: { force?: boolean; signal?: AbortSignal }): Promise<DeskRead<T>>;
  invalidate(): void;
  retain(login: string): void;
  size(): number;
};
export type RowContext = { t?: (text: string) => string; locale?: string; when?: (iso: string) => string };
export type StorageLike = { getItem(key: string): string | null };

export function loginKey(storage: StorageLike): string;
export function deskKey(login: string, kind: DeskKind): string;
export function createDeskStore(options?: { now?: () => number; ttl?: number; burst?: number }): DeskStore;
export function slimPositions(summary: { positions?: unknown } | null | undefined): Array<{ symbol: string; shares: string | null; price: string | null; price_date: string | null; market_value: string | null; floating_pnl: string | null; floating_pnl_pct: string | null }>;
export function activeItems<T extends { id: string; status: string }>(items: T[] | null | undefined): T[];
export function slimItems(items: unknown): Array<{ id: string; kind: string; text: string; status: string; scope: string; bot_id: string | null; bot_name: string | null; created_at: string | null; updated_at: string | null }>;
export function memoryInScope<T extends { id: string; status: string; scope: string; bot_id: string | null }>(items: T[] | null | undefined, botId: string | null): T[];
export function taskRow(task: Record<string, any>, context?: RowContext): DeskRowData;
export function positionRow(position: Record<string, any>, context?: RowContext): DeskRowData;
export function memoryRow(item: Record<string, any>, context?: RowContext): DeskRowData;
export function deskRows(kind: DeskKind, raw: unknown, options?: RowContext & { botId?: string | null }): DeskRowData[];
