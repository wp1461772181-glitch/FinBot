import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";
import { registerServiceWorker } from "../src/pwa.mjs";

const at = (path) => new URL(`../${path}`, import.meta.url);

test("the manifest makes an installable standalone app with Android's icons", async () => {
  const manifest = JSON.parse(await readFile(at("public/manifest.webmanifest"), "utf8"));
  assert.equal(manifest.display, "standalone");
  assert.ok(manifest.name && manifest.short_name);
  // Relative to the manifest, so the app keeps working under any VITE_BASE_PATH.
  for (const key of ["id", "start_url", "scope"]) assert.equal(manifest[key], "./");
  const sizes = new Set();
  for (const icon of manifest.icons) {
    const png = await readFile(at(`public/${icon.src}`));
    assert.equal(png.subarray(1, 4).toString(), "PNG", icon.src);
    const [width, height] = [png.readUInt32BE(16), png.readUInt32BE(20)];
    assert.equal(`${width}x${height}`, icon.sizes, icon.src);
    sizes.add(`${icon.sizes} ${icon.purpose}`);
  }
  for (const needed of ["192x192 any", "512x512 any", "512x512 maskable"]) assert.ok(sizes.has(needed), needed);
});

test("the page names the manifest under the build's base path", async () => {
  const html = await readFile(at("index.html"), "utf8");
  assert.match(html, /<link rel="manifest" href="%BASE_URL%manifest\.webmanifest" \/>/);
  assert.match(html, /<meta name="theme-color"/);
});

function fakeTarget(readyState = "loading") {
  const listeners = {};
  return { listeners, document: { readyState }, addEventListener: (type, fn) => { listeners[type] = fn; } };
}

test("the service worker is registered only on a built site, after the page has loaded", async () => {
  const calls = [];
  const navigator = { serviceWorker: { register: async (...args) => { calls.push(args); } } };
  assert.equal(registerServiceWorker({ production: false, base: "/", navigator, target: fakeTarget() }), false);
  assert.equal(registerServiceWorker({ production: true, base: "/", navigator: {}, target: fakeTarget() }), false);
  const target = fakeTarget();
  assert.equal(registerServiceWorker({ production: true, base: "/app/", navigator, target }), true);
  assert.equal(calls.length, 0);
  target.listeners.load();
  assert.deepEqual(calls, [["/app/sw.js", { scope: "/app/" }]]);
  registerServiceWorker({ production: true, base: "/", navigator, target: fakeTarget("complete") });
  assert.equal(calls.length, 2);
});

test("a failed registration leaves the page alone", async () => {
  const navigator = { serviceWorker: { register: () => Promise.reject(new Error("blocked")) } };
  assert.doesNotThrow(() => registerServiceWorker({ production: true, base: "/", navigator, target: fakeTarget("complete") }));
  await new Promise((resolve) => setImmediate(resolve));
});

// ---- sw.js itself, run in a sandbox with a fake browser around it ----------------------------------------------------------------

const ORIGIN = "https://finbotai.me";

class FakeCache {
  constructor() { this.entries = new Map(); }
  key(request) { return typeof request === "string" ? new URL(request, ORIGIN).href : request.url; }
  async match(request) { return this.entries.get(this.key(request)); }
  async put(request, response) { this.entries.set(this.key(request), response); }
  async keys() { return [...this.entries.keys()].map((url) => ({ url })); }
  async delete(request) { return this.entries.delete(this.key(request)); }
}

function response(body, ok = true) {
  return { body, ok, clone() { return response(body, ok); } };
}

async function loadWorker({ network }) {
  const listeners = {};
  const stores = new Map();
  const caches = {
    async open(name) { if (!stores.has(name)) stores.set(name, new FakeCache()); return stores.get(name); },
    async keys() { return [...stores.keys()]; },
    async delete(name) { return stores.delete(name); },
  };
  const fetched = [];
  const self = {
    location: new URL(`${ORIGIN}/sw.js`),
    registration: { scope: `${ORIGIN}/` },
    clients: { claim: async () => {} },
    skipWaiting: () => {},
    addEventListener: (type, fn) => { listeners[type] = fn; },
  };
  const fetch = async (request) => { fetched.push(request.url); return network(request); };
  vm.runInNewContext(await readFile(at("public/sw.js"), "utf8"), { self, caches, fetch, URL });
  const dispatch = async (request) => {
    let answered;
    listeners.fetch({ request, respondWith: (promise) => { answered = promise; } });
    return answered === undefined ? "not handled" : answered;
  };
  return { listeners, stores, caches, fetched, dispatch };
}

const get = (path, mode = "cors") => ({ method: "GET", mode, url: new URL(path, ORIGIN).href });

test("API calls, writes and other sites' requests are never touched", async () => {
  const worker = await loadWorker({ network: () => response("net") });
  assert.equal(await worker.dispatch(get("https://api.finbotai.me/agent-chat/stream")), "not handled");
  assert.equal(await worker.dispatch({ ...get("/assets/x.js"), method: "POST" }), "not handled");
  assert.equal(await worker.dispatch(get("/icon-192.png")), "not handled");
  assert.deepEqual(worker.fetched, []);
});

test("a page load asks the network first and falls back to the last shell offline", async () => {
  let online = true;
  const worker = await loadWorker({ network: () => (online ? response("v2 shell") : Promise.reject(new TypeError("offline"))) });
  assert.equal((await worker.dispatch(get("/", "navigate"))).body, "v2 shell");
  online = false;
  assert.equal((await worker.dispatch(get("/?from=home", "navigate"))).body, "v2 shell");
});

test("offline with no shell kept, the browser shows its own error", async () => {
  const worker = await loadWorker({ network: () => Promise.reject(new TypeError("offline")) });
  await assert.rejects(worker.dispatch(get("/", "navigate")), TypeError);
});

test("an error page from the server is shown but not kept as the offline shell", async () => {
  let page = response("good");
  const worker = await loadWorker({ network: () => page });
  await worker.dispatch(get("/", "navigate"));
  page = response("502", false);
  assert.equal((await worker.dispatch(get("/", "navigate"))).body, "502");
  assert.equal((await (await worker.caches.open("finbot-shell-v1")).match("/")).body, "good");
});

test("hashed build files come from the cache once fetched", async () => {
  const worker = await loadWorker({ network: (request) => (request.url.includes("missing") ? response("404", false) : response("code")) });
  assert.equal((await worker.dispatch(get("/assets/index-abc.js"))).body, "code");
  assert.equal((await worker.dispatch(get("/assets/index-abc.js"))).body, "code");
  assert.equal(worker.fetched.length, 1);
  await worker.dispatch(get("/assets/missing-1.js"));
  await worker.dispatch(get("/assets/missing-1.js"));
  assert.equal(worker.fetched.length, 3, "a failed file is not kept");
});

test("activation drops caches of older versions", async () => {
  const worker = await loadWorker({ network: () => response("x") });
  await worker.caches.open("finbot-assets-v0");
  await worker.caches.open("finbot-assets-v1");
  let done;
  worker.listeners.activate({ waitUntil: (promise) => { done = promise; } });
  await done;
  assert.deepEqual(await worker.caches.keys(), ["finbot-assets-v1"]);
});
