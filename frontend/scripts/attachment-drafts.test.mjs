import assert from "node:assert/strict";
import test from "node:test";
import { createAttachmentDrafts, editQuestion } from "../src/attachment-drafts.mjs";

const file = (name, size = 10) => ({ name, size });
const item = (id, filename = `${id}.txt`) => ({ id, filename, size: 10, handle: id, kind: "txt", kind_label: "txt", media_type: "text/plain", chars: 1, origin: "upload" });
const tick = () => new Promise(resolve => setTimeout(resolve, 0));

function setup(opts = {}) {
  const pending = [], withdrawn = [], state = { owner: "a" };
  const drafts = createAttachmentDrafts({
    upload: f => new Promise((resolve, reject) => pending.push({ file: f, resolve: () => resolve(item(`id-${f.name}`)), reject })),
    withdraw: id => { withdrawn.push(id); },
    owner: () => state.owner, ...opts,
  });
  return { drafts, pending, withdrawn, state };
}

test("an upload that ends after the composer left its line lands in that line only", async () => {
  const { drafts, pending } = setup();
  drafts.add("bot-a", file("a.txt"));
  assert.equal(drafts.files("bot-a")[0].state, "uploading");
  assert.equal(drafts.files("bot-b").length, 0);
  pending[0].resolve(); await tick();
  assert.equal(drafts.files("bot-a")[0].state, "ready");
  assert.equal(drafts.files("bot-a")[0].item.id, "id-a.txt");
  assert.equal(drafts.files("bot-b").length, 0);
});

test("a file removed while uploading is withdrawn when it arrives", async () => {
  const { drafts, pending, withdrawn } = setup();
  const key = drafts.add("bot-a", file("a.txt"));
  drafts.remove("bot-a", key);
  assert.equal(drafts.files("bot-a").length, 0);
  assert.deepEqual(withdrawn, []);
  pending[0].resolve(); await tick();
  assert.deepEqual(withdrawn, ["id-a.txt"]);
  assert.equal(drafts.files("bot-a").length, 0);
});

test("removing a ready file withdraws it; the other line keeps its own", async () => {
  const { drafts, pending, withdrawn } = setup();
  const a = drafts.add("bot-a", file("a.txt")); drafts.add("bot-b", file("b.txt"));
  pending.forEach(p => p.resolve()); await tick();
  drafts.remove("bot-a", a);
  assert.deepEqual(withdrawn, ["id-a.txt"]);
  assert.equal(drafts.files("bot-a").length, 0);
  assert.equal(drafts.files("bot-b")[0].item.id, "id-b.txt");
});

test("a send releases exactly the sent files and withdraws nothing", async () => {
  const { drafts, pending, withdrawn } = setup();
  const sent = drafts.add("bot-a", file("a.txt")); drafts.add("bot-b", file("b.txt"));
  pending.forEach(p => p.resolve()); await tick();
  const later = drafts.add("bot-a", file("late.txt"));
  drafts.release("bot-a", [sent]);
  assert.deepEqual(drafts.files("bot-a").map(f => f.key), [later]);
  assert.equal(drafts.files("bot-b").length, 1);
  assert.deepEqual(withdrawn, []);
});

test("a refused file is kept as failed and never uploaded; a failed upload reports once", async () => {
  const { drafts, pending } = setup();
  drafts.add("bot-a", file("big.txt"), { refused: "too big" });
  assert.equal(pending.length, 0);
  assert.equal(drafts.files("bot-a")[0].error, "too big");
  const heard = [];
  drafts.add("bot-a", file("x.txt"), { fallback: "retry", onFail: m => heard.push(m) });
  pending[0].reject(new Error("")); await tick();
  assert.deepEqual(heard, ["retry"]);
  assert.equal(drafts.files("bot-a")[1].state, "failed");
});

test("another login sees nothing and its files are not withdrawn by the old uploads", async () => {
  const { drafts, pending, withdrawn, state } = setup();
  drafts.add("bot-a", file("a.txt"));
  state.owner = "b";
  assert.equal(drafts.files("bot-a").length, 0);
  pending[0].resolve(); await tick();
  assert.deepEqual(withdrawn, []);
  assert.equal(drafts.files("bot-a").length, 0);
  drafts.add("bot-a", file("mine.txt"));
  assert.equal(drafts.files("bot-a").length, 1);
});

test("the file list is the same array until it changes (store snapshot)", () => {
  const { drafts } = setup();
  assert.equal(drafts.files("bot-a"), drafts.files("bot-a"));
  let calls = 0; const off = drafts.subscribe(() => { calls += 1; });
  drafts.add("bot-a", file("a.txt"));
  assert.equal(calls, 1); off();
  drafts.add("bot-a", file("b.txt"));
  assert.equal(calls, 1);
});

test("carried-over files are not doubled, respect the limit, and are never withdrawn", () => {
  const { drafts, withdrawn } = setup({ max: 3 });
  assert.deepEqual(drafts.reuse("bot-a", [item("1"), item("2")]), { added: 2, skipped: 0 });
  assert.deepEqual(drafts.reuse("bot-a", [item("2"), item("3"), item("4")]), { added: 1, skipped: 1 });
  assert.equal(drafts.files("bot-a").length, 3);
  drafts.remove("bot-a", drafts.files("bot-a")[0].key);
  assert.deepEqual(withdrawn, []);
  assert.deepEqual(drafts.reuse("bot-a", undefined), { added: 0, skipped: 0 });
});

test("editing fills the draft and files for a new message and keeps existing files", async () => {
  const { drafts } = setup();
  drafts.reuse("bot-a", [item("old")]);
  let box = "";
  const message = { content: "苹果财报？", attachments: [item("1")] };
  const result = await editQuestion({ drafts, line: "bot-a", message, draft: "", setDraft: v => { box = v; }, ask: () => assert.fail("no ask") });
  assert.deepEqual(result, { done: true, added: 1, skipped: 0 });
  assert.equal(box, "苹果财报？");
  assert.deepEqual(drafts.files("bot-a").map(f => f.item.id), ["old", "1"]);
  assert.equal(message.attachments.length, 1);
});

test("editing asks before replacing unsent text, and changes nothing when refused", async () => {
  const { drafts } = setup();
  let box = "kept", asked = 0;
  const message = { content: "原来的问题", attachments: [item("1")] };
  const refuse = await editQuestion({ drafts, line: "bot-a", message, draft: "还没发", setDraft: v => { box = v; }, ask: () => { asked += 1; return false; } });
  assert.equal(refuse.done, false); assert.equal(asked, 1);
  assert.equal(box, "kept"); assert.equal(drafts.files("bot-a").length, 0);
  const accept = await editQuestion({ drafts, line: "bot-a", message, draft: "还没发", setDraft: v => { box = v; }, ask: async () => true });
  assert.equal(accept.done, true); assert.equal(box, "原来的问题");
  const same = await editQuestion({ drafts, line: "bot-a", message, draft: " 原来的问题 ", setDraft: v => { box = v; }, ask: () => assert.fail("same text needs no ask") });
  assert.equal(same.done, true);
});
