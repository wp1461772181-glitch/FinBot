// Which unsent drafts (text, quotes, file references) of a personal login the browser refused to store (full or blocked storage).  Each slot that
// failed stays listed until a later write of that same slot succeeds.  The page keeps working from memory; this only lets the composer say so.
// Listeners are told in a microtask, so a write made during a render never updates another component in that render.
export function createDraftWarning() {
  const failed = new Set();
  const listeners = new Set();
  let queued = false;
  const notify = () => {
    if (queued) return;
    queued = true;
    queueMicrotask(() => { queued = false; listeners.forEach(fn => fn()); });
  };
  return {
    /** Record the result of one write of `slot` (a name like "quotes" or "text:bot:1"). */
    report(slot, ok) { if (ok ? failed.delete(slot) : !failed.has(slot) && failed.add(slot)) notify(); },
    /** True while some slot's last write failed. */
    active: () => failed.size > 0,
    subscribe(fn) { listeners.add(fn); return () => { listeners.delete(fn); }; },
  };
}

export const draftWarning = createDraftWarning();
