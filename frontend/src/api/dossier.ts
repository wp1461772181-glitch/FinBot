import { ApiError, agentPath, ownerHeaders } from "./base";

export type DossierCheck = {
  id: string; verdict: "holds" | "broken" | "unknown" | string; reason: string; form: string; accession_number: string;
  period_end: string | null; filed_at: string | null; created_at: string; flags: string[];
  evidence: { source_url?: string; location?: string; quote?: string }; judged_by: string;
};
export type DossierAssumption = { id: string; text: string; falsifier: string; kind: string; status: string; checks: DossierCheck[] };
export type DossierView = { id: string; text: string; quote: string; status: string; created_at: string; ended_at: string | null; assumptions: DossierAssumption[] };
export type DossierFiling = { form: string; accession_number: string; filed_at: string; source_url: string | null; title: string };
export type DossierNote = { id: string; conversation_id: string; turn_id: string; bot_id: string | null; question: string; answer: string; at: string };
/** 研究档案: everything saved about one company, newest first.  Owner only: a guest gets 403. */
export type Dossier = {
  symbol: string; name: string; as_of: string; held: boolean; watched: boolean;
  views: DossierView[]; filings: DossierFiling[]; notes: DossierNote[]; unavailable: string[];
};

const FORBIDDEN = "登录个人聊天后才能查看研究档案。";

export async function getDossier(symbol: string, signal?: AbortSignal): Promise<Dossier> {
  const response = await fetch(agentPath(`dossiers/${encodeURIComponent(symbol)}`), { signal, cache: "no-store", headers: ownerHeaders() });
  if (!response.ok) throw new ApiError(response.status === 403 ? FORBIDDEN : "研究档案暂时无法读取。", response.status);
  const data = await response.json().catch(() => null) as Partial<Dossier> | null;
  if (!data || typeof data !== "object") throw new ApiError("研究档案暂时无法读取。", response.status);
  const rows = <T,>(value: unknown) => (Array.isArray(value) ? value : []) as T[];
  return {
    symbol: typeof data.symbol === "string" ? data.symbol : symbol, name: typeof data.name === "string" ? data.name : "", as_of: typeof data.as_of === "string" ? data.as_of : "",
    held: data.held === true, watched: data.watched === true,
    views: rows<DossierView>(data.views), filings: rows<DossierFiling>(data.filings), notes: rows<DossierNote>(data.notes), unavailable: rows<string>(data.unavailable),
  };
}

/** Unpin one answer from the company's dossier (the owner's own click).  The chat it came from stays. */
export async function unpinDossierNote(symbol: string, id: string, signal?: AbortSignal): Promise<void> {
  const response = await fetch(agentPath(`dossiers/${encodeURIComponent(symbol)}/notes/${encodeURIComponent(id)}`), { method: "DELETE", signal, cache: "no-store", headers: ownerHeaders() });
  if (!response.ok && response.status !== 404) throw new ApiError("取消固定失败，请重试。", response.status);
}
