import test from "node:test";
import assert from "node:assert/strict";
import { appendBookmarks, bookmarkListQuery, createBookmarkStore, normalizeBookmarkPage } from "../src/bookmarks-store.mjs";
import { readAllBookmarkedTurns, readBookmarkedTurns, removeBookmarkedTurn, writeBookmarkedTurns } from "../src/question-rail.mjs";

function memoryStorage() {
  const data = new Map();
  return { getItem: key => (data.has(key) ? data.get(key) : null), setItem: (key, value) => data.set(key, String(value)) };
}
function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
const item = (conversationId, turnId) => ({ conversationId, turnId, botId: "b1", question: "q", createdAt: "", savedAt: "" });
const tick = () => new Promise(resolve => setImmediate(resolve));

// A fake server: `gate` lets a test hold a request until it chooses to answer.
function setup({ scope = "owner-a", storage = memoryStorage(), serverSaved = [] } = {}) {
  const state = { scope, calls: [], saved: new Set(serverSaved), gate: null, fail: null, listGate: null };
  const key = (c, t) => `${c}/${t}`;
  const api = {
    async list({ conversationId, offset }) {
      state.calls.push(`list:${conversationId}:${offset}`);
      const snapshot = [...state.saved].map(k => k.split("/")).filter(([c]) => c === conversationId).map(([c, t]) => item(c, t));
      if (state.listGate) await state.listGate.promise;
      return { items: snapshot, hasMore: false };
    },
    async put(c, t) { state.calls.push("put"); if (state.gate) await state.gate.shift()?.promise; if (state.fail) throw new Error(state.fail); state.saved.add(key(c, t)); return { saved: true }; },
    async remove(c, t) { state.calls.push("remove"); if (state.gate) await state.gate.shift()?.promise; if (state.fail) throw new Error(state.fail); state.saved.delete(key(c, t)); return { saved: false }; },
  };
  const store = createBookmarkStore({ api, getScope: () => state.scope, storage });
  return { state, store, storage };
}

test("a bookmark page keeps well-formed rows and reads has_more", () => {
  const page = normalizeBookmarkPage({ items: [{ conversation_id: "c1", turn_id: "t1", bot_id: "b1", question: "为什么跌？", created_at: "2026-01-01", saved_at: "2026-01-02" }, { conversation_id: "", turn_id: "t2" }, null, { conversation_id: "c2", turn_id: "t3" }], has_more: true });
  assert.deepEqual(page.items.map(row => [row.conversationId, row.turnId, row.botId, row.question]), [["c1", "t1", "b1", "为什么跌？"], ["c2", "t3", null, ""]]);
  assert.equal(page.hasMore, true);
  assert.deepEqual(normalizeBookmarkPage(null), { items: [], hasMore: false });
});

test("the list query pages, searches and narrows to one conversation", () => {
  assert.equal(bookmarkListQuery(), "limit=50&offset=0");
  assert.equal(bookmarkListQuery({ q: "  茅台 ", offset: 50, conversationId: "c 1" }), "limit=50&offset=50&q=%E8%8C%85%E5%8F%B0&conversation_id=c+1");
  assert.equal(bookmarkListQuery({ offset: -3 }), "limit=50&offset=0");
});

test("a later page never repeats a turn already shown", () => {
  assert.deepEqual(appendBookmarks([item("c", "1"), item("c", "2")], [item("c", "2"), item("c", "3")]).map(row => row.turnId), ["1", "2", "3"]);
});

test("a guest keeps browser bookmarks and never calls the server", async () => {
  const { store, state, storage } = setup({ scope: null });
  assert.equal(await store.set("c1", "t1", true), true);
  assert.equal(store.isSaved("c1", "t1"), true);
  assert.deepEqual([...readBookmarkedTurns(storage, "c1")], ["t1"]);
  await store.load("c1");
  assert.equal(await store.toggle("c1", "t1"), false);
  assert.deepEqual(state.calls, []);
  assert.equal(store.get().owner, false);
});

test("an owner's bookmark shows at once and is confirmed by the server", async () => {
  const { store, state } = setup();
  const gate = deferred(); state.gate = [gate];
  const done = store.set("c1", "t1", true);
  assert.equal(store.isSaved("c1", "t1"), true);
  gate.resolve();
  assert.equal(await done, true);
  assert.equal(store.isSaved("c1", "t1"), true);
  assert.equal(state.saved.has("c1/t1"), true);
});

test("a failed save goes back to what the server last confirmed and shows the error", async () => {
  const { store, state } = setup({ serverSaved: ["c1/t1"] });
  await store.load("c1");
  state.fail = "收藏暂时不可用，请稍后重试。";
  assert.equal(await store.set("c1", "t1", false), true);
  assert.equal(store.isSaved("c1", "t1"), true);
  assert.equal(store.get().error, "收藏暂时不可用，请稍后重试。");
  state.fail = null;
  store.clearError();
  assert.equal(store.get().error, "");
});

