import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { getPortfolio } from "../../api/portfolio-ledger";
import { listProfileItems } from "../../api/memory";
import { listAgentTasks } from "../../api/tasks";
import { formatDateTime, useLocale } from "../../i18n";
import type { WorkspaceKind } from "../../workspace-view.mjs";
import { useChat } from "../chat/ChatSessionProvider";
import { createDeskStore, deskKey, deskRows, loginKey, slimItems, slimPositions } from "./desk-data.mjs";

export type DeskRow = { id: string; title: string; detail: string; meta: string; badge?: string; tone?: "positive" | "negative" | "neutral" };

// One store for the page: cards of the history, an inline card and the panel read the same request.  It is memory only, never written to a storage.
const store = createDeskStore();

const readLogin = () => { try { return loginKey(window.localStorage); } catch { return ""; } };

// Routines are all of the owner's tasks (not one bot's), portfolio only the positions (no transactions), memory only active items; the bot's scope is applied when rows are made.
const LOADERS: Record<WorkspaceKind, (signal: AbortSignal) => Promise<unknown>> = {
  routines: (signal) => listAgentTasks(signal),
  portfolio: async (signal) => slimPositions(await getPortfolio(signal)),
  memory: async (signal) => slimItems((await listProfileItems(signal)).items),
};

type Read = { key: string; raw: unknown; asOf: string; error: boolean; loading: boolean };

/**
 * The live rows of one view.  Nothing is read while `enabled` is false.  Read again on 刷新 (`refresh`), when the window gets focus back and after the chat
 * settles.  What a read of another login (or another kind) left is never shown: the key of the reader's login is part of every read.  `error` is also true
 * for a reader who is not signed in (these views are the owner's).
 */
export function useDeskData(kind: WorkspaceKind, botId: string | null, enabled: boolean): { rows: DeskRow[]; loading: boolean; error: boolean; asOf: string; refresh: () => void } {
  const { t, locale } = useLocale();
  const chatState = useChat().state;
  const login = readLogin();
  const key = deskKey(login, kind);
  const [read, setRead] = useState<Read>({ key, raw: null, asOf: "", error: false, loading: enabled });
  const controller = useRef<AbortController | null>(null);
  const live = useRef({ kind, enabled });
  live.current = { kind, enabled };

  const run: (force: boolean) => void = useCallback((force: boolean) => {
    controller.current?.abort();
    const mine = new AbortController();
    controller.current = mine;
    const who = readLogin();
    const at = deskKey(who, live.current.kind);
    if (!who) { setRead({ key: at, raw: null, asOf: "", error: true, loading: false }); return; }
    store.retain(who);
    setRead((previous) => previous.key === at ? { ...previous, loading: true } : { key: at, raw: null, asOf: "", error: false, loading: true });
    store.read(at, LOADERS[live.current.kind], { force, signal: mine.signal }).then((result) => {
      if (mine.signal.aborted) return;
      // The login changed while the request was out: what came back is not this reader's.
      if (readLogin() !== who) { run(true); return; }
      setRead({ key: at, raw: result.raw, asOf: result.asOf, error: false, loading: false });
    }, () => {
      if (mine.signal.aborted) return;
      setRead({ key: at, raw: null, asOf: "", error: true, loading: false });
    });
  }, []);

  useEffect(() => {
    if (!enabled) return;
    run(false);
    return () => controller.current?.abort();
  }, [enabled, key, run]);

  // Back to the window (or tab): read again (the store reuses a read that is a few seconds old).
  useEffect(() => {
    if (!enabled) return;
    const back = () => { if (document.visibilityState !== "hidden") run(false); };
    window.addEventListener("focus", back);
    document.addEventListener("visibilitychange", back);
    return () => { window.removeEventListener("focus", back); document.removeEventListener("visibilitychange", back); };
  }, [enabled, run]);

  // The chat just finished a turn (it may have changed a task, a position or a memory): everything read before is stale.
  const wasSending = useRef(chatState === "sending");
  useEffect(() => {
    const settled = wasSending.current && chatState !== "sending";
    wasSending.current = chatState === "sending";
    if (!settled || !enabled) return;
    store.invalidate();
    run(true);
  }, [chatState, enabled, run]);

  useEffect(() => () => controller.current?.abort(), []);

  const refresh = useCallback(() => { if (live.current.enabled) run(true); }, [run]);
  const mine = read.key === key;
  const rows = useMemo<DeskRow[]>(
    () => mine && !read.error ? deskRows(kind, read.raw, { botId, t, locale, when: (iso: string) => formatDateTime(iso, locale) }) : [],
    [mine, read.error, read.raw, kind, botId, t, locale],
  );
  return {
    rows,
    loading: enabled && (!mine || read.loading),
    error: mine ? read.error : !login,
    asOf: mine && !read.error ? read.asOf : "",
    refresh,
  };
}
