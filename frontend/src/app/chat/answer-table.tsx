import { lazy, Suspense, useRef, useState, type ComponentProps } from "react";
import { Copy, Maximize2 } from "lucide-react";
import { useLocale } from "../../i18n";
import { copyTable } from "./table-copy";
import "./answer-reading.css";

// The full-screen viewer is a chunk of its own, fetched when a reader first opens a table.
const TableViewer = lazy(() => import("./TableViewer"));

const tool = "inline-flex min-h-8 items-center gap-1 rounded-sm px-2 text-caption text-muted-foreground outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-ring [&_svg]:size-3.5";

/**
 * A table in an answer: it scrolls sideways inside its own frame (the first column stays put), with two quiet buttons under it,
 * 复制 (cell texts, tab-separated) and 全屏 (a viewer with the same table).  The frame is a focusable region so the keyboard can scroll it.
 * The buttons sit outside the text, so selecting and quoting the table's cells works as for any other text.
 */
export function AnswerTable({ node: _node, ...props }: ComponentProps<"table"> & { node?: unknown }) {
  const { t } = useLocale();
  const table = useRef<HTMLTableElement>(null), opener = useRef<HTMLButtonElement>(null);
  const [full, setFull] = useState(false);
  return <div className="markdown-table-block" data-testid="answer-table">
    <div className="markdown-table-wrap" role="region" tabIndex={0} aria-label={t("表格")}><table ref={table} {...props} /></div>
    <div className="markdown-table-tools">
      <button type="button" className={tool} onClick={() => void copyTable(table.current, t)}><Copy aria-hidden />{t("复制表格")}</button>
      <button ref={opener} type="button" className={tool} aria-haspopup="dialog" onClick={() => setFull(true)}><Maximize2 aria-hidden />{t("全屏查看")}</button>
    </div>
    {full && <Suspense fallback={null}><TableViewer onClose={() => setFull(false)} opener={opener}>{props.children}</TableViewer></Suspense>}
  </div>;
}
