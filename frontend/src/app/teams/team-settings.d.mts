import type { Bot } from "../../api/bots";
import type { Config, Member, Mode, Schedule } from "./client";

export type ScheduleKind = Schedule["kind"];
/** The form's schedule: the threshold is the text being typed. */
export type ScheduleDraft = Omit<Schedule, "threshold"> & { threshold: string };
export type Draft = Omit<Config, "schedule" | "members"> & { members: Member[]; schedule: ScheduleDraft };
export type MemberState = "ok" | "hidden" | "removed";
export type Problem = { field: "name" | "topic" | "members" | "host" | "member" | "role" | "mode" | "rounds" | "schedule" | "symbol" | "threshold" | "hour" | "weekday" | "instruction"; message: string; index?: number; bot_id?: string };
export type Template = { id: string; name: string; mode: Mode; rounds: number; topic: string; roles: readonly string[] };

export declare const LIMITS: Readonly<{ name: number; topic: number; role: number; instruction: number; membersMin: number; membersMax: number; roundsMin: number; roundsMax: number; symbol: number }>;
export declare const MODE_KEYS: readonly Mode[];
export declare const SCHEDULE_KINDS: readonly ScheduleKind[];
export declare const SCHEDULE_LABELS: Readonly<Record<ScheduleKind, string>>;
export declare const WEEKDAY_LABELS: readonly string[];
export declare const TEMPLATES: readonly Template[];

export declare function size(text: string): number;
export declare function blankSchedule(): ScheduleDraft;
export declare function blankDraft(): Draft;
export declare function draftFromConfig(config: Partial<Config> | null | undefined): Draft;
export declare function parseThreshold(text: string): number | null;
export declare function configFromDraft(draft: Draft): Config;
export declare function draftChanged(a: Draft, b: Draft): boolean;
export declare function memberState(botId: string, bots: Bot[]): MemberState;
export declare function botLabels(bots: Bot[]): Map<string, string>;
export declare function removeMember(draft: Draft, botId: string): Draft;
export declare function toggleMember(draft: Draft, botId: string, bots: Bot[]): Draft;
export declare function setHost(draft: Draft, botId: string): Draft;
export declare function setRole(draft: Draft, botId: string, role: string): Draft;
export declare function setTemporary(draft: Draft, on: boolean): Draft;
export declare function setSchedule(draft: Draft, patch: Partial<ScheduleDraft>): Draft;
export declare function estimateCalls(draft: Draft): number;
export declare function needsAck(draft: Draft, base: Draft | null | undefined): boolean;
export declare function applyTemplate(template: Template, draft: Draft, bots: Bot[], translate?: (text: string) => string): Draft;
export declare function validateDraft(draft: Draft, bots: Bot[]): Problem[];
