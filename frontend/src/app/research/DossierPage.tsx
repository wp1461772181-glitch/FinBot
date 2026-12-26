import { useState, type ReactNode } from "react";
import { Link, useParams } from "react-router";
import { ArrowLeft } from "lucide-react";
import { Button } from "@/components/ui/button";
import { StatusBadge } from "@/components/StatusBadge";
import { EmptyState } from "@/components/state/EmptyState";
import { ErrorBar } from "@/components/state/ErrorBar";
import { SkeletonCard } from "@/components/state/Skeleton";
import { confirm } from "@/components/state/confirm";
import { notify } from "@/components/state/notify";
import { getDossier, unpinDossierNote, type Dossier, type DossierNote } from "../../api/dossier";
import { colon, formatDateTime, useLocale } from "../../i18n";
import { paths } from "../../routes.mjs";
import { useResearchDraft } from "../chat/ResearchActions";
import { useWorkspace } from "../workspace";
import { CompanyUnknown } from "./CompanyPage";
import { ComparePanel } from "./DossierCompare";
import { FilingList, HistoryList, PickBox } from "./DossierHistory";
import { NoteList } from "./DossierNotes";
import { Section, ViewBody } from "./DossierView";
import { assumptionsDraft, continueDraft, counterDraft, judgments, selectedPair, splitViews, toggleSelection, trackDraft } from "./dossier-model.mjs";
import { isSupportedSymbol, actionMessage } from "./support";
import { useRead } from "./use-read";

/** 研究档案 (#/research/c/:symbol/dossier): what the owner has saved about one company, read from one owner-only request.  Reads and drafts only: every action places a prompt in the composer for the owner to send. */
export function DossierPage() {
  const raw = (useParams<{ symbol: string }>().symbol ?? "").trim();
  return isSupportedSymbol(raw) ? <DossierBody symbol={raw.toUpperCase()} /> : <CompanyUnknown raw={raw} />;
}

