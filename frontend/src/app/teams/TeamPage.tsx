import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { Check, ChevronsUpDown, CopyPlus, PanelRight, PanelRightClose, Plus, Settings2, Users, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { BotAvatar } from "@/components/bot/BotAvatar";
import { Drawer, DrawerClose, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from "@/components/ui/drawer";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";
import { EmptyState } from "../../components/state/EmptyState";
import { ErrorBar } from "../../components/state/ErrorBar";
import { errorReason } from "../../components/state/error-message";
import { notify } from "../../components/state/notify";
import { Skeleton } from "../../components/state/Skeleton";
import type { Bot } from "../../api/bots";
import { useLocale } from "../../i18n";
import { useWorkspace } from "../workspace";
import { usePhone } from "../chat/use-media";
import { addNote, controlTeam, createTeam, removeNote, sendTeam, updateTeam, type Config, type Control, type NoteInput, type Room, type Send } from "./client";
import { TeamChat } from "./TeamChat";
import { TeamProgress } from "./TeamProgress";
import { TeamSettings } from "./TeamSettings";
import {
  SYNC_PHRASE, TEMPLATES, activityPhrase, cloneSeed, isUnread, knownMembers, liveActivity, rowPreview, stopBody, syncStatus, teamParam, teamPath, templateReady,
  templateSeed, type LiveActivity, type Seen, type SyncStatus,
} from "./team-page-model.mjs";
import { errorStatus, useTeamList, useTeamRoom, useTeamSeen, type TeamList } from "./use-team-sync";

// 投研群组 (#/teams, #/teams/:teamId): the owner's private groups, a conversation first.  The chat canvas fills the page with the group's
// header above it (who is in it, a quiet live dot); 群详情 (progress, schedule, shared notes and pins) is a column on a desktop and a
// drawer on a phone, closed until asked for.  The chat is never unmounted by the panel: it sits in one place of the tree whatever the panel
// does.  Reading and polling live in use-team-sync; which copy wins, the seeds and the row texts in team-page-model.

type Settings = { kind: "create"; seed: Config | null; key: number } | { kind: "edit" };

const TOUCH = "max-lg:h-11 max-lg:min-w-11";

function stampOf(iso: string, locale: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.valueOf())) return "";
  const now = new Date();
  const today = date.getFullYear() === now.getFullYear() && date.getMonth() === now.getMonth() && date.getDate() === now.getDate();
  return today ? date.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" }) : date.toLocaleDateString(locale, { month: "numeric", day: "numeric" });
}

function failureText(error: unknown, t: (text: string) => string): string {
  return errorStatus(error) === 409 ? t("这个群刚被修改过，已载入最新内容，请检查后再保存。") : errorReason(error, t);
}

function botNameOf(bots: Bot[], botId: string | null | undefined): string {
  return bots.find((bot) => bot.id === botId)?.name ?? "";
}

/** "Mia 正在输入": what the group is doing right now, or "" when it is quiet. */
function activityText(room: Room | null, bots: Bot[], t: (text: string) => string): string {
  const live: LiveActivity | null = liveActivity(room);
  if (!live) return "";
  if (live.others > 0 && room?.run?.tasks.some(j => j.background && j.status === "running")) {
    return t("群里有研究正在进行");
  }
  const name = botNameOf(bots, live.botId);
  return t(activityPhrase(live, name !== "")).replace("{name}", name).replace("{n}", String(live.others + 1));
}

/** The people of a group as overlapping avatars (up to `max`, then +n). */
function MemberStack({ room, bots, size = 24, max = 3, ring = "ring-background" }: { room: Room; bots: Bot[]; size?: number; max?: number; ring?: string }) {
  const known = knownMembers(room, bots);
  if (known.length === 0) {
    return <span aria-hidden="true" className="flex shrink-0 items-center justify-center rounded-full bg-sunken text-muted-foreground" style={{ width: size, height: size }}><Users className="size-4" /></span>;
  }
  const shown = known.slice(0, max);
  const extra = room.members.length - shown.length;
  return <span aria-hidden="true" data-testid="team-member-stack" className="flex shrink-0 items-center -space-x-2">
    {shown.map(({ bot }) => <span key={bot.id} className={cn("flex rounded-full bg-background ring-2", ring)}><BotAvatar avatar={bot.avatar} look={bot.look} name={bot.name} seed={bot.id} size={size} /></span>)}
    {extra > 0 && <span className={cn("relative flex items-center justify-center rounded-full bg-sunken px-1 text-caption text-muted-foreground ring-2", ring)} style={{ minWidth: size, height: size }}>+{extra}</span>}
  </span>;
}

