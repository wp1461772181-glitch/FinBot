import { Fragment, useState, type FormEvent, type ReactNode } from "react";
import { CalendarClock, ExternalLink, FileText, Pause, Pin, Play, Quote, RotateCcw, Search, Settings, Square, Trash2, UserRound } from "lucide-react";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog";
import { StatusBadge } from "@/components/StatusBadge";
import type { Bot } from "../../api/bots";
import { formatDateTime, useLocale } from "../../i18n";
import { type Control, type NoteInput, type Room } from "./client";
import {
  NOTE_KINDS, NOTE_MAX, SYMBOL_MAX, SYMBOL_PATTERN, alternates, chatView, controlBody, filterNotes, highlightParts, historyAuthors, memberRows, noteDraft, noteOrigin,
  runActions, runState, scheduleView, searchHistory, settleJump, splitLinks, stageRows, type StageJob,
} from "./team-progress.mjs";

const SECTION = "flex min-w-0 flex-col gap-3 rounded-md border border-line bg-surface p-3";
const MEMORY_LABELS = { topic: "长期主题", style: "交流偏好", watch: "持续关注", terms: "称呼与约定" };
const HEADING = "m-0 text-title-s text-ink";
const SELECT = "h-8 min-w-0 flex-1 rounded-sm border border-input bg-background px-2 text-small text-ink outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:opacity-50";
const FLASH = ["ring-2", "ring-brand", "ring-offset-2"];

function messageElement(id: string): HTMLElement | null {
  return document.getElementById(`team-message-${id}`) ?? document.querySelector<HTMLElement>(`[data-message-id="${CSS.escape(id)}"]`);
}

/** Scroll to a message of the chat if it is on this page (the chat marks each message with id `team-message-<id>` or `data-message-id`) and flash it; false when it is not. */
function jumpToMessage(id: string, behavior?: ScrollBehavior): boolean {
  const target = messageElement(id);
  if (!target) return false;
  const calm = typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  target.scrollIntoView({ block: "center", behavior: behavior ?? (calm ? "auto" : "smooth") });
  target.classList.add(...FLASH);
  window.setTimeout(() => target.classList.remove(...FLASH), 1600);
  return true;
}

/**
 * The side panel of a group (群详情, 投研群组 5.5): search of the loaded chat history with an author filter and a jump to the message, the shared materials
 * (the group's notes: text, links, pinned messages), the members and their roles, the group settings and schedule, and the current run.  In a normal
 * conversation (mode "chat") the run shows only who is typing or researching, the controls and any failure; the stage dashboard, counters and "host" are
 * left to the explicit modes.  It makes no request itself: every action goes through the callbacks, and the panel waits for the answer before it lets go
 * of a button.  `onJump` runs when a jump leaves the panel for the chat, so a phone drawer can close; the scroll is repeated after it has closed.
 */
