import { useState } from "react";
import { Button } from "@/components/ui/button";
import type { DossierNote } from "../../api/dossier";
import { colon, formatDateTime, useLocale } from "../../i18n";
import { PickBox } from "./DossierHistory";

/** The answers the owner pinned to this company, newest first: the question and the answer in full (opened on request), with a pick for the comparison and an unpin. */
export function NoteList({ notes, picks, busy, onPick, onUnpin }: { notes: DossierNote[]; picks: string[]; busy: string | null; onPick: (key: string) => void; onUnpin: (note: DossierNote) => void }) {
  const { t, locale } = useLocale();
  const [open, setOpen] = useState<Set<string>>(new Set());
  if (notes.length === 0) return <p className="m-0 text-small text-muted-foreground">{t("还没有固定的回答。在聊天回答下选择保存到公司档案，它会出现在这里。")}</p>;
  const toggle = (id: string) => setOpen(prev => { const next = new Set(prev); if (!next.delete(id)) next.add(id); return next; });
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
          <Button type="button" variant="ghost" size="sm" disabled={busy === n.id} onClick={() => onUnpin(n)}>{t("取消固定")}</Button>
        </div>
      </li>;
    })}
  </ul>;
}
