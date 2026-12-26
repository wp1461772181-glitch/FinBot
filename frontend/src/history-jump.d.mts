export type Jump = { turnId: string; conversationId: string; botId: string | null; createdAt: string; title: string; startPath: string; expectedPath: string; arrived: boolean; opened: boolean; matched: boolean; loads: number; loadingFrom: number | null; loadAt: number; sawLoading: boolean; startedAt: number };
export type JumpView = { botId: string | null; conversationId: string | null; messages: { turn_id?: string; role: string }[]; historyHasMore: boolean; loadingEarlier: boolean; restoring: boolean; sending: boolean; archive: boolean };
export type JumpStep = { kind: "wait" | "open" | "load" | "found" | "stop" | "cancel"; patch?: Partial<Jump>; index?: number; reason?: "timeout" | "busy" | "missing" | "no-progress" | "limit" };

export const JUMP_LIMITS: { loads: number; ms: number; noProgressMs: number };
export function findTurnIndex(messages: { turn_id?: string; role: string }[], turnId: string): number;
export function newJump(hit: { turnId: string; conversationId: string; botId?: string | null; createdAt?: string; title?: string }, ctx: { path: string; now: number }): Jump;
export function pathVerdict(jump: Jump, pathname: string): "arrived" | "waiting" | "cancel";
export function jumpStep(jump: Jump, view: JumpView, now: number): JumpStep;
