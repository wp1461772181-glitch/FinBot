import { useEffect, useRef, useState } from "react";
import { CandlestickSeries, ColorType, CrosshairMode, HistogramSeries, createChart, type IChartApi, type ISeriesApi, type Time } from "lightweight-charts";
import { cn } from "@/lib/utils";
import { useLocale } from "../../i18n";
import type { PriceCandle } from "../../types";

/**
 * The price chart of the company page: daily candles with the volume under them, drawn by TradingView's Lightweight Charts (Apache 2.0; its mark on the chart is
 * the link its licence asks for, see THIRD_PARTY_NOTICES.md).  Drag or swipe sideways to move through the saved history, wheel or pinch to zoom; the buttons jump
 * to a span that ends at the newest session.  The chart is a canvas, so what the pointer is on is said outside it: `onInspect` gives the session's date (null
 * when the pointer leaves) and the card writes its open / high / low / close in words.  Colours are the page's tokens, read again when the theme or 红涨绿跌 changes.
 * A chunk of its own: the library is fetched when a company page is opened.
 */
const SPANS = [
  { id: "1m", label: "1 个月", months: 1 },
  { id: "3m", label: "3 个月", months: 3 },
  { id: "6m", label: "6 个月", months: 6 },
  { id: "1y", label: "1 年", months: 12 },
  { id: "3y", label: "3 年", months: 36 },
  { id: "all", label: "全部", months: 0 },
] as const;
type SpanId = typeof SPANS[number]["id"];

/** A CSS colour (a token, whatever notation it resolves to) as rgb numbers the canvas library can read. */
function rgb(node: HTMLElement, token: string): [number, number, number] {
  const probe = document.createElement("span");
  probe.style.color = `var(${token})`;
  node.appendChild(probe);
  const value = getComputedStyle(probe).color;
  probe.remove();
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 1;
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  if (!ctx) return [128, 128, 128];
  ctx.fillStyle = value;
  ctx.fillRect(0, 0, 1, 1);
  const [r, g, b] = ctx.getImageData(0, 0, 1, 1).data;
  return [r, g, b];
}
const css = ([r, g, b]: [number, number, number], alpha = 1) => alpha === 1 ? `rgb(${r}, ${g}, ${b})` : `rgba(${r}, ${g}, ${b}, ${alpha})`;

/** The date a chart time stands for, as YYYY-MM-DD (the library hands a day back as a string or as its parts). */
function dayOf(time: Time | undefined): string | null {
  if (time === undefined) return null;
  if (typeof time === "string") return time.slice(0, 10);
  if (typeof time === "number") return new Date(time * 1000).toISOString().slice(0, 10);
  return `${time.year}-${String(time.month).padStart(2, "0")}-${String(time.day).padStart(2, "0")}`;
}

/** The first session of a span of `months` that ends at the newest session. */
export function spanStart(dates: string[], months: number): string | null {
  const last = dates.at(-1);
  if (!last) return null;
  if (!months) return dates[0];
  const from = new Date(`${last}T00:00:00Z`);
  from.setUTCMonth(from.getUTCMonth() - months);
  const want = from.toISOString().slice(0, 10);
  return dates.find(date => date >= want) ?? dates[0];
}

const WHEEL_GAIN = 0.0025;      // a mouse notch (100 px) changes the span by about a quarter
const PINCH_GAIN = 0.01;        // a trackpad pinch arrives as small ctrl+wheel steps
const MIN_BARS = 10, RIGHT_GAP = 3;

/** One wheel event as pixels, whatever unit the browser reports it in, bounded so a flick is not a jump to the end. */
export function wheelAmount(event: { deltaY: number; deltaMode: number; ctrlKey: boolean }): number {
  const pixels = event.deltaY * (event.deltaMode === 1 ? 33 : event.deltaMode === 2 ? 400 : 1);
  return Math.max(-300, Math.min(300, pixels)) * (event.ctrlKey ? PINCH_GAIN : WHEEL_GAIN);
}

/**
 * The visible range after one wheel step: the span grows or shrinks by e^amount about the session under the pointer, between ten sessions
 * and everything saved.  Null when nothing would change.
 */
