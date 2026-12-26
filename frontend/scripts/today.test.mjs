import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { PATTERNS, homePath, paths } from "../src/routes.mjs";
import { activeArea, activeItem, areaPath, needsLogin } from "../src/shell-nav.mjs";
import { pageItems } from "../src/command-items.mjs";
import {
  COMPANY_PREVIEW, MAX_HIGHLIGHTS, MAX_RECENT, agoParts, companyName, companyQuote, companyStatus, countTiles, earningsCalendar, easternDate, greeting, highlightLink, isQuiet, isStale, longDate,
  normalizeToday, orderCompanies, quickStart, recentLink, shortDay, sourceUrl, unavailableLabels, visibleCompanies,
} from "../src/app/today/today-model.mjs";

const src = (path) => readFileSync(new URL(`../src/${path}`, import.meta.url), "utf8");
const CONVERSATION = "6f1c2d3e-0000-4000-8000-000000000001";
const NOW = Date.parse("2026-12-26T09:00:00Z");

const highlight = (id, extra = {}) => ({ id, kind: "thesis", symbol: "AAPL", title: `标题 ${id}`, detail: "说明", at: "2026-12-26T08:00:00Z", source_url: null, ...extra });
const briefing = (extra = {}) => ({
  as_of: "2026-12-26T09:00:00Z", counts: { holdings: 2, watching: 5, views: 3, pending: 1 },
  companies: [{ symbol: "MSFT", name: "微软", held: false, watched: true, view: null }, { symbol: "AAPL", name: "苹果", held: true, watched: true, view: "看好服务收入" }],
  highlights: [highlight("a")], recent: [{ conversation_id: CONVERSATION, turn_id: "t1", bot_id: "b1", bot_name: "新闻", question: "AAPL 财报怎么看？", at: "2026-12-26T08:30:00Z" }],
  unavailable: [], ...extra,
});

test("addresses: /today and the dossier, both in the route map", () => {
  assert.equal(paths.today(), "/today");
  assert.equal(PATTERNS.today, "/today");
  assert.equal(paths.dossier("aapl"), "/research/c/AAPL/dossier");
  assert.equal(PATTERNS.dossier, "/research/c/:symbol/dossier");
  assert.equal(paths.dossier("BRK.B"), "/research/c/BRK.B/dossier");
});

test("where the app opens: the owner on 今天, a guest in the chat, a typed address kept", () => {
  assert.equal(homePath("personal"), "/today");
  assert.equal(homePath("personal", "/"), "/today");
  assert.equal(homePath("personal", "/login"), "/today");
  assert.equal(homePath("personal", null), "/today");
  assert.equal(homePath("guest"), "/chat");
  assert.equal(homePath("guest", "/login"), "/chat");
  assert.equal(homePath("personal", "/chat"), "/chat", "an explicit #/chat stays");
  assert.equal(homePath("personal", "/portfolio"), "/portfolio");
  assert.equal(homePath(null), "/chat");
});

test("the shell: 今天 is the owner's first area, a guest meets the login notice, the palette lists it for the owner only", () => {
  assert.equal(activeArea("/today"), "today");
  assert.equal(activeItem("/today"), null);
  assert.equal(areaPath("today"), "/today");
  assert.equal(activeArea("/chat"), "chat");
  assert.equal(activeArea("/research/c/AAPL/dossier"), "research");
  assert.equal(needsLogin("/today"), true);
  assert.ok(pageItems({ personal: true }).some((page) => page.path === "/today"));
  assert.ok(!pageItems({ personal: false }).some((page) => page.path === "/today"));
});

