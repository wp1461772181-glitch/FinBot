import assert from "node:assert/strict";
import test from "node:test";
import {
  TEMPLATES, acceptRoom, cloneSeed, listDelay, mergeList, patchList, pollDelay, retryDelay, roomSignature, runBadge, singleFlight, summarize,
  teamParam, teamPath, templateReady, templateSeed, triggerLabel, usableBots,
} from "../src/app/teams/team-page-model.mjs";

const ID = "3f2b8c1e-9a4d-4e6f-8b7a-1c2d3e4f5a6b";
const off = { kind: "off", symbol: "", threshold: null, hour: 9, weekday: 0, instruction: "" };
const room = (over = {}) => ({
  id: ID, version: 1, created_at: "2026-12-30T01:00:00Z", updated_at: "2026-12-30T01:00:00Z", name: "苹果财报", topic: "看点", host_id: "b1",
  members: [{ bot_id: "b1", role: "主持" }, { bot_id: "b2", role: "风险" }, { bot_id: "gone", role: "旧" }], mode: "parallel", rounds: 2, temporary: false,
  schedule: off, messages: [], notes: [], run: null, last_trigger_at: null, ...over,
});
const run = (status, over = {}) => ({ id: "r1", status, mode: "parallel", rounds: 2, round: 1, question: "q", targets: [], tasks: [], created_at: "2026-12-30T01:00:00Z", updated_at: "2026-12-30T01:00:00Z", error: "", calls: 0, ...over });

test("an address segment is a team only when it is a UUID, and is made canonical", () => {
  assert.equal(teamParam(ID.toUpperCase()), ID);
  assert.equal(teamParam(` ${ID} `), ID);
  for (const bad of ["", undefined, null, "abc", `${ID}x`, "../etc"]) assert.equal(teamParam(bad), "");
  assert.equal(teamPath(), "/teams");
  assert.equal(teamPath(ID), `/teams/${ID}`);
});

test("polling: 2 s while a run works, 20 s while only waiting, none when idle, hidden or without a room", () => {
  assert.equal(pollDelay(room({ run: run("running") })), 2000);
  assert.equal(pollDelay(room({ run: run("queued") })), 2000);
  assert.equal(pollDelay(room({ run: run("paused") })), 20000);
  assert.equal(pollDelay(room({ schedule: { ...off, kind: "daily" } })), 20000);
  assert.equal(pollDelay(room({ run: run("complete") })), null);
  assert.equal(pollDelay(room()), null);
  assert.equal(pollDelay(room({ run: run("running") }), { hidden: true }), null);
  assert.equal(pollDelay(null), null);
});

test("a temporary room never counts as scheduled, even with a schedule left in it", () => {
  assert.equal(pollDelay(room({ temporary: true, schedule: { ...off, kind: "daily" } })), null);
  assert.equal(triggerLabel(room({ temporary: true, schedule: { ...off, kind: "daily" } })), "");
  assert.equal(triggerLabel(room({ schedule: { ...off, kind: "price_above" } })), "价格上破触发");
  assert.equal(triggerLabel(room()), "");
});

test("failed reads back off, 5 s up to 30 s, and only for a room that is on screen", () => {
  assert.deepEqual([1, 2, 3, 4, 9].map(retryDelay), [5000, 10000, 20000, 30000, 30000]);
  assert.equal(pollDelay(room(), { failures: 2 }), 10000);
  assert.equal(pollDelay(null, { failures: 2 }), null);
  assert.equal(pollDelay(room({ run: run("running") }), { failures: 1, hidden: true }), null);
});

test("the list polls only while some group runs", () => {
  assert.equal(listDelay([room(), room({ id: "x", run: run("running") })]), 5000);
  assert.equal(listDelay([room()]), null);
  assert.equal(listDelay(null), null);
  assert.equal(listDelay([room({ run: run("running") })], { hidden: true }), null);
});

test("a response never takes a room back to an older version", () => {
  const current = room({ version: 5 });
  assert.equal(acceptRoom(current, room({ version: 4 })), current);
  const newer = room({ version: 6 });
  assert.equal(acceptRoom(current, newer), newer);
  assert.equal(acceptRoom(null, current), current);
  assert.equal(acceptRoom(current, null), current);
  const other = room({ id: "11111111-1111-4111-8111-111111111111", version: 1 });
  assert.equal(acceptRoom(current, other), other);
});

test("the same version: identical copy keeps the current object, progress is taken, an older stamp is not", () => {
  const current = room({ version: 5, run: run("running") });
  assert.equal(acceptRoom(current, structuredClone(current)), current);
  const progressed = structuredClone(current);
  progressed.updated_at = "2026-12-30T01:00:02Z"; progressed.run.updated_at = progressed.updated_at; progressed.run.round = 2;
  assert.equal(acceptRoom(current, progressed), progressed);
  const older = structuredClone(progressed); older.updated_at = "2026-12-30T01:00:01Z"; older.run.round = 1;
  assert.equal(acceptRoom(progressed, older), progressed);
  const withMessage = structuredClone(progressed);
  withMessage.messages = [{ id: "m1" }];
  assert.notEqual(roomSignature(withMessage), roomSignature(progressed));
  assert.equal(acceptRoom(progressed, withMessage), withMessage);
});

test("a room in the list has no messages or notes, and the original is untouched", () => {
  const full = room({ messages: [{ id: "m" }], notes: [{ id: "n" }], run: run("running") });
  const summary = summarize(full);
  assert.deepEqual([summary.messages, summary.notes, summary.run?.status], [[], [], "running"]);
  assert.equal(full.messages.length, 1);
});

