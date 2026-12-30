import assert from "node:assert/strict";
import test from "node:test";
import { changeChatMode, chatIdentityKeys, draftOwnerId, ensureDraftOwner } from "../src/chat-identity.mjs";
import { loadDraft, saveDraft } from "../src/chat-lines.mjs";
import { createDraftSlots } from "../src/draft-slots.mjs";
import { createReplyDrafts, parseBasket } from "../src/reply-drafts.mjs";
import { UNBOUND_TTL_MS, cleanItem, createAttachmentDrafts, isLostFile, restoreFiles } from "../src/attachment-drafts.mjs";

// ---- helpers: a browser's localStorage, a login, and the stores wired the way the app wires them ----
function memory() {
  const map = new Map();
  return { getItem: k => (map.has(k) ? map.get(k) : null), setItem: (k, v) => void map.set(k, String(v)), removeItem: k => void map.delete(k), key: i => [...map.keys()][i] ?? null, get length() { return map.size; }, map };
}
const login = (local, credential = "cred-1") => changeChatMode(local, memory(), "personal", credential);
const logout = local => changeChatMode(local, memory(), "guest");
const browser = () => { const local = memory(); login(local); return local; };
const owner = local => () => ensureDraftOwner(local);
const slotsOf = local => createDraftSlots({ storage: () => local, owner: owner(local) });
const draftKeys = local => [...local.map.keys()].filter(k => k.startsWith(chatIdentityKeys.draftRoot));
const quote = (text, extra = {}) => ({ role: "assistant", kind: "selection", text, ...extra });
const item = id => ({ id, handle: id, filename: `${id}.txt`, kind: "txt", kind_label: "txt", media_type: "text/plain", size: 10, chars: 1, origin: "upload" });
const file = name => ({ name, size: 10 });
const tick = () => new Promise(resolve => setTimeout(resolve, 0));

// ---- identity: opaque id, rotation, logout ----
test("text drafts of a personal login live under an opaque id and leave with the login", () => {
  const local = memory();
  saveDraft("bot:a", "guest words", local);
  assert.equal(local.getItem("market-evidence-agent:draft:bot:a:v1"), "guest words");
  login(local, "cred-secret-1");
  assert.equal(loadDraft("bot:a", local), "", "a login never reads the guest's text");
  saveDraft("bot:a", "my words", local);
  assert.equal(loadDraft("bot:a", local), "my words");
  assert.ok([...local.map.keys()].every(k => !k.includes("cred-secret-1")), "no key carries the credential");
  assert.ok(draftKeys(local).every(k => !local.getItem(k).includes("cred-secret-1")), "no draft body carries the credential");
  logout(local);
  assert.deepEqual(draftKeys(local), []);
  assert.equal(local.getItem(chatIdentityKeys.draftOwner), null);
  assert.equal(loadDraft("bot:a", local), "guest words", "the guest's own text is untouched");
  login(local, "cred-secret-1");
  assert.equal(loadDraft("bot:a", local), "", "the same login signing in again finds nothing of the earlier session");
});

test("the draft id is kept for the same login and rotated for another", () => {
  const local = memory();
  // Use distinctive non-hex logins: the random hex UUID owner id can naturally
  // contain short strings like "c1", which made the includes() check flaky.
  login(local, "qa-owner-one");
  const first = ensureDraftOwner(local);
  assert.ok(first && !first.includes("qa-owner-one"));
  login(local, "qa-owner-one");
  assert.equal(draftOwnerId(local), first);
  saveDraft("local", "x", local);
  login(local, "qa-owner-two");
  assert.deepEqual(draftKeys(local), [], "the earlier login's drafts are deleted");
  assert.notEqual(ensureDraftOwner(local), first);
  assert.equal(ensureDraftOwner(memory()), "", "a guest has no draft id");
});

