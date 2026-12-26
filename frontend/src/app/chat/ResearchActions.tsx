import { useCallback, useContext, useEffect, useRef, useState, useSyncExternalStore, type FormEvent, type RefObject } from "react";
import { Link, useNavigate } from "react-router";
import { ChevronDown, LoaderCircle, Search } from "lucide-react";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { confirm } from "@/components/state/confirm";
import { notify } from "@/components/state/notify";
import { getChatMode } from "../../api/base";
import type { Bot } from "../../api/bots";
import { pinResearchNotes, type PinOutcome } from "../../api/research-pin";
import { chatIdentityKeys } from "../../chat-identity.mjs";
import { collectTargets, createDraftInbox, pinTargets, placeDraft, RESEARCH_ACTIONS, suggestTargets, turnEvidence, unsavedSymbols, type TargetReason, type TargetSuggestion } from "../../research-draft.mjs";
import { useLocale } from "../../i18n";
import { paths } from "../../routes.mjs";
import { botSymbol } from "../../workspace-cards.mjs";
import { WorkspaceContext } from "../workspace";
import { fileLine } from "./attachment-drafts";
import { useChat } from "./ChatSessionProvider";
import { useAddReplyQuote } from "./use-reply-add";
import { messageQuote } from "./use-reply-range";
import type { AgentChatMessage } from "../../api/conversations";

/** Who is signed in, only to tell one login from another (the handoff below never goes to another one). */
function owner(): string {
  try { return window.localStorage.getItem(chatIdentityKeys.mode) !== "personal" ? "" : window.localStorage.getItem(chatIdentityKeys.personal) ?? ""; } catch { return ""; }
}

/** A draft on its way to the default bot's composer (from the dossier page).  In memory only: nothing goes into the address or into storage. */
const inbox = createDraftInbox({ owner });

/**
 * Put a draft into the box of the line that is open, after what the owner has typed (a blank line between).  When it does not fit, the owner chooses:
 * replace the box, or keep what is there and leave the draft out.  Nothing is sent.
 */
function useDraftPlacer(draftBox: RefObject<HTMLTextAreaElement | null>) {
  const { t } = useLocale(), c = useChat();
  const session = useRef(c);
  session.current = c;
  return useCallback(async (prompt: string) => {
    const placed = placeDraft(session.current.draft, prompt);
    if (placed.kind === "long" && !await confirm({ title: t("输入框里的内容太长，放不下这段草稿"), description: t("换成这段草稿，输入框里现有的文字会被替换。选“保留”则不放入草稿。"), confirmLabel: t("替换"), cancelLabel: t("保留") })) return;
    if (placed.kind !== "same") session.current.setDraft(placed.text);
    window.requestAnimationFrame(() => { const box = draftBox.current; if (box) { box.focus({ preventScroll: true }); box.setSelectionRange(box.value.length, box.value.length); } });
  }, [draftBox, t]);
}

/**
 * For the dossier page: `(prompt) => void` puts `prompt` into the default bot's composer and opens that line.  The text stays a draft (nothing is sent),
 * is placed after anything already typed there, and only reaches the login that asked for it.  Says so when there is no default bot to open.
 */
export function useResearchDraft(): (prompt: string) => void {
  const { t } = useLocale(), navigate = useNavigate(), workspace = useContext(WorkspaceContext);
  return useCallback((prompt: string) => {
    if (!workspace?.personal) { notify.error(t("登录个人账号后才能这样用。"), { id: "research:draft" }); return; }
    if (!workspace.bots.defaultBot) { notify.error(workspace.bots.loaded ? t("没有找到默认 bot，请先在 bot 列表里设置一个。") : t("bot 列表还在加载，请稍后再试。"), { id: "research:draft" }); return; }
    if (!inbox.put(prompt)) return;
    navigate(paths.chat());
  }, [navigate, t, workspace]);
}

/** The composer's side of useResearchDraft: once the default bot's line is the open one, a waiting draft goes into its box (the composer calls this). */
export function useResearchLanding(bot: Bot | null | undefined, lineReady: boolean, draftBox: RefObject<HTMLTextAreaElement | null>): void {
  const version = useSyncExternalStore(inbox.subscribe, inbox.version, inbox.version);
  const place = useDraftPlacer(draftBox);
  useEffect(() => {
    if (!bot?.is_default || !lineReady || getChatMode() !== "personal") return;
    const prompt = inbox.take();
    if (prompt) void place(prompt);
  }, [version, bot?.id, bot?.is_default, lineReady]); // eslint-disable-line react-hooks/exhaustive-deps
}

