import { useId, useMemo, useState } from "react";
import { ChevronDown, History, Quote } from "lucide-react";
import { notify } from "@/components/state/notify";
import { getChatMode } from "../../api/base";
import { memorySnippetQuote } from "../../history-quote.mjs";
import { MEMORY_SOURCE_LIMIT, VIA_KEYS, hasPreloadOnly, memoryJumpHit, memoryKey, normalizeMemorySources, type MemorySource } from "../../memory-sources.mjs";
import { useLocale } from "../../i18n";
import { useChat } from "./ChatSessionProvider";
import { fileLine } from "./attachment-drafts";
import { requestHistoryJump } from "./history-search-events";
import { addReplyQuote } from "./reply-drafts";

/**
 * 回看了哪些往事: the earlier conversations this answer looked at, kept apart from the financial sources (来源).  Owner only.
 * It lists what the server reported (a hint handed over before answering, a search result, a turn read in full); it does not say the answer cited each one.
 * A click jumps to the original turn through the history search's own jump.  引用这段 adds the shown excerpt (not the whole answer) to the reply quotes
 * when the source says who spoke; nothing is sent and the draft text is left alone.
 */
export function MemorySources({ items }: { items: unknown }) {
  const { t } = useLocale(), id = useId(), [open, setOpen] = useState(false), c = useChat();
  const list = useMemo(() => normalizeMemorySources(items), [items]);
  if (!list.length || getChatMode() !== "personal") return null;
  const quote = (item: MemorySource) => {
    const q = memorySnippetQuote(item); if (!q) return;
    const result = addReplyQuote(fileLine(c.bot), q);
    if (result === "added") notify.success(t("已加入引用，补充问题后再发送。"), { id: "composer:reply" });
    else notify.error(result === "duplicate" ? t("这段已经引用过了。") : result === "full" ? t("最多引用 10 条。") : t("引用的内容太长了：合计最多 40000 字。"), { id: "composer:reply" });
  };
  return <section data-testid="memory-sources" data-count={list.length} aria-label={t("历史参考")} className="min-w-0 text-caption" onClick={(event) => event.stopPropagation()}>
    <button type="button" aria-expanded={open} aria-controls={id} onClick={() => setOpen(x => !x)}
      className="inline-flex h-7 items-center gap-1 rounded-full border border-line bg-surface px-2.5 text-ink-2 outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring max-lg:h-11 max-lg:px-3.5">
      <History aria-hidden="true" className="size-3.5" />{t("回看了哪些往事")} {list.length}<ChevronDown aria-hidden="true" className={`size-3.5 transition-transform ${open ? "rotate-180" : ""}`} />
    </button>
    {open && <div id={id} className="mt-1.5 flex min-w-0 flex-col gap-1">
      <p className="text-muted-foreground">{hasPreloadOnly(list) ? t("这些是回答前提供的提示，不代表回答引用了它们。") : t("这些是回答时查看的往事，不代表回答逐条引用。")}</p>
      <ul className="flex min-w-0 flex-col gap-1">
        {list.map((item: MemorySource) => <li key={memoryKey(item)} className="flex min-w-0 items-stretch gap-1">
          <button type="button" data-via={item.via} onClick={() => requestHistoryJump(memoryJumpHit(item))} title={t("跳到原对话")}
            className="flex min-w-0 flex-1 flex-col gap-0.5 rounded-md border border-line bg-surface px-2.5 py-1.5 text-left outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring max-lg:min-h-11">
            <span className="flex flex-wrap items-center gap-x-2 text-muted-foreground">
              {item.date && <time dateTime={item.date} className="tabular-nums">{item.date}</time>}
              {item.bot_name && <span className="min-w-0 truncate">{item.bot_name}</span>}
              <span>{t(VIA_KEYS[item.via])}</span>
            </span>
            {item.snippet && <span className="line-clamp-2 break-words text-ink-2">{item.snippet}</span>}
          </button>
          {item.snippet && item.role && <button type="button" data-testid="memory-quote" aria-label={t("引用这段摘录")} title={t("引用这段摘录")} onClick={() => quote(item)}
            className="inline-flex w-9 shrink-0 items-center justify-center rounded-md border border-line bg-surface text-ink-2 outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring max-lg:min-h-11 max-lg:w-11"><Quote aria-hidden="true" className="size-3.5" /></button>}
        </li>)}
      </ul>
      {list.length >= MEMORY_SOURCE_LIMIT && <p className="text-muted-foreground">{t("只列出前几条。")}</p>}
    </div>}
  </section>;
}
