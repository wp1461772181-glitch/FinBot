// 兼容性测试 of the model dialog: an explicit button, never run on opening.  Its state (the chosen tier, the picture switch, the running call,
// the last answer) is held by the dialog through `useCompatibility`, outside the two shells, so crossing the 1024 breakpoint keeps it.
// Memory only: nothing is stored in the browser or sent anywhere but the one request.
import { useCallback, useEffect, useRef, useState } from "react";
import { Ban, CircleCheck, CircleX, LoaderCircle, Minus, TriangleAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Field, FieldDescription, FieldLabel } from "@/components/ui/field";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { ErrorBar } from "@/components/state/ErrorBar";
import { testCatalogCompatibility, type CatalogProbe, type CompatibilityResult } from "../../../api/catalog-admin";
import { message } from "../../../bot-message";
import { useLocale } from "../../../i18n";
import { EFFORT_LEVELS, effortLabel } from "../../../model-effort.mjs";
import { BASIC_NOTE, CANCEL_LABEL, COST_NOTE, FAILED_FALLBACK, IMAGE_LABEL, RUNNING_LABEL, RUNNING_NOTE, RUN_LABEL, TIER_LABEL, TIER_NONE, TITLE,
  compatibilityBody, fill, stageViews, startProblem, summaryOf, type StageView } from "./compatibility-copy.mjs";

const NO_TIER = "__none";

export type Compatibility = ReturnType<typeof useCompatibility>;

export function useCompatibility() {
  const { t } = useLocale();
  const [tier, setTier] = useState<string>(""), [image, setImage] = useState(false);
  const [running, setRunning] = useState(false), [result, setResult] = useState<CompatibilityResult | null>(null), [error, setError] = useState("");
  const controller = useRef<AbortController | null>(null);

  const cancel = useCallback(() => { controller.current?.abort(); controller.current = null; setRunning(false); }, []);
  /** The entry's service, endpoint, model or key changed: what was tested is no longer what is on the screen. */
  const reset = useCallback(() => { cancel(); setResult(null); setError(""); }, [cancel]);
  useEffect(() => () => controller.current?.abort(), []);

  const run = useCallback(async (probe: CatalogProbe | null) => {
    const body = compatibilityBody(probe, tier, image);
    if (!body || controller.current) return;
    const mine = new AbortController(); controller.current = mine;
    setRunning(true); setResult(null); setError("");
    try {
      const answer = await testCatalogCompatibility(body, mine.signal);
      if (!mine.signal.aborted) setResult(answer);
    } catch (err) {
      if (!mine.signal.aborted) setError(message(err, t(FAILED_FALLBACK)));
    } finally {
      if (controller.current === mine) { controller.current = null; setRunning(false); }
    }
  }, [tier, image, t]);

  return { tier, setTier: (value: string) => { setTier(value); reset(); }, image, setImage: (value: boolean) => { setImage(value); reset(); }, running, result, error, run, cancel, reset };
}

function StatusIcon({ status }: { status: string }) {
  const common = { "aria-hidden": true, className: "mt-0.5 size-4 shrink-0" } as const;
  if (status === "ok") return <CircleCheck {...common} className={`${common.className} text-success`} />;
  if (status === "failed") return <CircleX {...common} className={`${common.className} text-danger`} />;
  if (status === "buffered") return <TriangleAlert {...common} className={`${common.className} text-muted-foreground`} />;
  if (status === "unsupported") return <Ban {...common} className={`${common.className} text-muted-foreground`} />;
  return <Minus {...common} className={`${common.className} text-muted-foreground`} />;
}

function StageRow({ view }: { view: StageView }) {
  const { t } = useLocale();
  const detail = view.detail && fill(t(view.detail.text), Object.fromEntries(Object.entries(view.detail.vars).map(([key, value]) => [key, view.detail?.translate?.includes(key) ? t(String(value)) : value])));
  return <li data-testid={`compat-${view.id}`} data-status={view.status} className="flex items-start gap-2 text-small">
    <StatusIcon status={view.status} />
    <div className="min-w-0"><span className="font-medium text-ink">{t(view.label)}</span><span className="text-muted-foreground">{" · "}{t(view.statusLabel)}</span>
      {detail && <p data-testid={`compat-${view.id}-detail`} className="m-0 text-muted-foreground">{detail}</p>}</div>
  </li>;
}

type Props = { compat: Compatibility; probe: CatalogProbe | null; model: string; disabled: boolean };

export function CompatibilityPanel({ compat, probe, model, disabled }: Props) {
  const { t } = useLocale();
  const problem = startProblem(probe, model);
  const views = stageViews(compat.result);
  return <section data-testid="model-compat" aria-labelledby="model-compat-title" className="flex flex-col gap-3 rounded-lg border border-line p-3">
    <h3 id="model-compat-title" className="m-0 text-small font-medium text-ink">{t(TITLE)}</h3>
    <p data-testid="model-compat-basic-note" className="m-0 text-small text-muted-foreground">{t(BASIC_NOTE)}</p>
    <p data-testid="model-compat-cost" className="m-0 text-small text-muted-foreground">{t(COST_NOTE)}</p>
    <Field><FieldLabel htmlFor="model-compat-tier">{t(TIER_LABEL)}</FieldLabel>
      <Select value={compat.tier || NO_TIER} disabled={compat.running} onValueChange={(value) => compat.setTier(value === NO_TIER ? "" : value)}>
        <SelectTrigger id="model-compat-tier" data-testid="model-compat-tier" className="w-full max-lg:h-11"><SelectValue /></SelectTrigger>
        <SelectContent><SelectItem value={NO_TIER}>{t(TIER_NONE)}</SelectItem>{EFFORT_LEVELS.map((level) => <SelectItem key={level} value={level}>{t(effortLabel(level))}</SelectItem>)}</SelectContent>
      </Select></Field>
    <div className="flex items-center gap-3"><Switch id="model-compat-image" data-testid="model-compat-image" disabled={compat.running} checked={compat.image} onCheckedChange={compat.setImage} />
      <label htmlFor="model-compat-image" className="text-small text-ink">{t(IMAGE_LABEL)}</label></div>
    <div className="flex flex-wrap items-center gap-2">
      <Button type="button" variant="outline" data-testid="model-compat-run" className="max-lg:h-11" disabled={disabled || compat.running || Boolean(problem)} onClick={() => void compat.run(probe)}>
        {compat.running ? <><LoaderCircle aria-hidden="true" className="animate-spin" />{t(RUNNING_LABEL)}</> : t(RUN_LABEL)}</Button>
      {compat.running && <Button type="button" variant="ghost" data-testid="model-compat-cancel" className="max-lg:h-11" onClick={compat.cancel}>{t(CANCEL_LABEL)}</Button>}
      {problem && !compat.running && <FieldDescription data-testid="model-compat-problem">{t(problem)}</FieldDescription>}
    </div>
    {compat.running && <p role="status" data-testid="model-compat-running" className="m-0 text-small text-muted-foreground">{t(RUNNING_NOTE)}</p>}
    {compat.error && <ErrorBar message={compat.error} />}
    {compat.result && <div role="status" data-testid="model-compat-result" data-ok={compat.result.ok ? "true" : "false"} className="flex flex-col gap-2">
      <p className="m-0 text-small font-medium text-ink">{t(summaryOf(compat.result))}</p>
      <ul className="m-0 flex list-none flex-col gap-2 p-0">{views.map((view) => <StageRow key={view.id} view={view} />)}</ul>
    </div>}
  </section>;
}