/** The quiet live dot beside the title.  It says "live" while a run works, "synced" at rest and "interrupted" when the last read failed. */
function SyncDot({ status }: { status: SyncStatus }) {
  const { t } = useLocale();
  if (status === "none") return null;
  const text = t(SYNC_PHRASE[status]);
  return <span data-testid="team-sync-indicator" data-state={status} title={text} className="inline-flex size-6 shrink-0 items-center justify-center max-lg:size-8">
    <span aria-hidden="true" className={cn("size-2 rounded-full", status === "live" && "bg-success motion-safe:animate-pulse", status === "idle" && "bg-muted-foreground opacity-40", status === "stale" && "bg-danger")} />
    <span className="sr-only">{text}</span>
  </span>;
}

function UnreadDot({ className = "" }: { className?: string }) {
  const { t } = useLocale();
  return <span data-testid="team-unread" className={cn("inline-flex shrink-0", className)}><span aria-hidden="true" className="size-2 rounded-full bg-brand" /><span className="sr-only">{t("有新动态")}</span></span>;
}

/** The header's title: avatars and name of the open group, and a menu to jump to another group or back to the list. */
function GroupSelect({ list, seen, current, currentId, bots, onPick, onAll }: {
  list: TeamList; seen: Seen; current: Room | null; currentId: string; bots: Bot[]; onPick: (id: string) => void; onAll: () => void;
}) {
  const { t } = useLocale();
  const { teams } = list;
  const names = current ? knownMembers(current, bots).map(({ bot }) => bot.name) : [];
  const subtitle = activityText(current, bots, t) || (names.length > 0 ? names.join(" · ") : current ? t("{n} 位成员").replace("{n}", String(current.members.length)) : "");
  return <DropdownMenu modal={false} onOpenChange={(open) => { if (open) list.reload(); }}>
    <DropdownMenuTrigger asChild>
      <Button type="button" variant="ghost" data-testid="team-selector" aria-label={t("切换群组")} className="h-12 min-w-0 max-w-full justify-start gap-2.5 px-2 py-1 text-left max-lg:h-12">
        {current ? <MemberStack room={current} bots={bots} /> : <Users aria-hidden="true" className="text-muted-foreground" />}
        <span className="flex min-w-0 flex-col items-start">
          <span data-testid="team-title" className="max-w-full truncate text-body font-medium leading-5 text-ink">{current?.name || t("投研群组")}</span>
          {subtitle && <span data-testid="team-subtitle" className={cn("max-w-full truncate text-caption font-normal leading-4", activityText(current, bots, t) ? "text-brand" : "text-muted-foreground")}>{subtitle}</span>}
        </span>
        <ChevronsUpDown aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" />
      </Button>
    </DropdownMenuTrigger>
    <DropdownMenuContent align="start" className="w-72 max-w-[calc(100vw-1.5rem)]">
      {teams === null
        ? list.error
          ? <DropdownMenuItem data-testid="team-select-retry" onSelect={(event) => { event.preventDefault(); list.reload(); }}>{t("群组列表读取失败，点这里重试")}</DropdownMenuItem>
          : <p role="status" className="px-2 py-1.5 text-small text-muted-foreground">{t("正在读取")}</p>
        : teams.length === 0
          ? <p className="px-2 py-1.5 text-small text-muted-foreground">{t("还没有群组")}</p>
          : teams.map((team) => <DropdownMenuItem key={team.id} data-testid="team-option" data-team-id={team.id} data-current={team.id === currentId || undefined} onSelect={() => onPick(team.id)}>
            <Check aria-hidden="true" className={team.id === currentId ? "" : "invisible"} />
            <span className="min-w-0 flex-1 truncate">{team.name}</span>
            {team.id !== currentId && isUnread(team, seen) && <UnreadDot />}
          </DropdownMenuItem>)}
      <DropdownMenuSeparator />
      <DropdownMenuItem data-testid="team-all" onSelect={onAll}>{t("全部群组")}</DropdownMenuItem>
    </DropdownMenuContent>
  </DropdownMenu>;
}

