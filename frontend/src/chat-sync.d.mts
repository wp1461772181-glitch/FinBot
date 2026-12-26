export function pollDelay(options?: { hidden?: boolean; failures?: number }): number;
type Msg = { role: string; content: string; turn_id?: string };
type LineState<M extends Msg> = { messages: M[]; state: string; restoring: boolean; conversationId: string | null };
export function mergeNewTurns<M extends Msg>(local: M[], serverTail: M[]): { messages: M[]; added: number; gap: boolean };
export function mergeReconciliation<M extends Msg>(local: M[], serverTail: M[]): { messages: M[]; updated: number };
export function canSync<M extends Msg>(lineState: LineState<M> | null | undefined, conversationId: string | null): boolean;
export type TailEvaluation<M extends Msg> = { kind: "ignored" } | { kind: "gap" } | { kind: "noop" } | { kind: "merge"; messages: M[]; added: number };
export function evaluateTail<M extends Msg>(lineState: LineState<M> | null | undefined, serverTail: M[], conversationId: string | null): TailEvaluation<M>;
export function planTailSync<M extends Msg>(lineState: LineState<M> | null | undefined, serverTail: M[], conversationId: string | null): { messages: M[]; added: number } | null;

export const LIVE_LIMIT: number, FIRST_OLDER_LIMIT: number, OLDER_LIMIT: number, MAX_OLDER_PAGES: number;
export type SyncPage<M extends Msg> = { messages: M[]; hasMore: boolean; nextBefore: number | null; version?: string | null; unchanged?: boolean };
export type SyncRequest = { before: number | null; limit: number; poll?: boolean; since?: string | null };
export type SyncResult<M extends Msg> =
  | { outcome: "unchanged"; version: string }
  | { outcome: "window"; messages: M[]; version: string | null; complete: boolean; pages: number }
  | { outcome: "ignored"; reason: string }
  | { outcome: "failed"; reason: "no-anchor" | "stalled" | "limit"; pages: number };
export function syncConversation<M extends Msg>(options: {
  fetchPage: (request: SyncRequest) => Promise<SyncPage<M>>;
  getLine: () => LineState<M> | null | undefined;
  conversationId: string | null;
  since?: string | null;
  isCurrent?: () => boolean;
  maxPages?: number;
}): Promise<SyncResult<M>>;

export type SyncToken = { line: string; conversationId: string | null; epoch: number; since: string | null };
export function syncLineOnce<M extends Msg>(options: {
  cursor: ReturnType<typeof createSyncCursor>;
  line: string;
  conversationId: string;
  fetchPage: (request: SyncRequest) => Promise<SyncPage<M>>;
  getLine: () => LineState<M> | null | undefined;
  isCurrent?: () => boolean;
  merge: (messages: M[]) => TailEvaluation<M>["kind"];
  expire: () => void;
}): Promise<"ok" | "failed" | "ignored">;
export function createSyncCursor(): {
  begin(line: string, conversationId: string | null): SyncToken;
  valid(token: SyncToken): boolean;
  commit(token: SyncToken, version: string | null | undefined): boolean;
  reset(line?: string): void;
  peek(line: string): { conversationId: string | null; version: string | null };
};
