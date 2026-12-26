// The files waiting in the composers, one list per bot line, and the "edit this question" prefill.  Pure: the upload, the withdraw and the
// identity of the signed-in owner come in as functions.  A different owner (another login) never sees or touches the lists of the one before.
//
// With `slots` (draft-slots.mjs) the lists are also kept in the browser, per owner and line, so a reload brings them back: only file references
// (name, size and the safe metadata of the uploaded file), never file contents.  What a reload finds is judged on the way back in:
//   - an upload that was still running is "interrupted" (the file never arrived as far as this page knows);
//   - an uploaded file older than 24 hours is "expired" (the server drops files no message has used by then);
//   - an uploaded file younger than that is "ready" again, and is not uploaded a second time.
// An interrupted or expired file stays in its line until the reader adds the file again or dismisses it (`dismissLost`): the composer holds
// the send back meanwhile.  Failed uploads are not kept (their error was shown; they never blocked a send).
//
// The module, not the composer, runs each upload: a file that finishes after its composer was left (another bot was opened) lands in
// its own line's list, and a file removed while it was still uploading is withdrawn the moment it arrives.  Files carried over from an
// earlier message (`reused`) are that message's own: taking one off the draft never withdraws it, and they do not expire.
import { parseJson } from "./draft-slots.mjs";

const NONE = Object.freeze([]);
/** How long the server keeps an uploaded file no message has used. */
export const UNBOUND_TTL_MS = 24 * 60 * 60 * 1000;

/** A file that needs the reader's decision before sending (interrupted or expired). */
export const isLostFile = file => file.state === "interrupted" || file.state === "expired";
const counts = file => file.state === "uploading" || file.state === "ready";
const num = value => (typeof value === "number" && Number.isFinite(value) ? value : 0);
const str = value => (typeof value === "string" ? value : "");

/** The known fields of an uploaded file's metadata (nothing else is stored), or null when it is not one. */
export function cleanItem(value) {
  if (!value || typeof value !== "object" || typeof value.id !== "string" || !value.id || typeof value.filename !== "string") return null;
  const image = value.image && typeof value.image === "object" ? { width: num(value.image.width), height: num(value.image.height) } : undefined;
  return {
    id: value.id, handle: str(value.handle), filename: value.filename, kind: str(value.kind), kind_label: str(value.kind_label), media_type: str(value.media_type),
    size: num(value.size), chars: num(value.chars), origin: str(value.origin),
    ...(typeof value.turn_id === "string" ? { turn_id: value.turn_id } : {}), ...(typeof value.pages === "number" ? { pages: num(value.pages) } : {}),
    ...(Array.isArray(value.sheets) ? { sheets: value.sheets.filter(s => typeof s === "string") } : {}), ...(typeof value.note === "string" ? { note: value.note } : {}),
    ...(image ? { image } : {}),
  };
}

/** The line's list as stored: references only; failed uploads are not kept. */
export function encodeFiles(list) {
  const kept = list.filter(f => f.state !== "failed").map(f => ({
    key: f.key, name: f.name, size: f.size, state: f.state,
    ...(f.state === "ready" && f.item ? { item: f.item } : {}), ...(f.at ? { at: f.at } : {}), ...(f.reused ? { reused: true } : {}),
  }));
  return kept.length ? JSON.stringify({ v: 1, files: kept }) : "";
}

