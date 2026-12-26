import { useState } from "react";
import { Plus, Quote, X } from "lucide-react";
import type { ReplyQuote } from "../../api/conversations";
import { useLocale } from "../../i18n";
import { clearReplyQuotes, moveReplyQuotes, removeReplyQuote, useOtherReplyCount } from "./reply-drafts";

const small = "inline-flex h-7 items-center rounded-sm px-2 text-caption text-muted-foreground outline-none hover:bg-accent hover:text-ink focus-visible:ring-2 focus-visible:ring-ring max-lg:h-11 max-lg:px-3";

/** 「我的提问」 / 「回答」 and 「选段」 / 「整条」: where a quote comes from and how much of it. */
function useQuoteLabel() {
  const { t } = useLocale();
  return (q: ReplyQuote) => `${q.role === "user" ? t("我的提问") : t("回答")} · ${q.kind === "selection" ? t("选段") : t("整条")}`;
}

/**
 * The quotes of the message being written, above the input, numbered in the order they will be sent: one line of chips (it scrolls sideways) or,
 * opened, each quote in full (the list scrolls, never taller than 40% of the screen).  Each can be removed; 清除全部 empties the draft.
 * When another line holds quotes, a small button brings them here (they never go with another bot's message by themselves).
 */
export function ReplyChips({ line, quotes }: { line: string; quotes: readonly ReplyQuote[] }) {
  const { t } = useLocale(), label = useQuoteLabel(), other = useOtherReplyCount(line);
  const [open, setOpen] = useState(false);
  if (!quotes.length && !other) return null;
  return <section data-testid="reply-quotes" aria-label={t("引用")} className="flex min-w-0 flex-col gap-1 px-3 pt-2.5">
    {quotes.length > 0 && <>
      <div className="flex items-center justify-between gap-2 text-caption text-muted-foreground">
        <span className="inline-flex items-center gap-1.5"><Quote aria-hidden="true" className="size-3.5" />{t("引用")} {quotes.length}</span>
        <span className="flex items-center gap-0.5">
          <button type="button" data-testid="reply-quotes-toggle" aria-expanded={open} aria-controls="reply-quote-list" onClick={() => setOpen(x => !x)} className={small}>{open ? t("收起") : t("展开")}</button>
          <button type="button" data-testid="reply-quotes-clear" onClick={() => { clearReplyQuotes(line); setOpen(false); }} className={small}>{t("清除全部")}</button>
        </span>
      </div>
      <ol id="reply-quote-list" data-testid="reply-quote-list" data-open={open || undefined} aria-label={t("要引用的内容")}
        className={`m-0 flex list-none p-0 ${open ? "max-h-[min(40dvh,20rem)] flex-col gap-1.5 overflow-y-auto" : "flex-nowrap gap-1.5 overflow-x-auto pb-0.5"}`}>
        {quotes.map((q, index) => <li key={index} data-testid="reply-quote" data-role={q.role} data-kind={q.kind}
          className={open ? "flex min-w-0 items-start gap-2 rounded-md border border-line bg-background px-2 py-1.5" : "inline-flex max-w-[16rem] min-w-0 shrink-0 items-center gap-1.5 rounded-md border border-line bg-surface px-2 py-1 text-caption text-ink"}>
          <span aria-hidden="true" className="shrink-0 font-mono text-caption text-muted-foreground">{index + 1}</span>
          {open
            ? <div className="min-w-0 flex-1"><p className="text-caption text-muted-foreground">{label(q)}</p><p className="max-h-40 overflow-y-auto whitespace-pre-wrap break-words text-small text-ink">{q.text}</p></div>
            : <span className="min-w-0 truncate" title={label(q)}><span className="sr-only">{label(q)}{" "}</span>{q.text.slice(0, 120).replace(/\s+/g, " ").trim()}</span>}
          <button type="button" data-testid="reply-quote-remove" aria-label={`${t("移除引用")} ${index + 1}`} onClick={() => removeReplyQuote(line, index)}
            className="-mr-1 inline-flex size-5 shrink-0 items-center justify-center rounded-sm text-muted-foreground outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-ring max-md:size-7"><X aria-hidden="true" className="size-3.5" /></button>
        </li>)}
      </ol>
    </>}
    {other > 0 && <button type="button" data-testid="reply-bring" onClick={() => moveReplyQuotes(line)} className={`${small} w-fit gap-1 border border-dashed border-line`}>
      <Plus aria-hidden="true" className="size-3.5" />{t("带来另一个对话的引用")} · {other}
    </button>}
  </section>;
}

/** The quotes a message was sent with, folded under its bubble.  Plain text, read-only: it is what was sent, not a link back to the messages. */
export function SentQuotes({ items }: { items: readonly ReplyQuote[] | undefined }) {
  const { t } = useLocale(), label = useQuoteLabel();
  if (!items?.length) return null;
  return <details data-testid="sent-quotes" onClick={event => event.stopPropagation()} className="w-full max-w-[85%] text-caption text-muted-foreground max-md:max-w-[92%]">
    <summary className="ml-auto flex w-fit cursor-pointer select-none list-none items-center gap-1.5 rounded-sm py-1 outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-ring max-lg:min-h-11 [&::-webkit-details-marker]:hidden">
      <Quote aria-hidden="true" className="size-3.5" />{t("引用")} {items.length}
    </summary>
    <ol className="m-0 mt-1 flex max-h-72 list-none flex-col gap-1.5 overflow-y-auto p-0 text-left">
      {items.map((q, index) => <li key={index} data-testid="sent-quote" className="rounded-md border border-line bg-surface px-2.5 py-1.5">
        <p>{index + 1} · {label(q)}</p>
        <p className="max-h-40 overflow-y-auto whitespace-pre-wrap break-words text-small text-ink-2">{q.text}</p>
      </li>)}
    </ol>
  </details>;
}
