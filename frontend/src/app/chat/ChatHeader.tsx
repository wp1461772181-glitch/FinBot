import { Suspense, lazy, useState, type CSSProperties, type Dispatch, type SetStateAction } from "react";
import { Link } from "react-router";
import { Bookmark, ChevronDown, History, Info, ListTree, PanelRight, Search, Settings } from "lucide-react";
import { PopPanel } from "@/components/PopPanel";
import { OptionalChunk } from "../../OptionalChunk";
import { chatTurnPreviews } from "../../chat-thread.mjs";
import { railShouldShow } from "../../question-rail.mjs";
import { PresenceSlot } from "@/components/bot/presence-dock";
import { BOT_AVATAR_SIZE } from "../../bot-sizes.mjs";
import { paths } from "../../routes.mjs";
import { type Bot } from "../../api/bots";
import { useLocale } from "../../i18n";
import { useChat } from "./ChatSessionProvider";
import { usePanel } from "./panel-context";
import { usePhone } from "./use-media";
import { getChatMode } from "../../api/base";
import { openHistorySearch } from "./history-search-events";
import { DeskButton, useDeskEntry } from "../desk/Desk";

// The phone's two drawers (the bot switcher and 目录) are only needed once pressed: chunks of their own.
const BotSwitcherDrawer = lazy(() => import("./BotSwitcherDrawer"));
const OutlineDrawer = lazy(() => import("./OutlineDrawer"));
// 我的收藏 is likewise only loaded once opened.
const BookmarkCenter = lazy(() => import("./BookmarkCenter"));

// On a phone narrower than 640px the five header actions share the line with the avatar and the name (「主助手」 must stay whole at 360px): they are 36px there, 44px up to `lg`.
const iconButton = "inline-flex size-11 min-w-11 items-center justify-center rounded-sm text-muted-foreground outline-none hover:bg-accent hover:text-ink focus-visible:ring-2 focus-visible:ring-ring max-sm:size-9 max-sm:min-w-9 lg:size-9 lg:min-w-0 [&_svg]:size-[18px]";

/** What the header's ⓘ says (it replaces the line that used to sit above every conversation, design V5). */
function AboutThisChat() {
  const { t } = useLocale();
  const [open, setOpen] = useState(false);
  return <span className="relative inline-flex">
    <button type="button" data-testid="about-chat" className={iconButton} aria-haspopup="dialog" aria-expanded={open} aria-label={t("关于这条对话")} title={t("关于这条对话")} onClick={() => setOpen(x => !x)}><Info aria-hidden="true" /></button>
    <PopPanel open={open} onClose={() => setOpen(false)} label={t("关于这条对话")} align="end" className="md:bottom-auto md:top-full md:mb-0 md:mt-2">
      <p className="text-small text-ink-2">{t("消息和研究工具轨迹会保存到服务端；工具按权限读取资料并执行明确请求的系统任务。")}</p>
    </PopPanel>
  </span>;
}

/**
 * The header holds only what belongs to this line: the bot standing there, its name, title and the companies it watches, the way to its
 * settings, and the panel switch.  The mode switch and the global settings live in the sidebar's account menu.
 */
