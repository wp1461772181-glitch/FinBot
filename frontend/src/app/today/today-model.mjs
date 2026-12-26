// 今天: the pure side of the daily briefing (GET /agent-chat/today).  What the page shows, in what order, and where each row leads.  No React, no window.
// The server decides what matters (its highlights come ranked); this file only makes the answer safe to draw (plain text, capped, no repeats) and
// works out the addresses.  Phrases are returned as Chinese keys: the page passes them through t().
import { isRecordId, paths } from "../../routes.mjs";

export const MAX_HIGHLIGHTS = 12;
export const MAX_RECENT = 6;
/** Companies listed before 「展开」; the rest follow on request. */
export const COMPANY_PREVIEW = 8;
export const MAX_EARNINGS = 6;
/** A briefing older than this is read again when the page is back in front. */
export const STALE_MS = 60_000;
/** A briefing computed longer ago than this is shown as possibly out of date, with a way to read it again. */
export const STALE_AFTER_MS = 300_000;

const KINDS = ["thesis", "filing", "alert", "task", "confirm"];
const TICKER = /^[A-Z]{1,5}(?:[.-][A-Z]{1,2})?$/;

/** Plain text: control characters become spaces and the ends are trimmed; the page draws it as text, never as markup. */
function plain(value, max = 0) {
  const text = typeof value === "string" ? value.replace(/[\u0000-\u001f\u007f]+/g, " ").replace(/ {2,}/g, " ").trim() : "";
  return max > 0 && text.length > max ? `${text.slice(0, max - 1).trimEnd()}…` : text;
}
const count = (value) => (Number.isFinite(value) ? Math.max(0, Math.trunc(value)) : 0);
const when = (value) => (typeof value === "string" && Number.isFinite(Date.parse(value)) ? value : "");
/** A real calendar day "YYYY-MM-DD" (no time, no zone), else null. */
function day(value) {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const at = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(at.getTime()) && at.toISOString().startsWith(value) ? value : null;
}
const price = (value) => (typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null);
function ticker(value) {
  const symbol = typeof value === "string" ? value.trim().toUpperCase() : "";
  return TICKER.test(symbol) ? symbol : null;
}

/** An address a source link may open from the page: http(s) only, anything else is dropped. */
export function sourceUrl(value) {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value.trim());
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
  } catch { return null; }
}

/** The briefing as the page draws it, or null when the answer is not one.  Unknown kinds, rows without an id or a title and repeats are left out; lists are capped. */
export function normalizeToday(payload) {
  if (!payload || typeof payload !== "object") return null;
  const counts = payload.counts && typeof payload.counts === "object" ? payload.counts : {};
  const seen = new Set();
  const highlights = [];
  for (const row of Array.isArray(payload.highlights) ? payload.highlights : []) {
    const id = plain(row?.id), title = plain(row?.title, 160);
    if (!id || !title || !KINDS.includes(row.kind) || seen.has(id)) continue;
    seen.add(id);
    highlights.push({ id, kind: row.kind, symbol: ticker(row.symbol), title, detail: plain(row.detail, 280), at: when(row.at), source_url: sourceUrl(row.source_url) });
    if (highlights.length === MAX_HIGHLIGHTS) break;
  }
  const symbols = new Set();
  const companies = [];
  for (const row of Array.isArray(payload.companies) ? payload.companies : []) {
    const symbol = ticker(row?.symbol);
    if (!symbol || symbols.has(symbol)) continue;
    symbols.add(symbol);
    const company = { symbol, name: plain(row.name, 60), held: row.held === true, watched: row.watched === true, view: plain(row.view, 200) || null };
    // Stored quote and next earnings day: only present on the entry when the server sent them.
    if (row.close !== undefined) company.close = price(row.close);
    if (row.price_date !== undefined) company.price_date = day(row.price_date);
    if (row.earnings_date !== undefined) company.earnings_date = day(row.earnings_date);
    if (row.pinned !== undefined) company.pinned = row.pinned === true;
    companies.push(company);
  }
  const turns = new Set();
  const recent = [];
  for (const row of Array.isArray(payload.recent) ? payload.recent : []) {
    const conversation = plain(row?.conversation_id), turn = plain(row?.turn_id), question = plain(row?.question, 120);
    if (!conversation || !turn || !question || turns.has(turn)) continue;
    turns.add(turn);
    recent.push({ conversation_id: conversation, turn_id: turn, bot_id: plain(row.bot_id) || null, bot_name: plain(row.bot_name, 40) || null, question, at: when(row.at) });
    if (recent.length === MAX_RECENT) break;
  }
  const unavailable = [...new Set((Array.isArray(payload.unavailable) ? payload.unavailable : []).map((name) => plain(name)).filter(Boolean))];
  return {
    as_of: when(payload.as_of),
    counts: { holdings: count(counts.holdings), watching: count(counts.watching), views: count(counts.views), pending: count(counts.pending) },
    companies: orderCompanies(companies), highlights, recent, unavailable,
  };
}

