import { newId } from "./new-id.mjs";

export const chatIdentityKeys = Object.freeze({
  mode: "market-evidence-agent:chat-mode:v1",
  guest: "market-evidence-agent:chat-session:v1",
  personal: "market-evidence-agent:personal-chat-session:v1",
  legacySession: "market-evidence-agent:chat-session:v1",
  conversation: "market-evidence-agent:chat-conversation:v1",
  guestConversation: "market-evidence-agent:chat-conversation:guest:v1",
  personalConversation: "market-evidence-agent:chat-conversation:personal:v1",
  conversationCreatedAt: "market-evidence-agent:chat-conversation-created:v1",
  guestCreatedAt: "market-evidence-agent:chat-conversation-created:guest:v1",
  personalCreatedAt: "market-evidence-agent:chat-conversation-created:personal:v1",
  // Unsent composer drafts (text, quotes, files) of a personal login live under `draftRoot` + an opaque id (`draftOwner`), never under the credential.
  // The id is rotated, and every draft under the root is deleted, whenever the login changes or ends.
  draftOwner: "market-evidence-agent:draft-owner:v1",
  draftRoot: "market-evidence-agent:drafts:",
});

/** The opaque id of the signed-in personal login's drafts ("" for a guest, or before the first draft of a login: read only). */
export function draftOwnerId(storage) {
  try { return currentChatMode(storage) === "personal" ? storage.getItem(chatIdentityKeys.draftOwner) ?? "" : ""; } catch { return ""; }
}
/** The same id, made on first use.  "" for a guest, or when the storage refuses the id (nothing is then kept). */
export function ensureDraftOwner(storage, randomId = newId) {
  try {
    if (currentChatMode(storage) !== "personal") return "";
    let id = storage.getItem(chatIdentityKeys.draftOwner);
    if (!id) { id = randomId(); storage.setItem(chatIdentityKeys.draftOwner, id); }
    return id;
  } catch { return ""; }
}
/** Delete every stored composer draft and forget the id (the files themselves stay on the server).  The next login gets a new id. */
export function purgeDrafts(storage) {
  try {
    const doomed = [];
    if (typeof storage.key === "function") for (let i = 0; i < storage.length; i += 1) { const key = storage.key(i); if (key?.startsWith(chatIdentityKeys.draftRoot)) doomed.push(key); }
    doomed.forEach(key => storage.removeItem(key));
    storage.removeItem(chatIdentityKeys.draftOwner);
  } catch { /* a blocked storage keeps nothing to purge */ }
}

export function currentChatMode(localStorage) {
  return localStorage.getItem(chatIdentityKeys.mode) === "personal" && localStorage.getItem(chatIdentityKeys.personal) ? "personal" : "guest";
}

export function changeChatMode(localStorage, sessionStorage, mode, credential) {
  const previous = currentChatMode(localStorage);
  // Another login, or none: the drafts of the one before go (the same login signing in again keeps its own).
  if (!(mode === "personal" && credential && credential === localStorage.getItem(chatIdentityKeys.personal))) purgeDrafts(localStorage);
  if (previous === "guest" && !localStorage.getItem(chatIdentityKeys.guest)) {
    const legacyGuest = sessionStorage.getItem(chatIdentityKeys.legacySession);
    if (legacyGuest) localStorage.setItem(chatIdentityKeys.guest, legacyGuest);
    sessionStorage.removeItem(chatIdentityKeys.legacySession);
  }
  const previousId = sessionStorage.getItem(chatIdentityKeys.conversation);
  const previousCreated = sessionStorage.getItem(chatIdentityKeys.conversationCreatedAt);
  if (previousId) {
    localStorage.setItem(previous === "personal" ? chatIdentityKeys.personalConversation : chatIdentityKeys.guestConversation, previousId);
    if(previousCreated)localStorage.setItem(previous === "personal" ? chatIdentityKeys.personalCreatedAt : chatIdentityKeys.guestCreatedAt,previousCreated);
  }
  sessionStorage.removeItem(chatIdentityKeys.conversation);
  sessionStorage.removeItem(chatIdentityKeys.conversationCreatedAt);
  sessionStorage.removeItem("market-evidence-agent-api-access-key");
  if (mode === "personal" && credential) {
    localStorage.setItem(chatIdentityKeys.personal, credential);
    localStorage.setItem(chatIdentityKeys.mode, "personal");
  } else {
    localStorage.removeItem(chatIdentityKeys.personal);
    localStorage.setItem(chatIdentityKeys.mode, "guest");
  }
}

export function conversationForMode(localStorage, mode = currentChatMode(localStorage)) {
  return localStorage.getItem(mode === "personal" ? chatIdentityKeys.personalConversation : chatIdentityKeys.guestConversation);
}

export function conversationCreatedAtForMode(localStorage, mode = currentChatMode(localStorage)) {
  return localStorage.getItem(mode === "personal" ? chatIdentityKeys.personalCreatedAt : chatIdentityKeys.guestCreatedAt);
}

export function selectConversationForMode(localStorage, sessionStorage, id, mode = currentChatMode(localStorage), createdAt = null) {
  const key = mode === "personal" ? chatIdentityKeys.personalConversation : chatIdentityKeys.guestConversation;
  const createdKey = mode === "personal" ? chatIdentityKeys.personalCreatedAt : chatIdentityKeys.guestCreatedAt;
  if (id) { localStorage.setItem(key, id); if(createdAt)localStorage.setItem(createdKey,createdAt);else localStorage.removeItem(createdKey); }
  else { localStorage.removeItem(key); localStorage.removeItem(createdKey); }
  if (mode === currentChatMode(localStorage)) {
    if (id) { sessionStorage.setItem(chatIdentityKeys.conversation, id);if(createdAt)sessionStorage.setItem(chatIdentityKeys.conversationCreatedAt,createdAt);else sessionStorage.removeItem(chatIdentityKeys.conversationCreatedAt); }
    else { sessionStorage.removeItem(chatIdentityKeys.conversation);sessionStorage.removeItem(chatIdentityKeys.conversationCreatedAt); }
  }
}

export function activeChatCredential(localStorage, sessionStorage, randomCredential) {
  if (currentChatMode(localStorage) === "personal") return localStorage.getItem(chatIdentityKeys.personal);
  let value = localStorage.getItem(chatIdentityKeys.guest);
  if (!value) {
    value = sessionStorage.getItem(chatIdentityKeys.legacySession) || randomCredential();
    localStorage.setItem(chatIdentityKeys.guest, value);
    sessionStorage.removeItem(chatIdentityKeys.legacySession);
  }
  return value;
}

export function applyChatIdentity(headers, credential) {
  const result = new Headers(headers);
  if (!result.has("X-Chat-Session")) result.set("X-Chat-Session", credential);
  result.delete("X-App-Access-Key");
  return result;
}
