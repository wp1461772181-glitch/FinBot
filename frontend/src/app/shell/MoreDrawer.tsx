import { Link } from "react-router";
import { Eye, KeyRound, LogOut, Search, Users } from "lucide-react";
import { openCommandMenu } from "@/components/command/command-events";
import { Drawer, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from "@/components/ui/drawer";
import type { Bot } from "../../api/bots";
import { botSections } from "../../bot-items.mjs";
import { useLocale, colon } from "../../i18n";
import { paths } from "../../routes.mjs";
import { ADVANCED_LABEL, activeItem, areaItems, areaPath, onAdvancedPage, splitAdvanced } from "../../shell-nav.mjs";
import { ThemeToggle, useAccountActions } from "./account";
import { openLoginDialog } from "./login-events";
import type { ShellNavProps } from "./AppSidebar";
import { BotSwitchList } from "./BotSwitchList";

const sectionTitle = "px-4 pt-3 pb-1 text-caption font-medium text-muted-foreground";
const rowClass = "flex min-h-11 items-center gap-3 rounded-sm px-4 text-body text-ink outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring aria-[current=page]:bg-accent aria-[current=page]:font-medium";

/**
 * 「更多」 on the phone (design 3.1): the bots (this is how another bot is reached on a phone until the chat page has its
 * own switcher), the 助手 and 设置 pages, and the account with the light / dark switch.  A bottom drawer (vaul).
 * Loaded on first use, so the tab bar does not carry it.
 */
export default function MoreDrawer({ open, onOpenChange, props }: { open: boolean; onOpenChange: (open: boolean) => void; props: ShellNavProps }) {
  const { t } = useLocale();
  const actions = useAccountActions(props.onModeChange);
  const close = () => onOpenChange(false);
  const { top, groups } = botSections(props.bots);
  const botLinks = [...(top ? [top] : []), ...groups.flatMap(group => group.bots)];
  const assistantItem = activeItem(props.path);
  const mode = props.personal ? t("个人模式") : t("访客只读");
  return <Drawer open={open} onOpenChange={onOpenChange}>
    <DrawerContent aria-describedby="more-drawer-description">
      <DrawerHeader className="pb-0">
        <DrawerTitle>{t("更多")}</DrawerTitle>
        <DrawerDescription id="more-drawer-description" className="sr-only">{t("切换 bot、助手与设置页面、账户")}</DrawerDescription>
      </DrawerHeader>
      <div className="overflow-y-auto pb-[max(1rem,env(safe-area-inset-bottom))]">
        {/* The phone's way into the command palette (design 4.1); focus comes back to 「更多」 when the palette closes. */}
        <div className="px-4 pt-2">
          <button type="button" data-slot="palette-entry" onClick={() => { close(); openCommandMenu(null); }} className="flex min-h-11 w-full items-center gap-2 rounded-md border border-line bg-sunken px-3 text-body text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring">
            <Search aria-hidden="true" className="size-4" />{t("搜索公司、bot、页面")}
          </button>
        </div>
        {props.personal && <>
          <p className={sectionTitle}>{t("切换 bot")}</p>
          <BotSwitchList bots={botLinks} activeBotId={props.activeBotId} lineStatus={props.lineStatus} onNavigate={close} onNewBot={props.onNewBot} />
        </>}
        {props.personal && <>
          <p className={sectionTitle}>{t("投研群组")}</p>
          <ul className="flex flex-col"><li><Link to={paths.teams()} data-testid="more-teams" onClick={close} aria-current={props.path.startsWith(paths.teams()) ? "page" : undefined} className={rowClass}><Users aria-hidden="true" className="size-4 text-muted-foreground" />{t("投研群组")}</Link></li></ul>
        </>}
        {splitAdvanced(areaItems("research", { personal: props.personal })).advanced.length > 0 && <details open={onAdvancedPage(props.path)} data-slot="advanced-group">
          <summary className="flex min-h-11 cursor-pointer items-center px-4 text-caption font-medium text-muted-foreground outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring">{t("研究")} · {t(ADVANCED_LABEL)}</summary>
          <ul className="flex flex-col">
            {splitAdvanced(areaItems("research", { personal: props.personal })).advanced.map(item => <li key={item.id}><Link to={areaPath("research", props.symbol, item.id)} onClick={close} aria-current={assistantItem === item.id && onAdvancedPage(props.path) ? "page" : undefined} className={rowClass}>{t(item.label)}</Link></li>)}
          </ul>
        </details>}
        {props.personal && <>
          <p className={sectionTitle}>{t("持仓")}</p>
          <ul className="flex flex-col"><li><Link to={paths.portfolio()} onClick={close} aria-current={props.path.startsWith(paths.portfolio()) ? "page" : undefined} className={rowClass}>{t("持仓")}</Link></li></ul>
        </>}
        <p className={sectionTitle}>{t("助手")}</p>
        <ul className="flex flex-col">
          {areaItems("assistant", { personal: props.personal }).map(item => <li key={item.id}><Link to={areaPath("assistant", props.symbol, item.id)} onClick={close} aria-current={props.path.startsWith("/assistant") && assistantItem === item.id ? "page" : undefined} className={rowClass}>{t(item.label)}</Link></li>)}
        </ul>
        {props.personal && <>
          <p className={sectionTitle}>{t("后台")}</p>
          <ul className="flex flex-col"><li><Link to={paths.backstage()} onClick={close} aria-current={props.path.startsWith(paths.backstage()) ? "page" : undefined} className={rowClass}>{t("回答、用量与操作记录")}</Link></li></ul>
        </>}
        <p className={sectionTitle}>{t("设置")}</p>
        <ul className="flex flex-col">
          {areaItems("settings").map(item => <li key={item.id}><Link to={areaPath("settings", props.symbol, item.id)} onClick={close} aria-current={props.path.startsWith("/settings") && assistantItem === item.id ? "page" : undefined} className={rowClass}>{t(item.label)}</Link></li>)}
        </ul>
        <p className={sectionTitle}>{t("账户")}</p>
        <div className="flex items-center gap-2 px-4 py-1"><span className="min-w-0 flex-1 truncate text-body text-muted-foreground">{t("当前")}{colon()}{mode}</span><ThemeToggle className="size-11" /></div>
        <ul className="flex flex-col">
          {props.personal
            ? <li><button type="button" onClick={() => { close(); actions.toGuest(); }} className={`${rowClass} w-full text-left`}><Eye aria-hidden="true" className="size-4 text-muted-foreground" />{t("切换到访客只读")}</button></li>
            : <li><button type="button" onClick={() => { close(); openLoginDialog(true); }} className={`${rowClass} w-full text-left`}><KeyRound aria-hidden="true" className="size-4 text-muted-foreground" />{t("登录个人")}</button></li>}
          <li><button type="button" onClick={() => { close(); actions.signOut(); }} className={`${rowClass} w-full text-left`}><LogOut aria-hidden="true" className="size-4 text-muted-foreground" />{t("登出")}</button></li>
        </ul>
      </div>
    </DrawerContent>
  </Drawer>;
}