test("wiring: both routes, the redirects, the login, the bare address and the navigation", () => {
  const router = src("app/router.tsx");
  assert.match(router, /path: PATTERNS\.today, \.\.\.page\(\(\) => import\("\.\/today\/TodayPage"\), "TodayPage"\)/);
  assert.match(router, /path: PATTERNS\.dossier, \.\.\.page\(\(\) => import\("\.\/research\/DossierPage"\), "DossierPage"\)/);
  assert.match(router, /index: true, Component: Home/);
  assert.match(router, /path: PATTERNS\.login, Component: Home/);
  assert.match(router, /homePath\(getChatMode\(\)\)/);
  const login = src("app/LoginPage.tsx");
  assert.match(login, /navigate\(homePath\(mode, /);
  assert.match(src("app/session.tsx"), /state=\{pathname === "\/" \? null : \{ target: pathname \}\}/);
  const bridge = src("app/legacy-bridge.ts");
  assert.match(bridge, /if \(isBare\(window\.location\.hash\)\) return;/);
  assert.match(src("app/shell/AppSidebar.tsx"), /\{props\.personal && <SidebarGroup>\s*<SidebarMenu><NavLeaf area="today"/);
  const bar = src("app/shell/MobileTabBar.tsx");
  assert.match(bar, /const OWNER_TABS: Tab\[\] = \[\{ area: "today", label: "今天"/);
  assert.match(bar, /props\.personal \? OWNER_TABS : TABS/);
  assert.match(src("app/shell/MoreDrawer.tsx"), /paths\.portfolio\(\)/);
});

test("the page reads once for the owner and writes nothing", () => {
  const page = src("app/today/TodayPage.tsx"), api = src("api/today.ts");
  assert.match(page, /return ws\.personal \? <TodayContent \/> : null;/);
  assert.match(api, /ownerJson<Today>\("today", \{ signal \}/);
  assert.doesNotMatch(api, /method:/);
  assert.match(page, /visibilitychange/);
  for (const text of [page, src("app/today/TodaySections.tsx")]) assert.doesNotMatch(text, /markBotRead|setInboxStatus|dangerouslySetInnerHTML/);
});

test("normalizeToday keeps a good answer, drops what cannot be drawn, caps and de-duplicates", () => {
  const today = normalizeToday(briefing({ highlights: [highlight("a"), highlight("a"), highlight("b", { kind: "other" }), highlight("", {}), highlight("c", { title: "  " })] }));
  assert.deepEqual(today.highlights.map((row) => row.id), ["a"]);
  assert.deepEqual(today.counts, { holdings: 2, watching: 5, views: 3, pending: 1 });
  assert.equal(normalizeToday(null), null);
  assert.equal(normalizeToday("x"), null);
  const many = normalizeToday(briefing({ highlights: Array.from({ length: 20 }, (_, i) => highlight(`h${i}`)) }));
  assert.equal(many.highlights.length, MAX_HIGHLIGHTS);
  const threads = normalizeToday(briefing({ recent: Array.from({ length: 9 }, (_, i) => ({ conversation_id: CONVERSATION, turn_id: `t${i}`, bot_id: null, bot_name: null, question: "问", at: "" })) }));
  assert.equal(threads.recent.length, MAX_RECENT);
});

test("normalizeToday makes strings plain and numbers safe, and tolerates a missing part", () => {
  const today = normalizeToday({ counts: { holdings: -3, watching: "7", views: 2.9, pending: NaN }, highlights: [highlight("a", { title: "a\u0000b\nc", detail: "x".repeat(400), symbol: "<img>", at: "soon" })] });
  assert.deepEqual(today.counts, { holdings: 0, watching: 0, views: 2, pending: 0 });
  assert.equal(today.highlights[0].title, "a b c");
  assert.equal(today.highlights[0].detail.length, 280);
  assert.ok(today.highlights[0].detail.endsWith("…"));
  assert.equal(today.highlights[0].symbol, null);
  assert.equal(today.highlights[0].at, "");
  assert.deepEqual([today.companies, today.recent, today.unavailable], [[], [], []]);
});

test("source links: http and https only", () => {
  assert.equal(sourceUrl("https://www.sec.gov/a?b=1"), "https://www.sec.gov/a?b=1");
  assert.equal(sourceUrl("http://example.com"), "http://example.com/");
  for (const bad of ["javascript:alert(1)", "data:text/html,x", "/relative", "", null, 5]) assert.equal(sourceUrl(bad), null, String(bad));
  assert.equal(normalizeToday(briefing({ highlights: [highlight("a", { source_url: "javascript:alert(1)" })] })).highlights[0].source_url, null);
});

test("companies: held first, in the given order within each group; duplicates and bad codes are dropped", () => {
  const ordered = normalizeToday(briefing()).companies.map((company) => company.symbol);
  assert.deepEqual(ordered, ["AAPL", "MSFT"]);
  const rows = [{ symbol: "A", held: false }, { symbol: "B", held: true }, { symbol: "C", held: false }, { symbol: "D", held: true }];
  assert.deepEqual(orderCompanies(rows).map((row) => row.symbol), ["B", "D", "A", "C"]);
  const cleaned = normalizeToday(briefing({ companies: [{ symbol: "aapl", held: true }, { symbol: "AAPL", held: false }, { symbol: "not a ticker" }, { symbol: "" }] }));
  assert.deepEqual(cleaned.companies.map((company) => [company.symbol, company.held]), [["AAPL", true]]);
});

test("each highlight leads to where it is reviewed", () => {
  assert.deepEqual(highlightLink({ kind: "thesis", symbol: "AAPL" }), { to: "/research/c/AAPL/dossier", label: "看档案" });
  assert.deepEqual(highlightLink({ kind: "thesis", symbol: null }), { to: "/assistant/memory", label: "看观点" });
  assert.deepEqual(highlightLink({ kind: "filing", symbol: "AAPL" }), { to: "/research/materials?symbol=AAPL", label: "看材料" });
  assert.deepEqual(highlightLink({ kind: "filing", symbol: null }), { to: "/research", label: "去研究" });
  assert.equal(highlightLink({ kind: "alert", symbol: "NVDA" }).to, "/research/c/NVDA/dossier");
  assert.equal(highlightLink({ kind: "alert", symbol: null }).to, "/assistant/news");
  assert.equal(highlightLink({ kind: "task", symbol: null }).to, "/routines?tab=runs");
  assert.deepEqual(highlightLink({ kind: "confirm", symbol: "AAPL" }), { to: "/routines?tab=confirm", label: "去确认" });
});

test("the overview: four counts, each linking to its page; a count the server could not read is blank", () => {
  const tiles = countTiles({ holdings: 2, watching: 5, views: 3, pending: 1 });
  assert.deepEqual(tiles.map((tile) => [tile.id, tile.value, tile.to]), [
    ["holdings", 2, "/portfolio"], ["watching", 5, "/research"], ["views", 3, "/assistant/memory"], ["pending", 1, "/routines?tab=confirm"],
  ]);
  const partly = countTiles({ holdings: 0, watching: 5, views: 0, pending: 0 }, ["portfolio", "inbox"]);
  assert.deepEqual(partly.map((tile) => tile.value), [null, 5, 0, null]);
});

test("unavailable parts are named once; an unknown part is 部分内容", () => {
  assert.deepEqual(unavailableLabels(["holdings", "portfolio", "filings", "mystery"]), ["持仓", "文件", "部分内容"]);
  assert.deepEqual(unavailableLabels([]), []);
});

test("a recent question continues its bot, else its conversation, else the chat", () => {
  const bots = [{ id: "b1", is_default: false }, { id: "b0", is_default: true }];
  assert.equal(recentLink({ bot_id: "b1", conversation_id: CONVERSATION }, bots), "/chat/b1");
  assert.equal(recentLink({ bot_id: "b0", conversation_id: CONVERSATION }, bots), "/chat");
  assert.equal(recentLink({ bot_id: "gone", conversation_id: CONVERSATION }, bots), `/chat/c/${CONVERSATION}`);
  assert.equal(recentLink({ bot_id: null, conversation_id: CONVERSATION }, bots), `/chat/c/${CONVERSATION}`);
  assert.equal(recentLink({ bot_id: null, conversation_id: "not-an-id" }, bots), "/chat");
});

test("quiet means nothing to show and nothing waiting", () => {
  assert.equal(isQuiet(normalizeToday({})), true);
  assert.equal(isQuiet(normalizeToday(briefing())), false);
  assert.equal(isQuiet(normalizeToday({ counts: { pending: 1 } })), false);
  assert.equal(isQuiet(null), false);
});

test("greeting follows the hour; the date is long and local", () => {
  assert.deepEqual([0, 4, 5, 10, 11, 12, 13, 17, 18, 23].map(greeting), ["夜深了", "夜深了", "早上好", "早上好", "中午好", "中午好", "下午好", "下午好", "晚上好", "晚上好"]);
  const text = longDate(new Date(2026, 11, 26, 12), "zh-CN");
  assert.match(text, /12月26日/);
  assert.match(text, /星期六/);
});

test("time since: minutes, hours, days; nothing for the last minute, the future or a bad time", () => {
  const ago = (ms) => agoParts(new Date(NOW - ms).toISOString(), NOW);
  assert.equal(ago(30_000), null);
  assert.deepEqual(ago(5 * 60_000), { value: -5, unit: "minute" });
  assert.deepEqual(ago(3 * 3_600_000), { value: -3, unit: "hour" });
  assert.deepEqual(ago(2 * 86_400_000), { value: -2, unit: "day" });
  assert.equal(ago(-60_000), null);
  assert.equal(agoParts("soon", NOW), null);
});

test("a page brought back to the front reads again only when the answer is old", () => {
  assert.equal(isStale(0, NOW), true);
  assert.equal(isStale(NOW - 10_000, NOW), false);
  assert.equal(isStale(NOW - 60_000, NOW), true);
  assert.equal(isStale(NOW - 10_000, NOW, 5_000), true);
});

test("companies: stored close and dates pass through only when sent and valid; an old answer keeps its shape", () => {
  const [plain] = normalizeToday(briefing({ companies: [{ symbol: "AAPL", name: "苹果", held: true }] })).companies;
  assert.deepEqual(Object.keys(plain), ["symbol", "name", "held", "watched", "view"]);
  const rows = normalizeToday(briefing({ companies: [
    { symbol: "AAPL", close: 123.45, price_date: "2026-12-24", earnings_date: "2027-01-29" },
    { symbol: "MSFT", close: 0, price_date: "2026-02-30", earnings_date: "soon" },
    { symbol: "NVDA", close: "9", price_date: null, earnings_date: null },
    { symbol: "TSLA", close: Infinity, price_date: "2026-12-24T00:00:00Z" },
  ] })).companies;
  const by = Object.fromEntries(rows.map((row) => [row.symbol, row]));
  assert.deepEqual([by.AAPL.close, by.AAPL.price_date, by.AAPL.earnings_date], [123.45, "2026-12-24", "2027-01-29"]);
  assert.deepEqual([by.MSFT.close, by.MSFT.price_date, by.MSFT.earnings_date], [null, null, null]);
  assert.deepEqual([by.NVDA.close, by.NVDA.price_date, by.NVDA.earnings_date], [null, null, null]);
  assert.deepEqual([by.TSLA.close, by.TSLA.price_date, "earnings_date" in by.TSLA], [null, null, false]);
});

test("company rows: name only when it adds something, status names what is kept, price only with its day", () => {
  assert.equal(companyName({ symbol: "SPY", name: "spy" }), "");
  assert.equal(companyName({ symbol: "SPY", name: "" }), "");
  assert.equal(companyName({ symbol: "AAPL", name: "苹果" }), "苹果");
  assert.equal(companyStatus({ held: true, watched: true, view: "x" }), "持有");
  assert.equal(companyStatus({ held: false, watched: true, view: null }), "自选");
  assert.equal(companyStatus({ held: false, watched: false, view: "看好" }), "有观点");
  assert.equal(companyStatus({ held: false, watched: false, view: null }), "已保存");
  assert.deepEqual(companyQuote({ close: 1234.5, price_date: "2026-12-24" }, "en-US"), { close: "1,234.50", date: "2026-12-24", label: "Dec 24" });
  assert.equal(companyQuote({ close: 10, price_date: null }), null);
  assert.equal(companyQuote({ close: null, price_date: "2026-12-24" }), null);
  assert.equal(companyQuote({}), null);
  assert.match(shortDay("2026-12-24", "zh-CN"), /12月24日/);
  assert.equal(shortDay("bad"), "");
});

test("the company list: a first few, all of them once expanded (pinned-only included)", () => {
  const rows = Array.from({ length: 10 }, (_, i) => ({ symbol: `C${String.fromCharCode(65 + i)}`, held: i < 3, watched: false, view: null }));
  assert.equal(visibleCompanies(rows, false).length, COMPANY_PREVIEW);
  assert.equal(visibleCompanies(rows, true).length, 10);
  assert.equal(visibleCompanies(rows.slice(0, 3), false).length, 3);
  const page = src("app/today/TodaySections.tsx");
  assert.doesNotMatch(page, /全部自选/);
  assert.match(page, /aria-expanded=\{expanded\}/);
});

test("earnings calendar: Eastern dates, soonest first, today kept, past and invalid left out, capped", () => {
  assert.equal(easternDate(NOW), "2026-12-26");
  assert.equal(easternDate(Date.parse("2026-12-26T03:00:00Z")), "2026-12-25");
  const rows = [
    { symbol: "LATE", held: false, earnings_date: "2027-02-01" },
    { symbol: "PAST", held: false, earnings_date: "2026-12-25" },
    { symbol: "NONE", held: false },
    { symbol: "TODAY", held: true, earnings_date: "2026-12-26" },
    { symbol: "TWIN", held: false, earnings_date: "2027-02-01" },
    { symbol: "BAD", held: false, earnings_date: "2027-13-01" },
  ];
  assert.deepEqual(earningsCalendar(rows, NOW), [
    { symbol: "TODAY", held: true, date: "2026-12-26" }, { symbol: "LATE", held: false, date: "2027-02-01" }, { symbol: "TWIN", held: false, date: "2027-02-01" },
  ]);
  assert.equal(earningsCalendar(rows, NOW, 1).length, 1);
  assert.deepEqual(earningsCalendar([], NOW), []);
});

test("quick start: points at the first company when there is no view; silent once there is one or the count is unreadable", () => {
  const quiet = (extra = {}) => normalizeToday(briefing({ counts: { holdings: 3, watching: 7, views: 0, pending: 0 }, highlights: [], companies: [{ symbol: "MSFT", held: false }, { symbol: "AAPL", held: true }], ...extra }));
  assert.deepEqual(quickStart(quiet()), { symbol: "AAPL", to: "/research/c/AAPL/dossier" });
  assert.equal(quickStart(quiet({ counts: { holdings: 3, watching: 7, views: 2, pending: 0 } })), null);
  assert.equal(quickStart(quiet({ companies: [{ symbol: "AAPL", view: "看好" }] })), null);
  assert.equal(quickStart(quiet({ unavailable: ["views"] })), null);
  assert.equal(quickStart(quiet({ companies: [] })), null);
  assert.equal(quickStart(null), null);
});

test("a quiet day: no repeated empty copy, 接着问 sits in the main column, the calendar is drawn only with dates", () => {
  const sections = src("app/today/TodaySections.tsx"), page = src("app/today/TodayPage.tsx");
  assert.doesNotMatch(sections, /最近几天没有新的动态/);
  assert.doesNotMatch(page, /今天没有新的动态/, "no empty reassurance is written in the page: leadKey decides when it may be said");
  assert.match(page, /leadKey\(today, status\)/);
  assert.match(page, /<Highlights[\s\S]*<Recent[\s\S]*<QuickStart[\s\S]*<Companies[\s\S]*<\/div>\s*<Earnings/);
  assert.match(sections, /财报日历/);
  assert.match(sections, /t\("预计"\)[\s\S]*t\("美东"\)/);
});
