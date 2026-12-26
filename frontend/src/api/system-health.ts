import { ApiError, agentPath, ownerHeaders } from "./base";
import type { SystemHealth } from "../app/system-health/health-model.mjs";

export type { CapabilityView, HealthArea, HealthCapability, SystemHealth } from "../app/system-health/health-model.mjs";

/** The owner's passive health read (``app.system_health``): nothing is called or sent by reading it. */
export async function getSystemHealth(signal?: AbortSignal): Promise<SystemHealth> {
  const response = await fetch(agentPath("system-health"), { signal, cache: "no-store", headers: ownerHeaders() });
  if (!response.ok) throw new ApiError(response.status === 403 ? "登录个人聊天后才能查看系统状态。" : "系统状态暂时无法读取。", response.status);
  return await response.json() as SystemHealth;
}
