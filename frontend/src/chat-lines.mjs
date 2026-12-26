import { AgentChatLifecycle } from "./agentChatLifecycle.js";
import { awaitsUser } from "./chat-clarification.mjs";
import { chatIdentityKeys, currentChatMode, draftOwnerId, ensureDraftOwner } from "./chat-identity.mjs";
import { draftWarning } from "./draft-warning.mjs";

const DRAFT_KEY = line => `market-evidence-agent:draft:${line}:v1`;
const defaultStorage = () => { try { return globalThis.localStorage; } catch { return undefined; } };
// A personal login's text is kept under its opaque draft id (deleted when the login ends); a guest keeps the plain key.  null: personal, but no id yet / refused.
const textKey = (line, storage, create) => {
  if (typeof storage.getItem !== "function" || currentChatMode(storage) !== "personal") return DRAFT_KEY(line);
  const owner = create ? ensureDraftOwner(storage) : draftOwnerId(storage);
  return owner ? `${chatIdentityKeys.draftRoot}${owner}:text:${line}` : null;
};

/** One chat line per bot ("bot:<id>"), per opened conversation ("conv:<id>") or the legacy single line ("local"). */
export function lineKey(bot, conversationId) {
  if (bot?.id) return `bot:${bot.id}`;
  if (conversationId) return `conv:${conversationId}`;
  return "local";
}

export function loadDraft(line, storage = defaultStorage()) {
  try { const key = storage && textKey(line, storage, false); return key ? storage.getItem(key) ?? "" : ""; } catch { return ""; }
}

// A personal login's write that the storage refuses is reported to `report` (the composer then warns); a guest's never is.
export function saveDraft(line, text, storage = defaultStorage(), report = draftWarning.report) {
  const slot = `text:${line}`;
  let personal = false;
  try {
    personal = Boolean(storage) && typeof storage.getItem === "function" && currentChatMode(storage) === "personal";
    const key = storage && textKey(line, storage, Boolean(text));
    if (key) { if (text) storage.setItem(key, text); else storage.removeItem(key); }
    if (personal && (key || !text)) report(slot, true);
    else if (personal) report(slot, false);   // text with no place to keep it: the storage refused the login's draft id
  } catch { if (personal) report(slot, false); /* a full or blocked storage must not break typing */ }
}

const blank = () => ({ messages: [], state: "idle", status: "", conversationId: null, historyHasMore: false, historyBefore: null, restoring: false, draft: "", loaded: false, unseen: false, background: null, lifecycle: new AgentChatLifecycle() });

/** Per-line state. Switching the viewed line never aborts another line's request; only that line's own lifecycle does. */
export function createLineStore() {
  const lines = new Map();
  let active = null;
  const get = line => { let s = lines.get(line); if (!s) { s = blank(); lines.set(line, s); } return s; };
  return {
    get,
    update(line, patch) {
      const s = get(line), wasSending = s.state === "sending";
      Object.assign(s, patch);
      if (wasSending && s.state !== "sending" && s.state !== "restoring" && line !== active) s.unseen = true;
      return s;
    },
    setActive(line) { active = line; if (line) get(line).unseen = false; },
    active: () => active,
    all: () => [...lines],
    running: () => [...lines].filter(([, s]) => s.state === "sending").map(([k]) => k),
    unseen: () => [...lines].filter(([, s]) => s.unseen).map(([k]) => k),
    // Lines whose last message hands the turn to the user (an unanswered confirmation card or a waiting status) and that are not mid-answer.
    waiting: () => [...lines].filter(([, s]) => s.state !== "sending" && awaitsUser(s.messages[s.messages.length - 1])).map(([k]) => k),
    markSeen(line) { get(line).unseen = false; },
  };
}
