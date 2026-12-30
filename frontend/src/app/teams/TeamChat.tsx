import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ComponentType, type KeyboardEvent as ReactKeyboardEvent, type MutableRefObject } from "react";
import { ArrowDown, ArrowUp, ListChecks, LoaderCircle, Pin, Quote as QuoteIcon, Reply, SlidersHorizontal, Square, X } from "lucide-react";
import { BotAvatar } from "@/components/bot/BotAvatar";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { cn } from "@/lib/utils";
import type { Bot } from "../../api/bots";
import { composerKeyAction } from "../../composer-keys.mjs";
import { colon, useLocale } from "../../i18n";
import type { Mode, Msg, NoteInput, Room, Send } from "./client";
import { modeLabel } from "./client";
import {
  EXPLICIT_MODES, QUOTE_LIMIT, TEXT_LIMIT, accentFor, activitySummary, addQuote, buildSend, composedLength, createDraftStore, createRequestIds, formatClock, groupModelName, hostOf,
  modeUsesRounds, nearBottom, pickedMode, pinText, preview, removeQuote, replyTo, resolveTargets, runSummary, safeHref, sameSpeaker, sendSettings,
  sendSignature, unseenCount, type Activity, type Draft,
} from "./team-chat-model.mjs";

// The room's conversation, drawn as a group messenger: members with a coloured avatar, their lines with a quoted context, who is typing,
// and a composer that is plain chat unless the sender opens "更多" and picks a task mode for that one send.
// Unsent drafts live in a store outside the component (per room), so polling, a closed drawer or another room never loses them.
// Every message carries id `team-msg-<id>` and data-message-id (TeamProgress jumps to either).

const drafts = createDraftStore();
const uuid = () => globalThis.crypto?.randomUUID?.() ?? "10000000-1000-4000-8000-100000000000".replace(/[018]/g, c => (Number(c) ^ (globalThis.crypto.getRandomValues(new Uint8Array(1))[0]! & (15 >> (Number(c) / 4)))).toString(16));
const requestIds = createRequestIds(uuid);

type Person = { id: string; name: string; role: string; bot: Bot | null };
type Actions = {
  quote: (m: Msg, excerpt?: string) => void; reply: (m: Msg) => void; pin: (m: Msg) => void; target: (id: string) => void; jump: (id: string) => void;
  accent: (botId: string | null) => string; people: Map<string, Person>; byId: Map<string, Msg>;
};

// ---- Markdown: loaded on first use; the plain text shows until it is in (and stays if the chunk cannot be fetched).
type Renderer = ComponentType<{ text: string }>;
let renderer: Renderer | null = null;
let rendering: Promise<Renderer> | null = null;
function useRenderer(): Renderer | null {
  const [current, setCurrent] = useState<Renderer | null>(() => renderer);
  useEffect(() => {
    if (renderer) { setCurrent(() => renderer); return; }
    let live = true;
    rendering ??= import("./TeamMarkdown").then(module => module.TeamMarkdown);
    rendering.then(found => { renderer = found; if (live) setCurrent(() => found); }, () => { rendering = null; });
    return () => { live = false; };
  }, []);
  return current;
}

function Body({ text }: { text: string }) {
  const Markdown = useRenderer();
  return Markdown ? <Markdown text={text} /> : <div data-testid="team-message-plain" className="min-w-0 whitespace-pre-wrap break-words text-small text-ink">{text}</div>;
}

// Only the task modes' own lines carry a label; a conversational reply (kind "report", with or without quotes) and the owner's lines carry none.
const KIND_LABEL: Record<Msg["kind"], string> = { user: "", plan: "计划", report: "", challenge: "质疑", summary: "总结", system: "系统" };
const KIND_STYLE: Partial<Record<Msg["kind"], string>> = {
  plan: "border-line-strong text-ink-2", challenge: "border-danger/50 text-danger", summary: "border-brand/50 bg-brand-soft text-brand",
};
const NOTABLE_STATUS: Record<string, string> = { paused: "已暂停", partial: "部分完成", failed: "讨论失败" };
const ACTIVITY_LABEL: Record<Exclude<Activity, "listening">, string> = { typing: "正在输入", researching: "正在查资料" };

const chipBase = "inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full border px-2.5 text-caption outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring max-md:h-9";
const quietButton = "inline-flex h-7 items-center gap-1 rounded-sm px-1.5 text-caption text-muted-foreground outline-none hover:bg-accent hover:text-ink focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50 max-md:h-9 max-md:px-2";

