import { useState, type FormEvent, type ReactNode } from "react";
import { CalendarClock, FileText, Pause, Play, Quote, RotateCcw, Search, Square, Trash2, UserRound } from "lucide-react";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog";
import { StatusBadge } from "@/components/StatusBadge";
import type { Bot } from "../../api/bots";
import { formatDateTime, useLocale } from "../../i18n";
import { modeLabel, type Control, type NoteInput, type Room } from "./client";
import { NOTE_MAX, SYMBOL_MAX, SYMBOL_PATTERN, alternates, controlBody, filterNotes, liveNames, memberRows, noteDraft, noteOrigin, progressCounts, runActions, runState, scheduleView, stageRows } from "./team-progress.mjs";

const SECTION = "flex min-w-0 flex-col gap-3 rounded-md border border-line bg-surface p-3";
const HEADING = "m-0 text-title-s text-ink";
const SELECT = "h-8 min-w-0 flex-1 rounded-sm border border-input bg-background px-2 text-small text-ink outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:opacity-50";

/** Scroll to a message of the chat if it is on this page (the chat marks each message with id `team-message-<id>` or `data-message-id`); false when it is not. */
function jumpToMessage(id: string): boolean {
  const target = document.getElementById(`team-message-${id}`) ?? document.querySelector<HTMLElement>(`[data-message-id="${CSS.escape(id)}"]`);
  if (!target) return false;
  const calm = typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  target.scrollIntoView({ block: "center", behavior: calm ? "auto" : "smooth" });
  return true;
}

/**
 * The side panel of a research team (投研群组 5.4): the live stage of the current run for each bot, the members and their roles, the run's controls
 * (pause, resume, stop, summarize early, retry a failed task with the same or another member), the schedule, and the shared pin archive.  It makes no
 * request itself: every action goes through the callbacks, and the panel waits for the answer before it lets go of a button.
 */
