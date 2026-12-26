export type DraftWarning = { report(slot: string, ok: boolean): void; active(): boolean; subscribe(fn: () => void): () => void };
export function createDraftWarning(): DraftWarning;
export const draftWarning: DraftWarning;
