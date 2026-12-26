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


// ---- Which companies an answer is about ---------------------------------------------------------------------------------------------------------------
// The save dialog suggests companies from the turn itself (the question, the answer on screen, the symbols the bot's tools and sources carry).  Only
// precise evidence is trusted: a marked code ($NVDA, (NVDA), NASDAQ:NVDA), a code already known (a company below, the page or the bot), a company
// name below, or a symbol in structured data.  Loose capitals (EPS, USD, FY) are never read as codes.  The workspace's own symbol is only a suggestion.

/** The most companies one save can pin (one request each). */
export const MAX_TARGETS = 10;
const MAX_SUGGESTIONS = 8;
const MAX_PRESELECTED = 3;

/** Company names (Chinese or English) and the code they stand for.  Names that are also everyday words (Meta, Block, Target) are left out or need the full name. */
const NAMES = [
  [/苹果公司|苹果股|\bApple\b(?! pie| juice)/, "AAPL"], [/英伟达|\bNvidia\b|\bNVIDIA\b/, "NVDA"], [/微软|\bMicrosoft\b/, "MSFT"],
  [/特斯拉|\bTesla\b/, "TSLA"], [/亚马逊|\bAmazon\b/, "AMZN"], [/谷歌|\bGoogle\b|\bAlphabet\b/, "GOOGL"],
  [/Meta Platforms|\bFacebook\b|脸书/, "META"], [/台积电|\bTSMC\b/, "TSM"], [/阿里巴巴|\bAlibaba\b/, "BABA"], [/拼多多|\bPinduoduo\b/, "PDD"],
  [/奈飞|网飞|\bNetflix\b/, "NFLX"], [/英特尔|\bIntel\b/, "INTC"], [/博通|\bBroadcom\b/, "AVGO"], [/甲骨文|\bOracle\b/, "ORCL"],
  [/伯克希尔|\bBerkshire\b/, "BRK-B"], [/高通|\bQualcomm\b/, "QCOM"], [/美光|\bMicron\b/, "MU"], [/摩根大通|\bJPMorgan\b/, "JPM"],
  [/波音|\bBoeing\b/, "BA"], [/可口可乐|\bCoca-Cola\b/, "KO"], [/迪士尼|\bDisney\b/, "DIS"], [/百度|\bBaidu\b/, "BIDU"], [/京东|\bJD\.com\b/, "JD"],
  [/蔚来|\bNIO\b/, "NIO"], [/小鹏/, "XPEV"], [/理想汽车/, "LI"], [/超微半导体/, "AMD"], [/奥多比|\bAdobe\b/, "ADBE"], [/沃尔玛|\bWalmart\b/, "WMT"],
];
/** Codes that are safe to read when they stand alone in text (the codes above, plus a few very common ones; two-letter codes are too easy to confuse). */
const KNOWN = new Set([...NAMES.map(([, symbol]) => symbol), "GOOG", "PLTR", "SMCI", "ASML", "UBER"].filter(symbol => symbol.length >= 3));
/** Capitals that look like a code but are not (finance, currency, place and common words).  Checked for every marked code too. */
const NOT_CODES = new Set(("EPS USD FY CEO CFO COO CTO GDP ETF IPO AI PE PEG PB PS ROE ROA ROI ROIC YOY QOQ MOM TTM EBIT EBITDA FCF CPI PPI PMI FOMC FED SEC USA US EU UK HK CN " +
  "RMB CNY EUR JPY GBP HKD AUD CAD A B C D E F G H I J K L M N O P Q R S T U V W X Y Z ALL NEW AND OR NOT THE FOR ON IT ARE CAN NOW BIG SO ONE TWO NA NM TBD NYSE NASDAQ ADR OTC " +
  "AM PM Q1 Q2 Q3 Q4 H1 H2 GAAP IFRS API APP CAGR DCF WACC LTM NTM MRQ OK").split(" "));

const SHAPE = "[A-Z]{1,5}(?:[.-][A-Z]{1,2})?";
const MARKED = [
  new RegExp(`\\$(${SHAPE})(?![A-Za-z0-9])`, "g"),
  new RegExp(`(?:NASDAQ|NYSE|AMEX|ARCA)\\s*[:：]\\s*(${SHAPE})(?![A-Za-z0-9])`, "g"),
  new RegExp(`[(（]\\s*(${SHAPE})\\s*[)）]`, "g"),
];
const BARE = new RegExp(`(?:^|[^A-Za-z0-9])(${SHAPE})(?![A-Za-z0-9])`, "g");