/**
 * 研究: under a finished answer of the owner.  The first four put the answer into the draft as a quote and start an editable question (the owner
 * reads it, changes it and sends it); 保存到公司档案 pins the answer to a company.  Nothing happens without a click, and nothing is sent.
 */
export function ResearchMenu({ m, bot, draftBox }: { m: AgentChatMessage; bot?: Bot | null; draftBox: RefObject<HTMLTextAreaElement | null> }) {
  const { t } = useLocale(), c = useChat(), workspace = useContext(WorkspaceContext);
  const addQuote = useAddReplyQuote(fileLine(bot), draftBox), place = useDraftPlacer(draftBox);
  const [saving, setSaving] = useState<TargetSuggestion[] | null>(null);
  if (getChatMode() !== "personal" || !m.turn_id || !c.conversationId) return null;
  /** Suggestions come from this turn only (its question, its answer, its sources); the page's and the bot's symbol are added as unselected hints. */
  const openSave = () => setSaving(suggestTargets({ ...turnEvidence(c.messages, m), ambient: [bot ? botSymbol(bot, "") : "", workspace?.symbol] }));
  const ask = (prompt: string) => {
    const quote = messageQuote(m, c.conversationId);
    if (quote && addQuote(quote)) void place(t(prompt));
  };
  return <>
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button type="button" data-testid="research-menu" onClick={event => event.stopPropagation()}
          className="inline-flex h-8 items-center gap-1 rounded-sm px-2 text-caption text-muted-foreground outline-none hover:bg-accent hover:text-ink focus-visible:ring-2 focus-visible:ring-ring max-lg:h-11 [&_svg]:size-3.5">
          <Search aria-hidden="true" />{t("研究")}<ChevronDown aria-hidden="true" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="min-w-44" data-testid="research-menu-list" onClick={event => event.stopPropagation()}>
        {RESEARCH_ACTIONS.map(action => <DropdownMenuItem key={action.id} data-testid={`research-${action.id}`} onSelect={() => ask(action.prompt)}>{t(action.label)}</DropdownMenuItem>)}
        <DropdownMenuSeparator />
        <DropdownMenuItem data-testid="research-save" onSelect={openSave}>{t("保存到公司档案")}</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
    {saving && <SaveToDossier open onOpenChange={open => { if (!open) setSaving(null); }} conversationId={c.conversationId} turnId={m.turn_id} suggestions={saving} />}
  </>;
}

const REASON_LABEL: Record<TargetReason, string> = { question: "问题里提到", answer: "回答里提到", source: "来源里有", workspace: "当前页面" };

/**
 * 保存到公司档案: the owner picks the companies (suggested from this answer and its question; only strong evidence is pre-selected, otherwise it is left empty)
 * or types codes, reviews the list, and saves.  One request per company; the same answer twice is one note.  A failed company stays in the list and
 * only the failed ones are retried.
 */
