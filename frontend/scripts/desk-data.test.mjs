import assert from "node:assert/strict";
import test from "node:test";
import { createDeskStore, deskKey, deskRows, loginKey, memoryInScope, slimItems, slimPositions } from "../src/app/desk/desk-data.mjs";
import { chatIdentityKeys } from "../src/chat-identity.mjs";

const storage = (entries) => ({ getItem: (key) => entries[key] ?? null });
const personal = (credential) => storage({ [chatIdentityKeys.mode]: "personal", [chatIdentityKeys.personal]: credential });
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
const tick = () => new Promise((resolve) => setImmediate(resolve));

test("loginKey is opaque, differs per login, and is empty for a guest", () => {
  const a = loginKey(personal("secret-credential-a")), b = loginKey(personal("secret-credential-b"));
  assert.ok(a && b && a !== b);
  assert.ok(!a.includes("secret"));
  assert.equal(a, loginKey(personal("secret-credential-a")));
  assert.equal(loginKey(storage({})), "");
  assert.equal(loginKey(storage({ [chatIdentityKeys.mode]: "personal" })), "");
  assert.equal(loginKey({ getItem() { throw new Error("blocked"); } }), "");
});

test("the store shares one request between readers and reuses a fresh result", async () => {
  let now = 1000, calls = 0;
  const store = createDeskStore({ now: () => now, ttl: 5000 });
  const load = async () => { calls += 1; return [calls]; };
  const key = deskKey("lx", "routines");
  const [one, two] = await Promise.all([store.read(key, load), store.read(key, load)]);
  assert.equal(calls, 1);
  assert.deepEqual(one, two);
  assert.equal(one.asOf, new Date(1000).toISOString());
  now += 1000;
  assert.deepEqual((await store.read(key, load)).raw, [1]);
  assert.equal(calls, 1);
  assert.deepEqual((await store.read(key, load, { force: true })).raw, [2]);
  now += 6000;
  assert.deepEqual((await store.read(key, load)).raw, [3]);
});

test("invalidate drops what was read and does not reuse or keep a request begun before it", async () => {
  let now = 0, calls = 0;
  const store = createDeskStore({ now: () => now, burst: 300 });
  const key = deskKey("lx", "memory");
  const first = deferred();
  const gates = [first];
  const load = () => { calls += 1; const gate = gates[calls - 1] ?? deferred(); gates[calls - 1] = gate; return gate.promise; };
  const old = store.read(key, load);
  now += 1000;
  store.invalidate();
  const fresh = store.read(key, load, { force: true });
  assert.equal(calls, 2);
  gates[1].resolve("new");
  first.resolve("old");
  assert.equal((await fresh).raw, "new");
  assert.equal((await old).raw, "old");
  // the old request finished after the invalidate: its result was not kept, the new one was
  assert.equal((await store.read(key, load)).raw, "new");
  assert.equal(calls, 2);
  // invalidates in one burst count once
  const epochCalls = calls;
  now += 1000; store.invalidate(); now += 10; store.invalidate();
  gates[2] = deferred(); gates[2].resolve("x");
  await store.read(key, load);
  await store.read(key, load);
  assert.equal(calls, epochCalls + 1);
});

test("a shared request is aborted only when the last reader leaves", async () => {
  const store = createDeskStore();
  const key = deskKey("lx", "portfolio");
  let aborted = false, started = 0;
  const load = (signal) => { started += 1; return new Promise((_, reject) => signal.addEventListener("abort", () => { aborted = true; reject(new Error("x")); })); };
  const a = new AbortController(), b = new AbortController();
  const ra = store.read(key, load, { signal: a.signal }), rb = store.read(key, load, { signal: b.signal });
  assert.equal(started, 1);
  a.abort();
  await assert.rejects(ra, { name: "AbortError" });
  assert.equal(aborted, false);
  b.abort();
  await assert.rejects(rb, { name: "AbortError" });
  await tick();
  assert.equal(aborted, true);
  // a new reader starts a new request
  const c = new AbortController();
  const rc = store.read(key, load, { signal: c.signal });
  assert.equal(started, 2);
  c.abort();
  await assert.rejects(rc, { name: "AbortError" });
});

test("a failed read is not kept and the next read tries again", async () => {
  const store = createDeskStore();
  const key = deskKey("lx", "routines");
  await assert.rejects(store.read(key, async () => { throw new Error("down"); }), /down/);
  assert.deepEqual((await store.read(key, async () => ["ok"])).raw, ["ok"]);
});

test("retain forgets another login's results", async () => {
  const store = createDeskStore();
  await store.read(deskKey("la", "routines"), async () => [1]);
  await store.read(deskKey("lb", "routines"), async () => [2]);
  assert.equal(store.size(), 2);
  store.retain("lb");
  assert.equal(store.size(), 1);
});

const t = (text) => text;
const words = { t, locale: "zh-CN", when: (iso) => iso.slice(0, 10) };

