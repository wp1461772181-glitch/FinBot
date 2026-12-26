import { notify } from "@/components/state/notify";
import { tableText } from "../../answer-reading.mjs";

/** A table's cells as rows of text, read from the rendered table (so citation chips and marks give the words the reader sees). */
export const readTableRows = (table: HTMLTableElement | null): string[][] => table ? Array.from(table.rows, row => Array.from(row.cells, cell => cell.textContent ?? "")) : [];

/**
 * Copy a table as tab-separated lines.  The outcome is a toast, as for a copied message.  When the browser refuses, the table is
 * selected so Ctrl/Cmd+C finishes the job.
 */
export async function copyTable(table: HTMLTableElement | null, t: (key: string) => string): Promise<void> {
  const text = tableText(readTableRows(table));
  let timer: number | undefined;
  try {
    const clipboard = text ? navigator.clipboard?.writeText(text) : undefined;
    if (!clipboard) throw Error("clipboard_unavailable");
    await Promise.race([clipboard, new Promise<never>((_, reject) => { timer = window.setTimeout(() => reject(Error("clipboard_timeout")), 1800); })]);
    notify.success(t("已复制"), { id: "chat-copy" });
  } catch {
    notify.error(t("复制失败；请选中回答后手动复制。"), { id: "chat-copy" });
    if (table) { const range = document.createRange(); range.selectNodeContents(table); window.getSelection()?.removeAllRanges(); window.getSelection()?.addRange(range); }
  } finally {
    if (timer) window.clearTimeout(timer);
  }
}
