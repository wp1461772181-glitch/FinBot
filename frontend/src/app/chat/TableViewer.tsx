import { useRef, type ReactNode, type RefObject } from "react";
import { Copy } from "lucide-react";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { useLocale } from "../../i18n";
import { copyTable } from "./table-copy";

/**
 * A table across the whole screen.  The dialog closes with the close button or Escape, keeps the focus inside while open, and gives
 * it back to the 全屏查看 button that opened it (set explicitly: Safari does not focus a button when it is pressed).
 */
export default function TableViewer({ children, onClose, opener }: { children: ReactNode; onClose: () => void; opener: RefObject<HTMLButtonElement | null> }) {
  const { t } = useLocale();
  const table = useRef<HTMLTableElement>(null);
  return <Dialog open onOpenChange={open => { if (!open) onClose(); }}>
    <DialogContent closeLabel={t("关闭")} data-testid="table-viewer" onCloseAutoFocus={event => { event.preventDefault(); opener.current?.focus(); }}
      className="top-0 left-0 h-dvh max-h-dvh w-screen max-w-none translate-x-0 translate-y-0 grid-rows-[auto_minmax(0,1fr)] gap-3 rounded-none border-0 p-3 sm:max-w-none sm:p-4">
      <div className="flex items-center gap-2 pr-8">
        <DialogTitle className="text-body font-semibold text-ink">{t("表格")}</DialogTitle>
        <DialogDescription className="sr-only">{t("可左右、上下滑动查看；按 Esc 关闭。")}</DialogDescription>
        <button type="button" onClick={() => void copyTable(table.current, t)}
          className="ml-auto inline-flex min-h-8 items-center gap-1 rounded-sm px-2 text-caption text-muted-foreground outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-ring [&_svg]:size-3.5"><Copy aria-hidden />{t("复制表格")}</button>
      </div>
      <div className="chat-prose min-h-0">
        <div className="markdown-table-wrap" data-full="" role="region" tabIndex={0} aria-label={t("表格")}><table ref={table}>{children}</table></div>
      </div>
    </DialogContent>
  </Dialog>;
}
