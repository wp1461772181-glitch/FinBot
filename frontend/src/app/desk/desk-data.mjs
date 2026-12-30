// What the chat's live views (routines, portfolio, memory) read and how a row is made from it.  Pure, so a node test holds it; use-desk-data.ts is the hook.
// Nothing here is written to any storage: the store lives in memory and goes with the page.

import { chatIdentityKeys, currentChatMode } from "../../chat-identity.mjs";
import { runsLabel, scheduleLabel } from "../../inbox-items.mjs";
import { formatMoney, formatPercent, formatShares, pnlTone } from "../../portfolio-items.mjs";
import { statusKind, taskState } from "../../routine-view.mjs";
import { KIND_LABELS as MEMORY_KIND_LABELS } from "../assistant/memory/memory-view.mjs";

const TITLE_LIMIT = 140;

/** A 53-bit string hash (cyrb53).  Not a security boundary: it only keeps the credential out of keys, logs and the DOM. */
function hash(text) {
  let h1 = 0xdeadbeef, h2 = 0x41c6ce57;
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    h1 = Math.imul(h1 ^ code, 2654435761);
    h2 = Math.imul(h2 ^ code, 1597334677);
  }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
  return (4294967296 * (2097151 & h2) + (h1 >>> 0)).toString(36);
}

/** The opaque id of the signed-in personal login ("" for a guest or an unreadable storage).  Another login, another id; the credential itself is never kept. */
export function loginKey(storage) {
  try {
    if (currentChatMode(storage) !== "personal") return "";
    const credential = storage.getItem(chatIdentityKeys.personal);
    return credential ? `l${hash(credential)}` : "";
  } catch { return ""; }
}

export const deskKey = (login, kind) => `${login}|${kind}`;

const abortError = () => { const error = new Error("aborted"); error.name = "AbortError"; return error; };

/**
 * One in-memory store of the three reads, shared by every card: one request per key at a time (cards in the history, an inline card and the panel
 * share it), a short reuse window for the result, and an epoch that `invalidate` bumps so a read begun before a change is neither reused nor kept.
 * A shared request is aborted only when the last card waiting for it leaves.
 */
export function createDeskStore({ now = () => Date.now(), ttl = 5000, burst = 300 } = {}) {
  const cache = new Map();
  const flights = new Map();
  let epoch = 0;
  let lastInvalidate = -Infinity;

  function start(key, load) {
    const flight = { epoch, waiters: 0, controller: new AbortController(), promise: null };
    const startedAt = new Date(now()).toISOString();
    flight.promise = load(flight.controller.signal).then((raw) => {
      const value = { raw, asOf: startedAt };
      if (flights.get(key) === flight) {
        flights.delete(key);
        if (flight.epoch === epoch) cache.set(key, { value, at: now() });
      }
      return value;
    }, (error) => {
      if (flights.get(key) === flight) flights.delete(key);
      throw error;
    });
    flights.set(key, flight);
    return flight;
  }

  function wait(key, flight, signal) {
    return new Promise((resolve, reject) => {
      if (signal?.aborted) { reject(abortError()); return; }
      flight.waiters += 1;
      let done = false;
      const leave = () => { done = true; signal?.removeEventListener("abort", onAbort); flight.waiters -= 1; };
      const onAbort = () => {
        if (done) return;
        leave();
        if (flight.waiters === 0) {
          if (flights.get(key) === flight) flights.delete(key);
          flight.controller.abort();
        }
        reject(abortError());
      };
      signal?.addEventListener("abort", onAbort);
      flight.promise.then((value) => { if (!done) { leave(); resolve(value); } }, (error) => { if (!done) { leave(); reject(error); } });
    });
  }

  return {
    /** The read of `key`: the kept result while it is fresh (unless `force`), the request already on its way, or a new one from `load(signal)`.  Resolves `{ raw, asOf }`. */
    read(key, load, { force = false, signal } = {}) {
      const kept = cache.get(key);
      if (!force && kept && now() - kept.at < ttl) return signal?.aborted ? Promise.reject(abortError()) : Promise.resolve(kept.value);
      let flight = flights.get(key);
      if (!flight || flight.epoch !== epoch) flight = start(key, load);
      return wait(key, flight, signal);
    },
    /** Something changed (the chat settled): nothing read before now is reused.  Calls within `burst` ms of one another (every card hears the same event) count once. */
    invalidate() {
      const at = now();
      if (at - lastInvalidate < burst) return;
      lastInvalidate = at;
      epoch += 1;
      cache.clear();
    },
    /** Forget what belongs to any other login than `login`. */
    retain(login) {
      const own = `${login}|`;
      for (const key of [...cache.keys()]) if (!key.startsWith(own)) cache.delete(key);
      for (const [key, flight] of [...flights]) if (!key.startsWith(own) && flight.waiters === 0) flights.delete(key);
    },
    size: () => cache.size,
  };
}

