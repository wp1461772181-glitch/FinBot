// Where the unsent quotes and files of a personal login are kept between page loads: one storage key per slot, under the login's opaque draft id
// (see chat-identity.mjs).  A guest (owner "") has no slots.  Pure: the storage and the owner come in as functions.  A blocked, full or corrupt
// storage never throws: a slot then reads as empty and a write reports false (the page keeps working from memory).
import { chatIdentityKeys } from "./chat-identity.mjs";

// `onWrite(name, ok)`, when given, hears the result of every write that has an owner (a guest's writes are not reported).
export function createDraftSlots({ storage = () => globalThis.localStorage, owner, onWrite }) {
  const run = fn => { try { const s = storage(); return s ? fn(s) : null; } catch { return null; } };
  const key = (who, name) => `${chatIdentityKeys.draftRoot}${who}:${name}`;
  return {
    /** The raw text of a slot, or null (none, no owner, or unreadable). */
    get(name) { const who = owner(); return who ? run(s => s.getItem(key(who, name))) : null; },
    /** Write a slot ("" removes it).  True when the storage took it. */
    set(name, raw) {
      const who = owner();
      if (!who) return false;
      const ok = run(s => { if (raw) s.setItem(key(who, name), raw); else s.removeItem(key(who, name)); return true; }) === true;
      onWrite?.(name, ok);
      return ok;
    },
  };
}

/** Parsed JSON, or null for anything that is not JSON. */
export function parseJson(raw) { try { return raw ? JSON.parse(raw) : null; } catch { return null; } }
