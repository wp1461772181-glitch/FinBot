import assert from "node:assert/strict";
import test from "node:test";
import {
  DRAFT_LIMIT, assumptionState, assumptionsDraft, checkEvidence, compareDraft, counterDraft, dayStamp, fitDraft, flagPhrase, judgments, safeLink, selectedPair, sinceEarlier, sortChecks, splitViews, toggleSelection, trackDraft, verdictOf,
} from "../src/app/research/dossier-model.mjs";

const check = (id, verdict, created_at, extra = {}) => ({ id, verdict, reason: `r-${id}`, form: "10-Q", accession_number: "0001-23-4", period_end: null, filed_at: null, created_at, flags: [], evidence: {}, judged_by: "m", ...extra });
const assumption = (id, checks) => ({ id, text: `假设 ${id}`, falsifier: `证伪 ${id}`, kind: "fact", status: "active", checks });
const view = (id, created_at, extra = {}) => ({ id, text: `看法 ${id}`, quote: "", status: "superseded", created_at, ended_at: null, assumptions: [], ...extra });
const dossier = (extra = {}) => ({ symbol: "AMD", name: "AMD", as_of: "2026-12-26T00:00:00Z", held: false, watched: true, views: [], filings: [], notes: [], unavailable: [], ...extra });

test("external links must be https without credentials", () => {
  assert.equal(safeLink("https://www.sec.gov/a b"), "https://www.sec.gov/a%20b");
  for (const bad of ["http://sec.gov", "javascript:alert(1)", "https://u:p@sec.gov/", "", null, "not a url"]) assert.equal(safeLink(bad), null);
});

test("an unknown verdict reads as unknown, never as holding", () => {
  assert.equal(verdictOf("holds"), "holds");
  assert.equal(verdictOf("maybe"), "unknown");
  assert.equal(verdictOf(undefined), "unknown");
});

test("an assumption shows its newest check and a change from the one before", () => {
  const s = assumptionState(assumption("a", [check("1", "holds", "2026-01-01T00:00:00Z"), check("2", "broken", "2026-03-01T00:00:00Z")]));
  assert.deepEqual([s.state, s.from, s.changed, s.count], ["broken", "holds", true, 2]);
  assert.equal(assumptionState(assumption("b", [check("1", "holds", "2026-01-01T00:00:00Z")])).changed, false);
  assert.equal(assumptionState(assumption("c", [])).state, "unchecked");
  assert.equal(assumptionState(assumption("d", [check("1", "weird", "2026-01-01T00:00:00Z")])).state, "unknown");
});

test("evidence links come from the check, else its filing, and only when valid", () => {
  const filings = [{ form: "10-Q", accession_number: "0001-23-4", filed_at: "2026-02-01", source_url: "https://sec.gov/f", title: "t" }];
  assert.equal(checkEvidence(check("1", "holds", "2026-01-01"), filings).url, "https://sec.gov/f");
  assert.equal(checkEvidence(check("1", "holds", "2026-01-01", { evidence: { source_url: "https://sec.gov/own" } }), filings).url, "https://sec.gov/own");
  assert.equal(checkEvidence(check("1", "holds", "2026-01-01", { evidence: { source_url: "javascript:x" } }), []).url, null);
  assert.deepEqual(checkEvidence(check("1", "holds", "2026-01-01", { flags: ["stale", "", 3] }), []).flags, ["stale"]);
});

test("the current view is the active one that has not ended; the rest is history, newest first", () => {
  const { current, history } = splitViews([view("old", "2026-01-01T00:00:00Z"), view("now", "2026-03-01T00:00:00Z", { status: "active" }), view("mid", "2026-02-01T00:00:00Z")]);
  assert.equal(current.id, "now");
  assert.deepEqual(history.map(v => v.id), ["mid", "old"]);
  assert.equal(splitViews([view("x", "2026-01-01T00:00:00Z")]).current, null);
});

test("two picks at most; a third replaces the oldest; the pair is ordered by date", () => {
  assert.deepEqual(toggleSelection(["a", "b"], "c"), ["b", "c"]);
  assert.deepEqual(toggleSelection(["a", "b"], "a"), ["b"]);
  const d = dossier({ views: [view("v1", "2026-01-01T00:00:00Z")], notes: [{ id: "n1", question: "q", answer: "答", at: "2026-02-01T00:00:00Z" }] });
  const all = judgments(d);
  assert.deepEqual(all.map(j => j.key), ["note:n1", "view:v1"]);
  assert.deepEqual(selectedPair(all, ["note:n1", "view:v1"]).map(j => j.key), ["view:v1", "note:n1"]);
  assert.equal(selectedPair(all, ["note:n1"]), null);
  assert.equal(selectedPair(all, ["note:n1", "view:gone"]), null);
});