export function TeamProgress({ room, bots, busy, onControl, onNote, onRemoveNote, onSettings, onJump }: {
  room: Room;
  bots: Bot[];
  busy: boolean;
  onControl: (body: Control) => Promise<boolean>;
  onNote: (body: NoteInput) => Promise<boolean>;
  onRemoveNote: (noteId: string) => Promise<boolean>;
  onSettings: () => void;
  onJump?: () => void;
}) {
  const { t, locale } = useLocale();
  const [pending, setPending] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState("all");
  const [history, setHistory] = useState("");
  const [author, setAuthor] = useState("");
  const [text, setText] = useState("");
  const [symbol, setSymbol] = useState("");
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [pick, setPick] = useState<Record<string, string>>({});
  const [missing, setMissing] = useState<string | null>(null);

  const run = room.run;
  const research = run?.tasks.filter(job => job.background) ?? [];
  // Keep recent findings navigable after a new conversation starts.
  const known = new Set(research.map(job => job.id));
  const previous = room.messages.filter(m => m.task_id && m.task_title && !known.has(m.task_id)).slice(-8);
  const origins = new Map(room.messages.map((m, i) => [m.id, i]));
  research.sort((a, b) => (origins.get(b.origin_id ?? "") ?? 0) - (origins.get(a.origin_id ?? "") ?? 0)
    || (a.slot ?? 0) - (b.slot ?? 0));
  const hasWork = research.some(j => j.status === "running" || j.status === "queued");
  const locked = busy || pending !== null;
  const actions = runActions(run);
  const state = run ? runState(run.status) : null;
  const members = memberRows(room, bots);
  const stages = stageRows(room, bots);
  const chat = chatView(room, bots);
  const schedule = scheduleView(room);
  const notes = filterNotes(room.notes, query, kind);
  const draft = noteDraft(text, symbol);
  const authors = historyAuthors(room, bots);
  const found = searchHistory(room, bots, { query: history, author });

  async function guarded(key: string, work: () => Promise<boolean>): Promise<boolean> {
    if (pending !== null) return false;
    setPending(key);
    try { return await work(); } finally { setPending(null); }
  }
  const control = (key: string, action: Control["action"], extra?: { task_id?: string; bot_id?: string }) => {
    if (!run) return;
    void guarded(key, () => onControl(controlBody(action, run, extra)));
  };

  /** Go to a message of the chat.  With `onJump` (a drawer) the panel steps aside first and the scroll is repeated once the page has settled. */
  function goTo(id: string): boolean {
    if (!messageElement(id)) return false;
    if (!onJump) return jumpToMessage(id);
    onJump();
    settleJump({ attempt: () => jumpToMessage(id, "auto"), schedule: (work, delay) => window.setTimeout(work, delay) });
    return true;
  }

  async function addNote(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!draft.ok || locked) return;
    const saved = await guarded("note-add", () => onNote(draft.body));
    if (saved) { setText(""); setSymbol(""); }
  }
  async function confirmRemove() {
    const id = confirmId;
    setConfirmId(null);
    if (id) await guarded(`note-${id}`, () => onRemoveNote(id));
  }

  const scheduleParts: string[] = (() => {
    switch (schedule.kind) {
      case "daily": return [t("每天"), schedule.time, t("北京时间")];
      case "weekly": return [t("每周"), t(schedule.weekday), schedule.time, t("北京时间")];
      case "filing": return [schedule.symbol || t("所有关注公司"), t("出现新公告时")];
      case "price_above": return [schedule.symbol, t("价格高于"), String(schedule.threshold ?? "—")];
      case "price_below": return [schedule.symbol, t("价格低于"), String(schedule.threshold ?? "—")];
      case "temporary": return [t("临时群组不会自动触发")];
      default: return [t("未开启定时")];
    }
  })().filter(Boolean);

  const ctl = (testid: string, label: string, icon: ReactNode, action: Control["action"], variant: "outline" | "destructive" = "outline") =>
    <Button type="button" size="sm" variant={variant} data-testid={testid} disabled={locked} onClick={() => control(testid, action)}>{icon}{t(label)}</Button>;

  const controls = run && <div className="flex flex-wrap gap-2">
    {actions.pause && ctl("team-run-pause", "暂停", <Pause aria-hidden="true" />, "pause")}
    {actions.resume && ctl("team-run-resume", "继续", <Play aria-hidden="true" />, "resume")}
    {!chat.chat && actions.summarize && ctl("team-run-summarize", "提前总结", <FileText aria-hidden="true" />, "summarize")}
    {actions.stop && ctl("team-run-stop", hasWork ? "停止全部" : "停止", <Square aria-hidden="true" />, "stop", "destructive")}
  </div>;

  const runError = run?.error ? <p role="alert" data-testid="team-run-error" className="m-0 rounded-sm border border-line border-l-4 border-l-danger bg-surface px-2 py-1.5 text-small text-ink-2 [overflow-wrap:anywhere]">{t("研讨未能完成")}：{run.error}</p> : null;

  /** The error of a job and, when it failed, the retry with the same member or another one. */
  const failure = (job: StageJob) => <>
    {job.error && <div data-testid={`team-job-error-${job.id}`} className="flex flex-col gap-0.5 text-caption text-ink-2">
      <p className="m-0 text-small text-ink">{t(job.error.title)}</p>
      {job.error.detail && <p className="m-0 [overflow-wrap:anywhere]">{job.error.detail}</p>}
    </div>}
    {job.status === "failed" && <div className="flex flex-col gap-1.5">
      <Button type="button" size="sm" variant="outline" className="self-start" data-testid={`team-job-retry-${job.id}`} disabled={locked} onClick={() => control(`retry-${job.id}`, "retry", { task_id: job.id })}><RotateCcw aria-hidden="true" />{t("重试")}</Button>
      <div className="flex items-center gap-2">
        <select aria-label={t("换一位成员重试")} data-testid={`team-job-alt-${job.id}`} className={SELECT} disabled={locked} value={pick[job.id] ?? ""} onChange={(event) => setPick((prev) => ({ ...prev, [job.id]: event.target.value }))}>
          <option value="">{t("换人重试…")}</option>
          {alternates(room, bots, job).map((member) => <option key={member.bot_id} value={member.bot_id}>{member.name}{member.role ? ` · ${member.role}` : ""}</option>)}
        </select>
        <Button type="button" size="sm" variant="outline" data-testid={`team-job-swap-${job.id}`} disabled={locked || !pick[job.id]} onClick={() => control(`swap-${job.id}`, "retry", { task_id: job.id, bot_id: pick[job.id] })}>{t("确定")}</Button>
      </div>
    </div>}
  </>;

  return <aside data-testid="team-progress" aria-label={t("群详情")} className="flex min-w-0 flex-col gap-3 p-3 sm:p-4">
    <header data-testid="team-detail-head" className="flex min-w-0 items-start justify-between gap-2">
      <div className="flex min-w-0 flex-col gap-0.5">
        <h2 className="m-0 text-title-s text-ink">{t("群详情")}</h2>
        <p data-testid="team-detail-name" className="m-0 truncate text-title-s text-ink">{room.name}</p>
        {room.topic && <p data-testid="team-detail-topic" className="m-0 line-clamp-2 text-caption text-muted-foreground [overflow-wrap:anywhere]">{room.topic}</p>}
        <p className="m-0 text-caption text-muted-foreground"><span data-testid="team-detail-members">{members.length} {t("位成员")}</span></p>
      </div>
      <Button type="button" size="sm" variant="outline" data-testid="team-settings-open" onClick={onSettings}><Settings aria-hidden="true" />{t("群设置")}</Button>
    </header>

    {!!room.group_memory?.length && <section className={SECTION} data-testid="team-memory">
      <h3 className={HEADING}>{t("群记忆")}</h3>
      <ul className="m-0 grid list-none gap-2 p-0">
        {room.group_memory.map(item => <li key={item.kind} className="min-w-0">
          <div className="flex items-center justify-between gap-2">
            <span className="text-caption text-muted-foreground">{t(MEMORY_LABELS[item.kind])}</span>
            <Button type="button" size="xs" variant="link" className="px-0" data-testid={`team-memory-jump-${item.kind}`}
              onClick={() => setMissing(goTo(item.message_id) ? null : `memory-${item.kind}`)}>{t("查看原文")}</Button>
          </div>
          <p className="m-0 text-small text-ink [overflow-wrap:anywhere]">{item.text}</p>
          {missing === `memory-${item.kind}` && <p role="status" className="m-0 text-caption text-muted-foreground">{t("原文不在当前页面，请回到聊天查看。")}</p>}
        </li>)}
      </ul>
      <p className="m-0 text-caption text-muted-foreground">{t("仅在本群生效。直接在群里说要修改或忘记哪条约定。")}</p>
    </section>}

    {run && (research.length > 0 || previous.length > 0) && <section className={SECTION} data-testid="team-research">
      <h3 className={HEADING}>{t("后台研究")}</h3>
      <ul className="m-0 flex list-none flex-col divide-y divide-line p-0">
        {research.map(job => {
          const name = members.find(m => m.bot_id === job.bot_id)?.name ?? t("已移除的成员");
          const active = job.status === "running" || job.status === "queued";
          const label = job.status === "complete" ? "已回群" : job.status === "stopped" ? "已停止"
            : job.status === "failed" ? "失败" : job.status === "running" ? "正在研究" : "排队中";
          return <li key={job.id} className="flex min-w-0 flex-col gap-1 py-2" data-testid="team-work-item" data-status={job.status}>
            <div className="flex items-center justify-between gap-2 text-caption">
              <strong className="truncate text-ink">{name}</strong>
              <span className={cn("shrink-0", active ? "text-brand" : "text-muted-foreground")}>{t(label)}</span>
            </div>
            <p className="m-0 text-small text-ink-2 [overflow-wrap:anywhere]">{job.slot ? job.slot + ". " : ""}{job.assignment}</p>
            <div className="flex flex-wrap gap-x-3">
              {job.origin_id && <Button size="xs" variant="link" type="button" className="px-0" onClick={() => goTo(job.origin_id!)}>{t("查看原问题")}</Button>}
              {job.result_id && <Button size="xs" variant="link" type="button" className="px-0" data-testid="team-work-result" onClick={() => goTo(job.result_id!)}>{t("查看结果")}</Button>}
              {active && <Button size="xs" type="button" variant="link" className="px-0 text-danger" data-testid="team-work-cancel" disabled={locked}
                onClick={() => control(job.id, "cancel_task", {task_id:job.id})}>{t("停止此项")}</Button>}
            </div>
          </li>;
        })}
      </ul>
      {previous.length > 0 && <details>
        <summary className="cursor-pointer text-caption text-muted-foreground">{t("近期研究结果")} · {previous.length}</summary>
        {previous.reverse().map(m => <button key={m.id} type="button" data-testid="team-previous-result" onClick={() => goTo(m.id)}
          className="block w-full truncate py-2 text-left text-small text-ink-2 hover:text-brand">{m.author} · {m.task_title}</button>)}
      </details>}
    </section>}

    <section aria-labelledby="team-run-title" data-testid="team-run" data-status={run?.status ?? "none"} data-chat={chat.chat ? "true" : undefined} className={SECTION}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <h3 id="team-run-title" className={HEADING}>{chat.chat ? t("聊天动态") : t("当前研讨")}</h3>
        {run && state && !(chat.chat && run.status === "complete") && <StatusBadge kind={state.kind}><span data-testid="team-run-status">{t(state.phrase)}</span></StatusBadge>}
      </div>
      {!run
        ? <p data-testid="team-run-empty" className="m-0 text-small text-ink-2">{chat.chat ? t("还没有人发言。在群里发消息，或 @ 某位成员，开始聊天。") : t("还没有研讨。在聊天里提出问题后，每位成员的进展会显示在这里。")}</p>
        : chat.chat
          ? <>
            {chat.activity.length > 0
              ? <ul data-testid="team-chat-activity" aria-live="polite" className="m-0 flex list-none flex-col gap-1 p-0">
                {chat.activity.map((row) => <li key={row.bot_id} data-testid={`team-chat-activity-${row.bot_id}`} data-activity={row.activity} className="flex min-w-0 items-center gap-1.5 text-small text-ink-2 [overflow-wrap:anywhere]">
                  <span className="size-1.5 shrink-0 rounded-full bg-brand motion-safe:animate-pulse" aria-hidden="true" /><span className="text-ink">{row.name}</span>{t(row.phrase)}…
                </li>)}
              </ul>
              : chat.listening > 0
                ? <p data-testid="team-chat-listening" aria-live="polite" className="m-0 text-small text-ink-2">{chat.listening} {t("位成员在听，各自决定是否发言。")}</p>
                : <p data-testid="team-chat-idle" aria-live="polite" className="m-0 text-small text-ink-2">{run.status === "paused" ? t("已暂停，继续后成员会接着聊。") : t("现在没有人在发言。")}</p>}
            {run.window_calls !== undefined && <p data-testid="team-usage" className="m-0 text-caption text-muted-foreground">
              {t("本次判断、发言及研究次数")} · {run.window_calls}
            </p>}
            {run.pause_reason && <p className="m-0 text-small text-ink-2">{run.pause_reason === "repetition" ? t("讨论出现重复，已暂停。可在详情里继续。") : t("连续调用较多，已暂停。可在详情里继续。")}</p>}
            {runError}
            {controls}
            {chat.failures.length > 0 && <ul data-testid="team-chat-failures" className="m-0 flex list-none flex-col gap-2 p-0">
              {chat.failures.map((job) => <li key={job.id} data-testid={`team-job-${job.id}`} data-status={job.status} className="flex min-w-0 flex-col gap-1.5 border-t border-line pt-2 first:border-t-0 first:pt-0">
                <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
                  <span className="min-w-0 text-small text-ink [overflow-wrap:anywhere]">{job.name}{job.role && <span className="text-muted-foreground"> · {job.role}</span>}</span>
                  <StatusBadge kind={job.kind}>{t(job.phrase)}</StatusBadge>
                </div>
                {failure(job)}
              </li>)}
            </ul>}
          </>
          : <>
            {run.window_calls !== undefined && <p data-testid="team-usage" className="m-0 text-caption text-muted-foreground">
              {t("本次判断、发言及研究次数")} · {run.window_calls}
            </p>}
            {run.pause_reason && <p className="m-0 text-small text-ink-2">{run.pause_reason === "repetition" ? t("讨论出现重复，已暂停。可在详情里继续。") : t("连续调用较多，已暂停。可在详情里继续。")}</p>}
            {runError}
            {controls}
          </>}
    </section>

    {run && !chat.chat && stages.length > 0 && <section aria-labelledby="team-stage-title" data-testid="team-stages" className={SECTION}>
      <h3 id="team-stage-title" className={HEADING}>{t("各轮分工")}</h3>
      {stages.map((stage) => <details key={stage.round} data-testid={`team-stage-${stage.round}`} open={open[String(stage.round)] ?? stage.current} onToggle={(event) => { const next = event.currentTarget.open; setOpen((prev) => (prev[String(stage.round)] === next ? prev : { ...prev, [String(stage.round)]: next })); }} className="rounded-sm border border-line">
        <summary className="cursor-pointer px-2 py-1.5 text-small text-ink">{t("第")} {stage.round} {t("轮")}{stage.opening && ` · ${t("独立开场")}`}{stage.current && ` · ${t("当前")}`}</summary>
        <ul className="m-0 flex list-none flex-col gap-2 p-2">
          {stage.jobs.map((job) => <li key={job.id} data-testid={`team-job-${job.id}`} data-status={job.status} className="flex min-w-0 flex-col gap-1.5 border-t border-line pt-2 first:border-t-0 first:pt-0">
            <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
              <span className="min-w-0 text-small text-ink [overflow-wrap:anywhere]">{job.name}{job.role && <span className="text-muted-foreground"> · {job.role}</span>}</span>
              <StatusBadge kind={job.kind}>{t(job.phrase)}</StatusBadge>
            </div>
            {job.assignment && <p className="m-0 text-caption text-ink-2 [overflow-wrap:anywhere]">{job.assignment}</p>}
            {failure(job)}
          </li>)}
        </ul>
      </details>)}
    </section>}

    <section aria-labelledby="team-history-title" data-testid="team-history" className={SECTION}>
      <div className="flex items-baseline justify-between gap-2">
        <h3 id="team-history-title" className={HEADING}>{t("搜索聊天记录")}</h3>
        {found.active && <span data-testid="team-history-count" className="text-caption tabular-nums text-muted-foreground">{found.rows.length}/{found.total}</span>}
      </div>
      <div className="relative">
        <Search aria-hidden="true" className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
        <Input type="search" value={history} onChange={(event) => setHistory(event.target.value)} aria-label={t("搜索聊天记录")} placeholder={t("按关键词搜索")} data-testid="team-history-search" className="pl-8" />
      </div>
      <select aria-label={t("按发言人筛选")} data-testid="team-history-author" className={cn(SELECT, "flex-none")} value={author} onChange={(event) => setAuthor(event.target.value)}>
        <option value="">{t("所有人")}</option>
        {authors.map((item) => <option key={item.key} value={item.key}>{item.phrase ? t(item.name) : item.name}</option>)}
      </select>
      {!found.active
        ? <p data-testid="team-history-hint" className="m-0 text-caption text-muted-foreground">{t("输入关键词，或选择发言人，在本群已加载的聊天记录里查找。")}</p>
        : found.rows.length === 0
          ? <p data-testid="team-history-empty" className="m-0 text-small text-ink-2">{t("没有找到相关消息。")}</p>
          : <ul data-testid="team-history-results" className="m-0 flex max-h-80 list-none flex-col gap-1 overflow-y-auto p-0">
            {found.rows.map((row) => <li key={row.id} data-testid={`team-history-item-${row.id}`}>
              <button type="button" data-testid={`team-history-jump-${row.id}`} onClick={() => setMissing(goTo(row.id) ? null : `history-${row.id}`)} className="flex w-full min-w-0 flex-col gap-0.5 rounded-sm border border-line px-2 py-1.5 text-left outline-none hover:bg-sunken focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50">
                <span className="flex min-w-0 items-baseline justify-between gap-2 text-caption text-muted-foreground">
                  <span className="min-w-0 truncate text-ink">{row.phrase ? t(row.author) : row.author}</span>
                  {row.created_at && <time dateTime={row.created_at} className="shrink-0">{formatDateTime(row.created_at, locale)}</time>}
                </span>
                <span className="text-small text-ink-2 [overflow-wrap:anywhere]">{highlightParts(row.excerpt, found.words).map((part, index) => part.hit ? <mark key={index} className="rounded-sm bg-sunken px-0.5 text-ink">{part.text}</mark> : <Fragment key={index}>{part.text}</Fragment>)}</span>
              </button>
              {missing === `history-${row.id}` && <p role="status" className="m-0 px-1 pt-1 text-caption text-muted-foreground">{t("原文不在当前页面，请回到聊天查看。")}</p>}
            </li>)}
          </ul>}
    </section>

    <section aria-labelledby="team-notes-title" data-testid="team-notes" className={SECTION}>
      <div className="flex items-baseline justify-between gap-2"><h3 id="team-notes-title" className={HEADING}>{t("群资料")}</h3><span data-testid="team-notes-count" className="text-caption tabular-nums text-muted-foreground">{notes.length}/{room.notes.length}</span></div>
      <p data-testid="team-notes-hint" className="m-0 text-caption text-muted-foreground">{t("资料保存在本群，群里所有成员都能看到并参考；不会带到私聊或其他群。可以保存文字、链接，或从聊天里置顶的消息。")}</p>
      <div className="relative">
        <Search aria-hidden="true" className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
        <Input type="search" value={query} onChange={(event) => setQuery(event.target.value)} aria-label={t("搜索资料")} placeholder={t("按公司或内容搜索")} data-testid="team-notes-search" className="pl-8" />
      </div>
      <select aria-label={t("资料类型")} data-testid="team-notes-kind" className={cn(SELECT, "flex-none")} value={kind} onChange={(event) => setKind(event.target.value)}>
        {NOTE_KINDS.map((item) => <option key={item.value} value={item.value}>{t(item.phrase)}</option>)}
      </select>
      {notes.length === 0
        ? <p data-testid="team-notes-empty" className="m-0 text-small text-ink-2">{room.notes.length === 0 ? t("还没有资料。把重要结论或链接记在这里，所有成员都能看到。") : t("没有符合条件的资料。")}</p>
        : <ul className="m-0 flex list-none flex-col gap-2 p-0">
          {notes.map((note) => {
            const origin = noteOrigin(room, note);
            const long = Array.from(note.text).length > 200;
            const expanded = open[`note-${note.id}`] === true;
            return <li key={note.id} data-testid={`team-note-${note.id}`} className="flex min-w-0 flex-col gap-1.5 rounded-sm border border-line p-2">
              <div className="flex items-center justify-between gap-2">
                <span className="flex min-w-0 flex-wrap items-center gap-x-2 text-caption text-muted-foreground">
                  {origin && <><Pin aria-hidden="true" className="size-3 shrink-0" /><span className="sr-only">{t("置顶消息")}</span></>}
                  {note.symbol && <span className="rounded-sm bg-sunken px-1.5 font-mono text-ink">{note.symbol}</span>}
                  <time dateTime={note.created_at}>{formatDateTime(note.created_at, locale)}</time>
                </span>
                <Button type="button" size="icon-xs" variant="ghost" aria-label={t("删除资料")} data-testid={`team-note-remove-${note.id}`} disabled={locked} onClick={() => setConfirmId(note.id)}><Trash2 aria-hidden="true" /></Button>
              </div>
              <p className={cn("m-0 whitespace-pre-wrap text-small text-ink [overflow-wrap:anywhere]", long && !expanded && "line-clamp-4")}>
                {splitLinks(note.text).map((part, index) => part.type === "link"
                  ? <a key={index} href={part.href} target="_blank" rel="noopener noreferrer" data-testid={`team-note-link-${note.id}`} className="inline-flex items-baseline gap-0.5 text-brand underline underline-offset-2">{part.value}<ExternalLink aria-hidden="true" className="size-3 self-center" /></a>
                  : <Fragment key={index}>{part.value}</Fragment>)}
              </p>
              {long && <Button type="button" size="xs" variant="link" className="self-start px-0" data-testid={`team-note-toggle-${note.id}`} aria-expanded={expanded} onClick={() => setOpen((prev) => ({ ...prev, [`note-${note.id}`]: !expanded }))}>{expanded ? t("收起") : t("展开全文")}</Button>}
              {origin && (origin.found
                ? <div className="flex min-w-0 flex-col gap-1 border-l-2 border-line pl-2">
                  <p className="m-0 flex items-start gap-1 text-caption text-ink-2 [overflow-wrap:anywhere]"><Quote aria-hidden="true" className="mt-0.5 size-3 shrink-0" /><span>{origin.author && <span className="text-ink">{origin.author}：</span>}{origin.excerpt}</span></p>
                  <Button type="button" size="xs" variant="link" className="self-start px-0" data-testid={`team-note-jump-${note.id}`} onClick={() => setMissing(goTo(origin.id) ? null : note.id)}>{t("查看原文")}</Button>
                  {missing === note.id && <p role="status" className="m-0 text-caption text-muted-foreground">{t("原文不在当前页面，请回到聊天查看。")}</p>}
                </div>
                : <p data-testid={`team-note-orphan-${note.id}`} className="m-0 text-caption text-muted-foreground">{t("原消息已不在当前记录中。")}</p>)}
            </li>;
          })}
        </ul>}
      <form onSubmit={(event) => void addNote(event)} data-testid="team-note-form" className="flex flex-col gap-2 border-t border-line pt-3">
        <label className="flex flex-col gap-1 text-caption text-muted-foreground">{t("美股代码（可选）")}
          <Input value={symbol} onChange={(event) => setSymbol(event.target.value.toUpperCase())} placeholder="AAPL / BRK.B" maxLength={SYMBOL_MAX} autoComplete="off" spellCheck={false} className="font-mono" data-testid="team-note-symbol" aria-invalid={symbol.trim() !== "" && !SYMBOL_PATTERN.test(symbol.trim())} />
        </label>
        <label className="flex flex-col gap-1 text-caption text-muted-foreground">{t("添加资料")}
          <Textarea value={text} onChange={(event) => setText(event.target.value)} rows={3} placeholder={t("记下结论、数据、待办，或粘贴链接")} data-testid="team-note-text" aria-invalid={draft.length > NOTE_MAX} />
        </label>
        <div className="flex items-center justify-between gap-2">
          <span data-testid="team-note-count" className={cn("text-caption tabular-nums", draft.length > NOTE_MAX ? "text-danger" : "text-muted-foreground")}>{draft.length}/{NOTE_MAX}</span>
          <Button type="submit" size="sm" data-testid="team-note-add" disabled={locked || !draft.ok}>{t("保存资料")}</Button>
        </div>
        {draft.length > 0 && !draft.ok && <p role="alert" data-testid="team-note-error" className="m-0 text-caption text-danger">{t(draft.error)}{draft.error === "内容过长" && `（${t("最多")} ${NOTE_MAX} ${t("字")}）`}</p>}
      </form>
    </section>

    <section aria-labelledby="team-members-title" data-testid="team-members" className={SECTION}>
      <h3 id="team-members-title" className={HEADING}>{t("成员与角色")}</h3>
      <ul className="m-0 flex list-none flex-col gap-2 p-0">
        {members.map((member) => <li key={member.bot_id} data-testid={`team-member-${member.bot_id}`} data-status={member.status} data-activity={member.activity || undefined} className="flex min-w-0 items-center justify-between gap-2">
          <span className="flex min-w-0 items-center gap-1.5">
            <UserRound aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
            <span className="min-w-0 text-small text-ink [overflow-wrap:anywhere]">{member.name}{member.host && <span className="ml-1 text-caption text-brand">{t("主持")}</span>}{member.role && <span className="text-muted-foreground"> · {member.role}</span>}</span>
          </span>
          <StatusBadge kind={member.kind}>{t(member.phrase)}</StatusBadge>
        </li>)}
      </ul>
    </section>

    <section aria-labelledby="team-schedule-title" data-testid="team-schedule" data-kind={schedule.kind} className={SECTION}>
      <h3 id="team-schedule-title" className={cn(HEADING, "flex items-center gap-1.5")}><CalendarClock aria-hidden="true" className="size-4 text-muted-foreground" />{t("定时触发")}</h3>
      <p data-testid="team-schedule-text" className="m-0 text-small text-ink [overflow-wrap:anywhere]">{scheduleParts.join(" · ")}</p>
      {schedule.active && schedule.instruction && <p className="m-0 line-clamp-2 text-caption text-ink-2 [overflow-wrap:anywhere]">{schedule.instruction}</p>}
      {schedule.active && <p data-testid="team-schedule-last" className="m-0 text-caption text-muted-foreground">{t("上次触发")}：{schedule.last ? formatDateTime(schedule.last, locale) : t("尚未触发")}</p>}
      <Button type="button" size="sm" variant="outline" className="self-start" data-testid="team-schedule-setup" onClick={onSettings}>{schedule.kind === "temporary" ? t("转为长期群组后可设置") : schedule.active ? t("修改定时") : t("去设置定时")}</Button>
    </section>

    <AlertDialog open={confirmId !== null} onOpenChange={(next) => { if (!next) setConfirmId(null); }}>
      <AlertDialogContent size="sm" data-testid="team-note-confirm">
        <AlertDialogHeader>
          <AlertDialogTitle>{t("删除这条资料？")}</AlertDialogTitle>
          <AlertDialogDescription>{t("所有成员都将不再看到它，原消息不受影响。")}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel data-testid="team-note-confirm-cancel">{t("取消")}</AlertDialogCancel>
          <AlertDialogAction variant="destructive" data-testid="team-note-confirm-remove" onClick={() => void confirmRemove()}>{t("删除")}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  </aside>;
}
