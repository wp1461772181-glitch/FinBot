import { useCallback, useEffect, useRef, useState } from "react";
import { getTeam, listTeams, type Room } from "./client";
import { acceptRoom, GRACE_READS, baselineSeen, isLive, listDelay, markSeen, mergeList, parseSeen, patchList, pollDelay, serializeSeen, singleFlight, type Seen } from "./team-page-model.mjs";

// How the /teams page reads the server: one read of the list and one of the open room at a time (never overlapping), the room polled
// about every second while a run works and every 10 s while the conversation is quiet, read again when the page shows or the network
// returns, and not at all while the page is hidden.  A response is used only if the route it was asked for is still open, no save happened
// since it began, and it is not older than what is shown.  A background read draws nothing unless something changed (the page re-renders
// only on a new copy of the room), so a draft in the composer is never touched by a poll.

export type RoomStatus = "loading" | "ready" | "missing" | "error";
/** `error`: the first read failed (nothing to show).  `stale`: a later read failed while the last good copy stays on screen. */
export type RoomView = { id: string; room: Room | null; status: RoomStatus; error: unknown; stale: unknown };

export const errorStatus = (error: unknown): number | undefined => {
  const status = (error as { status?: unknown } | null)?.status;
  return typeof status === "number" ? status : undefined;
};

export type TeamList = {
  /** null until the first read has answered. */
  teams: Room[] | null;
  error: unknown;
  loading: boolean;
  reload: () => void;
  /** A room just read or saved, put into the list (no read). */
  patch: (room: Room) => void;
};

