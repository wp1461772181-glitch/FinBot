import { useState } from "react";
import { Button } from "@/components/ui/button";
import { StatusBadge } from "@/components/StatusBadge";
import type { DossierFiling, DossierView } from "../../api/dossier";
import { colon, formatDate, useLocale } from "../../i18n";
import { statusPhrase } from "../../owner-views.mjs";
import { assumptionState, dayStamp, safeLink } from "./dossier-model.mjs";
import { Clamp, LINK, ViewBody } from "./DossierView";

/** The pick box that puts a judgment into the comparison. */
export function PickBox({ picked, label, onToggle }: { picked: boolean; label: string; onToggle: () => void }) {
  const { t } = useLocale();
  return <label className="inline-flex min-h-8 cursor-pointer items-center gap-1.5 text-caption text-ink-2 max-sm:min-h-11">
    <input type="checkbox" checked={picked} onChange={onToggle} aria-label={label} className="size-4 accent-[var(--brand)]" />{t("选来对比")}
  </label>;
}

/** Every earlier version of the view, newest first: when it was said, how it ended, its words, and how its assumptions stand now. */
export function HistoryList({ versions, filings, picks, onPick }: { versions: DossierView[]; filings: DossierFiling[]; picks: string[]; onPick: (key: string) => void }) {
  const { t, locale } = useLocale();
  const [open, setOpen] = useState<string | null>(null);
  if (versions.length === 0) return <p className="m-0 text-small text-muted-foreground">{t("还没有更早的版本。")}</p>;
  return <ol data-testid="dossier-history" className="m-0 flex list-none flex-col gap-3 p-0">
    {versions.map(v => {
      const phrase = statusPhrase(v.status) as string;
      const counts = (v.assumptions ?? []).map(a => (assumptionState(a) as { state: string }).state);
      const broken = counts.filter(s => s === "broken").length;
      return <li key={v.id} data-testid="dossier-history-item" className="flex min-w-0 flex-col gap-2 border-l-2 border-line pl-3">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span className="font-mono text-caption text-ink">{dayStamp(v.created_at) || t("日期不详")}</span>
          {phrase && <StatusBadge kind="neutral" className="h-5">{t(phrase)}</StatusBadge>}
          {v.ended_at && <span className="text-caption text-muted-foreground">{t("结束于")} {dayStamp(v.ended_at)}</span>}
          {counts.length > 0 && <span className="text-caption text-muted-foreground">{t("假设")}{colon(locale)}{counts.length}{broken > 0 ? `，${t("已被推翻")} ${broken}` : ""}</span>}
          <span className="ml-auto"><PickBox picked={picks.includes(`view:${v.id}`)} label={`${t("选来对比")} ${dayStamp(v.created_at)}`} onToggle={() => onPick(`view:${v.id}`)} /></span>
        </div>
        <Clamp text={v.text} />
        {(v.assumptions ?? []).length > 0 && <>
          <Button type="button" variant="ghost" size="sm" className="w-fit" aria-expanded={open === v.id} onClick={() => setOpen(open === v.id ? null : v.id)}>{open === v.id ? t("收起假设和检查") : t("查看假设和检查")}</Button>
          {open === v.id && <ViewBody view={{ ...v, text: "", quote: "" }} filings={filings} />}
        </>}
      </li>;
    })}
  </ol>;
}

/** The newest reports on file for the company, each with its link when the link passes the validation. */
export function FilingList({ filings }: { filings: DossierFiling[] }) {
  const { t, locale } = useLocale();
  if (filings.length === 0) return <p className="m-0 text-small text-muted-foreground">{t("还没有收录的报告。")}</p>;
  return <ul data-testid="dossier-filings" className="m-0 flex list-none flex-col gap-2 p-0">
    {filings.map(f => {
      const url = safeLink(f.source_url) as string | null;
      return <li key={f.accession_number} data-testid="dossier-filing" className="flex min-w-0 flex-col gap-0.5 border-b border-line pb-2 last:border-b-0 last:pb-0">
        <div className="flex flex-wrap items-baseline gap-x-2">
          <span className="font-mono text-small text-ink">{f.form}</span>
          <span className="text-caption text-muted-foreground">{t("提交日期")}{colon(locale)}{formatDate(f.filed_at, locale)}</span>
        </div>
        {f.title && <p className="m-0 text-caption text-ink-2 [overflow-wrap:anywhere]">{f.title}</p>}
        {url ? <a href={url} target="_blank" rel="noopener noreferrer" className={LINK}>{t("打开原始来源")}</a> : <span className="text-caption text-muted-foreground">{t("原始来源链接未记录")}</span>}
      </li>;
    })}
  </ul>;
}
