import { useId, useMemo, useState } from "react";
import { ChevronDown, History } from "lucide-react";
import { getChatMode } from "../../api/base";
import { MEMORY_SOURCE_LIMIT, VIA_KEYS, hasPreloadOnly, memoryJumpHit, memoryKey, normalizeMemorySources, type MemorySource } from "../../memory-sources.mjs";
import { useLocale } from "../../i18n";
import { requestHistoryJump } from "./history-search-events";

/**
 * 回看了哪些往事: the earlier conversations this answer looked at, kept apart from the financial sources (来源).  Owner only.
 * It lists what the server reported (a hint handed over before answering, a search result, a turn read in full); it does not say the answer cited each one.
 * A click jumps to the original turn through the history search's own jump.  Nothing is sent and the draft is left alone.
 */
export function MemorySources({ items }: { items: unknown }) {
  const { t } = useLocale(), id = useId(), [open, setOpen] = useState(false);
  const list = useMemo(() => normalizeMemorySources(items), [items]);
  if (!list.length || getChatMode() !== "personal") return null;
  return <section data-testid="memory-sources" data-count={list.length} aria-label={t("历史参考")} className="min-w-0 text-caption" onClick={(event) => event.stopPropagation()}>
    <button type="button" aria-expanded={open} aria-controls={id} onClick={() => setOpen(x => !x)}
      className="inline-flex h-7 items-center gap-1 rounded-full border border-line bg-surface px-2.5 text-ink-2 outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring max-lg:h-11 max-lg:px-3.5">
      <History aria-hidden="true" className="size-3.5" />{t("回看了哪些往事")} {list.length}<ChevronDown aria-hidden="true" className={`size-3.5 transition-transform ${open ? "rotate-180" : ""}`} />
    </button>
    {open && <div id={id} className="mt-1.5 flex min-w-0 flex-col gap-1">
      <p className="text-muted-foreground">{hasPreloadOnly(list) ? t("这些是回答前提供的提示，不代表回答引用了它们。") : t("这些是回答时查看的往事，不代表回答逐条引用。")}</p>
      <ul className="flex min-w-0 flex-col gap-1">
        {list.map((item: MemorySource) => <li key={memoryKey(item)} className="min-w-0">
          <button type="button" data-via={item.via} onClick={() => requestHistoryJump(memoryJumpHit(item))} title={t("跳到原对话")}
            className="flex w-full min-w-0 flex-col gap-0.5 rounded-md border border-line bg-surface px-2.5 py-1.5 text-left outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring max-lg:min-h-11">
            <span className="flex flex-wrap items-center gap-x-2 text-muted-foreground">
              {item.date && <time dateTime={item.date} className="tabular-nums">{item.date}</time>}
              {item.bot_name && <span className="min-w-0 truncate">{item.bot_name}</span>}
              <span>{t(VIA_KEYS[item.via])}</span>
            </span>
            {item.snippet && <span className="line-clamp-2 break-words text-ink-2">{item.snippet}</span>}
          </button>
        </li>)}
      </ul>
      {list.length >= MEMORY_SOURCE_LIMIT && <p className="text-muted-foreground">{t("只列出前几条。")}</p>}
    </div>}
  </section>;
}
