import { useSyncExternalStore } from "react";
import { draftWarning } from "../../draft-warning.mjs";

/** True while the browser has refused to store some draft of the signed-in login (text, quotes or file references). */
export const useDraftWarning = (): boolean => useSyncExternalStore(draftWarning.subscribe, draftWarning.active, () => false);
