// Watches the background turns of the lines that are not on screen.  The live poll in the provider reads only the open conversation; without this a turn sent
// to the background from another line would finish unnoticed.  When such a turn's result lands (or its wait runs out) the line is reported settled once.
import { useEffect, useRef } from "react";
import { pollDelay } from "../../chat-sync.mjs";
import { backgroundTargets, targetsKey, type BackgroundTarget } from "../../chat-turn-actions.mjs";
import type { Background } from "../../chat-detached.mjs";

type LineEntry = readonly [string, { background?: Background | null; conversationId?: string | null }];
type Deps = {
  entries: ReadonlyArray<LineEntry>;
  activeLine: string;
  /** One read of the conversation's newest page into the line (the provider's `syncLine`). */
  sync: (line: string, conversationId: string, signal: AbortSignal, live: () => boolean) => Promise<string>;
  /** The line's background turn is over. */
  onSettled: (line: string) => void;
};

export function useBackgroundWatch(deps: Deps) {
  const latest = useRef(deps); latest.current = deps;
  const targets = backgroundTargets(deps.entries, deps.activeLine), key = targetsKey(targets);
  useEffect(() => {
    const stops = targets.map(target => watch(target, latest));
    return () => stops.forEach(stop => stop());
  }, [key]); // eslint-disable-line react-hooks/exhaustive-deps
}

function watch({ line, conversationId }: BackgroundTarget, latest: { current: Deps }) {
  let timer = 0, failures = 0, stopped = false, controller: AbortController | null = null;
  const schedule = () => { if (!stopped) timer = window.setTimeout(() => void tick(), pollDelay({ hidden: document.visibilityState === "hidden", failures })); };
  async function tick() {
    if (stopped) return;
    const request = new AbortController(); controller = request;
    const live = () => !stopped && !request.signal.aborted;
    try {
      const result = await latest.current.sync(line, conversationId, request.signal, live);
      if (!live()) return;
      if (result === "ok") failures = 0; else if (result === "failed") failures += 1;
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      failures += 1;
    }
    const entry = latest.current.entries.find(([name]) => name === line)?.[1];
    if (!entry?.background || entry.background.conversationId !== conversationId) { stopped = true; latest.current.onSettled(line); return; }
    schedule();
  }
  schedule();
  return () => { stopped = true; window.clearTimeout(timer); controller?.abort(); };
}
