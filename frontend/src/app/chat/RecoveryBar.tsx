import { useState } from "react";
import { LoaderCircle } from "lucide-react";
import { getModelCatalog } from "../../api/bots";
import { NO_TURN_TEXT, canEditQuestion, failedTurnId, recoveryHint, recoveryModels } from "../../chat-recovery.mjs";
import { useLocale } from "../../i18n";
import { useChat } from "./ChatSessionProvider";
import type { LiveMessage } from "./live-message";

const action = "inline-flex h-8 items-center gap-1.5 rounded-sm border border-line-strong bg-background px-3 text-small font-medium text-ink outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60";

/** Under the error of the newest failed turn (owner only): 换模型继续 on another catalog model, or, when the turn never got an id, what to do instead. */
export function RecoveryBar({ m, last }: { m: LiveMessage; last: boolean }) {
  const { t } = useLocale(), c = useChat();
  const [models, setModels] = useState<{ name: string; label: string }[] | null>(null);
  const [model, setModel] = useState(""), [loading, setLoading] = useState(false), [busy, setBusy] = useState(false), [note, setNote] = useState("");
  if (!last || c.archiveView || c.state === "sending" || !c.verified) return null;
  const turnId = failedTurnId([m]), hint = recoveryHint(m.failure?.code, m.failure?.network);
  const question = [...c.messages].reverse().find((x) => x.role === "user")?.content ?? "";
  async function open() {
    setLoading(true); setNote("");
    try {
      const list = recoveryModels(await getModelCatalog());
      setModels(list); setModel(list[0]?.name ?? "");
      if (!list.length) setNote(t("没有可用的模型：先在设置里添加模型并填好 key。"));
    } catch { setNote(t("模型目录暂时无法读取。")); } finally { setLoading(false); }
  }
  return <div data-testid="turn-recovery" className="flex w-full flex-wrap items-center gap-2">
    <p className="w-full text-caption text-muted-foreground">
      {turnId ? t(hint.text) : t(NO_TURN_TEXT)}{turnId && hint.detail && <span data-testid="turn-recovery-code">{` (${hint.detail})`}</span>}
    </p>
    {turnId && !models && <button type="button" className={action} disabled={loading} aria-busy={loading} onClick={() => void open()}>
      {loading && <LoaderCircle aria-hidden="true" className="size-3.5 motion-safe:animate-spin" />}{t("换模型继续")}
    </button>}
    {turnId && models && models.length > 0 && <>
      <select aria-label={t("选择模型")} value={model} onChange={(event) => setModel(event.target.value)} className={`${action} max-w-56`}>
        {models.map((item) => <option key={item.name} value={item.name}>{item.label}</option>)}
      </select>
      <button type="button" className={action} disabled={busy || !model} aria-busy={busy} onClick={() => { setBusy(true); void c.recover(turnId, model).finally(() => setBusy(false)); }}>
        {busy && <LoaderCircle aria-hidden="true" className="size-3.5 motion-safe:animate-spin" />}{t("用这个模型继续")}
      </button>
    </>}
    {!turnId && question && canEditQuestion(c.draft) && <button type="button" className={action} onClick={() => c.setDraft(question)}>{t("放回输入框修改")}</button>}
    {note && <p role="status" className="w-full text-caption text-muted-foreground">{note}</p>}
  </div>;
}
