// The desk card: a live, compact view of 例行任务, 我的持仓 or 记忆 inside the chat (below an answer, or in the side panel).  It reads fresh data (never a stored copy), pages and
// searches it, lets the owner select a numbered row, and tells the chat (through `onHint`) what is on screen.  It writes nothing: the only action on a row is 追问, which puts an
// editable reference into the chat's draft (it never replaces the owner's text and never sends).  The pure parts live in desk-card-model.mjs.
import { useEffect, useId, useMemo, useRef, useState, type RefObject } from "react";
import { Link } from "react-router";
import { ArrowUpRight, ChevronLeft, ChevronRight, PanelRightOpen, Quote, RefreshCw, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { useLocale } from "../../i18n";
import type { WorkspaceHint, WorkspaceKind } from "../../workspace-view.mjs";
import { useChat } from "../chat/ChatSessionProvider";
import { DESK_REGISTRY, badgeToneClass, buildHint, draftTitle, hintKey, isExpired, mergeDraft, msUntilExpiry, pageOfRow, pageSizeFor, paginate, rowNumber, searchRows, toggleSelection } from "./desk-card-model.mjs";
import { useDeskData, type DeskRow } from "./use-desk-data";

const FOCUS = "outline-none focus-visible:ring-2 focus-visible:ring-ring";
const TEXT_BUTTON = "inline-flex min-h-9 items-center gap-1 rounded-sm px-1 text-small text-action underline-offset-4 hover:underline max-lg:min-h-11 " + FOCUS;

/** True once the card is within a screen of the viewport (or `force`): a card in the history above does not read anything until the owner scrolls near it.  Never scrolls anything itself. */
function useNearViewport(ref: RefObject<HTMLElement | null>, force: boolean) {
  const [near, setNear] = useState(() => typeof IntersectionObserver === "undefined");
  useEffect(() => {
    const node = ref.current;
    if (near || force || !node) return;
    const observer = new IntersectionObserver(entries => { if (entries.some(entry => entry.isIntersecting)) setNear(true); }, { rootMargin: "240px 0px" });
    observer.observe(node);
    return () => observer.disconnect();
  }, [near, force, ref]);
  return near || force;
}

export function DeskCard({ kind, surface, active, selection, onSelect, onActivate, onExpand, onHint }: {
  kind: WorkspaceKind; surface: "inline" | "panel"; active: boolean; selection: string | null;
  onSelect: (id: string | null) => void; onActivate: () => void; onExpand: () => void; onHint: (hint: WorkspaceHint | null) => void;
}) {
  const { t, locale } = useLocale();
  const chat = useChat();
  const entry = DESK_REGISTRY[kind];
  const root = useRef<HTMLElement | null>(null);
  const enabled = useNearViewport(root, active);
  const { rows, loading, error, asOf, refresh } = useDeskData(kind, chat.bot?.id ?? null, enabled);
  const [query, setQuery] = useState(""), [page, setPage] = useState(0), [drafted, setDrafted] = useState(false);
  const listId = useId();

  const size = pageSizeFor(surface);
  const filtered = useMemo(() => searchRows(rows, query), [rows, query]);
  const view = paginate(filtered, page, size);
  // Only a row on the visible page counts as selected: a selection that is off the page is cleared below, and never quoted.
  const selectedAt = selection ? view.items.findIndex(row => row.id === selection) : -1;
  const selected = selectedAt >= 0 ? view.items[selectedAt] : undefined;

  // "landed": the card has placed itself for the selection it was opened with (a card opened in the panel with a selection that sits on a later page jumps to that page once, when the
  // data arrives).  From then on the owner's own paging and searching win: they mark it landed first, and a selection that is no longer on the page is cleared, not chased.
  const ready = enabled && !loading && !error && Boolean(asOf);
  const [landed, setLanded] = useState(false);
  const lastSize = useRef(size);
  useEffect(() => { if (lastSize.current !== size) { lastSize.current = size; setLanded(false); } }, [size]);
  useEffect(() => {
    if (landed || !ready) return;
    const at = pageOfRow(filtered, selection, size);
    if (at >= 0) setPage(at);
    setLanded(true);
  }, [landed, ready, filtered, selection, size]);
  const goTo = (next: number) => { setLanded(true); setPage(next); };

  // When the data was last judged "now" for the hint's lifetime: moved on by a timer at the data's expiry, so an unattended card stops describing itself to the chat.
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!asOf) return;
    const timer = window.setTimeout(() => setNow(Date.now()), msUntilExpiry(asOf, Date.now()) + 500);
    return () => window.clearTimeout(timer);
  }, [asOf]);
  const expired = Boolean(asOf) && isExpired(asOf, now);

  const hint = useMemo(() => active && landed ? buildHint({ kind, surface, rows: view.items, selection, asOf, loading, error, now }) : null,
    [active, landed, kind, surface, view.items, selection, asOf, loading, error, now]);
  const key = hintKey(hint);
  // The latest callbacks and hint, written before the effects below run (effects run in order), so those depend on what changed, not on the identity of a callback.
  const latest = useRef({ onHint, onSelect, hint });
  useEffect(() => { latest.current = { onHint, onSelect, hint }; });
  useEffect(() => { if (active) latest.current.onHint(latest.current.hint); }, [active, key]);

  // A selection that is not on the visible page (a refresh took the row away, or the owner paged or searched past it) is cleared.
  const onPage = selectedAt >= 0;
  useEffect(() => {
    if (selection && landed && ready && !onPage) latest.current.onSelect(null);
  }, [selection, landed, ready, onPage]);
  useEffect(() => { setDrafted(false); }, [selection]);

  const waiting = !enabled || (loading && !rows.length);
  const first = view.items[0];
  const reference = selected ? `${t("关于")}${t(entry.noun)} #${rowNumber(selectedAt)}「${draftTitle(selected.title)}」：` : "";
  const asOfText = asOf && !Number.isNaN(Date.parse(asOf))
    ? new Intl.DateTimeFormat(locale, { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }).format(new Date(asOf)) : "";

  return <section ref={root} aria-label={t(entry.title)} aria-busy={waiting || loading} data-testid="desk-card" data-kind={kind} data-surface={surface} data-active={active ? "true" : "false"}
    onClickCapture={() => { if (!active) onActivate(); }}
    className={cn("grid min-w-0 max-w-full content-start gap-2 rounded-md border bg-surface p-3", active ? "border-line-strong" : "border-line")}>
    <header className="flex min-w-0 flex-wrap items-center justify-between gap-x-2 gap-y-1">
      <div className="min-w-0">
        <h3 className="m-0 text-small font-semibold text-ink">{t(entry.title)}</h3>
        <p className="m-0 text-caption text-muted-foreground [overflow-wrap:anywhere]">{t("当前数据")}{asOfText ? <> · {t("刷新于")} <time dateTime={asOf}>{asOfText}</time></> : null}</p>
      </div>
      <Button type="button" variant="ghost" size="icon-sm" className="max-lg:size-11" disabled={waiting} aria-label={t("刷新")} onClick={refresh}>
        <RefreshCw aria-hidden="true" className={cn(loading && "motion-safe:animate-spin")} /></Button>
    </header>

    {expired && !error && <p role="status" className="m-0 text-caption text-muted-foreground">{t("这份数据可能已过时，点刷新读取最新。")}</p>}

    {waiting ? <div role="status" aria-label={t("正在读取…")} className="grid gap-1.5">{Array.from({ length: Math.min(size, 3) }, (_, i) =>
      <div key={i} className="h-11 rounded-md bg-sunken motion-safe:animate-pulse" />)}</div>
    : error ? <div role="alert" className="grid justify-items-start gap-1.5">
      <p className="m-0 text-small text-muted-foreground">{t("暂时读不到，稍后再试。")}</p>
      <Button type="button" variant="outline" size="sm" className="max-lg:h-11" onClick={refresh}>{t("重试")}</Button></div>
    : !rows.length ? <p className="m-0 text-small text-muted-foreground">{t(entry.empty)}</p>
    : <>
      <div className="relative">
        <Search aria-hidden="true" className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
        <Input type="search" value={query} onChange={event => { setQuery(event.target.value); goTo(0); }} onFocus={() => { if (!active) onActivate(); }}
          aria-label={t(entry.search)} placeholder={t(entry.search)}
          autoComplete="off" className="h-9 pl-8 text-small max-lg:h-11" />
      </div>
      {!first ? <p className="m-0 text-small text-muted-foreground" role="status">{t("没有符合的条目")}</p>
      : <ol id={listId} className="m-0 grid list-none gap-1 p-0">{view.items.map((row, index) =>
        <DeskRowItem key={row.id} row={row} number={rowNumber(index)} selected={row.id === selection} listId={listId}
          onToggle={() => onSelect(toggleSelection(selection, row.id))} />)}</ol>}
      {view.pages > 1 && <nav aria-label={t("分页")} className="flex min-w-0 items-center justify-between gap-2">
        <Button type="button" variant="ghost" size="icon-sm" className="max-lg:size-11" disabled={view.page === 0} aria-label={t("上一页")} onClick={() => goTo(view.page - 1)}><ChevronLeft aria-hidden="true" /></Button>
        <span role="status" className="min-w-0 text-center text-caption tabular-nums text-muted-foreground">{view.first}–{view.last} / {view.total} · {view.page + 1}/{view.pages}</span>
        <Button type="button" variant="ghost" size="icon-sm" className="max-lg:size-11" disabled={view.page >= view.pages - 1} aria-label={t("下一页")} onClick={() => goTo(view.page + 1)}><ChevronRight aria-hidden="true" /></Button>
      </nav>}
    </>}

    <footer className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-0.5">
      {selected && <button type="button" className={TEXT_BUTTON} onClick={() => {
        const next = mergeDraft(chat.draft, reference);
        if (next !== null) chat.setDraft(next);
        setDrafted(true);
      }}><Quote aria-hidden="true" className="size-3.5 shrink-0" />{t("追问")}</button>}
      {drafted && <span role="status" className="text-caption text-muted-foreground">{t("已放进输入框，可以修改")}</span>}
      {surface === "inline" && <button type="button" className={TEXT_BUTTON} onClick={onExpand}><PanelRightOpen aria-hidden="true" className="size-3.5 shrink-0" />{t("在侧栏打开")}</button>}
      <Link to={entry.href()} className={cn(TEXT_BUTTON, "ml-auto")}>{t("完整页面")}<ArrowUpRight aria-hidden="true" className="size-3.5 shrink-0" /></Link>
    </footer>
  </section>;
}

