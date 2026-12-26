import { ApiError, agentPath, ownerHeaders } from "./base";
import { normalizeSearchPage } from "../history-search.mjs";
import { normalizeTurn } from "../history-quote.mjs";

export type HistoryHit = { conversationId: string; turnId: string; botId: string | null; messageId: string; role: "user" | "assistant" | "file"; fileId?: string; createdAt: string; title: string; snippet: string };
export type HistoryTurn = { question: string; answer: string; createdAt: string; sources: { title: string; quote: string; url: string }[] };

/** One page of the owner's history search.  `query` is built by searchQuery (history-search.mjs).  Owner only. */
export async function searchHistory(query: string, signal?: AbortSignal): Promise<{ items: HistoryHit[]; hasMore: boolean }> {
  const response = await fetch(agentPath(`history/search?${query}`), { signal, cache: "no-store", headers: ownerHeaders() });
  if (!response.ok) throw new ApiError(response.status === 403 ? "登录个人聊天后才能搜索历史。" : response.status === 422 ? "搜索条件不正确，请检查后再试。" : "搜索暂时不可用，请稍后重试。", response.status);
  return normalizeSearchPage(await response.json().catch(() => null)) as { items: HistoryHit[]; hasMore: boolean };
}

/** One turn in full: its question, answer, time and sources (for 引用追问). */
export async function fetchHistoryTurn(turnId: string, conversationId: string, signal?: AbortSignal): Promise<HistoryTurn> {
  const path = `history/turns/${encodeURIComponent(turnId)}?conversation_id=${encodeURIComponent(conversationId)}`;
  const response = await fetch(agentPath(path), { signal, cache: "no-store", headers: ownerHeaders() });
  if (!response.ok) throw new ApiError(response.status === 404 ? "这一轮已经找不到了。" : response.status === 403 ? "登录个人聊天后才能引用历史。" : "没能读取这一轮，请稍后重试。", response.status);
  const turn = normalizeTurn(await response.json().catch(() => null));
  if (!turn) throw new ApiError("这一轮没有可引用的内容。", 200);
  return turn;
}
