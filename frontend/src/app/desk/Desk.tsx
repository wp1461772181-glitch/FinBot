import { Suspense, createContext, lazy, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState, type ReactNode } from "react";
import { LayoutDashboard, X } from "lucide-react";
import { SkeletonCard } from "@/components/state/Skeleton";
import { OptionalChunk } from "../../OptionalChunk";
import { useLocale } from "../../i18n";
import { publishWorkspaceHint, type WorkspaceHint, type WorkspaceKind } from "../../workspace-view.mjs";
import { getChatMode } from "../../api/base";
import { useChat } from "../chat/ChatSessionProvider";
import { usePanel } from "../chat/panel-context";
import { usePhone } from "../chat/use-media";
import {
  EMPTY_DESK, acceptHint, activeKey, chipInfo, deskReducer, hintKey, initialDesk, isDeskKind, isLatest, liveEventKind, ownsLastAnswer, panelSignal, sameScope,
  type DeskScope, type DeskTarget, type DeskView,
} from "./desk-model.mjs";

// The desk (phase 5.0): the owner's live 任务 / 持仓 / 记忆 views, drawn as a card under an answer (inline) or as a view of the right panel's 工作区
// tab.  One view at most is the conversation's current reference; while it is, its chip sits above the composer and its hint (visible ids, never
// titles or data) goes out with the next message.  Nothing here is kept in storage: the state lives and dies with the page.

// The card (its data, rows and fetching) is another chunk: nothing of it loads for a page that never shows one.
const DeskCard = lazy(() => import("./DeskCard").then((m) => ({ default: m.DeskCard })));

type Heard = { owner: string; hint: WorkspaceHint };

type DeskApi = {
  owner: boolean;
  /** The panel has a 工作区 tab (a bot's page). */
  hasWorkspace: boolean;
  view: DeskView;
  setView: (view: DeskView) => void;
  active: DeskTarget | null;
  selection: string | null;
  carry: boolean;
  /** The active view's hint, while it is visible (or brought back to the conversation). */
  hint: WorkspaceHint | null;
  registerInline: (viewId: string, kind: WorkspaceKind, el: HTMLElement) => () => void;
  activate: (target: DeskTarget, selection?: string | null) => void;
  expand: (from: DeskTarget) => void;
  receiveHint: (owner: string, hint: WorkspaceHint | null) => void;
  mountPanelCard: () => () => void;
  dismiss: () => void;
  bringBack: () => void;
  toggleWorkspace: () => void;
};

const Context = createContext<DeskApi | null>(null);
/** The desk of this page, or null where there is none (a page with no provider draws no desk). */
export const useDeskOptional = () => useContext(Context);
/** Whether the header offers the workspace button: the owner on a page with a 工作区 tab. */
export function useDeskEntry(): boolean { const d = useContext(Context); return Boolean(d?.owner && d.hasWorkspace); }

