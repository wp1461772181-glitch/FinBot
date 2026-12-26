// 引用追问: a past question and answer written into the composer's draft as a visibly delimited, attributed quote.
// The quote is text the owner can edit; nothing here sends or runs anything.  Pure.

import { MAX_QUOTE_CHARS, codepoints } from "./reply-drafts.mjs";

export const QUOTE_LIMITS = { question: 600, answer: 2400, sources: 5, title: 80, sourceQuote: 200, url: 200, total: 4000, followup: 300, min: 200 };
const ANSWER_FLOOR = 300;

const INVISIBLE = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]/g;

/** Text with control and direction-changing characters removed, line ends unified; the quote's own brackets cannot be forged from inside. */
function clean(value) {
  return String(value ?? "").replace(/\r\n?/g, "\n").replace(INVISIBLE, "").replace(/【/g, "[").replace(/】/g, "]").trim();
}
const oneLine = (value) => clean(value).replace(/\s+/g, " ");

/** The first `max` characters (by code point); `cut` says whether something was left out. */
function clip(text, max) {
  const chars = Array.from(text);
  return chars.length <= max ? { text, cut: false } : { text: `${chars.slice(0, Math.max(0, max)).join("").trimEnd()}…`, cut: true };
}
const quoted = (text) => text.split("\n").map((line) => (line ? `> ${line}` : ">")).join("\n");

function safeUrl(value) {
  try { const url = new URL(String(value ?? "").trim()); return url.protocol === "https:" || url.protocol === "http:" ? clip(url.href, QUOTE_LIMITS.url) : null; }
  catch { return null; }
}

/** The server's turn, checked: `{ question, answer, createdAt, sources: [{ title, quote, url }] }`, or null when it has neither question nor answer. */
export function normalizeTurn(data) {
  const question = typeof data?.question === "string" ? data.question : "", answer = typeof data?.answer === "string" ? data.answer : "";
  if (!question.trim() && !answer.trim()) return null;
  const sources = (Array.isArray(data?.sources) ? data.sources : []).flatMap((s) => {
    const title = typeof s?.title === "string" ? s.title : "", quote = typeof s?.quote === "string" ? s.quote : "";
    return title || quote ? [{ title, quote, url: typeof s.url === "string" ? s.url : "" }] : [];
  });
  return { question, answer, createdAt: typeof data?.created_at === "string" ? data.created_at : "", sources };
}

/** A turn already on the page (the loaded original answer): its citations become the quote's sources. */
export function turnFromMessages(messages, turnId) {
  const turn = messages.filter((m) => m?.turn_id === turnId);
  const question = turn.find((m) => m.role === "user"), answer = [...turn].reverse().find((m) => m.role === "assistant" && m.status !== "failed" && m.status !== "cancelled");
  if (!answer) return null;
  return normalizeTurn({
    question: question?.content ?? "", answer: answer.content,
    sources: (answer.citations ?? []).map((c) => ({ title: c.title, quote: c.quote, url: c.source_url })),
  });
}

/**
 * The quote text.  `when` is the time already formatted for reading; `label` names whose line it came from (bot name, conversation title).
 * Returns `{ text, truncated }`: `truncated` is true when any part was cut to keep the quote within QUOTE_LIMITS.
 */
export function buildQuote({ question, answer, when = "", label = "", sources = [] }, limits = QUOTE_LIMITS) {
  if (limits.total < limits.min) return { text: "", truncated: false, fits: false };
  let truncated = false;
  const take = (text, max) => { const out = clip(text, max); if (out.cut) truncated = true; return out.text; };
  const head = take(["引用", oneLine(label), oneLine(when)].filter(Boolean).join(" · "), 100);
  const cleanQ = clean(question), fullAnswer = clean(answer);
  const shown = sources.slice(0, limits.sources);
  if (sources.length > shown.length) truncated = true;
  // A source is kept whole or dropped whole: a link is never clipped.
  const lines = shown.map((s, i) => {
    const title = take(oneLine(s.title), limits.title), quote = take(oneLine(s.quote), limits.sourceQuote), url = s.url ? safeUrl(s.url) : null;
    if (url?.cut) truncated = true;
    return `${i + 1}. ${[title, quote ? `“${quote}”` : "", url && !url.cut ? url.text : ""].filter(Boolean).join(" ")}`;
  });
  const render = (q, a, src) => `【${head}】\n${quoted([q ? `问：${q}` : "", a ? `答：${a}` : "", src.length ? `来源：\n${src.join("\n")}` : ""].filter(Boolean).join("\n"))}\n【引用结束】`;
  const fits = (q, a, src) => render(q, a, src).length <= limits.total;
  const part = (text, n) => (n <= 0 ? { text: "", cut: text !== "" } : clip(text, n));
  const qMax = Math.min(limits.question, Array.from(cleanQ).length), aMax = Math.min(limits.answer, Array.from(fullAnswer).length);
  const q0 = part(cleanQ, qMax);
  let pick = null;
  // Drop sources from the last one back before the answer is cut below ANSWER_FLOOR; the first source stays while there is room.
  for (let k = lines.length; k >= 0 && !pick; k--) {
    const src = lines.slice(0, k), n = largest(aMax, (m) => fits(q0.text, part(fullAnswer, m).text, src));
    if (n >= Math.min(aMax, ANSWER_FLOOR)) pick = { q: q0, a: part(fullAnswer, n), src };
  }
  if (!pick) {
    // Little room: shorten the question so the answer keeps its floor, then give the answer what is left.
    const m = largest(qMax, (x) => fits(part(cleanQ, x).text, part(fullAnswer, Math.min(aMax, ANSWER_FLOOR)).text, []));
    const q = part(cleanQ, Math.max(0, m)), n = largest(aMax, (x) => fits(q.text, part(fullAnswer, x).text, []));
    if (n >= 0) pick = { q, a: part(fullAnswer, n), src: [] };
  }
  if (!pick || (!pick.q.text && !pick.a.text)) return { text: "", truncated: false, fits: false };
  const text = render(pick.q.text, pick.a.text, pick.src);
  if (text.length > limits.total) return { text: "", truncated: false, fits: false };
  return { text, truncated: truncated || pick.q.cut || pick.a.cut || pick.src.length < lines.length, fits: true };
}

