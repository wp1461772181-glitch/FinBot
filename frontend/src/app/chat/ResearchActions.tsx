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
import { pinResearchNote } from "../../api/research-pin";
import { chatIdentityKeys } from "../../chat-identity.mjs";
import { createDraftInbox, firstTicker, pinTarget, placeDraft, RESEARCH_ACTIONS } from "../../research-draft.mjs";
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
  const [saving, setSaving] = useState(false);
  if (getChatMode() !== "personal" || !m.turn_id || !c.conversationId) return null;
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
        <DropdownMenuItem data-testid="research-save" onSelect={() => setSaving(true)}>{t("保存到公司档案")}</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
    {saving && <SaveToDossier open onOpenChange={setSaving} conversationId={c.conversationId} turnId={m.turn_id}
      initial={firstTicker(bot ? botSymbol(bot, "") : "", workspace?.symbol)} />}
  </>;
}

/** 保存到公司档案: the owner names the company (the one the bot or the page already has is filled in), the server pins the answer; the same answer twice is one note. */
function SaveToDossier({ open, onOpenChange, conversationId, turnId, initial }: { open: boolean; onOpenChange: (open: boolean) => void; conversationId: string; turnId: string; initial: string }) {
  const { t } = useLocale();
  const [code, setCode] = useState(initial), [pending, setPending] = useState(false), [error, setError] = useState(""), [savedSymbol, setSavedSymbol] = useState("");
  const live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  const target = pinTarget({ symbol: code, conversationId, turnId });
  async function save(event: FormEvent) {
    event.preventDefault();
    if (pending) return;
    if (!target) { setError(t("请填写股票代码，例如 AAPL。")); return; }
    setPending(true); setError("");
    try {
      await pinResearchNote(target.symbol, target.body);
      if (live.current) setSavedSymbol(target.symbol);
    } catch (failure) {
      if (live.current) setError(failure instanceof Error && failure.message ? t(failure.message) : t("保存没有成功，请重试。"));
    } finally {
      if (live.current) setPending(false);
    }
  }
  return <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent data-testid="research-save-dialog" closeLabel={t("关闭")} onClick={event => event.stopPropagation()}>
      <DialogHeader>
        <DialogTitle>{t("保存到公司档案")}</DialogTitle>
        <DialogDescription>{t("把这条回答和你的问题放进某家公司的档案，之后在档案页查看。")}</DialogDescription>
      </DialogHeader>
      {savedSymbol ? <>
        <p role="status" data-testid="research-saved" className="text-small text-ink">{t("已保存到")} {savedSymbol} {t("的档案。")}</p>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>{t("关闭")}</Button>
          <Button asChild><Link to={paths.dossier(savedSymbol)} data-testid="research-open-dossier" onClick={() => onOpenChange(false)}>{t("打开档案")}</Link></Button>
        </DialogFooter>
      </> : <form onSubmit={event => void save(event)} className="flex min-w-0 flex-col gap-3">
        <label htmlFor="research-symbol" className="text-small text-ink-2">{t("股票代码")}</label>
        <Input id="research-symbol" data-testid="research-symbol" value={code} maxLength={10} autoComplete="off" autoCapitalize="characters" placeholder={t("例如 AAPL")}
          aria-invalid={error ? true : undefined} aria-describedby={error ? "research-save-error" : undefined} disabled={pending}
          onChange={event => { setCode(event.target.value); setError(""); }} />
        {error && <p id="research-save-error" role="alert" data-testid="research-save-error" className="text-caption text-danger">{error}</p>}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>{t("取消")}</Button>
          <Button type="submit" disabled={pending || !code.trim()} aria-busy={pending} data-testid="research-save-submit">
            {pending && <LoaderCircle aria-hidden="true" className="size-3.5 motion-safe:animate-spin" />}{t("保存")}
          </Button>
        </DialogFooter>
      </form>}
    </DialogContent>
  </Dialog>;
}
