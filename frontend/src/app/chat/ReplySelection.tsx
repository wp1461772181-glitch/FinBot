import { useEffect, useRef, useState, type RefObject } from "react";
import { createPortal } from "react-dom";
import { Quote } from "lucide-react";
import type { ReplyQuote } from "../../api/conversations";
import { useLocale } from "../../i18n";
import { useAddReplyQuote } from "./use-reply-add";
import { joinSegments, listMarker, placeButton, selectionQuote, cleanQuoteText, type Segment } from "./use-reply-range";

// What can be quoted: the text of one message (it carries data-reply-source, plus the role, turn and conversation it belongs to).
// Buttons, dialogs and the like inside it are not text of the message.
const SOURCE = "[data-reply-source]";
const SKIP = "button,[role='button'],[role='dialog'],[role='tooltip'],[data-radix-popper-content-wrapper],input,textarea,select,script,style";
const BLOCK = "li,p,h1,h2,h3,h4,h5,h6,pre,blockquote,td,th,div";

const elementOf = (node: Node | null): Element | null => node instanceof Element ? node : node?.parentElement ?? null;
/** The closest ancestor-or-self of `from` that matches and lies inside `root`. */
function closestIn(from: Element | null, selector: string, root: Element): Element | null {
  const found = from?.closest(selector) ?? null;
  return found && root.contains(found) ? found : null;
}

/** The message text a selection lies in; null when it reaches out of one message's text or begins or ends in a control. */
function sourceOf(range: Range): HTMLElement | null {
  const root = elementOf(range.commonAncestorContainer)?.closest<HTMLElement>(SOURCE) ?? null;
  if (!root) return null;
  return closestIn(elementOf(range.startContainer), SKIP, root) || closestIn(elementOf(range.endContainer), SKIP, root) ? null : root;
}

/** "- ", or "3. " with the number the item really has (the selection may begin below the first), two spaces deeper per outer list. */
function markerOf(li: Element, root: Element): string {
  const list = li.parentElement, ordered = list?.tagName === "OL";
  let depth = 0;
  for (let up = list?.parentElement ?? null; up && up !== root && root.contains(up); up = up.parentElement) if (up.tagName === "UL" || up.tagName === "OL") depth++;
  if (!list || !ordered) return listMarker(false, 0, depth);
  const first = Number.parseInt(list.getAttribute("start") ?? "1", 10);
  return listMarker(true, (Number.isNaN(first) ? 1 : first) + Array.from(list.children).filter(item => item.tagName === "LI").indexOf(li), depth);
}

/** The selected text as plain lines, read from the rendered page: a list item starts with its marker when the selection takes it from its start. */
function rangeText(range: Range, root: HTMLElement): string {
  if (root.hasAttribute("data-reply-plain") || range.commonAncestorContainer.nodeType === Node.TEXT_NODE) return cleanQuoteText(range.toString());
  const walker = document.createTreeWalker(range.commonAncestorContainer, NodeFilter.SHOW_TEXT), segments: Segment[] = [];
  let lastItem: Element | null = null;
  for (let node = walker.nextNode() as Text | null; node; node = walker.nextNode() as Text | null) {
    if (!range.intersectsNode(node)) continue;
    const parent = node.parentElement;
    if (!parent || closestIn(parent, SKIP, root)) continue;
    const text = node.data.slice(node === range.startContainer ? range.startOffset : 0, node === range.endContainer ? range.endOffset : node.data.length);
    if (!text) continue;
    const item = closestIn(parent, "li", root);
    let marker: string | undefined;
    if (item && item !== lastItem && text.trim()) {
      lastItem = item;
      if (range.comparePoint(item, 0) === 0) marker = markerOf(item, root);
    }
    segments.push({ text, block: closestIn(parent, BLOCK, root) ?? root, marker, pre: Boolean(closestIn(parent, "pre", root)) });
  }
  return joinSegments(segments);
}

type Shown = { quote: ReplyQuote; left: number; top: number };

function readSelection(): Shown | null {
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed || selection.rangeCount !== 1) return null;
  const range = selection.getRangeAt(0), root = sourceOf(range);
  if (!root) return null;
  const quote = selectionQuote(rangeText(range, root), { role: root.dataset.replyRole, turn: root.dataset.replyTurn, conversation: root.dataset.replyConversation });
  if (!quote) return null;
  const rects = Array.from(range.getClientRects()).filter(rect => rect.width > 0 || rect.height > 0);
  const spot = placeButton(rects[rects.length - 1] ?? range.getBoundingClientRect(), { w: window.innerWidth, h: window.innerHeight });
  return spot && { quote, ...spot };
}

const same = (a: Shown | null, b: Shown | null) => a === b || (Boolean(a && b) && a!.left === b!.left && a!.top === b!.top && a!.quote.text === b!.quote.text && a!.quote.role === b!.quote.role && a!.quote.turn_id === b!.quote.turn_id);

/**
 * 「引用选中内容」: a small button under the text selected inside one message (the owner's question or the bot's answer; a selection that reaches
 * across messages, or begins in a control, shows nothing).  It sits under the last selected line, or over it when there is no room, and follows
 * the page when it scrolls.  A press keeps the selection (and holds off re-reading it while the finger or mouse is down), and the click uses the
 * quote read just before.  The quote goes into the line's draft; the selection is cleared and the input takes the focus.  Nothing is sent.
 */
export function ReplySelectionButton({ line, draftBox }: { line: string; draftBox: RefObject<HTMLTextAreaElement | null> }) {
  const { t } = useLocale(), add = useAddReplyQuote(line, draftBox);
  const [shown, setShown] = useState<Shown | null>(null);
  const pressing = useRef(false);
  useEffect(() => {
    let timer = 0, frame = 0;
    const read = () => { if (!pressing.current) setShown(prev => { const next = readSelection(); return same(prev, next) ? prev : next; }); };
    // a selection settles (a phone's handles keep moving it) before the button follows; scrolling and resizing follow at once
    const onSelect = () => { window.clearTimeout(timer); timer = window.setTimeout(read, 120); };
    const onMove = () => { if (!frame) frame = window.requestAnimationFrame(() => { frame = 0; read(); }); };
    document.addEventListener("selectionchange", onSelect);
    window.addEventListener("scroll", onMove, true);
    window.addEventListener("resize", onMove);
    return () => {
      window.clearTimeout(timer); window.cancelAnimationFrame(frame);
      document.removeEventListener("selectionchange", onSelect); window.removeEventListener("scroll", onMove, true); window.removeEventListener("resize", onMove);
    };
  }, []);
  if (!shown || typeof document === "undefined") return null;
  const release = () => window.setTimeout(() => { pressing.current = false; }, 300);
  return createPortal(<button type="button" data-testid="quote-selection" style={{ left: shown.left, top: shown.top }}
    onMouseDown={event => event.preventDefault()}
    onPointerDown={() => { pressing.current = true; window.addEventListener("pointerup", release, { once: true }); window.addEventListener("pointercancel", release, { once: true }); }}
    onClick={() => { pressing.current = false; if (add(shown.quote)) { window.getSelection()?.removeAllRanges(); setShown(null); } }}
    className="fixed z-overlay inline-flex h-9 -translate-x-1/2 touch-manipulation select-none items-center gap-1.5 whitespace-nowrap rounded-full border border-line-strong bg-surface px-3 text-small text-ink shadow-pop outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring max-lg:h-11">
    <Quote aria-hidden="true" className="size-4 text-muted-foreground" />{t("引用选中内容")}
  </button>, document.body);
}
