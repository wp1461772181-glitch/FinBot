import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, RefreshCw, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ApiError } from "../../api/base";
import { botJson, getModelCatalog } from "../../api/bots";
import type { Bot, CatalogModel } from "../../api/bots";
import { useLocale } from "../../i18n";
import type { Member } from "./client";
import { DEFAULT_MODEL_VALUE, modelFromValue, modelNote, modelOptions, modelValue, readSuggestion, suggestBody, suggestKey, suggestMissing } from "./team-lineup.mjs";

type Notice = { kind: "ok" | "info" | "error"; text: string };

const isAbort = (error: unknown) => error instanceof DOMException ? error.name === "AbortError" : (error as { name?: string } | null)?.name === "AbortError";

/**
 * 阵容 block of the create/edit team form: the group's own model (one choice for the whole group, never written to the assistants) and, on request,
 * the host's suggested lineup.  The suggestion is only handed to `onSuggest` for the form to preview; nothing is created here, and nothing is asked
 * unless the owner presses the button (it costs one model request).  A reply to a question the owner has since changed is dropped.
 */
export function TeamLineup({ bots, hostId, topic, model, onModel, onSuggest, canSuggest }: {
  bots: Bot[]; hostId: string; topic: string; model: string | null; onModel: (name: string | null) => void;
  onSuggest: (name: string, members: Member[]) => void; canSuggest: boolean;
}) {
  const { t } = useLocale();
  const [catalog, setCatalog] = useState<{ status: "loading" | "ready" | "error"; models: CatalogModel[] }>({ status: "loading", models: [] });
  const [reload, setReload] = useState(0);
  const [asking, setAsking] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  const flight = useRef<AbortController | null>(null);
  const botsRef = useRef(bots);
  botsRef.current = bots;
  const key = suggestKey(hostId, topic, model);
  const keyRef = useRef(key);
  keyRef.current = key;

  // The model list: the server's own catalog, read again on demand.
  useEffect(() => {
    const controller = new AbortController();
    setCatalog(prev => ({ status: "loading", models: prev.models }));
    getModelCatalog(controller.signal).then(
      value => { if (!controller.signal.aborted) setCatalog({ status: "ready", models: value.models }); },
      error => { if (!controller.signal.aborted && !isAbort(error)) setCatalog(prev => ({ status: "error", models: prev.models })); },
    );
    return () => controller.abort();
  }, [reload]);

  // A question the owner changed while it was in flight is withdrawn, so its answer can never land on a different topic, host or model.
  useEffect(() => {
    if (!flight.current) return;
    flight.current.abort();
    flight.current = null;
    setAsking(false);
    setNotice({ kind: "info", text: t("主持人、主题或模型已改动，已放弃上一次推荐，需要的话请重新点击。") });
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => { flight.current?.abort(); flight.current = null; }, []);

  const suggest = useCallback(async () => {
    if (flight.current || suggestMissing(hostId, topic).length) return;
    const controller = new AbortController();
    flight.current = controller;
    const asked = suggestKey(hostId, topic, model);
    setAsking(true);
    setNotice(null);
    try {
      const raw = await botJson<unknown>("team-suggestion", { method: "POST", body: suggestBody(hostId, topic, model), signal: controller.signal }, "暂时无法推荐阵容，请稍后重试。");
      if (controller.signal.aborted || keyRef.current !== asked) return;
      const lineup = readSuggestion(raw, botsRef.current, hostId);
      if (!lineup) { setNotice({ kind: "error", text: t("主持人给出的阵容无法使用，请重试，或自己挑选成员。") }); return; }
      onSuggest(lineup.name, lineup.members);
      setNotice({ kind: "ok", text: t("已填入推荐阵容，请检查后再保存。") });
    } catch (error) {
      if (controller.signal.aborted || isAbort(error)) return;
      setNotice({ kind: "error", text: error instanceof ApiError && error.message ? error.message : t("暂时无法推荐阵容，请稍后重试。") });
    } finally {
      if (flight.current === controller) { flight.current = null; setAsking(false); }
    }
  }, [hostId, topic, model, onSuggest, t]);

  // Until the catalog has been read, a chosen model is not yet "gone".
  const options = modelOptions(catalog.models, model).map(option => catalog.status === "ready" ? option : { ...option, missing: false });
  const note = modelNote(bots, model);
  const missing = suggestMissing(hostId, topic);
  const hint = !missing.length ? "" : missing.length === 2 ? t("先选好主持人并填写主题，才能让主持人推荐阵容。") : missing[0] === "host" ? t("先选好主持人，才能让主持人推荐阵容。") : t("先填写主题，才能让主持人推荐阵容。");

  return <section data-testid="team-lineup" className="grid gap-3 rounded-lg border border-border bg-card p-3 text-card-foreground">
    <div className="grid gap-1.5">
      <Label htmlFor="team-lineup-model" className="text-small font-medium">{t("群组模型")}</Label>
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
        <Select value={modelValue(model)} onValueChange={value => onModel(modelFromValue(value))}>
          <SelectTrigger id="team-lineup-model" data-testid="team-model-select" className="w-full sm:max-w-72" aria-describedby="team-lineup-model-note">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={DEFAULT_MODEL_VALUE} data-testid="team-model-default">{t("沿用各助手模型")}</SelectItem>
            {options.map(option => <SelectItem key={option.value} value={option.value} disabled={option.disabled} data-testid="team-model-option" data-model={option.value}>
              {option.label}{option.keyMissing ? ` ${t("（缺少密钥）")}` : ""}{option.missing ? ` ${t("（目录中已没有）")}` : ""}
            </SelectItem>)}
          </SelectContent>
        </Select>
        {catalog.status === "loading" && <span role="status" data-testid="team-model-loading" className="inline-flex items-center gap-1.5 text-caption text-muted-foreground"><Loader2 aria-hidden="true" className="size-3.5 animate-spin" />{t("正在读取模型列表…")}</span>}
        {catalog.status === "error" && <span role="alert" data-testid="team-model-error" className="inline-flex flex-wrap items-center gap-1.5 text-caption text-danger">
          {t("模型列表暂时无法读取。")}
          <Button type="button" variant="ghost" size="sm" data-testid="team-model-retry" onClick={() => setReload(n => n + 1)}><RefreshCw aria-hidden="true" />{t("重试")}</Button>
        </span>}
      </div>
      <p id="team-lineup-model-note" data-testid="team-model-note" data-note={note} className="m-0 text-caption text-muted-foreground">
        {note === "override" ? t("本群组的每位成员都会用这个模型，按它的价格计费；只对本群组生效，不会改动助手自己的模型设置。")
          : note === "many" ? t("这些助手各自用了多种不同的模型，群组每轮每位成员都会调用，可能分别计费。需要时可在此统一选一个，只对本群组生效。")
          : t("不选时，每位成员沿用自己的模型；选了只对本群组生效。")}
      </p>
    </div>
    {canSuggest && <div className="grid gap-1.5 border-t border-border pt-3">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
        <Button type="button" variant="secondary" data-testid="team-suggest" className="w-full sm:w-auto" disabled={asking || missing.length > 0} aria-busy={asking} onClick={() => void suggest()}>
          {asking ? <Loader2 aria-hidden="true" className="animate-spin" /> : <Sparkles aria-hidden="true" />}{asking ? t("主持人正在推荐…") : t("让主持人推荐阵容")}
        </Button>
        <span className="text-caption text-muted-foreground">{t("会用掉 1 次模型请求，只填入表单供你检查，不会直接创建群组。")}</span>
      </div>
      {hint && <p data-testid="team-suggest-hint" className="m-0 text-caption text-muted-foreground">{hint}</p>}
      {notice && <p role={notice.kind === "error" ? "alert" : "status"} data-testid="team-suggest-notice" data-kind={notice.kind} className={notice.kind === "error" ? "m-0 text-caption text-danger" : "m-0 text-caption text-muted-foreground"}>{notice.text}</p>}
    </div>}
  </section>;
}