function SaveToDossier({ open, onOpenChange, conversationId, turnId, suggestions }: { open: boolean; onOpenChange: (open: boolean) => void; conversationId: string; turnId: string; suggestions: TargetSuggestion[] }) {
  const { t } = useLocale();
  const [chosen, setChosen] = useState(() => suggestions.filter(item => item.selected).map(item => item.symbol));
  const [code, setCode] = useState(""), [pending, setPending] = useState(false), [error, setError] = useState("");
  const [results, setResults] = useState<Record<string, PinOutcome>>({});
  const live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  const { symbols, invalid, tooMany } = collectTargets(chosen, code);
  const todo = unsavedSymbols(symbols, results);
  const failed = symbols.filter(symbol => results[symbol]?.ok === false).length;
  const allSaved = symbols.length > 0 && todo.length === 0;
  const toggle = (symbol: string) => { setChosen(list => list.includes(symbol) ? list.filter(item => item !== symbol) : [...list, symbol]); setError(""); };
  async function save(event: FormEvent) {
    event.preventDefault();
    if (pending) return;
    if (!symbols.length && !invalid.length) { setError(t("请填写股票代码，例如 AAPL。")); return; }
    if (invalid.length) { setError(`${t("这些不是有效的股票代码：")}${invalid.join("、")}`); return; }
    if (tooMany) { setError(t("一次最多保存 10 家公司。")); return; }
    const targets = pinTargets({ symbols: todo, conversationId, turnId });
    if (!targets.length) { setError(t("请填写股票代码，例如 AAPL。")); return; }
    setPending(true); setError("");
    try {
      const outcomes = await pinResearchNotes(targets);
      if (live.current) setResults(old => ({ ...old, ...Object.fromEntries(outcomes.map(outcome => [outcome.symbol, outcome])) }));
    } finally {
      if (live.current) setPending(false);
    }
  }
  const single = symbols.length === 1 ? symbols[0] : "";
  return <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent data-testid="research-save-dialog" closeLabel={t("关闭")} onClick={event => event.stopPropagation()} className="max-h-[90dvh] overflow-y-auto">
      <DialogHeader>
        <DialogTitle>{t("保存到公司档案")}</DialogTitle>
        <DialogDescription>{t("把这条回答和你的问题放进公司的档案，之后在档案页查看。可以选多家公司。")}</DialogDescription>
      </DialogHeader>
      <form onSubmit={event => void save(event)} className="flex min-w-0 flex-col gap-3">
        {suggestions.length > 0 && <fieldset className="flex min-w-0 flex-col gap-2" disabled={pending} data-testid="research-suggestions">
          <legend className="mb-1 text-small text-ink-2">{t("可能相关的公司")}</legend>
          <div className="flex flex-wrap gap-2">
            {suggestions.map(item => {
              const on = chosen.includes(item.symbol);
              return <button key={item.symbol} type="button" aria-pressed={on} data-testid={`research-chip-${item.symbol}`} onClick={() => toggle(item.symbol)}
                className={`inline-flex min-h-8 items-center gap-1.5 rounded-sm border px-2.5 text-small outline-none focus-visible:ring-2 focus-visible:ring-ring max-lg:min-h-11 ${on ? "border-primary bg-accent text-ink" : "border-border text-ink-2 hover:bg-accent"}`}>
                <span className="font-mono">{item.symbol}</span>
                <span className="text-caption text-muted-foreground">{item.reasons.map(reason => t(REASON_LABEL[reason])).join("、")}</span>
              </button>;
            })}
          </div>
          {!chosen.length && <p className="text-caption text-muted-foreground">{t("没有足够把握，请点选公司或在下面填写代码。")}</p>}
        </fieldset>}
        <label htmlFor="research-symbol" className="text-small text-ink-2">{t("股票代码")}</label>
        <Input id="research-symbol" data-testid="research-symbol" value={code} maxLength={80} autoComplete="off" autoCapitalize="characters" placeholder={t("例如 AAPL，多个用逗号或空格分开")}
          aria-invalid={error ? true : undefined} aria-describedby={error ? "research-save-error" : undefined} disabled={pending}
          onChange={event => { setCode(event.target.value); setError(""); }} />
        <section aria-label={t("将保存到")} data-testid="research-targets" className="flex min-w-0 flex-col gap-1.5">
          <h3 className="text-small text-ink-2">{symbols.length ? `${t("将保存到")}（${symbols.length}）` : t("还没有选择公司")}</h3>
          {symbols.length > 0 && <ul className="flex flex-col gap-1.5">
            {symbols.map(symbol => {
              const result = results[symbol];
              return <li key={symbol} data-testid={`research-target-${symbol}`} className="flex min-w-0 flex-wrap items-center justify-between gap-x-3 gap-y-1 rounded-sm border border-border px-2.5 py-1.5 text-small">
                <span className="font-mono text-ink">{symbol}</span>
                {result?.ok === true && <span role="status" className="flex items-center gap-3 text-caption text-ink-2">{t("已保存")}
                  <Link to={paths.dossier(symbol)} data-testid={single ? "research-open-dossier" : `research-open-dossier-${symbol}`} onClick={() => onOpenChange(false)} className="inline-flex min-h-8 items-center text-primary underline-offset-2 hover:underline max-lg:min-h-11">{t("打开档案")}</Link></span>}
                {result?.ok === false && <span role="alert" data-testid={`research-failed-${symbol}`} className="min-w-0 text-caption text-danger">{t("没有保存")}：{t(result.message)}</span>}
              </li>;
            })}
          </ul>}
        </section>
        {allSaved && <p role="status" data-testid="research-saved" className="text-small text-ink">{t("已保存到")} {symbols.join("、")} {t("的档案。")}</p>}
        {!allSaved && failed > 0 && <p data-testid="research-partial" className="text-caption text-ink-2">{t("有公司没有保存成功。已保存的不会重复保存，点“重试未保存的”只重试失败的。")}</p>}
        {error && <p id="research-save-error" role="alert" data-testid="research-save-error" className="text-caption text-danger">{error}</p>}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>{allSaved ? t("关闭") : t("取消")}</Button>
          {!allSaved && <Button type="submit" disabled={pending || (!symbols.length && !code.trim())} aria-busy={pending} data-testid="research-save-submit">
            {pending && <LoaderCircle aria-hidden="true" className="size-3.5 motion-safe:animate-spin" />}
            {failed > 0 ? t("重试未保存的") : symbols.length > 1 ? `${t("保存")} ${symbols.length}` : t("保存")}
          </Button>}
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>;
}