/** Held first, then the rest, each group in the order given. */
export function orderCompanies(companies) {
  return [...companies.filter((company) => company.held), ...companies.filter((company) => !company.held)];
}

/** The companies shown now: the first few, or all of them once expanded. */
export function visibleCompanies(companies, expanded, preview = COMPANY_PREVIEW) {
  return expanded ? companies : companies.slice(0, preview);
}

/** The name worth drawing next to the ticker: empty when there is none or it only repeats the ticker. */
export function companyName(company) {
  const name = company.name || "";
  return name.toUpperCase() === company.symbol ? "" : name;
}

/** Why the company is on the page.  A company he only pinned a chat turn to is 「已固定」; one with nothing at all is only saved. */
export function companyStatus(company) {
  if (company.held) return "持有";
  if (company.watched) return "自选";
  if (company.view) return "有观点";
  return company.pinned ? "已固定" : "已保存";
}

/** A stored calendar day ("2026-12-24") as "12月24日" in the interface language; the day itself, with no time zone shift. */
export function shortDay(iso, locale = "zh-CN") {
  if (!day(iso)) return "";
  return new Intl.DateTimeFormat(locale, { month: "short", day: "numeric", timeZone: "UTC" }).format(new Date(`${iso}T00:00:00Z`));
}

/** The stored close with its trading day, or null: a close without a valid day (or the other way round) is not shown. */
export function companyQuote(company, locale = "zh-CN") {
  const close = price(company.close), date = day(company.price_date);
  if (close === null || date === null) return null;
  return { close: new Intl.NumberFormat(locale, { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(close), date, label: shortDay(date, locale) };
}

/** Today's date in US Eastern time, "YYYY-MM-DD". */
export function easternDate(now) {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date(now));
}

/** The next expected earnings days (US Eastern, as stored), soonest first; days already past in Eastern time are left out. */
export function earningsCalendar(companies, now, limit = MAX_EARNINGS) {
  const today = easternDate(now);
  return companies
    .filter((company) => day(company.earnings_date) && company.earnings_date >= today)
    .map((company, index) => ({ symbol: company.symbol, held: company.held, date: company.earnings_date, index }))
    .sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : a.index - b.index))
    .slice(0, limit)
    .map(({ index, ...row }) => row);
}

/** Where to begin when the owner has no views yet: the first company's dossier (held ones come first); null once there is a view or when the count is unreadable. */
export function quickStart(today) {
  if (!today || today.counts.views > 0 || !today.companies.length || today.companies.some((company) => company.view)) return null;
  if (TILE_SOURCES.views.some((name) => today.unavailable.includes(name))) return null;
  const symbol = today.companies[0].symbol;
  return { symbol, to: paths.dossier(symbol) };
}