function Face({ person, accent, onTarget }: { person: Person | undefined; accent: string; onTarget: () => void }) {
  const { t } = useLocale();
  if (person?.bot) return <button type="button" data-testid="team-target-avatar" aria-label={`${t("点名")} ${person.name}`} title={`${t("点名")} ${person.name}`} onClick={onTarget}
    style={{ boxShadow: `inset 0 0 0 2px ${accent}` }}
    className="flex size-8 items-center justify-center rounded-full outline-none focus-visible:ring-2 focus-visible:ring-ring max-md:size-9">
    <BotAvatar avatar={person.bot.avatar} look={person.bot.look} name={person.bot.name} seed={person.bot.id} size={26} />
  </button>;
  return <span aria-hidden="true" style={{ boxShadow: `inset 0 0 0 2px ${accent}` }} className="flex size-8 items-center justify-center rounded-full bg-sunken text-caption font-medium text-ink-2 max-md:size-9">{(person?.name ?? "?").slice(0, 1)}</span>;
}

function Dots() {
  return <span aria-hidden="true" className="inline-flex items-end gap-0.5 pb-0.5">
    {[0, 1, 2].map(i => <span key={i} style={{ animationDelay: `${i * 150}ms` }} className="size-1 rounded-full bg-current motion-safe:animate-bounce" />)}
  </span>;
}

// `people` and `byId` are new objects on every poll, so a row compares the key of the people (names, roles) and its own line instead.
type RowProps = { m: Msg; prevId: string | null; accent: string; grouped: boolean; pinned: boolean; pinning: boolean; peopleKey: string; people: Map<string, Person>; byId: Map<string, Msg>; actions: MutableRefObject<Actions> };

function sameRow(a: RowProps, b: RowProps) {
  return a.m.id === b.m.id && a.prevId === b.prevId && a.m.text === b.m.text && a.m.sources.length === b.m.sources.length && a.m.quote_ids.join() === b.m.quote_ids.join()
    && a.grouped === b.grouped && a.pinned === b.pinned && a.pinning === b.pinning && a.accent === b.accent && a.peopleKey === b.peopleKey;
}

