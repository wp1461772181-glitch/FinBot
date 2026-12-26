import { useEffect, useRef, useState } from "react";
import { Bookmark as BookmarkIcon, LoaderCircle, Search } from "lucide-react";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ApiError } from "../../api/base";
import { listBots, type Bot } from "../../api/bots";
import { listBookmarks, type Bookmark } from "../../api/bookmarks";
import { BOOKMARK_PAGE, appendBookmarks, bookmarkKey } from "../../bookmarks-store.mjs";
import { createLatest } from "../../history-search.mjs";
import { plainChatPreview } from "../../chat-thread.mjs";
import { formatDateTime, useLocale } from "../../i18n";
import { fill } from "../assistant/fill";
import { useBookmarks } from "./use-bookmarks";
import { useTurnLink } from "./use-turn-link";

/**
 * 我的收藏: the owner's bookmarked turns from every bot, newest first.  Search by words, load more, take one off, or click one to open that exact
 * turn in its conversation.  Full-screen on a phone, a dialog from `sm` up.  Read again each time it opens and when the window regains focus.
 */
export default function BookmarkCenter({ open, onOpenChange, onCloseFocus }: { open: boolean; onOpenChange: (open: boolean) => void; onCloseFocus?: (event: Event) => void }) {
  const { t, locale } = useLocale();
  const openTurn = useTurnLink(), bookmarks = useBookmarks(null);
  const [q, setQ] = useState(""), [items, setItems] = useState<Bookmark[]>([]), [hasMore, setHasMore] = useState(false);
  const [phase, setPhase] = useState<"loading" | "more" | "done" | "error">("loading"), [error, setError] = useState("");
  const [removing, setRemoving] = useState<ReadonlySet<string>>(new Set()), [bots, setBots] = useState<Bot[]>([]), [imported, setImported] = useState("");
  const latest = useRef(createLatest()), controller = useRef<AbortController | null>(null);
  // How many rows the server has handed out (a removed row is no longer counted, so the next page starts at the right place).
  const fetched = useRef(0);
  const legacy = bookmarks.owner ? bookmarks.store.legacyPending().length : 0;

  useEffect(() => {
    if (!open || bots.length) return;
    const c = new AbortController();
    listBots(c.signal).then(r => setBots(r.bots)).catch(() => { /* rows just show no bot name */ });
    return () => c.abort();
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps

  async function run(offset: number, quiet = false) {
    controller.current?.abort();
    const id = latest.current.next(), c = new AbortController(); controller.current = c;
    if (!quiet) { setPhase(offset ? "more" : "loading"); setError(""); }
    try {
      const page = await listBookmarks({ q, offset, limit: BOOKMARK_PAGE }, c.signal);
      if (!latest.current.isCurrent(id)) return;
      fetched.current = offset + page.items.length;
      setItems(prev => (offset ? appendBookmarks(prev, page.items) : page.items)); setHasMore(page.hasMore); setPhase("done"); setError("");
    } catch (e) {
      if (!latest.current.isCurrent(id) || (e instanceof DOMException && e.name === "AbortError")) return;
      setError(e instanceof ApiError ? e.message : "收藏暂时不可用，请稍后重试。"); setPhase("error");
    }
  }
  // Opening and typing read the first page (after a short pause while typing); coming back to the window refreshes it quietly.
  useEffect(() => { if (!open || !bookmarks.owner) return; const id = window.setTimeout(() => void run(0), q ? 300 : 0); return () => window.clearTimeout(id); }, [open, q, bookmarks.owner]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!open || !bookmarks.owner) return;
    const refresh = () => { if (document.visibilityState !== "hidden") void run(0, true); };
    window.addEventListener("focus", refresh); document.addEventListener("visibilitychange", refresh);
    return () => { window.removeEventListener("focus", refresh); document.removeEventListener("visibilitychange", refresh); };
  }, [open, q, bookmarks.owner]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (!open) { controller.current?.abort(); latest.current.cancel(); } }, [open]);

  async function remove(item: Bookmark) {
    const key = bookmarkKey(item.conversationId, item.turnId);
    setRemoving(prev => new Set(prev).add(key));
    const stillSaved = await bookmarks.store.set(item.conversationId, item.turnId, false);
    setRemoving(prev => { const next = new Set(prev); next.delete(key); return next; });
    if (stillSaved) return;
    fetched.current = Math.max(0, fetched.current - 1);
    setItems(prev => prev.filter(row => bookmarkKey(row.conversationId, row.turnId) !== key));
  }

  function jump(item: Bookmark) {
    onOpenChange(false);
    openTurn({ conversationId: item.conversationId, turnId: item.turnId, botId: item.botId, messageId: "", role: "user", createdAt: item.createdAt, title: item.question, snippet: item.question });
  }

  async function importLocal() {
    const { moved, failed } = await bookmarks.store.migrateLegacy();
    setImported(failed ? fill(t("已导入 {moved} 条，{failed} 条没能导入。"), { moved, failed }) : fill(t("已导入 {moved} 条。"), { moved }));
    void run(0, true);
  }

  const botName = (id: string | null) => (id ? bots.find(b => b.id === id)?.name ?? "" : "");
  const failure = error || bookmarks.error;
  return <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent data-testid="bookmark-center" closeLabel={t("关闭")} onCloseAutoFocus={onCloseFocus}
      className="top-0 left-0 flex h-[100dvh] max-h-[100dvh] max-w-full translate-x-0 translate-y-0 flex-col gap-3 rounded-none p-4 pb-[max(1rem,env(safe-area-inset-bottom))] sm:top-[8vh] sm:left-1/2 sm:h-auto sm:max-h-[84vh] sm:max-w-2xl sm:-translate-x-1/2 sm:rounded-lg sm:p-5">
      <DialogHeader className="pr-8 text-left">
        <DialogTitle>{t("我的收藏")}</DialogTitle>
        <DialogDescription>{t("所有 bot 里收藏过的问题。点一条，回到那一轮对话。")}</DialogDescription>
      </DialogHeader>
      <form role="search" onSubmit={e => { e.preventDefault(); void run(0); }}>
        <label className="block"><span className="sr-only">{t("搜索收藏")}</span>
          <span className="relative block"><Search aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input type="search" data-testid="bookmark-search" value={q} maxLength={200} autoComplete="off" placeholder={t("在收藏里搜索")} onChange={e => setQ(e.target.value)} className="h-11 pl-9 sm:h-9" /></span>
        </label>
      </form>
      {legacy > 0 && <div data-testid="bookmark-import" className="flex flex-wrap items-center gap-2 rounded-md border border-line px-3 py-2 text-small text-ink-2">
        <span className="min-w-0 flex-1">{fill(t("这台设备上还有 {n} 条旧收藏，只有导入后才会同步到其他设备。"), { n: legacy })}</span>
        <Button type="button" variant="outline" size="sm" onClick={() => void importLocal()}>{t("导入本机收藏")}</Button>
      </div>}
      {imported && <p role="status" className="text-small text-muted-foreground">{imported}</p>}
      <div className="min-h-0 flex-1 overflow-y-auto" aria-live="polite">
        {!bookmarks.owner && <p className="py-6 text-center text-small text-muted-foreground">{t("登录个人聊天后才能使用收藏。")}</p>}
        {bookmarks.owner && phase === "loading" && <p role="status" className="flex items-center justify-center gap-2 py-6 text-small text-muted-foreground"><LoaderCircle aria-hidden="true" className="size-4 animate-spin" />{t("正在加载…")}</p>}
        {bookmarks.owner && failure && <div role="alert" className="flex flex-col items-center gap-2 py-4 text-small text-destructive"><span>{t(failure)}</span>{phase === "error" && <Button type="button" variant="outline" size="sm" onClick={() => void run(items.length ? fetched.current : 0)}>{t("重试")}</Button>}</div>}
        {bookmarks.owner && phase === "done" && items.length === 0 && <p className="py-6 text-center text-small text-muted-foreground">{q.trim() ? t("没有找到相关收藏。") : t("还没有收藏。在问题旁点书签图标，就会出现在这里。")}</p>}
        {items.length > 0 && <ul className="flex flex-col">
          {items.map(item => {
            const key = bookmarkKey(item.conversationId, item.turnId), name = botName(item.botId);
            return <li key={key} data-testid="bookmark-row" className="flex items-stretch border-b border-line last:border-b-0">
              <button type="button" data-testid="bookmark-jump" onClick={() => jump(item)} className="flex min-h-11 min-w-0 flex-1 flex-col justify-center gap-0.5 rounded-sm px-2 py-2 text-left outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring">
                <span className="line-clamp-2 text-body text-ink">{plainChatPreview(item.question, 160) || t("（没有问题文字）")}</span>
                <span className="flex min-w-0 gap-2 text-caption text-muted-foreground">{name && <span className="truncate">{name}</span>}{item.createdAt && <time dateTime={item.createdAt} className="ml-auto shrink-0">{formatDateTime(item.createdAt, locale)}</time>}</span>
              </button>
              <button type="button" data-testid="bookmark-remove" aria-pressed disabled={removing.has(key)} aria-label={`${t("取消收藏")}: ${plainChatPreview(item.question, 40)}`} title={t("取消收藏")} onClick={() => void remove(item)}
                className="inline-flex size-11 shrink-0 items-center justify-center self-center rounded-sm text-brand outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-40 [&_svg]:size-4"><BookmarkIcon aria-hidden="true" fill="currentColor" /></button>
            </li>;
          })}
        </ul>}
        {hasMore && <div className="flex justify-center py-3"><Button type="button" variant="outline" size="sm" disabled={phase === "more"} onClick={() => void run(fetched.current)}>{phase === "more" ? t("正在加载…") : t("加载更多")}</Button></div>}
      </div>
    </DialogContent>
  </Dialog>;
}