/** What one piece of text says about companies: `marked` and `known` are code → number of mentions, `named` are codes whose company name appears. */
export function scanText(text, known = KNOWN) {
  const marked = new Map(), loose = new Map(), named = new Map(), source = typeof text === "string" ? text.slice(0, 20_000) : "";
  const bump = (map, symbol) => map.set(symbol, (map.get(symbol) ?? 0) + 1);
  for (const re of MARKED) for (const hit of source.matchAll(re)) { const symbol = normalizeTicker(hit[1]); if (symbol && !NOT_CODES.has(symbol)) bump(marked, symbol); }
  for (const hit of source.matchAll(BARE)) { const symbol = normalizeTicker(hit[1]); if (symbol && known.has(symbol) && !NOT_CODES.has(symbol)) bump(loose, symbol); }
  for (const [pattern, symbol] of NAMES) if (pattern.test(source)) { bump(loose, symbol); bump(named, symbol); }
  return { marked, loose, named };
}

/** Share classes of one company count as one family (GOOG/GOOGL, BRK.A/BRK.B/BRK-B); any other code is its own family. */
function family(symbol) {
  const plain = symbol.replace(/[.-]/g, "");
  return plain === "GOOGL" ? "GOOG" : /^BRK[AB]$/.test(plain) ? "BRK" : plain;
}

function addCodes(out, value) {
  if (typeof value === "string") { for (const part of value.split(/[\s,;，、；]+/)) { const symbol = normalizeTicker(part); if (symbol) out.add(symbol); } }
  else if (Array.isArray(value)) for (const item of value.slice(0, 20)) { const symbol = typeof item === "string" ? normalizeTicker(item) : ""; if (symbol) out.add(symbol); }
}
function addFrom(out, value) {
  let data = value;
  if (typeof data === "string") { try { data = JSON.parse(data); } catch { return; } }
  if (!data || typeof data !== "object" || Array.isArray(data)) return;
  for (const key of ["symbol", "ticker", "symbols", "tickers"]) addCodes(out, data[key]);
}

/** The codes an answer's own structured data carries: what its tool calls were asked about or returned, its flow nodes, and its sources (a marked code in a title). */
export function structuredSymbols(message) {
  const found = new Set();
  if (!message || typeof message !== "object") return [];
  for (const call of Array.isArray(message.tool_trace) ? message.tool_trace.slice(0, 40) : []) { addFrom(found, call?.arguments); addFrom(found, call?.result); }
  for (const node of Array.isArray(message.trace) ? message.trace.slice(0, 40) : []) addFrom(found, node);
  for (const cite of Array.isArray(message.citations) ? message.citations.slice(0, 40) : []) {
    addFrom(found, cite);
    for (const symbol of scanText(`${cite?.title ?? ""} ${cite?.section ?? ""}`).marked.keys()) found.add(symbol);
  }
  return [...found];
}

/** The question and the answer of one turn: the answer is `message`; the question is the nearest user message of the same turn, else the nearest one before it. */
export function turnEvidence(messages, message) {
  const list = Array.isArray(messages) ? messages : [];
  let at = list.indexOf(message);
  if (at < 0 && message?.turn_id) at = list.findIndex(item => item?.role === "assistant" && item.turn_id === message.turn_id);
  const before = at < 0 ? list : list.slice(0, at);
  let question = null;
  for (let i = before.length - 1; i >= 0; i -= 1) {
    const item = before[i];
    if (item?.role !== "user") continue;
    if (message?.turn_id && item.turn_id === message.turn_id) { question = item; break; }
    if (!question) question = item;
  }
  return { question: typeof question?.content === "string" ? question.content : "", answer: typeof message?.content === "string" ? message.content : "", structured: structuredSymbols(message) };
}

/**
 * Companies to offer for saving, best first: `{ symbol, selected, reasons }` with reasons from "question", "answer", "source", "workspace".
 * `selected` only with strong evidence: a symbol in structured data, a marked code, named in both question and answer, or named twice or more in the answer.
 * At most three are selected; the workspace's own symbol (`ambient`) is offered but never selected on its own.  Nothing clear gives an empty list.
 */