test("routine rows carry schedule, status and unknowns", () => {
  const rows = deskRows("routines", [
    { id: "t1", name: "晨报", kind: "brief", schedule_kind: "weekdays", schedule_time: "08:00", every_value: null, every_unit: null, max_runs: null, enabled: true, finished: false,
      timezone: "Asia/Shanghai", next_run_at: "2026-12-31T00:00:00Z", last_run_at: "2026-12-30T00:00:00Z", last_status: "ok", last_status_label: "已完成" },
    { id: "t2", name: "", kind: "alerts", schedule_kind: "hourly", schedule_time: "00:15", max_runs: 1, enabled: false, finished: false, timezone: "UTC", next_run_at: null, last_run_at: null, last_status: null, last_status_label: null },
    { id: "t3", name: "旧任务", kind: "brief", schedule_kind: "daily", schedule_time: "09:00", enabled: true, finished: true, timezone: "UTC", next_run_at: null, last_run_at: "2026-01-01T00:00:00Z", last_status: "failed", last_status_label: "失败" },
  ], words);
  assert.equal(rows[0].detail, "工作日 08:00 · Asia/Shanghai");
  assert.equal(rows[0].meta, "下次 2026-12-31 · 上次 已完成");
  assert.equal(rows[0].tone, "positive");
  assert.equal(rows[0].badge, undefined);
  assert.equal(rows[1].title, "未命名任务");
  assert.equal(rows[1].badge, "已暂停");
  assert.equal(rows[1].meta, "尚未运行");
  assert.equal(rows[2].badge, "已结束");
  assert.equal(rows[2].tone, "negative");
  const running = deskRows("routines", [{ id: "t4", name: "x", schedule_kind: "daily", schedule_time: "09:00", enabled: true, finished: false, next_run_at: null }], words);
  assert.match(running[0].meta, /下次时间未知/);
});

test("portfolio rows show unknown values as a dash, never zero", () => {
  const raw = slimPositions({ positions: [
    { symbol: "aapl", shares: "60", price: "200", price_date: "2026-12-29", market_value: "12000", floating_pnl: "1500.5", floating_pnl_pct: "14.29", transactions: "dropped", plan: { plan_text: "private" } },
    { symbol: "NVDA", shares: "10", price: null, price_date: null, market_value: null, floating_pnl: null, floating_pnl_pct: null },
    { symbol: "TSLA", shares: "5", market_value: "900", floating_pnl: "-100", floating_pnl_pct: "-10" },
    { symbol: "" },
  ] });
  assert.equal(raw.length, 3);
  assert.ok(!("plan" in raw[0]));
  const rows = deskRows("portfolio", raw, words);
  assert.deepEqual(rows.map((r) => r.id), ["AAPL", "NVDA", "TSLA"]);
  assert.equal(rows[0].detail, "60 股 · 市值 12,000.00");
  assert.equal(rows[0].badge, "+1,500.50 (+14.29%)");
  assert.equal(rows[0].tone, "positive");
  assert.equal(rows[0].meta, "价格日期 2026-12-29");
  assert.equal(rows[1].detail, "10 股 · 市值 —");
  assert.equal(rows[1].badge, "浮动盈亏未知");
  assert.equal(rows[1].meta, "价格日期未知");
  assert.equal(rows[1].tone, "neutral");
  assert.equal(rows[2].tone, "negative");
});

const item = (id, extra = {}) => ({ id, kind: "preference", text: "喜欢简洁", status: "active", scope: "global", bot_id: null, bot_name: null, created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-20T08:00:00Z", quote: "private quote", examples: [{ quote: "x" }], ...extra });

test("memory is active items, global or this bot's own", () => {
  const items = [
    item("g"), item("mine", { scope: "bot", bot_id: "bot-1", bot_name: "投研" }), item("other", { scope: "bot", bot_id: "bot-2" }),
    item("old", { status: "archived" }), item("prop", { status: "proposed" }), item("odd", { scope: "global", bot_id: "bot-2" }), { text: "no id", status: "active", scope: "global" },
  ];
  assert.deepEqual(memoryInScope(items, "bot-1").map((i) => i.id), ["g", "mine"]);
  assert.deepEqual(memoryInScope(items, null).map((i) => i.id), ["g"]);
  const slim = slimItems(items);
  assert.ok(slim.every((i) => !("quote" in i) && !("examples" in i)));
  const rows = deskRows("memory", slim, { ...words, botId: "bot-1" });
  assert.deepEqual(rows.map((r) => r.id), ["g", "mine"]);
  assert.equal(rows[0].detail, "全局");
  assert.equal(rows[0].badge, "偏好");
  assert.equal(rows[0].meta, "2026-12-20");
  assert.equal(rows[1].detail, "投研");
});

test("a long memory text is cut to one concise line", () => {
  const [row] = deskRows("memory", [item("g", { text: `开头\n${"很长".repeat(200)}` })], words);
  assert.ok(row.title.endsWith("…"));
  assert.ok([...row.title].length <= 141);
  assert.ok(!row.title.includes("\n"));
});

test("anything other than a list reads as no rows", () => {
  for (const kind of ["routines", "portfolio", "memory"]) assert.deepEqual(deskRows(kind, null, words), []);
  assert.deepEqual(deskRows("other", [], words), []);
});
