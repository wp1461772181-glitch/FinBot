// Who owns the unsent drafts (text, quotes, files) of this browser: the opaque draft id of the signed-in personal login ("" for a guest: nothing is kept).
// The id is not derived from the credential; it is replaced, and the drafts deleted, when the login changes or ends (chat-identity.mjs).
import { ensureDraftOwner } from "../../chat-identity.mjs";
import { createDraftSlots } from "../../draft-slots.mjs";
import { draftWarning } from "../../draft-warning.mjs";

const storage = (): Storage | undefined => { try { return typeof window === "undefined" ? undefined : window.localStorage; } catch { return undefined; } };

export function draftOwner(): string { const s = storage(); return s ? ensureDraftOwner(s) : ""; }

/** Where this browser keeps the quotes and files of the signed-in login. */
export const draftSlots = createDraftSlots({ storage, owner: draftOwner, onWrite: draftWarning.report });

/** Call `refresh` when another tab changes the drafts or the login (the browser's `storage` event). */
export function refreshOnStorage(refresh: () => void): void {
  if (typeof window === "undefined") return;
  window.addEventListener("storage", event => { if (event.key === null || event.key.startsWith("market-evidence-agent:")) refresh(); });
}
