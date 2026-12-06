import { Suspense, lazy, useMemo, useState } from "react";
import { Link } from "react-router";
import { ArrowRight, ExternalLink } from "lucide-react";
import { EmptyState } from "@/components/state/EmptyState";
import { ErrorBar } from "@/components/state/ErrorBar";
import { SkeletonCard } from "@/components/state/Skeleton";
import { StatefulButton } from "@/components/state/StatefulButton";
import { notify } from "@/components/state/notify";
import { StatTile, Change } from "@/components/StatTile";
import { cn } from "@/lib/utils";
import { readMonitorStatus } from "./monitor/read-monitor";
import { getMaterialLibrary } from "../../api/material-library";
import { getFilingInventory, initializeMarketData } from "../../api/market-data";
import { getV2PricesAll } from "../../api/prices";
import type { PriceHistory } from "../../types";
import { companyIsEmpty } from "../../company-page.mjs";
import { monitorChip, signedChange, usableCandles } from "../../data-display.mjs";
import { formatDate, getLocalePreference, useLocale } from "../../i18n";
import { paths } from "../../routes.mjs";
import { actionMessage } from "./support";
import { OwnerViewCard } from "./OwnerViewCard";
import { useRead, type Read } from "./use-read";

const day = (value: string | null | undefined) => {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? value.slice(0, 10) : formatDate(date, getLocalePreference(), "UTC");
};

/** The empty market card: no candles saved.  The way to get them (一年行情 from the data supplier) is here, not at the foot of the page. */
function InitPrices({ symbol, onDone, compact = false }: { symbol: string; onDone: () => void; compact?: boolean }) {
  const { t } = useLocale();
  const run = async () => {
    const result = await initializeMarketData(symbol);
    if (!result.inserted_count) notify.info(t("初始化完成，但供应商没有返回可保存的行情。"));
    onDone();
  };
  return <StatefulButton type="button" variant={compact ? "outline" : "default"} data-testid="init-prices" onClick={run}
    onError={error => notify.error(actionMessage(error, "行情初始化失败，请登录个人账户后重试。"))}>{t("初始化一年行情")}</StatefulButton>;
}

// The chart and its library are a chunk of their own.
const PriceChart = lazy(() => import("./PriceChart").then(m => ({ default: m.PriceChart })));

/**
 * The market card (fact material): the chart and the readout of the session the pointer is on.  It draws at once from the page's own read (the last 250
 * sessions) and reads everything saved behind it; when that arrives the chart can be scrolled back through it.  If that read fails the chart keeps the 250.
 */
