import { Brain, Briefcase, ListChecks } from "lucide-react";
import type { WorkspaceKind } from "../../workspace-view.mjs";
import { usePanel } from "../chat/panel-context";
import { useDeskOptional } from "./Desk";
import { useLocale } from "../../i18n";

const ICON = { routines: ListChecks, portfolio: Briefcase, memory: Brain } as const;

/**
 * An answer that asked for the workspace panel leaves only this quiet button in the thread.  It holds no data (so nothing can go stale
 * in history) and opens the panel only when the reader clicks it.
 */
export function DeskReopen({ kind }: { kind: WorkspaceKind }) {
  const panel = usePanel(), desk = useDeskOptional();
  const { t } = useLocale();
  const label = kind === "portfolio" ? t("持仓 · 在工作区查看") : kind === "routines" ? t("任务 · 在工作区查看") : t("记忆 · 在工作区查看");
  const Icon = ICON[kind];
  if (!desk?.owner || !desk.hasWorkspace) return null;
  return <button type="button" data-testid="desk-reopen" data-kind={kind} onClick={(event) => { event.stopPropagation(); desk.setView(kind); desk.activate({ surface: "panel", kind }); panel.chooseTab("workspace"); panel.setOpen(true); }}
    className="inline-flex h-7 w-fit items-center gap-1.5 rounded-full border border-line bg-surface px-2.5 text-caption text-muted-foreground outline-none hover:bg-accent hover:text-ink-2 focus-visible:ring-2 focus-visible:ring-ring max-lg:h-11 max-lg:px-3.5">
    <Icon aria-hidden="true" className="size-3.5" />{label}
  </button>;
}
