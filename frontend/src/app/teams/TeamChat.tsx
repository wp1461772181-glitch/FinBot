import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ComponentType, type KeyboardEvent as ReactKeyboardEvent, type MutableRefObject } from "react";
import { ArrowDown, ArrowUp, AtSign, ListChecks, LoaderCircle, Pin, Quote as QuoteIcon, X } from "lucide-react";
import { BotAvatar } from "@/components/bot/BotAvatar";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { cn } from "@/lib/utils";
import type { Bot } from "../../api/bots";
import { composerKeyAction } from "../../composer-keys.mjs";
import { colon, useLocale } from "../../i18n";
import type { Mode, Msg, NoteInput, Room, Send } from "./client";
import { modeLabel, modes } from "./client";
import {
  QUOTE_LIMIT, TEXT_LIMIT, addQuote, buildSend, composedLength, accentFor, createDraftStore, createRequestIds, formatClock, groupModelName, hostOf,
  modeUsesRounds, nearBottom, pinText, removeQuote, resolveTargets, runSummary, safeHref, sendSettings, sendSignature, unseenCount, type Draft,
} from "./team-chat-model.mjs";

// The room's conversation: who said what (with role and time), @-targets, quotes, pinned notes, cited sources, and the composer.
// Unsent drafts live in a store outside the component (per room), so polling, a closed drawer or another room never loses them.

const drafts = createDraftStore();
const uuid = () => globalThis.crypto?.randomUUID?.() ?? "10000000-1000-4000-8000-100000000000".replace(/[018]/g, c => (Number(c) ^ (globalThis.crypto.getRandomValues(new Uint8Array(1))[0]! & (15 >> (Number(c) / 4)))).toString(16));
const requestIds = createRequestIds(uuid);