/** A stored list as the page sees it now (see the header): corrupt entries are skipped, never trusted; no more than `max` files of each kind. */
export function restoreFiles(raw, { now = Date.now(), max = 5 } = {}) {
  const data = parseJson(raw);
  if (!data || data.v !== 1 || !Array.isArray(data.files)) return [];
  const out = [], seen = new Set();
  for (const entry of data.files) {
    if (!entry || typeof entry.key !== "string" || typeof entry.name !== "string" || !Number.isFinite(entry.size) || seen.has(entry.key)) continue;
    seen.add(entry.key);
    const base = { key: entry.key, name: entry.name, size: entry.size };
    if (entry.state === "ready") {
      const item = cleanItem(entry.item), reused = entry.reused === true;
      if (!item) out.push({ ...base, state: "interrupted" });
      else if (!reused && !(now - entry.at < UNBOUND_TTL_MS)) out.push({ ...base, state: "expired" });
      else out.push({ ...base, state: "ready", item, ...(reused ? { reused: true } : { at: entry.at }) });
    } else if (entry.state === "uploading" || entry.state === "interrupted") out.push({ ...base, state: "interrupted" });
    else if (entry.state === "expired") out.push({ ...base, state: "expired" });
  }
  let live = 0, lost = 0;
  return out.filter(f => (counts(f) ? ++live : ++lost) <= max);
}

