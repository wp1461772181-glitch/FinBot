// Wires the attachment drafts to the real upload and to the signed-in owner; the composer and the question's edit button share this one store.
import { useSyncExternalStore } from "react";
import { uploadAttachment, withdrawAttachment, ATTACHMENTS_PER_MESSAGE } from "../../api/attachments";
import { chatIdentityKeys } from "../../chat-identity.mjs";
import { createAttachmentDrafts } from "../../attachment-drafts.mjs";
import type { Bot } from "../../api/bots";

/** Who is signed in, only to tell one login from another (kept in memory, never written anywhere). */
function owner(): string {
  try { return typeof window === "undefined" || window.localStorage.getItem(chatIdentityKeys.mode) !== "personal" ? "" : window.localStorage.getItem(chatIdentityKeys.personal) ?? ""; } catch { return ""; }
}

export const attachmentDrafts = createAttachmentDrafts({ upload: file => uploadAttachment(file), withdraw: withdrawAttachment, owner, max: ATTACHMENTS_PER_MESSAGE });

/** The line a composer's files belong to: its bot (the page with no bot has one line of its own). */
export const fileLine = (bot: Bot | null | undefined): string => bot?.id ?? "local";

export const useLineFiles = (line: string) => useSyncExternalStore(attachmentDrafts.subscribe, () => attachmentDrafts.files(line), () => attachmentDrafts.files(line));
