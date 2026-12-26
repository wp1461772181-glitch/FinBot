import { useEffect, useState } from "react";
import { LoaderCircle } from "lucide-react";
import { answerNowAgentTurn } from "../../api/answer-now";
import { answerNowNote } from "../../chat-turn-actions.mjs";
import { useLocale } from "../../i18n";
import { useChat } from "./ChatSessionProvider";

const buttonClass = "inline-flex h-8 max-lg:h-11 items-center gap-1.5 rounded-sm border border-line px-3 text-small text-ink outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60";

/** Beside the stop button while a turn answers: 用已有资料回答 (once per turn; disabled from the click on) and 转到后台 (only when the server keeps the turn). */
export function TurnControls() {
  const { t } = useLocale(), c = useChat(), { target, goBackground } = c.turnControl;
  const turnId = target?.turnId ?? null;
  const [sent, setSent] = useState<string | null>(null), [note, setNote] = useState<{ text: string; failed: boolean } | null>(null);
  useEffect(() => { setNote(null); }, [turnId]);
  if (!target) return null;
  async function answerNow() {
    if (!target || sent === target.turnId) return;
    const { conversationId, turnId: id } = target;
    setSent(id); setNote(null);
    const result = await answerNowAgentTurn(conversationId, id);
    setNote({ text: t(answerNowNote(result)), failed: !result.accepted });
    if (!result.accepted) setSent(current => (current === id ? null : current));      // refused or not reached: it can be asked again
  }
  const waiting = sent === target.turnId;
  return <div data-testid="turn-controls" className="flex flex-wrap items-center gap-2 px-2 pt-2">
    <button type="button" data-testid="answer-now" disabled={waiting} aria-busy={waiting && !note} onClick={() => void answerNow()} className={buttonClass}>
      {waiting && !note && <LoaderCircle aria-hidden="true" className="size-3.5 motion-safe:animate-spin" />}{t("用已有资料回答")}
    </button>
    {target.detachable && <button type="button" data-testid="go-background" onClick={goBackground} className={buttonClass}>{t("转到后台")}</button>}
    {note && <span data-testid="turn-controls-note" role={note.failed ? "alert" : "status"} className="min-w-0 text-small text-muted-foreground">{note.text}</span>}
  </div>;
}