// ---- quotes ----
test("quotes come back after a reload, in order, with their origin and basket line", () => {
  const local = browser(), a = createReplyDrafts({ owner: owner(local), slots: slotsOf(local) });
  a.add("bot-1", quote("甲", { turn_id: "t1", conversation_id: "c1" }));
  a.add("bot-1", quote("乙", { role: "user", kind: "message" }));
  const b = createReplyDrafts({ owner: owner(local), slots: slotsOf(local) });
  assert.deepEqual(b.quotes("bot-1"), [{ role: "assistant", kind: "selection", text: "甲", turn_id: "t1", conversation_id: "c1" }, { role: "user", kind: "message", text: "乙" }]);
  assert.equal(b.other("bot-2"), 2);
  assert.deepEqual(b.quotes("bot-2"), []);
  b.move("bot-2");
  assert.equal(createReplyDrafts({ owner: owner(local), slots: slotsOf(local) }).quotes("bot-2").length, 2);
});

test("stored quotes keep the existing limits, skip corrupt entries and never throw", () => {
  const many = Array.from({ length: 12 }, (_, i) => quote(`q${i}`));
  assert.equal(parseBasket(JSON.stringify({ v: 1, line: "l", quotes: many })).quotes.length, 10);
  const big = [quote("a".repeat(30000)), quote("b".repeat(30000)), quote("c")];
  assert.deepEqual(parseBasket(JSON.stringify({ v: 1, line: "l", quotes: big })).quotes.map(q => q.text[0]), ["a", "c"]);
  for (const raw of ["{nope", "null", "[]", JSON.stringify({ v: 2, line: "l", quotes: many }), JSON.stringify({ v: 1, line: "", quotes: many }), JSON.stringify({ v: 1, line: "l", quotes: [5, { text: "" }] })])
    assert.deepEqual(parseBasket(raw).quotes, [], raw);
  const local = browser();
  local.setItem(`${chatIdentityKeys.draftRoot}${ensureDraftOwner(local)}:quotes`, "{nope");
  assert.deepEqual(createReplyDrafts({ owner: owner(local), slots: slotsOf(local) }).quotes("l"), []);
});

test("quotes of one login are never seen by another login or a guest", () => {
  const local = browser(), a = createReplyDrafts({ owner: owner(local), slots: slotsOf(local) });
  a.add("bot-1", quote("私密"));
  logout(local);
  assert.deepEqual(a.quotes("bot-1"), []);
  assert.equal(a.add("bot-1", quote("guest")), "added");
  assert.deepEqual(draftKeys(local), [], "a guest's quotes are not stored");
  login(local, "cred-2");
  assert.deepEqual(createReplyDrafts({ owner: owner(local), slots: slotsOf(local) }).quotes("bot-1"), []);
});

test("a second tab keeps what the first one stored (no overwrite with a fresh empty state)", () => {
  const local = browser(), a = createReplyDrafts({ owner: owner(local), slots: slotsOf(local) }), b = createReplyDrafts({ owner: owner(local), slots: slotsOf(local) });
  a.add("bot-1", quote("先"));
  b.clear("other-line");   // nothing of its own to clear: stores nothing
  assert.equal(b.add("bot-1", quote("后")), "added");
  assert.deepEqual(b.quotes("bot-1").map(q => q.text), ["先", "后"]);
  a.refresh();
  assert.deepEqual(a.quotes("bot-1").map(q => q.text), ["先", "后"]);
});

test("a sent snapshot leaves the stored basket, a failed one comes back, newer quotes stay", () => {
  const local = browser(), a = createReplyDrafts({ owner: owner(local), slots: slotsOf(local) });
  a.add("bot-1", quote("一")); a.add("bot-1", quote("二"));
  const ticket = a.take("bot-1");
  a.add("bot-1", quote("三"));
  a.release(ticket);
  const stored = () => createReplyDrafts({ owner: owner(local), slots: slotsOf(local) }).quotes("bot-1").map(q => q.text);
  assert.deepEqual(stored(), ["三"]);
  a.restore(ticket);
  assert.deepEqual(stored(), ["一", "二", "三"]);
});