/** What nothing has happened looks like: no signal, no company, no thread and nothing waiting. */
export function isQuiet(today) {
  if (!today) return false;
  const { counts } = today;
  return !today.highlights.length && !today.companies.length && !today.recent.length && !counts.holdings && !counts.watching && !counts.views && !counts.pending;
}

/** Parts whose absence does not hide a signal: the quotes, the pinned companies and the recent questions.  Any other part (an unknown one too) counts as critical. */
const OPTIONAL_PARTS = ["market", "pinned", "recent", "threads"];

/**
 * How far the briefing can be trusted.  `kind`: loading (nothing yet), failed (nothing, and the read failed), stale (the last read failed, or it was
 * computed over STALE_AFTER_MS ago), partial (a critical part could not be read), ready.  `asOf` is the server's time for what is shown.
 */
export function briefingStatus(today, { failed = false, loading = false, now }) {
  if (!today) return { kind: failed ? "failed" : "loading", stale: false, partial: false, refreshing: loading, asOf: "" };
  const at = Date.parse(today.as_of);
  const stale = failed || (Number.isFinite(at) && now - at >= STALE_AFTER_MS);
  const partial = today.unavailable.some((name) => !OPTIONAL_PARTS.includes(name));
  return { kind: stale ? "stale" : partial ? "partial" : "ready", stale, partial, refreshing: loading, asOf: today.as_of };
}

/** The empty page is only said when everything was read, just now: no part missing, no failed refresh, no old answer. */
export function isVerifiedQuiet(today, status) {
  return Boolean(today) && status.kind === "ready" && today.unavailable.length === 0 && isQuiet(today);
}

/** The sentence under the greeting.  「没有新的动态」 is said only when the whole week was read and the answer is fresh. */
export function leadKey(today, status) {
  if (today.counts.pending > 0) return "有事情等你确认。";
  if (today.highlights.length > 0) return "先看下面这几条。";
  if (status.stale) return "内容可能已过期，请刷新。";
  if (status.partial) return "有些内容没读到，暂时不能确认有没有新动态。";
  return "最近 7 天没有新的动态。";
}

/** The salutation for the hour of the reader's own day (0-23). */
export function greeting(hour) {
  if (hour < 5) return "夜深了";
  if (hour < 11) return "早上好";
  if (hour < 13) return "中午好";
  if (hour < 18) return "下午好";
  return "晚上好";
}

/** "12月26日 星期六" in the interface language, in the reader's own time zone. */
export function longDate(date, locale = "zh-CN") {
  return new Intl.DateTimeFormat(locale, { month: "long", day: "numeric", weekday: "long" }).format(date);
}

/** How long ago for Intl.RelativeTimeFormat: {value: -5, unit: "minute"}; null for under a minute (the page says 刚刚) or a time that does not parse. */
export function agoParts(iso, now) {
  const at = Date.parse(iso);
  if (!Number.isFinite(at)) return null;
  const seconds = Math.round((at - now) / 1000);
  const past = Math.abs(seconds);
  if (past < 60 || seconds > 0) return null;
  if (past < 3600) return { value: Math.round(seconds / 60), unit: "minute" };
  if (past < 86400) return { value: Math.round(seconds / 3600), unit: "hour" };
  return { value: Math.round(seconds / 86400), unit: "day" };
}

/** Whether the page, brought back to the front, should read the briefing again. */
export function isStale(loadedAt, now, maxAge = STALE_MS) {
  return !Number.isFinite(loadedAt) || now - loadedAt >= maxAge;
}

/** What a kind of highlight is called on its row. */
export const KIND_LABEL = { thesis: "观点", filing: "新文件", alert: "提醒", task: "任务", confirm: "待确认" };

