import assert from "node:assert/strict";
import test from "node:test";
import { AREA_LABELS, DELIVERY_ACTION, HEALTH_PHRASES, actionFor, codeText, failingAreas, reconcileNotices, usesDelivery, usesModelSettings, MODEL_ACTION } from "../src/app/system-health/health-model.mjs";

const area = (id, state, extra = {}) => ({ id, state, streak: state === "failing" ? 3 : 0, since: null, last_attempt_at: null, last_ok_at: null, last_failure_at: null, last_code: null, ok_count: 0, failure_count: 0, ...extra });
const health = (...areas) => ({ checked_at: "2026-12-26T04:00:00Z", overall: "failing", areas });

test("only failing areas are picked out", () => {
  assert.deepEqual(failingAreas(health(area("chat_model", "failing"), area("market_data", "degraded"), area("news_feed", "stale"))).map((a) => a.id), ["chat_model"]);
  assert.deepEqual(failingAreas(null), []);
});

test("a continuing fault is warned about once, across refreshes and reloads", () => {
  const first = reconcileNotices({}, health(area("chat_model", "failing")), 1000);
  assert.deepEqual(first.notify.map((a) => a.id), ["chat_model"]);
  assert.deepEqual(first.next, { chat_model: 1000 });
  const again = reconcileNotices(first.next, health(area("chat_model", "failing")), 2000);   // the next poll, or a reload that read the stored record
  assert.deepEqual(again.notify, []);
  assert.deepEqual(again.next, { chat_model: 1000 });
});

test("a recovery clears the record, so the next fault is warned about again", () => {
  const warned = { chat_model: 1000 };
  const recovered = reconcileNotices(warned, health(area("chat_model", "recovered")), 2000);
  assert.deepEqual(recovered.notify, []);
  assert.deepEqual(recovered.next, {});
  assert.equal(reconcileNotices(recovered.next, health(area("chat_model", "failing")), 3000).notify.length, 1);
});

test("a success recorded since the warning counts as a recovery even if the page was closed through it", () => {
  const warned = { chat_model: Date.parse("2026-12-26T01:00:00Z") };
  const sameFault = area("chat_model", "failing", { last_ok_at: "2026-12-25T23:00:00Z" });
  const newFault = area("chat_model", "failing", { last_ok_at: "2026-12-26T02:00:00Z" });
  assert.equal(reconcileNotices(warned, health(sameFault), Date.parse("2026-12-26T04:00:00Z")).notify.length, 0);
  assert.equal(reconcileNotices(warned, health(newFault), Date.parse("2026-12-26T04:00:00Z")).notify.length, 1);
});

test("an unreadable area neither warns nor forgets, and other states never warn", () => {
  const warned = { market_data: 1000 };
  const out = reconcileNotices(warned, health(area("market_data", "unknown"), area("chat_model", "degraded"), area("news_feed", "idle"), area("news_model", "stale")), 2000);
  assert.deepEqual(out.notify, []);
  assert.deepEqual(out.next, { market_data: 1000 });
});

test("two areas failing at once are returned together; a bad stored record is ignored", () => {
  const out = reconcileNotices("garbage", health(area("chat_model", "failing"), area("market_data", "failing")), 5);
  assert.deepEqual(out.notify.map((a) => a.id), ["chat_model", "market_data"]);
});

test("model faults point to the model settings, the others do not", () => {
  assert.ok(usesModelSettings("chat_model") && usesModelSettings("release_figures") && usesModelSettings("news_model"));
  assert.ok(!usesModelSettings("market_data") && !usesModelSettings("news_feed"));
  assert.equal(actionFor(area("chat_model", "failing")), MODEL_ACTION);
  assert.notEqual(actionFor(area("market_data", "failing")), MODEL_ACTION);
  assert.equal(actionFor(area("chat_model", "ok")), "");
  assert.ok(actionFor(area("chat_model", "idle")).includes("没有记录"));
});

test("a code the page does not know is shown as a generic line, never as the code", () => {
  assert.equal(codeText("provider_invalid_key"), "密钥被拒绝");
  assert.equal(codeText("sk-whatever"), codeText("error"));
  assert.equal(codeText(null), "");
  assert.ok(HEALTH_PHRASES.includes("密钥被拒绝") && HEALTH_PHRASES.includes("系统出现持续故障"));
});


test("delivery areas have their own labels, a generic code and an action that does not claim uptime", () => {
  assert.equal(AREA_LABELS.telegram_delivery, "Telegram 消息发送");
  assert.equal(AREA_LABELS.wechat_delivery, "微信消息发送");
  assert.equal(codeText("delivery_failed"), "消息发送失败");
  assert.ok(usesDelivery("telegram_delivery") && usesDelivery("wechat_delivery") && !usesDelivery("chat_model"));
  assert.equal(actionFor(area("wechat_delivery", "failing")), DELIVERY_ACTION);
  assert.notEqual(actionFor(area("telegram_delivery", "degraded")), MODEL_ACTION);
  assert.ok(HEALTH_PHRASES.includes("微信消息发送") && HEALTH_PHRASES.includes(DELIVERY_ACTION));
});

test("a continuing delivery fault is warned about once, like any other area", () => {
  const first = reconcileNotices({}, health(area("telegram_delivery", "failing", { last_code: "delivery_failed" })), 1000);
  assert.deepEqual(first.notify.map((a) => a.id), ["telegram_delivery"]);
  assert.deepEqual(reconcileNotices(first.next, health(area("telegram_delivery", "failing")), 2000).notify, []);
  assert.deepEqual(reconcileNotices(first.next, health(area("telegram_delivery", "idle")), 3000).next, {});
});
