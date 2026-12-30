import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { Check, ChevronsUpDown, CopyPlus, PanelRight, PanelRightClose, Plus, Settings2, Users, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Drawer, DrawerClose, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from "@/components/ui/drawer";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { StatusBadge } from "../../components/StatusBadge";
import { EmptyState } from "../../components/state/EmptyState";
import { ErrorBar } from "../../components/state/ErrorBar";
import { errorReason } from "../../components/state/error-message";
import { notify } from "../../components/state/notify";
import { Skeleton } from "../../components/state/Skeleton";
import { useLocale } from "../../i18n";
import { useWorkspace } from "../workspace";
import { usePhone } from "../chat/use-media";
import { addNote, controlTeam, createTeam, modeLabel, removeNote, sendTeam, updateTeam, type Config, type Control, type NoteInput, type Room, type Send } from "./client";
import { TeamChat } from "./TeamChat";
import { TeamProgress } from "./TeamProgress";
import { TeamSettings } from "./TeamSettings";
import { TEMPLATES, cloneSeed, runBadge, teamParam, teamPath, templateReady, templateSeed, triggerLabel } from "./team-page-model.mjs";
import { errorStatus, useTeamList, useTeamRoom, type TeamList } from "./use-team-sync";

// 投研群组 (#/teams, #/teams/:teamId): the owner's private research groups.  One native chat canvas with the group's header above it and,
// to its right, 研究进度 & 群档案 (a column on a desktop, a drawer on a phone).  The chat is never unmounted by the panel: it sits in one
// place of the tree whatever the panel does.  Reading and polling live in use-team-sync; which copy wins and the seeds in team-page-model.

type Settings = { kind: "create"; seed: Config | null; key: number } | { kind: "edit" };

const TOUCH = "max-lg:h-11 max-lg:min-w-11";

function stampOf(iso: string, locale: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.valueOf()) ? "" : date.toLocaleString(locale, { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function failureText(error: unknown, t: (text: string) => string): string {
  return errorStatus(error) === 409 ? t("这个群刚被修改过，已载入最新内容，请检查后再保存。") : errorReason(error, t);
}

function RunBadge({ room, className = "" }: { room: Room; className?: string }) {
  const { t } = useLocale();
  const badge = runBadge(room);
  return badge ? <StatusBadge kind={badge.kind} className={className}>{t(badge.label)}</StatusBadge> : null;
}

/** The header's title: the open group's name, a menu to jump to another group or back to the list. */
function GroupSelect({ list, currentId, currentName, onPick, onAll }: { list: TeamList; currentId: string; currentName: string; onPick: (id: string) => void; onAll: () => void }) {
  const { t } = useLocale();
  const { teams } = list;
  return <DropdownMenu modal={false} onOpenChange={(open) => { if (open) list.reload(); }}>
    <DropdownMenuTrigger asChild>
      <Button type="button" variant="ghost" size="sm" data-testid="team-selector" aria-label={t("切换群组")} className="h-9 min-w-0 max-w-full gap-1.5 px-2 text-body font-medium text-ink max-lg:h-11">
        <Users aria-hidden="true" className="text-muted-foreground" />
        <span className="min-w-0 truncate">{currentName || t("投研群组")}</span>
        <ChevronsUpDown aria-hidden="true" className="size-3.5 text-muted-foreground" />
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
            <RunBadge room={team} className="h-5" />
          </DropdownMenuItem>)}
      <DropdownMenuSeparator />
      <DropdownMenuItem data-testid="team-all" onSelect={onAll}>{t("全部群组")}</DropdownMenuItem>
    </DropdownMenuContent>
  </DropdownMenu>;
}

function GroupList({ list, bots, onCreate }: { list: TeamList; bots: Parameters<typeof templateReady>[0]; onCreate: (seed: Config | null) => void }) {
  const { t, locale } = useLocale();
  const { teams } = list;
  const ready = templateReady(bots);
  let content: ReactNode;
  if (teams === null) {
    content = list.error
      ? <ErrorBar error={list.error} onRetry={list.reload} retrying={list.loading} />
      : <div role="status" aria-busy="true" className="grid gap-3 sm:grid-cols-2"><span className="sr-only">{t("正在读取")}</span>{[0, 1, 2, 3].map((n) => <Skeleton key={n} className="h-28" />)}</div>;
  } else if (teams.length === 0) {
    content = <EmptyState title={t("还没有投研群组")} description={t("拉几个 bot 进群，围绕一个标的或主题讨论、分工研究，结果留在群里。")} className="rounded-md border border-dashed border-line">
      <div className="mt-2 flex flex-wrap items-center justify-center gap-2">
        <Button type="button" size="sm" data-testid="team-empty-create" className="max-lg:h-11" onClick={() => onCreate(null)}><Plus aria-hidden="true" />{t("新建群")}</Button>
        {ready && TEMPLATES.map((item) => <Button key={item.id} type="button" variant="outline" size="sm" data-testid={`team-empty-template-${item.id}`} className="max-lg:h-11" onClick={() => onCreate(templateSeed(item, bots, t))}>{t(item.name)}</Button>)}
      </div>
    </EmptyState>;
  } else {
    content = <>
      {list.error && <ErrorBar error={list.error} onRetry={list.reload} retrying={list.loading} />}
      <ul className="m-0 grid list-none gap-3 p-0 sm:grid-cols-2">
        {teams.map((team) => {
          const trigger = triggerLabel(team), stamp = stampOf(team.updated_at, locale);
          return <li key={team.id} className="min-w-0">
            <Link to={teamPath(team.id)} data-testid="team-card" data-team-id={team.id} className="flex h-full min-w-0 flex-col gap-2 rounded-md border border-line bg-surface p-4 outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring">
              <span className="flex min-w-0 items-start gap-2">
                <h2 className="min-w-0 flex-1 truncate text-body font-medium text-ink">{team.name}</h2>
                <RunBadge room={team} />
              </span>
              <span className="line-clamp-2 min-h-10 text-small text-muted-foreground [overflow-wrap:anywhere]">{team.topic || t("还没有写主题")}</span>
              <span className="flex flex-wrap items-center gap-x-2 gap-y-1 text-caption text-muted-foreground">
                <span>{t(modeLabel(team.mode))}</span>
                <span aria-hidden="true">·</span>
                <span>{t("{n} 位成员").replace("{n}", String(team.members.length))}</span>
                {team.temporary && <StatusBadge kind="neutral" className="h-5">{t("临时")}</StatusBadge>}
                {trigger && <StatusBadge kind="action" className="h-5">{t(trigger)}</StatusBadge>}
                {stamp && <time dateTime={team.updated_at} className="ml-auto">{stamp}</time>}
              </span>
            </Link>
          </li>;
        })}
      </ul>
    </>;
  }
  return <div data-testid="team-list" className="min-h-0 flex-1 overflow-y-auto">
    <div className="mx-auto flex w-full max-w-[960px] flex-col gap-4 p-4 lg:p-6">{content}</div>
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

  const [settings, setSettings] = useState<Settings | null>(null);
  const [panelOpen, setPanelOpen] = useState(true);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const opened = useRef(0);
  const settingsOpen = useRef(false);
  settingsOpen.current = settings !== null;

  // Another group, or the list: a settings dialog of the old group and a drawer over it do not follow.
  useEffect(() => { setSettings((s) => (s?.kind === "edit" ? null : s)); setDrawerOpen(false); }, [teamId]);
  // A save that fails under the settings dialog is told in a toast (the page's own banner is behind the dialog).
  useEffect(() => { if (sync.actionError && settingsOpen.current) notify.error(failureText(sync.actionError, t)); }, [sync.actionError, t]);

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

  if (!owner) {
    return <main data-testid="teams-guest" className="flex min-w-0 flex-1 flex-col items-center justify-center p-4">
      <EmptyState title={t("投研群组")} description={t("登录个人聊天后才能使用投研群组。")} />
    </main>;
  }

  const progressShown = phone ? drawerOpen : panelOpen;
  const current = room ?? list.teams?.find((team) => team.id === teamId) ?? null;
  const missing = invalid || view.status === "missing";
  const progress = room ? <TeamProgress room={room} bots={bots} busy={sync.busy} onControl={onControl} onNote={onNote} onRemoveNote={onRemoveNote} onSettings={openSettings} /> : null;
  const actionBtn = `shrink-0 ${TOUCH}`;
  const label = "max-lg:sr-only";

  return <>
    <main data-testid="teams-page" aria-label={t("投研群组")} data-view={teamId ? "room" : "list"}
      className="flex h-[calc(100dvh_-_3.5rem_-_env(safe-area-inset-bottom,0px))] min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background lg:h-dvh">
      <header className="flex min-h-12 shrink-0 items-center gap-2 border-b border-line px-2 lg:px-4">
        <h1 className="min-w-0 flex-1 text-body text-ink">
          {teamId && !missing
            ? <GroupSelect list={list} currentId={teamId} currentName={current?.name ?? ""} onPick={(id) => navigate(teamPath(id))} onAll={() => navigate(teamPath())} />
            : <span className="px-2 font-medium">{t("投研群组")}</span>}
        </h1>
        {room && <RunBadge room={room} className="max-sm:hidden" />}
        <div className="flex shrink-0 items-center gap-1">
          <DropdownMenu modal={false}>
            <DropdownMenuTrigger asChild>
              <Button type="button" variant={teamId ? "outline" : "default"} size="sm" disabled={!canConfigure} data-testid="team-new" aria-label={t("新建群")} className={actionBtn}>
                <Plus aria-hidden="true" /><span className={label}>{t("新建群")}</span>
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-64 max-w-[calc(100vw-1.5rem)]">
              <DropdownMenuItem data-testid="team-new-blank" onSelect={() => openCreate(null)}><Plus aria-hidden="true" />{t("空白新群")}</DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuLabel>{t("从模板开始")}</DropdownMenuLabel>
              {TEMPLATES.map((item) => <DropdownMenuItem key={item.id} data-testid={`team-template-${item.id}`} disabled={!templateReady(bots)} onSelect={() => openCreate(templateSeed(item, bots, t))}>{t(item.name)}</DropdownMenuItem>)}
              {!templateReady(bots) && <p className="px-2 py-1.5 text-caption text-muted-foreground">{t("模板需要至少 2 个 bot。")}</p>}
            </DropdownMenuContent>
          </DropdownMenu>
          {room && <>
            <Button type="button" variant="outline" size="sm" disabled={!canConfigure} data-testid="team-clone" aria-label={t("复制为新群")} title={t("复制为新群")} className={actionBtn}
              onClick={() => openCreate(cloneSeed(room, botIds, t("副本")))}>
              <CopyPlus aria-hidden="true" /><span className={label}>{t("复制为新群")}</span>
            </Button>
            <Button type="button" variant="outline" size="sm" disabled={!canConfigure} data-testid="team-settings-open" aria-label={t("群设置")} title={t("群设置")} className={actionBtn} onClick={openSettings}>
              <Settings2 aria-hidden="true" /><span className={label}>{t("群设置")}</span>
            </Button>
            <Button type="button" variant="ghost" size="sm" data-testid="team-progress-toggle" aria-expanded={progressShown} aria-controls={phone ? "team-progress-drawer" : "team-progress-aside"}
              aria-label={t("研究进度与群档案")} title={t("研究进度与群档案")} className={`${actionBtn} aria-expanded:bg-accent`} onClick={toggleProgress}>
              {progressShown && !phone ? <PanelRightClose aria-hidden="true" /> : <PanelRight aria-hidden="true" />}<span className={label}>{t("研究进度")}</span>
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
          ? <GroupList list={list} bots={bots} onCreate={openCreate} />
          : <div className="flex min-h-0 min-w-0 flex-1">
            <section data-testid="team-chat-region" aria-label={t("群聊")} className="flex min-h-0 min-w-0 flex-1 flex-col">
              {room
                ? <div className="flex min-h-0 min-w-0 flex-1 flex-col [&>*]:min-h-0 [&>*]:flex-1">
                  <TeamChat key={room.id} room={room} bots={bots} busy={sync.busy} onSend={onSend} onNote={onNote} onProgress={showProgress} />
                </div>
                : view.status === "error"
                  ? <div className="p-4"><ErrorBar error={view.error} onRetry={refresh} retrying={sync.reading} /></div>
                  : <div role="status" aria-busy="true" className="flex flex-col gap-3 p-4"><span className="sr-only">{t("正在读取")}</span><Skeleton className="h-10 w-2/3" /><Skeleton className="h-24" /><Skeleton className="h-16 w-3/4" /></div>}
            </section>
            {!phone && panelOpen && room && <aside id="team-progress-aside" data-testid="team-progress-aside" aria-label={t("研究进度与群档案")} className="flex w-[345px] shrink-0 flex-col border-l border-line bg-surface">
              <div className="flex h-11 shrink-0 items-center justify-between gap-2 border-b border-line pl-4 pr-1">
                <h2 className="min-w-0 truncate text-small font-medium text-ink">{t("研究进度与群档案")}</h2>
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
            <DrawerTitle className="text-title-s">{t("研究进度与群档案")}</DrawerTitle>
            <DrawerDescription id="team-progress-description" className="sr-only">{t("这一轮研究的分工与进展，以及群里的笔记。")}</DrawerDescription>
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
