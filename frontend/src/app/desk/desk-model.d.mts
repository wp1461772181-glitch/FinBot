import type { WorkspaceHint, WorkspaceKind } from "../../workspace-view.mjs";

export type DeskView = "overview" | WorkspaceKind;
export type DeskScope = { botId: string | null; conversationId: string | null };
export type DeskTarget = { surface: "inline"; viewId: string; kind: WorkspaceKind } | { surface: "panel"; kind: WorkspaceKind };
export type DeskState = {
  scope: DeskScope | null;
  active: DeskTarget | null;
  selection: string | null;
  /** The panel's context was brought back to the conversation (带回对话) and outlives the closed phone drawer. */
  carry: boolean;
  dismissed: string[];
  seen: string[];
  lost: string | null;
};
export type PanelSignal = "closed" | "away" | WorkspaceKind;
export type DeskAction = { scope: DeskScope } & (
  | { type: "inline-seen"; viewId: string; kind: WorkspaceKind; latest: boolean }
  | { type: "inline-gone"; viewId: string }
  | { type: "activate"; target: DeskTarget; selection?: string | null }
  | { type: "expand"; kind: WorkspaceKind; from: DeskTarget }
  | { type: "panel"; signal: PanelSignal }
  | { type: "carry" }
  | { type: "dismiss" }
);

export const DESK_KINDS: WorkspaceKind[];
export const DESK_VIEWS: DeskView[];
export const EMPTY_DESK: DeskState;
export function initialDesk(): DeskState;
export function isDeskKind(value: unknown): value is WorkspaceKind;
export function isDeskView(value: unknown): value is DeskView;
export function sameScope(prev: DeskScope | null, next: DeskScope | null): boolean;
export function activeKey(active: DeskTarget | null): string | null;
export function deskReducer(state: DeskState, action: DeskAction): DeskState;
export function panelSignal(input: { open: boolean; tab: string; view: DeskView; hasWorkspace: boolean; owner: boolean }): PanelSignal;
export function liveEventKind(detail: unknown, input: { botId: string | null; owner: boolean; hasWorkspace: boolean; live?: boolean }): WorkspaceKind | null;
export function ownsLastAnswer(messages: ReadonlyArray<{ role?: string; id?: string; turn_id?: string; answer_key?: string; client_key?: string }> | null | undefined, viewId: string): boolean;
export function isLatest(el: { compareDocumentPosition(other: never): number }, others: unknown[]): boolean;
export function acceptHint(input: { active: DeskTarget | null; carry: boolean; panelMounted: boolean }, owner: string | null, hint: WorkspaceHint | null | undefined): "set" | "clear" | "ignore";
export function hintKey(hint: WorkspaceHint | null | undefined): string;
export function formatAsOf(asOf: unknown): string;
export function chipInfo(input: { active: DeskTarget | null; hint: WorkspaceHint | null; selection: string | null; carry: boolean }): { kind: WorkspaceKind; number: number | null; asOf: string; live: boolean } | null;