test("since the earlier judgment: new filings, new checks by verdict, and assumptions whose verdict changed", () => {
  const v = view("v1", "2026-01-01T00:00:00Z", { status: "active", assumptions: [
    assumption("a", [check("1", "holds", "2025-12-01T00:00:00Z"), check("2", "broken", "2026-04-01T00:00:00Z")]),
    assumption("b", [check("3", "unknown", "2026-05-01T00:00:00Z")]),
    assumption("c", [check("4", "holds", "2025-12-02T00:00:00Z")]),
  ] });
  const d = dossier({ views: [v], filings: [
    { form: "10-Q", accession_number: "x1", filed_at: "2026-04-02T00:00:00Z", source_url: null, title: "" },
    { form: "10-K", accession_number: "x0", filed_at: "2025-12-31T00:00:00Z", source_url: null, title: "" }] });
  const since = sinceEarlier(d, { at: "2026-01-01T00:00:00Z" });
  assert.deepEqual(since.counts, { filings: 1, checks: 2, holds: 0, broken: 1, unknown: 1, changed: 1 });
  assert.deepEqual(since.changes.map(c => [c.assumption.id, c.from, c.to]), [["a", "holds", "broken"]]);
  assert.deepEqual(sinceEarlier(d, { at: "garbage" }).counts.checks, 0);
});

test("a prompt that fits is whole; one that does not cuts the longest text, says so, and stays within 4000", () => {
  const small = fitDraft({ head: "头", blocks: [{ label: "A", body: "短" }], tail: "尾" });
  assert.equal(small.truncated, false);
  assert.equal(small.text, "头\n\nA\n短\n\n尾");
  const big = fitDraft({ head: "头", blocks: [{ label: "A", body: "短文" }, { label: "B", body: "长".repeat(6000) }], tail: "尾" });
  assert.ok(big.text.length <= DRAFT_LIMIT);
  assert.equal(big.truncated, true);
  assert.deepEqual(big.cut, [{ label: "B", original: 6000 }]);
  assert.ok(big.text.includes("短文") && big.text.includes("原文共 6000 字") && big.text.endsWith("尾"));
});

test("two long judgments share the room; both are marked and the task text is intact", () => {
  const j = (key, at) => ({ key, kind: "view", at, text: "字".repeat(5000), quote: "", status: "", assumptions: [], question: "" });
  const pair = [j("a", "2026-01-01T00:00:00Z"), j("b", "2026-03-01T00:00:00Z")];
  const d = compareDraft({ symbol: "AMD", name: "AMD" }, pair, { counts: { filings: 2, checks: 3, holds: 1, broken: 1, unknown: 1, changed: 1 } });
  assert.ok(d.text.length <= DRAFT_LIMIT);
  assert.equal(d.cut.length, 2);
  assert.ok(d.text.includes("2026-01-01") && d.text.includes("2026-03-01") && d.text.includes("新报告 2 份") && d.text.includes("独立验证"));
});

test("the counter-evidence prompt asks for thesis, falsification, contrary data, gaps and sources; the track prompt onboards when there is no view", () => {
  const j = { key: "view:v", kind: "view", at: "2026-01-01T00:00:00Z", text: "AMD 数据中心会继续增长", quote: "", status: "active", question: "", assumptions: [assumption("a", [])] };
  const c = counterDraft({ symbol: "AMD", name: "" }, j).text;
  for (const word of ["具体论点", "证伪", "反面数据", "缺哪些信息", "来源链接", "AMD 数据中心会继续增长", "证伪条件：证伪 a"]) assert.ok(c.includes(word), word);
  const onboarding = trackDraft({ symbol: "AMD", name: "" }, null);
  assert.ok(onboarding.text.includes("还没有记录") && onboarding.text.includes("确认后才保存"));
  assert.ok(trackDraft({ symbol: "AMD", name: "" }, j).text.includes("AMD 数据中心会继续增长"));
});

test("a day is the owner's day in Beijing", () => {
  assert.equal(dayStamp("2026-12-25T17:00:00Z"), "2026-12-26");
  assert.equal(dayStamp("nope"), "");
});


test("an older report checked late does not become the latest check", () => {
  const checks = [
    check("late", "holds", "2026-06-01T00:00:00Z", { filed_at: "2025-11-01T00:00:00Z" }),
    check("new", "broken", "2026-03-02T00:00:00Z", { filed_at: "2026-03-01T00:00:00Z" }),
    check("mid", "holds", "2026-01-16T00:00:00Z", { filed_at: "2026-01-15T00:00:00Z" }),
  ];
  const s = assumptionState(assumption("a", checks));
  assert.deepEqual([s.state, s.latest.id, s.from, s.changed, s.count], ["broken", "new", "holds", true, 3]);
  assert.deepEqual(sortChecks(checks).map(c => c.id), ["new", "mid", "late"]);
  assert.deepEqual(checks.map(c => c.id), ["late", "new", "mid"], "the input is not reordered");
});

test("checks without a filing time order by when they were recorded; ties keep the server's order", () => {
  const same = "2026-02-01T00:00:00Z";
  const order = sortChecks([check("a", "holds", same), check("b", "broken", same), check("old", "holds", "2026-01-01T00:00:00Z"), check("c", "holds", "2026-03-01T00:00:00Z")]);
  assert.deepEqual(order.map(c => c.id), ["c", "a", "b", "old"]);
  assert.deepEqual(sortChecks(null), []);
});

