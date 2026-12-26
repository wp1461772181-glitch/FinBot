import { Suspense, lazy, useEffect, useRef, useState, useSyncExternalStore, type RefObject } from "react";
import { useLocation, useNavigate } from "react-router";
import { Quote, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { isPaletteShortcut } from "@/components/command/command-events";
import { OptionalChunk } from "../../OptionalChunk";
import { ApiError, getChatMode } from "../../api/base";
import { fetchHistoryTurn, type HistoryHit } from "../../api/history-search";
import type { ReplyQuote } from "../../api/conversations";
import { chatIdentityKeys } from "../../chat-identity.mjs";
import { answerQuote, hitSnippetQuote, quoteStillWanted, turnFromMessages } from "../../history-quote.mjs";
import { jumpStep, newJump, pathVerdict } from "../../history-jump.mjs";
import { historyJumpStore } from "../../history-jump-store.mjs";
import { hitKey } from "../../history-search.mjs";
import { paths } from "../../routes.mjs";
import { useLocale } from "../../i18n";
import { useChat } from "./ChatSessionProvider";
import { fileLine } from "./attachment-drafts";
import { addReplyQuote } from "./reply-drafts";
import { HISTORY_JUMP_EVENT, HISTORY_SEARCH_EVENT } from "./history-search-events";

const HistorySearchDialog = lazy(() => import("./HistorySearchDialog"));

/** The signed-in owner's id, to notice a login change while a quote is being fetched ("" when not personal). */
function quoteOwner(): string {
  try { return window.localStorage.getItem(chatIdentityKeys.mode) === "personal" ? window.localStorage.getItem(chatIdentityKeys.personal) ?? "" : ""; } catch { return ""; }
}
const quoteFailure = (result: "duplicate" | "full" | "long") => result === "duplicate" ? "这段已经引用过了。" : result === "full" ? "最多引用 10 条。" : "引用的内容太长了：合计最多 40000 字。";

/**
 * 搜索历史 on the chat page (owner only): the dialog (header button, Cmd/Ctrl+K), the jump from a hit to its turn in the thread, and 引用追问.
 * The jump is a small state machine over what the session shows (history-jump.mjs); it uses the session as it is (loadEarlier, the bot's route, openConversation)
 * and stops when the owner goes elsewhere.  A quote goes into the same structured basket as the chat's own quotes (reply-drafts): nothing is sent.
 */
export function HistorySearch({ draftBox }: { draftBox: RefObject<HTMLTextAreaElement | null> }) {
  const { t } = useLocale(), c = useChat(), cRef = useRef(c); cRef.current = c;
  const owner = getChatMode() === "personal";
  const location = useLocation(), navigate = useNavigate();
  const snap = useSyncExternalStore(historyJumpStore.subscribe, historyJumpStore.get);
  const [open, setOpen] = useState(false), [used, setUsed] = useState(false), [quoting, setQuoting] = useState<string | null>(null), [quoteError, setQuoteError] = useState("");
  const [tick, setTick] = useState(0), token = useRef(0), draftAfterClose = useRef(false), fetching = useRef<AbortController | null>(null);
  const openRef = useRef(false); openRef.current = open;
  // Every way of closing the dialog (button, Esc, Cmd/Ctrl+K) goes through here: a quote still being fetched is dropped.
  const show = (next: boolean) => { if (next) setUsed(true); else { token.current++; fetching.current?.abort(); } openRef.current = next; setOpen(next); };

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

  // A quote is asked for at one place (line, conversation, login) and the reply is dropped if the owner is somewhere else when it arrives.
  const asking = () => ({ line: fileLine(cRef.current.bot), conversationId: cRef.current.conversationId, token: ++token.current, owner: quoteOwner() });
  const stillWanted = (asked: ReturnType<typeof asking>) => {
    const now = cRef.current;
    return getChatMode() === "personal" && quoteStillWanted(asked, { line: fileLine(now.bot), conversationId: now.conversationId, token: token.current, owner: quoteOwner() });
  };
  const put = (quote: ReplyQuote) => addReplyQuote(fileLine(cRef.current.bot), quote);
  /** A quote result from the dialog: added closes the dialog and the draft box takes the focus; anything else says why in the dialog. */
  function settle(result: ReturnType<typeof put>) {
    if (result !== "added") { setQuoteError(quoteFailure(result)); return; }
    historyJumpStore.setNotice("quote-added"); draftAfterClose.current = true; show(false);
  }

  /** The hit's snippet exactly as the search returned it (no part of it is cut), with its origin. */
  function quoteSnippet(hit: HistoryHit) {
    if (quoting) return;
    setQuoteError("");
    const quote = hitSnippetQuote(hit);
    if (!quote) { setQuoteError("这条记录没有可引用的文字。"); return; }
    settle(put(quote));
  }
  /** The whole original answer of the hit's turn, fetched.  Never cut: an answer over the limit is refused with the way out named. */
  async function quoteAnswer(hit: HistoryHit) {
    if (quoting) return;
    const asked = asking(), ctl = new AbortController(); fetching.current = ctl;
    setQuoting(hitKey(hit)); setQuoteError("");
    try {
      const turn = await fetchHistoryTurn(hit.turnId, hit.conversationId, ctl.signal);
      if (!stillWanted(asked)) { if (token.current === asked.token) setQuoteError("你已切换对话，引用没有加入。"); return; }
      const built = answerQuote({ answer: turn.answer, turnId: hit.turnId, conversationId: hit.conversationId });
      if (!built.ok) { setQuoteError(built.reason === "long" ? "这条回答超过 40000 字，放不下。可以引用匹配片段，或在原对话里选取需要的部分。" : "这一轮没有可引用的回答。可以引用匹配片段。"); return; }
      settle(put(built.quote));
    } catch (e) {
      if (token.current === asked.token) setQuoteError(e instanceof ApiError ? e.message : "没能读取这一轮，请稍后重试。");
    } finally { if (fetching.current === ctl) fetching.current = null; setQuoting(null); }
  }
  /** The original answer on the page: already loaded, so nothing is fetched.  Goes into the same basket; a long answer is refused, not cut. */
  function quoteLoaded() {
    const focus = snap.focus, turn = focus && turnFromMessages(c.messages, focus.turnId); if (!focus || !turn) return;
    const built = answerQuote({ answer: turn.answer, turnId: focus.turnId, conversationId: focus.conversationId });
    historyJumpStore.setNotice(built.ok ? `quote-${put(built.quote)}` : built.reason === "long" ? "quote-answer-long" : "quote-answer-empty");
    if (built.ok) draftBox.current?.focus();
  }
  const closeFocus = (event: Event) => { if (!draftAfterClose.current) return; draftAfterClose.current = false; event.preventDefault(); const box = draftBox.current; if (box) { box.focus(); box.setSelectionRange(box.value.length, box.value.length); } };

  if (!owner) return null;
  const canQuote = Boolean(snap.focus && snap.focus.conversationId === c.conversationId && turnFromMessages(c.messages, snap.focus.turnId));
  const notice = noticeText(snap.notice, t);
  return <>
    {(snap.jump || canQuote || notice) && <div className="pointer-events-none fixed inset-x-0 top-[4.5rem] z-30 flex justify-center px-4">
      <div data-testid="history-jump-bar" className="pointer-events-auto flex max-w-[560px] flex-wrap items-center gap-2 rounded-md border border-line bg-popover px-3 py-2 text-small text-ink shadow-md">
        <span role="status" className="min-w-0 flex-1">{snap.jump ? t("正在定位原对话…") : notice || t("已定位到这一轮")}</span>
        {canQuote && !snap.jump && <Button type="button" variant="outline" size="sm" data-testid="quote-original" onClick={quoteLoaded}><Quote aria-hidden="true" />{t("引用整条回答")}</Button>}
        <button type="button" aria-label={t("关闭提示")} title={t("关闭提示")} onClick={() => historyJumpStore.clear()} className="inline-flex size-9 items-center justify-center rounded-sm text-muted-foreground outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"><X aria-hidden="true" className="size-4" /></button>
      </div>
    </div>}
    {used && <OptionalChunk><Suspense fallback={null}><HistorySearchDialog open={open} onOpenChange={show} onJump={jumpTo} onQuoteSnippet={quoteSnippet} onQuoteAnswer={hit => void quoteAnswer(hit)} quoting={quoting} quoteError={quoteError} onCloseFocus={closeFocus} /></Suspense></OptionalChunk>}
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
    case "quote-added": return t("已加入引用，补充问题后再发送。");
    case "quote-duplicate": return t("这段已经引用过了。");
    case "quote-full": return t("最多引用 10 条。");
    case "quote-long": return t("引用的内容太长了：合计最多 40000 字。");
    case "quote-answer-long": return t("这条回答超过 40000 字，放不下。请在原对话里选取需要的部分再引用。");
    case "quote-answer-empty": return t("这一轮没有可引用的回答。");
    case "jump-missing": return t("没有在这条对话里找到那一轮，它可能已被删除。");
    case "jump-no-progress": return t("更早的记录加载不出来，没能定位到那一轮。");
    case "jump-busy": return t("正在回答，暂时不能切换。回答结束后再试一次。");
    case "jump-timeout": case "jump-limit": return t("定位用时太长，已停止。可以再试一次。");
    default: return "";
  }
}