export function zoomStep(range: { from: number; to: number }, pointer: number | null, amount: number, bars: number): { from: number; to: number } | null {
  const width = range.to - range.from;
  if (!(width > 0) || !amount || bars < 2) return null;
  const wanted = Math.min(Math.max(width * Math.exp(amount), Math.min(MIN_BARS, bars)), bars + RIGHT_GAP);
  if (Math.abs(wanted - width) < 1e-6) return null;
  const anchor = Math.min(range.to, Math.max(range.from, pointer ?? range.to));
  const ratio = wanted / width;
  let from = anchor - (anchor - range.from) * ratio, to = anchor + (range.to - anchor) * ratio;
  // what would fall before the first session or past the gap after the last is given to the other side
  if (from < -0.5) { to += -0.5 - from; from = -0.5; }
  const end = bars - 1 + RIGHT_GAP;
  if (to > end) { from = Math.max(-0.5, from - (to - end)); to = end; }
  return { from, to };
}

export function PriceChart({ candles, symbol, onInspect, className }: { candles: PriceCandle[]; symbol: string; onInspect: (date: string | null) => void; className?: string }) {
  const { t, locale } = useLocale();
  const holder = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const priceRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volumeRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const inspect = useRef(onInspect); inspect.current = onInspect;
  const data = useRef(candles); data.current = candles;
  const [span, setSpan] = useState<SpanId | null>("1y");
  const [paint, setPaint] = useState(0);      // bumped when the theme or the market colours change
  const [seen, setSeen] = useState<{ from: string; to: string } | null>(null);
  const first = candles[0]?.trading_date ?? "", last = candles.at(-1)?.trading_date ?? "";

  // The chart is made once per company; data, colours and the span are applied by the effects below.
  useEffect(() => {
    const node = holder.current;
    if (!node) return;
    const chart = createChart(node, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, fontSize: 12, attributionLogo: false },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderVisible: false, rightOffset: 3, fixLeftEdge: true, minBarSpacing: 0.05 },
      crosshair: { mode: CrosshairMode.Normal },
      handleScroll: { vertTouchDrag: false },      // a vertical swipe on a phone scrolls the page, a sideways one the chart
      handleScale: { mouseWheel: false },          // the wheel is zoomStep's below: the library's own step is a tenth per notch
    });
    const price = chart.addSeries(CandlestickSeries, { borderVisible: false, priceLineVisible: false }, 0);
    const volume = chart.addSeries(HistogramSeries, { priceFormat: { type: "volume" }, priceLineVisible: false, lastValueVisible: false }, 1);
    chart.panes()[1]?.setHeight(72);
    chartRef.current = chart; priceRef.current = price; volumeRef.current = volume;
    chart.subscribeCrosshairMove(param => inspect.current(param.point ? dayOf(param.time) : null));
    const onRange = () => {
      const range = chart.timeScale().getVisibleRange();
      const from = dayOf(range?.from), to = dayOf(range?.to);
      setSeen(from && to ? { from, to } : null);
    };
    chart.timeScale().subscribeVisibleTimeRangeChange(onRange);
    // The wheel zooms about the session under the pointer.  The library's step (10% a notch) took 26 notches, or about 90 trackpad
    // events, from a year to ten; this one takes about ten notches.  A sideways wheel is still the library's scroll.
    const onWheel = (event: WheelEvent) => {
      if (Math.abs(event.deltaX) > Math.abs(event.deltaY)) return;
      event.preventDefault();
      const scale = chart.timeScale(), range = scale.getVisibleLogicalRange();
      if (!range) return;
      const at = scale.coordinateToLogical(event.clientX - node.getBoundingClientRect().left);
      const next = zoomStep(range, at, wheelAmount(event), data.current.length);
      if (next) scale.setVisibleLogicalRange(next);
    };
    node.addEventListener("wheel", onWheel, { passive: false });
    const watcher = new MutationObserver(() => setPaint(n => n + 1));
    watcher.observe(document.documentElement, { attributes: true, attributeFilter: ["class", "data-theme", "data-updown", "style"] });
    return () => { node.removeEventListener("wheel", onWheel); watcher.disconnect(); chart.remove(); chartRef.current = null; priceRef.current = null; volumeRef.current = null; };
  }, [symbol]);

  // Colours and the date language.
  useEffect(() => {
    const node = holder.current, chart = chartRef.current;
    if (!node || !chart) return;
    const up = rgb(node, "--up"), down = rgb(node, "--down"), line = css(rgb(node, "--line")), text = css(rgb(node, "--muted-foreground"));
    chart.applyOptions({
      layout: { textColor: text, fontFamily: getComputedStyle(node).fontFamily, panes: { separatorColor: line, enableResize: false } },
      grid: { vertLines: { color: line, style: 3 }, horzLines: { color: line, style: 3 } },
      localization: { locale, dateFormat: "yyyy-MM-dd" },
    });
    priceRef.current?.applyOptions({ upColor: css(up), downColor: css(down), wickUpColor: css(up), wickDownColor: css(down) });
    volumeRef.current?.setData(data.current.map(candle => ({ time: candle.trading_date, value: candle.volume, color: css(candle.close >= candle.open ? up : down, 0.45) })));
  }, [paint, locale, symbol, candles]);

  // The candles.  When older sessions arrive after the first draw, what the reader is looking at stays where it is.
  useEffect(() => {
    const chart = chartRef.current, price = priceRef.current;
    if (!chart || !price) return;
    const before = chart.timeScale().getVisibleRange();
    price.setData(candles.map(candle => ({ time: candle.trading_date, open: candle.open, high: candle.high, low: candle.low, close: candle.close })));
    if (before && span === null) chart.timeScale().setVisibleRange(before);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [symbol, candles]);

  // A chosen span ends at the newest session.  Moving the chart by hand lets go of the choice (the buttons then show none as pressed).
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart || !span || !last) return;
    const from = spanStart(data.current.map(candle => candle.trading_date), SPANS.find(item => item.id === span)!.months);
    if (from) chart.timeScale().setVisibleRange({ from, to: last });
  }, [span, symbol, candles]);
  const release = () => setSpan(null);

  const scroll = (bars: number) => { const scale = chartRef.current?.timeScale(); if (scale) { release(); scale.scrollToPosition(scale.scrollPosition() + bars, false); } };
  return <div className={cn("flex min-w-0 flex-col gap-2", className)}>
    <div role="group" aria-label={t("显示范围")} className="flex flex-wrap items-center gap-1 max-sm:gap-0.5">
      {SPANS.map(item => <button key={item.id} type="button" data-testid={`price-span-${item.id}`} aria-pressed={span === item.id} onClick={() => setSpan(item.id)}
        className="inline-flex h-7 items-center rounded-sm px-2 text-caption text-muted-foreground outline-none hover:bg-hover focus-visible:ring-2 focus-visible:ring-ring aria-pressed:bg-sunken aria-pressed:font-medium aria-pressed:text-ink max-sm:h-9 max-sm:px-2">{t(item.label)}</button>)}
    </div>
    {/* Arrow keys move the chart a few sessions at a time; the pointer, the wheel and touch are the library's own. */}
    <div ref={holder} data-testid="price-chart" data-bars={candles.length} data-first={first} data-last={last} data-from={seen?.from ?? ""} data-to={seen?.to ?? ""}
      role="group" tabIndex={0} aria-label={`${symbol} ${t("日线与成交量")}${seen ? ` ${seen.from} – ${seen.to}` : ""}`}
      onPointerDown={release} onWheel={release}
      onKeyDown={event => { if (event.key === "ArrowLeft") { event.preventDefault(); scroll(-10); } else if (event.key === "ArrowRight") { event.preventDefault(); scroll(10); } }}
      className="h-[360px] w-full min-w-0 rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring max-sm:h-[300px]" />
    <p className="flex flex-wrap gap-x-3 text-caption text-muted-foreground">
      <span>{t("左右拖动看更早或更近的行情，滚轮或双指缩放。")}</span>
      {/* The attribution the library's licence asks for: the name and the link.  The mark on the chart is off, so this line must stay. */}
      <span data-testid="price-chart-credit">{t("图表")}{locale === "en-US" ? ": " : "："}<a href="https://www.tradingview.com/" target="_blank" rel="noopener noreferrer" className="underline-offset-2 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">TradingView Lightweight Charts™</a> © TradingView, Inc.</span>
    </p>
  </div>;
}
