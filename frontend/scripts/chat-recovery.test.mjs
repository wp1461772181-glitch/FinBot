import test from "node:test";
import assert from "node:assert/strict";
import { NO_TURN_TEXT, canEditQuestion, failedTurnId, failureKind, recoveryHint, recoveryModels, recoveryPlan, resumeFields } from "../src/chat-recovery.mjs";

const file = { id: "f1", name: "a.pdf" };
const thread = [
  { role: "user", content: "旧问题", turn_id: "t0" }, { role: "assistant", content: "旧答案", status: "complete", turn_id: "t0" },
  { role: "user", content: "分析 AAPL", turn_id: "t1", attachments: [file, { name: "no id" }] }, { role: "assistant", content: "半截", status: "failed", turn_id: "t1" },
];

test("only a failed last answer that has a turn id can be continued", () => {
  assert.equal(failedTurnId(thread), "t1");
  assert.equal(failedTurnId(thread.slice(0, 2)), null);
  assert.equal(failedTurnId([...thread.slice(0, 3), { role: "assistant", content: "", status: "failed" }]), null);
  assert.equal(failedTurnId([...thread, { role: "user", content: "next" }]), null);
  assert.equal(failedTurnId(undefined), null);
});

test("the plan is the failed turn's own question and files, never the last request", () => {
  assert.deepEqual(recoveryPlan(thread, "t1"), { turnId: "t1", content: "分析 AAPL", files: [file] });
  assert.equal(recoveryPlan(thread, "t0"), null);
  assert.equal(recoveryPlan(thread, undefined), null);
  const untagged = thread.map(({ turn_id, ...m }) => (m.role === "assistant" && m.status === "failed" ? { ...m, turn_id } : m));
  assert.deepEqual(recoveryPlan(untagged, "t1"), { turnId: "t1", content: "分析 AAPL", files: [file] });
  assert.equal(recoveryPlan([{ role: "assistant", content: "x", status: "failed", turn_id: "t9" }], "t9"), null);
});

test("the request carries the two resume fields only when both are known", () => {
  assert.deepEqual(resumeFields({ turn_id: "t1", model: "claude-a" }), { resume_turn_id: "t1", resume_model: "claude-a" });
  assert.deepEqual(resumeFields({ turn_id: "t1", model: "" }), {});
  assert.deepEqual(resumeFields(undefined), {});
});

test("only catalog models with a key on the server are offered, by name", () => {
  const models = [
    { name: "a", display_name: "模型 A", key_status: "configured", key_hint: "sk-…1234" },
    { name: "b", display_name: "模型 B", key_status: "missing" },
    { name: "c", key_status: "configured" },
  ];
  const offered = recoveryModels({ models, default: "b" });
  assert.deepEqual(offered, [{ name: "a", label: "模型 A" }, { name: "c", label: "c" }]);
  assert.equal(JSON.stringify(offered).includes("sk-"), false);
  assert.deepEqual(recoveryModels(null), []);
});

test("a failure is told as quota, parameter, network or model, with a code only from the allowlist", () => {
  assert.equal(failureKind("provider_rate_or_quota_error"), "quota");
  assert.equal(failureKind('"provider_insufficient_balance"'), "quota");
  assert.equal(failureKind("provider_model_unavailable_or_invalid_request"), "parameter");
  assert.equal(failureKind("provider_timeout"), "network");
  assert.equal(failureKind("Failed to fetch", true), "network");
  assert.equal(failureKind("provider_model_access_denied"), "model");
  assert.equal(failureKind("something_else"), null);
  assert.deepEqual(recoveryHint("provider_network_error"), { text: recoveryHint("provider_timeout").text, detail: "provider_network_error" });
  const unknown = recoveryHint("Traceback: sk-secret-123");
  assert.equal(unknown.detail, null);
  assert.equal(unknown.text.includes("sk-"), false);
  assert.equal(recoveryHint(undefined).detail, null);
  assert.equal(recoveryHint("Failed to fetch", true).detail, null);
});

test("a failure before the turn had an id gets guidance, and editing never replaces a draft", () => {
  assert.match(NO_TURN_TEXT, /重试/);
  assert.equal(canEditQuestion(""), true);
  assert.equal(canEditQuestion("  "), true);
  assert.equal(canEditQuestion("我正在写的话"), false);
});
