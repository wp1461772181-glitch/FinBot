// The research actions under an answer, as pure functions: the drafts they start, how a draft is placed next to what the owner already typed, the
// short-lived in-memory handoff from another page to the default bot's composer, and the ticker a note is pinned to.  Nothing here sends anything.

/** The composer's limit (its textarea's maxLength). */
export const MAX_DRAFT = 4000;
/** A handoff nobody picked up (the chat page never opened) is dropped after this long, so it cannot land in a composer much later. */
export const HANDOFF_TTL_MS = 60_000;

/**
 * The four actions that write a draft.  The answer itself goes along as a reply quote (the page adds it), so the draft points at "the quoted answer".
 * `label` and `prompt` are Chinese source strings for t().
 */
export const RESEARCH_ACTIONS = Object.freeze([
  { id: "deeper", label: "继续深入", prompt: "请继续深入上面引用的回答：关键结论各靠什么依据，哪些地方还不确定？尽量给出有来源的证据（财报、公告或可打开的链接）。" },
  { id: "counter", label: "寻找反方证据", prompt: "请为上面引用的回答找反方证据：哪些事实或数据不支持这个结论？请给出有来源的证据，并说明每条有多可靠。" },
  { id: "track", label: "持续跟踪", prompt: "我想持续跟踪上面引用的回答里的判断。请先列出你打算盯的前提、会让判断不成立的信号和检查频率，等我确认后再开始，不要直接设置。" },
  { id: "compare", label: "与上次判断比较", prompt: "请把上面引用的回答和你之前对这家公司的判断比较：哪些结论变了，哪些没变，原因是什么？请给出有来源的证据。" },
]);

/**
 * Put `prompt` into the composer text `current` without losing what the owner wrote.
 *  - "set": the box was empty; the prompt is the draft.
 *  - "append": the prompt follows the owner's text after a blank line.
 *  - "same": the prompt is already in the box; nothing changes.
 *  - "long": it does not fit after the owner's text.  `text` is the prompt alone, to be used only if the owner chooses to replace the box.
 * A prompt longer than `max` is cut to it (only the prompts of this app can be that long).
 */
export function placeDraft(current, prompt, max = MAX_DRAFT) {
  const old = typeof current === "string" ? current : "";
  const text = typeof prompt === "string" ? prompt.trim().slice(0, max) : "";
  if (!text) return { kind: "same", text: old };
  if (!old.trim()) return { kind: "set", text };
  if (old.includes(text)) return { kind: "same", text: old };
  const joined = `${old.trimEnd()}\n\n${text}`;
  return joined.length <= max ? { kind: "append", text: joined } : { kind: "long", text };
}

/**
 * One draft waiting for the default bot's composer.  Kept in memory only (never in the address or in storage); it belongs to the login that put it
 * there (`owner()`), so another login never receives it, and it expires.  `take` hands it out once.
 */
export function createDraftInbox({ owner = () => "", now = () => Date.now(), ttl = HANDOFF_TTL_MS } = {}) {
  let pending = null, version = 0;
  const listeners = new Set();
  const changed = () => { version += 1; for (const listener of [...listeners]) listener(); };
  return {
    /** False when there is nothing to hand over.  A newer draft replaces one nobody has taken yet. */
    put(prompt) {
      const text = typeof prompt === "string" ? prompt.trim() : "";
      if (!text) return false;
      pending = { text, owner: owner(), at: now() };
      changed();
      return true;
    },
    take() {
      const item = pending;
      pending = null;
      return item && item.owner === owner() && now() - item.at <= ttl ? item.text : null;
    },
    clear() { pending = null; },
    subscribe(listener) { listeners.add(listener); return () => { listeners.delete(listener); }; },
    version: () => version,
  };
}

const TICKER = /^[A-Z]{1,5}(?:[.-][A-Z]{1,2})?$/;

/** A stock code as typed (any case, spaces around): the upper-case code, or "" when it is not one. */
export function normalizeTicker(value) {
  const clean = typeof value === "string" ? value.trim().toUpperCase() : "";
  return TICKER.test(clean) ? clean : "";
}

/** The first of the candidates that is a usable code, or "" (the company the page or the bot already has in mind). */
export function firstTicker(...candidates) {
  for (const candidate of candidates) { const clean = normalizeTicker(candidate); if (clean) return clean; }
  return "";
}

/** What to pin: null when the answer is not one the server can find (no conversation or turn yet) or the code is not valid. */
export function pinTarget({ symbol, conversationId, turnId }) {
  const clean = normalizeTicker(symbol);
  if (!clean || !conversationId || !turnId) return null;
  return { symbol: clean, body: { conversation_id: conversationId, turn_id: turnId } };
}
