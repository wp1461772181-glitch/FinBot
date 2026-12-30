import assert from "node:assert/strict";
import test from "node:test";
import { DESK_KINDS, DESK_REGISTRY, HINT_MAX_IDS, HINT_TTL_MS, badgeToneClass, buildHint, clampPage, draftTitle, hintKey, isExpired, isValidId, mergeDraft, msUntilExpiry, normalizeAsOf, pageCount, pageOfRow, pageSizeFor, paginate, rowNumber, searchRows, selectedRow, toggleSelection, toneClass } from "../src/app/desk/desk-card-model.mjs";

const U = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const rows = (n) => Array.from({ length: n }, (_, i) => ({ id: U(i + 1), title: `任务 ${i + 1}`, detail: `明细 ${i + 1}`, meta: `下次 ${i + 1}` }));
const AS_OF = "2026-12-30T06:50:20.609Z", NOW = Date.parse(AS_OF) + 1000;
const base = { kind: "routines", surface: "inline", selection: null, asOf: AS_OF, loading: false, error: false, now: NOW };

test("the registry has exactly the three kinds, each with its complete page on an existing path", () => {
  assert.deepEqual([...DESK_KINDS], ["routines", "portfolio", "memory"]);
  assert.deepEqual(Object.keys(DESK_REGISTRY), ["routines", "portfolio", "memory"]);
  assert.equal(DESK_REGISTRY.routines.href(), "/routines");
  assert.equal(DESK_REGISTRY.portfolio.href(), "/portfolio");
  assert.equal(DESK_REGISTRY.memory.href(), "/assistant/memory");
});

test("an inline card shows 4 rows a page, a panel 8", () => {
  assert.equal(pageSizeFor("inline"), 4);
  assert.equal(pageSizeFor("panel"), 8);
  assert.equal(paginate(rows(10), 0, pageSizeFor("inline")).items.length, 4);
  assert.equal(paginate(rows(10), 0, pageSizeFor("panel")).items.length, 8);
});

test("paging: ranges, the last short page, out-of-range pages are clamped, an empty list has one empty page", () => {
  const p = paginate(rows(10), 2, 4);
  assert.deepEqual([p.page, p.pages, p.total, p.first, p.last, p.items.length], [2, 3, 10, 9, 10, 2]);
  assert.equal(paginate(rows(10), 99, 4).page, 2);
  assert.equal(paginate(rows(10), -3, 4).page, 0);
  assert.equal(clampPage(Number.NaN, 10, 4), 0);
  const empty = paginate([], 5, 4);
  assert.deepEqual([empty.page, empty.pages, empty.first, empty.last, empty.items.length], [0, 1, 0, 0, 0]);
  assert.equal(pageCount(8, 8), 1);
  assert.equal(pageCount(9, 8), 2);
});

test("row numbers are 1-based within the visible page", () => {
  const p = paginate(rows(10), 1, 4);
  assert.deepEqual(p.items.map((_, i) => rowNumber(i)), [1, 2, 3, 4]);
  assert.equal(p.items[0].title, "任务 5");
});

test("search keeps the order, matches every word in any field, ignores case", () => {
  const list = [
    { id: "a", title: "NVDA 周报", detail: "每周一", meta: "已启用", badge: "Weekly" },
    { id: "b", title: "AAPL 财报", detail: "每季", meta: "已停用" },
    { id: "c", title: "nvda 价格提醒", detail: "", meta: "" },
  ];
  assert.deepEqual(searchRows(list, "  ").map((r) => r.id), ["a", "b", "c"]);
  assert.deepEqual(searchRows(list, "NVDA").map((r) => r.id), ["a", "c"]);
  assert.deepEqual(searchRows(list, "nvda 已启用").map((r) => r.id), ["a"]);
  assert.deepEqual(searchRows(list, "weekly").map((r) => r.id), ["a"]);
  assert.deepEqual(searchRows(list, "zzz"), []);
});

test("tapping the selected row again deselects; a selection a refresh removed is not found", () => {
  assert.equal(toggleSelection(null, "x"), "x");
  assert.equal(toggleSelection("x", "x"), null);
  assert.equal(toggleSelection("x", "y"), "y");
  assert.equal(selectedRow(rows(3), U(2)).title, "任务 2");
  assert.equal(selectedRow(rows(3), U(9)), undefined);
  assert.equal(selectedRow(rows(3), null), undefined);
});

