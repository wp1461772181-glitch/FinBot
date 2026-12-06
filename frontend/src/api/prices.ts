import type { PriceHistory, V2Workspace } from "../types";
import { requestJson } from "./base";

export async function getV2Workspace(symbol: string, signal?: AbortSignal): Promise<V2Workspace> {
  return requestJson<V2Workspace>(`/api/v2/stocks/${encodeURIComponent(symbol)}/workspace`, { signal });
}

/** Everything saved for the stock (about ten years of sessions for the main ones), for the chart that scrolls back. */
export async function getV2PricesAll(symbol: string, signal?: AbortSignal): Promise<{ symbol: string; price_history: PriceHistory }> {
  return requestJson<{ symbol: string; price_history: PriceHistory }>(`/api/v2/stocks/${encodeURIComponent(symbol)}/prices?span=all`, { signal });
}

export async function getV2Prices(symbol: string, signal?: AbortSignal): Promise<{ symbol: string; price_history: PriceHistory }> {
  return requestJson<{ symbol: string; price_history: PriceHistory }>(`/api/v2/stocks/${encodeURIComponent(symbol)}/prices`, { signal });
}

