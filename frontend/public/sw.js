// FinBot's service worker: what makes the site an installable app that still opens without a network.
//
// It only ever touches this site's own GET requests.  The backend lives on another origin (VITE_API_BASE_URL), so chat, streaming
// and every other API call go straight to the network as before: nothing the server says is ever answered from a cache.
//
//   - A page load (navigation) asks the network first, so a new deploy shows at once; the copy it keeps is only for when the
//     network is down, when the app opens on its last page shell instead of the browser's offline screen.
//   - Built files under assets/ carry a content hash in their name, so a cached one can never be stale: those come from the
//     cache when there, else from the network (and are kept, the oldest dropped past ASSET_LIMIT).
//   - Everything else (icons, the manifest, this file) is left to the browser.
const SHELL = "finbot-shell-v1";
const ASSETS = "finbot-assets-v1";
const KEEP = [SHELL, ASSETS];
const ASSET_LIMIT = 300;

self.addEventListener("install", () => self.skipWaiting());

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const name of await caches.keys()) if (!KEEP.includes(name)) await caches.delete(name);
    await self.clients.claim();
  })());
});

function scopePath() {
  return new URL(self.registration.scope).pathname;
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (request.mode === "navigate") {
    event.respondWith(navigation(request));
    return;
  }
  if (url.pathname.startsWith(scopePath() + "assets/")) event.respondWith(asset(request));
});

async function navigation(request) {
  const cache = await caches.open(SHELL);
  try {
    const response = await fetch(request);
    // One shell is kept, under the scope's own address: the app routes by #hash, so every page load is the same document.
    if (response.ok) await cache.put(scopePath(), response.clone());
    return response;
  } catch (error) {
    const kept = await cache.match(scopePath());
    if (kept) return kept;
    throw error;
  }
}

async function asset(request) {
  const cache = await caches.open(ASSETS);
  const kept = await cache.match(request);
  if (kept) return kept;
  const response = await fetch(request);
  if (response.ok) {
    await cache.put(request, response.clone());
    const keys = await cache.keys();
    for (const old of keys.slice(0, Math.max(0, keys.length - ASSET_LIMIT))) await cache.delete(old);
  }
  return response;
}
