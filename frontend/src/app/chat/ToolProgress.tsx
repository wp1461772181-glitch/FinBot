import { LoaderCircle } from "lucide-react";
import type { LiveMessage } from "./live-message";
import { useLocale } from "../../i18n";
import { formatSeconds } from "../../turn-flow.mjs";
import { toolProgressRows, toolProgressText } from "../../tool-progress.mjs";
import { useNow } from "./TurnSteps";

/** Compact live row of the lookups still running in this turn: each with what the server last said (running, read done, failed) and its seconds. */
export function ToolProgress({ m }: { m: LiveMessage }) {
  const { t } = useLocale();
  const active = (m.tool_trace ?? []).some(item => item.status === "running");
  const now = useNow(active);
  const rows = active ? toolProgressRows(m.tool_trace, m.tool_progress, now) : [];
  if (rows.length === 0) return null;
  return <ul data-testid="tool-progress" aria-label={t("正在查询研究数据…")} className="m-0 flex list-none flex-wrap gap-1.5 p-0">
    {rows.map(row => <li key={row.id} data-testid="tool-progress-row" data-state={row.state}
      className="inline-flex min-w-0 max-w-full items-center gap-1 rounded-full border border-line bg-surface px-2 py-0.5 text-caption tabular-nums text-ink-2">
      {row.state === "running" && <LoaderCircle aria-hidden="true" className="size-3 shrink-0 text-muted-foreground motion-safe:animate-spin" />}
      <span className="truncate">{toolProgressText(row, row.elapsedMs === null ? "" : formatSeconds(row.elapsedMs), t)}</span>
    </li>)}
  </ul>;
}
