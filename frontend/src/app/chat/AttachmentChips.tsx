import { Download, FileSpreadsheet, FileText, LoaderCircle, X } from "lucide-react";
import { notify } from "@/components/state/notify";
import { downloadAttachment, sizeText, type Attachment } from "../../api/attachments";
import { useLocale } from "../../i18n";

/** A file waiting in the composer: uploading, ready, or refused (with the server's sentence). */
export type PendingFile = { key: string; name: string; size: number; state: "uploading" | "ready" | "failed"; item?: Attachment; error?: string };

const icon = (kind: string | undefined) => kind === "xlsx" || kind === "csv" ? FileSpreadsheet : FileText;
const chip = "inline-flex max-w-[16rem] min-w-0 items-center gap-1.5 rounded-md border border-line bg-surface px-2 py-1 text-caption text-ink";

/** The files of the message being written, above the input; each can be taken off before sending. */
export function PendingChips({ files, onRemove }: { files: readonly PendingFile[]; onRemove: (key: string) => void }) {
  const { t } = useLocale();
  if (!files.length) return null;
  return <ul data-testid="pending-files" aria-label={t("要发的文件")} className="m-0 flex list-none flex-wrap gap-1.5 px-3 pt-2.5">
    {files.map(file => {
      const Icon = icon(file.item?.kind);
      return <li key={file.key} data-testid="pending-file" data-state={file.state} className={`${chip} ${file.state === "failed" ? "border-danger/50" : ""}`}>
        {file.state === "uploading" ? <LoaderCircle aria-hidden="true" className="size-3.5 shrink-0 animate-spin text-muted-foreground" /> : <Icon aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" />}
        <span className="min-w-0 truncate">{file.name}</span>
        <span className="shrink-0 font-mono text-muted-foreground">{file.state === "failed" ? t("没传上") : sizeText(file.size)}</span>
        {file.error && <span className="sr-only">{file.error}</span>}
        <button type="button" data-testid="pending-file-remove" aria-label={`${t("移除")} · ${file.name}`} onClick={() => onRemove(file.key)}
          className="-mr-1 inline-flex size-5 shrink-0 items-center justify-center rounded-sm text-muted-foreground outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-ring max-md:size-7"><X aria-hidden="true" className="size-3.5" /></button>
      </li>;
    })}
  </ul>;
}

/** The files a message was sent with, under its bubble; a click saves one. */
export function SentChips({ items, made = false }: { items: Attachment[] | undefined; made?: boolean }) {
  const { t } = useLocale();
  if (!items?.length) return null;
  async function save(item: Attachment) {
    try { await downloadAttachment(item); } catch (error) { notify.error(error instanceof Error ? error.message : t("下载失败，请重试。"), { id: "chat:attachment" }); }
  }
  return <ul data-testid={made ? "answer-files" : "message-files"} aria-label={made ? t("它做的文件") : t("随消息发的文件")}
    className={`m-0 flex max-w-[85%] list-none flex-wrap gap-1.5 p-0 max-md:max-w-[92%] ${made ? "justify-start pt-1" : "justify-end"}`}>
    {items.map(item => {
      const Icon = icon(item.kind);
      return <li key={item.id}><button type="button" data-testid={made ? "answer-file" : "message-file"} onClick={event => { event.stopPropagation(); void save(item); }} title={t("保存这个文件")}
        className={`${chip} outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring`}>
        <Icon aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="min-w-0 truncate">{item.filename}</span>
        <span className="shrink-0 font-mono text-muted-foreground">{item.pages ? `${item.pages} ${t("页")}` : sizeText(item.size)}</span>
        {made && <Download aria-hidden="true" className="size-3.5 shrink-0 text-action" />}
      </button></li>;
    })}
  </ul>;
}
