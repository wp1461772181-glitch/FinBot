import type { Attachment } from "./api/attachments";

export type DraftFile = { key: string; name: string; size: number; state: "uploading" | "ready" | "failed"; item?: Attachment; error?: string; reused?: boolean };
export type AttachmentDrafts = {
  files(line: string): readonly DraftFile[];
  add(line: string, file: File, options?: { refused?: string; fallback?: string; onFail?: (message: string) => void }): string;
  remove(line: string, key: string): void;
  release(line: string, keys: string[]): void;
  reuse(line: string, items: Attachment[] | undefined): { added: number; skipped: number };
  subscribe(listener: () => void): () => void;
};
export function createAttachmentDrafts(options: { upload: (file: File) => Promise<Attachment>; withdraw: (id: string) => unknown; owner?: () => string; max?: number }): AttachmentDrafts;
export function editQuestion(options: { drafts: AttachmentDrafts; line: string; message: { content?: string; attachments?: Attachment[] }; draft: string; setDraft: (value: string) => void; ask: () => boolean | Promise<boolean> }): Promise<{ done: boolean; added: number; skipped: number }>;