function GroupRow({ team, bots, seen }: { team: Room; bots: Bot[]; seen: Seen }) {
  const { t, locale } = useLocale();
  const unread = isUnread(team, seen);
  const activity = activityText(team, bots, t);
  const preview = rowPreview(team);
  const stamp = stampOf(team.updated_at, locale);
  const line = activity
    || (preview.kind === "message" ? `${preview.from === "user" ? t("我") : preview.who}${preview.from === "user" || preview.who ? "：" : ""}${preview.text}` : preview.kind === "topic" ? preview.text : t("还没有消息"));
  return <li className="min-w-0">
    <Link to={teamPath(team.id)} data-testid="team-card" data-team-id={team.id} data-unread={unread || undefined}
      className="flex min-h-[4.25rem] min-w-0 items-center gap-3 px-3 py-2.5 outline-none transition-colors hover:bg-accent focus-visible:bg-accent focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring">
      <MemberStack room={team} bots={bots} size={28} max={2} ring="ring-surface" />
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <div className="flex min-w-0 items-baseline gap-2">
          <h2 className={cn("min-w-0 truncate text-body text-ink", unread ? "font-semibold" : "font-medium")}>{team.name}</h2>
          {team.temporary && <span className="shrink-0 text-caption text-muted-foreground">{t("临时")}</span>}
          {stamp && <time dateTime={team.updated_at} className="ml-auto shrink-0 text-caption text-muted-foreground">{stamp}</time>}
        </div>
        <div className="flex min-w-0 items-center gap-2">
          <span className={cn("min-w-0 flex-1 truncate text-small [overflow-wrap:anywhere]", activity ? "text-brand" : unread ? "text-ink-2" : "text-muted-foreground")}>{line}</span>
          {unread && <UnreadDot />}
        </div>
      </div>
    </Link>
  </li>;
}

function GroupList({ list, bots, seen, onCreate }: { list: TeamList; bots: Bot[]; seen: Seen; onCreate: (seed: Config | null) => void }) {
  const { t } = useLocale();
  const { teams } = list;
  const ready = templateReady(bots);
  let content: ReactNode;
  if (teams === null) {
    content = list.error
      ? <ErrorBar error={list.error} onRetry={list.reload} retrying={list.loading} />
      : <div role="status" aria-busy="true" className="flex flex-col gap-2"><span className="sr-only">{t("正在读取")}</span>{[0, 1, 2, 3].map((n) => <Skeleton key={n} className="h-16" />)}</div>;
  } else if (teams.length === 0) {
    content = <EmptyState title={t("还没有投研群组")} description={t("拉几个 bot 进群，像聊天一样讨论一个标的或主题，需要时让它们去查资料，结果留在群里。")} className="rounded-md border border-dashed border-line">
      <div className="mt-2 flex flex-wrap items-center justify-center gap-2">
        <Button type="button" size="sm" data-testid="team-empty-create" className="max-lg:h-11" onClick={() => onCreate(null)}><Plus aria-hidden="true" />{t("新建群")}</Button>
        {ready && TEMPLATES.map((item) => <Button key={item.id} type="button" variant="outline" size="sm" data-testid={`team-empty-template-${item.id}`} className="max-lg:h-11" onClick={() => onCreate(templateSeed(item, bots, t))}>{t(item.name)}</Button>)}
      </div>
    </EmptyState>;
  } else {
    content = <>
      {list.error && <ErrorBar error={list.error} onRetry={list.reload} retrying={list.loading} />}
      <ul className="m-0 flex list-none flex-col divide-y divide-line overflow-hidden rounded-md border border-line bg-surface p-0">
        {teams.map((team) => <GroupRow key={team.id} team={team} bots={bots} seen={seen} />)}
      </ul>
    </>;
  }
  return <div data-testid="team-list" className="min-h-0 flex-1 overflow-y-auto">
    <div className="mx-auto flex w-full max-w-[720px] flex-col gap-4 p-3 lg:p-6">{content}</div>
  </div>;
}

