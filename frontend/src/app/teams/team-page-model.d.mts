import type { Config, Mode, Room, Schedule } from "./client";

export const ACTIVE_POLL_MS: number;
export const IDLE_POLL_MS: number;
export const LIST_POLL_MS: number;

export type BadgeKind = "neutral" | "progress" | "success" | "failure" | "opinion" | "action";
export type Template = { id: string; name: string; topic: string; mode: Mode; rounds: number; roles: string[] };
export type SeatBot = { id: string; hidden?: boolean; pinned?: boolean };
export type SingleFlight = { busy(): boolean; run<T>(task: () => Promise<T> | T): Promise<T> };

export function teamParam(raw: string | undefined | null): string;
export function teamPath(id?: string | null): string;
export function isLive(room: Pick<Room, "run"> | null | undefined): boolean;
export function isScheduled(room: Pick<Room, "temporary" | "schedule"> | null | undefined): boolean;
export function retryDelay(failures: number): number;
export function pollDelay(room: Room | null | undefined, options?: { hidden?: boolean; failures?: number }): number | null;
export function listDelay(rooms: Room[] | null | undefined, options?: { hidden?: boolean; failures?: number }): number | null;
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