type Person = { id: string; name: string; role: string; host: boolean; bot: Bot | null };
type Actions = {
  quote: (m: Msg, excerpt?: string) => void; pin: (m: Msg) => void; target: (id: string) => void; jump: (id: string) => void;
  people: Map<string, Person>; byId: Map<string, Msg>;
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

const KIND_LABEL: Record<Msg["kind"], string> = { user: "", plan: "计划", report: "", challenge: "质疑", summary: "总结", system: "系统" };
const KIND_STYLE: Partial<Record<Msg["kind"], string>> = {
  plan: "border-line-strong text-ink-2", challenge: "border-danger/50 text-danger", summary: "border-brand/50 bg-brand-soft text-brand",
};
const STATUS_LABEL: Record<string, string> = {
  queued: "排队中", running: "讨论进行中", paused: "已暂停", stopped: "已停止", complete: "讨论已完成", partial: "部分完成", failed: "讨论失败",
};

const chipBase = "inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full border px-2.5 text-caption outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring max-md:h-9";
const quietButton = "inline-flex h-7 items-center gap-1 rounded-sm px-1.5 text-caption text-muted-foreground outline-none hover:bg-accent hover:text-ink focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50 max-md:h-9 max-md:px-2";

function Face({ m, person, onTarget }: { m: Msg; person: Person | undefined; onTarget: () => void }) {
  const { t } = useLocale();
  if (person?.bot) return <button type="button" data-testid="team-target-avatar" aria-label={`${t("点名")} ${person.name}`} title={`${t("点名")} ${person.name}`} onClick={onTarget}
    className="flex size-8 items-center justify-center rounded-full outline-none focus-visible:ring-2 focus-visible:ring-ring max-md:size-9">
    <BotAvatar avatar={person.bot.avatar} look={person.bot.look} name={person.bot.name} seed={person.bot.id} size={28} />
  </button>;
  return <span aria-hidden="true" className="flex size-8 items-center justify-center rounded-full bg-sunken text-caption font-medium text-ink-2 max-md:size-9">{(m.author || "?").slice(0, 1)}</span>;
}

// `people` and `byId` are new objects on every poll, so a row compares the key of the people (names, roles) and its own line instead.
type RowProps = { m: Msg; accent: string; pinned: boolean; pinning: boolean; peopleKey: string; people: Map<string, Person>; byId: Map<string, Msg>; actions: MutableRefObject<Actions> };

function sameRow(a: RowProps, b: RowProps) {
  return a.m.id === b.m.id && a.m.text === b.m.text && a.m.sources.length === b.m.sources.length && a.pinned === b.pinned && a.pinning === b.pinning && a.accent === b.accent && a.peopleKey === b.peopleKey;
}

const MessageRow = memo(function MessageRow({ m, accent, pinned, pinning, people, byId, actions }: RowProps) {
  const { t } = useLocale();
  if (m.kind === "system") return <li data-testid="team-message" data-kind="system" data-message-id={m.id} id={`team-msg-${m.id}`} className="flex justify-center px-2">
    <p className="max-w-full break-words rounded-full bg-sunken px-3 py-1 text-center text-caption text-muted-foreground">{m.text}</p>
  </li>;
  const person = m.bot_id ? people.get(m.bot_id) : undefined;
  const user = m.kind === "user";
  const targets = m.mentions.map(id => people.get(id)).filter((p): p is Person => Boolean(p));
  const quoted = m.quote_ids.map(id => byId.get(id)).filter((q): q is Msg => Boolean(q));
  const label = KIND_LABEL[m.kind];
  return <li data-testid="team-message" data-kind={m.kind} data-message-id={m.id} id={`team-msg-${m.id}`} className="flex min-w-0 gap-2">
    <div className="shrink-0 pt-1"><Face m={m} person={person} onTarget={() => actions.current.target(m.bot_id ?? "")} /></div>
    <article aria-label={`${m.author}${label ? ` · ${t(label)}` : ""}`} style={{ borderLeftColor: user ? "var(--ink-2)" : accent }}
      className={cn("min-w-0 flex-1 rounded-md border border-l-[3px] border-line px-3 py-2", user ? "bg-sunken" : "bg-surface", m.kind === "summary" && "ring-1 ring-brand/20")}>
      <header className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
        <span data-testid="team-author" className="text-small font-medium text-ink">{m.author}</span>
        {person?.role && <span data-testid="team-role" className="max-w-[10rem] truncate rounded-sm bg-sunken px-1.5 text-caption text-ink-2">{person.role}</span>}
        {person?.host && <span className="rounded-sm border border-line-strong px-1.5 text-caption text-ink-2">{t("主持")}</span>}
        {label && <span data-testid="team-kind" className={cn("rounded-sm border px-1.5 text-caption", KIND_STYLE[m.kind] ?? "border-line text-muted-foreground")}>{t(label)}</span>}
        <time dateTime={m.created_at} title={new Date(m.created_at).toLocaleString()} className="ml-auto text-caption text-faint">{formatClock(m.created_at)}</time>
      </header>
      {targets.length > 0 && <p data-testid="team-mentions" className="mt-1 flex flex-wrap items-center gap-1 text-caption text-muted-foreground">
        <AtSign aria-hidden="true" className="size-3" />{t("点名")}
        {targets.map(p => <button key={p.id} type="button" data-testid="team-mention-chip" onClick={() => actions.current.target(p.id)}
          className="rounded-sm bg-sunken px-1.5 text-ink-2 outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-ring">@{p.name}</button>)}
      </p>}
      {quoted.length > 0 && <ul className="mt-1 flex flex-col gap-1" aria-label={t("引用")}>
        {quoted.map(q => <li key={q.id} className="min-w-0"><button type="button" data-testid="team-quoted" onClick={() => actions.current.jump(q.id)}
          className="flex w-full min-w-0 items-center gap-1 rounded-sm border-l-2 border-line-strong bg-sunken px-2 py-0.5 text-left text-caption text-muted-foreground outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-ring">
          <QuoteIcon aria-hidden="true" className="size-3 shrink-0" /><span className="truncate">{q.author}{colon()}{q.text.replace(/\s+/g, " ").slice(0, 80)}</span></button></li>)}
      </ul>}
      <div className="mt-1 min-w-0"><Body text={m.text} /></div>
      {m.sources.length > 0 && <section data-testid="team-sources" aria-label={t("来源")} className="mt-2 border-t border-line pt-1.5">
        <h4 className="text-caption text-muted-foreground">{t("来源")} · {m.sources.length}</h4>
        <ol className="mt-1 flex flex-col gap-1">
          {m.sources.map((source, index) => {
            const href = safeHref(source.url), host = hostOf(source.url);
            return <li key={`${index}-${source.url}`} className="min-w-0 break-words text-caption">
              <span className="text-faint">[{index + 1}] </span>
              {href ? <a href={href} target="_blank" rel="noopener noreferrer nofollow" className="text-brand underline underline-offset-2 outline-none focus-visible:ring-2 focus-visible:ring-ring">{source.title || host}</a> : <span className="text-ink-2">{source.title || t("无标题来源")}</span>}
              {host ? <span className="text-faint"> · {host}</span> : <span className="text-faint"> · {t("链接不可用")}</span>}
              {source.excerpt && <p className="line-clamp-2 text-muted-foreground">{source.excerpt}</p>}
            </li>;
          })}
        </ol>
      </section>}
      <footer className="mt-1 flex flex-wrap items-center gap-0.5 -ml-1.5">
        <button type="button" data-testid="team-quote" className={quietButton} onClick={() => actions.current.quote(m)}><QuoteIcon aria-hidden="true" className="size-3.5" />{t("引用")}</button>
        <button type="button" data-testid="team-pin" aria-pressed={pinned} disabled={pinned || pinning} className={cn(quietButton, pinned && "text-brand")} onClick={() => actions.current.pin(m)}>
          {pinning ? <LoaderCircle aria-hidden="true" className="size-3.5 animate-spin" /> : <Pin aria-hidden="true" className="size-3.5" />}{pinned ? t("已记为笔记") : t("记为笔记")}
        </button>
      </footer>
    </article>
  </li>;
}, sameRow);

export function TeamChat(props: {
  room: Room; bots: Bot[]; busy: boolean; onSend: (payload: Send) => Promise<boolean>; onNote: (payload: NoteInput) => Promise<boolean>; onProgress: () => void;
}) {
  // One body per room: switching rooms starts the new room's own draft and scroll.
  return <RoomChat key={props.room.id} {...props} />;
}

function RoomChat({ room, bots, busy, onSend, onNote, onProgress }: Parameters<typeof TeamChat>[0]) {
  const { t } = useLocale();
  const people = useMemo<Person[]>(() => room.members.map(member => {
    const bot = bots.find(b => b.id === member.bot_id) ?? null;
    return { id: member.bot_id, name: bot?.name ?? t("已移除的成员"), role: member.role, host: member.bot_id === room.host_id, bot };
  }), [room.members, room.host_id, bots, t]);
  const mentionable = useMemo(() => people.map(p => ({ id: p.id, name: p.name })), [people]);
  const peopleKey = people.map(p => `${p.id}:${p.name}:${p.role}:${p.host ? 1 : 0}`).join("|");

  const [draft, setDraft] = useState<Draft>(() => drafts.read(room.id));
  const draftRef = useRef(draft);
  draftRef.current = draft;
  useEffect(() => { drafts.write(room.id, draft); }, [room.id, draft]);
  const patch = useCallback((change: Partial<Draft>) => setDraft(d => ({ ...d, ...change })), []);

  const mode: Mode = (draft.mode ?? room.mode) as Mode;
  const rounds = draft.rounds ?? room.rounds;
  const modelName = groupModelName(room);
  const [problem, setProblem] = useState("");
  const [sending, setSending] = useState(false);
  const sendingRef = useRef(false);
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
  const actions = useRef<Actions>({ quote: () => undefined, pin: () => undefined, target: () => undefined, jump: () => undefined, people: personById, byId });
  actions.current = {
    people: personById, byId,
    quote(m, excerpt = "") {
      const next = addQuote(draftRef.current.quotes, { message_id: m.id, author: m.author, excerpt });
      if (next.full) { setProblem(`${t("最多同时引用")} ${QUOTE_LIMIT} ${t("条消息")}`); return; }
      if (next.added) { setProblem(""); patch({ quotes: next.quotes }); }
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
  // While a run is going, a new line is an interjection: it keeps the run's mode and rounds, and only its text and @-targets are the sender's.
  const settings = sendSettings({ mode, rounds, run: room.run, active: run.active });
  const shownMode = settings.mode as Mode;
  const showRounds = modeUsesRounds(shownMode);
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
    if (draftRef.current.text === sentText) { drafts.clear(room.id); setDraft(drafts.read(room.id)); }
    toBottom(true);
  }
  function onKeyDown(event: ReactKeyboardEvent<HTMLTextAreaElement>) {
    const action = composerKeyAction({ key: event.key, shiftKey: event.shiftKey, isComposing: event.nativeEvent.isComposing, keyCode: event.keyCode }, { composing: composing.current, menuCount: 0 });
    if (action !== "send") return;
    event.preventDefault();
    if (canSend) void submit();
  }
  const fine = typeof window !== "undefined" && Boolean(window.matchMedia?.("(pointer: fine) and (min-width: 640px)").matches);
  const placeholder = `${run.active ? t("讨论进行中，补充的内容会在下一阶段加入…") : t("向群组提问，或用 @名字 点名成员…")}${fine ? ` · ${t("Enter 发送，Shift+Enter 换行")}` : ""}`;
  const allOn = people.length > 0 && targets.length === people.length;
  const status = run.status ? t(STATUS_LABEL[run.status] ?? "") : t("还没有开始讨论");

  return <section data-testid="team-chat" aria-label={t("讨论")} className="flex min-h-0 min-w-0 flex-1 flex-col bg-background">
    <div data-testid="team-chat-status" role="status" className="flex shrink-0 items-center gap-2 border-b border-line px-3 py-1.5 text-caption text-ink-2 sm:px-4">
      {run.active && run.status !== "paused" ? <LoaderCircle aria-hidden="true" className="size-3.5 shrink-0 animate-spin text-brand" />
        : <span aria-hidden="true" className={cn("size-2 shrink-0 rounded-full", run.status === "paused" ? "bg-ink-2" : run.status === "failed" ? "bg-danger" : "bg-line-strong")} />}
      <span className="min-w-0 flex-1 truncate" title={room.run?.error || undefined}>
        {status}{run.active || run.total > 0 ? ` · ${t("轮次")} ${run.round}/${run.rounds} · ${t("任务")} ${run.done}/${run.total}` : ""}
        {room.run && (room.run.status === "failed" || room.run.status === "partial") && room.run.error ? ` · ${room.run.error}` : ""}
      </span>
      <button type="button" data-testid="team-chat-progress" onClick={onProgress} className={cn(quietButton, "shrink-0 text-ink-2")}><ListChecks aria-hidden="true" className="size-3.5" />{t("计划与进度")}</button>
    </div>

    <div className="relative flex min-h-0 flex-1 flex-col">
      <div ref={scroller} onScroll={onScroll} role="log" aria-live="polite" aria-relevant="additions" aria-label={t("讨论记录")} data-testid="team-chat-log" tabIndex={0}
        className="min-h-0 min-w-0 flex-1 overflow-y-auto overflow-x-hidden overscroll-contain px-3 py-3 outline-none sm:px-4">
        {room.messages.length === 0 && <div data-testid="team-chat-empty" className="mx-auto mt-10 max-w-sm text-center text-small text-muted-foreground">
          <p className="text-body text-ink">{t("还没有发言")}</p>
          {room.topic.trim() && <p data-testid="team-chat-topic" className="mx-auto mt-1 line-clamp-3 break-words text-ink-2">{t("议题")}{colon()}{room.topic.trim()}</p>}
          <p className="mt-1">{t("向群组提问，成员会按所选模式讨论。")}</p>
        </div>}
        <ol ref={inner} className="mx-auto flex w-full max-w-3xl flex-col gap-3">
          {room.messages.map(m => <MessageRow key={m.id} m={m} accent={accentFor(mentionable, m.bot_id)} pinned={pinnedIds.has(m.id)} pinning={pinning === m.id} peopleKey={peopleKey} people={personById} byId={byId} actions={actions} />)}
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

    <form data-testid="team-composer" onSubmit={e => { e.preventDefault(); if (canSend) void submit(); }} className="shrink-0 border-t border-line bg-surface px-3 pb-3 pt-2 sm:px-4">
      <div className="mx-auto w-full max-w-3xl">
        {draft.quotes.length > 0 && <ul data-testid="team-quote-list" aria-label={t("引用")} className="mb-1.5 flex flex-col gap-1">
          {draft.quotes.map((q, index) => <li key={`${q.message_id}-${index}`} className="flex min-w-0 items-center gap-1 rounded-sm border-l-2 border-line-strong bg-sunken py-0.5 pl-2 pr-0.5 text-caption text-ink-2">
            <QuoteIcon aria-hidden="true" className="size-3 shrink-0" />
            <span className="min-w-0 flex-1 truncate">{q.author}{q.excerpt ? `${colon()}${q.excerpt.replace(/\s+/g, " ")}` : `${colon()}${(byId.get(q.message_id)?.text ?? "").replace(/\s+/g, " ").slice(0, 80)}`}</span>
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

        <div className="rounded-lg border border-line bg-background focus-within:ring-2 focus-within:ring-ring">
          <textarea ref={box} data-testid="team-draft" rows={1} value={draft.text} maxLength={TEXT_LIMIT} aria-label={t("发言内容")} placeholder={placeholder}
            onChange={e => { patch({ text: e.target.value }); setProblem(""); }} onKeyDown={onKeyDown}
            onCompositionStart={() => { composing.current = true; }} onCompositionEnd={() => { composing.current = false; }}
            className="block max-h-[40dvh] min-h-[44px] w-full resize-none overflow-y-auto bg-transparent px-3 pb-1 pt-2.5 text-chat text-ink outline-none placeholder:text-faint" />
          <div className="flex flex-wrap items-center justify-between gap-2 px-2 pb-2">
            <div className="flex min-w-0 flex-wrap items-center gap-1.5">
              <span className="text-caption text-muted-foreground">{t("本次")}</span>
              <Select value={shownMode} disabled={run.active} onValueChange={value => patch({ mode: value as Mode })}>
                <SelectTrigger size="sm" data-testid="team-mode" aria-label={t("本次讨论模式")} title={run.active ? t("讨论进行中，不能更改模式") : undefined} className="max-md:h-9"><SelectValue /></SelectTrigger>
                <SelectContent>{modes.map(item => <SelectItem key={item} value={item} data-testid={`team-mode-${item}`}>{t(modeLabel(item))}</SelectItem>)}</SelectContent>
              </Select>
              {showRounds && <Select value={String(settings.rounds)} disabled={run.active} onValueChange={value => patch({ rounds: Number(value) })}>
                <SelectTrigger size="sm" data-testid="team-rounds" aria-label={t("本次讨论轮数")} title={run.active ? t("讨论进行中，不能更改轮数") : t("含独立开场")} className="max-md:h-9"><SelectValue /></SelectTrigger>
                <SelectContent>{[1, 2, 3].map(n => <SelectItem key={n} value={String(n)} data-testid={`team-rounds-${n}`}>{n} {t("轮")}</SelectItem>)}</SelectContent>
              </Select>}
              {modelName && <span data-testid="team-model" title={`${t("仅本群使用此模型")}${colon()}${modelName}`} className="min-w-0 max-w-[12rem] truncate text-caption text-muted-foreground">{t("本群专用模型")}{colon()}{modelName}</span>}
            </div>
            <div className="flex shrink-0 items-center gap-2">
              {length > TEXT_LIMIT * 0.8 && <span data-testid="team-count" className={cn("text-caption", tooLong ? "text-danger" : "text-muted-foreground")}>{length}/{TEXT_LIMIT}</span>}
              <button type="submit" data-testid="team-send" aria-label={t("发送")} title={t("发送")} disabled={!canSend}
                className="inline-flex size-9 items-center justify-center rounded-full bg-ink text-background outline-none transition-opacity hover:opacity-85 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-surface disabled:opacity-30 max-md:size-11">
                {sending ? <LoaderCircle aria-hidden="true" className="size-4 animate-spin" /> : <ArrowUp aria-hidden="true" className="size-4" />}
              </button>
            </div>
          </div>
        </div>
        <p data-testid="team-hint" className="mt-1 min-h-4 truncate text-caption text-muted-foreground">
          {targets.length > 0 ? `${t("本次点名")}${colon()}${targets.map(id => `@${personById.get(id)?.name ?? ""}`).join(" ")}` : t("未点名：按所选模式安排成员发言")}
        </p>
        {(problem || tooLong) && <p role="alert" data-testid="team-problem" className="text-caption text-danger">{problem || t("内容太长，请精简后再发送。")}</p>}
      </div>
    </form>
  </section>;
}
