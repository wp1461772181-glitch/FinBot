import { ownerJson } from "./owner";

// 今天: the owner's daily briefing, one read (GET /agent-chat/today).  Owner only; the page never calls it for a guest, and nothing here writes.

export type TodayHighlightKind = "thesis" | "filing" | "alert" | "task" | "confirm";
export type TodayCounts = { holdings: number; watching: number; views: number; pending: number };
export type TodayCompany = {
  symbol: string; name: string; held: boolean; watched: boolean; view: string | null;
  /** Stored close (positive) and its trading day "YYYY-MM-DD"; the next expected earnings day, US Eastern "YYYY-MM-DD".  Absent when the server sends none. */
  close?: number | null; price_date?: string | null; earnings_date?: string | null;
  /** The owner pinned a chat turn to this company (absent when the server does not say). */
  pinned?: boolean;
};
export type TodayHighlight = { id: string; kind: TodayHighlightKind; symbol: string | null; title: string; detail: string; at: string; source_url: string | null };
export type TodayRecent = { conversation_id: string; turn_id: string; bot_id: string | null; bot_name: string | null; question: string; at: string };
export type Today = { as_of: string; counts: TodayCounts; companies: TodayCompany[]; highlights: TodayHighlight[]; recent: TodayRecent[]; unavailable: string[] };

export async function getToday(signal?: AbortSignal): Promise<Today> {
  return await ownerJson<Today>("today", { signal }, "今天的内容暂时无法读取。");
}