export function suggestTargets({ question = "", answer = "", structured = [], ambient = [] } = {}) {
  const ambientCodes = [...new Set(ambient.map(normalizeTicker).filter(Boolean))];
  const structuredCodes = [...new Set(structured.map(normalizeTicker).filter(Boolean))];
  const known = new Set([...KNOWN, ...ambientCodes, ...structuredCodes]);
  const q = scanText(question, known), a = scanText(answer, known);
  const rows = new Map();
  const row = symbol => { let r = rows.get(symbol); if (!r) { r = { symbol, q: 0, a: 0, marked: false, structured: false, ambient: false, bare: false, order: rows.size }; rows.set(symbol, r); } return r; };
  // `bare`: the code itself was written (not only the company's name).
  const addLoose = (scan, field) => { for (const [symbol, n] of scan.loose) { const r = row(symbol); r[field] += n; if (n > (scan.named.get(symbol) ?? 0)) r.bare = true; } };
  for (const [symbol, n] of q.marked) { const r = row(symbol); r.q += n; r.marked = true; }
  addLoose(q, "q");
  for (const [symbol, n] of a.marked) { const r = row(symbol); r.a += n; r.marked = true; }
  addLoose(a, "a");
  for (const symbol of structuredCodes) row(symbol).structured = true;
  for (const symbol of ambientCodes) row(symbol).ambient = true;
  // A code the user or the sources gave outright wins over a company name that maps to another share class of it.
  const explicit = r => r.marked || r.structured || r.bare;
  const given = [...rows.values()].filter(explicit);
  const givenFamilies = new Set(given.map(r => family(r.symbol)));
  const givenPlain = new Set(given.map(r => r.symbol.replace(/[.-]/g, "")));
  for (const r of [...rows.values()]) if (!explicit(r) && givenPlain.has(r.symbol.replace(/[.-]/g, ""))) rows.delete(r.symbol); // BRK-B vs BRK.B: same share class
  const score = r => (r.q ? 4 : 0) + (r.structured ? 3 : 0) + (r.marked ? 2 : 0) + Math.min(r.a, 3) * 0.5 + (r.a ? 1 : 0) + (r.ambient ? 0.5 : 0);
  const ranked = [...rows.values()].sort((x, y) => score(y) - score(x) || x.order - y.order).slice(0, MAX_SUGGESTIONS);
  let left = MAX_PRESELECTED;
  return ranked.map(r => {
    const strong = r.structured || r.marked || (r.q > 0 && r.a > 0) || r.a >= 2;
    const otherClass = !explicit(r) && givenFamilies.has(family(r.symbol));
    const selected = strong && !otherClass && left > 0;
    if (selected) left -= 1;
    const reasons = [r.q && "question", r.a && "answer", r.structured && "source", r.ambient && "workspace"].filter(Boolean);
    return { symbol: r.symbol, selected, reasons };
  });
}

const SPLIT = /[\s,;，、；]+/;

/** Codes typed by hand (separated by spaces or commas): the valid ones in order without repeats, and the pieces that are not codes. */
export function parseTickers(text) {
  const symbols = [], invalid = [];
  for (const piece of typeof text === "string" ? text.split(SPLIT).filter(Boolean) : []) {
    const symbol = normalizeTicker(piece);
    if (!symbol) { if (!invalid.includes(piece)) invalid.push(piece); } else if (!symbols.includes(symbol)) symbols.push(symbol);
  }
  return { symbols, invalid };
}

/** The companies to save to: chips chosen first, then typed codes, each once.  `tooMany` when more than MAX_TARGETS (then nothing should be saved). */
export function collectTargets(chosen, text) {
  const typed = parseTickers(text), symbols = [];
  for (const symbol of [...(Array.isArray(chosen) ? chosen : []).map(normalizeTicker), ...typed.symbols]) if (symbol && !symbols.includes(symbol)) symbols.push(symbol);
  return { symbols, invalid: typed.invalid, tooMany: symbols.length > MAX_TARGETS };
}

/** One pin request per code; empty when the answer cannot be found on the server or a code is not valid. */
export function pinTargets({ symbols, conversationId, turnId }) {
  const targets = [];
  for (const symbol of Array.isArray(symbols) ? symbols : []) {
    const target = pinTarget({ symbol, conversationId, turnId });
    if (!target) return [];
    if (!targets.some(item => item.symbol === target.symbol)) targets.push(target);
  }
  return targets;
}

/** What is still to be saved: the codes without a saved result (never saved yet, or failed).  `results` is code → { ok }. */
export function unsavedSymbols(symbols, results) {
  return symbols.filter(symbol => results?.[symbol]?.ok !== true);
}
