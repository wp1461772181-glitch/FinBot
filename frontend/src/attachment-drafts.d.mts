import type { Attachment } from "./api/attachments";
import type { DraftSlots } from "./draft-slots.mjs";

/** "interrupted": the upload did not finish before the page was left; "expired": the server no longer keeps the file.  Both wait for the reader (see `dismissLost`). */
export type DraftFile = { key: string; name: string; size: number; state: "uploading" | "ready" | "failed" | "interrupted" | "expired"; item?: Attachment; error?: string; reused?: boolean; at?: number };
export type AttachmentDrafts = {
  files(line: string): readonly DraftFile[];
  add(line: string, file: File, options?: { refused?: string; fallback?: string; onFail?: (message: string) => void }): string;
  remove(line: string, key: string): void;
  release(line: string, keys: string[]): void;
  reuse(line: string, items: Attachment[] | undefined): { added: number; skipped: number };
  /** Drop the interrupted and expired files of a line. */
  dismissLost(line: string): void;
  /** Re-check a line before sending; true while it holds interrupted or expired files. */
  settle(line: string): boolean;
  /** Take in what the storage holds now (another tab wrote it, or the login changed). */
  refresh(): void;
  subscribe(listener: () => void): () => void;
};
export const UNBOUND_TTL_MS: number;
export function isLostFile(file: Pick<DraftFile, "state">): boolean;
export function cleanItem(value: unknown): Attachment | null;
export function encodeFiles(list: readonly DraftFile[]): string;
export function restoreFiles(raw: string | null | undefined, options?: { now?: number; max?: number }): DraftFile[];
export function createAttachmentDrafts(options: { upload: (file: File) => Promise<Attachment>; withdraw: (id: string) => unknown; owner?: () => string; max?: number; slots?: DraftSlots; now?: () => number }): AttachmentDrafts;
export function editQuestion(options: { drafts: Pick<AttachmentDrafts, "reuse">; line: string; message: { content?: string; attachments?: Attachment[] }; draft: string; setDraft: (value: string) => void; ask: () => boolean | Promise<boolean> }): Promise<{ done: boolean; added: number; skipped: number }>;
