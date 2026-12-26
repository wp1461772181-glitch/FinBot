import { type CatalogModel, botJson } from "./bots";

export type CatalogEntryInput = { name?: string; display_name?: string; provider?: string; model?: string; base_url?: string | null; api_key?: string; key_env?: string; is_default?: boolean;
  /** USD per million tokens; null clears a price, a missing key leaves it. */
  price_input?: number | null; price_output?: number | null; price_cache_read?: number | null; price_cache_write?: number | null };
export async function addCatalogModel(value:CatalogEntryInput):Promise<CatalogModel>{ return (await botJson<{model:CatalogModel}>("model-catalog",{method:"POST",body:value},"保存失败。")).model; }
export async function updateCatalogModel(name:string,value:CatalogEntryInput):Promise<CatalogModel>{ return (await botJson<{model:CatalogModel}>(`model-catalog/${encodeURIComponent(name)}`,{method:"PATCH",body:value},"保存失败。")).model; }
export async function deleteCatalogModel(name:string):Promise<void>{ await botJson(`model-catalog/${encodeURIComponent(name)}`,{method:"DELETE"},"删除失败。"); }
/** 测试并保存 / 服务商可用模型 of the catalog form: the typed key, an environment variable, or (``name``, same
 *  provider and endpoint) the entry's stored key.  Nothing is saved; nothing returned carries a key. */
export type CatalogProbe = { name?: string; provider: string; model?: string; base_url?: string | null; api_key?: string; key_env?: string };
export async function testCatalogModel(value:CatalogProbe,signal?:AbortSignal):Promise<void>{ await botJson("model-catalog/test",{method:"POST",body:value,signal},"连接失败，请检查服务、Model ID 和 key。"); }
export async function discoverCatalogModels(value:CatalogProbe,signal?:AbortSignal):Promise<{status:string;ordering:string;truncated?:boolean;models:Array<{id:string;name:string}>}>{ return await botJson("model-catalog/models",{method:"POST",body:value,signal},"暂时无法获取服务商模型列表。"); }
/** 兼容性测试 (the owner presses it; it costs real tokens): one status per stage, short codes only.  Nothing is saved, and nothing returned
 *  carries a key, a prompt or what the model wrote.  `tier` is the reasoning tier tried, `sent` what the provider was actually sent for it. */
export type CompatibilityStage = { id: "connection" | "reasoning" | "tool_call" | "round_trip" | "streaming" | "image";
  status: "ok" | "failed" | "skipped" | "unsupported" | "buffered"; code: string | null; ms: number | null; tier?: string | null; sent?: string | null; pieces?: number };
export type CompatibilityResult = { ok: boolean; model: string; stages: CompatibilityStage[] };
export type CompatibilityProbe = CatalogProbe & { reasoning_effort?: string; image?: boolean };
export async function testCatalogCompatibility(value:CompatibilityProbe,signal?:AbortSignal):Promise<CompatibilityResult>{ return await botJson("model-catalog/compatibility",{method:"POST",body:value,signal},"兼容性测试没有完成，请重试。"); }
export type ModelRoles = { roles: Record<string, string | null> };
export async function getModelRoles(signal?:AbortSignal):Promise<ModelRoles>{ return await botJson("model-roles",{signal},"模型目录暂时无法读取。"); }
export async function setModelRole(role:string,model:string|null):Promise<void>{ await botJson(`model-roles/${encodeURIComponent(role)}`,{method:"PUT",body:{model}},"保存失败。"); }
export async function setDefaultCatalogModel(name:string):Promise<CatalogModel>{ return (await botJson<{model:CatalogModel}>("model-catalog/default",{method:"PUT",body:{name}},"保存失败。")).model; }
/** 其他调用的价格 (11-29): a model called outside any catalog entry (the connection test before saving one, the knowledge index's embedding) and the
 *  price he gave it, USD per million tokens (null: none).  A price counts from when it is saved. */
export type SidePrice = { model: string; purposes: string[]; calls: number; price_input: number | null; price_output: number | null };
export async function listSidePrices(signal?:AbortSignal):Promise<{items:SidePrice[]}>{ return await botJson("model-catalog/side-prices",{signal},"其他调用的价格暂时无法读取。"); }
export async function saveSidePrice(value:{model:string;price_input:number|null;price_output:number|null}):Promise<SidePrice>{ return await botJson("model-catalog/side-prices",{method:"PUT",body:value},"保存失败。"); }
