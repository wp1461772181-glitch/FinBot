// Registers public/sw.js, the service worker that makes the site installable and lets it open offline.  Only a built site gets
// it: under the dev server it would keep old modules around between edits.  A browser without service workers, or a failed
// registration, leaves the site exactly as it was (the app never depends on it).
export function registerServiceWorker({ production, base, navigator = globalThis.navigator, target = globalThis.window } = {}) {
  if (!production || !navigator?.serviceWorker || !target?.addEventListener) return false;
  const register = () => { navigator.serviceWorker.register(`${base}sw.js`, { scope: base }).catch(() => {}); };
  // After load, so the first screen's own requests go first.
  if (target.document?.readyState === "complete") register();
  else target.addEventListener("load", register, { once: true });
  return true;
}
