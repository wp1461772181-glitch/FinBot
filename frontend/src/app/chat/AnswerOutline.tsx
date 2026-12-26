import { useEffect, useId, useMemo, useState, type RefObject } from "react";
import { ChevronDown } from "lucide-react";
import { buildOutline, worthOutline, type OutlineItem } from "../../answer-reading.mjs";
import { useLocale } from "../../i18n";

const HEADINGS = "h1,h2,h3,h4,h5,h6";

/**
 * A finished, long answer with several headings gets a folded 目录 above its text.  The headings are read from the rendered answer
 * (so what is listed can be reached), and a jump scrolls to the heading by its place in this answer: nothing gets an id, so two
 * answers with the same headings never collide.  Short answers stop at a string-length test and render nothing.  Its controls are
 * buttons, which the reply selection ignores, so quoting the answer's text is not affected.
 */
export function AnswerOutline({ text, bodyRef }: { text: string; bodyRef: RefObject<HTMLElement | null> }) {
  const { t } = useLocale(), listId = useId();
  const worth = useMemo(() => worthOutline(text), [text]);
  const [items, setItems] = useState<OutlineItem[]>([]);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const body = worth ? bodyRef.current : null;
    setItems(body ? buildOutline(Array.from(body.querySelectorAll(HEADINGS), el => ({ level: Number(el.tagName[1]), text: el.textContent ?? "" }))) : []);
  }, [worth, text, bodyRef]);

  if (!worth || items.length === 0) return null;

  const jump = (index: number) => {
    const heading = bodyRef.current?.querySelectorAll<HTMLElement>(HEADINGS)[index];
    if (!heading) return;
    const calm = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    heading.scrollIntoView({ block: "start", behavior: calm ? "auto" : "smooth" });
    heading.tabIndex = -1;
    heading.focus({ preventScroll: true });
    setOpen(false);
  };
  const label = (item: OutlineItem) => item.total > 1 ? `${item.text}，${item.parent ? `${item.parent}，` : ""}${item.nth}/${item.total}` : undefined;

  return <nav data-testid="answer-outline" aria-label={t("本回答目录")} className="mb-2">
    <button type="button" aria-expanded={open} aria-controls={listId} onClick={() => setOpen(v => !v)}
      className="inline-flex min-h-8 items-center gap-1 rounded-sm px-1 text-caption text-muted-foreground outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-ring">
      {t("目录")}<span className="tabular-nums">{items.length}</span>
      <ChevronDown aria-hidden className={`size-3.5 transition-transform ${open ? "rotate-180" : ""}`} />
    </button>
    <ul id={listId} hidden={!open} className="mt-1 max-h-56 overflow-y-auto rounded-md border border-line bg-surface p-1">
      {items.map(item => <li key={item.index}>
        <button type="button" aria-label={label(item)} onClick={() => jump(item.index)} style={{ paddingLeft: 8 + item.depth * 14 }}
          className="block min-h-8 w-full truncate rounded-sm py-1 pr-2 text-left text-caption text-ink-2 outline-none hover:bg-sunken focus-visible:ring-2 focus-visible:ring-ring">{item.text}</button>
      </li>)}
    </ul>
  </nav>;
}
