import assert from "node:assert/strict";
import test from "node:test";
import { DEFAULT_MODEL_VALUE, MODEL_NOTES, distinctModels, modelFromValue, modelNote, modelOptions, modelValue, readSuggestion, suggestBody, suggestHint, suggestKey, suggestMissing } from "../src/app/teams/team-lineup.mjs";

const A = "11111111-1111-4111-8111-111111111111";
const B = "22222222-2222-4222-8222-222222222222";
const C = "33333333-3333-4333-8333-333333333333";
const D = "44444444-4444-4444-8444-444444444444";
const bots = [A, B, C].map(id => ({ id, model: null }));

test("the default option maps to null and back, never to a model", () => {
  assert.equal(modelValue(null), DEFAULT_MODEL_VALUE);
  assert.equal(modelValue(""), DEFAULT_MODEL_VALUE);
  assert.equal(modelValue("gpt-x"), "gpt-x");
  assert.equal(modelFromValue(DEFAULT_MODEL_VALUE), null);
  assert.equal(modelFromValue("gpt-x"), "gpt-x");
  assert.equal(modelFromValue(undefined), null);
});

test("model options: missing keys are listed but cannot be picked, a vanished choice stays listed", () => {
  const models = [{ name: "a", display_name: "Alpha", key_status: "configured" }, { name: "b", display_name: "", key_status: "missing" }, { name: "a", display_name: "Dup" }];
  assert.deepEqual(modelOptions(models, null).map(o => [o.value, o.label, o.disabled, o.keyMissing]), [["a", "Alpha", false, false], ["b", "b", true, true]]);
  // the group already uses "b": it must stay selectable so the choice is not changed behind the owner's back
  assert.equal(modelOptions(models, "b").find(o => o.value === "b")?.disabled, false);
  const gone = modelOptions(models, "old").at(-1);
  assert.deepEqual([gone?.value, gone?.missing, gone?.disabled], ["old", true, false]);
  assert.deepEqual(modelOptions(null, null), []);
});

test("the cost note: an override says so, many different defaults warn, a few stay quiet", () => {
  assert.equal(modelNote(bots, "gpt-x"), "override");
  assert.equal(modelNote(bots, null), "none");
  const many = [{ model: "m1" }, { model: "m2" }, { model: null }];
  assert.equal(distinctModels(many), 3);
  assert.equal(modelNote(many, null), "many");
  assert.equal(modelNote(many, "m1"), "override");
  assert.equal(modelNote([{ model: "m1" }, { model: "m1" }, { model: "m2" }], null), "none");
  assert.equal(distinctModels(undefined), 0);
});

test("the lineup can be asked for only with a chosen member and a topic, and the hint never speaks of a host or leader", () => {
  assert.deepEqual(suggestMissing("", ""), ["host", "topic"]);
  assert.deepEqual(suggestMissing(A, "  "), ["topic"]);
  assert.deepEqual(suggestMissing("nope", "x"), ["host"]);
  assert.deepEqual(suggestMissing(A, "半导体周期"), []);
  assert.equal(suggestHint([]), "");
  assert.equal(suggestHint(undefined), "");
  const hints = [suggestHint(["host", "topic"]), suggestHint(["host"]), suggestHint(["topic"])];
  assert.equal(new Set(hints).size, 3);
  for (const hint of hints) assert.ok(hint && !/主持|领队|主席/.test(hint), hint);
});

test("every cost note exists, says the choice is for this group only, and has no round talk", () => {
  assert.deepEqual(Object.keys(MODEL_NOTES).sort(), ["many", "none", "override"]);
  for (const note of Object.values(MODEL_NOTES)) assert.ok(note.includes("本群组"), note);
  for (const kind of ["override", "many", "none"]) assert.ok(!MODEL_NOTES[kind].includes("每轮"), kind);
  assert.equal(MODEL_NOTES[modelNote(bots, "m")], MODEL_NOTES.override);
});

test("the request carries only host_id, topic and model", () => {
  assert.deepEqual(suggestBody(A, "  半导体周期 ", null), { host_id: A, topic: "半导体周期", model: null });
  assert.deepEqual(suggestBody(A, "x", "gpt-x"), { host_id: A, topic: "x", model: "gpt-x" });
  assert.deepEqual(Object.keys(suggestBody(A, "x", "m")), ["host_id", "topic", "model"]);
  assert.notEqual(suggestKey(A, "x", null), suggestKey(A, "x", "m"));
  assert.notEqual(suggestKey(A, "x", null), suggestKey(B, "x", null));
  assert.equal(suggestKey(A, " x ", null), suggestKey(A, "x", null));
});

test("a reply is accepted only as a usable lineup of the owner's own bots with the host in it", () => {
  const ok = readSuggestion({ name: " 半导体组 ", members: [{ bot_id: B, role: "质疑" }, { bot_id: A, role: "主持" }, { bot_id: B, role: "重复" }] }, bots, A);
  assert.deepEqual(ok, { name: "半导体组", members: [{ bot_id: A, role: "主持" }, { bot_id: B, role: "质疑" }] });
  assert.equal(readSuggestion({ name: "x", members: [{ bot_id: A, role: "" }, { bot_id: D, role: "" }] }, bots, A), null, "a bot the owner does not have");
  assert.equal(readSuggestion({ name: "x", members: [{ bot_id: B, role: "" }, { bot_id: C, role: "" }] }, bots, A), null, "no host");
  assert.equal(readSuggestion({ name: "x", members: [{ bot_id: A, role: "" }] }, bots, A), null, "too few");
  assert.equal(readSuggestion({ name: "x", members: [{ bot_id: A }, { bot_id: "not-a-uuid" }] }, bots, A), null);
  assert.equal(readSuggestion(null, bots, A), null);
  assert.equal(readSuggestion({ name: "x" }, bots, A), null);
  const seven = Array.from({ length: 7 }, (_, i) => `00000000-0000-4000-8000-00000000000${i}`);
  assert.equal(readSuggestion({ name: "x", members: seven.map(bot_id => ({ bot_id, role: "" })) }, seven.map(id => ({ id })), seven[0]), null, "more than 6");
  assert.equal(readSuggestion({ name: 5, members: [{ bot_id: A, role: 1 }, { bot_id: B, role: "r" }] }, bots, A)?.name, "");
});

test("cost notes describe peer decisions: own model or group override, extra calls, no leader deciding who speaks", () => {
  assert.match(MODEL_NOTES.override, /判断/);
  assert.match(MODEL_NOTES.override, /调研/);
  assert.match(MODEL_NOTES.many, /自己的模型/);
  assert.match(MODEL_NOTES.many, /重新判断/);
  assert.match(MODEL_NOTES.none, /自己的模型/);
  for (const note of Object.values(MODEL_NOTES)) assert.doesNotMatch(note, /决定谁发言|领队|主持|主席/, note);
});

test("a suggested lineup never carries a memo: only the owner writes 专业备忘", () => {
  const raw = { name: "组", members: [{ bot_id: A, role: "多方", memo: "偷偷塞入" }, { bot_id: B, role: "空方", memo: "x" }] };
  const lineup = readSuggestion(raw, bots, A);
  assert.deepEqual(lineup?.members, [{ bot_id: A, role: "多方" }, { bot_id: B, role: "空方" }]);
});
