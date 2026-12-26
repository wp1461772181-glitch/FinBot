import { useEffect, useLayoutEffect, useRef, useState, type ChangeEvent, type ClipboardEvent, type DragEvent, type KeyboardEvent as ReactKeyboardEvent, type RefObject } from "react";
import { ArrowUp, ChevronUp, Hand, Paperclip, Square } from "lucide-react";
import { ATTACHMENT_ACCEPT, ATTACHMENT_MAX_BYTES, ATTACHMENTS_PER_MESSAGE } from "../../api/attachments";
import { PendingChips, type PendingFile } from "./AttachmentChips";
import { attachmentDrafts, fileLine, useLineFiles } from "./attachment-drafts";
import { useDraftWarning } from "./draft-warning";
import { isLostFile } from "../../attachment-drafts.mjs";
import { useReplyDraft } from "./reply-drafts";
import { ReplyChips } from "./ReplyQuotes";
import { useResearchLanding } from "./ResearchActions";
import { ReplySelectionButton } from "./ReplySelection";
import { notify } from "@/components/state/notify";
import { useDelayedFlag } from "@/components/state/Skeleton";
import { GuestComposerNotice } from "@/components/GuestComposerNotice";
import { listSkills, type Skill } from "../../api/skills-core";
import { getChatMode } from "../../api/base";
import { type Bot } from "../../api/bots";
import { composerKeyAction } from "../../composer-keys.mjs";
import { isActiveClarification, isSideCard } from "../../chat-clarification.mjs";
import { toolLabel } from "../../agent-tool-labels.mjs";
import { announcement, isOffline, runningTool, turnSignal } from "../../turn-signals.mjs";
import { useBackendDown } from "@/components/state/connectivity-store";
import { slashMatches } from "../../skill-items.mjs";
import { useLocale, colon } from "../../i18n";
import { ContextMeter } from "./ContextMeter";
import { ModelEffortPicker } from "./ModelEffortPicker";
import { useChat } from "./ChatSessionProvider";
import { TurnControls } from "./TurnControls";
import { focusWaitingCard } from "./approval-focus";
import { inputBlocked, landHandoff, takeFocus } from "./handoff-intent";
import { HANDOFF } from "../../handoff.mjs";

/** The input box grows with what is typed, up to this share of the viewport height, then scrolls inside. */
const MAX_HEIGHT_SHARE = 0.4;