export function ChatHeader({ bot, historyOpen, setHistoryOpen }: { bot?: Bot | null; historyOpen: boolean; setHistoryOpen: Dispatch<SetStateAction<boolean>> }) {
  const { t } = useLocale(), c = useChat(), panel = usePanel(), phone = usePhone();
  // The phone's two drawers: the bot switcher (the avatar and name are its button) and 目录 (the question rail, which has no room in a narrow line).
  const [switcher, setSwitcher] = useState(false), [outline, setOutline] = useState(false);
  const [switcherUsed, setSwitcherUsed] = useState(false), [outlineUsed, setOutlineUsed] = useState(false);
  // 我的收藏 (owner only): its own button from `lg` up; on a phone the header has no room for one more, so it is reached through 目录.
  const [center, setCenter] = useState(false), [centerUsed, setCenterUsed] = useState(false);
  const owner = getChatMode() === "personal";
  // The workspace button (owner, a page with a 工作区 tab) opens the panel in one click.  Below 640px the header has no room for it beside the 面板 switch,
  // so there it stands in for that switch: both open the same panel (the drawer has all three tabs).
  const deskEntry = useDeskEntry();
  const openCenter = () => { setCenterUsed(true); setCenter(true); };
  const turns = chatTurnPreviews(c.messages).map(turn => ({ ...turn, turnId: c.messages[turn.userIndex]?.turn_id }));
  const companies = bot?.focus?.companies?.map(company => company.symbol).filter(Boolean) ?? [];
  const subtitle = [bot?.title, companies.join(" · ")].filter(Boolean).join(" · ");
  return (
    <header data-testid="chat-header" className="flex shrink-0 items-center gap-3 px-4 py-2 max-sm:gap-2 max-sm:px-3 lg:px-6">
      {bot ? <>
        {/* The avatar keeps its size (BOT_AVATAR_SIZE.title, 44px or more) on every width: the text gives way first. An emoji avatar is a text box, sized here. */}
        {(() => {
          // The avatar is one body that outlives the page (components/bot/presence-dock.tsx): the header only offers the place it stands in.
          const avatar = <PresenceSlot size={BOT_AVATAR_SIZE.title} className="flex shrink-0 [&_.bot-avatar]:h-[var(--avatar)] [&_.bot-avatar]:w-[var(--avatar)]" style={{ "--avatar": `${BOT_AVATAR_SIZE.title}px`, width: BOT_AVATAR_SIZE.title, height: BOT_AVATAR_SIZE.title } as CSSProperties} />;
          // On a phone the avatar and the name are one button: 「在场头像 + bot 名 + ▾」, which opens the bot switcher.
          if (phone && c.verified) return <h1 id="chat-title" className="min-w-0 flex-1 text-title-s text-ink">
            <button type="button" data-testid="bot-switcher" aria-haspopup="dialog" aria-expanded={switcher} title={t("切换 bot")} onClick={() => { setSwitcherUsed(true); setSwitcher(true); }}
              className="flex min-h-11 max-w-full items-center gap-2 rounded-sm text-left outline-none focus-visible:ring-2 focus-visible:ring-ring sm:gap-3">
              {avatar}<span className="min-w-0 truncate">{bot.name}</span><ChevronDown aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
            </button>
          </h1>;
          return <>{avatar}<div className="min-w-0 flex-1">
            <h1 id="chat-title" className="truncate text-title-s text-ink">{bot.name}</h1>
            {subtitle && <p data-testid="chat-subtitle" className="truncate text-small text-muted-foreground max-sm:hidden">{subtitle}</p>}
          </div></>;
        })()}
      </> : <>
        <h1 id="chat-title" className="min-w-0 flex-1 truncate text-title-m text-ink">{t("对话")}</h1>
        <button type="button" data-testid="history-toggle" className={`${iconButton} lg:hidden`} aria-expanded={historyOpen} aria-label={t("历史对话")} title={t("历史对话")} onClick={() => setHistoryOpen(x => !x)}><History aria-hidden="true" /></button>
      </>}
      <div className="flex shrink-0 items-center gap-1 max-sm:gap-0">
        {(railShouldShow(turns.length) || owner) && <button type="button" data-testid="outline-button" className={`${iconButton} w-auto gap-1.5 whitespace-nowrap px-2.5 text-small max-sm:px-0 lg:w-auto${owner && turns.length > 0 && !railShouldShow(turns.length) ? "" : " lg:hidden"}`} aria-haspopup="dialog" aria-expanded={outline} onClick={() => { setOutlineUsed(true); setOutline(true); }}><ListTree aria-hidden="true" /><span className="max-sm:sr-only">{t("目录")}</span></button>}
        {owner && <button type="button" data-testid="bookmarks-button" className={`${iconButton} max-lg:hidden`} aria-haspopup="dialog" aria-expanded={center} aria-label={t("我的收藏")} title={t("我的收藏")} onClick={openCenter}><Bookmark aria-hidden="true" /></button>}
        <AboutThisChat />
        {getChatMode() === "personal" && <button type="button" data-testid="history-search-button" className={iconButton} aria-haspopup="dialog" aria-label={t("搜索历史对话")} title={t("搜索历史对话")} onClick={openHistorySearch}><Search aria-hidden="true" /></button>}
        {bot && <Link to={paths.chatSettings(bot.id)} data-testid="bot-settings" className={iconButton} aria-label={t("bot 设置")} title={t("bot 设置")}><Settings aria-hidden="true" /></Link>}
        <DeskButton className={iconButton} />
        <button type="button" data-testid="side-toggle" className={`${iconButton} w-auto gap-1.5 whitespace-nowrap px-2.5 text-small max-sm:px-0 lg:w-auto aria-expanded:bg-accent aria-expanded:text-ink${deskEntry ? " max-sm:hidden" : ""}`} aria-expanded={panel.open} aria-controls="chat-panel" aria-label={panel.open ? t("收起右侧面板") : t("打开右侧面板")} title={panel.open ? t("收起右侧面板") : t("打开右侧面板")} onClick={panel.toggle}><PanelRight aria-hidden="true" /><span className="max-sm:sr-only">{t("面板")}</span></button>
      </div>
      {phone && switcherUsed && <OptionalChunk><Suspense fallback={null}><BotSwitcherDrawer open={switcher} onOpenChange={setSwitcher} /></Suspense></OptionalChunk>}
      {outlineUsed && <OptionalChunk><Suspense fallback={null}><OutlineDrawer turns={turns} conversationId={c.conversationId} open={outline} onOpenChange={setOutline} onOpenCenter={owner ? openCenter : undefined} /></Suspense></OptionalChunk>}
      {owner && centerUsed && <OptionalChunk><Suspense fallback={null}><BookmarkCenter open={center} onOpenChange={setCenter} /></Suspense></OptionalChunk>}
    </header>
  );
}