test("ids: routines and memory are UUIDs, portfolio are upper-case symbols", () => {
  assert.equal(isValidId("routines", U(1)), true);
  assert.equal(isValidId("memory", "not-a-uuid"), false);
  assert.equal(isValidId("portfolio", "NVDA"), true);
  assert.equal(isValidId("portfolio", "BRK.B"), true);
  assert.equal(isValidId("portfolio", "nvda"), false);
  assert.equal(isValidId("portfolio", "A B"), false);
  assert.equal(isValidId("portfolio", U(1)), false);
  assert.equal(isValidId("other", "NVDA"), false);
});

test("the hint has the visible ids in order, the selected one when visible, and the read time as ISO UTC; no titles", () => {
  const list = rows(4);
  const hint = buildHint({ ...base, rows: list, selection: U(2), asOf: "2026-12-30T14:50:20.609+08:00" });
  assert.deepEqual(hint, { kind: "routines", surface: "inline", ids: [U(1), U(2), U(3), U(4)], selected: U(2), as_of: AS_OF });
  assert.deepEqual(Object.keys(hint).sort(), ["as_of", "ids", "kind", "selected", "surface"]);
  assert.equal(buildHint({ ...base, rows: list, selection: U(9) }).selected, undefined);
  assert.equal("selected" in buildHint({ ...base, rows: list }), false);
});

test("the hint follows the page and the search (the order the owner sees)", () => {
  const all = rows(10);
  const second = paginate(all, 1, 4).items;
  assert.deepEqual(buildHint({ ...base, rows: second }).ids, [U(5), U(6), U(7), U(8)]);
  const found = paginate(searchRows(all, "任务 9"), 0, 4).items;
  assert.deepEqual(buildHint({ ...base, rows: found }).ids, [U(9)]);
});

test("the hint is null while loading, on error, with no rows, without a valid time, and after it expired", () => {
  const list = rows(2);
  assert.equal(buildHint({ ...base, rows: list, loading: true }), null);
  assert.equal(buildHint({ ...base, rows: list, error: true }), null);
  assert.equal(buildHint({ ...base, rows: [] }), null);
  assert.equal(buildHint({ ...base, rows: list, asOf: "" }), null);
  assert.equal(buildHint({ ...base, rows: list, asOf: "yesterday" }), null);
  assert.equal(buildHint({ ...base, rows: list, now: Date.parse(AS_OF) + HINT_TTL_MS + 1 }), null);
  assert.notEqual(buildHint({ ...base, rows: list, now: Date.parse(AS_OF) + HINT_TTL_MS }), null);
  assert.equal(buildHint({ ...base, kind: "bogus", rows: list }), null);
  assert.equal(buildHint({ ...base, surface: "page", rows: list }), null);
});

test("ids are untrusted: invalid and repeated ones are dropped, at most ten are sent, none valid means no hint", () => {
  const mixed = [{ id: U(1) }, { id: "<script>" }, { id: U(1) }, { id: U(2) }];
  assert.deepEqual(buildHint({ ...base, rows: mixed }).ids, [U(1), U(2)]);
  assert.equal(buildHint({ ...base, rows: [{ id: "x" }, { id: "" }] }), null);
  assert.equal(buildHint({ ...base, rows: rows(25) }).ids.length, HINT_MAX_IDS);
  assert.deepEqual(buildHint({ ...base, kind: "portfolio", rows: [{ id: "NVDA" }, { id: "aapl" }] }).ids, ["NVDA"]);
});

test("hintKey is equal for equal hints and differs when anything changes", () => {
  const a = buildHint({ ...base, rows: rows(3), selection: U(1) }), b = buildHint({ ...base, rows: rows(3), selection: U(1) });
  assert.notEqual(a, b);
  assert.equal(hintKey(a), hintKey(b));
  assert.notEqual(hintKey(a), hintKey(buildHint({ ...base, rows: rows(3), selection: U(2) })));
  assert.notEqual(hintKey(a), hintKey(buildHint({ ...base, rows: rows(2), selection: U(1) })));
  assert.notEqual(hintKey(a), hintKey(buildHint({ ...base, surface: "panel", rows: rows(3), selection: U(1) })));
  assert.equal(hintKey(null), "");
});

