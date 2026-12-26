import { useState } from "react";
import { Link } from "react-router";
import { ArrowUpRight } from "lucide-react";
import type { Bot } from "../../api/bots";
import type { Today, TodayCompany, TodayHighlight, TodayRecent } from "../../api/today";
import { formatDateTime, useLocale, type Locale } from "../../i18n";
import { paths } from "../../routes.mjs";
import { useTurnLink } from "../chat/use-turn-link";
import { COMPANY_PREVIEW, KIND_LABEL, agoParts, companyName, companyQuote, companyStatus, countTiles, highlightLink, isPlainClick, recentHit, recentLink, shortDay, visibleCompanies, type BriefingStatus } from "./today-model.mjs";

const focus = "outline-none focus-visible:ring-2 focus-visible:ring-ring";
const sectionTitle = "text-caption font-medium tracking-wide text-muted-foreground";

/** "5 分钟前" / "昨天" in the interface language; 刚刚 under a minute; empty when the time does not parse. */
function useAgo(now: number) {
  const { t, locale } = useLocale();
  return (iso: string) => {
    if (!iso) return "";
    const parts = agoParts(iso, now);
    if (!parts) return Number.isFinite(Date.parse(iso)) ? t("刚刚") : "";
    return new Intl.RelativeTimeFormat(locale, { numeric: "auto" }).format(parts.value, parts.unit);
  };
}
const absolute = (iso: string, locale: Locale) => (iso ? formatDateTime(iso, locale) : undefined);

/** The four numbers: each opens the page that holds the thing counted.  A count the server could not read shows 「—」. */
export function Overview({ today }: { today: Today }) {
  const { t } = useLocale();
  return <section aria-label={t("概览")} className="grid grid-cols-2 gap-3 lg:grid-cols-4">
    {countTiles(today.counts, today.unavailable).map(tile => {
      const waiting = tile.id === "pending" && (tile.value ?? 0) > 0;
      return <Link key={tile.id} to={tile.to} className={`group rounded-lg border border-line bg-surface px-4 py-3 hover:bg-accent ${focus}`}>
        <span className="block text-caption text-muted-foreground">{t(tile.label)}</span>
        <span className={`mt-1 block text-title-m tabular-nums ${waiting ? "text-brand" : "text-ink"}`}>
          {tile.value === null ? <><span aria-hidden="true">—</span><span className="sr-only">{t("暂时读不到")}</span></> : tile.value}
        </span>
      </Link>;
    })}
  </section>;
}

/** When what is shown was read, and, once it may be out of date (an old answer, or a refresh that failed), a way to read it again. */
export function Freshness({ status, onRetry }: { status: BriefingStatus; onRetry: () => void }) {
  const { t, locale } = useLocale();
  if (!status.asOf) return null;
  return <p aria-live="polite" className="mt-1 flex flex-wrap items-center gap-x-3 text-caption text-muted-foreground">
    <span>{t("更新于")} <time dateTime={status.asOf}>{formatDateTime(status.asOf, locale)}</time></span>
    {status.refreshing ? <span>{t("正在刷新…")}</span> : status.stale && <>
      <span>{t("内容可能已过期")}</span>
      <button type="button" onClick={onRetry} className={`inline-flex min-h-11 items-center rounded-sm text-brand hover:underline sm:min-h-0 ${focus}`}>{t("刷新")}</button>
    </>}
  </p>;
}

function HighlightRow({ row, ago }: { row: TodayHighlight; ago: (iso: string) => string }) {
  const { t, locale } = useLocale();
  const link = highlightLink(row);
  const waiting = row.kind === "confirm";
  return <li className={`grid grid-cols-[3.25rem_minmax(0,1fr)] gap-x-3 border-t border-line py-4 first:border-t-0 sm:grid-cols-[4.5rem_minmax(0,1fr)] ${waiting ? "border-l-2 border-l-brand pl-3 first:border-t-0" : ""}`}>
    <time dateTime={row.at || undefined} title={absolute(row.at, locale)} className="pt-0.5 text-caption text-muted-foreground tabular-nums">{ago(row.at)}</time>
    <div className="min-w-0">
      <p className="flex flex-wrap items-baseline gap-x-2 text-caption">
        <span className={waiting ? "font-medium text-brand" : "text-muted-foreground"}>{t(KIND_LABEL[row.kind])}</span>
        {row.symbol && <Link to={paths.dossier(row.symbol)} className={`rounded-sm font-medium text-ink-2 tabular-nums hover:underline ${focus}`}>{row.symbol}</Link>}
      </p>
      <h3 className="mt-0.5 text-body font-medium text-ink [overflow-wrap:anywhere]">
        <Link to={link.to} className={`rounded-sm hover:underline ${focus}`}>{row.title}</Link>
      </h3>
      {row.detail && <p className="mt-1 line-clamp-3 text-small text-muted-foreground [overflow-wrap:anywhere]">{row.detail}</p>}
      <p className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-small">
        <Link to={link.to} className={`rounded-sm text-brand hover:underline ${focus}`}>{t(link.label)}</Link>
        {row.source_url && <a href={row.source_url} target="_blank" rel="noopener noreferrer" className={`inline-flex items-center gap-0.5 rounded-sm text-muted-foreground hover:text-ink hover:underline ${focus}`}>
          {t("原文")}<ArrowUpRight aria-hidden="true" className="size-3.5" /><span className="sr-only">{t("在新窗口打开")}</span>
        </a>}
      </p>
    </div>
  </li>;
}