test("quotes survive a storage that refuses writes or reads", () => {
  for (const storage of [{ getItem: () => null, setItem() { throw new Error("quota"); }, removeItem() { throw new Error("quota"); } }, { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); }, removeItem() { throw new Error("blocked"); } }]) {
    const d = createReplyDrafts({ owner: () => "id", slots: createDraftSlots({ storage: () => storage, owner: () => "id" }) });
    assert.equal(d.add("l", quote("甲")), "added");
    assert.equal(d.add("l", quote("乙")), "added");
    assert.deepEqual(d.quotes("l").map(q => q.text), ["甲", "乙"]);
  }
});

// ---- files ----
function rig({ local = browser(), max = 5 } = {}) {
  const clock = { t: 1_000_000 }, uploads = [], withdrawn = [];
  const make = () => createAttachmentDrafts({
    upload: f => new Promise((resolve, reject) => uploads.push({ file: f, resolve: () => resolve(item(`id-${f.name}`)), reject })),
    withdraw: id => { withdrawn.push(id); }, owner: owner(local), slots: slotsOf(local), now: () => clock.t, max,
  });
  return { local, clock, uploads, withdrawn, make };
}

test("an uploaded file is ready again after a reload, is not uploaded twice and stores only safe metadata", async () => {
  const r = rig(), a = r.make();
  a.add("bot-1", file("a.txt"));
  r.uploads[0].resolve(); await tick();
  const b = r.make();
  assert.equal(b.files("bot-1")[0].state, "ready");
  assert.equal(b.files("bot-1")[0].item.id, "id-a.txt");
  assert.equal(b.settle("bot-1"), false);
  assert.equal(r.uploads.length, 1);
  assert.deepEqual(b.files("bot-2"), []);
  assert.deepEqual(b.reuse("bot-1", [item("id-a.txt")]), { added: 0, skipped: 0 }, "no duplicate");
  const raw = [...r.local.map].find(([k]) => k.endsWith(":files:bot-1"))[1];
  assert.deepEqual(Object.keys(JSON.parse(raw).files[0]).sort(), ["at", "item", "key", "name", "size", "state"]);
  assert.deepEqual(cleanItem({ ...item("x"), path: "/etc/passwd", url: "blob:x" }), { ...item("x"), handle: "x" });
});

test("an interrupted upload is shown as lost, blocks until dealt with, and is never withdrawn", () => {
  const r = rig(), a = r.make();
  a.add("bot-1", file("big.pdf"));                      // the page is closed before it arrives
  const b = r.make();
  assert.equal(a.files("bot-1")[0].state, "uploading");
  assert.equal(b.files("bot-1")[0].state, "interrupted");
  assert.ok(isLostFile(b.files("bot-1")[0]));
  assert.equal(b.settle("bot-1"), true);
  assert.equal(r.make().files("bot-1")[0].state, "interrupted", "still there after another reload");
  b.add("bot-1", file("big.pdf"));                      // adding it again settles it
  assert.deepEqual(b.files("bot-1").map(f => f.state), ["uploading"]);
  assert.equal(b.settle("bot-1"), false);
  const c = r.make();
  c.add("bot-2", file("x.pdf"));
  const d = r.make();
  d.dismissLost("bot-2");
  assert.deepEqual(d.files("bot-2"), []);
  assert.deepEqual(r.make().files("bot-2"), []);
  assert.deepEqual(r.withdrawn, []);
});

test("a file unbound for 24 hours is expired on reload and while the page stays open", async () => {
  const r = rig(), a = r.make();
  a.add("bot-1", file("a.txt"));
  r.uploads[0].resolve(); await tick();
  r.clock.t += UNBOUND_TTL_MS - 1000;
  const b = r.make();
  assert.equal(b.files("bot-1")[0].state, "ready");
  r.clock.t += 2000;
  assert.equal(b.settle("bot-1"), true, "caught at send time");
  assert.equal(b.files("bot-1")[0].state, "expired");
  assert.equal(b.files("bot-1")[0].item, undefined);
  const c = r.make();
  assert.equal(c.files("bot-1")[0].state, "expired");
  assert.equal(c.files("bot-1")[0].name, "a.txt");
  assert.equal(restoreFiles(JSON.stringify({ v: 1, files: [{ key: "k", name: "n", size: 1, state: "ready", item: item("i"), at: 0 }] }), { now: UNBOUND_TTL_MS }).at(0).state, "expired");
});