const MessageRow = memo(function MessageRow({ m, prevId, accent, grouped, pinned, pinning, people, byId, actions }: RowProps) {
  const { t } = useLocale();
  if (m.kind === "system") return <li data-testid="team-message" data-kind="system" data-message-id={m.id} id={`team-msg-${m.id}`} className="flex justify-center px-2">
    <p className="max-w-full break-words rounded-full bg-sunken px-3 py-1 text-center text-caption text-muted-foreground">{m.text}</p>
  </li>;
  const person = m.bot_id ? people.get(m.bot_id) : undefined;
  const user = m.kind === "user";
  const targets = m.mentions.map(id => people.get(id)).filter((p): p is Person => Boolean(p));
  const quotedAll = m.quote_ids.map(id => byId.get(id)).filter((q): q is Msg => Boolean(q));
  // A bot line that answers only the message right above it needs no copy of that message: a small "↩ author" in the header jumps to it.
  // (Under a grouped line the answered message is the same speaker's, directly above, so nothing is drawn.)
  const adjacent = !user && m.quote_ids.length === 1 && quotedAll.length === 1 && quotedAll[0]!.id === prevId ? quotedAll[0]! : null;
  const quoted = adjacent ? [] : quotedAll;
  const label = KIND_LABEL[m.kind];
  return <li data-testid="team-message" data-kind={m.kind} data-message-id={m.id} id={`team-msg-${m.id}`} className={cn("group flex min-w-0 gap-2", user && "flex-row-reverse", grouped && "-mt-1.5")}>
    {!user && <div className="w-8 shrink-0 pt-0.5 max-md:w-9">{!grouped && <Face person={person} accent={accent} onTarget={() => actions.current.target(m.bot_id ?? "")} />}</div>}
    <div className={cn("flex min-w-0 max-w-[88%] flex-col sm:max-w-[80%]", user ? "items-end" : "items-start")}>
      {!grouped && <header className={cn("mb-0.5 flex min-w-0 max-w-full items-baseline gap-x-2 px-1", user && "flex-row-reverse")}>
        <span data-testid="team-author" title={person?.role || undefined} className="truncate text-caption font-medium text-ink-2">{m.author}</span>
        {label && <span data-testid="team-kind" className={cn("shrink-0 rounded-sm border px-1.5 text-caption", KIND_STYLE[m.kind] ?? "border-line text-muted-foreground")}>{t(label)}</span>}
        <time dateTime={m.created_at} title={new Date(m.created_at).toLocaleString()} className="shrink-0 text-caption text-faint">{formatClock(m.created_at)}</time>
        {adjacent && !grouped && <button type="button" data-testid="team-quoted" aria-label={`${t("跳到原消息")} ${adjacent.author}`} title={`${t("跳到原消息")} ${adjacent.author}`} onClick={() => actions.current.jump(adjacent.id)}
          className="inline-flex min-w-0 items-baseline gap-0.5 rounded-sm text-caption text-muted-foreground outline-none hover:text-brand hover:underline focus-visible:ring-2 focus-visible:ring-ring max-md:min-h-9 max-md:items-center">
          <span aria-hidden="true">↩</span><span className="truncate">{adjacent.author}</span>
        </button>}
      </header>}
      <article aria-label={`${m.author}${label ? ` · ${t(label)}` : ""}`} title={grouped ? new Date(m.created_at).toLocaleString() : undefined}
        style={user ? undefined : { borderLeftColor: accent }}
        className={cn("min-w-0 max-w-full rounded-2xl border px-3 py-2",
          user ? "rounded-tr-md border-line bg-sunken" : "rounded-tl-md border-l-[3px] border-line bg-surface", m.kind === "summary" && "ring-1 ring-brand/20")}>
        {quoted.length > 0 && <ul className="mb-1.5 flex flex-col gap-1" aria-label={t("引用")}>
          {quoted.map(q => <li key={q.id} className="min-w-0"><button type="button" data-testid="team-quoted" aria-label={`${t("跳到原消息")} ${q.author}`} onClick={() => actions.current.jump(q.id)}
            style={{ borderLeftColor: actions.current.accent(q.bot_id) }}
            className="flex w-full min-w-0 flex-col rounded-md border-l-[3px] bg-background/60 px-2 py-1 text-left text-caption outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring">
            <span className="truncate font-medium text-ink-2">{q.author}</span>
            <span className="line-clamp-2 break-words text-muted-foreground">{preview(q.text, 140)}</span>
          </button></li>)}
        </ul>}
        {targets.length > 0 && <p data-testid="team-mentions" className="mb-0.5 flex flex-wrap items-center gap-x-1.5 text-caption">
          {targets.map(p => <button key={p.id} type="button" data-testid="team-mention-chip" onClick={() => actions.current.target(p.id)}
            className="rounded-sm text-brand outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">@{p.name}</button>)}
        </p>}
        <div className="min-w-0 max-w-full overflow-x-auto"><Body text={m.text} /></div>
        {m.sources.length > 0 && <section data-testid="team-sources" aria-label={t("来源")} className="mt-2 border-t border-line pt-1.5">
          <h4 className="text-caption text-muted-foreground">{t("来源")} · {m.sources.length}</h4>
          <ol className="mt-1 flex flex-col gap-1">
            {m.sources.map((source, index) => {
              const href = safeHref(source.url), host = hostOf(source.url);
              return <li key={`${index}-${source.url}`} className="min-w-0 break-words text-caption">
                <span className="text-faint">[{index + 1}] </span>
                {href ? <a href={href} target="_blank" rel="noopener noreferrer nofollow" className="text-brand underline underline-offset-2 outline-none focus-visible:ring-2 focus-visible:ring-ring">{source.title || host}</a> : <span className="text-ink-2">{source.title || t("无标题来源")}</span>}
                {host ? <span className="text-faint"> · {host}</span> : String(source.url ?? "").trim() ? <span className="text-faint"> · {t("链接不可用")}</span> : null}
                {source.excerpt && <p className="line-clamp-2 text-muted-foreground">{source.excerpt}</p>}
              </li>;
            })}
          </ol>
        </section>}
      </article>
      <footer data-testid="team-actions" className={cn("mt-0.5 flex flex-wrap items-center gap-0.5 transition-opacity", user ? "justify-end" : "-ml-0.5",
        // Desktop with a real hover: shown on hover, on keyboard focus inside the row, or while pinned. Touch and narrow screens always show them.
        !pinned && "[@media(hover:hover)_and_(min-width:768px)]:opacity-0 [@media(hover:hover)_and_(min-width:768px)]:group-focus-within:opacity-100 [@media(hover:hover)_and_(min-width:768px)]:group-hover:opacity-100")}>
        <button type="button" data-testid="team-reply" aria-label={`${t("回复")} ${m.author}`} className={quietButton} onClick={() => actions.current.reply(m)}><Reply aria-hidden="true" className="size-3.5" />{t("回复")}</button>
        <button type="button" data-testid="team-quote" className={quietButton} onClick={() => actions.current.quote(m)}><QuoteIcon aria-hidden="true" className="size-3.5" />{t("引用")}</button>
        <button type="button" data-testid="team-pin" aria-pressed={pinned} disabled={pinned || pinning} className={cn(quietButton, pinned && "text-brand")} onClick={() => actions.current.pin(m)}>
          {pinning ? <LoaderCircle aria-hidden="true" className="size-3.5 animate-spin" /> : <Pin aria-hidden="true" className="size-3.5" />}{pinned ? t("已记为笔记") : t("记为笔记")}
        </button>
      </footer>
    </div>
  </li>;
}, sameRow);