/** The largest n in 0..hi for which `ok(n)` held (n was tried), or -1.  `ok` only has to be true for small n and false for large. */
function largest(hi, ok) {
  let best = -1, lo = 0;
  while (lo <= hi) { const mid = (lo + hi) >> 1; if (ok(mid)) { best = mid; lo = mid + 1; } else hi = mid - 1; }
  return best;
}

const gapFor = (base) => (!base ? "" : base.endsWith("\n\n") ? "" : base.endsWith("\n") ? "\n" : "\n\n");

/** The draft with the quote added after what the owner already wrote (which is kept as it is), and the cursor's place.  The same quote is not added twice. */
export function appendQuote(draft, quote) {
  const base = typeof draft === "string" ? draft : "";
  if (base.includes(quote)) return base;
  return `${base}${gapFor(base)}${quote}\n\n`;
}

/**
 * A turn quoted into a draft, within the composer's limit: the whole insert (separators too) is budgeted so that at least `limits.followup`
 * UTF-16 units stay free for the owner's follow-up.  `{ ok: false, draft }` (draft unchanged) when there is not enough room for a useful quote.
 * Lengths are String.length, which is what the composer's maxLength counts.
 */
export function quoteIntoDraft(draft, input, limits = QUOTE_LIMITS) {
  const base = typeof draft === "string" ? draft : "";
  const budget = limits.total - limits.followup - base.length - gapFor(base).length - 2;
  if (budget < limits.min) return { ok: false, draft: base, truncated: false };
  const built = buildQuote(input, { ...limits, total: budget });
  if (!built.fits) return { ok: false, draft: base, truncated: false };
  return { ok: true, draft: appendQuote(base, built.text), truncated: built.truncated };
}

/** A quote may be written only into the draft it was asked for: false once the owner is on another line, conversation or login (`owner`, when given). */
export function quoteStillWanted(asked, now) {
  return Boolean(asked) && asked.line === now.line && asked.conversationId === now.conversationId && asked.token === now.token && (asked.owner ?? "") === (now.owner ?? "");
}

// ---- Structured reply quotes (the shape reply-drafts.mjs keeps).  Text goes in exactly as it was; nothing is cut. ----

/** A piece of text as a "selection" quote with its origin, or null (no text, an unknown speaker, or no origin). */
export function snippetQuote({ role, text, turnId, conversationId }) {
  if ((role !== "user" && role !== "assistant") || typeof text !== "string" || !text.trim() || !turnId || !conversationId) return null;
  return { role, kind: "selection", text, turn_id: turnId, conversation_id: conversationId };
}

/** A search hit's snippet, whole and as the server sent it (a file hit is the owner's own text, so it counts as theirs). */
export function hitSnippetQuote(hit) {
  return snippetQuote({ role: hit?.role === "assistant" ? "assistant" : "user", text: hit?.snippet, turnId: hit?.turnId, conversationId: hit?.conversationId });
}

/** The shown excerpt of a memory source; null when the source does not say who spoke. */
export function memorySnippetQuote(item) {
  return snippetQuote({ role: item?.role, text: item?.snippet, turnId: item?.turn_id, conversationId: item?.conversation_id });
}

/**
 * A whole answer as a "message" quote.  `{ ok: false, reason }` when there is nothing to quote ("empty"), no origin ("origin"), or the answer alone
 * is over what a basket holds ("long": it is never cut to fit).
 */
export function answerQuote({ answer, turnId, conversationId }) {
  if (typeof answer !== "string" || !answer.trim()) return { ok: false, reason: "empty" };
  if (!turnId || !conversationId) return { ok: false, reason: "origin" };
  if (codepoints(answer) > MAX_QUOTE_CHARS) return { ok: false, reason: "long" };
  return { ok: true, quote: { role: "assistant", kind: "message", text: answer, turn_id: turnId, conversation_id: conversationId } };
}
