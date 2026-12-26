import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { newJump } from "../src/history-jump.mjs";
import {
  MAX_RECENT, STALE_AFTER_MS, briefingStatus, companyStatus, isPlainClick, isVerifiedQuiet, leadKey, normalizeToday, recentHit, recentLink, turnTarget, unavailableLabels,
} from "../src/app/today/today-model.mjs";

const src = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");
const CONVERSATION = "6f1c2d3e-0000-4000-8000-000000000001";
const NOW = Date.parse("2026-12-26T09:00:00Z");
const bots = [{ id: "b0", is_default: true }, { id: "b1", is_default: false }];

const base = (extra = {}) => ({
  as_of: "2026-12-26T08:59:00Z", counts: { holdings: 1, watching: 1, views: 1, pending: 0 }, companies: [{ symbol: "AAPL", name: "苹果", held: true, watched: false, view: null }],
  highlights: [], recent: [], unavailable: [], ...extra,
});
const briefing = (extra) => normalizeToday(base(extra));
const status = (today, state = {}) => briefingStatus(today, { now: NOW, ...state });
const row = (extra = {}) => ({ conversation_id: CONVERSATION, turn_id: "t1", bot_id: "b1", bot_name: "新闻", question: "AAPL 财报怎么看？", at: "2026-12-26T08:30:00Z", ...extra });

test("recent: up to six questions, several from one conversation, each keeping its own turn", () => {
  assert.equal(MAX_RECENT, 6);
  const rows = Array.from({ length: 9 }, (_, i) => row({ turn_id: `t${i}`, question: `问题 ${i}` }));
  const today = briefing({ recent: [...rows, row({ turn_id: "t0", question: "重复的 turn" })] });
  assert.deepEqual(today.recent.map((r) => r.turn_id), ["t0", "t1", "t2", "t3", "t4", "t5"]);
  assert.ok(today.recent.every((r) => r.conversation_id === CONVERSATION));
});

test("a recent question jumps to its exact turn: the hit carries the turn and the question as written", () => {
  assert.deepEqual(recentHit(row()), {
    conversationId: CONVERSATION, turnId: "t1", botId: "b1", messageId: "", role: "user", createdAt: "2026-12-26T08:30:00Z", title: "AAPL 财报怎么看？", snippet: "AAPL 财报怎么看？",
  });
  assert.equal(recentHit(row({ bot_id: null })).botId, null);
});

test("the jump target: the bot's line, /chat for the default bot, the conversation page without a bot", () => {
  assert.deepEqual(turnTarget(recentHit(row()), bots), { path: "/chat/b1", botId: "b1", jump: true });
  assert.deepEqual(turnTarget(recentHit(row({ bot_id: "b0" })), bots), { path: "/chat", botId: "b0", jump: true });
  assert.deepEqual(turnTarget(recentHit(row({ bot_id: "gone" })), bots), { path: "/chat/gone", botId: "gone", jump: true }, "as the search dialog does");
  assert.deepEqual(turnTarget(recentHit(row({ bot_id: null })), bots), { path: `/chat/c/${CONVERSATION}`, botId: null, jump: true });
  assert.deepEqual(turnTarget(recentHit(row({ bot_id: null, conversation_id: "x" })), bots), { path: "/chat", botId: null, jump: false });
  assert.equal(turnTarget(recentHit(row({ turn_id: "" })), bots).jump, false);
});

test("the target agrees with the address the recent row links to", () => {
  for (const botId of ["b0", "b1", null]) {
    const r = row({ bot_id: botId });
    assert.equal(turnTarget(recentHit(r), bots).path, recentLink(r, bots));
  }
});

test("the jump started for a hit expects the target path and leaves from where the page is", () => {
  const target = turnTarget(recentHit(row({ bot_id: "b0" })), bots);
  const jump = { ...newJump({ ...recentHit(row({ bot_id: "b0" })), botId: target.botId }, { path: target.path, now: 1 }), startPath: "/today" };
  assert.deepEqual([jump.turnId, jump.conversationId, jump.botId, jump.expectedPath, jump.startPath, jump.arrived], ["t1", CONVERSATION, "b0", "/chat", "/today", false]);
});

test("only a plain primary click is taken over: modifiers, other buttons and a handled click keep the link", () => {
  const click = (extra = {}) => ({ button: 0, metaKey: false, ctrlKey: false, shiftKey: false, altKey: false, defaultPrevented: false, ...extra });
  assert.equal(isPlainClick(click()), true);
  for (const extra of [{ metaKey: true }, { ctrlKey: true }, { shiftKey: true }, { altKey: true }, { button: 1 }, { button: 2 }, { defaultPrevented: true }]) assert.equal(isPlainClick(click(extra)), false, JSON.stringify(extra));
});

