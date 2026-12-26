import { Suspense, lazy, useEffect, useRef, useState, useSyncExternalStore, type RefObject } from "react";
import { useLocation, useNavigate } from "react-router";
import { Quote, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { isPaletteShortcut } from "@/components/command/command-events";
import { OptionalChunk } from "../../OptionalChunk";
import { ApiError, getChatMode } from "../../api/base";
import { fetchHistoryTurn, type HistoryHit, type HistoryTurn } from "../../api/history-search";
import { quoteIntoDraft, quoteStillWanted, turnFromMessages } from "../../history-quote.mjs";
import { jumpStep, newJump, pathVerdict } from "../../history-jump.mjs";
import { historyJumpStore } from "../../history-jump-store.mjs";
import { hitKey } from "../../history-search.mjs";
import { paths } from "../../routes.mjs";
import { formatDateTime, useLocale } from "../../i18n";
import { useChat } from "./ChatSessionProvider";
import { HISTORY_JUMP_EVENT, HISTORY_SEARCH_EVENT } from "./history-search-events";

const HistorySearchDialog = lazy(() => import("./HistorySearchDialog"));

/**
 * 搜索历史 on the chat page (owner only): the dialog (header button, Cmd/Ctrl+K), the jump from a hit to its turn in the thread, and 引用追问.
 * The jump is a small state machine over what the session shows (history-jump.mjs); it uses the session as it is (loadEarlier, the bot's route, openConversation)
 * and stops when the owner goes elsewhere.  A quote only ever lands in the draft: nothing is sent.
 */
export function HistorySearch({ draftBox }: { draftBox: RefObject<HTMLTextAreaElement | null> }) {
  const { t, locale } = useLocale(), c = useChat(), cRef = useRef(c); cRef.current = c;
  const owner = getChatMode() === "personal";
  const location = useLocation(), navigate = useNavigate();
  const snap = useSyncExternalStore(historyJumpStore.subscribe, historyJumpStore.get);
  const [open, setOpen] = useState(false), [used, setUsed] = useState(false), [quoting, setQuoting] = useState<string | null>(null), [quoteError, setQuoteError] = useState("");
  const [tick, setTick] = useState(0), token = useRef(0), draftAfterClose = useRef(false);
  const openRef = useRef(false); openRef.current = open;
  // Every way of closing the dialog (button, Esc, Cmd/Ctrl+K) goes through here: a quote still being fetched is dropped.
  const show = (next: boolean) => { if (next) setUsed(true); else token.current++; openRef.current = next; setOpen(next); };

  // The entry: the header button's event, and Cmd/Ctrl+K (taken from the command palette while this page is open: it is still in the sidebar).
  useEffect(() => {
    if (!owner) return;
    const onEvent = () => show(true);
    const onKey = (event: KeyboardEvent) => { if (!isPaletteShortcut(event)) return; event.preventDefault(); event.stopImmediatePropagation(); show(!openRef.current); };
    window.addEventListener(HISTORY_SEARCH_EVENT, onEvent); window.addEventListener("keydown", onKey, true);
    return () => { window.removeEventListener(HISTORY_SEARCH_EVENT, onEvent); window.removeEventListener("keydown", onKey, true); };
  }, [owner]); // eslint-disable-line react-hooks/exhaustive-deps

  // The jump.  A pause in events (a request that never answers) is still noticed: a clock looks again while a jump is on.
  const jumping = Boolean(snap.jump);
  useEffect(() => { if (!jumping) return; const id = window.setInterval(() => setTick(n => n + 1), 500); return () => window.clearInterval(id); }, [jumping]);
  useEffect(() => {
    const jump = snap.jump; if (!jump) return;
    const verdict = pathVerdict(jump, location.pathname);
    if (verdict === "cancel") { historyJumpStore.clear(); return; }
    if (verdict === "arrived" && !jump.arrived) { historyJumpStore.patch({ arrived: true }); return; }
    const step = jumpStep(jump, { botId: c.bot?.id ?? null, conversationId: c.conversationId, messages: c.messages, historyHasMore: c.historyHasMore, loadingEarlier: c.loadingEarlier, restoring: c.restoring, sending: c.state === "sending", archive: Boolean(c.archiveView) }, Date.now());
    if (step.kind === "cancel") { historyJumpStore.clear(); return; }
    if (step.kind === "stop") { historyJumpStore.end(`jump-${step.reason}`); return; }
    // Only a patch that changes something is written: writing the same values again would wake this effect again.
    if (step.patch && Object.entries(step.patch).some(([key, value]) => (jump as Record<string, unknown>)[key] !== value)) historyJumpStore.patch(step.patch);
    if (step.kind === "open") void c.openConversation(jump.conversationId);
    else if (step.kind === "load") void c.loadEarlier();
    else if (step.kind === "found") {
      historyJumpStore.land({ turnId: jump.turnId, conversationId: jump.conversationId, createdAt: jump.createdAt, title: jump.title });
      const { turnId } = jump;
      // Two frames: the older messages are laid out before the scroll.
      requestAnimationFrame(() => requestAnimationFrame(() => focusTurn(cRef.current.messages, turnId)));
    }
  }, [snap.jump, location.pathname, c.messages, c.conversationId, c.bot?.id, c.restoring, c.loadingEarlier, c.historyHasMore, c.state, c.archiveView, tick]); // eslint-disable-line react-hooks/exhaustive-deps
  // The landing mark goes when the conversation changes.
  useEffect(() => { const f = historyJumpStore.get().focus; if (f && f.conversationId !== c.conversationId) historyJumpStore.clearFocus(); }, [c.conversationId]);

  function jumpTo(hit: HistoryHit) {
    const here = location.pathname;
    const path = hit.botId ? (c.bot?.id === hit.botId ? here : paths.chat(hit.botId)) : (!c.bot && c.conversationId === hit.conversationId ? here : paths.chatConversation(hit.conversationId));
    historyJumpStore.start({ ...newJump(hit, { path, now: Date.now() }), startPath: here });
    show(false);
    if (path !== here) navigate(path);
  }

  // A memory reference under an answer asks for the same jump a search hit makes (never sends or edits anything).
  const jumpRef = useRef(jumpTo); jumpRef.current = jumpTo;
  useEffect(() => {
    if (!owner) return;
    const onJump = (event: Event) => {
      const hit = (event as CustomEvent<HistoryHit>).detail;
      if (hit && typeof hit.conversationId === "string" && typeof hit.turnId === "string") jumpRef.current(hit);
    };
    window.addEventListener(HISTORY_JUMP_EVENT, onJump);
    return () => window.removeEventListener(HISTORY_JUMP_EVENT, onJump);
  }, [owner]);

  /**
   * Write a turn into the draft after what the owner has already typed.  Only when the owner is still where the quote was asked for ("gone" otherwise).
   * The draft is left as it is ("full") when the quote would not fit with room left for a follow-up.
   */
  function insert(turn: HistoryTurn, meta: { botName: string; title: string; createdAt: string }, asked: { line: string; conversationId: string | null; token: number }): "added" | "gone" | "full" {
    const now = cRef.current;
    if (!quoteStillWanted(asked, { line: now.bot?.id ?? "local", conversationId: now.conversationId, token: token.current })) return "gone";
    const when = turn.createdAt || meta.createdAt;
    const built = quoteIntoDraft(now.draft, { question: turn.question, answer: turn.answer, when: when ? formatDateTime(when, locale) : "", label: [meta.botName, meta.title.slice(0, 60)].filter(Boolean).join(" · "), sources: turn.sources });
    if (!built.ok) return "full";
    now.setDraft(built.draft);
    historyJumpStore.setNotice(built.truncated ? "quote-cut" : "quote-added");
    return "added";
  }
  const asking = () => ({ line: c.bot?.id ?? "local", conversationId: c.conversationId, token: ++token.current });

  async function quoteHit(hit: HistoryHit, botName: string) {
    if (quoting) return;
    const asked = asking();
    setQuoting(hitKey(hit)); setQuoteError("");
    try {
      const turn = await fetchHistoryTurn(hit.turnId, hit.conversationId);
      const done = insert(turn, { botName, title: hit.title, createdAt: hit.createdAt }, asked);
      if (done === "gone") { if (token.current === asked.token) setQuoteError("你已切换对话，引用没有加入。"); return; }
      if (done === "full") { setQuoteError("输入框里的内容太多，放不下引用。请先删减一些内容，再试一次。"); return; }
      draftAfterClose.current = true; setOpen(false);
    } catch (e) { setQuoteError(e instanceof ApiError ? e.message : "没能读取这一轮，请稍后重试。"); }
    finally { setQuoting(null); }
  }
  /** The original answer on the page: its question, answer and citations are already loaded, so nothing is fetched. */
  function quoteLoaded() {
    const focus = snap.focus, turn = focus && turnFromMessages(c.messages, focus.turnId); if (!focus || !turn) return;
    if (insert(turn, { botName: c.bot?.name ?? "", title: focus.title, createdAt: focus.createdAt }, asking()) === "full") historyJumpStore.setNotice("quote-full");
    draftBox.current?.focus();
  }
  const closeFocus = (event: Event) => { if (!draftAfterClose.current) return; draftAfterClose.current = false; event.preventDefault(); const box = draftBox.current; if (box) { box.focus(); box.setSelectionRange(box.value.length, box.value.length); } };

  if (!owner) return null;
  const canQuote = Boolean(snap.focus && snap.focus.conversationId === c.conversationId && turnFromMessages(c.messages, snap.focus.turnId));
  const notice = noticeText(snap.notice, t);
  return <>
    {(snap.jump || canQuote || notice) && <div className="pointer-events-none fixed inset-x-0 top-[4.5rem] z-30 flex justify-center px-4">
      <div data-testid="history-jump-bar" className="pointer-events-auto flex max-w-[560px] flex-wrap items-center gap-2 rounded-md border border-line bg-popover px-3 py-2 text-small text-ink shadow-md">
        <span role="status" className="min-w-0 flex-1">{snap.jump ? t("正在定位原对话…") : notice || t("已定位到这一轮")}</span>
        {canQuote && !snap.jump && <Button type="button" variant="outline" size="sm" data-testid="quote-original" onClick={quoteLoaded}><Quote aria-hidden="true" />{t("引用追问")}</Button>}
        <button type="button" aria-label={t("关闭提示")} title={t("关闭提示")} onClick={() => historyJumpStore.clear()} className="inline-flex size-9 items-center justify-center rounded-sm text-muted-foreground outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"><X aria-hidden="true" className="size-4" /></button>
      </div>
    </div>}
    {used && <OptionalChunk><Suspense fallback={null}><HistorySearchDialog open={open} onOpenChange={show} onJump={jumpTo} onQuote={(hit, name) => void quoteHit(hit, name)} quoting={quoting} quoteError={quoteError} onCloseFocus={closeFocus} /></Suspense></OptionalChunk>}
  </>;
}

/** Scroll the turn's opening message into view, give it focus and a short flash (the 目录's flash). */
function focusTurn(messages: { turn_id?: string; role: string }[], turnId: string) {
  const user = messages.findIndex(m => m.turn_id === turnId && m.role === "user"), index = user !== -1 ? user : messages.findIndex(m => m.turn_id === turnId);
  const el = index === -1 ? null : document.getElementById(`chat-message-${index}`);
  if (!el) return;
  el.scrollIntoView({ block: "start" });
  if (el.tabIndex < 0) el.tabIndex = -1;
  el.focus({ preventScroll: true });
  el.dataset.flash = ""; window.setTimeout(() => el.removeAttribute("data-flash"), 1800);
}

function noticeText(code: string, t: (text: string) => string): string {
  switch (code) {
    case "quote-added": return t("引用已加入输入框，可以编辑后再发送。");
    case "quote-cut": return t("引用过长，已截断。完整内容请在原对话里查看。引用已加入输入框，可以编辑后再发送。");
    case "quote-full": return t("输入框里的内容太多，放不下引用。请先删减一些内容，再试一次。");
    case "jump-missing": return t("没有在这条对话里找到那一轮，它可能已被删除。");
    case "jump-no-progress": return t("更早的记录加载不出来，没能定位到那一轮。");
    case "jump-busy": return t("正在回答，暂时不能切换。回答结束后再试一次。");
    case "jump-timeout": case "jump-limit": return t("定位用时太长，已停止。可以再试一次。");
    default: return "";
  }
}
