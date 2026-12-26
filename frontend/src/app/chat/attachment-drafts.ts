// Wires the attachment drafts to the real upload and to the signed-in owner; the composer and the question's edit button share this one store.
// The uploaded files are kept in the browser as references (draft-owner.ts) so a reload brings them back; nothing of the file itself is stored.
import { useSyncExternalStore } from "react";
import { uploadAttachment, withdrawAttachment, ATTACHMENTS_PER_MESSAGE } from "../../api/attachments";
import { createAttachmentDrafts } from "../../attachment-drafts.mjs";
import type { Bot } from "../../api/bots";
import { draftOwner, draftSlots, refreshOnStorage } from "./draft-owner";

export const attachmentDrafts = createAttachmentDrafts({ upload: file => uploadAttachment(file), withdraw: withdrawAttachment, owner: draftOwner, slots: draftSlots, max: ATTACHMENTS_PER_MESSAGE });
refreshOnStorage(attachmentDrafts.refresh);

/** The line a composer's files belong to: its bot (the page with no bot has one line of its own). */
export const fileLine = (bot: Bot | null | undefined): string => bot?.id ?? "local";

export const useLineFiles = (line: string) => useSyncExternalStore(attachmentDrafts.subscribe, () => attachmentDrafts.files(line), () => attachmentDrafts.files(line));
