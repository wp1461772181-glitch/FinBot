import assert from "node:assert/strict";
import test from "node:test";
import { CAPABILITY_LABELS, CAPABILITY_PHRASES, CAPABILITY_STATE_LABELS, HEALTH_PHRASES, capabilityView, capabilityViews, failingAreas } from "../src/app/system-health/health-model.mjs";

const texts = (view) => [view.label, view.stateText, view.action, ...view.lines.flatMap((line) => [line.label, line.detail ?? ""])].filter(Boolean);

test("every fixed capability phrase is in the phrase catalog", () => {
  for (const phrase of [...Object.values(CAPABILITY_LABELS), ...Object.values(CAPABILITY_STATE_LABELS), ...CAPABILITY_PHRASES]) assert.ok(HEALTH_PHRASES.includes(phrase), phrase);
  const items = [
    { id: "turn_vectors", state: "stale", turns: 100, current: 80, pending: 20, age_seconds: 120 },
    { id: "memory_model", state: "failing", model: "m", last_ok_at: "2026-12-01T00:00:00Z", last_failure_at: "2026-12-02T00:00:00Z", last_code: "timeout" },
    { id: "view_checks", state: "degraded", active: 2, textual: 1, text_enabled: false, holds: 1, broken: 0, unknown: 1, unchecked: 0, due: 2, last_check_at: "2026-12-02T00:00:00Z" },
    { id: "dossier_pins", state: "degraded", pins: 4, orphan: 1, missing: 1, archived: 1 },
    { id: "summary_backlog", state: "degraded", chats: 3, behind: 1, last_failure_at: "2026-12-02T00:00:00Z", last_code: "error", failure_count: 2 },
  ];
  for (const view of capabilityViews({ capabilities: items })) for (const text of texts(view)) assert.ok(HEALTH_PHRASES.includes(text), `${view.id}: ${text}`);
});

test("off and unmeasured are never shown as normal", () => {
  const off = capabilityView({ id: "turn_vectors", state: "inactive", turns: null, current: null, pending: null });
  assert.equal(off.stateText, "未启用");
  assert.deepEqual(off.lines, []);                          // no figure is invented
  assert.match(off.action, /FINBOT_TURN_VECTORS=1/);
  const waiting = capabilityView({ id: "turn_vectors", state: "unmeasured" });
  assert.equal(waiting.stateText, "尚无数据");
  assert.deepEqual(waiting.lines, []);
});

test("a configured memory model with no real calls says it is not confirmed", () => {
  const view = capabilityView({ id: "memory_model", state: "unmeasured", model: "memory-model", last_ok_at: null });
  assert.equal(view.stateText, "尚无数据");
  assert.deepEqual(view.lines, [{ label: "当前模型", value: "memory-model" }]);
  assert.match(view.action, /还不能确认可用/);
  assert.equal(view.models, false);
});

test("no usable memory model and a failing one both point to the model settings", () => {
  assert.equal(capabilityView({ id: "memory_model", state: "inactive", model: null }).models, true);
  const failing = capabilityView({ id: "memory_model", state: "failing", model: "m", last_failure_at: "2026-12-02T00:00:00Z", last_code: "provider_invalid_key" });
  assert.equal(failing.models, true);
  assert.deepEqual(failing.lines.at(-1), { label: "最近失败", value: "2026-12-02T00:00:00Z", time: true, detail: "密钥被拒绝" });
});

test("view checks: no active assumption is idle, switched off is inactive, both with their own words", () => {
  const idle = capabilityView({ id: "view_checks", state: "idle", active: 0 });
  assert.equal(idle.stateText, "近期没有记录");
  assert.match(idle.action, /不需要核对/);
  const off = capabilityView({ id: "view_checks", state: "inactive", active: 3, enabled: false });
  assert.equal(off.stateText, "未启用");
  assert.deepEqual(off.lines, [{ label: "生效的依据", value: 3 }]);
  assert.match(off.action, /FINBOT_THESIS_CHECK=1/);
});

test("view checks: figures, unknown verdicts and an old backlog", () => {
  const base = { id: "view_checks", active: 4, textual: 1, text_enabled: true, holds: 2, broken: 1, unknown: 1, unchecked: 0, due: 0, last_check_at: "2026-12-20T00:00:00Z" };
  const degraded = capabilityView({ ...base, state: "degraded" });
  assert.deepEqual(degraded.lines.map((line) => [line.label, line.value]), [["生效的依据", 4], ["最近核对", "2026-12-20T00:00:00Z"], ["成立", 2], ["已被推翻", 1], ["无法判断", 1], ["还没核对", 0]]);
  assert.equal(degraded.models, true);
  const stale = capabilityView({ ...base, state: "stale", unknown: 0, due: 3 });
  assert.ok(stale.lines.some((line) => line.label === "待核对" && line.value === 3));
  assert.match(stale.action, /3 天/);
  const unmeasured = capabilityView({ ...base, state: "unmeasured", last_check_at: null });
  assert.equal(unmeasured.lines.some((line) => line.label === "成立"), false);       // nothing was checked: no zero figures
  assert.equal(capabilityView({ ...base, state: "ok", unknown: 0 }).action, "");
});

test("a switched-off text check is said so even when the rest is fine", () => {
  const view = capabilityView({ id: "view_checks", state: "ok", active: 2, textual: 2, text_enabled: false, holds: 0, broken: 0, unknown: 0, unchecked: 0 });
  assert.ok(view.lines.some((line) => line.label === "未核对的文字类依据" && line.value === 2));
  assert.match(view.action, /FINBOT_THESIS_TEXT/);
});

test("dossier pins: lost ones are counted, archived ones are fine", () => {
  const view = capabilityView({ id: "dossier_pins", state: "degraded", pins: 5, orphan: 1, missing: 2, archived: 1 });
  assert.deepEqual(view.lines.map((line) => [line.label, line.value]), [["固定的引用", 5], ["在已归档对话中（正常）", 1], ["已失效的引用", 3]]);
  assert.match(view.action, /取消固定/);
  const clean = capabilityView({ id: "dossier_pins", state: "ok", pins: 2, orphan: 0, missing: 0, archived: 0 });
  assert.equal(clean.action, "");
  assert.equal(capabilityView({ id: "dossier_pins", state: "idle", pins: 0 }).lines.length, 0);
});

test("summary backlog: normal long chats say nothing, a lagging one gives an action", () => {
  assert.equal(capabilityView({ id: "summary_backlog", state: "ok", chats: 4, behind: 0 }).action, "");
  const stale = capabilityView({ id: "summary_backlog", state: "stale", chats: 4, behind: 1 });
  assert.ok(stale.lines.some((line) => line.label === "摘要明显落后" && line.value === 1));
  assert.ok(stale.action);
  assert.equal(capabilityView({ id: "summary_backlog", state: "idle", chats: 0 }).stateText, "近期没有记录");
});

test("an unreadable or unexpected item is shown as unreadable, with no figures", () => {
  for (const item of [{ id: "dossier_pins", state: "unknown" }, { id: "dossier_pins", state: "something-new", pins: 9 }]) {
    const view = capabilityView(item);
    assert.equal(view.stateText, "暂时读不到");
    assert.deepEqual(view.lines, []);
  }
  assert.deepEqual(capabilityViews({ areas: [] }), []);
  assert.deepEqual(capabilityViews(null), []);
});

test("capabilities never become a failing-area warning", () => {
  assert.deepEqual(failingAreas({ areas: [], capabilities: [{ id: "memory_model", state: "failing" }] }), []);
});
