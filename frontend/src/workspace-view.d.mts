export type WorkspaceKind = "routines" | "portfolio" | "memory";
export type WorkspaceView = { kind: WorkspaceKind; display: "inline" | "panel" };
export type WorkspaceHint = { kind: WorkspaceKind; surface: "inline" | "panel"; ids: string[]; selected?: string; as_of: string };

export const WORKSPACE_KINDS: readonly WorkspaceKind[];
export const WORKSPACE_DISPLAYS: readonly ("inline" | "panel")[];
export const WORKSPACE_HINT_TTL_MS: number;
export const WORKSPACE_HINT_MAX_IDS: number;
export const SHOW_WORKSPACE_EVENT: "finbot:show-workspace";

export function parseWorkspaceView(value: unknown): WorkspaceView | null;
export function withCleanWorkspaceView<T>(message: T): T;
export function panelRequest(view: unknown, context?: { live?: boolean; foreground?: boolean; personal?: boolean }): WorkspaceKind | null;
export function announceWorkspace(host: { dispatchEvent: (event: Event) => boolean; CustomEvent: typeof CustomEvent }, kind: WorkspaceKind, botId: string | null): boolean;
export function sanitizeWorkspaceHint(hint: unknown, now?: number): WorkspaceHint | null;
export function workspaceContextField(hint: unknown, options?: { resume?: unknown; pendingRequestId?: string; now?: number }): { workspace_context?: WorkspaceHint };

export type WorkspaceHints = {
  publish(botId: string | null, conversationId: string | null, hint: WorkspaceHint): () => void;
  get(botId: string | null, conversationId: string | null): WorkspaceHint | undefined;
  clear(): void;
};
export function createWorkspaceHints(options?: { storage?: () => Pick<Storage, "getItem" | "setItem" | "removeItem"> | undefined; now?: () => number }): WorkspaceHints;

export function publishWorkspaceHint(botId: string | null, conversationId: string | null, hint: WorkspaceHint): () => void;
export function getWorkspaceHint(botId: string | null, conversationId: string | null): WorkspaceHint | undefined;
export function clearWorkspaceHints(): void;
export function workspaceHintForSend(
  flags?: { personal?: boolean; interject?: boolean; retry?: boolean; resume?: boolean; card?: boolean; botId?: string | null; conversationId?: string | null },
  read?: (botId: string | null, conversationId: string | null) => WorkspaceHint | undefined,
): WorkspaceHint | undefined;
