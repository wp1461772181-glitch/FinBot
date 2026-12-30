export const TEXT_LIMIT: number;
export const QUOTE_LIMIT: number;
export const EXCERPT_LIMIT: number;
export const ROUNDS_MIN: number;
export const ROUNDS_MAX: number;
export const ALL_NAME: string;
export const ACCENTS: string[];

export type ExplicitMode = "host" | "parallel" | "debate" | "review" | "free";
export type SendMode = "chat" | ExplicitMode;
export type Activity = "listening" | "typing" | "researching";
export const CHAT_MODE: "chat";
export const EXPLICIT_MODES: ExplicitMode[];

export type Mention = { id: string; name: string };
export type Quote = { message_id: string; author: string; excerpt: string };
/** `mode` is the one-shot explicit mode picked for the next send; null (the default, always) is chat. */
export type Draft = { text: string; quotes: Quote[]; chips: string[]; mode: ExplicitMode | null; rounds: number | null };
export type SendPayload = { text: string; mentions: string[]; quote_ids: string[]; mode: SendMode; rounds: number; request_id: string };
export type BuildResult = { ok: true; payload: SendPayload } | { ok: false; reason: "empty" | "too_long" | "no_request" | "bad_mode" };

export function safeHref(url: unknown): string;
export function hostOf(url: unknown): string;
export function parseMentions(text: string, members: ReadonlyArray<Mention>): { ids: string[]; all: boolean };
export function resolveTargets(input: { text: string; chips: ReadonlyArray<string>; members: ReadonlyArray<Mention> }): string[];
export function cleanExcerpt(text: string): string;
export function addQuote(quotes: ReadonlyArray<Quote>, entry: { message_id: string; author?: string; excerpt: string }, limit?: number): { quotes: Quote[]; added: boolean; full: boolean };
export function removeQuote(quotes: ReadonlyArray<Quote>, index: number): Quote[];
export function quoteIds(quotes: ReadonlyArray<Quote>, limit?: number): string[];
export function quoteBlock(quotes: ReadonlyArray<Quote>): string;
export function clampRounds(rounds: number, fallback?: number): number;
export function buildSend(input: { text: string; quotes?: ReadonlyArray<Quote>; chips?: ReadonlyArray<string>; members: ReadonlyArray<Mention>; mode: string; rounds: number; requestId: string }): BuildResult;
export function composedLength(text: string, quotes: ReadonlyArray<Quote>): number;
export function createRequestIds(make: () => string): { idFor(signature: string): string; settled(): void };
export function sendSignature(roomId: string, payload: Omit<SendPayload, "request_id">): string;
export function createDraftStore(): { read(roomId: string): Draft; write(roomId: string, draft: Draft): void; clear(roomId: string): void };
export function nearBottom(box: { scrollHeight: number; scrollTop: number; clientHeight: number }, slack?: number): boolean;
export function unseenCount(messages: ReadonlyArray<{ id: string }>, seenId: string | null): number;
export function runSummary(run: { status: string; round: number; rounds: number; tasks: ReadonlyArray<{ status: string }> } | null): { active: boolean; status: string | null; round: number; rounds: number; done: number; total: number };
export function formatClock(iso: string, now?: Date): string;
export const NOTE_LIMIT: number;
export function pinText(text: string, suffix?: string, limit?: number): string;
export function modeUsesRounds(mode: string): boolean;
export function pickedMode(mode: string | null | undefined): ExplicitMode | null;
export function sendSettings(input: { mode: string | null | undefined; rounds: number; run: { mode: string; rounds: number } | null; active: boolean }): { mode: SendMode; rounds: number };
export function preview(text: string, limit?: number): string;
export function replyTo(
  draft: { quotes: ReadonlyArray<Quote>; chips: ReadonlyArray<string> },
  msg: { id: string; author: string; bot_id: string | null },
  members: ReadonlyArray<{ id: string }>,
): { quotes: Quote[]; chips: string[]; full: boolean };
export function sameSpeaker(
  prev: { kind: string; bot_id: string | null; created_at: string } | null | undefined,
  msg: { kind: string; bot_id: string | null; created_at: string } | null | undefined,
  gapMs?: number,
): boolean;
export type ActivityGroup = { activity: "researching" | "typing"; ids: string[]; shown: string[]; more: number };
export type ActivitySummary = { live: boolean; paused: boolean; groups: ActivityGroup[]; listening: number };
export function activitySummary(
  run: { status: string; round?: number; tasks: ReadonlyArray<{ bot_id: string; status: string; round?: number; activity?: string | null }> } | null | undefined,
  members: ReadonlyArray<{ id: string }>,
  options?: { max?: number },
): ActivitySummary;
export function groupModelName(room: unknown): string;
export function accentFor(members: ReadonlyArray<{ id: string }>, botId: string | null): string;
