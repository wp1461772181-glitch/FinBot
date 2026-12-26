// Reading aids for a long answer (pure; the components that use them are app/chat/AnswerOutline.tsx and app/chat/answer-table.tsx).
//   - worthOutline(markdown): is this answer long enough, and does it have enough headings, for a heading outline?  A cheap string
//     check (most answers are short and stop at the length test), so 200 answers on the page cost almost nothing.
//   - buildOutline(headings): the outline items from the headings the page really rendered (level + text, in document order).
//     The headings come from the DOM, not from re-parsing the Markdown, so what the outline lists is what a jump can reach.
//   - tableText(rows): a table's cell texts as tab-separated lines (pastes into a sheet, reads fine as plain text).

export const OUTLINE_MIN_CHARS = 1200;
export const OUTLINE_MIN_HEADINGS = 3;
export const OUTLINE_MAX_ITEMS = 40;
export const OUTLINE_TITLE_MAX = 60;

const FENCE = /^ {0,3}(`{3,}|~{3,})(.*)$/;
const ATX = /^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$/;

/** The ATX headings (`## Title`) of a Markdown text that are not inside a code fence, as { level, text } in order. */
export function scanHeadings(markdown) {
  const found = [];
  let fence = null;
  for (const line of String(markdown ?? "").split(/\r?\n/)) {
    const open = FENCE.exec(line);
    if (fence) {
      if (open && open[1][0] === fence.char && open[1].length >= fence.size && !open[2].trim()) fence = null;
      continue;
    }
    // a backtick "fence" with a backtick in its info string is inline code, not a fence
    if (open && !(open[1][0] === "`" && open[2].includes("`"))) { fence = { char: open[1][0], size: open[1].length }; continue; }
    const heading = ATX.exec(line);
    if (heading && heading[2].trim()) found.push({ level: heading[1].length, text: heading[2].trim() });
  }
  return found;
}

/** True when the answer is long and has headings enough to be worth a jump list. */
export function worthOutline(markdown) {
  const text = String(markdown ?? "");
  if (text.length < OUTLINE_MIN_CHARS) return false;
  return scanHeadings(text).length >= OUTLINE_MIN_HEADINGS;
}

/** One line, whitespace folded, at most OUTLINE_TITLE_MAX characters. */
export function cleanTitle(text) {
  const chars = Array.from(String(text ?? "").replace(/\s+/g, " ").trim());
  return chars.length > OUTLINE_TITLE_MAX ? `${chars.slice(0, OUTLINE_TITLE_MAX - 1).join("")}…` : chars.join("");
}

/**
 * The outline of an answer from its rendered headings ({ level 1..6, text }, document order).  Each item keeps `index`, its place among
 * ALL the answer's headings (the jump finds the heading by it, so duplicates and skipped empty headings cannot mix up), `depth` (0..2:
 * how many shallower headings it sits under, so h1 -> h3 is one step in, not two), `parent` (the title it sits under, "" at the top),
 * and `nth`/`total` among headings with the same title.  Fewer than OUTLINE_MIN_HEADINGS usable headings: no outline ([]).
 */
export function buildOutline(headings) {
  const items = [], stack = [];
  (headings ?? []).forEach((heading, index) => {
    const text = cleanTitle(heading?.text);
    if (!text) return;
    const level = Math.min(6, Math.max(1, Math.trunc(Number(heading.level)) || 1));
    while (stack.length && stack[stack.length - 1].level >= level) stack.pop();
    items.push({ index, level, depth: Math.min(stack.length, 2), text, parent: stack.length ? stack[stack.length - 1].text : "", nth: 1, total: 1 });
    stack.push({ level, text });
  });
  if (items.length < OUTLINE_MIN_HEADINGS) return [];
  const seen = new Map();
  for (const item of items) { item.nth = (seen.get(item.text) ?? 0) + 1; seen.set(item.text, item.nth); }
  for (const item of items) item.total = seen.get(item.text);
  return items.slice(0, OUTLINE_MAX_ITEMS);
}

/** A cell's text on one line. */
export const cleanCell = (text) => String(text ?? "").replace(/\s+/g, " ").trim();

/** Rows of cell texts as tab-separated lines; rows with nothing in them are left out. */
export function tableText(rows) {
  return (rows ?? []).map(row => (row ?? []).map(cleanCell)).filter(row => row.some(Boolean)).map(row => row.join("\t")).join("\n");
}
