// The pure part of quoting: the text of a selection (lists keep their markers), a quote's wire shape, where the 引用选中内容 button goes.
// No imports but a type, so a test can load this file alone.
import type { ReplyQuote } from "../../api/conversations";

/** A piece of rendered text in reading order: which block it sits in, whether a list item starts with it (its marker), and whether it is preformatted. */
export type Segment = { text: string; block: unknown; marker?: string; pre?: boolean };

/** A quote's text as sent: line ends unified, no trailing blanks, at most one blank line in a row.  It is never shortened (the draft store refuses what is too long). */
export function cleanQuoteText(text: string): string {
  return text.replace(/\r\n?/g, "\n").split("\n").map(line => line.trimEnd()).join("\n").replace(/\n{3,}/g, "\n\n").trim();
}

/** "- " for a bullet, "3. " for a numbered item, two spaces more for each list it sits in. */
export function listMarker(ordered: boolean, number: number, depth: number): string {
  return `${"  ".repeat(depth)}${ordered ? `${number}.` : "-"} `;
}

/** The segments as lines: a new block starts a new line (with its list marker), blanks between inline pieces collapse as the page shows them. */
export function joinSegments(segments: readonly Segment[]): string {
  let out = "", last: unknown, started = false;
  for (const seg of segments) {
    const same = started && seg.block === last;
    if (!seg.pre && !seg.text.trim() && !same) continue;
    let text = seg.pre ? seg.text : seg.text.replace(/\s+/g, " ");
    if (!same) {
      if (out) out += "\n";
      if (!seg.pre) text = text.trimStart();
      out += seg.marker ?? "";
    }
    out += text; last = seg.block; started = true;
  }
  return cleanQuoteText(out);
}

type Source = { role?: string | null; turn?: string | null; conversation?: string | null };

/** A quote of selected text from the message that `source` describes; null when nothing is left of it or the message is not the owner's or the bot's. */
export function selectionQuote(text: string, source: Source): ReplyQuote | null {
  const clean = cleanQuoteText(text);
  if (!clean || (source.role !== "user" && source.role !== "assistant")) return null;
  return { role: source.role, kind: "selection", text: clean, ...(source.turn ? { turn_id: source.turn } : {}), ...(source.conversation ? { conversation_id: source.conversation } : {}) };
}

/** A quote of a whole message, exactly as it was written. */
export function messageQuote(m: { role: "user" | "assistant" | "tool"; content: string; turn_id?: string }, conversationId?: string | null): ReplyQuote | null {
  if ((m.role !== "user" && m.role !== "assistant") || !m.content.trim()) return null;
  return { role: m.role, kind: "message", text: m.content, ...(m.turn_id ? { turn_id: m.turn_id } : {}), ...(conversationId ? { conversation_id: conversationId } : {}) };
}

export type Box = { left: number; right: number; top: number; bottom: number };
export const BUTTON_SIZE = { w: 148, h: 44 } as const;

/**
 * The button's spot (its top edge and the x of its middle) for a selection whose last line is `rect`: under that line, or over it when the screen
 * ends there (the phone's own menu sits above a selection), always inside the screen.  null when the selection has scrolled out of view.
 */
export function placeButton(rect: Box, view: { w: number; h: number }, size = BUTTON_SIZE, gap = 8, margin = 8): { left: number; top: number } | null {
  if (rect.bottom < 0 || rect.top > view.h) return null;
  const half = size.w / 2;
  const left = Math.min(Math.max((rect.left + rect.right) / 2, margin + half), Math.max(margin + half, view.w - margin - half));
  const below = rect.bottom + gap, above = rect.top - gap - size.h;
  const top = below + size.h <= view.h - margin ? below : above >= margin ? above : Math.max(margin, view.h - margin - size.h);
  return { left, top };
}
