import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { useLocale } from "../../i18n";
import { paths } from "../../routes.mjs";
import { getSystemHealth, type CapabilityView, type HealthArea, type SystemHealth } from "../../api/system-health";
import { SettingsCard } from "../settings/SettingsCard";
import { AREA_LABELS, CAPABILITY_SECTION, STATE_LABELS, actionFor, capabilityViews, codeText, usesModelSettings } from "./health-model.mjs";

const TONE: Record<string, string> = { failing: "text-danger", degraded: "text-action", stale: "text-action", recovered: "text-success", ok: "text-success" };
const when = (value: string | null) => (value ? new Date(value).toLocaleString() : "");

function AreaRow({ area }: { area: HealthArea }) {
  const { t } = useLocale();
  const action = actionFor(area);
  const code = codeText(area.last_code);
  const fault = area.state === "failing" || area.state === "degraded";
  return <li data-testid={`health-${area.id}`} data-state={area.state} className="flex flex-col gap-1 py-3 first:pt-0 last:pb-0">
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <span className="text-small font-medium text-ink">{t(AREA_LABELS[area.id] ?? area.id)}</span>
      <span data-testid={`health-${area.id}-state`} className={cn("text-small", TONE[area.state] ?? "text-ink-2")}>{t(STATE_LABELS[area.state] ?? STATE_LABELS.unknown)}</span>
      {area.state === "failing" && <span className="text-small text-ink-2">{t("已连续失败")} {area.streak} {t("次")}</span>}
    </div>
    <p className="text-small text-ink-2">
      {area.last_ok_at ? `${t("最近成功")}：${when(area.last_ok_at)}` : t("没有成功记录")}
      {area.last_failure_at && ` · ${t("最近失败")}：${when(area.last_failure_at)}${code ? `（${t(code)}）` : ""}`}
    </p>
    {area.id === "release_figures" && area.pending != null && <p className="text-small text-ink-2">{t("等待提取的财报")}：{area.pending}</p>}
    {area.id === "release_figures" && area.waiting_seconds ? <p className="text-small text-ink-2">{t("模型冷却中，约")} {Math.ceil(area.waiting_seconds / 60)} {t("分钟后再试")}</p> : null}
    {action && <p className="text-small text-ink-2">{t(action)}{fault && usesModelSettings(area.id) && <> <Link to={paths.settings("models")} data-testid={`health-${area.id}-models`} className="text-brand underline">{t("打开模型设置")}</Link></>}</p>}
  </li>;
}

/** One capability: its state, the figures that back it, and what to do.  "未启用" and "尚无数据" are never shown as normal. */
function CapabilityRow({ view }: { view: CapabilityView }) {
  const { t } = useLocale();
  return <li data-testid={`capability-${view.id}`} data-state={view.state} className="flex flex-col gap-1 py-3 first:pt-0 last:pb-0">
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <span className="text-small font-medium text-ink">{t(view.label)}</span>
      <span data-testid={`capability-${view.id}-state`} className={cn("text-small", TONE[view.state] ?? "text-ink-2")}>{t(view.stateText)}</span>
    </div>
    {view.lines.length > 0 && <p className="text-small text-ink-2">
      {view.lines.map((line, index) => <span key={line.label}>{index > 0 && " · "}{t(line.label)}：{line.time ? when(String(line.value)) : line.value}{line.detail ? `（${t(line.detail)}）` : ""}</span>)}
    </p>}
    {view.action && <p className="text-small text-ink-2">{t(view.action)}{view.models && <> <Link to={paths.settings("models")} data-testid={`capability-${view.id}-models`} className="text-brand underline">{t("打开模型设置")}</Link></>}</p>}
  </li>;
}

/** 系统状态 (settings, data page; owner only): the passive health read of the model, earnings figures, market data and news.  Reading it calls nothing. */
export function SystemHealthCard() {
  const { t } = useLocale();
  const [health, setHealth] = useState<SystemHealth | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(true);
  const controller = useRef<AbortController | null>(null);
  const load = useCallback(async () => {
    controller.current?.abort();
    const mine = controller.current = new AbortController();
    setBusy(true);
    try { const next = await getSystemHealth(mine.signal); if (!mine.signal.aborted) { setHealth(next); setFailed(false); } }
    catch { if (!mine.signal.aborted) setFailed(true); }
    finally { if (!mine.signal.aborted) setBusy(false); }
  }, []);
  useEffect(() => { void load(); return () => controller.current?.abort(); }, [load]);
  const capabilities = capabilityViews(health);
  return <SettingsCard id="data-health" title={t("系统状态")} testid="health-card"
    description={t("只读取已有的运行记录，不会调用模型，也不会发送任何消息。")}
    actions={<Button type="button" variant="outline" data-testid="health-refresh" disabled={busy} className="max-sm:h-11" onClick={() => void load()}><RefreshCw aria-hidden="true" />{t("刷新")}</Button>}>
    <div role="status" aria-live="polite" data-testid="health-status" className="text-small text-ink-2">
      {busy && !health ? t("正在读取…") : failed ? t("系统状态暂时无法读取，请稍后刷新重试。") : health ? `${t("检查时间")}：${when(health.checked_at)}` : ""}
    </div>
    {health && <ul className="flex flex-col divide-y divide-line">{health.areas.map((area) => <AreaRow key={area.id} area={area} />)}</ul>}
    {capabilities.length > 0 && <>
      <h3 className="mt-4 text-small font-medium text-ink">{t(CAPABILITY_SECTION)}</h3>
      <ul data-testid="health-capabilities" className="flex flex-col divide-y divide-line">{capabilities.map((view) => <CapabilityRow key={view.id} view={view} />)}</ul>
    </>}
  </SettingsCard>;
}
