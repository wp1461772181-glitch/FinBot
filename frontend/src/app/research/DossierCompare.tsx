import { useState } from "react";
import { Button } from "@/components/ui/button";
import { StatusBadge } from "@/components/StatusBadge";
import type { Dossier } from "../../api/dossier";
import { colon, formatDate, formatDateTime, useLocale } from "../../i18n";
import { assumptionState, compareDraft, dayStamp, safeLink, sinceEarlier, statePhrase, stateKind, verdictOf, type Judgment } from "./dossier-model.mjs";
import { LINK, Section } from "./DossierView";

const SHOWN = 5;

function Side({ title, j }: { title: string; j: Judgment }) {
  const { t, locale } = useLocale();
  return <div data-testid="dossier-compare-side" className="flex min-w-0 flex-col gap-2 rounded-md border border-line bg-background p-3">
    <div className="flex flex-wrap items-baseline gap-x-2"><h3 className="m-0 text-small font-medium text-ink">{title}</h3>
      <span className="font-mono text-caption text-muted-foreground">{dayStamp(j.at) || t("日期不详")}</span>
      <span className="text-caption text-muted-foreground">{j.kind === "view" ? t("看法") : t("固定的回答")}</span></div>
    {j.question && <p className="m-0 text-caption text-muted-foreground [overflow-wrap:anywhere]">{t("问")}{colon(locale)}{j.question}</p>}
    <p className="m-0 whitespace-pre-wrap text-small text-ink [overflow-wrap:anywhere]">{j.text}</p>
    {j.assumptions.length > 0 && <ul className="m-0 flex list-none flex-col gap-1 p-0">{j.assumptions.map(a => <li key={a.id} className="text-caption text-ink-2 [overflow-wrap:anywhere]">
      · {a.text}（{t(statePhrase((assumptionState(a) as { state: string }).state))}）</li>)}</ul>}
  </div>;
}

/**
 * 对比: two saved judgments side by side, in full and dated, then what came in after the earlier one: new reports, new checks (counted by verdict) and the assumptions whose
 * verdict has changed.  The button only places a draft in the composer; the prompt says when it had to cut a text, and the texts above are never cut.
 */