export function Composer({ bot, draftBox, onBotChanged }: { bot?: Bot | null; draftBox: RefObject<HTMLTextAreaElement | null>; onBotChanged?: () => void }) {
  const { t } = useLocale(), c = useChat(), mode = getChatMode();
  const form = useRef<HTMLFormElement>(null);
  // True between compositionstart and compositionend (an input method is building a candidate).  Enter then belongs to it.
  const composing = useRef(false);
  useLayoutEffect(() => {
    const box = draftBox.current; if (!box) return;
    box.style.height = "auto";
    box.style.height = `${Math.min(box.scrollHeight, Math.round(window.innerHeight * MAX_HEIGHT_SHARE))}px`;
  }, [c.draft, draftBox]);
  // This line is mounted: typing is accepted again (into this line: until now the composer of the line that was left refused it, see handoff-intent.ts).
  // The page is mounted before the session has moved to this bot's line (a layout effect of the page does that, before the first paint): only on the
  // line that belongs to the bot does the box count as landed.  After a switch made with the pointer the box takes the focus in that same beat;
  // after a choice in the phone's drawer once the avatar's exit is over (the drawer is still handing the focus back); a keyboard switch leaves the
  // focus on the sidebar row.  The box can be typed in while the line's history is still on its way (design 6.7: content does not wait): only sending
  // is held back (the send button and Enter), and a draft belongs to its line, not to the history.
  const lineReady = !bot || c.bot?.id === bot.id;
  useResearchLanding(bot, lineReady, draftBox);   // a draft handed over from the dossier page lands in the default bot's box
  useLayoutEffect(() => {
    if (!lineReady) return;
    landHandoff(bot?.id ?? null);
    const intent = takeFocus(bot?.id ?? null);
    if (!intent) return;
    // (a line with a turn running has a disabled box: nothing to focus until the turn is over, and then it is the reader's to click)
    const focus = () => { const box = draftBox.current; if (box && !box.disabled && document.activeElement !== box) box.focus({ preventScroll: true }); };
    if (intent.source !== "drawer") { focus(); return; }
    const timer = window.setTimeout(focus, Math.max(0, (intent.at + HANDOFF.SWAP) * 1000 - performance.now()));
    return () => window.clearTimeout(timer);
  }, [lineReady]); // eslint-disable-line react-hooks/exhaustive-deps
  // The "/" menu: a draft like "/财" (no space yet) lists the bot's matching enabled skills, its usual ones first.
  const [skillList, setSkillList] = useState<Skill[] | null>(null), [pickIndex, setPickIndex] = useState(0), [pickClosed, setPickClosed] = useState(false);
  const slashActive = Boolean(bot) && mode === "personal" && c.draft.startsWith("/") && !/\s/.test(c.draft);
  useEffect(() => { if (!slashActive || skillList) return; let live = true; listSkills().then(d => { if (live) setSkillList(d.skills); }).catch(() => { if (live) setSkillList([]); }); return () => { live = false; }; }, [slashActive, skillList]);
  const slashItems = slashActive && !pickClosed ? slashMatches(skillList ?? [], c.draft, bot?.skills ?? []) : [];
  useEffect(() => { setPickIndex(0); setPickClosed(false); }, [c.draft]);
  const current = Math.min(pickIndex, Math.max(0, slashItems.length - 1));
  function pickSkill(skill: Skill) { c.setDraft(`/${skill.name} `); draftBox.current?.focus(); }
  // The files of the message being written, kept per bot line in a store that outlives this composer (attachment-drafts.ts): each is uploaded at once
  // and sent with the message by its id.  Another bot's line shows its own files; an upload that ends after the switch lands in its own line.
  const [dragging, setDragging] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const line = fileLine(bot);
  const files = useLineFiles(line);
  const readyFiles = files.filter(f => f.state === "ready" && f.item).map(f => f.item!);
  const uploading = files.some(f => f.state === "uploading");
  // Files a reload found unfinished or too old: the send waits until the reader adds them again or lets them go.
  const lost = files.filter(isLostFile);
  const shown = files.filter(f => !isLostFile(f)) as PendingFile[];
  const quotes = useReplyDraft(line);
  const draftsUnsaved = useDraftWarning() && mode === "personal";
  function addFiles(list: FileList | File[] | null) {
    const chosen = Array.from(list ?? []);
    if (!chosen.length) return;
    const room = ATTACHMENTS_PER_MESSAGE - files.filter(f => f.state === "uploading" || f.state === "ready").length;
    chosen.forEach((file, index) => {
      const tooMany = index >= room, tooBig = file.size > ATTACHMENT_MAX_BYTES;
      const refused = tooMany ? t("一条消息最多带 5 个文件。") : tooBig ? t("文件太大了：单个最多 10 MB。") : "";
      if (refused) notify.error(refused, { id: "composer:file" });
      attachmentDrafts.add(line, file, { refused, fallback: t("上传失败，请重试。"), onFail: message => notify.error(`${file.name}${colon()}${message}`, { id: "composer:file" }) });
    });
  }
  function removeFile(key: string) { attachmentDrafts.remove(line, key); }
  function onDrop(event: DragEvent<HTMLFormElement>) {
    if (!event.dataTransfer?.files?.length) return;
    event.preventDefault(); setDragging(false); addFiles(event.dataTransfer.files);
  }
  function onPaste(event: ClipboardEvent<HTMLTextAreaElement>) {
    const pasted = Array.from(event.clipboardData?.files ?? []);
    if (pasted.length) { event.preventDefault(); addFiles(pasted); }
  }
  function onKeyDown(event: ReactKeyboardEvent<HTMLTextAreaElement>) {
    const action = composerKeyAction({ key: event.key, shiftKey: event.shiftKey, isComposing: event.nativeEvent.isComposing, keyCode: event.keyCode }, { composing: composing.current, menuCount: slashItems.length });
    if (action === "none") return;
    event.preventDefault();
    if (action === "menu-next" || action === "menu-previous") setPickIndex(i => (i + (action === "menu-next" ? 1 : -1) + slashItems.length) % slashItems.length);
    else if (action === "menu-pick") pickSkill(slashItems[current]);
    else if (action === "menu-close") setPickClosed(true);
    else if ((c.draft.trim() || readyFiles.length) && !uploading && !lost.length && !c.restoring) form.current?.requestSubmit();
  }
  const sending = c.state === "sending" || c.state === "testing";
  // A history restore that drags on can be cancelled too; a quick one never flashes the stop button.
  const slowRestore = useDelayedFlag(c.restoring, 1200);
  const stoppable = sending || slowRestore;
  // The bot is waiting on a card in the thread (S9): a strip above the input says so and takes the reader to it.  The input stays usable: a typed line goes out as an ordinary message.
  const waitingCard = !c.archiveView && !c.restoring && c.verified && !sending && isActiveClarification(c.messages, c.messages.length - 1, false) && !isSideCard(c.messages[c.messages.length - 1]);
  const waitingName = bot?.name ?? t("模型");
  // The one status line for screen readers (design 6.9): what the bot is doing, said when the phase changes; the avatar itself is hidden from them.
  const backendDown = useBackendDown().down;
  const said = announcement({ phase: turnSignal({ chatState: c.state, messages: c.messages }).phase, waiting: waitingCard, offline: isOffline({ backendDown, chatState: c.state, messages: c.messages }), tool: runningTool(c.messages) });
  const saying = said ? `${waitingName} ${t(said.phrase)}${said.detail ? `${colon()}${t(toolLabel(said.detail))}` : ""}` : "";
  const sendDisabled = Boolean(c.archiveView) || c.restoring || !c.verified || (!c.draft.trim() && !readyFiles.length) || uploading || lost.length > 0 || c.state === "testing";
  const fine = typeof window !== "undefined" && window.matchMedia?.("(pointer: fine) and (min-width: 640px)").matches;
  const placeholder = sending && c.verified ? t("回答中也可以接着说…") : bot ? `${t("给")} ${bot.name} ${t("发消息…")}${fine ? ` · ${t("Enter 发送，Shift+Enter 换行")}` : ""}` : t(c.verified ? "给 Agent 发消息…" : "登录个人聊天后才能对话");

  if (!c.verified) return <div className="mx-auto w-full max-w-[760px] px-4 pb-4 lg:px-6"><GuestComposerNotice /></div>;
  if (c.archiveView) return <div className="mx-auto w-full max-w-[760px] px-4 pb-4 lg:px-6">
    <div data-slot="archive-composer" className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-line bg-surface px-4 py-3">
      <p className="text-body text-ink-2">{t("归档是只读的，不能在这里发消息。")}</p>
      <button type="button" data-testid="return-live" onClick={c.returnLive} className="inline-flex h-9 items-center rounded-sm bg-primary px-4 text-body font-medium text-primary-foreground outline-none hover:bg-primary/90 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2">{t("返回当前对话")}</button>
    </div>
  </div>;
  return <div className="mx-auto w-full max-w-[760px] px-4 pb-[max(1rem,env(safe-area-inset-bottom))] lg:px-6">
    <div role="status" aria-live="polite" data-testid="bot-status" className="sr-only">{saying}</div>
    {waitingCard && <button type="button" data-testid="waiting-strip" onClick={() => void focusWaitingCard()} className="material-action mb-2 flex min-h-11 w-full items-center gap-2 px-3 text-left text-small text-ink outline-none hover:brightness-95 focus-visible:ring-2 focus-visible:ring-ring sm:min-h-9">
      <Hand aria-hidden="true" className="size-4 shrink-0 text-action" /><span className="min-w-0 flex-1 truncate">{waitingName} {t("在等你确认上面的卡片")}</span><ChevronUp aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
    </button>}
    {c.sendNote && <p data-testid="send-note" role="status" className="mb-2 px-1 text-small text-muted-foreground">{c.sendNote}</p>}
    {c.status && c.state !== "sending" && c.state !== "error" && <p data-testid="chat-status" role="status" className="mb-2 px-1 text-small text-muted-foreground">{c.status}</p>}
    {draftsUnsaved && <p data-testid="draft-warning" role="status" className="mb-2 px-1 text-small text-muted-foreground">{t("浏览器没能保存部分草稿，刷新前请先复制重要内容。")}</p>}
    <form ref={form} data-testid="composer" data-dragging={dragging || undefined}
      onSubmit={event => { if (c.restoring || uploading || lost.length || attachmentDrafts.settle(line)) { event.preventDefault(); return; } const sent = files.map(f => f.key); void c.send(event, readyFiles, () => attachmentDrafts.release(line, sent)); }}
      onDragOver={event => { if (event.dataTransfer?.types?.includes("Files")) { event.preventDefault(); setDragging(true); } }} onDragLeave={() => setDragging(false)} onDrop={onDrop}
      className="data-[dragging]:border-action data-[dragging]:bg-accent/40 relative rounded-lg border border-line-strong bg-surface shadow-[0_1px_2px_rgb(0_0_0/0.04)] focus-within:border-ink-2">
      <label htmlFor="agent-draft" className="sr-only">{t("输入消息")}</label>
      {lost.length > 0 && <div role="alert" data-testid="lost-files" className="mx-3 mt-3 rounded-sm border border-danger/50 px-3 py-2 text-small text-ink">
        <p>{t("这些文件没有传完，或已过期（服务器只保留 24 小时）。请重新添加，或忽略后再发送。")}</p>
        <p data-testid="lost-names" className="mt-1 break-words text-muted-foreground">{lost.map(f => f.name).join("、")}</p>
        <div className="mt-2 flex flex-wrap gap-2">
          <button type="button" data-testid="lost-reattach" onClick={() => picker.current?.click()} className="inline-flex min-h-8 items-center rounded-sm border border-line px-3 text-small outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring max-lg:min-h-11">{t("重新添加文件")}</button>
          <button type="button" data-testid="lost-dismiss" onClick={() => attachmentDrafts.dismissLost(line)} className="inline-flex min-h-8 items-center rounded-sm border border-line px-3 text-small outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring max-lg:min-h-11">{t("忽略这些文件")}</button>
        </div>
      </div>}
      <PendingChips files={shown} onRemove={removeFile} />
      <ReplyChips line={line} quotes={quotes} />
      <TurnControls />
      {slashItems.length > 0 && <ul id="skill-picker" data-testid="slash-menu" role="listbox" aria-label={t("技能")} className="absolute inset-x-0 bottom-full z-overlay mb-2 max-h-64 overflow-y-auto rounded-md border border-line bg-surface p-1 shadow-pop">
        {slashItems.map((skill, i) => <li key={skill.id} id={`skill-option-${i}`} role="option" aria-selected={i === current} onMouseDown={e => { e.preventDefault(); pickSkill(skill); }}
          className="flex cursor-pointer items-baseline gap-3 rounded-sm px-3 py-2 text-body aria-selected:bg-accent"><strong className="shrink-0 font-mono text-small font-medium text-ink">/{skill.name}</strong><small className="min-w-0 truncate text-small text-muted-foreground">{skill.description}</small></li>)}
      </ul>}
      <textarea id="agent-draft" ref={draftBox} data-testid="draft"
        {...(slashItems.length > 0 ? { role: "combobox", "aria-expanded": true, "aria-controls": "skill-picker", "aria-activedescendant": `skill-option-${current}` } : {})}
        rows={1} value={c.draft} onChange={(e: ChangeEvent<HTMLTextAreaElement>) => { if (!inputBlocked()) c.setDraft(e.target.value); }} onKeyDown={onKeyDown}
        onCompositionStart={() => { composing.current = true; }} onCompositionEnd={() => { composing.current = false; }} onPaste={onPaste}
        maxLength={4000} disabled={c.state === "testing"} placeholder={placeholder}
        className="block max-h-[40dvh] min-h-[44px] w-full resize-none overflow-y-auto bg-transparent px-4 pb-1 pt-3 text-chat text-ink outline-none placeholder:text-faint disabled:opacity-60" />
      <div className="flex items-center justify-between gap-2 px-2 pb-2">
        <div className="flex min-w-0 items-center">
          <input ref={picker} type="file" multiple hidden accept={ATTACHMENT_ACCEPT} data-testid="attach-input" onChange={event => { addFiles(event.target.files); event.target.value = ""; }} />
          <button type="button" data-testid="attach" aria-label={t("添加文件")} title={t("添加文件或图片（txt、md、csv、pdf、docx、xlsx、png、jpg、webp、gif）")} onClick={() => picker.current?.click()}
            disabled={c.state === "testing"} className="inline-flex size-9 shrink-0 items-center justify-center rounded-sm text-muted-foreground outline-none hover:bg-accent hover:text-ink focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50 max-lg:size-11"><Paperclip aria-hidden="true" className="size-4" /></button>
          {bot ? <ModelEffortPicker bot={bot} onBotChanged={onBotChanged ?? (() => undefined)} /> : <span data-testid="model-note" className="truncate px-2 text-caption text-muted-foreground">{c.verified ? `${t("模型")} · ${t("服务器默认模型")}` : t("登录后可用")}</span>}
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <ContextMeter conversationId={c.conversationId} botId={c.bot?.id ?? null} onCompact={() => void c.compactNow("")} refreshKey={`${c.messages.length}:${c.state === "sending" ? "sending" : "settled"}`} />
          {/* while a turn answers the box stays open: stop and send sit side by side (a message sent then is an interjection) */}
          {stoppable && <button type="button" data-testid="stop" aria-label={t("停止")} title={t("停止")} onClick={c.cancel} className={sendButton}><Square className="size-3.5" fill="currentColor" aria-hidden="true" /></button>}
          {(!stoppable || sending) && <button type="submit" data-testid="send" aria-label={t("发送")} title={t("发送")} disabled={sendDisabled} className={sendButton}><ArrowUp className="size-4" aria-hidden="true" /></button>}
        </div>
      </div>
    </form>
    <ReplySelectionButton line={line} draftBox={draftBox} />
  </div>;
}

// The send / stop button: ink on paper.  Its focus ring is the bot's signature colour (design 2.3; one of the three places it shows).
const sendButton = "inline-flex size-9 max-lg:size-11 items-center justify-center rounded-full bg-ink text-background outline-none transition-opacity duration-1 hover:opacity-85 focus-visible:ring-2 focus-visible:ring-bot focus-visible:ring-offset-2 focus-visible:ring-offset-surface disabled:opacity-30";