/** The signals of the last days, most useful first (the server ranks them).  Each row leads to where it is reviewed.  No signal draws nothing: the greeting already says so. */
export function Highlights({ rows, now }: { rows: TodayHighlight[]; now: number }) {
  const { t } = useLocale();
  const ago = useAgo(now);
  if (!rows.length) return null;
  return <section aria-labelledby="today-highlights">
    <h2 id="today-highlights" className={sectionTitle}>{t("值得看")}</h2>
    <ul className="mt-2">{rows.map(row => <HighlightRow key={row.id} row={row} ago={ago} />)}</ul>
  </section>;
}

function CompanyRow({ company }: { company: TodayCompany }) {
  const { t, locale } = useLocale();
  const name = companyName(company);
  const quote = companyQuote(company, locale);
  return <li>
    <Link to={paths.dossier(company.symbol)} className={`grid min-h-11 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 rounded-md px-2 py-1.5 hover:bg-accent ${focus}`}>
      <span className="min-w-0">
        <span className="flex items-baseline gap-2">
          <span className="text-body font-medium text-ink tabular-nums">{company.symbol}</span>
          {name && <span className="min-w-0 truncate text-small text-muted-foreground">{name}</span>}
          <span className="shrink-0 text-caption text-muted-foreground">{t(companyStatus(company))}</span>
        </span>
        {company.view && <span className="mt-0.5 line-clamp-1 text-caption text-ink-2">{company.view}</span>}
      </span>
      {quote && <span className="flex flex-col items-end text-right tabular-nums">
        <span className="text-small text-ink-2">{quote.close}</span>
        <time dateTime={quote.date} className="text-caption text-muted-foreground">{t("收盘")} {quote.label}</time>
      </span>}
    </Link>
  </li>;
}

/** Shortcuts to the company dossiers: held first, then the research queue, then the rest.  The first few are shown; all of them open on request. */
export function Companies({ companies }: { companies: TodayCompany[] }) {
  const { t } = useLocale();
  const [expanded, setExpanded] = useState(false);
  if (!companies.length) return null;
  const shown = visibleCompanies(companies, expanded);
  return <section aria-labelledby="today-companies">
    <h2 id="today-companies" className={sectionTitle}>{t("我的公司")}</h2>
    <ul className="mt-2 -mx-2 flex flex-col">{shown.map(company => <CompanyRow key={company.symbol} company={company} />)}</ul>
    {companies.length > COMPANY_PREVIEW && <button type="button" aria-expanded={expanded} onClick={() => setExpanded(open => !open)} className={`mt-1 inline-flex min-h-11 items-center rounded-sm text-small text-brand hover:underline sm:min-h-0 ${focus}`}>
      {expanded ? t("收起") : `${t("展开全部")} ${companies.length}`}
    </button>}
  </section>;
}

/** The next expected earnings days from the stored calendar: estimates, in US Eastern dates. */
export function Earnings({ rows }: { rows: { symbol: string; held: boolean; date: string }[] }) {
  const { t, locale } = useLocale();
  if (!rows.length) return null;
  return <section aria-labelledby="today-earnings">
    <h2 id="today-earnings" className={sectionTitle}>{t("财报日历")}</h2>
    <ul className="mt-2 -mx-2 flex flex-col">
      {rows.map(row => <li key={row.symbol}>
        <Link to={paths.dossier(row.symbol)} className={`flex min-h-11 items-baseline justify-between gap-3 rounded-md px-2 py-1.5 hover:bg-accent ${focus}`}>
          <span className="text-body font-medium text-ink tabular-nums">{row.symbol}</span>
          <time dateTime={row.date} className="text-small text-muted-foreground tabular-nums">{t("预计")} {shortDay(row.date, locale)}（{t("美东")}）</time>
        </Link>
      </li>)}
    </ul>
  </section>;
}

/** With no view saved yet: begin on one company's dossier. */
export function QuickStart({ start }: { start: { symbol: string; to: string } }) {
  const { t } = useLocale();
  return <section aria-labelledby="today-start" className="rounded-lg border border-line bg-surface px-4 py-3">
    <h2 id="today-start" className={sectionTitle}>{t("快速开始")}</h2>
    <p className="mt-1 text-small text-ink-2">{t("还没有观点。打开一家公司的档案，写下你的看法并开始跟踪。")}</p>
    <Link to={start.to} className={`mt-2 inline-flex min-h-11 items-center gap-1 rounded-sm text-small font-medium text-brand hover:underline sm:min-h-0 ${focus}`}>
      <span className="tabular-nums">{start.symbol}</span>{t("看档案")}
    </Link>
  </section>;
}

/** The last questions asked: each one opens its exact turn in the conversation (older pages are loaded to reach it).  A modified click or a middle click keeps the link's own address. */
export function Recent({ rows, bots, now }: { rows: TodayRecent[]; bots: Pick<Bot, "id" | "is_default">[]; now: number }) {
  const { t, locale } = useLocale();
  const ago = useAgo(now);
  const openTurn = useTurnLink();
  if (!rows.length) return null;
  return <section aria-labelledby="today-recent">
    <h2 id="today-recent" className={sectionTitle}>{t("接着问")}</h2>
    <ul className="mt-2 -mx-2 flex flex-col">
      {rows.map(row => <li key={row.turn_id}>
        <Link to={recentLink(row, bots)} onClick={event => { if (!isPlainClick(event)) return; event.preventDefault(); openTurn(recentHit(row)); }} className={`block min-h-11 rounded-md px-2 py-1.5 hover:bg-accent ${focus}`}>
          <span className="line-clamp-2 text-body text-ink [overflow-wrap:anywhere]">{row.question}</span>
          <span className="mt-0.5 flex gap-2 text-caption text-muted-foreground">
            {row.bot_name && <span className="min-w-0 truncate">{row.bot_name}</span>}
            <time dateTime={row.at || undefined} title={absolute(row.at, locale)} className="shrink-0">{ago(row.at)}</time>
          </span>
        </Link>
      </li>)}
    </ul>
  </section>;
}