export function TeamPage() {
  const { t } = useLocale();
  const ws = useWorkspace();
  const navigate = useNavigate();
  const phone = usePhone();
  const raw = useParams().teamId;
  const teamId = teamParam(raw);
  const invalid = raw !== undefined && teamId === "";
  const owner = ws.personal;
  const bots = ws.bots.bots;
  const canConfigure = ws.bots.loaded;

  const list = useTeamList(owner, teamId === "" && !invalid);
  const sync = useTeamRoom(owner && !invalid ? teamId : "", list.patch);
  const { view, act, latest, refresh } = sync;
  const room = view.room;
  const { seen, mark, baseline, flush } = useTeamSeen();

  const [settings, setSettings] = useState<Settings | null>(null);
  // The side panel (群详情) is closed until the reader opens it, on a desktop as on a phone.
  const [panelOpen, setPanelOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const opened = useRef(0);
  const settingsOpen = useRef(false);
  settingsOpen.current = settings !== null;

  // Another group, or the list: a settings dialog of the old group and a drawer over it do not follow.
  useEffect(() => { setSettings((s) => (s?.kind === "edit" ? null : s)); setDrawerOpen(false); }, [teamId]);
  // A save that fails under the settings dialog is told in a toast (the page's own banner is behind the dialog).
  useEffect(() => { if (sync.actionError && settingsOpen.current) notify.error(failureText(sync.actionError, t)); }, [sync.actionError, t]);

  // Unread dots: groups first met count as seen; the open group counts as seen up to what is on screen while the page is visible.
  const known = list.teams;
  useEffect(() => { if (known) baseline(known); }, [known, baseline]);
  // Changing group (or going back to the list) shows what the group just left behind as seen.
  useEffect(() => { flush(); }, [teamId, flush]);
  const roomId = room?.id, roomStamp = room?.updated_at;
  useEffect(() => {
    if (!roomId || !roomStamp) return;
    const see = () => { if (!document.hidden) mark(roomId, roomStamp); };
    see();
    document.addEventListener("visibilitychange", see);
    return () => document.removeEventListener("visibilitychange", see);
  }, [roomId, roomStamp, mark]);

  const botIds = useMemo(() => bots.map((bot) => bot.id), [bots]);
  const openCreate = useCallback((seed: Config | null) => { opened.current += 1; setSettings({ kind: "create", seed, key: opened.current }); }, []);

  const run = useCallback(async (call: (id: string) => Promise<Room>): Promise<boolean> => {
    const current = latest();
    return current ? (await act(() => call(current.id))) !== null : false;
  }, [act, latest]);
  const onSend = useCallback((body: Send) => run((id) => sendTeam(id, body)), [run]);
  const onNote = useCallback((body: NoteInput) => run((id) => addNote(id, body)), [run]);
  const onRemoveNote = useCallback((noteId: string) => run((id) => removeNote(id, noteId)), [run]);
  const onControl = useCallback((body: Control) => run((id) => controlTeam(id, body)), [run]);
  // The composer's stop button: the same control action as the panel's, aimed at the run that works at the moment of the click.
  const onStop = useCallback(async (): Promise<boolean> => {
    const body = stopBody(latest());
    return body ? onControl(body) : false;
  }, [latest, onControl]);

  const onSave = useCallback(async (config: Config): Promise<boolean> => {
    if (settings?.kind === "create") {
      const created = await act(() => createTeam(config), { detached: true });
      if (!created) return false;
      setSettings(null);
      navigate(teamPath(created.id));
      return true;
    }
    const current = latest();
    if (!current) return false;
    // The newest version we have, not the one the dialog was opened on: a run saves the room as it goes, and a stale number would refuse every save.
    const saved = await act(() => updateTeam(current.id, config, current.version));
    if (!saved) return false;
    setSettings(null);
    return true;
  }, [settings, act, latest, navigate]);

  const showProgress = useCallback(() => { if (phone) setDrawerOpen(true); else setPanelOpen(true); refresh(); }, [phone, refresh]);
  const toggleProgress = useCallback(() => { if (phone) setDrawerOpen((open) => !open); else setPanelOpen((open) => !open); }, [phone]);
  const openSettings = useCallback(() => { setDrawerOpen(false); setSettings({ kind: "edit" }); }, []);
  // A search hit in the panel scrolls the chat to the message: on a phone the drawer covers the chat, so it closes.
  const onJump = useCallback(() => { if (phone) setDrawerOpen(false); }, [phone]);

  if (!owner) {
    return <main data-testid="teams-guest" className="flex min-w-0 flex-1 flex-col items-center justify-center p-4">
      <EmptyState title={t("投研群组")} description={t("登录个人聊天后才能使用投研群组。")} />
    </main>;
  }

  const progressShown = phone ? drawerOpen : panelOpen;
  const current = room ?? list.teams?.find((team) => team.id === teamId) ?? null;
  const missing = invalid || view.status === "missing";
  const progress = room ? <TeamProgress room={room} bots={bots} busy={sync.busy} onControl={onControl} onNote={onNote} onRemoveNote={onRemoveNote} onSettings={openSettings} onJump={onJump} /> : null;
  const actionBtn = `shrink-0 ${TOUCH}`;
  const label = "max-lg:sr-only";
  const cloneRoom = () => { if (room) openCreate(cloneSeed(room, botIds, t("副本"))); };

  return <>
    <main data-testid="teams-page" aria-label={t("投研群组")} data-view={teamId ? "room" : "list"}
      className="flex h-[calc(100dvh_-_3.5rem_-_env(safe-area-inset-bottom,0px))] min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background lg:h-dvh">
      <header className="flex min-h-14 shrink-0 items-center gap-1 border-b border-line px-2 lg:px-4">
        <h1 className="min-w-0 flex-1 text-body text-ink">
          {teamId && !missing
            ? <GroupSelect list={list} seen={seen} current={current} currentId={teamId} bots={bots} onPick={(id) => navigate(teamPath(id))} onAll={() => navigate(teamPath())} />
            : <span className="px-2 font-medium">{t("投研群组")}</span>}
        </h1>
        {room && <SyncDot status={syncStatus(room, { stale: view.stale !== null })} />}
        <div className="flex shrink-0 items-center gap-1">
          <DropdownMenu modal={false}>
            <DropdownMenuTrigger asChild>
              <Button type="button" variant={teamId ? "ghost" : "default"} size="sm" disabled={!canConfigure} data-testid="team-new" aria-label={t("新建群")} className={actionBtn}>
                <Plus aria-hidden="true" /><span className={teamId ? label : ""}>{t("新建群")}</span>
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-64 max-w-[calc(100vw-1.5rem)]">
              <DropdownMenuItem data-testid="team-new-blank" onSelect={() => openCreate(null)}><Plus aria-hidden="true" />{t("空白新群")}</DropdownMenuItem>
              {room && phone && <DropdownMenuItem data-testid="team-clone" disabled={!canConfigure} onSelect={cloneRoom}><CopyPlus aria-hidden="true" />{t("复制为新群")}</DropdownMenuItem>}
              <DropdownMenuSeparator />
              <DropdownMenuLabel>{t("从模板开始")}</DropdownMenuLabel>
              {TEMPLATES.map((item) => <DropdownMenuItem key={item.id} data-testid={`team-template-${item.id}`} disabled={!templateReady(bots)} onSelect={() => openCreate(templateSeed(item, bots, t))}>{t(item.name)}</DropdownMenuItem>)}
              {!templateReady(bots) && <p className="px-2 py-1.5 text-caption text-muted-foreground">{t("模板需要至少 2 个 bot。")}</p>}
            </DropdownMenuContent>
          </DropdownMenu>
          {room && <>
            {!phone && <Button type="button" variant="ghost" size="sm" disabled={!canConfigure} data-testid="team-clone" aria-label={t("复制为新群")} title={t("复制为新群")} className={actionBtn} onClick={cloneRoom}>
              <CopyPlus aria-hidden="true" /><span className={label}>{t("复制为新群")}</span>
            </Button>}
            <Button type="button" variant="ghost" size="sm" disabled={!canConfigure} data-testid="team-settings-open" aria-label={t("群设置")} title={t("群设置")} className={actionBtn} onClick={openSettings}>
              <Settings2 aria-hidden="true" /><span className={label}>{t("群设置")}</span>
            </Button>
            <Button type="button" variant="ghost" size="sm" data-testid="team-progress-toggle" aria-expanded={progressShown} aria-controls={phone ? "team-progress-drawer" : "team-progress-aside"}
              aria-label={t("群详情")} title={t("群详情")} className={`${actionBtn} aria-expanded:bg-accent`} onClick={toggleProgress}>
              {progressShown && !phone ? <PanelRightClose aria-hidden="true" /> : <PanelRight aria-hidden="true" />}<span className={label}>{t("群详情")}</span>
            </Button>
          </>}
        </div>
      </header>

      {room && sync.view.stale !== null && <div data-testid="team-sync-error" className="shrink-0 px-3 pt-2">
        <ErrorBar message={t("同步失败，当前显示的是上次读取的内容，稍后会自动重试。")} onRetry={refresh} retrying={sync.reading} />
      </div>}
      {sync.actionError !== null && settings === null && <div data-testid="team-action-error" className="shrink-0 px-3 pt-2">
        <ErrorBar message={failureText(sync.actionError, t)}>
          <button type="button" data-testid="team-action-dismiss" onClick={sync.clearActionError} className="inline-flex h-8 items-center rounded-sm px-3 text-small text-ink-2 outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring max-lg:h-11">{t("知道了")}</button>
        </ErrorBar>
      </div>}

      {missing
        ? <div data-testid="team-missing" className="min-h-0 flex-1 overflow-y-auto">
          <EmptyState title={t("找不到这个群")} description={t("它可能不存在，或不属于当前账号。")} action={{ label: t("返回群组列表"), to: teamPath() }} />
        </div>
        : !teamId
          ? <GroupList list={list} bots={bots} seen={seen} onCreate={openCreate} />
          : <div className="flex min-h-0 min-w-0 flex-1">
            <section data-testid="team-chat-region" aria-label={t("群聊")} className="flex min-h-0 min-w-0 flex-1 flex-col">
              {room
                ? <div className="flex min-h-0 min-w-0 flex-1 flex-col [&>*]:min-h-0 [&>*]:flex-1">
                  <TeamChat key={room.id} room={room} bots={bots} busy={sync.busy} onSend={onSend} onNote={onNote} onProgress={showProgress} onStop={onStop} />
                </div>
                : view.status === "error"
                  ? <div className="p-4"><ErrorBar error={view.error} onRetry={refresh} retrying={sync.reading} /></div>
                  : <div role="status" aria-busy="true" className="flex flex-col gap-3 p-4"><span className="sr-only">{t("正在读取")}</span><Skeleton className="h-10 w-2/3" /><Skeleton className="h-24" /><Skeleton className="h-16 w-3/4" /></div>}
            </section>
            {!phone && panelOpen && room && <aside id="team-progress-aside" data-testid="team-progress-aside" aria-label={t("群详情")} className="flex w-[345px] shrink-0 flex-col border-l border-line bg-surface">
              <div className="flex h-11 shrink-0 items-center justify-between gap-2 border-b border-line pl-4 pr-1">
                <h2 className="min-w-0 truncate text-small font-medium text-ink">{t("群详情")}</h2>
                <Button type="button" variant="ghost" size="icon-sm" data-testid="team-progress-collapse" aria-label={t("收起")} onClick={() => setPanelOpen(false)}><X aria-hidden="true" /></Button>
              </div>
              <div className="min-h-0 flex-1 overflow-y-auto">{progress}</div>
            </aside>}
          </div>}
    </main>

    {phone && room && <Drawer open={drawerOpen} onOpenChange={setDrawerOpen} direction="right">
      <DrawerContent id="team-progress-drawer" data-testid="team-progress-drawer" aria-describedby="team-progress-description" className="data-[vaul-drawer-direction=right]:w-full data-[vaul-drawer-direction=right]:sm:max-w-sm">
        <DrawerHeader className="flex-row items-center justify-between gap-2 border-b border-line py-2 pr-2">
          <div className="min-w-0">
            <DrawerTitle className="text-title-s">{t("群详情")}</DrawerTitle>
            <DrawerDescription id="team-progress-description" className="sr-only">{t("群聊动态、后台研究和共享笔记。")}</DrawerDescription>
          </div>
          <DrawerClose asChild><Button type="button" variant="ghost" size="icon" data-testid="team-progress-close" aria-label={t("关闭")} className="size-11"><X aria-hidden="true" /></Button></DrawerClose>
        </DrawerHeader>
        <div className="min-h-0 flex-1 overflow-y-auto pb-[env(safe-area-inset-bottom,0px)]">{progress}</div>
      </DrawerContent>
    </Drawer>}

    {settings?.kind === "create" && <TeamSettings key={`create:${settings.key}`} room={null} seed={settings.seed} bots={bots} busy={sync.busy} onSave={onSave} onClose={() => setSettings(null)} />}
    {settings?.kind === "edit" && room && <TeamSettings key={`edit:${room.id}`} room={room} seed={null} bots={bots} busy={sync.busy} onSave={onSave} onClose={() => setSettings(null)} />}
  </>;
}