test("the hook and the row: start the shared jump, navigate only when elsewhere, keep the link and the keyboard", () => {
  const hook = src("app/chat/use-turn-link.ts"), sections = src("app/today/TodaySections.tsx");
  assert.match(hook, /export function useTurnLink\(\): \(hit: HistoryHit\) => void/);
  assert.match(hook, /historyJumpStore\.start\(\{ \.\.\.newJump\(/);
  assert.match(hook, /startPath: from/);
  assert.match(hook, /if \(target\.path !== from\) go\(target\.path\)/);
  assert.match(sections, /<Link to=\{recentLink\(row, bots\)\} onClick=\{event => \{ if \(!isPlainClick\(event\)\) return; event\.preventDefault\(\); openTurn\(recentHit\(row\)\); \}\}/);
});

test("a day with an unread part is never called quiet", () => {
  const quiet = briefing({ counts: { holdings: 0, watching: 0, views: 0, pending: 0 }, companies: [] });
  assert.equal(isVerifiedQuiet(quiet, status(quiet)), true);
  assert.equal(leadKey(quiet, status(quiet)), "最近 7 天没有新的动态。");
  for (const part of ["inbox", "filings", "thesis", "holdings", "mystery"]) {
    const partial = briefing({ unavailable: [part] });
    assert.equal(status(partial).kind, "partial", part);
    assert.equal(leadKey(partial, status(partial)), "有些内容没读到，暂时不能确认有没有新动态。", part);
    assert.equal(isVerifiedQuiet(partial, status(partial)), false, part);
  }
});

test("quotes, pinned companies and recent questions that could not be read are named, but do not hide a quiet week", () => {
  const today = briefing({ unavailable: ["market", "pinned", "recent"], counts: { holdings: 0, watching: 0, views: 0, pending: 0 }, companies: [] });
  assert.deepEqual(unavailableLabels(today.unavailable), ["行情", "固定的公司", "最近的提问"]);
  assert.equal(status(today).kind, "ready");
  assert.equal(leadKey(today, status(today)), "最近 7 天没有新的动态。");
  assert.equal(isVerifiedQuiet(today, status(today)), false, "the empty page waits until everything was read");
});

test("loading, failed, stale and ready are told apart", () => {
  assert.equal(status(null, { loading: true }).kind, "loading");
  assert.equal(status(null, { failed: true }).kind, "failed");
  assert.equal(status(null, { failed: true }).asOf, "");
  const today = briefing();
  assert.deepEqual(status(today), { kind: "ready", stale: false, partial: false, refreshing: false, asOf: "2026-12-26T08:59:00Z" });
  assert.equal(status(today, { loading: true }).refreshing, true);
  const old = briefing({ as_of: new Date(NOW - STALE_AFTER_MS).toISOString() });
  assert.equal(status(old).kind, "stale");
  assert.equal(status(briefing({ as_of: new Date(NOW - STALE_AFTER_MS + 1000).toISOString() })).kind, "ready");
  assert.equal(status(briefing({ as_of: new Date(NOW + 60_000).toISOString() })).kind, "ready", "a clock a little ahead is not old");
});

test("a failed refresh over an old answer is stale: no reassurance, the time stays, retry is offered", () => {
  const quiet = briefing({ counts: { holdings: 0, watching: 0, views: 0, pending: 0 }, companies: [] });
  const failed = status(quiet, { failed: true });
  assert.equal(failed.kind, "stale");
  assert.equal(failed.asOf, "2026-12-26T08:59:00Z");
  assert.equal(leadKey(quiet, failed), "内容可能已过期，请刷新。");
  assert.equal(isVerifiedQuiet(quiet, failed), false);
  const old = status(quiet, { now: NOW + STALE_AFTER_MS });
  assert.equal(leadKey(quiet, old), "内容可能已过期，请刷新。");
  const page = src("app/today/TodayPage.tsx"), sections = src("app/today/TodaySections.tsx");
  assert.match(page, /briefingStatus\(today, \{ failed: load\.error != null/);
  assert.match(page, /<Freshness status=\{status\} onRetry=\{\(\) => void reload\(\)\} \/>/);
  assert.match(sections, /status\.stale && [\s\S]*onClick=\{onRetry\}/);
  assert.match(sections, /<time dateTime=\{status\.asOf\}>/);
});

test("what waits for him or has been found is still said, whatever else is missing or old", () => {
  const waiting = briefing({ counts: { holdings: 0, watching: 0, views: 0, pending: 2 }, unavailable: ["inbox"] });
  assert.equal(leadKey(waiting, status(waiting, { failed: true })), "有事情等你确认。");
  const found = briefing({ highlights: [{ id: "a", kind: "alert", symbol: "AAPL", title: "标题", detail: "", at: "2026-12-26T08:00:00Z", source_url: null }], unavailable: ["filings"] });
  assert.equal(leadKey(found, status(found)), "先看下面这几条。");
});

test("company labels: pinned only, market close with its day", () => {
  assert.equal(companyStatus({ held: false, watched: false, view: null, pinned: true }), "已固定");
  assert.equal(companyStatus({ held: false, watched: false, view: null, pinned: false }), "已保存");
  assert.equal(companyStatus({ held: false, watched: true, view: null, pinned: true }), "自选");
  const [plain, pinned] = briefing({ companies: [{ symbol: "AAPL" }, { symbol: "AMD", pinned: true }, { symbol: "NVDA", pinned: "yes" }] }).companies;
  assert.equal("pinned" in plain, false);
  assert.equal(pinned.pinned, true);
  assert.equal(briefing({ companies: [{ symbol: "NVDA", pinned: "yes" }] }).companies[0].pinned, false);
  assert.match(src("app/today/TodaySections.tsx"), /t\("收盘"\)[\s\S]*quote\.label/);
});
