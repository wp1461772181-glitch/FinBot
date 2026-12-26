// Wires the reply quotes to the signed-in owner; the composer, the messages and the chat session share this one basket.
import { useSyncExternalStore } from "react";
import { chatIdentityKeys } from "../../chat-identity.mjs";
import { createReplyDrafts } from "../../reply-drafts.mjs";
import type { ReplyQuote } from "../../api/conversations";

/** Who is signed in, only to tell one login from another (kept in memory, never written anywhere). */
function owner(): string {
  try { return typeof window === "undefined" || window.localStorage.getItem(chatIdentityKeys.mode) !== "personal" ? "" : window.localStorage.getItem(chatIdentityKeys.personal) ?? ""; } catch { return ""; }
}

/** The one basket of quotes; it belongs to one line (`fileLine(bot)`) at a time. */
export const replyDrafts = createReplyDrafts({ owner });

export const useReplyDraft = (line: string): readonly ReplyQuote[] => useSyncExternalStore(replyDrafts.subscribe, () => replyDrafts.quotes(line), () => replyDrafts.quotes(line));
/** How many quotes wait on another line (for the 带过来 button). */
export const useOtherReplyCount = (line: string): number => useSyncExternalStore(replyDrafts.subscribe, () => replyDrafts.other(line), () => replyDrafts.other(line));

/** "added"; "duplicate" (same quote there already, or no text); "full" (10 quotes); "long" (over 40000 characters in all).  A quote added on another line brings the basket along. */
export const addReplyQuote = (line: string, quote: ReplyQuote) => replyDrafts.add(line, quote);
export const removeReplyQuote = (line: string, index: number): void => replyDrafts.remove(line, index);
export const clearReplyQuotes = (line: string): void => replyDrafts.clear(line);
/** Bring the basket to this line (explicit only; nothing is sent). */
export const moveReplyQuotes = (toLine: string): void => replyDrafts.move(toLine);