/** Where a highlight leads for review ({to, label}), and its original when it has one (the page opens it in a new tab). */
export function highlightLink(row) {
  switch (row.kind) {
    case "thesis": return row.symbol ? { to: paths.dossier(row.symbol), label: "看档案" } : { to: paths.assistant("memory"), label: "看观点" };
    case "filing": return row.symbol ? { to: paths.materials({ symbol: row.symbol }), label: "看材料" } : { to: paths.research(), label: "去研究" };
    case "alert": return row.symbol ? { to: paths.dossier(row.symbol), label: "看档案" } : { to: paths.assistant("news"), label: "看新闻" };
    case "task": return { to: paths.routines({ tab: "runs" }), label: "看运行记录" };
    default: return { to: paths.routines({ tab: "confirm" }), label: "去确认" };
  }
}

/** The four overview numbers with the page each one opens.  `unavailable` blanks the count the server could not read. */
const TILE_SOURCES = {
  holdings: ["holdings", "portfolio"],
  watching: ["watching", "watchlist", "research_queue"],
  views: ["views", "owner_views"],
  pending: ["pending", "confirm", "confirmations", "inbox"],
};
export function countTiles(counts, unavailable = []) {
  const down = (id) => TILE_SOURCES[id].some((name) => unavailable.includes(name));
  const tile = (id, label, to) => ({ id, label, to, value: down(id) ? null : counts[id] });
  return [
    tile("holdings", "持仓", paths.portfolio()),
    tile("watching", "自选", paths.research()),
    tile("views", "观点", paths.assistant("memory")),
    tile("pending", "待确认", paths.routines({ tab: "confirm" })),
  ];
}

/** Names for the parts of the briefing the server reports it could not read; an unknown part is just 「部分内容」. */
const PART_LABEL = {
  holdings: "持仓", portfolio: "持仓", watching: "自选", watchlist: "自选", research_queue: "自选", views: "观点", owner_views: "观点",
  pending: "待确认", confirm: "待确认", confirmations: "待确认", inbox: "待确认", thesis: "观点", filings: "文件", filing: "文件",
  news: "新闻", alerts: "提醒", tasks: "任务", recent: "最近的提问", threads: "最近的提问", companies: "公司", market: "行情", pinned: "固定的公司",
};
export function unavailableLabels(unavailable) {
  return [...new Set(unavailable.map((name) => PART_LABEL[name] ?? "部分内容"))];
}

/** Where a recent question continues: its bot's line when the bot is known, else the conversation itself, else the chat. */
export function recentLink(row, bots) {
  const bot = row.bot_id ? bots.find((candidate) => candidate.id === row.bot_id) : null;
  if (bot) return bot.is_default ? paths.chat() : paths.chat(bot.id);
  return isRecordId(row.conversation_id) ? paths.chatConversation(row.conversation_id) : paths.chat();
}

/** A recent question as the history jump wants it (the shape of a search hit): the exact turn, nothing more is claimed about it. */
export function recentHit(row) {
  return { conversationId: row.conversation_id, turnId: row.turn_id, botId: row.bot_id, messageId: "", role: "user", createdAt: row.at, title: row.question, snippet: row.question };
}

/**
 * Where a jump to a turn goes, as the search dialog does it: the bot's line (the default bot's is /chat), else the conversation's own page.
 * `botId` is what the chat page will show there (null on the conversation page); `jump` is false when the hit cannot name a turn (then the page is just opened).
 */
export function turnTarget(hit, bots) {
  const jump = isRecordId(hit.conversationId) && Boolean(hit.turnId);
  if (hit.botId) {
    const bot = bots.find((candidate) => candidate.id === hit.botId);
    return { path: bot?.is_default ? paths.chat() : paths.chat(hit.botId), botId: hit.botId, jump };
  }
  return { path: isRecordId(hit.conversationId) ? paths.chatConversation(hit.conversationId) : paths.chat(), botId: null, jump };
}

/** A click the page handles itself; a modified one (new tab, new window, download) or a non-primary button is left to the link's address. */
export function isPlainClick(event) {
  return event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey && !event.defaultPrevented;
}