export function TeamChat(props: {
  room: Room; bots: Bot[]; busy: boolean; onSend: (payload: Send) => Promise<boolean>; onNote: (payload: NoteInput) => Promise<boolean>;
  /** Stop the running conversation; resolves true when it stopped. */
  onStop: () => Promise<boolean>;
  /** Open the details (plan, progress, errors, controls). */
  onProgress: () => void;
}) {
  // One body per room: switching rooms starts the new room's own draft and scroll.
  return <RoomChat key={props.room.id} {...props} />;
}

function RoomChat({ room, bots, busy, onSend, onNote, onStop, onProgress }: Parameters<typeof TeamChat>[0]) {
  const { t } = useLocale();
  const people = useMemo<Person[]>(() => room.members.map(member => {
    const bot = bots.find(b => b.id === member.bot_id) ?? null;
    return { id: member.bot_id, name: bot?.name ?? t("已移除的成员"), role: member.role, bot };
  }), [room.members, bots, t]);
  const mentionable = useMemo(() => people.map(p => ({ id: p.id, name: p.name })), [people]);
  const peopleKey = people.map(p => `${p.id}:${p.name}:${p.role}`).join("|");

  const [draft, setDraft] = useState<Draft>(() => drafts.read(room.id));
  const draftRef = useRef(draft);
  draftRef.current = draft;
  useEffect(() => { drafts.write(room.id, draft); }, [room.id, draft]);
  const patch = useCallback((change: Partial<Draft>) => setDraft(d => ({ ...d, ...change })), []);

  const rounds = draft.rounds ?? room.rounds;
  const modelName = groupModelName(room);
  const [problem, setProblem] = useState("");
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);
  const [stopping, setStopping] = useState(false);
  const [more, setMore] = useState(false);
  const [pinning, setPinning] = useState<string | null>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const composing = useRef(false);

  // ---- scrolling: follow the end only while the reader is at it
  const scroller = useRef<HTMLDivElement>(null);
  const inner = useRef<HTMLOListElement>(null);
  const following = useRef(true);
  const seen = useRef<string | null>(null);
  const lastId = room.messages.length ? room.messages[room.messages.length - 1]!.id : null;
  const lastIdRef = useRef(lastId);
  lastIdRef.current = lastId;
  const [away, setAway] = useState(false);
  const [unseen, setUnseen] = useState(0);
  const toBottom = useCallback((smooth = false) => {
    const el = scroller.current;
    if (!el) return;
    following.current = true; seen.current = lastIdRef.current;
    el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" });
    setAway(false); setUnseen(0);
  }, []);
  useLayoutEffect(() => {
    if (following.current) toBottom();
    else setUnseen(unseenCount(room.messages, seen.current));
  }, [room.messages, toBottom]);
  useEffect(() => {
    const el = scroller.current, content = inner.current;
    if (!el || !content || typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(() => { if (following.current) el.scrollTop = el.scrollHeight; });
    watch.observe(content);
    return () => watch.disconnect();
  }, []);
  function onScroll() {
    const el = scroller.current;
    if (!el) return;
    const at = nearBottom(el);
    following.current = at;
    if (at) { seen.current = lastIdRef.current; setUnseen(0); }
    setAway(!at);
  }

  // ---- selection inside one message: offered as a quote, never sent on its own
  const [selection, setSelection] = useState<{ id: string; text: string } | null>(null);
  useEffect(() => {
    let timer: number | undefined;
    const read = () => {
      const sel = window.getSelection();
      const holder = (node: Node | null) => (node instanceof Element ? node : node?.parentElement)?.closest("[data-message-id]") as HTMLElement | null | undefined;
      const from = sel && !sel.isCollapsed ? holder(sel.anchorNode) : null;
      const same = from && holder(sel!.focusNode) === from && scroller.current?.contains(from);
      window.clearTimeout(timer);
      if (same && from) { const text = sel!.toString().trim(); if (text) { setSelection({ id: from.dataset.messageId ?? "", text }); return; } }
      timer = window.setTimeout(() => setSelection(null), 300);
    };
    document.addEventListener("selectionchange", read);
    return () => { document.removeEventListener("selectionchange", read); window.clearTimeout(timer); };
  }, []);

  // ---- actions the rows call (through a ref, so a row only draws again when its own line changed)
  const byId = useMemo(() => new Map(room.messages.map(m => [m.id, m])), [room.messages]);
  const personById = useMemo(() => new Map(people.map(p => [p.id, p])), [people]);
  const pinnedIds = useMemo(() => new Set(room.notes.map(n => n.message_id).filter((id): id is string => Boolean(id))), [room.notes]);
  const actions = useRef<Actions>({ quote: () => undefined, reply: () => undefined, pin: () => undefined, target: () => undefined, jump: () => undefined, accent: () => "", people: personById, byId });
  actions.current = {
    people: personById, byId,
    accent: botId => accentFor(mentionable, botId),
    quote(m, excerpt = "") {
      const next = addQuote(draftRef.current.quotes, { message_id: m.id, author: m.author, excerpt });
      if (next.full) { setProblem(`${t("最多同时引用")} ${QUOTE_LIMIT} ${t("条消息")}`); return; }
      if (next.added) { setProblem(""); patch({ quotes: next.quotes }); }
      box.current?.focus();
    },
    // 回复: quote the whole line and aim at its author, so the next send is a direct answer to them.
    reply(m) {
      const next = replyTo({ quotes: draftRef.current.quotes, chips: draftRef.current.chips }, m, mentionable);
      setProblem(next.full ? `${t("最多同时引用")} ${QUOTE_LIMIT} ${t("条消息")}` : "");
      patch({ quotes: next.quotes, chips: next.chips });
      box.current?.focus();
    },
    async pin(m) {
      if (pinning) return;
      setPinning(m.id);
      try { if (!(await onNote({ text: pinText(m.text, t("…（已截断，完整内容见原消息）")), symbol: "", message_id: m.id }))) setProblem(t("没有记下，请重试。")); }
      catch { setProblem(t("没有记下，请重试。")); }
      finally { setPinning(null); }
    },
    target(id) {
      if (!id || !personById.has(id)) return;
      const chips = draftRef.current.chips;
      patch({ chips: chips.includes(id) ? chips.filter(c => c !== id) : [...chips, id] });
      box.current?.focus();
    },
    jump(id) { document.getElementById(`team-msg-${id}`)?.scrollIntoView({ block: "center" }); },
  };

  // ---- the composer
  const targets = resolveTargets({ text: draft.text, chips: draft.chips, members: mentionable });
  const length = composedLength(draft.text, draft.quotes);
  const tooLong = length > TEXT_LIMIT;
  const canSend = Boolean(draft.text.trim()) && !tooLong && !sending && !busy;
  const run = runSummary(room.run);
  // The room's saved mode is not used: a line is chat unless the sender picked a task mode for this one send.  While a run is going, a new
  // line is an interjection that keeps that run's own mode and rounds.
  const settings = sendSettings({ mode: draft.mode, rounds, run: room.run, active: run.active });
  const shownMode = settings.mode;
  const showRounds = modeUsesRounds(shownMode);
  const explicit = pickedMode(draft.mode);
  const modeName = (mode: string) => (mode === "chat" ? t("群聊") : t(modeLabel(mode as Mode)));
  const activity = useMemo(() => activitySummary(room.run, mentionable), [room.run, mentionable]);
  useLayoutEffect(() => {
    const el = box.current;
    if (el) { el.style.height = "auto"; el.style.height = `${Math.min(el.scrollHeight, 220)}px`; }
  }, [draft.text]);

  async function submit() {
    if (sendingRef.current || busy) return;
    const built = buildSend({ text: draft.text, quotes: draft.quotes, chips: draft.chips, members: mentionable, mode: settings.mode, rounds: settings.rounds, requestId: "pending" });
    if (!built.ok) { if (built.reason === "too_long") setProblem(t("内容太长，请精简后再发送。")); return; }
    const { request_id: _pending, ...rest } = built.payload;
    const payload: Send = { ...rest, request_id: requestIds.idFor(sendSignature(room.id, rest)) };
    const sentText = draft.text;
    sendingRef.current = true; setSending(true); setProblem("");
    let ok = false;
    try { ok = await onSend(payload); } catch { ok = false; }
    sendingRef.current = false; setSending(false);
    if (!ok) { setProblem(t("没有发送成功，内容已保留，可以直接重试。")); return; }
    requestIds.settled();
    // The task mode (and its rounds) was for this send only: the next one is chat again.
    if (draftRef.current.text === sentText) { drafts.clear(room.id); setDraft(drafts.read(room.id)); setMore(false); }
    else patch({ mode: null, rounds: null });
    toBottom(true);
  }
  async function stop() {
    if (stopping) return;
    setStopping(true); setProblem("");
    let ok = false;
    try { ok = await onStop(); } catch { ok = false; }
    setStopping(false);
    if (!ok) setProblem(t("没有停止成功，请重试。"));
  }
  function onKeyDown(event: ReactKeyboardEvent<HTMLTextAreaElement>) {
    const action = composerKeyAction({ key: event.key, shiftKey: event.shiftKey, isComposing: event.nativeEvent.isComposing, keyCode: event.keyCode }, { composing: composing.current, menuCount: 0 });
    if (action !== "send") return;
    event.preventDefault();
    if (canSend) void submit();
  }
  const fine = typeof window !== "undefined" && Boolean(window.matchMedia?.("(pointer: fine) and (min-width: 640px)").matches);
  const placeholder = `${run.active ? t("随时可以插话…") : t("说点什么，或用 @名字 点名成员…")}${fine ? ` · ${t("Enter 发送，Shift+Enter 换行")}` : ""}`;
  const allOn = people.length > 0 && targets.length === people.length;
  const notable = run.status ? NOTABLE_STATUS[run.status] : undefined;
  const failure = room.run && (room.run.status === "failed" || room.run.status === "partial") ? room.run.error : "";

  return <section data-testid="team-chat" aria-label={t("讨论")} className="flex min-h-0 min-w-0 flex-1 flex-col bg-background">
    {(notable || failure) && <div data-testid="team-chat-status" role="status" className="flex shrink-0 items-center gap-2 border-b border-line px-3 py-1 text-caption text-ink-2 sm:px-4">
      <span className={cn("min-w-0 flex-1 truncate", run.status === "failed" && "text-danger")} title={failure || undefined}>
        {notable ? t(notable) : ""}{failure ? ` · ${failure}` : ""}
      </span>
      <button type="button" data-testid="team-chat-progress" onClick={onProgress} className={cn(quietButton, "shrink-0 text-ink-2")}><ListChecks aria-hidden="true" className="size-3.5" />{t("详情")}</button>
    </div>}

    <div className="relative flex min-h-0 flex-1 flex-col">
      <div ref={scroller} onScroll={onScroll} role="log" aria-live="polite" aria-relevant="additions" aria-label={t("讨论记录")} data-testid="team-chat-log" tabIndex={0}
        className="min-h-0 min-w-0 flex-1 overflow-y-auto overflow-x-hidden overscroll-contain px-3 py-3 outline-none sm:px-4">
        {room.messages.length === 0 && <div data-testid="team-chat-empty" className="mx-auto mt-10 max-w-sm text-center text-small text-muted-foreground">
          <p className="text-body text-ink">{t("还没有发言")}</p>
          {room.topic.trim() && <p data-testid="team-chat-topic" className="mx-auto mt-1 line-clamp-3 break-words text-ink-2">{t("议题")}{colon()}{room.topic.trim()}</p>}
          <p className="mt-1">{t("直接发言，每位成员会各自看情况决定是否加入。用 @名字 点名，对方会先回答。")}</p>
          <p data-testid="team-chat-help" className="mt-1 text-caption text-muted-foreground">{t("没有固定的主持人。需要分工时，直接说出来，例如“请某某牵头整理”，只在这件事上临时协调。")}</p>
        </div>}
        <ol ref={inner} className="mx-auto flex w-full max-w-3xl flex-col gap-3">
          {room.messages.map((m, index) => <MessageRow key={m.id} m={m} prevId={room.messages[index - 1]?.id ?? null} accent={accentFor(mentionable, m.bot_id)} grouped={sameSpeaker(room.messages[index - 1], m)}
            pinned={pinnedIds.has(m.id)} pinning={pinning === m.id} peopleKey={peopleKey} people={personById} byId={byId} actions={actions} />)}
        </ol>
      </div>
      {selection && <button type="button" data-testid="team-quote-selection" onPointerDown={e => e.preventDefault()} onMouseDown={e => e.preventDefault()}
        onClick={() => { const m = byId.get(selection.id); if (m) actions.current.quote(m, selection.text); setSelection(null); window.getSelection()?.removeAllRanges(); }}
        className="absolute bottom-3 left-3 inline-flex h-9 items-center gap-1.5 rounded-full border border-line-strong bg-surface px-3 text-caption text-ink shadow-pop outline-none focus-visible:ring-2 focus-visible:ring-ring">
        <QuoteIcon aria-hidden="true" className="size-3.5" />{t("引用选中内容")}
      </button>}
      {away && <button type="button" data-testid="team-chat-jump" onClick={() => toBottom(true)}
        className="absolute bottom-3 right-3 inline-flex h-9 items-center gap-1.5 rounded-full border border-line-strong bg-surface px-3 text-caption text-ink shadow-pop outline-none focus-visible:ring-2 focus-visible:ring-ring">
        <ArrowDown aria-hidden="true" className="size-3.5" />{unseen > 0 ? `${unseen} ${t("条新消息")}` : t("回到最新")}
      </button>}
    </div>

    {run.active && <div data-testid="team-activity" role="status" className="flex shrink-0 items-center gap-2 border-t border-line bg-surface px-3 py-1.5 sm:px-4">
      <ul aria-label={t("成员状态")} className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1 text-caption text-muted-foreground">
        {activity.groups.map(group => {
          const names = group.shown.map(id => personById.get(id)?.name ?? t("已移除的成员")).join("、");
          return <li key={group.activity} data-testid="team-activity-item" data-activity={group.activity} data-bots={group.ids.join(" ")} className="flex min-w-0 items-center gap-1.5">
            <span aria-hidden="true" className="size-2 shrink-0 rounded-full motion-safe:animate-pulse" style={{ backgroundColor: accentFor(mentionable, group.ids[0]) }} />
            <span className="min-w-0 max-w-[14rem] truncate text-ink-2">{names}{group.more > 0 && `${t("等")} ${group.ids.length} ${t("位")}`}</span>
            <span className="shrink-0">{t(ACTIVITY_LABEL[group.activity])}</span>
            <Dots />
          </li>;
        })}
        {activity.listening > 0 && <li data-testid="team-activity-listening" data-activity="listening" data-count={activity.listening} className="flex min-w-0 items-center gap-1.5">
          {activity.groups.length > 0 ? `${t("另有")} ${activity.listening} ${t("位在听")}` : `${activity.listening} ${t("位成员在听")}`}
        </li>}
        {activity.groups.length === 0 && activity.listening === 0 && <li className="flex items-center gap-1.5">{activity.paused ? t("已暂停") : t("对话进行中")}{!activity.paused && <Dots />}</li>}
      </ul>
      <button type="button" data-testid="team-stop" onClick={() => void stop()} disabled={stopping} aria-label={t("停止")}
        className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-full border border-danger/60 px-3.5 text-small font-medium text-danger outline-none transition-colors hover:bg-danger/10 focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60 max-md:h-11">
        {stopping ? <LoaderCircle aria-hidden="true" className="size-4 animate-spin" /> : <Square aria-hidden="true" className="size-3.5 fill-current" />}{t("停止")}
      </button>
    </div>}

    <form data-testid="team-composer" onSubmit={e => { e.preventDefault(); if (canSend) void submit(); }} className="shrink-0 border-t border-line bg-surface px-3 pb-3 pt-2 sm:px-4">
      <div className="mx-auto w-full max-w-3xl">
        {draft.quotes.length > 0 && <ul data-testid="team-quote-list" aria-label={t("引用")} className="mb-1.5 flex flex-col gap-1">
          {draft.quotes.map((q, index) => <li key={`${q.message_id}-${index}`} className="flex min-w-0 items-center gap-1 rounded-sm border-l-2 border-line-strong bg-sunken py-0.5 pl-2 pr-0.5 text-caption text-ink-2">
            <QuoteIcon aria-hidden="true" className="size-3 shrink-0" />
            <span className="min-w-0 flex-1 truncate">{q.author}{q.excerpt ? `${colon()}${q.excerpt.replace(/\s+/g, " ")}` : `${colon()}${preview(byId.get(q.message_id)?.text ?? "")}`}</span>
            <span className="shrink-0 text-faint">{q.excerpt ? t("选段") : t("整条")}</span>
            <button type="button" data-testid="team-quote-remove" aria-label={`${t("移除引用")} ${q.author}`} onClick={() => patch({ quotes: removeQuote(draft.quotes, index) })}
              className="inline-flex size-6 shrink-0 items-center justify-center rounded-sm text-muted-foreground outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-ring max-md:size-9"><X aria-hidden="true" className="size-3.5" /></button>
          </li>)}
        </ul>}

        <div role="group" aria-label={t("点名成员")} data-testid="team-targets" className="-mx-1 mb-1.5 flex gap-1.5 overflow-x-auto px-1 pb-0.5">
          {people.map(p => {
            const on = targets.includes(p.id);
            return <button key={p.id} type="button" data-testid={`team-target-${p.id}`} aria-pressed={on} onClick={() => actions.current.target(p.id)} title={p.role || undefined}
              className={cn(chipBase, on ? "border-brand bg-brand-soft text-brand" : "border-line text-ink-2 hover:bg-accent")}>
              <span aria-hidden="true" className="size-2 rounded-full" style={{ backgroundColor: accentFor(mentionable, p.id) }} />@{p.name}
            </button>;
          })}
          {people.length > 1 && <button type="button" data-testid="team-target-all" aria-pressed={allOn} onClick={() => patch({ chips: allOn ? [] : people.map(p => p.id) })}
            className={cn(chipBase, allOn ? "border-brand bg-brand-soft text-brand" : "border-line text-ink-2 hover:bg-accent")}>@{t("所有人")}</button>}
        </div>

        <div className="rounded-2xl border border-line bg-background focus-within:ring-2 focus-within:ring-ring">
          <textarea ref={box} data-testid="team-draft" rows={1} value={draft.text} maxLength={TEXT_LIMIT} aria-label={t("发言内容")} placeholder={placeholder}
            onChange={e => { patch({ text: e.target.value }); setProblem(""); }} onKeyDown={onKeyDown}
            onCompositionStart={() => { composing.current = true; }} onCompositionEnd={() => { composing.current = false; }}
            className="block max-h-[40dvh] min-h-[44px] w-full resize-none overflow-y-auto bg-transparent px-3 pb-1 pt-2.5 text-chat text-ink outline-none placeholder:text-faint" />
          <div className="flex items-center justify-between gap-2 px-2 pb-2">
            <div className="flex min-w-0 items-center gap-1.5">
              <button type="button" data-testid="team-more" aria-expanded={more} aria-controls="team-more-panel" onClick={() => setMore(open => !open)}
                className={cn(quietButton, "shrink-0", more && "bg-accent text-ink")}><SlidersHorizontal aria-hidden="true" className="size-3.5" />{t("更多")}</button>
              {explicit && !run.active && <button type="button" data-testid="team-mode-badge" onClick={() => patch({ mode: null, rounds: null })} title={t("改回群聊")}
                className="inline-flex h-7 min-w-0 items-center gap-1 rounded-full border border-brand/50 bg-brand-soft px-2 text-caption text-brand outline-none focus-visible:ring-2 focus-visible:ring-ring max-md:h-9">
                <span className="truncate">{t("本次")}{colon()}{modeName(explicit)}</span><X aria-hidden="true" className="size-3 shrink-0" />
              </button>}
            </div>
            <div className="flex shrink-0 items-center gap-2">
              {length > TEXT_LIMIT * 0.8 && <span data-testid="team-count" className={cn("text-caption", tooLong ? "text-danger" : "text-muted-foreground")}>{length}/{TEXT_LIMIT}</span>}
              <button type="submit" data-testid="team-send" aria-label={t("发送")} title={t("发送")} disabled={!canSend}
                className="inline-flex size-9 items-center justify-center rounded-full bg-ink text-background outline-none transition-opacity hover:opacity-85 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-surface disabled:opacity-30 max-md:size-11">
                {sending ? <LoaderCircle aria-hidden="true" className="size-4 animate-spin" /> : <ArrowUp aria-hidden="true" className="size-4" />}
              </button>
            </div>
          </div>
          {more && <div id="team-more-panel" data-testid="team-more-panel" className="flex flex-col gap-2 border-t border-line px-3 py-2">
            <p className="text-caption text-muted-foreground">{run.active ? t("对话进行中，插话沿用当前方式。") : t("只对下一条消息生效，发送后回到群聊。")}</p>
            <div className="flex flex-wrap items-center gap-1.5">
              <Select value={shownMode} disabled={run.active} onValueChange={value => patch({ mode: pickedMode(value) })}>
                <SelectTrigger size="sm" data-testid="team-mode" aria-label={t("本次讨论模式")} title={run.active ? t("讨论进行中，不能更改模式") : undefined} className="max-md:h-9"><SelectValue /></SelectTrigger>
                <SelectContent>{["chat", ...EXPLICIT_MODES].map(item => <SelectItem key={item} value={item} data-testid={`team-mode-${item}`}>{modeName(item)}</SelectItem>)}</SelectContent>
              </Select>
              {showRounds && <Select value={String(settings.rounds)} disabled={run.active} onValueChange={value => patch({ rounds: Number(value) })}>
                <SelectTrigger size="sm" data-testid="team-rounds" aria-label={t("本次讨论轮数")} title={run.active ? t("讨论进行中，不能更改轮数") : t("含独立开场")} className="max-md:h-9"><SelectValue /></SelectTrigger>
                <SelectContent>{[1, 2, 3].map(n => <SelectItem key={n} value={String(n)} data-testid={`team-rounds-${n}`}>{n} {t("轮")}</SelectItem>)}</SelectContent>
              </Select>}
            </div>
            {modelName && <span data-testid="team-model" title={`${t("仅本群使用此模型")}${colon()}${modelName}`} className="min-w-0 truncate text-caption text-muted-foreground">{t("本群专用模型")}{colon()}{modelName}</span>}
          </div>}
        </div>
        <p data-testid="team-hint" className="mt-1 min-h-4 truncate text-caption text-muted-foreground">
          {targets.length > 0 ? `${t("本次点名")}${colon()}${targets.map(id => `@${personById.get(id)?.name ?? ""}`).join(" ")}`
            : shownMode === "chat" ? t("未点名：成员自行决定是否回应") : t("未点名：按所选模式安排成员发言")}
        </p>
        {(problem || tooLong) && <p role="alert" data-testid="team-problem" className="text-caption text-danger">{problem || t("内容太长，请精简后再发送。")}</p>}
      </div>
    </form>
  </section>;
}
