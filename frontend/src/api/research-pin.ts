import { agentChatUrl } from "../agent-chat-url.mjs";
import { ApiError, chatCredential, configuredApiBaseUrl } from "./base";

/** `id`: the note's name on the server; pinning the same answer again returns the same one (the server dedupes). */
export type PinnedNote = { saved: boolean; id: string };

/** Pin one finished answer of the owner (a completed turn) to a company's dossier.  Throws ApiError with a sentence the reader can act on. */
export async function pinResearchNote(symbol: string, body: { conversation_id: string; turn_id: string }, signal?: AbortSignal): Promise<PinnedNote> {
  const url = agentChatUrl("stream", configuredApiBaseUrl).replace(/stream$/, `dossiers/${encodeURIComponent(symbol)}/notes`);
  let response: Response;
  try {
    response = await fetch(url, { method: "POST", signal, cache: "no-store",
      headers: { Accept: "application/json", "Content-Type": "application/json", "X-Chat-Session": chatCredential() }, body: JSON.stringify(body) });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError("没有连上服务器，请重试。");
  }
  if (!response.ok) {
    const status = response.status;
    throw new ApiError(status === 401 || status === 403 ? "只有登录的个人账号可以保存。" : status === 404 ? "找不到这条回答，可能还没有完成。" : status === 422 ? "股票代码或这条回答不能保存。" : "保存没有成功，请重试。", status);
  }
  const data = await response.json().catch(() => null) as { saved?: unknown; id?: unknown } | null;
  if (!data || typeof data.id !== "string" || !data.id) throw new ApiError("保存没有成功，请重试。", response.status);
  return { saved: data.saved === true, id: data.id };
}


/** The result of pinning to one company: saved, or the sentence for why not.  One company failing never hides another's result. */
export type PinOutcome = { symbol: string; ok: true; note: PinnedNote } | { symbol: string; ok: false; message: string };

/** Pin the same answer to each company, one request per distinct code (the endpoint is idempotent, so retrying only the failed ones is safe). */
export async function pinResearchNotes(targets: { symbol: string; body: { conversation_id: string; turn_id: string } }[], signal?: AbortSignal): Promise<PinOutcome[]> {
  const seen = new Set<string>();
  const distinct = targets.filter(target => !seen.has(target.symbol) && !!seen.add(target.symbol));
  return Promise.all(distinct.map(async ({ symbol, body }): Promise<PinOutcome> => {
    try {
      return { symbol, ok: true, note: await pinResearchNote(symbol, body, signal) };
    } catch (error) {
      return { symbol, ok: false, message: error instanceof Error && error.message ? error.message : "保存没有成功，请重试。" };
    }
  }));
}
