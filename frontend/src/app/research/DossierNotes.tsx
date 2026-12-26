import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { notify } from "@/components/state/notify";
import { ApiError } from "../../api/base";
import type { DossierNote } from "../../api/dossier";
import { fetchHistoryTurn } from "../../api/history-search";
import { answerQuote, quoteStillWanted } from "../../history-quote.mjs";
import { RESEARCH_ACTIONS } from "../../research-draft.mjs";
import { colon, formatDateTime, useLocale } from "../../i18n";
import { fileLine } from "../chat/attachment-drafts";
import { draftOwner } from "../chat/draft-owner";
import { addReplyQuote, moveReplyQuotes } from "../chat/reply-drafts";
import { useResearchDraft } from "../chat/ResearchActions";
import { useTurnLink } from "../chat/use-turn-link";
import { useWorkspace } from "../workspace";
import { PickBox } from "./DossierHistory";

const ASKS = RESEARCH_ACTIONS.filter(a => a.id === "deeper" || a.id === "counter");
const NOTE_TOAST = "dossier:quote";

/**
 * The answers the owner pinned to this company, newest first: the question and the answer in full (opened on request), with a pick for the comparison and an unpin.
 * Each answer can also go back to its original turn, be quoted whole (the structured reply quote, with its conversation and turn), or start an editable
 * follow-up in the default bot's composer.  Nothing is sent.
 */
