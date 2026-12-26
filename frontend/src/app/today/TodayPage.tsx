import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { MessageSquare } from "lucide-react";
import { EmptyState } from "@/components/state/EmptyState";
import { ErrorBar } from "@/components/state/ErrorBar";
import { DelayedSkeleton, SkeletonCard } from "@/components/state/Skeleton";
import { getToday } from "../../api/today";
import { colon, useLocale } from "../../i18n";
import { paths } from "../../routes.mjs";
import { useLoad } from "../use-load";
import { useWorkspace } from "../workspace";
import { Companies, Earnings, Freshness, Highlights, Overview, QuickStart, Recent } from "./TodaySections";
import { briefingStatus, earningsCalendar, greeting, isStale, isVerifiedQuiet, leadKey, longDate, normalizeToday, quickStart, unavailableLabels } from "./today-model.mjs";

/** The one read of the page: the briefing, made safe to draw.  An answer that is not a briefing is an error, not an empty day. */
async function readToday(signal: AbortSignal) {
  const today = normalizeToday(await getToday(signal));
  if (!today) throw new Error("今天的内容暂时无法读取。");
  return today;
}

function TodayLoading() {
  return <DelayedSkeleton><div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_20rem]"><SkeletonCard /><SkeletonCard /></div></DelayedSkeleton>;
}

/** 今天 (/today): the owner's daily briefing.  Read-only: nothing here marks anything read; every row leads to the page where the thing is handled. */
function TodayContent() {
  const { t, locale } = useLocale();
  const ws = useWorkspace();
  const load = useLoad(readToday);
  const today = load.data;
  const [now, setNow] = useState(() => Date.now());
  const loadedAt = useRef(0);
  useEffect(() => { if (today) { loadedAt.current = Date.now(); setNow(Date.now()); } }, [today]);

  // Coming back to the page (the tab or the window in front again) reads it again once it has gone stale; the date and the greeting follow the clock either way.
  const reload = load.reload;
  useEffect(() => {
    const back = () => {
      if (document.visibilityState !== "visible") return;
      setNow(Date.now());
      if (isStale(loadedAt.current, Date.now())) void reload();
    };
    document.addEventListener("visibilitychange", back);
    window.addEventListener("focus", back);
    return () => { document.removeEventListener("visibilitychange", back); window.removeEventListener("focus", back); };
  }, [reload]);
  // The clock keeps moving while the page stays open, so an old answer is marked as old without waiting for a click.
  useEffect(() => { const id = window.setInterval(() => setNow(Date.now()), 30_000); return () => window.clearInterval(id); }, []);

  const date = new Date(now);
  const missing = today ? unavailableLabels(today.unavailable) : [];
  const status = briefingStatus(today, { failed: load.error != null, loading: load.loading, now });
  const quiet = isVerifiedQuiet(today, status);
  const start = quickStart(today);
  const earnings = today ? earningsCalendar(today.companies, now) : [];
  return <main aria-labelledby="today-title" aria-busy={load.loading || undefined} className="mx-auto flex w-full max-w-[1040px] flex-col gap-8 px-4 py-6 lg:px-8 lg:py-10">
    <header className="flex flex-wrap items-end justify-between gap-x-6 gap-y-4">
      <div className="min-w-0">
        <p className="text-small text-muted-foreground">{longDate(date, locale)}</p>
        <h1 id="today-title" className="mt-1 text-title-m font-semibold text-ink">{t(greeting(date.getHours()))}</h1>
        {today && <p className="mt-1 text-body text-ink-2">{t(leadKey(today, status))}</p>}
        {today && <Freshness status={status} onRetry={() => void reload()} />}
      </div>
      <Link to={paths.chat()} className="inline-flex h-11 w-full items-center justify-center gap-2 rounded-md bg-primary px-5 text-body font-medium text-primary-foreground outline-none hover:bg-primary/90 focus-visible:ring-[3px] focus-visible:ring-ring/50 sm:h-10 sm:w-auto">
        <MessageSquare aria-hidden="true" className="size-4" />{t("直接问 FinBot")}
      </Link>
    </header>
    {load.error != null && <ErrorBar error={load.error} onRetry={() => void reload()} retrying={load.loading} />}
    {today && missing.length > 0 && <ErrorBar message={`${t("这些内容暂时没读到")}${colon(locale)}${missing.map(name => t(name)).join(locale === "en-US" ? ", " : "、")}`} onRetry={() => void reload()} retrying={load.loading} />}
    {!today && load.loading && <TodayLoading />}
    {today && (quiet
      ? <EmptyState title={t("今天还没有要看的")} description={t("加入自选或持仓后，新的文件、提醒和观点会出现在这里。")} action={{ label: t("去研究加入自选"), to: paths.research() }} />
      : <>
        <Overview today={today} />
        <div className={`grid gap-10 lg:gap-12 ${earnings.length ? "lg:grid-cols-[minmax(0,1fr)_20rem]" : ""}`}>
          <div className="flex min-w-0 flex-col gap-8">
            <Highlights rows={today.highlights} now={now} />
            <Recent rows={today.recent} bots={ws.bots.bots} now={now} />
            {start && <QuickStart start={start} />}
            <Companies companies={today.companies} />
          </div>
          <Earnings rows={earnings} />
        </div>
      </>)}
  </main>;
}

/** The owner's page only: for a guest nothing is drawn and nothing is read (the shell shows the login notice in its place). */
export function TodayPage() {
  const ws = useWorkspace();
  return ws.personal ? <TodayContent /> : null;
}