function MarketCard({ symbol, prices, reloadPrices }: { symbol: string; prices: Read<{ price_history: PriceHistory }>; reloadPrices: () => void }) {
  const { t, locale } = useLocale();
  const history = prices.kind === "ready" ? prices.value.price_history : null;
  const [full] = useRead(`prices-all:${symbol}`, signal => getV2PricesAll(symbol, signal), prices.kind === "ready");
  const older = full.kind === "ready" ? full.value.price_history.candles : null;
  const candles = useMemo(() => { const all = usableCandles(older, 10000); return all.length ? all : usableCandles(history?.candles, 10000); }, [history, older]);
  const [active, setActive] = useState<string | null>(null);
  const shown = candles.find(candle => candle.trading_date === active) ?? candles.at(-1) ?? null;
  const shownChange = shown ? signedChange(shown.close - shown.open, { digits: 2 }) : null;
  return <section data-testid="company-market" aria-label={t("行情")} className="material-fact flex min-w-0 flex-col gap-2 p-4">
    <div className="flex flex-wrap items-baseline gap-x-3">
      <h2 className="text-title-s text-ink">{t("行情")}</h2>
      {history?.latest_trading_date && <p className="font-mono text-caption text-muted-foreground">{t("行情截至")} {history.latest_trading_date}</p>}
    </div>
    {prices.kind === "loading" && <SkeletonCard className="border-0 bg-transparent p-0" />}
    {prices.kind === "error" && <ErrorBar message={actionMessage(prices.error, "行情暂不可用。")} onRetry={reloadPrices} />}
    {prices.kind === "ready" && (candles.length === 0
      ? <EmptyState title={t("本地没有可展示的行情")} description={t("初始化会从数据供应商取回约一年的日线并保存到本地。")} className="py-6"><InitPrices symbol={symbol} onDone={reloadPrices} /></EmptyState>
      : <>
        <Suspense fallback={<SkeletonCard className="h-[360px] border-0 bg-transparent p-0 max-sm:h-[300px]" />}><PriceChart candles={candles} symbol={symbol} onInspect={setActive} /></Suspense>
        <p data-testid="candle-readout" aria-live="polite" className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 font-mono text-caption tabular-nums text-muted-foreground">
          <span className="text-ink">{shown!.trading_date}</span>
          <span>{t("开盘")} {shown!.open.toFixed(2)}</span><span>{t("最高")} {shown!.high.toFixed(2)}</span><span>{t("最低")} {shown!.low.toFixed(2)}</span><span>{t("收盘")} {shown!.close.toFixed(2)}</span><span>{t("成交量")} {new Intl.NumberFormat(locale, { notation: "compact", maximumFractionDigits: 2 }).format(shown!.volume)}</span>
          {shownChange && <Change direction={shownChange.direction} text={shownChange.text} />}
        </p>
      </>)}
  </section>;
}

/** A list in the fact material: a title, its rows, and a way on. */
function FactList({ title, label, children, more }: { title: string; label: string; children: React.ReactNode; more?: React.ReactNode }) {
  return <section aria-label={label} className="material-fact flex min-w-0 flex-col gap-2 p-4">
    <h2 className="text-title-s text-ink">{title}</h2>
    {children}
    {more && <div className="mt-auto pt-1 text-small">{more}</div>}
  </section>;
}
const rowLink = "inline-flex items-center gap-1 rounded-sm text-brand underline-offset-2 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring";

/**
 * The overview tab (design 4.5): three key numbers, the market card, the latest materials and the official filings (fact material).  The forecast count, the
 * latest forecast card and the forecast's marks on the chart went with the retired forecast pages (owner, 2026-12-06); nothing here reads a forecast.  Each block reads and fails on its own; a company with nothing at all gets one empty state with the way to start (the prices).
 */