/** One numbered row: the number, the title, a badge; below, the meta line.  Selecting it opens its detail under it (tap it again to close). */
function DeskRowItem({ row, number, selected, listId, onToggle }: { row: DeskRow; number: number; selected: boolean; listId: string; onToggle: () => void }) {
  const { t } = useLocale();
  const detailId = `${listId}-${row.id}`;
  return <li className="min-w-0">
    <button type="button" aria-pressed={selected} aria-expanded={selected} aria-controls={selected ? detailId : undefined} onClick={onToggle}
      className={cn("grid min-h-11 w-full min-w-0 grid-cols-[1.5rem_minmax(0,1fr)_minmax(0,auto)] items-center gap-x-2 rounded-md border px-2 py-1.5 text-left hover:bg-accent sm:min-h-10", FOCUS,
        selected ? "border-line-strong bg-brand-soft" : "border-transparent")}>
      <span aria-hidden="true" className="row-span-2 self-start pt-0.5 text-center font-mono text-caption tabular-nums text-muted-foreground">{number}</span>
      <span className={cn("min-w-0 text-small text-ink", selected ? "[overflow-wrap:anywhere]" : "truncate")} title={row.title}><span className="sr-only">{t("第")}{number}{t("项")} </span>{row.title}</span>
      {row.badge ? <span className={cn("min-w-0 max-w-40 rounded-sm border border-line px-1.5 text-right text-caption tabular-nums [overflow-wrap:anywhere]", badgeToneClass(row.tone))}>{row.badge}</span> : <span />}
      <span className={cn("col-span-2 min-w-0 text-caption text-muted-foreground", selected ? "[overflow-wrap:anywhere]" : "truncate")}>{row.meta}{!selected && row.detail ? ` · ${row.detail}` : ""}</span>
    </button>
    {selected && <div id={detailId} className="ml-8 mt-1 grid gap-0.5 pb-1 text-caption text-ink-2 [overflow-wrap:anywhere]">
      {row.detail ? <p className="m-0 whitespace-pre-wrap">{row.detail}</p> : null}
    </div>}
  </li>;
}