/** The positions of the ledger, cut to what the card needs: no transactions, no plans. */
export function slimPositions(summary) {
  const positions = Array.isArray(summary?.positions) ? summary.positions : [];
  return positions.filter((p) => p && typeof p.symbol === "string" && p.symbol).map((p) => ({
    symbol: p.symbol, shares: p.shares ?? null, price: p.price ?? null, price_date: p.price_date ?? null, market_value: p.market_value ?? null,
    floating_pnl: p.floating_pnl ?? null, floating_pnl_pct: p.floating_pnl_pct ?? null,
  }));
}

/** Active profile items only (a proposed or archived one is not what the bot says it remembers). */
export function activeItems(items) {
  return (Array.isArray(items) ? items : []).filter((item) => item && typeof item.id === "string" && item.status === "active");
}

/** Active items cut to what a row shows (no quotes, no examples). */
export function slimItems(items) {
  return activeItems(items).map((i) => ({
    id: i.id, kind: i.kind, text: i.text ?? "", status: i.status, scope: i.scope, bot_id: i.bot_id ?? null, bot_name: i.bot_name ?? null,
    created_at: i.created_at ?? null, updated_at: i.updated_at ?? null,
  }));
}

/** Memory in a bot's reach: active items that are global, or belong to this bot only.  With no bot, global ones only. */
export function memoryInScope(items, botId) {
  return activeItems(items).filter((item) => {
    if (item.scope === "global") return !item.bot_id;
    return item.scope === "bot" && Boolean(botId) && item.bot_id === botId;
  });
}

const shortDate = (value) => (typeof value === "string" && /^\d{4}-\d{2}-\d{2}/.test(value) ? value.slice(0, 10) : "");
const fill = (text, values) => Object.entries(values).reduce((out, [name, value]) => out.replace(`{${name}}`, value), text);
const clip = (text) => { const chars = [...String(text ?? "").replace(/\s+/g, " ").trim()]; return chars.length > TITLE_LIMIT ? `${chars.slice(0, TITLE_LIMIT).join("")}…` : chars.join(""); };

export function taskRow(task, { t = (x) => x, locale = "zh-CN", when = (iso) => iso } = {}) {
  const state = taskState(task);
  const kind = statusKind(task.last_status);
  const detail = [scheduleLabel(task, locale), runsLabel(task, locale), task.timezone].filter(Boolean).join(" · ");
  const next = state ? "" : task.next_run_at ? fill(t("下次 {time}"), { time: when(task.next_run_at) }) : t("下次时间未知");
  const last = task.last_run_at ? fill(t("上次 {status}"), { status: task.last_status_label || t("未知") }) : t("尚未运行");
  return {
    id: task.id, title: clip(task.name) || t("未命名任务"), detail, meta: [next, last].filter(Boolean).join(" · "),
    ...(state ? { badge: t(state === "finished" ? "已结束" : "已暂停") } : {}),
    tone: kind === "success" ? "positive" : kind === "failure" ? "negative" : "neutral",
  };
}

export function positionRow(position, { t = (x) => x } = {}) {
  const symbol = String(position.symbol).toUpperCase();
  const pnl = formatMoney(position.floating_pnl, { signed: true, dash: "" });
  const pct = formatPercent(position.floating_pnl_pct, { signed: true, dash: "" });
  const tone = pnlTone(position.floating_pnl);
  return {
    id: symbol, title: symbol,
    detail: fill(t("{shares} 股 · 市值 {value}"), { shares: formatShares(position.shares), value: formatMoney(position.market_value) }),
    meta: position.price_date ? fill(t("价格日期 {date}"), { date: shortDate(position.price_date) || String(position.price_date) }) : t("价格日期未知"),
    badge: pnl ? (pct ? `${pnl} (${pct})` : pnl) : t("浮动盈亏未知"),
    tone: tone === "gain" ? "positive" : tone === "loss" ? "negative" : "neutral",
  };
}

export function memoryRow(item, { t = (x) => x } = {}) {
  const label = MEMORY_KIND_LABELS[item.kind];
  return {
    id: item.id, title: clip(item.text) || t("（空）"),
    detail: item.scope === "bot" ? item.bot_name || t("仅此 bot") : t("全局"),
    meta: shortDate(item.updated_at) || shortDate(item.created_at),
    ...(label ? { badge: t(label) } : {}),
    tone: "neutral",
  };
}

/** The rows of one kind from what was read, in the reader's words.  `botId` matters for memory only. */
export function deskRows(kind, raw, { botId = null, t, locale, when } = {}) {
  const ctx = { t, locale, when };
  if (kind === "routines") return (Array.isArray(raw) ? raw : []).filter((task) => task && typeof task.id === "string").map((task) => taskRow(task, ctx));
  if (kind === "portfolio") return slimPositions({ positions: raw }).map((position) => positionRow(position, ctx));
  if (kind === "memory") return memoryInScope(raw, botId).map((item) => memoryRow(item, ctx));
  return [];
}