test("a late check of an older report is not new since the earlier judgment and is not a change", () => {
  const v = view("v1", "2026-01-01T00:00:00Z", { status: "active", assumptions: [assumption("a", [
    check("1", "holds", "2025-11-02T00:00:00Z", { filed_at: "2025-11-01T00:00:00Z" }),
    check("late", "broken", "2026-06-01T00:00:00Z", { filed_at: "2025-12-01T00:00:00Z" }),
  ])] });
  const since = sinceEarlier(dossier({ views: [v] }), { at: "2026-02-01T00:00:00Z" });
  assert.deepEqual(since.counts, { filings: 0, checks: 0, holds: 0, broken: 0, unknown: 0, changed: 0 });
  const fresh = view("v2", "2026-01-01T00:00:00Z", { assumptions: [assumption("a", [
    check("1", "holds", "2025-11-02T00:00:00Z", { filed_at: "2025-11-01T00:00:00Z" }),
    check("2", "broken", "2026-03-02T00:00:00Z", { filed_at: "2026-03-01T00:00:00Z" }),
    check("late", "holds", "2026-06-01T00:00:00Z", { filed_at: "2025-12-01T00:00:00Z" }),
  ])] });
  const next = sinceEarlier(dossier({ views: [fresh] }), { at: "2026-02-01T00:00:00Z" });
  assert.deepEqual(next.checks.map(c => c.check.id), ["2"]);
  assert.deepEqual(next.changes.map(c => [c.from, c.to]), [["holds", "broken"]]);
});

test("with no check before the earlier judgment, the oldest new check is the baseline", () => {
  const earlier = { at: "2026-12-16T00:00:00Z" };
  const changesOf = checks => sinceEarlier(dossier({ views: [view("v", "2026-12-06T00:00:00Z", { assumptions: [assumption("a", checks)] })] }), earlier);
  const moved = changesOf([check("1", "broken", "2026-12-20T00:00:00Z"), check("2", "holds", "2026-12-24T00:00:00Z")]);
  assert.deepEqual(moved.changes.map(c => [c.assumption.id, c.from, c.to]), [["a", "broken", "holds"]]);
  assert.equal(moved.counts.changed, 1);
  assert.equal(changesOf([check("1", "broken", "2026-12-20T00:00:00Z")]).counts.changed, 0, "one check is no change");
  assert.equal(changesOf([check("1", "holds", "2026-12-20T00:00:00Z"), check("2", "holds", "2026-12-24T00:00:00Z")]).counts.changed, 0, "same verdict is no change");
  const byFiling = changesOf([
    check("new", "broken", "2026-12-23T00:00:00Z", { filed_at: "2026-12-22T00:00:00Z" }),
    check("older", "holds", "2026-12-30T00:00:00Z", { filed_at: "2026-12-19T00:00:00Z" }),
  ]);
  assert.deepEqual(byFiling.changes.map(c => [c.from, c.to]), [["holds", "broken"]], "the order is the filing's, not when it was checked");
  const lateOlder = changesOf([
    check("1", "holds", "2026-12-20T00:00:00Z", { filed_at: "2026-12-19T00:00:00Z" }),
    check("late", "broken", "2026-12-25T00:00:00Z", { filed_at: "2026-11-01T00:00:00Z" }),
  ]);
  assert.deepEqual(lateOlder.checks.map(c => c.check.id), ["1"], "a late check of an older filing is not new");
  assert.deepEqual(lateOlder.changes.map(c => [c.from, c.to]), [["broken", "holds"]], "it is the verdict as of the earlier date");
});

test("flags read as plain Chinese; an unknown code is never shown raw", () => {
  for (const flag of ["quote_missing", "quote_not_found", "unmatched_figures", "model_no_answer", "something_new"]) {
    const phrase = flagPhrase(flag);
    assert.ok(/[\u4e00-\u9fff]/.test(phrase) && !phrase.includes("_"), flag);
  }
  assert.notEqual(flagPhrase("quote_missing"), flagPhrase("quote_not_found"));
});

test("the symbol is not repeated in a draft when the name is the symbol", () => {
  const j = { key: "view:v", kind: "view", at: "2026-01-01T00:00:00Z", text: "看法", quote: "", status: "active", question: "", assumptions: [] };
  assert.ok(counterDraft({ symbol: "AMD", name: "amd" }, j).text.startsWith("请对我现在对 AMD 的看法"));
  assert.ok(counterDraft({ symbol: "AMD", name: "Advanced Micro Devices" }, j).text.includes("AMD（Advanced Micro Devices）"));
});

test("a view with no assumptions can ask for checkable ones, and nothing is saved before the owner confirms", () => {
  const j = { key: "view:v", kind: "view", at: "2026-01-01T00:00:00Z", text: "AMD 数据中心会继续增长", quote: "", status: "active", question: "", assumptions: [] };
  const d = assumptionsDraft({ symbol: "AMD", name: "AMD" }, j);
  for (const word of ["可检验的假设", "证伪条件", "确认前不要保存", "AMD 数据中心会继续增长"]) assert.ok(d.text.includes(word), word);
  assert.ok(d.text.length <= DRAFT_LIMIT);
});
