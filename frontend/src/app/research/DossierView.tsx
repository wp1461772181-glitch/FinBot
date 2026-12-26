import { useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { StatusBadge } from "@/components/StatusBadge";
import type { DossierAssumption, DossierCheck, DossierFiling, DossierView as View } from "../../api/dossier";
import { colon, formatDate, formatDateTime, useLocale } from "../../i18n";
import { assumptionState, checkEvidence, flagPhrase, sortChecks, statePhrase, stateKind, verdictOf } from "./dossier-model.mjs";

export const LINK = "text-small text-brand underline-offset-2 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring [overflow-wrap:anywhere]";

export function Section({ title, testId, children, note }: { title: string; testId: string; children: ReactNode; note?: ReactNode }) {
  return <section data-testid={testId} aria-label={title} className="flex min-w-0 flex-col gap-3 rounded-md border border-line bg-surface p-4">
    <div className="flex flex-wrap items-baseline justify-between gap-2"><h2 className="m-0 text-title-s text-ink">{title}</h2>{note}</div>
    {children}
  </section>;
}

/** Text that shows its first lines and opens to all of it; short text has no toggle. */
export function Clamp({ text, lines = 3, className = "" }: { text: string; lines?: number; className?: string }) {
  const { t } = useLocale();
  const [open, setOpen] = useState(false);
  const long = text.length > 140 || text.split("\n").length > lines;
  return <div className="flex min-w-0 flex-col items-start gap-1">
    <p style={open || !long ? undefined : { display: "-webkit-box", WebkitLineClamp: lines, WebkitBoxOrient: "vertical", overflow: "hidden" }} className={`m-0 whitespace-pre-wrap text-small text-ink [overflow-wrap:anywhere] ${className}`}>{text}</p>
    {long && <button type="button" aria-expanded={open} onClick={() => setOpen(v => !v)} className="rounded-sm text-caption text-brand outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">{open ? t("收起") : t("展开全文")}</button>}
  </div>;
}

/** One check: its verdict, when it was recorded, the reason, and the evidence it rests on (a link that passed the validation, the place in the document, the quote, the flags). */
export function CheckLine({ check, filings }: { check: DossierCheck; filings: DossierFiling[] }) {
  const { t, locale } = useLocale();
  const ev = checkEvidence(check, filings) as ReturnType<typeof checkEvidence>;
  const verdict = verdictOf(check.verdict);
  const dated = (label: string, value: string) => value ? <span>{t(label)}{colon(locale)}{formatDate(value, locale)}</span> : null;
  return <li data-testid="dossier-check" data-verdict={verdict} className="flex min-w-0 flex-col gap-1 border-l-2 border-line pl-3">
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
      <StatusBadge kind={stateKind(verdict)} className="h-5">{t(statePhrase(verdict))}</StatusBadge>
      <span className="text-caption text-muted-foreground">{t("记录于")} {formatDateTime(check.created_at, locale)}</span>
      {ev.flags.map(flag => <span key={flag} data-testid="dossier-flag" data-flag={flag} className="rounded-sm border border-line px-1.5 text-caption text-muted-foreground">{t(flagPhrase(flag))}</span>)}
    </div>
    {check.reason && <p className="m-0 text-small text-ink [overflow-wrap:anywhere]">{check.reason}</p>}
    <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-caption text-muted-foreground">
      {ev.form && <span className="font-mono">{ev.form}</span>}
      {dated("提交日期", ev.filed_at)}{dated("报告期末", ev.period_end)}
      {ev.location && <span>{t("位置")}{colon(locale)}{ev.location}</span>}
      {ev.url ? <a href={ev.url} target="_blank" rel="noopener noreferrer" data-testid="dossier-evidence-link" className={LINK}>{t("打开原始来源")}</a> : <span>{t("原始来源链接未记录")}</span>}
    </div>
    {ev.quote && <blockquote className="m-0 border-l-2 border-line pl-2 font-quote text-caption text-ink-2 [overflow-wrap:anywhere]">“{ev.quote}”</blockquote>}
  </li>;
}

/** One assumption: what was assumed, what would show it wrong, the state of its newest check (and the change from the one before), and every check on request. */
export function AssumptionCard({ assumption, filings }: { assumption: DossierAssumption; filings: DossierFiling[] }) {
  const { t, locale } = useLocale();
  const [all, setAll] = useState(false);
  const s = assumptionState(assumption) as ReturnType<typeof assumptionState>;
  const checks = sortChecks(assumption.checks) as DossierCheck[];
  return <li data-testid="dossier-assumption" data-state={s.state} className="flex min-w-0 flex-col gap-2 rounded-md border border-line bg-background p-3">
    <div className="flex flex-wrap items-center gap-2">
      <StatusBadge kind={stateKind(s.state)}>{t(statePhrase(s.state))}</StatusBadge>
      {s.changed && s.from && <span data-testid="dossier-changed" className="text-caption text-ink-2">{t("有变化")}{colon(locale)}{t(statePhrase(s.from))} → {t(statePhrase(s.state))}</span>}
      {s.count > 0 && <span className="text-caption text-muted-foreground">{t("检查次数")}{colon(locale)}{s.count}</span>}
    </div>
    <p className="m-0 text-small text-ink [overflow-wrap:anywhere]">{assumption.text}</p>
    {assumption.falsifier && <p className="m-0 text-caption text-muted-foreground [overflow-wrap:anywhere]">{t("什么情况说明它不成立")}{colon(locale)}{assumption.falsifier}</p>}
    {checks.length === 0 ? <p className="m-0 text-caption text-muted-foreground">{t("还没有检查记录。")}</p> : <>
      <ul className="m-0 flex list-none flex-col gap-3 p-0">{(all ? checks : checks.slice(0, 1)).map(c => <CheckLine key={c.id} check={c} filings={filings} />)}</ul>
      {checks.length > 1 && <button type="button" aria-expanded={all} onClick={() => setAll(v => !v)} className="w-fit rounded-sm text-caption text-brand outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">{all ? t("只看最新一次") : `${t("查看全部检查")} (${checks.length})`}</button>}
    </>}
  </li>;
}

/** A version of the view in the owner's words, with the assumptions it rests on.  `onAddAssumptions` (the current view only) offers to draft some when it has none. */
export function ViewBody({ view, filings, onAddAssumptions }: { view: View; filings: DossierFiling[]; onAddAssumptions?: () => void }) {
  const { t } = useLocale();
  return <div className="flex min-w-0 flex-col gap-3">
    {view.text && <p data-testid="dossier-view-text" className="m-0 whitespace-pre-wrap text-body text-ink [overflow-wrap:anywhere]">{view.text}</p>}
    {view.quote?.trim() && <blockquote className="m-0 border-l-2 border-line pl-3 font-quote text-small text-ink-2 [overflow-wrap:anywhere]">“{view.quote}”</blockquote>}
    {(view.assumptions ?? []).length === 0 && onAddAssumptions && <div data-testid="dossier-no-assumptions" className="flex flex-col items-start gap-2 rounded-md border border-line bg-background p-3">
      <p className="m-0 text-small text-ink-2">{t("这个看法还没有可检验的假设，需要先补上，才能自动检查。")}</p>
      <Button type="button" data-testid="dossier-add-assumptions" variant="outline" size="sm" onClick={onAddAssumptions}>{t("补充假设")}</Button>
    </div>}
    {(view.assumptions ?? []).length > 0 && <div className="flex flex-col gap-2"><h3 className="m-0 text-small font-medium text-ink">{t("它依赖的假设")}</h3>
      <ul className="m-0 flex list-none flex-col gap-2 p-0">{view.assumptions.map(a => <AssumptionCard key={a.id} assumption={a} filings={filings} />)}</ul></div>}
  </div>;
}
