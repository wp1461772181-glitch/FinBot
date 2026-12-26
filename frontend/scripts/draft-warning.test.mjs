import assert from "node:assert/strict";
import test from "node:test";
import { saveDraft } from "../src/chat-lines.mjs";
import { chatIdentityKeys } from "../src/chat-identity.mjs";
import { createDraftSlots } from "../src/draft-slots.mjs";
import { createDraftWarning } from "../src/draft-warning.mjs";

// A storage that can be made to refuse writes (a full quota), like the browser's localStorage.
function fakeStorage(entries = {}) {
  const data = new Map(Object.entries(entries));
  const store = {
    full: false,
    getItem: k => (data.has(k) ? data.get(k) : null),
    setItem(k, v) { if (store.full && !k.includes("draft-owner")) throw new DOMException("full", "QuotaExceededError"); data.set(k, String(v)); },
    removeItem: k => { data.delete(k); },
    data,
  };
  return store;
}
const personal = () => fakeStorage({ [chatIdentityKeys.mode]: "personal", [chatIdentityKeys.personal]: "x", [chatIdentityKeys.draftOwner]: "me" });
const tick = () => Promise.resolve();

test("a refused text write warns, a later write of the same slot clears it", () => {
  const warning = createDraftWarning(), storage = personal();
  storage.full = true;
  saveDraft("bot:1", "hello", storage, warning.report);
  assert.equal(warning.active(), true);
  storage.full = false;
  saveDraft("bot:1", "hello again", storage, warning.report);
  assert.equal(warning.active(), false);
  assert.equal(storage.getItem(`${chatIdentityKeys.draftRoot}me:text:bot:1`), "hello again");
});

test("a guest's text never warns, even when the storage refuses", () => {
  const warning = createDraftWarning(), storage = fakeStorage();
  storage.setItem = () => { throw new Error("full"); };
  saveDraft("bot:1", "hello", storage, warning.report);
  assert.equal(warning.active(), false);
});

test("a failed slot is only cleared by its own success", () => {
  const warning = createDraftWarning();
  warning.report("text:bot:1", false);
  warning.report("quotes", false);
  warning.report("text:bot:1", true);
  assert.equal(warning.active(), true);
  warning.report("quotes", true);
  assert.equal(warning.active(), false);
});

test("slots report quote and file writes of an owner, not of a guest", () => {
  const seen = [], storage = personal();
  const slots = createDraftSlots({ storage: () => storage, owner: () => "me", onWrite: (name, ok) => seen.push([name, ok]) });
  assert.equal(slots.set("quotes", "{}"), true);
  storage.full = true;
  assert.equal(slots.set("files:bot:1", "[]"), false);
  assert.equal(slots.set("quotes", "{\"a\":1}"), false);
  assert.deepEqual(seen, [["quotes", true], ["files:bot:1", false], ["quotes", false]]);
  const guest = createDraftSlots({ storage: () => storage, owner: () => "", onWrite: () => seen.push("guest") });
  assert.equal(guest.set("quotes", "{}"), false);
  assert.equal(seen.includes("guest"), false);
});

test("listeners are told once, after the write, and only on a change", async () => {
  const warning = createDraftWarning();
  let calls = 0;
  const off = warning.subscribe(() => { calls += 1; });
  warning.report("quotes", false);
  warning.report("quotes", false);
  warning.report("text:a", false);
  assert.equal(calls, 0);
  await tick();
  assert.equal(calls, 1);
  warning.report("never-failed", true);
  await tick();
  assert.equal(calls, 1);
  off();
  warning.report("quotes", true);
  await tick();
  assert.equal(calls, 1);
});