export function ComparePanel({ dossier, pair, picked, onClear, onDraft }: { dossier: Dossier; pair: [Judgment, Judgment] | null; picked: number; onClear: () => void; onDraft: (prompt: string) => void }) {
  const { t, locale } = useLocale();
  const [all, setAll] = useState(false);
  const note = <Button type="button" variant="ghost" size="sm" onClick={onClear} disabled={picked === 0}>{t("清除选择")}</Button>;
  if (!pair) return <Section title={t("对比两次判断")} testId="dossier-compare" note={note}>
    <p className="m-0 text-small text-muted-foreground">{picked === 0 ? t("在下面的历史版本或固定的回答里选两条，看它们相隔期间有什么变化。") : t("再选一条，就能对比。")}</p>
  </Section>;
  const [earlier, later] = pair;
  const since = sinceEarlier(dossier, earlier);
  const draft = compareDraft({ symbol: dossier.symbol, name: dossier.name }, pair, since);
  const c = since.counts;
  const shown = all ? since.checks : since.checks.slice(0, SHOWN);
  return <Section title={t("对比两次判断")} testId="dossier-compare" note={note}>
    <div className="grid gap-3 md:grid-cols-2"><Side title={t("较早")} j={earlier} /><Side title={t("较晚")} j={later} /></div>
    {earlier.text.trim() === later.text.trim() && <p className="m-0 text-caption text-muted-foreground">{t("两次的文字相同。")}</p>}
    <h3 className="m-0 text-small font-medium text-ink">{t("自较早判断以来")} · {dayStamp(earlier.at)}</h3>
    <ul data-testid="dossier-compare-counts" className="m-0 flex list-none flex-wrap gap-x-4 gap-y-1 p-0 text-small text-ink-2">
      <li>{t("新报告")}{colon(locale)}{c.filings}</li><li>{t("新增检查")}{colon(locale)}{c.checks}</li>
      <li>{t("仍然成立")}{colon(locale)}{c.holds}</li><li>{t("已被推翻")}{colon(locale)}{c.broken}</li><li>{t("无法判断")}{colon(locale)}{c.unknown}</li>
      <li>{t("结论有变化的假设")}{colon(locale)}{c.changed}</li>
    </ul>
    {since.changes.length > 0 && <ul data-testid="dossier-compare-changes" className="m-0 flex list-none flex-col gap-1 p-0">{since.changes.map(ch => <li key={ch.assumption.id} className="text-small text-ink [overflow-wrap:anywhere]">
      {ch.assumption.text}：{t(statePhrase(ch.from))} → {t(statePhrase(ch.to))}</li>)}</ul>}
    {since.filings.length > 0 && <div className="flex flex-col gap-1"><h4 className="m-0 text-caption text-muted-foreground">{t("新报告")}</h4>
      <ul className="m-0 flex list-none flex-col gap-1 p-0">{since.filings.map(f => { const url = safeLink(f.source_url) as string | null; return <li key={f.accession_number} className="flex flex-wrap items-baseline gap-x-2 text-small text-ink">
        <span className="font-mono">{f.form}</span><span className="text-caption text-muted-foreground">{formatDate(f.filed_at, locale)}</span>
        {url ? <a href={url} target="_blank" rel="noopener noreferrer" className={LINK}>{t("打开原始来源")}</a> : <span className="text-caption text-muted-foreground">{t("原始来源链接未记录")}</span>}</li>; })}</ul></div>}
    {since.checks.length > 0 && <div className="flex flex-col gap-1"><h4 className="m-0 text-caption text-muted-foreground">{t("新增检查")}</h4>
      <ul data-testid="dossier-compare-checks" className="m-0 flex list-none flex-col gap-2 p-0">{shown.map(({ assumption, check }) => { const url = safeLink(check.evidence?.source_url) as string | null; return <li key={check.id} className="flex min-w-0 flex-col gap-0.5">
        <div className="flex flex-wrap items-center gap-2"><StatusBadge kind={stateKind(verdictOf(check.verdict))} className="h-5">{t(statePhrase(verdictOf(check.verdict)))}</StatusBadge>
          <span className="text-caption text-muted-foreground">{formatDateTime(check.created_at, locale)}</span>
          {url && <a href={url} target="_blank" rel="noopener noreferrer" className={LINK}>{t("打开原始来源")}</a>}</div>
        <p className="m-0 text-small text-ink [overflow-wrap:anywhere]">{assumption.text}</p>
        {check.reason && <p className="m-0 text-caption text-ink-2 [overflow-wrap:anywhere]">{check.reason}</p>}</li>; })}</ul>
      {since.checks.length > SHOWN && <Button type="button" variant="ghost" size="sm" className="w-fit" aria-expanded={all} onClick={() => setAll(v => !v)}>{all ? t("只看最近几次") : `${t("显示全部检查")} (${since.checks.length})`}</Button>}</div>}
    {c.filings === 0 && c.checks === 0 && <p className="m-0 text-small text-muted-foreground">{t("这段时间没有新报告，也没有新的检查记录。")}</p>}
    <div className="flex flex-col gap-2 border-t border-line pt-3">
      {draft.truncated && <p data-testid="dossier-draft-cut" role="status" className="m-0 text-caption text-muted-foreground">{t("提示词放不下全部原文，已截断")}{colon(locale)}{draft.cut.map(x => `${x.label}（${x.original}）`).join("、")}。{t("完整原文在上面。")}</p>}
      <Button type="button" data-testid="dossier-compare-draft" className="w-fit" onClick={() => onDraft(draft.text)}>{t("交给 bot 对比差异")}</Button>
    </div>
  </Section>;
}
