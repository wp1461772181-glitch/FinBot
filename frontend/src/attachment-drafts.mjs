// The files waiting in the composers, one list per bot line, and the "edit this question" prefill.  Pure: the upload, the withdraw and the
// identity of the signed-in owner come in as functions.  Nothing is written to storage: the lists live in memory only, and a different
// owner (another login) never sees or touches the lists of the one before.
//
// The module, not the composer, runs each upload: a file that finishes after its composer was left (another bot was opened) lands in
// its own line's list, and a file removed while it was still uploading is withdrawn the moment it arrives.  Files carried over from an
// earlier message (`reused`) are that message's own: taking one off the draft never withdraws it.
const NONE = Object.freeze([]);

export function createAttachmentDrafts({ upload, withdraw, owner = () => "", max = 5 }) {
  let state = { owner: owner(), epoch: 0, lines: new Map() };
  let counter = 0;
  const listeners = new Set();

  // Every write starts here: a changed owner starts over with empty lists (their files are not ours to withdraw).
  function current() {
    const who = owner();
    if (state.owner !== who) state = { owner: who, epoch: state.epoch + 1, lines: new Map() };
    return state;
  }
  function put(line, list) {
    const lines = new Map(state.lines);
    if (list.length) lines.set(line, list); else lines.delete(line);
    state = { ...state, lines };
    listeners.forEach(fn => fn());
  }
  /** The files of one line (the same array until it changes; a stale owner's lists read as empty). */
  function files(line) { return owner() === state.owner ? state.lines.get(line) ?? NONE : NONE; }
  function patch(line, epoch, key, change) {
    if (current().epoch !== epoch) return false;
    const list = state.lines.get(line);
    if (!list?.some(f => f.key === key)) return false;
    put(line, list.map(f => f.key === key ? { ...f, ...change } : f));
    return true;
  }

  /** Add a file to a line and upload it.  `refused` (a sentence) adds it as failed with no upload; `onFail(message)` hears an upload that failed. */
  function add(line, file, { refused = "", fallback = "", onFail } = {}) {
    const { epoch } = current();
    const key = `f${++counter}`;
    put(line, [...files(line), { key, name: file.name, size: file.size, state: refused ? "failed" : "uploading", ...(refused ? { error: refused } : {}) }]);
    if (refused) return key;
    upload(file).then(item => {
      // gone from its list (taken off while it uploaded): take it back from the server, unless the owner has changed meanwhile
      if (!patch(line, epoch, key, { state: "ready", item }) && state.epoch === epoch) void withdraw(item.id);
    }, error => {
      const message = error instanceof Error && error.message ? error.message : fallback;
      if (patch(line, epoch, key, { state: "failed", error: message })) onFail?.(message);
    });
    return key;
  }
  /** Take one file off a line.  An uploaded one is withdrawn (not a carried-over one); an uploading one is withdrawn when it arrives. */
  function remove(line, key) {
    current();
    const list = state.lines.get(line) ?? NONE, file = list.find(f => f.key === key);
    if (!file) return;
    if (file.item && !file.reused) void withdraw(file.item.id);
    put(line, list.filter(f => f.key !== key));
  }
  /** The message went out with these files (by key): they leave the line without being withdrawn, they belong to the message now. */
  function release(line, keys) {
    current();
    const list = state.lines.get(line) ?? NONE, sent = new Set(keys);
    if (list.some(f => sent.has(f.key))) put(line, list.filter(f => !sent.has(f.key)));
  }
  /** Put the files of an earlier message in a line, as they are (no upload).  Files already there are not doubled; those over the limit are counted. */
  function reuse(line, items) {
    current();
    const list = files(line), have = new Set(list.filter(f => f.item).map(f => f.item.id));
    const wanted = (items ?? []).filter(item => item?.id && !have.has(item.id));
    const taken = wanted.slice(0, Math.max(0, max - list.filter(f => f.state !== "failed").length));
    if (taken.length) put(line, [...list, ...taken.map(item => ({ key: `f${++counter}`, name: item.filename, size: item.size, state: "ready", item, reused: true }))]);
    return { added: taken.length, skipped: wanted.length - taken.length };
  }
  function subscribe(fn) { listeners.add(fn); return () => { listeners.delete(fn); }; }

  return { files, add, remove, release, reuse, subscribe };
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
