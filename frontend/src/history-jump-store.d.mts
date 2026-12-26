import type { Jump } from "./history-jump.mjs";

export type JumpFocus = { turnId: string; conversationId: string; createdAt: string; title: string };
export type JumpSnapshot = { jump: Jump | null; focus: JumpFocus | null; notice: string };
export const historyJumpStore: {
  subscribe: (fn: () => void) => () => void;
  get: () => JumpSnapshot;
  start: (jump: Jump) => void;
  patch: (change: Partial<Jump>) => void;
  land: (focus: JumpFocus) => void;
  end: (notice?: string) => void;
  setNotice: (notice: string) => void;
  clearFocus: () => void;
  clear: () => void;
};