/** The owner's groups.  `watch`: the list itself is on screen, so it is re-read while one of the groups runs. */
export function useTeamList(enabled: boolean, watch: boolean): TeamList {
  const [teams, setTeams] = useState<Room[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const teamsRef = useRef<Room[] | null>(null);
  const patched = useRef(new Set<string>());
  const control = useRef<{ load: () => void; plan: () => void } | null>(null);
  const watchRef = useRef(watch);
  watchRef.current = watch;

  const patch = useCallback((room: Room) => {
    patched.current.add(room.id);
    if (teamsRef.current === null) return;
    const next = patchList(teamsRef.current, room);
    if (next === teamsRef.current) return;
    teamsRef.current = next;
    setTeams(next);
  }, []);

  useEffect(() => {
    if (!enabled) return;
    let alive = true, timer = 0, failures = 0;
    let controller: AbortController | null = null;
    const gate = singleFlight();

    function plan() {
      window.clearTimeout(timer);
      if (!alive) return;
      const delay = watchRef.current ? listDelay(teamsRef.current, { hidden: document.hidden, failures }) : null;
      if (delay !== null) timer = window.setTimeout(() => load(), delay);
    }
    function load() {
      void gate.run(async () => {
        window.clearTimeout(timer);
        if (!alive) return;
        const request = new AbortController();
        controller = request;
        patched.current = new Set();
        setLoading(true);
        try {
          const incoming = await listTeams(request.signal);
          if (!alive) return;
          const next = mergeList(teamsRef.current, incoming, patched.current);
          teamsRef.current = next;
          failures = 0;
          setTeams(next);
          setError(null);
        } catch (cause) {
          if (!alive) return;
          failures += 1;
          setError(cause);
        } finally {
          if (alive) { setLoading(false); plan(); }
        }
      });
    }
    const onVisible = () => { if (document.hidden) window.clearTimeout(timer); else load(); };
    control.current = { load, plan };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("online", onVisible);
    load();
    return () => {
      alive = false;
      window.clearTimeout(timer);
      controller?.abort();
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("online", onVisible);
      control.current = null;
    };
  }, [enabled]);

  // The list scrolls into view (or out of it): start or stop its polling.
  useEffect(() => { control.current?.plan(); }, [watch]);

  const reload = useCallback(() => { control.current?.load(); }, []);
  return { teams, error, loading, reload, patch };
}

export type TeamSync = {
  view: RoomView;
  /** A save is under way (one at a time): every action of the page is held meanwhile, drafts are kept. */
  busy: boolean;
  /** A read is under way. */
  reading: boolean;
  /** The last save that failed (cleared by the next save, a new route or `clearActionError`). */
  actionError: unknown;
  clearActionError: () => void;
  refresh: () => void;
  /** Run one save: resolves to the room it returned, or null when it failed or another save was under way.  `detached`: the result is another room than the open one. */
  act: (call: () => Promise<Room>, options?: { detached?: boolean }) => Promise<Room | null>;
  /** The newest copy of the open room (read at the moment of a click, not at the last render). */
  latest: () => Room | null;
};

type Session = { alive: boolean; plan: () => void; load: () => void; apply: (room: Room) => void };

/**
 * The open room (`teamId`, "" for none).  `onRoom` hears every copy that was taken (a read or a save), for the list's sake.  A route change,
 * like leaving the page, ends the session: its timer is cleared, its request aborted, and whatever it still receives is dropped.
 */
export function useTeamRoom(teamId: string, onRoom: (room: Room) => void): TeamSync {
  const [state, setState] = useState<RoomView>({ id: "", room: null, status: "loading", error: null, stale: null });
  const [busy, setBusy] = useState(false);
  const [reading, setReading] = useState(false);
  const [actionError, setActionError] = useState<unknown>(null);
  const roomRef = useRef<Room | null>(null);
  const epoch = useRef(0);
  const mutating = useRef(0);
  const grace = useRef(0);
  const manual = useRef(false);
  const session = useRef<Session | null>(null);
  const onRoomRef = useRef(onRoom);
  onRoomRef.current = onRoom;

  useEffect(() => {
    roomRef.current = null;
    grace.current = 0;
    manual.current = false;
    setActionError(null);
    setReading(false);
    if (!teamId) { session.current = null; return; }
    setState({ id: teamId, room: null, status: "loading", error: null, stale: null });
    let failures = 0, timer = 0;
    let controller: AbortController | null = null;
    const gate = singleFlight();
    const me: Session = { alive: true, plan, load, apply };
    session.current = me;

    function apply(incoming: Room) {
      const before = roomRef.current;
      const next = acceptRoom(before, incoming) as Room;
      roomRef.current = next;
      setState((s) => s.id === teamId && s.room === next && s.status === "ready" && s.error === null && s.stale === null ? s : { id: teamId, room: next, status: "ready", error: null, stale: null });
      if (next !== before) onRoomRef.current(next);
    }
    function plan() {
      window.clearTimeout(timer);
      if (!me.alive) return;
      const delay = pollDelay(roomRef.current, { hidden: document.hidden, failures, grace: grace.current });
      if (delay !== null) timer = window.setTimeout(() => load(), delay);
    }
    function load() {
      void gate.run(async () => {
        window.clearTimeout(timer);
        if (!me.alive) return;
        const seen = epoch.current;
        const request = new AbortController();
        controller = request;
        // Only a read the reader asked for (or the first one) shows as "reading": a background poll must not re-render the page twice a second.
        const visible = manual.current || roomRef.current === null;
        if (visible) setReading(true);
        try {
          const incoming = await getTeam(teamId, request.signal);
          if (!me.alive) return;
          // A save began or ended since this read started: it may predate the save, so it is dropped (the next read is already planned).
          if (seen !== epoch.current || mutating.current > 0) return;
          failures = 0;
          apply(incoming);
          if (grace.current > 0 && !isLive(incoming)) grace.current -= 1;
        } catch (cause) {
          if (!me.alive) return;
          if (errorStatus(cause) === 404) {
            roomRef.current = null; failures = 0;
            setState({ id: teamId, room: null, status: "missing", error: cause, stale: null });
            return;
          }
          failures += 1;
          setState((s) => s.id !== teamId ? s : s.room ? { ...s, stale: cause } : { ...s, status: "error", error: cause });
        } finally {
          if (me.alive) { if (visible || manual.current) setReading(false); manual.current = false; plan(); }
        }
      });
    }
    const onVisible = () => { if (document.hidden) window.clearTimeout(timer); else load(); };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("online", onVisible);
    load();
    return () => {
      me.alive = false;
      window.clearTimeout(timer);
      controller?.abort();
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("online", onVisible);
      if (session.current === me) session.current = null;
    };
  }, [teamId]);

  const act = useCallback(async (call: () => Promise<Room>, options: { detached?: boolean } = {}): Promise<Room | null> => {
    if (mutating.current > 0) return null;
    const me = session.current;
    let conflict = false;
    mutating.current += 1; epoch.current += 1;
    setBusy(true); setActionError(null);
    try {
      const result = await call();
      // A detached save (a new group made while another is open) is not the open room: only the list hears of it.
      if (me?.alive && !options.detached) { grace.current = GRACE_READS; me.apply(result); } else onRoomRef.current(result);
      return result;
    } catch (cause) {
      if (me === session.current) { setActionError(cause); conflict = !options.detached && errorStatus(cause) === 409; }
      return null;
    } finally {
      mutating.current -= 1; epoch.current += 1;
      setBusy(mutating.current > 0);
      if (me?.alive) { if (conflict) me.load(); else me.plan(); }
    }
  }, []);

  const refresh = useCallback(() => { manual.current = true; session.current?.load(); }, []);
  const clearActionError = useCallback(() => setActionError(null), []);
  const latest = useCallback(() => roomRef.current, []);
  const view: RoomView = teamId && state.id === teamId ? state : { id: teamId, room: null, status: "loading", error: null, stale: null };
  return { view, busy, reading, actionError, clearActionError, refresh, act, latest };
}


const SEEN_KEY = "finbot.teams.seen";

function readSeen(): Seen {
  try { return parseSeen(window.localStorage.getItem(SEEN_KEY)); } catch { return {}; }
}

export type TeamSeen = {
  seen: Seen;
  /**
   * The reader has seen this group up to this time (ISO).  Never goes back.  It is kept without a re-render (the open group is marked at every
   * poll while a run works); `flush` brings the state up to date when the list or the group menu needs it.
   */
  mark: (id: string, stamp: string) => void;
  /** Groups met for the first time count as seen: a first visit is not "new activity". */
  baseline: (rooms: readonly { id: string; updated_at: string }[]) => void;
  flush: () => void;
};

/** When the reader last looked at each group, kept in this browser only (ids and times, nothing of the talk), for the unread dots. */
export function useTeamSeen(): TeamSeen {
  const [seen, setSeen] = useState<Seen>(readSeen);
  const ref = useRef(seen);
  const commit = useCallback((next: Seen, render: boolean) => {
    if (next !== ref.current) {
      ref.current = next;
      try { window.localStorage.setItem(SEEN_KEY, serializeSeen(next)); } catch { /* storage full or blocked: the dots just reset next time */ }
    }
    if (render) setSeen(ref.current);
  }, []);
  const mark = useCallback((id: string, stamp: string) => commit(markSeen(ref.current, id, stamp), false), [commit]);
  const baseline = useCallback((rooms: readonly { id: string; updated_at: string }[]) => commit(baselineSeen(ref.current, rooms), true), [commit]);
  const flush = useCallback(() => setSeen(ref.current), []);
  return { seen, mark, baseline, flush };
}