export function CompanyOverview({ symbol, prices, reloadPrices }: { symbol: string; prices: Read<{ price_history: PriceHistory }>; reloadPrices: () => void }) {
  const { t, locale } = useLocale();
  const [materials, retryMaterials] = useRead(`materials:${symbol}`, signal => getMaterialLibrary(symbol, { order: "recent", limit: 5, signal }));
  const [filings, retryFilings] = useRead(`filings:${symbol}`, signal => getFilingInventory(symbol, signal));
  const [monitor] = useRead("monitor", signal => readMonitorStatus(signal));

  const chip = monitor.kind === "ready" ? monitorChip(monitor.value.health) : null;

  const empty = companyIsEmpty({
    prices: prices.kind === "ready" ? usableCandles(prices.value.price_history.candles).length : null,
    forecasts: 0,
    materials: materials.kind === "ready" ? materials.value.total : null,
    filings: filings.kind === "ready" ? filings.value.filings.length : null,
  });
  if (empty) {
    return <div data-testid="company-empty" className="flex flex-col gap-4"><OwnerViewCard symbol={symbol} /><EmptyState title={locale === "en-US" ? `No data for ${symbol} yet` : `还没有 ${symbol} 的任何数据`} description={t("没有行情、材料和官方申报。可以先初始化一年行情，再去材料库扫描 SEC。")} className="rounded-md border border-line bg-surface">
      <InitPrices symbol={symbol} onDone={reloadPrices} />
    </EmptyState></div>;
  }
  const dash = (value: number | null | undefined) => value ?? "—";
  const latestFilings = filings.kind === "ready" ? [...filings.value.filings].sort((a, b) => b.filed_at.localeCompare(a.filed_at)).slice(0, 5) : [];
  const lastSuccess = monitor.kind === "ready" ? monitor.value.last_success?.completed_at : null;
  return <div data-testid="company-overview" className="flex flex-col gap-4">
    <OwnerViewCard symbol={symbol} />
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-3" aria-label={t("当前研究状态")}>
      <StatTile label={t("材料总数")} value={dash(materials.kind === "ready" ? materials.value.total : null)} footnote={t("已保存官方和上传材料")} />
      <StatTile label={t("SEC 官方材料")} value={dash(filings.kind === "ready" ? filings.value.filings.length : null)} footnote={filings.kind === "error" ? t("官方资料目录暂不可用") : t("当前股票已保存的官方文件")} />
      <StatTile label={t("监控状态")} value={monitor.kind === "loading" ? t("正在读取") : chip ? t(chip.phrase) : t("暂不可用")}
        footnote={monitor.kind === "error" ? t("无法读取监控状态") : lastSuccess ? `${t("最近成功")} ${day(lastSuccess)}` : monitor.kind === "ready" ? t("尚无成功运行记录") : t("正在读取监控记录")} />
    </div>
    <div className="flex flex-col gap-4">
      <MarketCard symbol={symbol} prices={prices} reloadPrices={reloadPrices} />
      <div className="grid gap-4 md:grid-cols-2">
        <FactList title={t("最近材料")} label={t("最近材料")} more={<Link className={rowLink} to={paths.company(symbol, "materials")}>{t("全部材料")}<ArrowRight aria-hidden="true" className="size-3.5" /></Link>}>
          {materials.kind === "loading" && <SkeletonCard className="border-0 bg-transparent p-0" />}
          {materials.kind === "error" && <ErrorBar message={t("暂时读不到，稍后再试。")} onRetry={retryMaterials} />}
          {materials.kind === "ready" && (materials.value.items.length
            ? <ul className="m-0 flex list-none flex-col gap-1.5 p-0 text-small">{materials.value.items.map(item => <li key={`${item.source_type}:${item.source_id}`} className="flex items-baseline justify-between gap-3">
              <Link className={cn(rowLink, "min-w-0 [overflow-wrap:anywhere]")} to={paths.materials({ symbol, focus: item.source_id, type: item.source_type })}>{item.title}</Link>
              <span className="shrink-0 font-mono text-caption text-muted-foreground">{day(item.published_at)}</span></li>)}</ul>
            : <p className="m-0 text-small text-muted-foreground">{t("暂无")}</p>)}
        </FactList>
        <FactList title={t("官方申报")} label={t("官方申报")} more={<Link className={rowLink} to={paths.company(symbol, "materials")}>{t("去材料库扫描新申报")}<ArrowRight aria-hidden="true" className="size-3.5" /></Link>}>
          {filings.kind === "loading" && <SkeletonCard className="border-0 bg-transparent p-0" />}
          {filings.kind === "error" && <ErrorBar message={actionMessage(filings.error, "暂时无法读取官方申报清单。")} onRetry={retryFilings} />}
          {filings.kind === "ready" && (latestFilings.length
            ? <ul className="m-0 flex list-none flex-col gap-1.5 p-0 text-small">{latestFilings.map(filing => <li key={filing.accession_number} className="flex items-baseline justify-between gap-3">
              <a className={rowLink} href={filing.source_url} target="_blank" rel="noopener noreferrer">{filing.form}<ExternalLink aria-hidden="true" className="size-3.5" /></a>
              <span className="shrink-0 font-mono text-caption text-muted-foreground">{day(filing.filed_at)}</span></li>)}</ul>
            : <p className="m-0 text-small text-muted-foreground">{t("暂无")}</p>)}
        </FactList>
      </div>
    </div>
  </div>;
}