test("rapid presses send one request at a time and the last wish wins", async () => {
  const { store, state } = setup();
  const first = deferred(); state.gate = [first, deferred()];
  const a = store.toggle("c1", "t1"), b = store.toggle("c1", "t1"), c = store.toggle("c1", "t1");
  assert.equal(store.isSaved("c1", "t1"), true);
  assert.deepEqual(state.calls, ["put"]);
  first.resolve();
  await tick();
  assert.deepEqual(state.calls, ["put"]);
  assert.equal(await Promise.all([a, b, c]).then(r => r[2]), true);
  assert.equal(state.saved.has("c1/t1"), true);

  const second = setup();
  const gate = deferred(); second.state.gate = [gate, deferred()];
  const p = second.store.set("c1", "t1", true);
  const q = second.store.set("c1", "t1", false);
  assert.equal(second.store.isSaved("c1", "t1"), false);
  gate.resolve(); second.state.gate[0].resolve();
  assert.equal(await p, false);
  assert.equal(await q, false);
  assert.deepEqual(second.state.calls, ["put", "remove"]);
  assert.equal(second.state.saved.has("c1/t1"), false);
});

test("a slow read does not undo a bookmark pressed while it was out", async () => {
  const { store, state } = setup({ serverSaved: ["c1/old"] });
  state.listGate = deferred();
  const reading = store.load("c1");
  await tick();
  await store.set("c1", "new", true);
  await store.set("c1", "old", false);
  state.listGate.resolve();
  await reading;
  assert.equal(store.isSaved("c1", "new"), true);
  assert.equal(store.isSaved("c1", "old"), false);
});

test("a read replaces what was known with the server's list (another device's changes)", async () => {
  const { store, state } = setup({ serverSaved: ["c1/t1"] });
  await store.load("c1");
  assert.equal(store.isSaved("c1", "t1"), true);
  state.saved.delete("c1/t1"); state.saved.add("c1/t2");
  await store.load("c1");
  assert.equal(store.isSaved("c1", "t1"), false);
  assert.equal(store.isSaved("c1", "t2"), true);
});

test("changing who is signed in drops the old marks and ignores their late replies", async () => {
  const { store, state } = setup({ serverSaved: ["c1/t1"] });
  await store.load("c1");
  assert.equal(store.isSaved("c1", "t1"), true);
  state.listGate = deferred();
  const late = store.load("c1");
  state.scope = "owner-b";
  assert.equal(store.isSaved("c1", "t1"), false);
  state.listGate.resolve();
  await late;
  assert.equal(store.isSaved("c1", "t1"), false);
  state.scope = null;
  assert.equal(store.get().owner, false);
});

test("browser bookmarks from before the server stay usable and are moved only on request", async () => {
  const storage = memoryStorage();
  writeBookmarkedTurns(storage, "c1", new Set(["old1", "old2"]));
  writeBookmarkedTurns(storage, "guest-conv", new Set(["g1"]));
  const { store, state } = setup({ storage });
  assert.equal(store.isSaved("c1", "old1"), true);
  await store.load("c1");
  assert.equal(store.isSaved("c1", "old1"), true);
  assert.deepEqual(state.calls, ["list:c1:0"]);

  const put = state.saved;
  const realPut = put.add.bind(put);
  put.add = value => { if (value.startsWith("guest-conv")) throw new Error("没有这条对话"); return realPut(value); };
  assert.equal(store.legacyPending().length, 3);
  const result = await store.migrateLegacy();
  assert.deepEqual(result, { moved: 2, failed: 1 });
  assert.deepEqual(readAllBookmarkedTurns(storage).filter(pair => pair.turnId !== "g1"), []);
  assert.deepEqual(store.legacyPending(), []);
  assert.equal(store.isSaved("c1", "old1"), true);

  // The bookmark is removed on the server elsewhere: nothing local brings it back.
  state.saved.delete("c1/old1");
  await store.load("c1");
  assert.equal(store.isSaved("c1", "old1"), false);
  assert.equal(store.isSaved("c1", "old2"), true);
});

test("a server read retires the browser copy of a bookmark the server already has", async () => {
  const storage = memoryStorage();
  writeBookmarkedTurns(storage, "c1", new Set(["t1"]));
  const { store, state } = setup({ storage, serverSaved: ["c1/t1"] });
  await store.load("c1");
  assert.deepEqual([...readBookmarkedTurns(storage, "c1")], []);
  state.saved.delete("c1/t1");
  await store.load("c1");
  assert.equal(store.isSaved("c1", "t1"), false);
});

test("removing a browser-only bookmark asks the server and then drops the local copy", async () => {
  const storage = memoryStorage();
  writeBookmarkedTurns(storage, "c1", new Set(["t1"]));
  const { store, state } = setup({ storage });
  assert.equal(await store.set("c1", "t1", false), false);
  assert.deepEqual(state.calls, ["remove"]);
  assert.deepEqual([...readBookmarkedTurns(storage, "c1")], []);
  removeBookmarkedTurn(storage, "c1", "missing");
  assert.deepEqual(readAllBookmarkedTurns(storage), []);
});

test("migration is a no-op for a guest and unreadable storage yields nothing", async () => {
  const { store, state } = setup({ scope: null });
  assert.deepEqual(await store.migrateLegacy(), { moved: 0, failed: 0 });
  assert.deepEqual(state.calls, []);
  assert.deepEqual(readAllBookmarkedTurns({ getItem: () => "{nope", setItem() {} }), []);
});
