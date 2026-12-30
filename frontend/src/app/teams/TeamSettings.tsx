import { useId, useMemo, useRef, useState, type ReactNode } from "react";
import { TeamLineup } from "./TeamLineup";
import { ChevronRight, TriangleAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { StatefulButton } from "@/components/state/StatefulButton";
import type { Bot } from "../../api/bots";
import { useLocale } from "../../i18n";
import { modeLabel, type Config, type Mode, type Room } from "./client";
import {
  LIMITS, MEMO_TEXT, MODE_KEYS, PEER_NOTE, SCHEDULE_KINDS, SCHEDULE_LABELS, TEMPLATES, WEEKDAY_LABELS, advancedUsed, applyLineup, applyTemplate, blankDraft, botLabels, configFromDraft, draftChanged, draftFromConfig,
  memberState, modeHint, needsAck, removeMember, resolveHost, setHost, setMemo, setMode, setRole, setSchedule, setTemporary, size, toggleMember, usesRounds, validateDraft,
  type Draft, type Problem, type ScheduleKind,
} from "./team-settings.mjs";

const ROUND_LABELS = ["1 轮（仅独立开场）", "2 轮（开场 + 1 轮讨论）", "3 轮（开场 + 2 轮讨论）"];
const HOURS = Array.from({ length: 24 }, (_, hour) => hour);
const ACK_MESSAGE = "请先勾选确认：定时运行会重复产生模型费用。";

/** A label, its control, a hint and the problems found; the count shows once the text nears its limit. */
function Field({ id, label, hint, problems, count, children, className = "" }: { id: string; label: string; hint?: string; problems?: Problem[]; count?: { used: number; limit: number }; children: ReactNode; className?: string }) {
  const { t } = useLocale();
  return <div className={`flex min-w-0 flex-col gap-1.5 ${className}`}>
    <div className="flex items-baseline justify-between gap-2">
      <label id={`${id}-label`} htmlFor={id} className="text-small font-medium text-ink">{label}</label>
      {count && count.used > count.limit * 0.8 && <span className={`font-mono text-caption ${count.used > count.limit ? "text-danger" : "text-muted-foreground"}`}>{count.used}/{count.limit}</span>}
    </div>
    {children}
    {hint && <p className="m-0 text-caption text-muted-foreground">{hint}</p>}
    {problems?.map(problem => <p key={problem.message} className="m-0 text-caption text-danger">{t(problem.message)}</p>)}
  </div>;
}

/**
 * 小组设置: create a group (a name, 2 to 6 of the owner's bots with an optional role each, and the group's model) or edit one.  A group chats by default and has
 * no leader; the discussion mode, rounds and the primary member (the API's host_id, filled in automatically) sit under 高级设置 and only apply to automation and
 * explicit tasks.  A schedule is closed and off by default, only for a permanent room, and says what it costs before it is turned on.  It owns its dialog; version
 * conflicts and failures are the parent's: onSave answers false and the dialog stays open.
 */
export function TeamSettings({ room, seed, bots, busy, onSave, onClose }: {
  room: Room | null; seed: Config | null; bots: Bot[]; busy: boolean; onSave: (config: Config) => Promise<boolean>; onClose: () => void;
}) {
  const { t } = useLocale();
  const ids = useId();
  const editing = room !== null;
  const base = useMemo(() => room ? draftFromConfig(room) : blankDraft(), [room]);
  const initial = useMemo(() => room ? draftFromConfig(room) : draftFromConfig(seed), [room, seed]);
  const identity = room ? `room:${room.id}` : `new:${JSON.stringify(seed)}`;
  const [shown, setShown] = useState(identity);
  const [model, setModel] = useState<string | null>(room?.model ?? seed?.model ?? null);
  const [draft, setDraft] = useState<Draft>(initial);
  const [attempted, setAttempted] = useState(false);
  const [ack, setAck] = useState(false);
  const [saving, setSaving] = useState(false);
  const [scheduleOpen, setScheduleOpen] = useState(initial.schedule.kind !== "off");
  const [advancedOpen, setAdvancedOpen] = useState(advancedUsed(initial));
  const [memoOpen, setMemoOpen] = useState<ReadonlySet<string>>(() => new Set());
  const problemsBox = useRef<HTMLDivElement | null>(null);
  if (shown !== identity) { setShown(identity); setDraft(initial); setModel(room?.model ?? seed?.model ?? null); setAttempted(false); setAck(false); setScheduleOpen(initial.schedule.kind !== "off"); setAdvancedOpen(advancedUsed(initial)); setMemoOpen(new Set()); }

  const labels = useMemo(() => botLabels(bots), [bots]);
  const known = useMemo(() => new Set(bots.map(bot => bot.id)), [bots]);
  const removed = draft.members.filter(member => !known.has(member.bot_id));
  const primary = resolveHost(draft);
  const problems: Problem[] = validateDraft(draft, bots);
  const askAck = needsAck(draft, base);
  const blocked = problems.length > 0 || (askAck && !ack);
  const unchanged = editing && !draftChanged(draft, base) && model === (room?.model ?? null);
  const locked = busy || saving;
  const canToggleTemporary = room === null || room.temporary;
  // Before the first save press, a field still to be filled in ("请…") stays quiet; limits that are broken show at once.
  const visible = problems.filter(problem => attempted || !problem.message.startsWith("请"));
  const on = (field: Problem["field"]) => visible.filter(problem => problem.field === field);
  const update = (next: Draft) => setDraft(next);
  const patchSchedule = (patch: Partial<Draft["schedule"]>) => { update(setSchedule(draft, patch)); if (patch.kind !== undefined) setAck(false); };
  const label = (botId: string) => labels.get(botId) ?? `${t("已移除的 bot")} #${botId.slice(0, 4)}`;

  async function submit() {
    if (locked) return;
    setAttempted(true);
    if (blocked) { window.setTimeout(() => problemsBox.current?.focus(), 0); return; }
    setSaving(true);
    let saved = false;
    try { saved = await onSave({ ...configFromDraft(draft), model }); } catch { saved = false; }
    setSaving(false);
    if (saved) onClose();
  }

  const roleProblems = (botId: string) => visible.filter(problem => problem.bot_id === botId && problem.field !== "memo");
  const memoProblems = (botId: string) => visible.filter(problem => problem.bot_id === botId && problem.field === "memo");
  const toggleMemo = (botId: string, open: boolean) => setMemoOpen(prev => { const next = new Set(prev); if (open) next.add(botId); else next.delete(botId); return next; });
  const nameId = `${ids}-name`, topicId = `${ids}-topic`, instructionId = `${ids}-instruction`, symbolId = `${ids}-symbol`, thresholdId = `${ids}-threshold`;
  const schedule = draft.schedule;
  const priced = schedule.kind === "price_above" || schedule.kind === "price_below";
  const timed = schedule.kind === "daily" || schedule.kind === "weekly";
  const triggerClass = "w-full max-md:h-11";

  return <Dialog open onOpenChange={next => { if (!next && !locked) onClose(); }}>
    <DialogContent data-testid="team-settings-dialog" closeLabel={t("关闭")} aria-describedby={`${ids}-description`} onInteractOutside={event => { if (locked) event.preventDefault(); }}
      className="flex max-h-[min(92dvh,860px)] flex-col gap-0 overflow-hidden p-0 sm:max-w-2xl">
      <DialogHeader className="gap-1 border-b border-line p-4 pr-12 sm:p-5 sm:pr-12">
        <DialogTitle className="text-title-s">{editing ? t("小组设置") : t("新建投研小组")}</DialogTitle>
        <DialogDescription id={`${ids}-description`} className="text-small">{t("只有你选的 bot 会加入。群里的消息、共享资料和来源是大家共有的；成员之间没有私信，也不会读取任何 bot 的私聊、你的持仓或档案。")}</DialogDescription>
      </DialogHeader>

      <form className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto p-4 sm:p-5" onSubmit={event => { event.preventDefault(); void submit(); }} noValidate>
        {!editing && <section aria-label={t("从模板开始")} className="flex min-w-0 flex-col gap-1.5">
          <h3 className="m-0 text-small font-medium text-ink">{t("从模板开始")}</h3>
          <div className="grid gap-2 sm:grid-cols-3">
            {TEMPLATES.map(template => <button key={template.id} type="button" data-testid={`team-template-${template.id}`} disabled={locked || bots.length === 0}
              onClick={() => { update(applyTemplate(template, draft, bots, t)); setAck(false); }}
              className="flex min-h-11 min-w-0 flex-col items-start gap-0.5 rounded-md border border-line bg-surface p-2.5 text-left outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50 md:min-h-0">
              <span className="text-small font-medium text-ink">{t(template.name)}</span>
              <span className="text-caption text-muted-foreground">{template.roles.length} {t("个席位")}</span>
            </button>)}
          </div>
          <p className="m-0 text-caption text-muted-foreground">{t("模板会按顺序用你的 bot 填满席位，名称、话题和成员之后都能改；不会开启任何定时，群仍然是普通群聊。")}</p>
        </section>}

        <Field id={nameId} label={t("小组名称")} problems={on("name")} count={{ used: size(draft.name.trim()), limit: LIMITS.name }}>
          <Input id={nameId} data-testid="team-name" value={draft.name} disabled={locked} aria-invalid={on("name").length > 0} autoComplete="off" className="max-md:h-11" onChange={event => update({ ...draft, name: event.target.value })} />
        </Field>
        <Field id={topicId} label={t("研究话题")} hint={t("可选。成员会围绕它聊，也可以以后在群里再补充。")} problems={on("topic")} count={{ used: size(draft.topic.trim()), limit: LIMITS.topic }}>
          <Textarea id={topicId} data-testid="team-topic" rows={3} value={draft.topic} disabled={locked} aria-invalid={on("topic").length > 0} onChange={event => update({ ...draft, topic: event.target.value })} />
        </Field>

        <section aria-label={t("成员")} className="flex min-w-0 flex-col gap-2">
          <div className="flex items-baseline justify-between gap-2">
            <h3 className="m-0 text-small font-medium text-ink">{t("成员")}</h3>
            <span data-testid="team-member-count" className="font-mono text-caption text-muted-foreground">{draft.members.length}/{LIMITS.membersMax}</span>
          </div>
          <p className="m-0 text-caption text-muted-foreground">{t("选择 2 到 6 位成员。@ 或回复某位成员时，由他先答。@所有人会让大家依次回答。")}</p>
          <p data-testid="team-peer-note" className="m-0 text-caption text-muted-foreground">
            {t(PEER_NOTE.chat)} {t(PEER_NOTE.cost)} {t(PEER_NOTE.chair)}
          </p>
          {bots.length === 0 && removed.length === 0 && <p data-testid="team-no-bots" className="m-0 rounded-md border border-line bg-sunken p-3 text-small text-ink-2">{t("还没有可用的 bot。先到 bot 页面创建，再来组建小组。")}</p>}
          <ul className={`m-0 flex list-none flex-col gap-1.5 p-0 ${memoOpen.size ? "" : "md:max-h-[22rem] md:overflow-y-auto"}`}>
            {removed.map(member => <li key={member.bot_id} data-testid="team-member-removed" data-bot-id={member.bot_id} className="flex min-w-0 flex-col gap-1.5 rounded-md border border-danger bg-surface p-2.5">
              <div className="flex min-w-0 items-center justify-between gap-2">
                <span className="min-w-0 text-small text-ink [overflow-wrap:anywhere]">{label(member.bot_id)} · {t("已被移除")}</span>
                <Button type="button" variant="outline" size="sm" data-testid="team-member-drop" disabled={locked} className="max-md:h-11" onClick={() => update(removeMember(draft, member.bot_id))}>{t("从小组去掉")}</Button>
              </div>
              <p className="m-0 text-caption text-muted-foreground">{t("这个 bot 已不在你的列表里，不能再发言；去掉后才能保存。")}</p>
            </li>)}
            {bots.map(bot => {
              const member = draft.members.find(item => item.bot_id === bot.id);
              const chosen = member !== undefined;
              const full = !chosen && draft.members.length >= LIMITS.membersMax;
              const checkId = `${ids}-bot-${bot.id}`;
              return <li key={bot.id} data-testid="team-member-row" data-bot-id={bot.id} data-chosen={chosen} className={`flex min-w-0 flex-col gap-2 rounded-md border bg-surface p-2.5 ${chosen ? "border-line-strong" : "border-line"}`}>
                <div className="flex min-w-0 items-center gap-2.5">
                  <Checkbox id={checkId} data-testid={`team-member-${bot.id}`} checked={chosen} disabled={locked || full} onCheckedChange={() => { update(toggleMember(draft, bot.id, bots)); }} />
                  <label htmlFor={checkId} className="flex min-h-11 min-w-0 flex-1 cursor-pointer flex-col justify-center md:min-h-0">
                    <span className="text-small font-medium text-ink [overflow-wrap:anywhere]">{label(bot.id)}{memberState(bot.id, bots) === "hidden" && <span className="ml-1.5 font-normal text-muted-foreground">{t("已隐藏")}</span>}</span>
                    {bot.title && <span className="text-caption text-muted-foreground [overflow-wrap:anywhere]">{bot.title}</span>}
                  </label>
                </div>
                {member && <div className="flex min-w-0 flex-col gap-1">
                  <Input aria-label={`${label(bot.id)} · ${t("角色")}`} data-testid={`team-role-${bot.id}`} value={member.role} disabled={locked} placeholder={t("角色，例如：风险官，专门找反例")} autoComplete="off"
                    aria-invalid={roleProblems(bot.id).length > 0} className="max-md:h-11" onChange={event => update(setRole(draft, bot.id, event.target.value))} />
                  {roleProblems(bot.id).map(problem => <p key={problem.message} className="m-0 text-caption text-danger">{t(problem.message)}</p>)}
                  <Collapsible open={memoOpen.has(bot.id)} onOpenChange={open => toggleMemo(bot.id, open)} data-testid={`team-memo-fold-${bot.id}`} className="flex min-w-0 flex-col gap-1.5">
                    <CollapsibleTrigger data-testid={`team-memo-toggle-${bot.id}`} className="group/fold flex min-h-11 w-full items-center gap-1.5 rounded-sm text-left text-caption text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring md:min-h-0">
                      <ChevronRight aria-hidden="true" className="size-3.5 shrink-0 transition-transform group-data-[state=open]/fold:rotate-90 motion-reduce:transition-none" />
                      {t(MEMO_TEXT.label)}
                      {(member.memo ?? "").trim() !== "" && <span data-testid={`team-memo-state-${bot.id}`} className={`ml-auto font-mono ${memoProblems(bot.id).length > 0 ? "text-danger" : ""}`}>{size((member.memo ?? "").trim())}/{LIMITS.memo}</span>}
                    </CollapsibleTrigger>
                    <CollapsibleContent>
                      <div className="flex min-w-0 flex-col gap-1.5">
                        <Textarea aria-label={`${label(bot.id)} · ${t(MEMO_TEXT.label)}`} data-testid={`team-memo-${bot.id}`} rows={4} value={member.memo ?? ""} disabled={locked} placeholder={t(MEMO_TEXT.placeholder)}
                          aria-invalid={memoProblems(bot.id).length > 0} aria-describedby={`${checkId}-memo-note`} onChange={event => update(setMemo(draft, bot.id, event.target.value))} />
                        <div id={`${checkId}-memo-note`} className="flex min-w-0 flex-col gap-1">
                          <p className="m-0 text-caption text-muted-foreground">{t(MEMO_TEXT.hint)}</p>
                          <p data-testid="team-memo-warning" className="m-0 text-caption text-ink-2">{t(MEMO_TEXT.warning)}</p>
                        </div>
                      </div>
                    </CollapsibleContent>
                  </Collapsible>
                  {memoProblems(bot.id).map(problem => <p key={problem.message} className="m-0 text-caption text-danger">{t(problem.message)}</p>)}
                </div>}
              </li>;
            })}
          </ul>
          {on("members").map(problem => <p key={problem.message} data-testid="team-members-problem" className={`m-0 text-caption ${attempted ? "text-danger" : "text-muted-foreground"}`}>{t(problem.message)}</p>)}
        </section>

        <fieldset disabled={locked} className="m-0 min-w-0 border-0 p-0">
          <TeamLineup
            bots={bots}
            hostId={primary}
            topic={draft.topic}
            model={model}
            onModel={setModel}
            canSuggest={!editing}
            onSuggest={(name, members) => setDraft(prev => applyLineup(prev, name, members))}
          />
        </fieldset>

        <Collapsible open={advancedOpen} onOpenChange={setAdvancedOpen} data-testid="team-advanced" className="flex min-w-0 flex-col gap-2 rounded-md border border-line bg-surface p-3">
          <CollapsibleTrigger data-testid="team-advanced-toggle" className="group/fold flex min-h-11 w-full items-center gap-1.5 rounded-sm text-left text-small font-medium text-ink outline-none focus-visible:ring-2 focus-visible:ring-ring md:min-h-0">
            <ChevronRight aria-hidden="true" className="size-4 shrink-0 text-muted-foreground transition-transform group-data-[state=open]/fold:rotate-90 motion-reduce:transition-none" />
            {t("高级设置")}
            <span data-testid="team-advanced-state" className="ml-auto text-caption font-normal text-muted-foreground">{t(modeLabel(draft.mode))}</span>
          </CollapsibleTrigger>
          <CollapsibleContent>
            <div className="flex min-w-0 flex-col gap-4 pt-2">
              <p data-testid="team-mode-scope" className="m-0 text-caption text-muted-foreground">{t("这里的设置只用于定时、触发和你在输入框里明确选的一次性任务。平时在群里发消息，一律按群聊进行。")}</p>
              <div className="grid gap-4 sm:grid-cols-2">
                <Field id={`${ids}-mode`} label={t("自动任务的讨论方式")} problems={on("mode")}>
                  <Select value={draft.mode} disabled={locked} onValueChange={value => { const mode = MODE_KEYS.find((item: Mode) => item === value); if (mode) update(setMode(draft, mode)); }}>
                    <SelectTrigger id={`${ids}-mode`} aria-labelledby={`${ids}-mode-label`} data-testid="team-mode" className={triggerClass}><SelectValue /></SelectTrigger>
                    <SelectContent>{MODE_KEYS.map((mode: Mode) => <SelectItem key={mode} value={mode}>{t(modeLabel(mode))}</SelectItem>)}</SelectContent>
                  </Select>
                </Field>
                {usesRounds(draft.mode)
                  ? <Field id={`${ids}-rounds`} label={t("最多几轮")} hint={t("轮数越多，模型调用和费用越高。")} problems={on("rounds")}>
                    <Select value={String(draft.rounds)} disabled={locked} onValueChange={value => update({ ...draft, rounds: Number(value) })}>
                      <SelectTrigger id={`${ids}-rounds`} aria-labelledby={`${ids}-rounds-label`} data-testid="team-rounds" className={triggerClass}><SelectValue /></SelectTrigger>
                      <SelectContent>{ROUND_LABELS.map((text, at) => <SelectItem key={text} value={String(at + 1)}>{t(text)}</SelectItem>)}</SelectContent>
                    </Select>
                  </Field>
                  : <div data-testid="team-rounds-note" data-hint={modeHint(draft.mode)} className="flex min-w-0 flex-col gap-1.5">
                    <span className="text-small font-medium text-ink">{modeHint(draft.mode) === "chat" ? t("群聊") : t("运行阶段")}</span>
                    <p className="m-0 text-caption text-muted-foreground">{modeHint(draft.mode) === "chat" ? t("群聊没有轮数，也没有领队：每位成员用自己的模型、角色和群里的记忆自行判断要不要接话，没有话说就不发言；大家都沉默或没有待处理的事时就停下。")
                      : draft.mode === "host" ? t("主持人先分工，成员各自完成一个工作阶段后，由主持人总结。不需要设置轮数。") : t("成员并行完成一个工作阶段后，由主持人总结。不需要设置轮数。")}</p>
                  </div>}
              </div>
              <div data-testid="team-primary" className="flex min-w-0 flex-col gap-1.5">
                <span className="text-small font-medium text-ink">{t("首选成员")}</span>
                <p className="m-0 text-caption text-muted-foreground">{t("接口需要一位默认成员，已自动选第一位，群聊用不到。只有主持、辩论等明确任务和“让 AI 推荐阵容”会用到他。")}</p>
                {draft.members.length === 0 ? <p className="m-0 text-caption text-muted-foreground">{t("先选择成员。")}</p> : <div className="flex flex-wrap gap-1.5">
                  {draft.members.filter(member => known.has(member.bot_id)).map(member => {
                    const isPrimary = primary === member.bot_id;
                    return <Button key={member.bot_id} type="button" variant={isPrimary ? "default" : "outline"} size="sm" aria-pressed={isPrimary} data-testid={`team-host-${member.bot_id}`} disabled={locked} className="max-md:h-11"
                      onClick={() => update(setHost(draft, member.bot_id))}>{label(member.bot_id)}</Button>;
                  })}
                </div>}
              </div>
            </div>
          </CollapsibleContent>
        </Collapsible>

        <section aria-label={t("临时小组")} className="flex min-w-0 items-start justify-between gap-3 rounded-md border border-line bg-surface p-3">
          <div className="flex min-w-0 flex-col gap-0.5">
            <label id={`${ids}-temporary-label`} htmlFor={`${ids}-temporary`} className="text-small font-medium text-ink">{t("临时小组")}</label>
            <p className="m-0 text-caption text-muted-foreground">{!canToggleTemporary ? t("永久小组不能改回临时。") : draft.temporary ? t("草稿式的小房间，不能设置定时或触发。关闭这个开关就会转为永久小组。") : t("适合一次性讨论。临时小组不能设置定时或触发，之后可以转为永久。")}</p>
          </div>
          <Switch id={`${ids}-temporary`} data-testid="team-temporary" aria-labelledby={`${ids}-temporary-label`} checked={draft.temporary} disabled={locked || !canToggleTemporary}
            onCheckedChange={checked => { update(setTemporary(draft, checked)); setAck(false); if (checked) setScheduleOpen(false); }} />
        </section>

        <Collapsible open={scheduleOpen} onOpenChange={setScheduleOpen} data-testid="team-schedule" className="flex min-w-0 flex-col gap-2 rounded-md border border-line bg-surface p-3">
          <CollapsibleTrigger data-testid="team-schedule-toggle" className="group/fold flex min-h-11 w-full items-center gap-1.5 rounded-sm text-left text-small font-medium text-ink outline-none focus-visible:ring-2 focus-visible:ring-ring md:min-h-0">
            <ChevronRight aria-hidden="true" className="size-4 shrink-0 text-muted-foreground transition-transform group-data-[state=open]/fold:rotate-90 motion-reduce:transition-none" />
            {t("定时与触发")}
            <span data-testid="team-schedule-state" className="ml-auto text-caption font-normal text-muted-foreground">{draft.temporary ? t("临时小组不可用") : t(SCHEDULE_LABELS[schedule.kind])}</span>
          </CollapsibleTrigger>
          <CollapsibleContent>
            {draft.temporary ? <p data-testid="team-schedule-disabled" className="m-0 pt-1 text-small text-ink-2">{t("临时小组不能设置定时或触发。先关闭上面的“临时小组”，把它转为永久小组。")}</p> : <div className="flex min-w-0 flex-col gap-4 pt-2">
              <Field id={`${ids}-kind`} label={t("触发方式")} hint={t("默认关闭。只有你在这里打开，小组才会自己开口。")} problems={on("schedule")}>
                <Select value={schedule.kind} disabled={locked} onValueChange={value => { const kind = SCHEDULE_KINDS.find((item: ScheduleKind) => item === value); if (kind) patchSchedule({ kind }); }}>
                  <SelectTrigger id={`${ids}-kind`} aria-labelledby={`${ids}-kind-label`} data-testid="team-schedule-kind" className={triggerClass}><SelectValue /></SelectTrigger>
                  <SelectContent>{SCHEDULE_KINDS.map((kind: ScheduleKind) => <SelectItem key={kind} value={kind}>{t(SCHEDULE_LABELS[kind])}</SelectItem>)}</SelectContent>
                </Select>
              </Field>
              {schedule.kind !== "off" && <>
                <p data-testid="team-schedule-mode" className="m-0 text-caption text-muted-foreground">{t("定时和触发的运行使用“高级设置”里的讨论方式：")}{t(modeLabel(draft.mode))}</p>
                {timed && <div className="grid gap-4 sm:grid-cols-2">
                  {schedule.kind === "weekly" && <Field id={`${ids}-weekday`} label={t("星期")} problems={on("weekday")}>
                    <Select value={String(schedule.weekday)} disabled={locked} onValueChange={value => patchSchedule({ weekday: Number(value) })}>
                      <SelectTrigger id={`${ids}-weekday`} aria-labelledby={`${ids}-weekday-label`} data-testid="team-schedule-weekday" className={triggerClass}><SelectValue /></SelectTrigger>
                      <SelectContent>{WEEKDAY_LABELS.map((text: string, at: number) => <SelectItem key={text} value={String(at)}>{t(text)}</SelectItem>)}</SelectContent>
                    </Select>
                  </Field>}
                  <Field id={`${ids}-hour`} label={t("时间（北京时间）")} problems={on("hour")}>
                    <Select value={String(schedule.hour)} disabled={locked} onValueChange={value => patchSchedule({ hour: Number(value) })}>
                      <SelectTrigger id={`${ids}-hour`} aria-labelledby={`${ids}-hour-label`} data-testid="team-schedule-hour" className={triggerClass}><SelectValue /></SelectTrigger>
                      <SelectContent>{HOURS.map(hour => <SelectItem key={hour} value={String(hour)}>{String(hour).padStart(2, "0")}:00</SelectItem>)}</SelectContent>
                    </Select>
                  </Field>
                </div>}
                {timed && <p data-testid="team-schedule-timing-hint" className="m-0 text-caption text-muted-foreground">{t("按北京时间运行。新开启的定时不会补跑当前已到的时间点，从下一个时间点开始。")}</p>}
                {priced && <p data-testid="team-schedule-price-hint" className="m-0 text-caption text-muted-foreground">{t("价格触发使用已保存的每日收盘价，不是实时行情。以开启时的收盘价为基准，之后出现穿越才会触发；新开启时不会立即触发当前已满足的条件。")}</p>}
                <div className={priced ? "grid gap-4 sm:grid-cols-2" : "grid gap-4"}>
                  <Field id={symbolId} label={timed ? t("关注的股票代码（可选）") : t("股票代码")} hint={schedule.kind === "filing" ? t("这只股票出现新的 SEC 文件时触发。") : undefined} problems={on("symbol")}>
                    <Input id={symbolId} data-testid="team-schedule-symbol" value={schedule.symbol} disabled={locked} placeholder="AAPL" autoCapitalize="characters" autoComplete="off" spellCheck={false}
                      aria-invalid={on("symbol").length > 0} className="max-md:h-11" onChange={event => patchSchedule({ symbol: event.target.value })} />
                  </Field>
                  {priced && <Field id={thresholdId} label={schedule.kind === "price_above" ? t("上穿价格") : t("下穿价格")} problems={on("threshold")}>
                    <Input id={thresholdId} data-testid="team-schedule-threshold" inputMode="decimal" value={schedule.threshold} disabled={locked} placeholder="200.00" autoComplete="off"
                      aria-invalid={on("threshold").length > 0} className="max-md:h-11" onChange={event => patchSchedule({ threshold: event.target.value })} />
                  </Field>}
                </div>
                <Field id={instructionId} label={t("触发后让小组做什么")} problems={on("instruction")} count={{ used: size(schedule.instruction.trim()), limit: LIMITS.instruction }}>
                  <Textarea id={instructionId} data-testid="team-schedule-instruction" rows={3} value={schedule.instruction} disabled={locked} aria-invalid={on("instruction").length > 0}
                    placeholder={t("例如：汇总这只股票今天的关键变化，并列出需要我关注的风险。")} onChange={event => patchSchedule({ instruction: event.target.value })} />
                </Field>
                <div data-testid="team-schedule-warning" role="note" className="flex min-w-0 gap-2.5 rounded-md border border-line bg-sunken p-3">
                  <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-danger" />
                  <div className="flex min-w-0 flex-col gap-1.5 text-small text-ink-2">
                    <p className="m-0 font-medium text-ink">{t("定时和触发会重复调用模型，每次运行都会产生费用，直到你把它关闭。")}</p>
                    <p data-testid="team-schedule-cost" className="m-0">{t("实际请求次数取决于任务分配、工具调用、轮数和重试，无法提前精确估算，费用可能高于预期。")}</p>
                    <p className="m-0">{t("运行只使用本小组的消息、共享资料和来源，不会读取成员 bot 的私聊、档案、持仓、交易或凭据，也不会向小组之外发送通知。")}</p>
                    {askAck && <label className="flex min-h-11 cursor-pointer items-start gap-2.5 text-ink md:min-h-0">
                      <Checkbox data-testid="team-schedule-ack" checked={ack} disabled={locked} className="mt-0.5" onCheckedChange={checked => setAck(checked === true)} />
                      <span>{t("我知道这会重复产生模型费用，并确认要开启。")}</span>
                    </label>}
                  </div>
                </div>
              </>}
            </div>}
          </CollapsibleContent>
        </Collapsible>

        {attempted && (problems.length > 0 || (askAck && !ack)) && <div ref={problemsBox} tabIndex={-1} role="alert" data-testid="team-settings-problems" className="rounded-md border border-danger bg-surface p-3 text-small text-ink outline-none">
          <ul className="m-0 flex list-none flex-col gap-1 p-0">
            {problems.map((problem, at) => <li key={`${problem.field}-${at}`}>{t(problem.message)}</li>)}
            {askAck && !ack && <li>{t(ACK_MESSAGE)}</li>}
          </ul>
        </div>}
      </form>

      <DialogFooter className="border-t border-line p-4 sm:p-5">
        <Button type="button" variant="ghost" data-testid="team-settings-cancel" disabled={locked} className="max-md:h-11" onClick={onClose}>{t("取消")}</Button>
        <StatefulButton type="button" data-testid="team-settings-save" phase={locked ? "loading" : "idle"} disabled={unchanged && !locked} className="max-md:h-11" onClick={() => void submit()}>{editing ? t("保存") : t("创建小组")}</StatefulButton>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}