export function NoteList({ notes, picks, busy, onPick, onUnpin }: { notes: DossierNote[]; picks: string[]; busy: string | null; onPick: (key: string) => void; onUnpin: (note: DossierNote) => void }) {
  const { t, locale } = useLocale();
  const ws = useWorkspace(), draft = useResearchDraft(), openTurn = useTurnLink();
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState<string | null>(null);
  const [failed, setFailed] = useState<{ id: string; text: string } | null>(null);
  const ctlRef = useRef<AbortController | null>(null), token = useRef(0);
  const bot = ws.bots.defaultBot, line = bot ? fileLine(bot) : "";
  /** What the page is on right now, for a reply that comes back later. */
  const live = useRef({ line, draft });
  live.current = { line, draft };
  useEffect(() => () => { token.current++; ctlRef.current?.abort(); }, []);
  if (notes.length === 0) return <p className="m-0 text-small text-muted-foreground">{t("还没有固定的回答。在聊天回答下选择保存到公司档案，它会出现在这里。")}</p>;
  const toggle = (id: string) => setOpen(prev => { const next = new Set(prev); if (!next.delete(id)) next.add(id); return next; });

  /**
   * The note's whole original answer into the default bot's quotes.  The note itself only holds a preview, so the turn is fetched; if that fails
   * nothing is quoted (never the preview).  Resolves true when the quote is there (new, or it already was) and nothing else needs the owner first.
   */
  const quote = async (n: DossierNote): Promise<boolean> => {
    if (ctlRef.current) return false;
    if (!ws.personal || !bot) { notify.error(!ws.personal ? t("登录个人账号后才能这样用。") : ws.bots.loaded ? t("没有找到默认 bot，请先在 bot 列表里设置一个。") : t("bot 列表还在加载，请稍后再试。"), { id: NOTE_TOAST }); return false; }
    const ctl = new AbortController(), mine = ++token.current;
    const asked = { line, conversationId: n.conversation_id, token: mine, owner: draftOwner() };
    const wanted = () => !ctl.signal.aborted && quoteStillWanted(asked, { line: live.current.line, conversationId: n.conversation_id, token: token.current, owner: draftOwner() });
    ctlRef.current = ctl; setLoading(n.id); setFailed(null);
    try {
      const turn = await fetchHistoryTurn(n.turn_id, n.conversation_id, ctl.signal);
      if (ctl.signal.aborted) return false;
      if (!wanted()) { notify.error(t("你已切换账号或 bot，引用没有加入。"), { id: NOTE_TOAST }); return false; }
      const built = answerQuote({ answer: turn.answer, turnId: n.turn_id, conversationId: n.conversation_id });
      if (!built.ok) { notify.error(built.reason === "long" ? t("这条回答超过 40000 字，放不下引用。可以回到原对话，选取需要的部分再引用。") : t("这条回答没有可引用的内容。"), { id: NOTE_TOAST }); return false; }
      const result = addReplyQuote(asked.line, built.quote);
      if (result === "full") { notify.error(t("最多引用 10 条。"), { id: NOTE_TOAST }); return false; }
      if (result === "long") { notify.error(t("引用的内容太长了：合计最多 40000 字。"), { id: NOTE_TOAST }); return false; }
      if (result === "duplicate") moveReplyQuotes(asked.line);
      return true;
    } catch (e) {
      if (!ctl.signal.aborted && token.current === mine) setFailed({ id: n.id, text: `${t(e instanceof ApiError ? e.message : "没能读取这条回答。")}${t("没有加入引用，请再点一次重试。")}` });
      return false;
    } finally {
      if (ctlRef.current === ctl) { ctlRef.current = null; if (!ctl.signal.aborted) setLoading(null); }
    }
  };
  const ask = async (n: DossierNote, prompt: string) => { if (await quote(n)) live.current.draft(t(prompt)); };

  return <ul data-testid="dossier-notes" className="m-0 flex list-none flex-col gap-3 p-0">
    {notes.map(n => {
      const expanded = open.has(n.id);
      return <li key={n.id} data-testid="dossier-note" className="flex min-w-0 flex-col gap-2 rounded-md border border-line bg-background p-3">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span className="text-caption text-muted-foreground">{formatDateTime(n.at, locale)}</span>
          <span className="ml-auto"><PickBox picked={picks.includes(`note:${n.id}`)} label={`${t("选来对比")} ${n.question.slice(0, 20)}`} onToggle={() => onPick(`note:${n.id}`)} /></span>
        </div>
        <p className="m-0 text-small font-medium text-ink [overflow-wrap:anywhere]">{t("问")}{colon(locale)}{n.question}</p>
        <p data-testid="dossier-note-answer" style={expanded ? undefined : { display: "-webkit-box", WebkitLineClamp: 4, WebkitBoxOrient: "vertical", overflow: "hidden" }}
          className="m-0 whitespace-pre-wrap text-small text-ink-2 [overflow-wrap:anywhere]">{n.answer}</p>
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="ghost" size="sm" aria-expanded={expanded} onClick={() => toggle(n.id)}>{expanded ? t("收起") : t("展开全文")}</Button>
          <Button type="button" variant="ghost" size="sm" data-testid="note-open-turn" onClick={() => openTurn({ conversationId: n.conversation_id, turnId: n.turn_id, botId: n.bot_id, messageId: "", role: "assistant", createdAt: n.at, title: "", snippet: "" })}>{t("回到原对话")}</Button>
          <Button type="button" variant="ghost" size="sm" data-testid="note-quote" disabled={loading !== null} onClick={() => { void quote(n).then(ok => { if (ok) notify.success(t("已加入引用，到默认 bot 的聊天里补充问题后再发送。"), { id: NOTE_TOAST }); }); }}>{loading === n.id ? t("正在读取…") : t("引用这条回答")}</Button>
          {ASKS.map(a => <Button key={a.id} type="button" variant="ghost" size="sm" data-testid={`note-${a.id}`} disabled={loading !== null} onClick={() => { void ask(n, a.prompt); }}>{t(a.label)}</Button>)}
          <Button type="button" variant="ghost" size="sm" disabled={busy === n.id} onClick={() => onUnpin(n)}>{t("取消固定")}</Button>
        </div>
        {failed?.id === n.id && <p role="alert" data-testid="note-quote-error" className="m-0 text-small text-destructive [overflow-wrap:anywhere]">{failed.text}</p>}
      </li>;
    })}
  </ul>;
}
