import { useEffect, useRef, useState } from "react";
import { LoaderCircle, Search } from "lucide-react";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ApiError } from "../../api/base";
import { listBots, type Bot } from "../../api/bots";
import { searchHistory, type HistoryHit } from "../../api/history-search";
import { appendHits, createLatest, highlightParts, hitKey, normalizeQuery, searchQuery } from "../../history-search.mjs";
import { hitSnippetQuote } from "../../history-quote.mjs";
import { formatDateTime, useLocale } from "../../i18n";

const field = "h-11 w-full rounded-md border border-input bg-background px-3 text-body text-ink outline-none focus-visible:ring-2 focus-visible:ring-ring sm:h-9";
const labelClass = "flex min-w-0 flex-col gap-1 text-caption text-muted-foreground";

/**
 * 搜索历史: the owner's whole history, every bot.  Words (a company's name or code is just a word), a kind, a bot and a date range;
 * a hit opens its turn in the thread, or goes into the draft as a quote.  Full-screen on a phone, a dialog from `sm` up.
 */
export default function HistorySearchDialog({ open, onOpenChange, onJump, onQuoteSnippet, onQuoteAnswer, quoting, quoteError, onCloseFocus }: {
  open: boolean; onOpenChange: (open: boolean) => void; onJump: (hit: HistoryHit) => void; onQuoteSnippet: (hit: HistoryHit) => void; onQuoteAnswer: (hit: HistoryHit) => void;
  quoting: string | null; quoteError: string; onCloseFocus: (event: Event) => void;
}) {
  const { t, locale } = useLocale();
  const [q, setQ] = useState(""), [kind, setKind] = useState("all"), [botId, setBotId] = useState(""), [after, setAfter] = useState(""), [before, setBefore] = useState("");
  const [bots, setBots] = useState<Bot[]>([]);
  const [hits, setHits] = useState<HistoryHit[]>([]), [hasMore, setHasMore] = useState(false);
  const [phase, setPhase] = useState<"idle" | "loading" | "more" | "done" | "error" | "range">("idle"), [error, setError] = useState("");
  const latest = useRef(createLatest()), controller = useRef<AbortController | null>(null);
  const searched = useRef("");

  useEffect(() => {
    if (!open || bots.length) return;
    const c = new AbortController();
    listBots(c.signal).then(r => setBots(r.bots)).catch(() => { /* the bot filter stays "all" */ });
    return () => c.abort();
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps

  async function run(offset: number) {
    const built = searchQuery({ q, kind, botId, after, before, offset });
    controller.current?.abort();
    if (!built.ok) { latest.current.cancel(); setHits([]); setHasMore(false); setPhase(built.reason === "range" ? "range" : "idle"); return; }
    const id = latest.current.next(), c = new AbortController(); controller.current = c;
    searched.current = normalizeQuery(q);
    setPhase(offset ? "more" : "loading"); setError("");
    try {
      const page = await searchHistory(built.query, c.signal);
      if (!latest.current.isCurrent(id)) return;
      setHits(prev => offset ? appendHits(prev, page.items) : page.items); setHasMore(page.hasMore); setPhase("done");
    } catch (e) {
      if (!latest.current.isCurrent(id) || (e instanceof DOMException && e.name === "AbortError")) return;
      setError(e instanceof ApiError ? e.message : "搜索暂时不可用，请稍后重试。"); setPhase("error");
    }
  }
  // Any change to the words or the filters searches again (after a short pause while typing), from the first page.
  useEffect(() => { if (!open) return; const id = window.setTimeout(() => void run(0), 300); return () => window.clearTimeout(id); }, [open, q, kind, botId, after, before]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (!open) { controller.current?.abort(); latest.current.cancel(); } }, [open]);

  const botName = (id: string | null) => (id ? bots.find(b => b.id === id)?.name ?? "" : "");
  return <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent data-testid="history-search" closeLabel={t("关闭")} onCloseAutoFocus={onCloseFocus}
      className="top-0 left-0 flex h-[100dvh] max-h-[100dvh] max-w-full translate-x-0 translate-y-0 flex-col gap-3 rounded-none p-4 pb-[max(1rem,env(safe-area-inset-bottom))] sm:top-[8vh] sm:left-1/2 sm:h-auto sm:max-h-[84vh] sm:max-w-2xl sm:-translate-x-1/2 sm:rounded-lg sm:p-5">
      <DialogHeader className="pr-8 text-left">
        <DialogTitle>{t("搜索历史对话")}</DialogTitle>
        <DialogDescription>{t("在所有 bot 的对话里查找。公司可以直接输入名称或代码。")}</DialogDescription>
      </DialogHeader>
      <form role="search" onSubmit={e => { e.preventDefault(); void run(0); }} className="flex flex-col gap-3">
        <label className={labelClass}><span className="sr-only">{t("搜索词")}</span>
          <span className="relative block"><Search aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input type="search" data-testid="history-search-input" value={q} maxLength={200} autoComplete="off" placeholder={t("输入关键词，多个词用空格隔开")} onChange={e => setQ(e.target.value)} className="h-11 pl-9 sm:h-9" /></span>
        </label>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <label className={labelClass}>{t("范围")}
            <select className={field} value={kind} onChange={e => setKind(e.target.value)}>
              <option value="all">{t("全部")}</option><option value="user">{t("我的提问")}</option><option value="assistant">{t("回答")}</option><option value="file">{t("文件")}</option>
            </select></label>
          <label className={labelClass}>{t("bot")}
            <select className={field} value={botId} onChange={e => setBotId(e.target.value)}>
              <option value="">{t("全部 bot")}</option>{bots.map(b => <option key={b.id} value={b.id}>{b.name}</option>)}
            </select></label>
          <label className={labelClass}>{t("从")}<input type="date" className={field} value={after} max={before || undefined} onChange={e => setAfter(e.target.value)} /></label>
          <label className={labelClass}>{t("到")}<input type="date" className={field} value={before} min={after || undefined} onChange={e => setBefore(e.target.value)} /></label>
        </div>
      </form>
      <div className="min-h-0 flex-1 overflow-y-auto" aria-live="polite">
        {phase === "idle" && <p className="py-6 text-center text-small text-muted-foreground">{t("输入关键词开始搜索。")}</p>}
        {phase === "range" && <p role="alert" className="py-6 text-center text-small text-destructive">{t("开始日期不能晚于结束日期。")}</p>}
        {phase === "loading" && <p role="status" className="flex items-center justify-center gap-2 py-6 text-small text-muted-foreground"><LoaderCircle aria-hidden="true" className="size-4 animate-spin" />{t("正在搜索…")}</p>}
        {phase === "error" && <div role="alert" className="flex flex-col items-center gap-2 py-6 text-small text-destructive"><span>{t(error)}</span><Button type="button" variant="outline" size="sm" onClick={() => void run(0)}>{t("重试")}</Button></div>}
        {phase === "done" && hits.length === 0 && <p className="py-6 text-center text-small text-muted-foreground">{t("没有找到相关记录。可以换个词，或放宽筛选。")}</p>}
        {quoteError && <p role="alert" className="pb-2 text-small text-destructive">{t(quoteError)}</p>}
        {hits.length > 0 && <ul data-testid="history-hits" className="flex flex-col divide-y divide-line">
          {hits.map(hit => { const key = hitKey(hit), name = botName(hit.botId);
            return <li key={key} data-testid="history-hit" className="flex items-stretch gap-1 py-1">
              <button type="button" onClick={() => onJump(hit)} className="flex min-h-11 min-w-0 flex-1 flex-col gap-0.5 rounded-sm px-2 py-1.5 text-left outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring">
                <span className="flex min-w-0 items-center gap-2 text-caption text-muted-foreground">
                  <span className="shrink-0">{hit.role === "assistant" ? t("回答") : hit.role === "file" ? t("文件") : t("提问")}</span>{name && <span className="truncate">{name}</span>}
                  {hit.createdAt && <time dateTime={hit.createdAt} className="ml-auto shrink-0">{formatDateTime(hit.createdAt, locale)}</time>}
                </span>
                {hit.title && <span className="truncate text-body text-ink">{hit.title}</span>}
                <span className="line-clamp-3 break-words text-small text-ink-2">{highlightParts(hit.snippet, searched.current).map((p, i) => p.hit ? <mark key={i} className="rounded-sm bg-brand/20 text-inherit">{p.text}</mark> : <span key={i}>{p.text}</span>)}</span>
              </button>
              <div className="flex shrink-0 flex-col justify-center gap-1">
                <Button type="button" variant="ghost" size="sm" data-testid="quote-snippet" className="min-h-11 sm:min-h-8" disabled={quoting !== null || !hitSnippetQuote(hit)} onClick={() => onQuoteSnippet(hit)}>{t("引用匹配片段")}</Button>
                <Button type="button" variant="ghost" size="sm" data-testid="quote-answer" className="min-h-11 sm:min-h-8" disabled={quoting !== null} onClick={() => onQuoteAnswer(hit)}>
                  {quoting === key ? <LoaderCircle aria-hidden="true" className="size-3.5 animate-spin" /> : null}{t("引用整条回答")}
                </Button>
              </div>
            </li>; })}
        </ul>}
        {hasMore && <div className="flex justify-center py-3"><Button type="button" variant="outline" size="sm" disabled={phase === "more"} onClick={() => void run(hits.length)}>{phase === "more" ? t("正在加载…") : t("加载更多")}</Button></div>}
      </div>
    </DialogContent>
  </Dialog>;
}