export function TeamProgress({ room, bots, busy, onControl, onNote, onRemoveNote, onSettings }: {
  room: Room;
  bots: Bot[];
  busy: boolean;
  onControl: (body: Control) => Promise<boolean>;
  onNote: (body: NoteInput) => Promise<boolean>;
  onRemoveNote: (noteId: string) => Promise<boolean>;
  onSettings: () => void;
}) {
  const { t, locale } = useLocale();
  const [pending, setPending] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [text, setText] = useState("");
  const [symbol, setSymbol] = useState("");
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [pick, setPick] = useState<Record<string, string>>({});
  const [missing, setMissing] = useState<string | null>(null);

  const run = room.run;
  const locked = busy || pending !== null;
  const counts = progressCounts(run);
  const actions = runActions(run);
  const state = run ? runState(run.status) : null;
  const live = liveNames(room, bots);
  const members = memberRows(room, bots);
  const stages = stageRows(room, bots);
  const schedule = scheduleView(room);
  const notes = filterNotes(room.notes, query);
  const draft = noteDraft(text, symbol);

  async function guarded(key: string, work: () => Promise<boolean>): Promise<boolean> {
    if (pending !== null) return false;
    setPending(key);
    try { return await work(); } finally { setPending(null); }
  }
  const control = (key: string, action: Control["action"], extra?: { task_id?: string; bot_id?: string }) => {
    if (!run) return;
    void guarded(key, () => onControl(controlBody(action, run, extra)));
  };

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

  return <aside data-testid="team-progress" aria-label={t("研究进度")} className="flex min-w-0 flex-col gap-3 p-3 sm:p-4">
    <section aria-labelledby="team-run-title" data-testid="team-run" data-status={run?.status ?? "none"} className={SECTION}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <h3 id="team-run-title" className={HEADING}>{t("当前研讨")}</h3>
        {run && state && <StatusBadge kind={state.kind}><span data-testid="team-run-status">{t(state.phrase)}</span></StatusBadge>}
      </div>
      {!run
        ? <p data-testid="team-run-empty" className="m-0 text-small text-ink-2">{t("还没有研讨。在聊天里提出问题后，每位成员的进展会显示在这里。")}</p>
        : <>
          <p data-testid="team-run-question" className="m-0 line-clamp-3 text-small text-ink [overflow-wrap:anywhere]">{run.question}</p>
          <dl className="m-0 grid grid-cols-3 gap-2 text-center">
            {([[t("模式"), t(modeLabel(run.mode)), "team-run-mode"], [t("轮次"), `${Math.min(Math.max(run.round, 1), run.rounds)}/${run.rounds}`, "team-run-round"], [t("派发次数"), String(run.calls), "team-run-calls"]] as const).map(([label, value, id]) =>
              <div key={id} title={id === "team-run-calls" ? t("按任务派发统计（计划、发言、总结），不是模型请求的精确次数；读取资料和重试可能产生更多请求，不代表费用。") : undefined} className="min-w-0 rounded-sm bg-sunken px-1 py-1.5"><dt className="text-caption text-muted-foreground">{label}</dt><dd data-testid={id} className="m-0 truncate text-small tabular-nums text-ink">{value}</dd></div>)}
          </dl>
          <p data-testid="team-run-calls-hint" className="m-0 text-caption text-muted-foreground">{t("派发次数按任务统计（计划、发言、总结）。读取资料和重试可能产生更多模型请求，不代表费用。")}</p>
          <div className="flex flex-col gap-1">
            <div role="progressbar" aria-label={t("任务进度")} aria-valuemin={0} aria-valuemax={100} aria-valuenow={counts.percent} data-testid="team-run-bar" className="h-1.5 overflow-hidden rounded-full bg-sunken">
              <div className="h-full bg-brand transition-[width] motion-reduce:transition-none" style={{ width: `${counts.percent}%` }} />
            </div>
            <p data-testid="team-run-live" className="m-0 text-caption text-muted-foreground [overflow-wrap:anywhere]">
              {t("已完成")} {counts.complete}/{counts.total}{counts.failed > 0 && <> · {t("失败")} {counts.failed}</>}
              {live.names.length > 0 && <> · {live.running ? t("正在发言：") : t("下一位：")}{live.names.join("、")}</>}
            </p>
          </div>
          {run.error && <p role="alert" data-testid="team-run-error" className="m-0 rounded-sm border border-line border-l-4 border-l-danger bg-surface px-2 py-1.5 text-small text-ink-2 [overflow-wrap:anywhere]">{t("研讨未能完成")}：{run.error}</p>}
          <div className="flex flex-wrap gap-2">
            {actions.pause && ctl("team-run-pause", "暂停", <Pause aria-hidden="true" />, "pause")}
            {actions.resume && ctl("team-run-resume", "继续", <Play aria-hidden="true" />, "resume")}
            {actions.summarize && ctl("team-run-summarize", "提前总结", <FileText aria-hidden="true" />, "summarize")}
            {actions.stop && ctl("team-run-stop", "停止", <Square aria-hidden="true" />, "stop", "destructive")}
          </div>
        </>}
    </section>

    {run && stages.length > 0 && <section aria-labelledby="team-stage-title" data-testid="team-stages" className={SECTION}>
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
          </li>)}
        </ul>
      </details>)}
    </section>}

    <section aria-labelledby="team-members-title" data-testid="team-members" className={SECTION}>
      <h3 id="team-members-title" className={HEADING}>{t("成员与角色")}</h3>
      <ul className="m-0 flex list-none flex-col gap-2 p-0">
        {members.map((member) => <li key={member.bot_id} data-testid={`team-member-${member.bot_id}`} data-status={member.status} className="flex min-w-0 items-center justify-between gap-2">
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

    <section aria-labelledby="team-notes-title" data-testid="team-notes" className={SECTION}>
      <div className="flex items-baseline justify-between gap-2"><h3 id="team-notes-title" className={HEADING}>{t("共享笔记")}</h3><span data-testid="team-notes-count" className="text-caption tabular-nums text-muted-foreground">{notes.length}/{room.notes.length}</span></div>
      <div className="relative">
        <Search aria-hidden="true" className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
        <Input type="search" value={query} onChange={(event) => setQuery(event.target.value)} aria-label={t("搜索笔记")} placeholder={t("按公司或内容搜索")} data-testid="team-notes-search" className="pl-8" />
      </div>
      {notes.length === 0
        ? <p data-testid="team-notes-empty" className="m-0 text-small text-ink-2">{room.notes.length === 0 ? t("还没有笔记。把重要结论记在这里，所有成员都能看到。") : t("没有符合条件的笔记。")}</p>
        : <ul className="m-0 flex list-none flex-col gap-2 p-0">
          {notes.map((note) => {
            const origin = noteOrigin(room, note);
            const long = Array.from(note.text).length > 200;
            const expanded = open[`note-${note.id}`] === true;
            return <li key={note.id} data-testid={`team-note-${note.id}`} className="flex min-w-0 flex-col gap-1.5 rounded-sm border border-line p-2">
              <div className="flex items-center justify-between gap-2">
                <span className="flex min-w-0 flex-wrap items-center gap-x-2 text-caption text-muted-foreground">
                  {note.symbol && <span className="rounded-sm bg-sunken px-1.5 font-mono text-ink">{note.symbol}</span>}
                  <time dateTime={note.created_at}>{formatDateTime(note.created_at, locale)}</time>
                </span>
                <Button type="button" size="icon-xs" variant="ghost" aria-label={t("删除笔记")} data-testid={`team-note-remove-${note.id}`} disabled={locked} onClick={() => setConfirmId(note.id)}><Trash2 aria-hidden="true" /></Button>
              </div>
              <p className={cn("m-0 whitespace-pre-wrap text-small text-ink [overflow-wrap:anywhere]", long && !expanded && "line-clamp-4")}>{note.text}</p>
              {long && <Button type="button" size="xs" variant="link" className="self-start px-0" data-testid={`team-note-toggle-${note.id}`} aria-expanded={expanded} onClick={() => setOpen((prev) => ({ ...prev, [`note-${note.id}`]: !expanded }))}>{expanded ? t("收起") : t("展开全文")}</Button>}
              {origin && (origin.found
                ? <div className="flex min-w-0 flex-col gap-1 border-l-2 border-line pl-2">
                  <p className="m-0 flex items-start gap-1 text-caption text-ink-2 [overflow-wrap:anywhere]"><Quote aria-hidden="true" className="mt-0.5 size-3 shrink-0" /><span>{origin.author && <span className="text-ink">{origin.author}：</span>}{origin.excerpt}</span></p>
                  <Button type="button" size="xs" variant="link" className="self-start px-0" data-testid={`team-note-jump-${note.id}`} onClick={() => setMissing(jumpToMessage(origin.id) ? null : note.id)}>{t("查看原文")}</Button>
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
        <label className="flex flex-col gap-1 text-caption text-muted-foreground">{t("新笔记")}
          <Textarea value={text} onChange={(event) => setText(event.target.value)} rows={3} placeholder={t("记下结论、数据或待办")} data-testid="team-note-text" aria-invalid={draft.length > NOTE_MAX} />
        </label>
        <div className="flex items-center justify-between gap-2">
          <span data-testid="team-note-count" className={cn("text-caption tabular-nums", draft.length > NOTE_MAX ? "text-danger" : "text-muted-foreground")}>{draft.length}/{NOTE_MAX}</span>
          <Button type="submit" size="sm" data-testid="team-note-add" disabled={locked || !draft.ok}>{t("保存笔记")}</Button>
        </div>
        {draft.length > 0 && !draft.ok && <p role="alert" data-testid="team-note-error" className="m-0 text-caption text-danger">{t(draft.error)}{draft.error === "内容过长" && `（${t("最多")} ${NOTE_MAX} ${t("字")}）`}</p>}
      </form>
    </section>

    <AlertDialog open={confirmId !== null} onOpenChange={(next) => { if (!next) setConfirmId(null); }}>
      <AlertDialogContent size="sm" data-testid="team-note-confirm">
        <AlertDialogHeader>
          <AlertDialogTitle>{t("删除这条笔记？")}</AlertDialogTitle>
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
