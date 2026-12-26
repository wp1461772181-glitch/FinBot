import { Bookmark, ChevronRight } from "lucide-react";
import { Drawer, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from "@/components/ui/drawer";
import { plainChatPreview } from "../../chat-thread.mjs";
import { useLocale } from "../../i18n";
import type { RailTurn } from "./QuestionRail";
import { useBookmarks } from "./use-bookmarks";

/**
 * The question rail on a phone (design 4.2): 「目录」, a drawer listing this line's questions.  A row jumps to its question; the bookmark keeps it
 * (the same bookmarks the desktop rail keeps).  For the owner it is also the way to 我的收藏, which has no room of its own in the phone header.
 */
export default function OutlineDrawer({ turns, conversationId, open, onOpenChange, onOpenCenter }: { turns: RailTurn[]; conversationId: string | null; open: boolean; onOpenChange: (open: boolean) => void; onOpenCenter?: () => void }) {
  const { t } = useLocale();
  const bookmarks = useBookmarks(conversationId);
  const jump = (turn: RailTurn) => {
    onOpenChange(false);
    const message = document.getElementById(`chat-message-${turn.userIndex}`);
    message?.scrollIntoView({ block: "start" });
    if (message) { message.dataset.flash = ""; window.setTimeout(() => message.removeAttribute("data-flash"), 900); }
  };
  return <Drawer open={open} onOpenChange={onOpenChange}>
    <DrawerContent data-testid="outline-drawer" aria-describedby="outline-description">
      <DrawerHeader className="pb-0"><DrawerTitle>{t("目录")}</DrawerTitle><DrawerDescription id="outline-description" className="sr-only">{t("这条对话里的问题：点一下跳到它，书签留住它")}</DrawerDescription></DrawerHeader>
      {onOpenCenter && bookmarks.owner && <button type="button" data-testid="outline-bookmarks" onClick={() => { onOpenChange(false); onOpenCenter(); }} className="mx-4 mt-2 flex min-h-11 items-center gap-3 rounded-sm border border-line px-3 text-left text-body text-ink outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring [&_svg]:size-4"><Bookmark aria-hidden="true" /><span className="min-w-0 flex-1 truncate">{t("我的收藏")}</span><ChevronRight aria-hidden="true" className="text-muted-foreground" /></button>}
      {bookmarks.error && <p role="alert" className="px-4 pt-2 text-small text-destructive">{t(bookmarks.error)}</p>}
      <ol className="flex flex-col overflow-y-auto pb-[max(1rem,env(safe-area-inset-bottom))] pt-2">
        {turns.length === 0 && <li className="px-4 py-3 text-small text-muted-foreground">{t("这条对话里还没有问题。")}</li>}
        {turns.map((turn, index) => {
          const saved = bookmarks.isSaved(turn.turnId);
          return <li key={turn.userIndex} data-testid="outline-row" className="flex items-stretch">
            <button type="button" data-testid="outline-jump" onClick={() => jump(turn)} className="flex min-h-11 min-w-0 flex-1 items-center gap-3 rounded-sm px-4 py-2 text-left text-body text-ink outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring">
              <span className="w-5 shrink-0 text-right font-mono text-caption text-muted-foreground">{index + 1}</span>
              <span className="min-w-0 flex-1"><span className="block truncate">{plainChatPreview(turn.question, 80)}</span><span className="block truncate text-small text-muted-foreground">{plainChatPreview(turn.answer, 80) || t("尚无回答")}</span></span>
            </button>
            <button type="button" data-testid="outline-bookmark" aria-pressed={saved} disabled={!conversationId || !turn.turnId} aria-label={saved ? t("取消收藏") : turn.turnId ? t("收藏这一轮") : t("这一轮还没保存，暂时不能收藏")} title={saved ? t("取消收藏") : turn.turnId ? t("收藏这一轮") : t("这一轮还没保存，暂时不能收藏")} onClick={() => turn.turnId && void bookmarks.toggle(turn.turnId)}
              className="inline-flex size-11 shrink-0 items-center justify-center self-center rounded-sm text-muted-foreground outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-40 aria-pressed:text-brand [&_svg]:size-4"><Bookmark aria-hidden="true" fill={saved ? "currentColor" : "none"} /></button>
          </li>;
        })}
      </ol>
    </DrawerContent>
  </Drawer>;
}