export function createAttachmentDrafts({ upload, withdraw, owner = () => "", max = 5, slots, now = Date.now }) {
  let state = { owner: owner(), epoch: 0, lines: new Map(), raws: new Map() };
  let counter = 0;
  // Files are named per tab when they are stored, so two tabs never mistake each other's files for their own.
  const nonce = slots ? `${now().toString(36)}${Math.random().toString(36).slice(2, 6)}-` : "";
  const nextKey = () => `f${nonce}${++counter}`;
  const inflight = new Set();   // the keys this page is uploading right now
  const listeners = new Set();
  const notify = () => listeners.forEach(fn => fn());
  const slot = line => `files:${line}`;

  // Every write starts here: a changed owner starts over with empty lists (their files are not ours to withdraw).
  function current() {
    const who = owner();
    if (state.owner !== who) state = { owner: who, epoch: state.epoch + 1, lines: new Map(), raws: new Map() };
    return state;
  }
  function setLine(line, list) {
    const lines = new Map(state.lines);
    if (list.length) lines.set(line, list); else lines.delete(line);
    state = { ...state, lines };
  }
  // Bring a line in step with the storage when it holds something we have not seen (first read, or another tab wrote it).  The files this page is
  // uploading and its failed ones are kept as they are; everything else follows the storage.  True when the storage had news.
  function sync(line) {
    if (!slots) return false;
    const raw = slots.get(slot(line)) ?? "";
    if (state.raws.get(line) === raw) return false;
    state.raws.set(line, raw);
    const local = state.lines.get(line) ?? NONE;
    const stored = restoreFiles(raw, { now: now(), max }).map(f => (inflight.has(f.key) ? local.find(l => l.key === f.key) ?? f : f));
    const extra = local.filter(f => (f.state === "failed" || inflight.has(f.key)) && !stored.some(s => s.key === f.key));
    if (stored.length || local.length) setLine(line, [...stored, ...extra]);
    return true;
  }
  function put(line, list) {
    setLine(line, list);
    if (slots) { slots.set(slot(line), encodeFiles(list)); state.raws.set(line, slots.get(slot(line)) ?? ""); }   // what the storage really holds: a refused write is not another tab's news
    notify();
  }
  /** The files of one line (the same array until it changes). */
  function files(line) {
    if (owner() !== state.owner) current();
    if (!state.raws.has(line)) sync(line);
    return state.lines.get(line) ?? NONE;
  }
  function open(line) { current(); sync(line); return state.lines.get(line) ?? NONE; }
  function patch(line, epoch, key, change) {
    if (current().epoch !== epoch) return false;
    const list = open(line);
    if (!list.some(f => f.key === key)) return false;
    put(line, list.map(f => f.key === key ? { ...f, ...change } : f));
    return true;
  }

  /** Add a file to a line and upload it.  `refused` (a sentence) adds it as failed with no upload; `onFail(message)` hears an upload that failed.
   *  Adding a file again settles an interrupted or expired entry of the same name. */
  function add(line, file, { refused = "", fallback = "", onFail } = {}) {
    const { epoch } = current(), key = nextKey();
    const rest = open(line).filter(f => !(isLostFile(f) && f.name === file.name));
    put(line, [...rest, { key, name: file.name, size: file.size, state: refused ? "failed" : "uploading", ...(refused ? { error: refused } : {}) }]);
    if (refused) return key;
    inflight.add(key);
    upload(file).then(item => {
      // gone from its list (taken off while it uploaded): take it back from the server, unless the owner has changed meanwhile
      if (!patch(line, epoch, key, { state: "ready", item, at: now() }) && state.epoch === epoch) void withdraw(item.id);
      inflight.delete(key);
    }, error => {
      const message = error instanceof Error && error.message ? error.message : fallback;
      if (patch(line, epoch, key, { state: "failed", error: message })) onFail?.(message);
      inflight.delete(key);
    });
    return key;
  }
  /** Take one file off a line.  An uploaded one is withdrawn (not a carried-over one); an uploading one is withdrawn when it arrives. */
  function remove(line, key) {
    const list = open(line), file = list.find(f => f.key === key);
    if (!file) return;
    if (file.item && !file.reused) void withdraw(file.item.id);
    put(line, list.filter(f => f.key !== key));
  }
  /** The message went out with these files (by key): they leave the line without being withdrawn, they belong to the message now.  Others stay. */
  function release(line, keys) {
    const list = open(line), sent = new Set(keys);
    if (list.some(f => sent.has(f.key))) put(line, list.filter(f => !sent.has(f.key)));
  }
  /** Put the files of an earlier message in a line, as they are (no upload).  Files already there are not doubled; those over the limit are counted. */
  function reuse(line, items) {
    const list = open(line), have = new Set(list.filter(f => f.item).map(f => f.item.id));
    const wanted = (items ?? []).filter(item => item?.id && !have.has(item.id));
    const taken = wanted.slice(0, Math.max(0, max - list.filter(counts).length));
    if (taken.length) put(line, [...list, ...taken.map(item => ({ key: nextKey(), name: item.filename, size: item.size, state: "ready", item, reused: true }))]);
    return { added: taken.length, skipped: wanted.length - taken.length };
  }
  /** The reader lets go of the interrupted and expired files of a line. */
  function dismissLost(line) {
    const list = open(line);
    if (list.some(isLostFile)) put(line, list.filter(f => !isLostFile(f)));
  }
  /** Check a line just before a send: a file that has grown too old while the page stayed open becomes "expired".  True when the line still holds files that need a decision. */
  function settle(line) {
    const list = open(line), at = now();
    const old = f => f.state === "ready" && !f.reused && !(at - f.at < UNBOUND_TTL_MS);
    if (list.some(old)) put(line, list.map(f => (old(f) ? { key: f.key, name: f.name, size: f.size, state: "expired" } : f)));
    return (state.lines.get(line) ?? NONE).some(isLostFile);
  }
  /** Take in what the storage holds now (another tab wrote it, or the login changed). */
  function refresh() {
    const before = state;
    current();
    let changed = state !== before;
    for (const line of [...state.raws.keys()]) if (sync(line)) changed = true;
    if (changed) notify();
  }
  function subscribe(fn) { listeners.add(fn); return () => { listeners.delete(fn); }; }

  return { files, add, remove, release, reuse, dismissLost, settle, refresh, subscribe };
}

/**
 * Edit a question: its words go into the draft box and its files into the line, to be sent as a new message (the history is not touched, and
 * nothing is replayed).  Unsent words of the draft are not overwritten unless `ask()` says yes; files already in the line stay.
 * Returns { done, added, skipped }: `done` false when the reader kept the draft.
 */
export async function editQuestion({ drafts, line, message, draft, setDraft, ask }) {
  const text = typeof message?.content === "string" ? message.content : "";
  if (draft.trim() && draft.trim() !== text.trim() && !(await ask())) return { done: false, added: 0, skipped: 0 };
  setDraft(text);
  return { done: true, ...drafts.reuse(line, message?.attachments) };
}
