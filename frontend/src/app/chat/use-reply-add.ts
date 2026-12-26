import { useCallback, type RefObject } from "react";
import { notify } from "@/components/state/notify";
import type { ReplyQuote } from "../../api/conversations";
import { useLocale } from "../../i18n";
import { addReplyQuote } from "./reply-drafts";

/**
 * Puts a quote into the line's draft and says why when it did not go in.  True when the quote is in the draft (new, or it already was): the box then
 * takes the focus.  Nothing is sent: the reader still writes the question.
 */
export function useAddReplyQuote(line: string, draftBox: RefObject<HTMLTextAreaElement | null>) {
  const { t } = useLocale();
  return useCallback((quote: ReplyQuote): boolean => {
    const result = addReplyQuote(line, quote);
    if (result === "full") notify.error(t("最多引用 10 条。"), { id: "composer:reply" });
    else if (result === "long") notify.error(t("引用的内容太长了：合计最多 40000 字。"), { id: "composer:reply" });
    else {
      if (result === "duplicate") notify.info(t("这段已经引用过了。"), { id: "composer:reply" });
      draftBox.current?.focus({ preventScroll: true });
      return true;
    }
    return false;
  }, [line, draftBox, t]);
}
