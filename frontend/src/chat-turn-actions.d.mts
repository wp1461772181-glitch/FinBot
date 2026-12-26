import type { Background, DetachedRecord, StorageLike } from "./chat-detached.mjs";

export type TurnTarget = { conversationId: string; turnId: string; detachable: boolean };
export type AnswerNowResult = { accepted: true } | { accepted: false; reason: "rejected" | "unreachable" };
export type BackgroundTarget = { line: string; conversationId: string };

export function turnControlTarget(input: { state: string; archive: boolean; handle: { dead?: boolean; answer?: boolean; conversationId?: string | null; turnId?: string; detachable?: boolean } | null | undefined; fallbackConversationId?: string | null }): TurnTarget | null;
export function answerNowRequest(base: string, conversationId: string, turnId: string): { url: string; body: string };
export function answerNowResult(status: number, data: unknown): AnswerNowResult;
export function answerNowNote(result: AnswerNowResult): string;
export function backgroundPlan(input: { target: TurnTarget | null; messages: ReadonlyArray<{ role?: string; client_key?: string; content?: string }> | undefined; userKey: string; marker: DetachedRecord | null; now: number; mode?: string }): { conversationId: string; record: (DetachedRecord & { mode?: string }) | null; background: Background } | null;
export function dropDetachedIfSame(storage: StorageLike | null | undefined, conversationId: string, turnId: string | null | undefined, mode?: string): boolean;
export function backgroundTargets(entries: ReadonlyArray<readonly [string, { background?: Background | null; conversationId?: string | null }]> | undefined, activeLine: string | null): BackgroundTarget[];
export function targetsKey(targets: ReadonlyArray<BackgroundTarget>): string;
