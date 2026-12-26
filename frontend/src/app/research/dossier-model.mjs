// 研究档案 (the dossier page): pure helpers.  The page reads one owner-only payload; everything here only sorts, compares and words it.
// Nothing is judged here: a verdict is the server's, a comparison is of what is stored, a prompt is a draft the owner reads and sends himself.

export const DRAFT_LIMIT = 4000;

const TZ = "Asia/Shanghai";
const list = value => Array.isArray(value) ? value.filter(item => item && typeof item === "object") : [];
const str = value => typeof value === "string" ? value : "";
const time = value => { const n = Date.parse(typeof value === "string" ? value : ""); return Number.isNaN(n) ? null : n; };
const byNewest = key => (a, b) => (time(b[key]) ?? -Infinity) - (time(a[key]) ?? -Infinity);

/** An external link worth opening: https, no embedded credentials.  Anything else is null (shown as text, never linked). */
export function safeLink(value) {
  try { const url = new URL(str(value).trim()); return url.protocol === "https:" && !url.username && !url.password ? url.href : null; } catch { return null; }
}

/** `YYYY-MM-DD` of an instant as the owner lives it (Beijing); "" when it is not a date. */
export function dayStamp(value) {
  const n = time(value);
  return n === null ? "" : new Intl.DateTimeFormat("en-CA", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date(n));
}

const STATES = {
  holds: { phrase: "仍然成立", kind: "success" },
  broken: { phrase: "已被推翻", kind: "failure" },
  unknown: { phrase: "无法判断", kind: "neutral" },
  unchecked: { phrase: "尚未检查", kind: "neutral" },
};
/** The verdict of a check; a value the page does not know reads as unknown, never as holding. */
export const verdictOf = value => value === "holds" || value === "broken" ? value : "unknown";
export const statePhrase = state => (STATES[state] ?? STATES.unknown).phrase;
export const stateKind = state => (STATES[state] ?? STATES.unknown).kind;

/** When a check's evidence is from: the filing's time, else the time the check was recorded.  A report that is checked late is still an old report. */
const filedTime = check => time(check?.filed_at) ?? time(check?.created_at);
/** Newest filing first, then newest recorded; equal checks keep the order the server gave them. */
const byFiling = (a, b) => (filedTime(b) ?? -Infinity) - (filedTime(a) ?? -Infinity) || (time(b?.created_at) ?? -Infinity) - (time(a?.created_at) ?? -Infinity);

/** The checks of one assumption, newest filing first.  Every "latest" and "changed" on the page reads from this order. */
export const sortChecks = checks => list(checks).sort(byFiling);

/** One assumption as the page shows it: its newest check's state, whether that differs from the check before it, and how many checks it has. */
export function assumptionState(assumption) {
  const checks = sortChecks(assumption?.checks);
  const latest = checks[0] ?? null;
  if (!latest) return { state: "unchecked", latest: null, from: null, changed: false, count: 0 };
  const state = verdictOf(latest.verdict);
  const from = checks[1] ? verdictOf(checks[1].verdict) : null;
  return { state, latest, from, changed: from !== null && from !== state, count: checks.length };
}

const FLAGS = {
  quote_missing: "没有记录原文引用",
  quote_not_found: "引用的原文在来源里找不到",
  unmatched_figures: "有数字在来源里找不到",
  model_no_answer: "模型没有给出判断",
};
/** Plain words for a check flag; a code the page does not know reads as a general warning, never as the raw code. */
export const flagPhrase = flag => FLAGS[flag] ?? "这次检查有未核实的地方";

/** The primary evidence of a check: a link that passes `safeLink` (the check's own, else its filing's), the place in the document, the quote, the flags. */
export function checkEvidence(check, filings) {
  const evidence = check?.evidence && typeof check.evidence === "object" ? check.evidence : {};
  const accession = str(check?.accession_number);
  const filing = accession ? list(filings).find(f => f.accession_number === accession) : null;
  return {
    url: safeLink(evidence.source_url) ?? safeLink(filing?.source_url),
    location: str(evidence.location).trim(), quote: str(evidence.quote).trim(),
    form: str(check?.form), accession, period_end: str(check?.period_end), filed_at: str(check?.filed_at), judged_by: str(check?.judged_by),
    flags: Array.isArray(check?.flags) ? check.flags.filter(f => typeof f === "string" && f.trim()) : [],
  };
}

/** The current view (active, not ended) and the versions before it, newest first. */
export function splitViews(views) {
  const sorted = list(views).sort(byNewest("created_at"));
  const current = sorted.find(v => v.status === "active" && !v.ended_at) ?? null;
  return { current, history: sorted.filter(v => v !== current) };
}