function DossierBody({ symbol }: { symbol: string }) {
  const { t, locale } = useLocale();
  const ws = useWorkspace();
  const draft = useResearchDraft();
  const [read, retry] = useRead(`dossier:${symbol}`, signal => getDossier(symbol, signal), ws.personal);
  const [removed, setRemoved] = useState<string[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [picks, setPicks] = useState<string[]>([]);
  const back = <Link to={paths.company(symbol)} className="inline-flex w-fit items-center gap-1 rounded-sm text-small text-brand outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring"><ArrowLeft aria-hidden="true" className="size-4" />{symbol}</Link>;
  const frame = (children: ReactNode) => <main data-testid="dossier-page" data-symbol={symbol} className="mx-auto flex w-full max-w-[1120px] flex-1 flex-col gap-4 p-4 lg:p-6">{back}{children}</main>;

  if (!ws.personal) return frame(<EmptyState title={t("研究档案只对本人开放")} description={t("登录个人聊天后才能查看研究档案。")} action={{ label: t("返回公司页"), to: paths.company(symbol) }} />);
  if (read.kind === "loading") return frame(<SkeletonCard className="h-48" />);
  if (read.kind === "error") return frame(<ErrorBar message={actionMessage(read.error, "研究档案暂时无法读取。")} onRetry={retry} />);

  const dossier: Dossier = { ...read.value, notes: read.value.notes.filter(n => !removed.includes(n.id)) };
  const all = judgments(dossier) as ReturnType<typeof judgments>;
  const keys = picks.filter(k => all.some(j => j.key === k));
  const pair = selectedPair(all, keys);
  const { current, history } = splitViews(dossier.views) as ReturnType<typeof splitViews>;
  const currentJudgment = current ? all.find(j => j.key === `view:${current.id}`) ?? null : null;
  const who = { symbol, name: dossier.name };
  const pick = (key: string) => setPicks(toggleSelection(keys, key));

  const unpin = async (note: DossierNote) => {
    const ok = await confirm({ title: t("取消固定这条回答？"), description: t("只是从研究档案里拿掉，原来的聊天不会删除。"), confirmLabel: t("取消固定"), cancelLabel: t("保留"), tone: "danger" });
    if (!ok) return;
    setBusy(note.id);
    try { await unpinDossierNote(symbol, note.id); setRemoved(ids => [...ids, note.id]); notify.success(t("已取消固定"), { id: `dossier-unpin:${note.id}` }); }
    catch (error) { notify.error(actionMessage(error, "取消固定失败，请重试。"), { id: `dossier-unpin:${note.id}` }); }
    finally { setBusy(null); }
  };

  return frame(<>
    <header className="flex flex-wrap items-center gap-x-4 gap-y-2">
      <div className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1">
        <h1 data-testid="dossier-title" className="font-mono text-title-l text-ink">{symbol}</h1>
        {dossier.name && dossier.name.trim().toUpperCase() !== symbol && <span className="text-body text-muted-foreground">{dossier.name}</span>}
        <span className="text-body text-ink-2">{t("研究档案")}</span>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {dossier.held && <StatusBadge kind="success">{t("持仓中")}</StatusBadge>}
        {dossier.watched && <StatusBadge kind="neutral">{t("在自选")}</StatusBadge>}
        {dossier.as_of && <span className="text-caption text-muted-foreground">{t("截至")} {formatDateTime(dossier.as_of, locale)}</span>}
      </div>
    </header>
    {dossier.unavailable.length > 0 && <p role="status" data-testid="dossier-unavailable" className="m-0 rounded-md border border-line bg-surface px-3 py-2 text-small text-ink-2">{t("这些内容暂时读不到，下面可能不完整")}{colon(locale)}{dossier.unavailable.join(locale === "en-US" ? ", " : "、")}</p>}

    <Section title={t("现在的看法")} testId="dossier-current" note={current && <span className="flex flex-wrap items-center gap-3"><span className="text-caption text-muted-foreground">{t("记录于")} {formatDateTime(current.created_at, locale)}</span>
      <PickBox picked={keys.includes(`view:${current.id}`)} label={t("选来对比")} onToggle={() => pick(`view:${current.id}`)} /></span>}>
      {current ? <ViewBody view={current} filings={dossier.filings} onAddAssumptions={currentJudgment ? () => draft(assumptionsDraft(who, currentJudgment).text) : undefined} /> : <div data-testid="dossier-onboarding" className="flex flex-col gap-2">
        <p className="m-0 text-small text-ink">{dossier.views.length === 0 ? t("你还没有记录对这家公司的看法。") : t("现在没有有效的看法，更早的版本在下面。")}</p>
        <p className="m-0 text-small text-muted-foreground">{t("先写下为什么关注它、打算看多久、什么情况说明你错了。bot 会帮你整理成看法和可检验的假设，你确认后才保存。")}</p>
      </div>}
      <div className="flex flex-wrap gap-2 border-t border-line pt-3">
        <Button type="button" data-testid="dossier-track" variant={current ? "outline" : "default"} onClick={() => draft(trackDraft(who, currentJudgment).text)}>{current ? t("更新看法") : t("记录我的看法")}</Button>
        {currentJudgment && <>
          <Button type="button" data-testid="dossier-counter" variant="outline" onClick={() => draft(counterDraft(who, currentJudgment).text)}>{t("寻找反方证据")}</Button>
          <Button type="button" data-testid="dossier-continue" variant="outline" onClick={() => draft(continueDraft(who, currentJudgment).text)}>{t("继续研究")}</Button>
        </>}
      </div>
      <p className="m-0 text-caption text-muted-foreground">{t("这些按钮只把提示词放进聊天输入框，不会自动发送，也不会改动你的看法。")}</p>
    </Section>

    <ComparePanel dossier={dossier} pair={pair} picked={keys.length} onClear={() => setPicks([])} onDraft={draft} />

    <div className="grid min-w-0 gap-4 lg:grid-cols-[minmax(0,1fr)_320px]">
      <div className="flex min-w-0 flex-col gap-4">
        <Section title={t("看法的历史")} testId="dossier-history-section"><HistoryList versions={history} filings={dossier.filings} picks={keys} onPick={pick} /></Section>
        <Section title={t("固定的回答")} testId="dossier-notes-section"><NoteList notes={dossier.notes} picks={keys} busy={busy} onPick={pick} onUnpin={note => void unpin(note)} /></Section>
      </div>
      <div className="min-w-0"><Section title={t("最近的报告")} testId="dossier-filings-section"><FilingList filings={dossier.filings} /></Section></div>
    </div>
  </>);
}
