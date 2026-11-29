import { ApiError, agentPath, ownerHeaders } from "./base";

/** A file of a conversation (``app.attachments``): uploaded before the message it goes with, then bound to that message's turn. */
export type Attachment = { id: string; handle: string; filename: string; kind: string; kind_label: string; media_type: string; size: number; chars: number;
  origin: string; turn_id?: string | null; pages?: number; sheets?: string[]; note?: string; image?: { width: number; height: number } };

/** What the composer accepts (the server judges each file by its content, not this list). */
export const ATTACHMENT_ACCEPT = ".txt,.md,.markdown,.csv,.pdf,.docx,.xlsx,.png,.jpg,.jpeg,.webp,.gif,text/plain,text/markdown,text/csv,application/pdf,image/png,image/jpeg,image/webp,image/gif";
export const ATTACHMENT_MAX_BYTES = 10_000_000;
export const ATTACHMENTS_PER_MESSAGE = 5;

function refusal(payload: unknown, status: number, fallback: string): ApiError {
  const detail = (payload as { detail?: unknown } | null)?.detail;
  const message = detail && typeof detail === "object" && typeof (detail as { message?: unknown }).message === "string" ? (detail as { message: string }).message : fallback;
  return new ApiError(message, status);
}

export async function uploadAttachment(file: File, signal?: AbortSignal): Promise<Attachment> {
  const form = new FormData();
  form.append("file", file, file.name);
  const response = await fetch(agentPath("attachments"), { method: "POST", body: form, signal, cache: "no-store", headers: ownerHeaders() });
  const payload: unknown = await response.json().catch(() => null);
  if (!response.ok) throw refusal(payload, response.status, response.status === 403 ? "登录个人聊天后才能发文件。" : "上传失败，请重试。");
  return payload as Attachment;
}

export async function withdrawAttachment(id: string): Promise<void> {
  await fetch(agentPath(`attachments/${encodeURIComponent(id)}`), { method: "DELETE", cache: "no-store", headers: ownerHeaders() }).catch(() => undefined);
}

/** Save a file: fetched with his credential (the link alone opens nothing), then handed to the browser as a download. */
export async function downloadAttachment(item: Pick<Attachment, "id" | "filename">): Promise<void> {
  const response = await fetch(agentPath(`attachments/${encodeURIComponent(item.id)}`), { cache: "no-store", headers: ownerHeaders() });
  if (!response.ok) throw new ApiError(response.status === 404 ? "这个文件已经不在了。" : "下载失败，请重试。", response.status);
  const url = URL.createObjectURL(await response.blob());
  const link = Object.assign(document.createElement("a"), { href: url, download: item.filename });
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 30_000);
}

export function sizeText(bytes: number): string {
  return bytes >= 1_000_000 ? `${(bytes / 1_000_000).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1000))} KB`;
}