/** Every saved judgment that can be compared: each version of the view and each pinned answer, newest first.  Rows with no text are left out. */
export function judgments(dossier) {
  const views = list(dossier?.views).map(v => ({ key: `view:${v.id}`, kind: "view", at: str(v.created_at), text: str(v.text), quote: str(v.quote), status: str(v.status), assumptions: list(v.assumptions), question: "" }));
  const notes = list(dossier?.notes).map(n => ({ key: `note:${n.id}`, kind: "note", at: str(n.at), text: str(n.answer), quote: "", status: "", assumptions: [], question: str(n.question) }));
  return [...views, ...notes].filter(j => j.text.trim()).sort(byNewest("at"));
}

/** Pick or drop one judgment; at most two are held, and a third pick replaces the oldest pick. */
export const toggleSelection = (keys, key) => keys.includes(key) ? keys.filter(k => k !== key) : [...keys, key].slice(-2);

/** The two picked judgments, earlier first; null until two that still exist are picked. */
export function selectedPair(all, keys) {
  const found = keys.map(key => all.find(j => j.key === key)).filter(Boolean);
  if (found.length !== 2) return null;
  const [a, b] = found;
  return (time(a.at) ?? 0) <= (time(b.at) ?? 0) ? [a, b] : [b, a];
}

/**
 * What came in after the earlier judgment: the filings filed after it, and every check recorded after it, each with the verdict the assumption had then (null when it
 * had none).  `changes` is the assumptions whose verdict now differs from the one at that date; with no check before that date, from the oldest check after it
 * (needs at least two).
 */
export function sinceEarlier(dossier, earlier) {
  const since = time(earlier?.at);
  const filings = since === null ? [] : list(dossier?.filings).filter(f => (time(f.filed_at) ?? -Infinity) > since).sort(byNewest("filed_at"));
  const checks = [];
  const changes = [];
  if (since !== null) for (const view of list(dossier?.views)) for (const assumption of list(view.assumptions)) {
    const all = sortChecks(assumption.checks);
    const then = all.find(c => (filedTime(c) ?? Infinity) <= since);
    const fresh = all.filter(c => (filedTime(c) ?? -Infinity) > since);
    for (const check of fresh) checks.push({ assumption, check, viewId: str(view.id) });
    const now = fresh[0] ? verdictOf(fresh[0].verdict) : null;
    // With no check before the earlier date, the oldest new check is the baseline, but only when a later one exists to compare it with.
    const base = then ?? (fresh.length >= 2 ? fresh[fresh.length - 1] : null);
    if (now && base && verdictOf(base.verdict) !== now) changes.push({ assumption, from: verdictOf(base.verdict), to: now });
  }
  checks.sort((a, b) => byFiling(a.check, b.check));
  const count = verdict => checks.filter(c => verdictOf(c.check.verdict) === verdict).length;
  return { filings, checks, changes, counts: { filings: filings.length, checks: checks.length, holds: count("holds"), broken: count("broken"), unknown: count("unknown"), changed: changes.length } };
}

/**
 * Join a prompt from a fixed head and tail and blocks of selected material, within `limit`.  Short blocks are kept whole; the room they leave goes to the longer ones, and a block
 * that is cut says so in its own text with the length it had.  `cut` lists what was cut, so the page can say it too.
 */
export function fitDraft({ head, blocks, tail }, limit = DRAFT_LIMIT) {
  const heads = blocks.map(b => `${b.label}\n`);
  let room = limit - head.length - tail.length - heads.reduce((n, h) => n + h.length, 0) - 2 * (blocks.length + 1);
  const order = blocks.map((b, i) => i).sort((i, j) => blocks[i].body.length - blocks[j].body.length);
  const keep = [];
  order.forEach((i, rank) => {
    const share = Math.max(0, Math.floor(room / (order.length - rank)));
    keep[i] = Math.min(blocks[i].body.length, share);
    room -= keep[i];
  });
  const cut = [];
  const parts = blocks.map((b, i) => {
    if (keep[i] >= b.body.length) return heads[i] + b.body;
    const mark = `…（已截断，原文共 ${b.body.length} 字）`;
    cut.push({ label: b.label, original: b.body.length });
    return heads[i] + b.body.slice(0, Math.max(0, keep[i] - mark.length)) + mark;
  });
  const text = [head, ...parts, tail].join("\n\n");
  return text.length <= limit ? { text, truncated: cut.length > 0, cut } : { text: text.slice(0, limit), truncated: true, cut };
}

const who = (symbol, name) => name && name.trim().toUpperCase() !== symbol.toUpperCase() ? `${symbol}（${name.slice(0, 60)}）` : symbol;
const kindName = j => j.kind === "view" ? "看法" : "保存的回答";
const label = (j, prefix = "") => `${prefix}${kindName(j)} · ${dayStamp(j.at) || "日期不详"}`;