test("files carried from an earlier message do not expire", () => {
  const r = rig(), a = r.make();
  a.reuse("bot-1", [item("old")]);
  r.clock.t += 5 * UNBOUND_TTL_MS;
  const b = r.make();
  assert.equal(b.files("bot-1")[0].state, "ready");
  assert.equal(b.files("bot-1")[0].reused, true);
});

test("stored files keep the file limit and skip corrupt entries", () => {
  const entries = Array.from({ length: 7 }, (_, i) => ({ key: `k${i}`, name: `n${i}`, size: 1, state: "ready", item: item(`i${i}`), at: 10 }));
  assert.equal(restoreFiles(JSON.stringify({ v: 1, files: entries }), { now: 20, max: 5 }).length, 5);
  for (const raw of ["{nope", "[]", JSON.stringify({ v: 9, files: entries }), JSON.stringify({ v: 1, files: [null, 3, { key: 1 }, { key: "k", name: "n" }] })])
    assert.deepEqual(restoreFiles(raw, { now: 20 }), [], raw);
  const unusable = restoreFiles(JSON.stringify({ v: 1, files: [{ key: "k", name: "a.txt", size: 1, state: "ready", at: 1, item: { id: 5 } }] }), { now: 2 });
  assert.deepEqual(unusable.map(f => [f.name, f.state]), [["a.txt", "interrupted"]], "never dropped silently");
});

test("a sent file leaves the stored line, other files stay, and a failed send gives it back", async () => {
  const r = rig(), a = r.make();
  const sentKey = a.add("bot-1", file("a.txt")), keptKey = a.add("bot-1", file("b.txt"));
  r.uploads.forEach(u => u.resolve()); await tick();
  a.release("bot-1", [sentKey]);
  assert.deepEqual(r.make().files("bot-1").map(f => f.key), [keptKey]);
  assert.deepEqual(r.withdrawn, [], "a sent file belongs to its message: not withdrawn");
  a.reuse("bot-1", [item("id-a.txt")]);                 // the send failed
  assert.deepEqual(r.make().files("bot-1").map(f => f.item.id), ["id-b.txt", "id-a.txt"]);
  a.remove("bot-1", keptKey);
  assert.deepEqual(r.withdrawn, ["id-b.txt"]);
  assert.equal(r.make().files("bot-1").some(f => f.key === keptKey), false);
});

test("a second tab adds to the stored files instead of replacing them", async () => {
  const r = rig(), a = r.make(), b = r.make();
  assert.deepEqual(b.files("bot-1"), []);
  a.add("bot-1", file("a.txt"));
  r.uploads[0].resolve(); await tick();
  b.add("bot-1", file("c.txt"));
  assert.deepEqual(b.files("bot-1").map(f => f.name), ["a.txt", "c.txt"]);
  a.refresh();
  assert.deepEqual(a.files("bot-1").map(f => f.name), ["a.txt", "c.txt"]);
});

test("files of one login are never seen by another login or a guest, and a guest's are not stored", async () => {
  const r = rig(), a = r.make();
  a.add("bot-1", file("a.txt"));
  r.uploads[0].resolve(); await tick();
  login(r.local, "cred-2");
  assert.deepEqual(a.files("bot-1"), []);
  assert.deepEqual(r.make().files("bot-1"), []);
  logout(r.local);
  a.add("bot-1", file("g.txt"));
  assert.equal(a.files("bot-1").length, 1);
  assert.deepEqual(draftKeys(r.local), []);
});

test("files survive a storage that refuses writes", async () => {
  const blocked = { getItem: () => null, setItem() { throw new Error("quota"); }, removeItem() { throw new Error("quota"); } }, uploads = [];
  const a = createAttachmentDrafts({ upload: f => new Promise(resolve => uploads.push(() => resolve(item(f.name)))), withdraw() {}, owner: () => "id", slots: createDraftSlots({ storage: () => blocked, owner: () => "id" }) });
  a.add("l", file("a.txt"));
  uploads[0](); await tick();
  assert.equal(a.files("l")[0].state, "ready");
});