test("a saved room goes into the list in its place, or first when new; an older copy changes nothing", () => {
  const a = summarize(room({ id: "a", version: 3 })), b = summarize(room({ id: "b", version: 3 }));
  const list = [a, b];
  const fresh = patchList(list, room({ id: "b", version: 4 }));
  assert.deepEqual(fresh.map((r) => [r.id, r.version]), [["a", 3], ["b", 4]]);
  assert.equal(patchList(list, room({ id: "b", version: 2 })), list);
  assert.deepEqual(patchList(list, room({ id: "c" })).map((r) => r.id), ["c", "a", "b"]);
  assert.deepEqual(patchList(null, room({ id: "c" })).map((r) => r.id), ["c"]);
});

test("a list read that began before a save does not undo it, and does not drop the new group", () => {
  const saved = summarize(room({ id: "a", version: 4 })), created = summarize(room({ id: "n", version: 1 }));
  const prev = [created, saved];
  const stale = [summarize(room({ id: "a", version: 3 }))];
  const merged = mergeList(prev, stale, new Set(["n"]));
  assert.deepEqual(merged.map((r) => [r.id, r.version]), [["n", 1], ["a", 4]]);
  assert.equal(merged[1], saved);
  // a group the read does not know and that was not saved meanwhile is gone (it is gone on the server)
  assert.deepEqual(mergeList(prev, stale).map((r) => r.id), ["a"]);
  // nothing new: the list keeps its identity
  assert.equal(mergeList(prev, [created, saved]), prev);
});

test("the single-flight gate gives the running call to a second caller, then opens again", async () => {
  const gate = singleFlight();
  let starts = 0, release;
  const hold = new Promise((resolve) => { release = resolve; });
  const first = gate.run(async () => { starts += 1; await hold; return "one"; });
  const second = gate.run(async () => { starts += 1; return "two"; });
  assert.equal(first, second);
  assert.equal(gate.busy(), true);
  release();
  assert.equal(await first, "one");
  assert.equal(gate.busy(), false);
  assert.equal(await gate.run(async () => "three"), "three");
  assert.equal(starts, 1);
});

test("复制为新群: same people and way of working, a new name, and never a schedule", () => {
  const source = room({
    temporary: false, mode: "debate", rounds: 3,
    schedule: { kind: "price_below", symbol: "AAPL", threshold: 150, hour: 8, weekday: 3, instruction: "盯盘" },
    members: [{ bot_id: "b1", role: "主持" }, { bot_id: "b2", role: "空方" }, { bot_id: "gone", role: "旧" }],
  });
  const seed = cloneSeed(source, ["b1", "b2"], "副本");
  assert.equal(seed.name, "苹果财报 副本");
  assert.deepEqual(seed.members, [{ bot_id: "b1", role: "主持" }, { bot_id: "b2", role: "空方" }]);
  assert.equal(seed.host_id, "b1");
  assert.deepEqual([seed.mode, seed.rounds, seed.topic], ["debate", 3, "看点"]);
  assert.deepEqual(seed.schedule, off);
  assert.equal(source.schedule.kind, "price_below");
  assert.deepEqual(Object.keys(seed).sort(), ["host_id", "members", "mode", "name", "rounds", "schedule", "temporary", "topic"]);
});

test("a copy whose host bot is gone moves the host to the first member left; none left means none", () => {
  const source = room({ host_id: "gone" });
  assert.equal(cloneSeed(source, ["b2", "b1"]).host_id, "b1");
  const none = cloneSeed(source, []);
  assert.deepEqual([none.members, none.host_id], [[], ""]);
  assert.equal(cloneSeed(room({ name: "长".repeat(60) }), [], "副本").name, `${"长".repeat(30)} 副本`);
});

test("templates seat visible bots (pinned first), name them through t, start unscheduled, and need two bots", () => {
  const bots = [{ id: "h", hidden: true, pinned: true }, { id: "x" }, { id: "p", pinned: true }, { id: "y" }];
  assert.deepEqual(usableBots(bots).map((b) => b.id), ["p", "x", "y"]);
  assert.equal(templateReady(bots), true);
  assert.equal(templateReady([{ id: "only" }, { id: "hid", hidden: true }]), false);
  const debate = TEMPLATES.find((item) => item.id === "debate");
  const seed = templateSeed(debate, bots, (text) => `[${text}]`);
  assert.deepEqual(seed.members, [{ bot_id: "p", role: "[主持]" }, { bot_id: "x", role: "[多方]" }, { bot_id: "y", role: "[空方]" }]);
  assert.equal(seed.name, "[多空辩论]");
  assert.deepEqual([seed.host_id, seed.mode, seed.rounds, seed.temporary, seed.schedule], ["p", "debate", 3, false, off]);
  // two bots seat two of the three roles
  assert.equal(templateSeed(debate, [{ id: "a" }, { id: "b" }]).members.length, 2);
  assert.equal(templateSeed(debate, [{ id: "a" }]), null);
  for (const template of TEMPLATES) assert.ok(template.roles.length >= 2 && template.roles.length <= 6);
});

test("every template within the contract: mode, 1..3 rounds, a Chinese name", () => {
  for (const item of TEMPLATES) {
    assert.ok(["host", "parallel", "debate", "review", "free"].includes(item.mode));
    assert.ok(item.rounds >= 1 && item.rounds <= 3);
    assert.match(item.name, /[\u4e00-\u9fff]/);
  }
});

test("the run badge follows the run status", () => {
  assert.equal(runBadge(room()), null);
  assert.deepEqual(runBadge(room({ run: run("running") })), { kind: "progress", label: "研究中" });
  assert.deepEqual(runBadge(room({ run: run("failed") })).kind, "failure");
  assert.equal(runBadge(room({ run: run("paused") })).kind, "action");
});