export function DeskProvider({ children }: { children: ReactNode }) {
  const c = useChat(), panel = usePanel();
  // The desk is the personal owner's: a verified session alone is not enough, the chat mode must be personal too (a guest never sees it).
  const owner = c.verified && getChatMode() === "personal", botId = c.bot?.id ?? null, conversationId = c.conversationId;
  const hasWorkspace = panel.tabs.includes("workspace");
  const scope = useMemo<DeskScope>(() => ({ botId, conversationId }), [botId, conversationId]);
  const [view, setView] = useState<DeskView>("overview");
  const [state, dispatch] = useReducer(deskReducer, undefined, initialDesk);
  const [heard, setHeard] = useState<Heard | null>(null);
  // A state from another line is not this line's: until the reducer has been told, it reads as empty.
  const live = state.scope && sameScope(state.scope, scope) ? state : EMPTY_DESK;
  const scopeRef = useRef(scope), liveRef = useRef(live), mounted = useRef(false), cards = useRef(new Map<string, HTMLElement>());
  scopeRef.current = scope; liveRef.current = live;
  const messagesRef = useRef(c.messages);
  messagesRef.current = c.messages;
  const send = useCallback((action: DistributiveOmit<Parameters<typeof deskReducer>[1], "scope">) => dispatch({ ...action, scope: scopeRef.current } as Parameters<typeof deskReducer>[1]), []);

  // What the panel shows (a view, another tab, or nothing) tells the reducer whether the panel is the current reference.
  const signal = panelSignal({ open: panel.open, tab: panel.tab, view, hasWorkspace, owner });
  useEffect(() => { send({ type: "panel", signal }); }, [signal, scope, send]);
  useEffect(() => { setView("overview"); }, [botId]);

  // A live answer that chose the panel (the server said so over the stream) opens it on that view.  A restored history, an archive or an idle page never does.
  const { chooseTab, setOpen } = panel;
  const liveTurn = c.state === "sending" && !c.restoring && !c.archiveView;
  useEffect(() => {
    const onShow = (event: Event) => {
      const kind = liveEventKind((event as CustomEvent).detail, { botId, owner, hasWorkspace, live: liveTurn });
      if (!kind) return;
      setView(kind); chooseTab("workspace"); setOpen(true);
    };
    window.addEventListener("finbot:show-workspace", onShow);
    return () => window.removeEventListener("finbot:show-workspace", onShow);
  }, [botId, owner, hasWorkspace, liveTurn, chooseTab, setOpen]);

  const active = live.active;
  const key = activeKey(active);
  const onScreen = !active ? false : active.surface === "inline" || live.carry || signal === active.kind;
  const hint = heard && onScreen && heard.owner === key ? heard.hint : null;
  // Only the active, visible view publishes, and only under this line; the cleanup takes back this one hint and nothing else.
  useEffect(() => {
    if (!hint) return;
    return publishWorkspaceHint(botId, conversationId, hint);
  }, [hint, botId, conversationId]);

  const receiveHint = useCallback((owner: string, next: WorkspaceHint | null) => {
    const now = liveRef.current;
    const decision = acceptHint({ active: now.active, carry: now.carry, panelMounted: mounted.current }, owner, next);
    if (decision === "ignore") return;
    setHeard((prev) => {
      if (decision === "clear") return prev && prev.owner === owner ? null : prev;
      if (prev && prev.owner === owner && hintKey(prev.hint) === hintKey(next)) return prev;
      return { owner, hint: next as WorkspaceHint };
    });
  }, []);

  const registerInline = useCallback((viewId: string, kind: WorkspaceKind, el: HTMLElement) => {
    cards.current.set(viewId, el);
    // The current reference of a fresh answer or a restore is the newest card AND the card of the thread's real last assistant message: an old card
    // with a newer ordinary answer after it is not implicit context.  (Using a card by hand, `activate`, does not come through here.)
    const latest = isLatest(el, [...cards.current.values()]) && ownsLastAnswer(messagesRef.current, viewId);
    send({ type: "inline-seen", viewId, kind, latest });
    return () => { if (cards.current.get(viewId) === el) cards.current.delete(viewId); send({ type: "inline-gone", viewId }); };
  }, [send]);
  const activate = useCallback((target: DeskTarget, selection?: string | null) => send({ type: "activate", target, selection }), [send]);
  const dismiss = useCallback(() => { send({ type: "dismiss" }); setHeard(null); }, [send]);
  const bringBack = useCallback(() => { send({ type: "carry" }); setOpen(false); }, [send, setOpen]);
  const mountPanelCard = useCallback(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const expand = useCallback((from: DeskTarget) => {
    if (!hasWorkspace) return;
    send({ type: "expand", kind: from.kind, from });
    setView(from.kind); chooseTab("workspace"); setOpen(true);
  }, [hasWorkspace, send, chooseTab, setOpen]);
  const toggleWorkspace = useCallback(() => {
    if (panel.open && panel.tab === "workspace") { setOpen(false); return; }
    chooseTab("workspace"); setOpen(true);
  }, [panel.open, panel.tab, chooseTab, setOpen]);

  const value = useMemo<DeskApi>(() => ({
    owner, hasWorkspace, view, setView, active, selection: live.selection, carry: live.carry, hint,
    registerInline, activate, expand, receiveHint, mountPanelCard, dismiss, bringBack, toggleWorkspace,
  }), [owner, hasWorkspace, view, active, live.selection, live.carry, hint, registerInline, activate, expand, receiveHint, mountPanelCard, dismiss, bringBack, toggleWorkspace]);
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

type DistributiveOmit<T, K extends PropertyKey> = T extends unknown ? Omit<T, K> : never;

function useKindLabel() {
  const { t } = useLocale();
  return (kind: WorkspaceKind) => kind === "routines" ? t("任务") : kind === "portfolio" ? t("持仓") : t("记忆");
}

function CardSlot({ kind, surface, target, owner }: { kind: WorkspaceKind; surface: "inline" | "panel"; target: DeskTarget; owner: string }) {
  const d = useDeskOptional() as DeskApi;
  const { activate, expand, receiveHint } = d;
  const isActive = Boolean(d.active) && activeKey(d.active) === owner;
  const onSelect = useCallback((id: string | null) => activate(target, id), [activate, target]);
  const onActivate = useCallback(() => activate(target), [activate, target]);
  const onExpand = useCallback(() => (surface === "inline" ? expand(target) : undefined), [surface, expand, target]);
  const onHint = useCallback((hint: WorkspaceHint | null) => receiveHint(owner, hint), [receiveHint, owner]);
  return <Suspense fallback={<SkeletonCard />}>
    <DeskCard kind={kind} surface={surface} active={isActive} selection={isActive ? d.selection : null} onSelect={onSelect} onActivate={onActivate} onExpand={onExpand} onHint={onHint} />
  </Suspense>;
}

/** A live view under an assistant answer.  Which answer's card is the conversation's current reference is the desk's to say. */
export function DeskInline({ kind, viewId }: { kind: WorkspaceKind; viewId: string }) {
  const { t } = useLocale(), d = useDeskOptional();
  const el = useRef<HTMLElement>(null);
  const valid = Boolean(d?.owner) && isDeskKind(kind) && typeof viewId === "string" && viewId !== "";
  const register = d?.registerInline;
  useEffect(() => {
    if (!valid || !register || !el.current) return;
    return register(viewId, kind, el.current);
  }, [valid, register, viewId, kind]);
  const target = useMemo<DeskTarget>(() => ({ surface: "inline", viewId, kind }), [viewId, kind]);
  if (!d || !valid) return null;
  const owner = `inline:${viewId}`, isActive = activeKey(d.active) === owner;
  // The card draws its own active state (its `active` prop); this wrapper adds only the caption, no second outline.
  return <section ref={el} data-testid="desk-inline" data-kind={kind} data-active={isActive || undefined} aria-label={t("实时视图")} className="mt-3 min-w-0">
    {isActive && <p data-testid="desk-reference" className="px-1 pb-1 text-caption text-muted-foreground">{t("当前对话参考")}</p>}
    <OptionalChunk><CardSlot kind={kind} surface="inline" target={target} owner={owner} /></OptionalChunk>
  </section>;
}

function PanelCard({ kind, botId }: { kind: WorkspaceKind; botId: string | null }) {
  const d = useDeskOptional() as DeskApi;
  const mount = d.mountPanelCard;
  // Before the card's own effects (layout effects run first): a card that is gone cannot clear a context brought back from it.
  useLayoutEffect(() => mount(), [mount]);
  const target = useMemo<DeskTarget>(() => ({ surface: "panel", kind }), [kind]);
  return <OptionalChunk><CardSlot key={`${botId ?? ""}:${kind}`} kind={kind} surface="panel" target={target} owner="panel" /></OptionalChunk>;
}

/**
 * The 工作区 tab's body for the owner: 概览 (the bot's home, untouched, as `children`) and the live views 任务 / 持仓 / 记忆.  For a guest, or
 * a page with no desk, it is just `children`.
 */
export function DeskPanel({ children }: { children?: ReactNode }) {
  const { t } = useLocale(), d = useDeskOptional(), c = useChat(), phone = usePhone();
  if (!d || !d.owner) return <>{children}</>;
  const views: { view: DeskView; text: string }[] = [{ view: "overview", text: t("概览") }, { view: "routines", text: t("任务") }, { view: "portfolio", text: t("持仓") }, { view: "memory", text: t("记忆") }];
  const kind = isDeskKind(d.view) ? d.view : null;
  const canBringBack = Boolean(kind && d.active?.surface === "panel" && d.active.kind === kind && d.hint);
  // A chat with no bot has no bot home: 概览 then says where the live views are.  The view's own card carries its title and 「实时」 label, so none is repeated here.
  const overview = children ?? <p data-testid="desk-overview-empty" className="px-1 py-6 text-small text-muted-foreground">{t("在上方选择任务、持仓或记忆，查看实时数据。")}</p>;
  return <div data-testid="desk-panel" className="flex min-w-0 flex-col gap-3">
    <div className="flex min-w-0 items-center gap-2">
      <nav aria-label={t("工作区视图")} className="flex min-w-0 flex-1 gap-1 overflow-x-auto px-1 py-0.5">
        {views.map((item) => <button key={item.view} type="button" data-testid={`desk-view-${item.view}`} aria-pressed={d.view === item.view} onClick={() => d.setView(item.view)}
          className="inline-flex h-8 shrink-0 items-center whitespace-nowrap rounded-sm px-3 text-small text-muted-foreground outline-none hover:bg-accent hover:text-ink focus-visible:ring-2 focus-visible:ring-ring aria-pressed:bg-accent aria-pressed:text-ink max-lg:h-11">{item.text}</button>)}
      </nav>
      {phone && canBringBack && <button type="button" data-testid="desk-bring-back" onClick={d.bringBack} title={t("关上抽屉后，这个视图的选择仍会随下一条消息一起发送")}
        className="inline-flex min-h-11 shrink-0 items-center whitespace-nowrap rounded-sm border border-line px-3 text-small text-ink outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring">{t("带回对话")}</button>}
    </div>
    {kind ? <PanelCard kind={kind} botId={c.bot?.id ?? null} /> : overview}
  </div>;
}

/** The compact chip above the composer: which live view the next message carries, which row is selected, and when the data was read.  It can be removed. */
export function DeskIndicator() {
  const { t } = useLocale(), d = useDeskOptional(), label = useKindLabel();
  if (!d || !d.owner || !d.active || !d.hint) return null;
  const info = chipInfo({ active: d.active, hint: d.hint, selection: d.selection, carry: d.carry });
  if (!info) return null;
  // 「任务 · 实时 14:57 · 已选第 2 项」: the time is the data read's (24-hour, the reader's zone); a context brought back from the panel says 读取于 instead of 实时.
  const parts = [label(info.kind), `${info.live ? t("实时") : t("读取于")}${info.asOf ? ` ${info.asOf}` : ""}`];
  if (info.number !== null) parts.push(t("已选第 {n} 项").replace("{n}", String(info.number)));
  const text = parts.join(" · ");
  return <div className="mx-auto w-full max-w-[760px] px-4 pb-2 lg:px-6">
    <div data-testid="desk-chip" role="status" title={text} className="inline-flex max-w-full items-center gap-1 rounded-full border border-line bg-sunken py-0.5 pl-3 pr-1 text-small text-ink-2">
      <span className="min-w-0 truncate">{t("附带")} {text}</span>
      <button type="button" data-testid="desk-chip-clear" onClick={d.dismiss} aria-label={t("移除对话上下文")} title={t("移除对话上下文")}
        className="inline-flex size-7 shrink-0 items-center justify-center rounded-full text-muted-foreground outline-none hover:bg-accent hover:text-ink focus-visible:ring-2 focus-visible:ring-ring max-lg:size-11 [&_svg]:size-3.5"><X aria-hidden="true" /></button>
    </div>
  </div>;
}

/** The header's own button for the workspace: one click opens the panel on 工作区 (the owner's pages that have one), another folds it. */
export function DeskButton({ className }: { className: string }) {
  const { t } = useLocale(), d = useDeskOptional(), panel = usePanel();
  if (!d || !d.owner || !d.hasWorkspace) return null;
  const shown = panel.open && panel.tab === "workspace", text = shown ? t("收起工作区") : t("打开工作区");
  return <button type="button" data-testid="desk-toggle" className={`${className} aria-expanded:bg-accent aria-expanded:text-ink`} aria-expanded={shown} aria-controls="chat-panel" aria-label={text} title={text} onClick={d.toggleWorkspace}><LayoutDashboard aria-hidden="true" /></button>;
}
