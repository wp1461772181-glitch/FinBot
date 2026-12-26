export type DraftSlots = { get(name: string): string | null; set(name: string, raw: string): boolean };
export function createDraftSlots(options: { storage?: () => Pick<Storage, "getItem" | "setItem" | "removeItem"> | undefined; owner: () => string; onWrite?: (name: string, ok: boolean) => void }): DraftSlots;
export function parseJson(raw: string | null | undefined): unknown;