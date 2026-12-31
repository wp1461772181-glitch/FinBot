// Wire types of the research-group API (/agent-chat/teams).  They live beside the pure helper that validates them;
// client.ts re-exports every one, and the components import them from "./client".
/** `memo` is the owner's 专业备忘 (at most MEMO_MAX characters); absent for an old group, "" clears a saved one. */
export type Member = { bot_id: string; role: string; memo?: string };
export type Mode = "chat" | "host" | "parallel" | "debate" | "review" | "free";
export type JobActivity = "listening" | "typing" | "researching";
export type ScheduleKind = "off" | "daily" | "weekly" | "filing" | "price_above" | "price_below";
export type Schedule = { kind: ScheduleKind; symbol: string; threshold: number | null; hour: number; weekday: number; instruction: string };
export type Config = { name: string; topic: string; host_id: string; members: Member[]; mode: Mode; rounds: number; temporary: boolean; schedule: Schedule; model?: string|null };
export type Source = { title: string; url: string; excerpt: string };
export type MsgKind = "user" | "plan" | "report" | "challenge" | "summary" | "system";
export type Msg = { task_id?: string; task_title?: string;
  id: string; run_id: string | null; kind: MsgKind; bot_id: string | null; author: string; text: string; created_at: string;
  mentions: string[]; quote_ids: string[]; sources: Source[];
};
export type Note = { id: string; text: string; symbol: string; message_id: string | null; created_at: string };
export type JobStatus = "queued" | "running" | "complete" | "failed" | "stopped";
export type Job = { background?: boolean; slot?: number; origin_id?: string; result_id?: string; id: string; bot_id: string; round: number; assignment: string; status: JobStatus; error: string; activity?: JobActivity };
export type RunStatus = "queued" | "running" | "paused" | "stopped" | "complete" | "partial" | "failed";
export type Run = { pause_reason?: string; window_calls?: number;
  coordinator_id?: string;
  id: string; status: RunStatus; mode: Mode; rounds: number; round: number; question: string; targets: string[]; tasks: Job[];
  created_at: string; updated_at: string; error: string; calls: number;
};
export type Room = Config & {
  group_memory?: { kind: "topic" | "style" | "watch" | "terms"; message_id: string; text: string }[];
  id: string; version: number; created_at: string; updated_at: string; messages: Msg[]; notes: Note[]; run: Run | null; last_trigger_at: string | null;
};
export type Send = { text: string; mentions: string[]; quote_ids: string[]; mode: Mode; rounds: number; request_id: string };
export type Control = { action: "pause" | "resume" | "stop" | "retry" | "summarize" | "cancel_task"; run_id: string; task_id?: string; bot_id?: string };
export type NoteInput = { text: string; symbol: string; message_id: string | null };
export type TeamScope = "list" | "get" | "create" | "save" | "send" | "control" | "note";

export const MODES: Mode[];
export const MODE_PHRASE: Record<Mode, string>;
/** The mode of a new room: ordinary conversation. */
export const DEFAULT_MODE: Mode;
export const JOB_ACTIVITIES: JobActivity[];
export const SCHEDULE_KINDS: ScheduleKind[];
export const CONTROL_ACTIONS: Control["action"][];
export const MEMBER_MIN: number;
export const MEMBER_MAX: number;
export const ROUNDS_MIN: number;
export const ROUNDS_MAX: number;
export const MEMO_MAX: number;

export function isUuid(value: unknown): value is string;
/** A copy of the value without any key that starts with "_" (private engine keys), at every depth. */
export function stripPrivate<T>(value: T): T;
export function defaultSchedule(): Schedule;
export function defaultConfig(): Config;
/** The Room in a server reply, cleaned (private keys stripped, bad fields defaulted); null when it is not a room at all. */
export function normalizeRoom(payload: unknown): Room | null;
/** The rooms of a list reply ({teams: [...]}); null when the reply has no list. */
export function normalizeRooms(payload: unknown): Room[] | null;
/** A Config ready to send: strings trimmed, a temporary room unscheduled, threshold only where a price line needs it. */
export function cleanConfig(config: Config): Config;
/** A Chinese sentence naming the first problem of a Config, or null when it can be saved. */
export function configProblem(config: Config): string | null;
export function sendProblem(body: Send): string | null;
export function controlProblem(body: Control): string | null;
export function noteProblem(body: NoteInput): string | null;
/** The Chinese sentence for a failed request.  `status` is the HTTP status, or undefined when no reply arrived. */
export function teamErrorMessage(status: number | undefined, scope: TeamScope): string;
