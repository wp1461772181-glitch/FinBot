import type { Config, Control, Mode, Msg, Room, Schedule } from "./client";

export const ACTIVE_POLL_MS: number;
export const IDLE_POLL_MS: number;
export const GRACE_READS: number;
export const LIST_POLL_MS: number;
export const LIST_IDLE_POLL_MS: number;

export type BadgeKind = "neutral" | "progress" | "success" | "failure" | "opinion" | "action";
export type Template = { id: string; name: string; topic: string; mode: Mode; rounds: number; roles: string[] };
export type SeatBot = { id: string; hidden?: boolean; pinned?: boolean };
export type SingleFlight = { busy(): boolean; run<T>(task: () => Promise<T> | T): Promise<T> };
export type SyncStatus = "none" | "stale" | "live" | "idle";
/** A bot's doing in a live run: the job's own activity, or "working" for a job of an explicit mode. */
export type ActivityKind = "listening" | "typing" | "researching" | "working";
export type LiveActivity = { botId: string | null; activity: ActivityKind; others: number };
export type RowPreview = { kind: "message" | "topic" | "none"; who: string; text: string; from: "user" | "bot" | "none" };
/** Group id → ISO time the reader last saw that group up to. */
export type Seen = Record<string, string>;

export function teamParam(raw: string | undefined | null): string;
export function teamPath(id?: string | null): string;
export function isLive(room: Pick<Room, "run"> | null | undefined): boolean;
export function isScheduled(room: Pick<Room, "temporary" | "schedule"> | null | undefined): boolean;
export function isChat(room: Pick<Room, "mode" | "run"> | null | undefined): boolean;
export function isStoppable(room: Pick<Room, "run"> | null | undefined): boolean;
export function stopBody(room: Pick<Room, "run"> | null | undefined): Control | null;
export function retryDelay(failures: number): number;
export function pollDelay(room: Room | null | undefined, options?: { hidden?: boolean; failures?: number; grace?: number }): number | null;
export function listDelay(rooms: Room[] | null | undefined, options?: { hidden?: boolean; failures?: number }): number | null;
export function syncStatus(room: Room | null | undefined, options?: { stale?: boolean }): SyncStatus;
export const SYNC_PHRASE: Record<SyncStatus, string>;
export function roomSignature(room: Room): string;
export function acceptRoom(current: Room | null | undefined, incoming: Room | null | undefined): Room | null;
export function summarize(room: Room): Room;
export function patchList(rooms: Room[] | null | undefined, room: Room): Room[];
export function mergeList(prev: Room[] | null | undefined, incoming: Room[], keep?: ReadonlySet<string>): Room[];
export function singleFlight(): SingleFlight;
export function offSchedule(): Schedule;
export function cloneSeed(room: Room, botIds: readonly string[], suffix?: string): Config;
export const TEMPLATES: readonly Template[];
export function usableBots(bots: readonly SeatBot[]): SeatBot[];
export function templateReady(bots: readonly SeatBot[]): boolean;
export function templateSeed(template: Template, bots: readonly SeatBot[], t?: (text: string) => string): Config | null;
export function runBadge(room: Pick<Room, "run"> | null | undefined): { kind: BadgeKind; label: string } | null;
export function triggerLabel(room: Pick<Room, "temporary" | "schedule"> | null | undefined): string;

export const ACTIVITY_PHRASE: Record<ActivityKind, string>;
export const MANY_PHRASE: string;
export function liveActivity(room: Pick<Room, "run"> | null | undefined): LiveActivity | null;
export function activityPhrase(activity: LiveActivity | ActivityKind | null | undefined, named?: boolean): string;
export function oneLine(value: unknown, max?: number): string;
export function lastMessage(room: Pick<Room, "messages"> | null | undefined): Msg | null;
export function rowPreview(room: Pick<Room, "messages" | "topic"> | null | undefined): RowPreview;
export function parseSeen(raw: string | null | undefined): Seen;
export function serializeSeen(seen: Seen): string;
export function markSeen(seen: Seen, id: string, stamp: string): Seen;
export function baselineSeen(seen: Seen, rooms: readonly Pick<Room, "id" | "updated_at">[] | null | undefined): Seen;
export function isUnread(room: Pick<Room, "id" | "updated_at"> | null | undefined, seen: Seen | null | undefined): boolean;
export function knownMembers<B extends { id: string }>(room: Pick<Room, "members"> | null | undefined, bots: readonly B[] | null | undefined): { member: Room["members"][number]; bot: B }[];