test("expiry: from the data's read time, with the time left", () => {
  const t0 = Date.parse(AS_OF);
  assert.equal(isExpired(AS_OF, t0 + HINT_TTL_MS), false);
  assert.equal(isExpired(AS_OF, t0 + HINT_TTL_MS + 1), true);
  assert.equal(isExpired(AS_OF, t0 - 5000), false);
  assert.equal(isExpired("", t0), false);
  assert.equal(msUntilExpiry(AS_OF, t0), HINT_TTL_MS);
  assert.equal(msUntilExpiry(AS_OF, t0 + HINT_TTL_MS * 2), 0);
  assert.equal(normalizeAsOf(" "), null);
  assert.equal(normalizeAsOf(42), null);
});

test("追问 never overwrites: an empty draft takes the reference, text is kept and the reference follows, a second tap changes nothing", () => {
  const ref = "关于任务 #2「NVDA 周报」：";
  assert.equal(mergeDraft("", ref), ref);
  assert.equal(mergeDraft("  \n", ref), ref);
  const next = mergeDraft("我想问", ref);
  assert.equal(next, `我想问\n\n${ref}`);
  assert.equal(mergeDraft(next, ref), null);
  assert.equal(mergeDraft("x", "  "), null);
});

test("a title in a draft is one short line without control characters", () => {
  assert.equal(draftTitle("  a\n\tb\u0007c  "), "a b c");
  assert.equal(Array.from(draftTitle("长".repeat(100))).length, 60);
  assert.ok(draftTitle("长".repeat(100)).endsWith("…"));
  assert.equal(draftTitle(undefined), "");
});

test("tones use the up / down colours, anything else is muted", () => {
  assert.equal(toneClass("positive"), "text-up");
  assert.equal(toneClass("negative"), "text-down");
  assert.equal(toneClass("neutral"), "text-muted-foreground");
  assert.equal(toneClass(undefined), "text-muted-foreground");
});

test("the hint lives 30 minutes, the same as the chat's publisher", () => {
  assert.equal(HINT_TTL_MS, 30 * 60 * 1000);
  const list = rows(2), t0 = Date.parse(AS_OF);
  assert.notEqual(buildHint({ ...base, rows: list, now: t0 + 20 * 60 * 1000 }), null);
  assert.equal(buildHint({ ...base, rows: list, now: t0 + 30 * 60 * 1000 + 1 }), null);
});

test("pageOfRow finds the page a selection is on, for any page size; none when absent", () => {
  const all = rows(10);
  assert.equal(pageOfRow(all, U(1), 4), 0);
  assert.equal(pageOfRow(all, U(5), 4), 1);
  assert.equal(pageOfRow(all, U(10), 4), 2);
  assert.equal(pageOfRow(all, U(6), 8), 0);
  assert.equal(pageOfRow(all, U(9), 8), 1);
  assert.equal(pageOfRow(all, U(99), 4), -1);
  assert.equal(pageOfRow(all, null, 4), -1);
  assert.equal(pageOfRow([], U(1), 4), -1);
  // landing on that page shows the selection
  assert.ok(paginate(all, pageOfRow(all, U(9), 4), 4).items.some((row) => row.id === U(9)));
});

test("a selection off the visible page is not among the page's rows (the card clears it, never quotes it)", () => {
  const all = rows(10), selection = U(6);
  assert.equal(paginate(all, 0, 4).items.some((row) => row.id === selection), false);
  assert.equal(paginate(all, 1, 4).items.some((row) => row.id === selection), true);
  assert.equal(paginate(searchRows(all, "任务 1"), 0, 4).items.some((row) => row.id === selection), false);
  // the hint of that page carries no `selected` either
  assert.equal("selected" in buildHint({ ...base, rows: paginate(all, 0, 4).items, selection }), false);
});

test("the profit / loss tone is on the badge; no tone is plain ink", () => {
  assert.equal(badgeToneClass("positive"), "text-up");
  assert.equal(badgeToneClass("negative"), "text-down");
  assert.equal(badgeToneClass("neutral"), "text-ink-2");
  assert.equal(badgeToneClass(undefined), "text-ink-2");
});