/** The text of a judgment with, for a view, its assumptions, their falsifiers and the state of each. */
export function judgmentBody(j) {
  const lines = [j.text.trim()];
  if (j.quote.trim()) lines.push(`我的原话：${j.quote.trim()}`);
  if (j.question.trim()) lines.push(`当时的问题：${j.question.trim()}`);
  for (const a of j.assumptions) lines.push(`- 假设：${str(a.text)}｜证伪条件：${str(a.falsifier) || "未写"}｜最近检查：${statePhrase(assumptionState(a).state)}`);
  return lines.join("\n");
}

/** C4: a draft that asks the bot to compare two saved judgments, with what came in between.  The owner reads and sends it. */
export function compareDraft({ symbol, name }, [earlier, later], since) {
  const c = since.counts;
  return fitDraft({
    head: `请对比我对 ${who(symbol, name)} 在两个时间点的判断。自较早判断（${dayStamp(earlier.at)}）以来：新报告 ${c.filings} 份，新增检查 ${c.checks} 次（成立 ${c.holds}、不成立 ${c.broken}、无法判断 ${c.unknown}），${c.changed} 项假设的结论有变化。`,
    blocks: [{ label: label(earlier, "较早："), body: judgmentBody(earlier) }, { label: label(later, "较晚："), body: judgmentBody(later) }],
    tail: "任务：\n1. 逐点说明两次判断的差异，分清哪些来自新证据，哪些只是措辞不同。\n2. 找出能独立验证这些差异的来源（不同于已引用的文件，也不是同一来源的转述），附链接。\n3. 信息不够的地方直接说明，不要补全。\n只回答，不要保存或修改我的看法。",
  });
}

/** C4: a draft that asks for the strongest case against the current view: its thesis, what would falsify it, the contrary data, what is missing, the sources. */
export function counterDraft({ symbol, name }, view) {
  return fitDraft({
    head: `请对我现在对 ${who(symbol, name)} 的看法做反方研究，不要附和我。`,
    blocks: [{ label: label(view), body: judgmentBody(view) }],
    tail: "任务：\n1. 用一句话写出这个看法的具体论点，以及什么证据会证伪它（沿用上面的证伪条件，缺的请补上）。\n2. 找出最强的反面数据，写明数字、期间和出处。\n3. 列出还缺哪些信息才能下结论。\n4. 每条结论附来源链接。\n只回答，不要保存或修改我的看法。",
  });
}

/** C4: a draft that continues the research from where the current view stands, starting with what is unknown or broken. */
export function continueDraft({ symbol, name }, view) {
  return fitDraft({
    head: `请接着研究 ${who(symbol, name)}。下面是我现在的看法和各假设最近一次检查的结果。`,
    blocks: [{ label: label(view), body: judgmentBody(view) }],
    tail: "任务：先处理“无法判断”“已被推翻”和尚未检查的假设，说明有哪些新证据，附来源链接。证据不够就直说。\n只回答，不要保存或修改我的看法。",
  });
}

/** A draft that asks the bot to propose checkable assumptions for a view that has none; the owner confirms before anything is saved. */
export function assumptionsDraft({ symbol, name }, view) {
  return fitDraft({
    head: `我对 ${who(symbol, name)} 的看法还没有可检验的假设，没法自动检查。请帮我补上。下面是现在的版本。`,
    blocks: [{ label: label(view), body: judgmentBody(view) }],
    tail: "任务：根据这个看法提出 2 到 4 条可以用财报等公开数据检验的假设，每条写明证伪条件。先把草稿给我确认，我确认后才保存；确认前不要保存。",
  });
}

/** C4: a draft that asks the bot to write down a tracked view (or a new version of it) for the owner to confirm; with no view yet it starts by asking him. */
export function trackDraft({ symbol, name }, view) {
  const confirmLine = "先把草稿给我确认，我确认后才保存；确认前不要保存。";
  if (!view) return fitDraft({
    head: `我还没有记录对 ${who(symbol, name)} 的看法。请先问我几个问题：为什么关注它、打算看多久、哪些情况说明我错了。`,
    blocks: [],
    tail: `然后帮我整理成一条看法，加上 2 到 4 条可以检验的假设，每条写明证伪条件。${confirmLine}`,
  });
  return fitDraft({
    head: `我想更新对 ${who(symbol, name)} 的看法。下面是现在的版本。请先问我哪里变了。`,
    blocks: [{ label: label(view), body: judgmentBody(view) }],
    tail: `然后起草新版本和假设（每条写明证伪条件），并列出和旧版本的差异。${confirmLine}`,
  });
}
