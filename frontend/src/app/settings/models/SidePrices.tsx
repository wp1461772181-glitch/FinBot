import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { ErrorBar } from "@/components/state/ErrorBar";
import { notify } from "@/components/state/notify";
import { listSidePrices, saveSidePrice, type SidePrice } from "../../../api/catalog-admin";
import { usageGroupLabel } from "../../../backstage-view.mjs";
import { colon, useLocale } from "../../../i18n";
import { useLoad } from "../../use-load";
import { useWords } from "../../backstage/words";

const field = "h-9 w-28 rounded-sm border border-input bg-background px-2 font-mono text-small text-ink outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50 max-sm:h-11";

/** "" is no price; anything else must be a number from 0 up (USD per million tokens). */
function parsePrice(value: string): number | null | undefined {
  const text = value.trim();
  if (text === "") return null;
  const number = Number(text);
  return Number.isFinite(number) && number >= 0 && number <= 10000 ? number : undefined;
}

const shown = (value: number | null) => (value == null ? "" : String(value));

/**
 * 其他调用的价格 (11-29, plan section 8 item 5): the models the app calls outside any catalog entry (the connection test before an entry is saved,
 * the knowledge index's embedding).  He gives each one a price here; it prices the calls from then on.  Shown only when there is such a call.
 */
export function SidePrices() {
  const { t } = useLocale();
  const w = useWords();
  const read = useLoad(signal => listSidePrices(signal));
  const [drafts, setDrafts] = useState<Record<string, { input: string; output: string }>>({});
  const [working, setWorking] = useState<string | null>(null);
  const busy = useRef(false);
  const items = read.data?.items ?? [];
  if (read.error != null && !read.data) return (read.error as { status?: number }).status === 404 ? null : <ErrorBar error={read.error} onRetry={() => void read.reload()} retrying={read.loading} />;
  if (items.length === 0) return null;
  const draftOf = (item: SidePrice) => drafts[item.model] ?? { input: shown(item.price_input), output: shown(item.price_output) };
  async function save(item: SidePrice) {
    if (busy.current) return;
    const draft = draftOf(item);
    const input = parsePrice(draft.input), output = parsePrice(draft.output);
    if (input === undefined || output === undefined || (input === null) !== (output === null)) {
      notify.error(t("输入价和输出价都要填（0 到 10000 之间的数，可以是 0），或者都清空。"), { id: "settings:side-price" });
      return;
    }
    busy.current = true;
    setWorking(item.model);
    try {
      await saveSidePrice({ model: item.model, price_input: input, price_output: output });
      await read.reload();
      setDrafts(current => { const next = { ...current }; delete next[item.model]; return next; });
      notify.success(input === null ? t("已清除这个价格。") : t("已保存，从现在起的调用按这个价格算。"), { id: "settings:side-price" });
    } catch (error) {
      notify.error(error instanceof Error ? error.message : t("保存失败，请重试。"), { id: "settings:side-price" });
    } finally {
      busy.current = false;
      setWorking(null);
    }
  }
  return <section data-testid="side-prices" aria-labelledby="side-prices-title" className="flex min-w-0 flex-col gap-2">
    <h2 id="side-prices-title" className="text-title-s text-ink">{t("其他调用的价格")}</h2>
    <p className="m-0 max-w-3xl text-small text-muted-foreground">{t("这些调用不属于任何模型条目（保存模型前的连接测试、知识库向量化）。在这里填价格（美元 / 百万 token），从保存起的调用按它算花费，之前的不补算。")}</p>
    <ul className="m-0 flex list-none flex-col gap-2 p-0">{items.map(item => {
      const draft = draftOf(item);
      return <li key={item.model} data-testid="side-price" data-model={item.model} className="flex min-w-0 flex-wrap items-end gap-3 rounded-md border border-line bg-surface p-3">
        <div className="flex min-w-0 flex-1 basis-60 flex-col gap-0.5">
          <span className="font-mono text-small text-ink [overflow-wrap:anywhere]">{item.model}</span>
          <span className="text-caption text-muted-foreground">{`${item.purposes.map(key => usageGroupLabel("purpose", { key }, w)).join(w.list)} · ${t("最近 90 天 {n} 次").replace("{n}", String(item.calls))}`}</span>
        </div>
        <label className="flex flex-col gap-1 text-caption text-muted-foreground">{`${t("输入价")}${colon()}`}
          <input inputMode="decimal" data-testid="side-price-input" aria-label={`${t("输入价")} · ${item.model}`} value={draft.input} className={field}
            onChange={event => setDrafts(current => ({ ...current, [item.model]: { ...draft, input: event.target.value } }))} /></label>
        <label className="flex flex-col gap-1 text-caption text-muted-foreground">{`${t("输出价")}${colon()}`}
          <input inputMode="decimal" data-testid="side-price-output" aria-label={`${t("输出价")} · ${item.model}`} value={draft.output} className={field}
            onChange={event => setDrafts(current => ({ ...current, [item.model]: { ...draft, output: event.target.value } }))} /></label>
        <Button type="button" size="sm" data-testid="side-price-save" disabled={working === item.model} className="max-md:h-11" onClick={() => void save(item)}>{t("保存")}</Button>
      </li>;
    })}</ul>
  </section>;
}
