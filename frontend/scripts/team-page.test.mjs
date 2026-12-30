import assert from "node:assert/strict";
import test from "node:test";
import {
  ACTIVE_POLL_MS, MANY_PHRASE, GRACE_READS, IDLE_POLL_MS, LIST_IDLE_POLL_MS, LIST_POLL_MS, TEMPLATES, acceptRoom, activityPhrase, baselineSeen, cloneSeed, isChat, isStoppable, isUnread,
  knownMembers, lastMessage, listDelay, liveActivity, markSeen, mergeList, oneLine, parseSeen, patchList, pollDelay, retryDelay, roomSignature, rowPreview, runBadge,
  serializeSeen, singleFlight, stopBody, summarize, syncStatus, teamParam, teamPath, templateReady, templateSeed, triggerLabel, usableBots,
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

test("polling: 1 s while a run works, 10 s while a conversation or schedule only waits, none when idle, hidden or without a room", () => {
  assert.equal(pollDelay(room({ run: run("running") })), 1000);
  assert.equal(pollDelay(room({ run: run("queued") })), 1000);
  assert.deepEqual([ACTIVE_POLL_MS, IDLE_POLL_MS], [1000, 10000]);
  assert.equal(pollDelay(room({ run: run("paused") })), 10000);
  assert.equal(pollDelay(room({ schedule: { ...off, kind: "daily" } })), 10000);
  assert.equal(pollDelay(room({ mode: "chat" })), 10000);
  assert.equal(pollDelay(room({ mode: "chat", run: run("complete", { mode: "chat" }) })), 10000);
  assert.equal(pollDelay(room({ run: run("complete") })), null);
  assert.equal(pollDelay(room()), null);
  assert.equal(pollDelay(room({ run: run("running") }), { hidden: true }), null);
  assert.equal(pollDelay(room({ mode: "chat" }), { hidden: true }), null);
  assert.equal(pollDelay(null), null);
});

test("after the reader's own save the room is read fast a few times even when no run shows yet", () => {
  assert.ok(GRACE_READS >= 2 && GRACE_READS <= 5);
  assert.equal(pollDelay(room({ mode: "chat" }), { grace: GRACE_READS }), 1000);
  assert.equal(pollDelay(room({ mode: "chat" }), { grace: 0 }), 10000);
  assert.equal(pollDelay(room(), { grace: 1 }), 1000);
  // a hidden page, or no room, still does not poll; a failure still backs off
  assert.equal(pollDelay(room({ mode: "chat" }), { grace: 2, hidden: true }), null);
  assert.equal(pollDelay(null, { grace: 2 }), null);
  assert.equal(pollDelay(room({ mode: "chat" }), { grace: 2, failures: 1 }), 2000);
});

test("a conversation is a room whose mode, or whose run, is chat; only a working or paused run can be stopped", () => {
  assert.equal(isChat(room({ mode: "chat" })), true);
  assert.equal(isChat(room({ run: run("running", { mode: "chat" }) })), true);
  assert.equal(isChat(room()), false);
  assert.equal(isChat(null), false);
  for (const status of ["queued", "running", "paused"]) assert.equal(isStoppable(room({ run: run(status) })), true);
  for (const status of ["stopped", "complete", "partial", "failed"]) assert.equal(isStoppable(room({ run: run(status) })), false);
  assert.deepEqual(stopBody(room({ run: run("running", { id: "r9" }) })), { action: "stop", run_id: "r9" });
  assert.equal(stopBody(room({ run: run("complete") })), null);
  assert.equal(stopBody(room()), null);
  assert.equal(stopBody(null), null);
});

test("the live dot: none without a room, stale after a failed read, live while a run works, else idle", () => {
  assert.equal(syncStatus(null), "none");
  assert.equal(syncStatus(null, { stale: true }), "none");
  assert.equal(syncStatus(room()), "idle");
  assert.equal(syncStatus(room({ run: run("running") })), "live");
  assert.equal(syncStatus(room({ run: run("running") }), { stale: true }), "stale");
  assert.equal(syncStatus(room({ run: run("paused") })), "idle");
});

test("a temporary room never counts as scheduled, even with a schedule left in it", () => {
  assert.equal(pollDelay(room({ temporary: true, schedule: { ...off, kind: "daily" } })), null);
  assert.equal(triggerLabel(room({ temporary: true, schedule: { ...off, kind: "daily" } })), "");
  assert.equal(triggerLabel(room({ schedule: { ...off, kind: "price_above" } })), "价格上破触发");
  assert.equal(triggerLabel(room()), "");
});

test("failed reads back off, 2 s up to 30 s, and only for a room that is on screen", () => {
  assert.deepEqual([1, 2, 3, 4, 5, 9].map(retryDelay), [2000, 4000, 8000, 16000, 30000, 30000]);
  assert.equal(pollDelay(room(), { failures: 2 }), 4000);
  assert.equal(pollDelay(null, { failures: 2 }), null);
  assert.equal(pollDelay(room({ run: run("running") }), { failures: 1, hidden: true }), null);
});

test("the list polls fast while some group runs, slowly otherwise, never while hidden or before the first read", () => {
  assert.equal(listDelay([room(), room({ id: "x", run: run("running") })]), LIST_POLL_MS);
  assert.equal(listDelay([room()]), LIST_IDLE_POLL_MS);
  assert.ok(LIST_POLL_MS < LIST_IDLE_POLL_MS);
  assert.equal(listDelay(null), null);
  assert.equal(listDelay([room({ run: run("running") })], { hidden: true }), null);
  assert.equal(listDelay([room()], { failures: 1 }), 2000);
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

test("a change of who is typing, or of the run's mode, is a change a reader can see", () => {
  const job = (activity) => ({ id: "j1", bot_id: "b1", round: 1, assignment: "", status: "running", error: "", ...(activity ? { activity } : {}) });
  const listening = room({ mode: "chat", run: run("running", { mode: "chat", tasks: [job("listening")] }) });
  const typing = structuredClone(listening); typing.run.tasks[0].activity = "typing";
  assert.notEqual(roomSignature(listening), roomSignature(typing));
  assert.equal(acceptRoom(listening, typing), typing);
  const switched = structuredClone(listening); switched.run.mode = "debate";
  assert.notEqual(roomSignature(listening), roomSignature(switched));
  assert.equal(acceptRoom(listening, structuredClone(listening)), listening);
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
  assert.deepEqual(seed.members, [{ bot_id: "p", role: "[多方]" }, { bot_id: "x", role: "[空方]" }, { bot_id: "y", role: "[观察员]" }]);
  assert.equal(seed.name, "[多空辩论]");
  assert.deepEqual([seed.host_id, seed.mode, seed.rounds, seed.temporary, seed.schedule], ["p", "chat", 2, false, off]);
  // two bots seat two of the three roles
  assert.equal(templateSeed(debate, [{ id: "a" }, { id: "b" }]).members.length, 2);
  assert.equal(templateSeed(debate, [{ id: "a" }]), null);
  for (const template of TEMPLATES) assert.ok(template.roles.length >= 2 && template.roles.length <= 6);
});

test("every template is a conversation without a leader: chat mode, 1..3 rounds, a Chinese name, no host or summary seat", () => {
  for (const item of TEMPLATES) {
    assert.equal(item.mode, "chat");
    assert.ok(item.rounds >= 1 && item.rounds <= 3);
    assert.match(item.name, /[\u4e00-\u9fff]/);
    for (const role of item.roles) assert.doesNotMatch(role, /主持|汇总|领队|组长/);
    assert.doesNotMatch(item.topic, /主持|汇总|收口/);
  }
});

test("a copy keeps the way of working of the group it came from, even an explicit mode", () => {
  assert.equal(cloneSeed(room({ mode: "chat" }), ["b1"]).mode, "chat");
  assert.equal(cloneSeed(room({ mode: "review" }), ["b1"]).mode, "review");
});

test("the run badge follows the run status", () => {
  assert.equal(runBadge(room()), null);
  assert.deepEqual(runBadge(room({ run: run("running") })), { kind: "progress", label: "研究中" });
  assert.deepEqual(runBadge(room({ run: run("failed") })).kind, "failure");
  assert.equal(runBadge(room({ run: run("paused") })).kind, "action");
});

const job = (id, bot_id, status, activity) => ({ id, bot_id, round: 1, assignment: "", status, error: "", ...(activity ? { activity } : {}) });

test("who is doing what: the writer first, then the researcher; listeners and unstarted jobs are never named; nothing when no run works", () => {
  assert.equal(liveActivity(room()), null);
  assert.equal(liveActivity(room({ run: run("complete", { tasks: [job("a", "b1", "complete")] }) })), null);
  const live = room({ mode: "chat", run: run("running", { mode: "chat", tasks: [job("a", "b1", "running", "listening"), job("b", "b2", "running", "researching")] }) });
  assert.deepEqual(liveActivity(live), { botId: "b2", activity: "researching", others: 0 }, "a listener is not named");
  live.run.tasks.push(job("c", "gone", "running", "typing"));
  assert.deepEqual(liveActivity(live), { botId: "gone", activity: "typing", others: 1 });
  // a finished job is not "doing" anything, and a queued listener is not named: nobody is "next"
  assert.deepEqual(liveActivity(room({ run: run("running", { mode: "chat", tasks: [job("a", "b1", "complete", "typing"), job("b", "b2", "queued", "listening")] }) })), { botId: null, activity: "listening", others: 0 });
  assert.deepEqual(liveActivity(room({ run: run("running", { mode: "chat", tasks: [job("a", "b1", "queued", "typing")] }) })), { botId: null, activity: "listening", others: 0 });
});

test("several members writing at once: the first is named and the others counted; an earlier round's job is stale", () => {
  const tasks = [job("a", "b1", "running", "typing"), job("b", "b2", "running", "typing"), job("c", "b2", "running", "researching"), job("d", "b3", "running", "researching")];
  assert.deepEqual(liveActivity(room({ run: run("running", { mode: "chat", tasks }) })), { botId: "b1", activity: "typing", others: 2 }, "b2 has two jobs but counts once");
  const old = { ...job("x", "b9", "running", "typing"), round: 1 };
  assert.deepEqual(liveActivity(room({ run: run("running", { mode: "chat", round: 2, tasks: [old] }) })), { botId: null, activity: "listening", others: 0 });
  assert.equal(activityPhrase({ botId: "b1", activity: "typing", others: 2 }), MANY_PHRASE);
  assert.equal(MANY_PHRASE, "{name} 等 {n} 位正在发言");
  assert.equal(activityPhrase({ botId: "b1", activity: "typing", others: 0 }), "{name} 正在输入");
});

test("an explicit-mode job without an activity is working; a run without a running job is listening in chat and working elsewhere", () => {
  assert.deepEqual(liveActivity(room({ run: run("running", { tasks: [job("a", "b1", "running")] }) })), { botId: "b1", activity: "working", others: 0 });
  assert.deepEqual(liveActivity(room({ run: run("running", { mode: "chat" }) })), { botId: null, activity: "listening", others: 0 });
  assert.deepEqual(liveActivity(room({ run: run("queued", { mode: "debate" }) })), { botId: null, activity: "working", others: 0 });
  assert.deepEqual(liveActivity(room({ run: run("running", { mode: "host", tasks: [job("a", "b1", "queued")] }) })), { botId: null, activity: "working", others: 0 }, "a planned job is not shown as who works");
  // an activity the page does not know is shown as plain work
  assert.deepEqual(liveActivity(room({ run: run("running", { tasks: [job("a", "b1", "running", "dancing")] }) })), { botId: "b1", activity: "working", others: 0 });
});

test("each activity has a Chinese phrase with the bot's name; with no bot named the phrase has no name", () => {
  assert.equal(activityPhrase("typing"), "{name} 正在输入");
  assert.equal(activityPhrase({ botId: "b1", activity: "researching" }), "{name} 正在查资料");
  assert.equal(activityPhrase("listening"), "{name} 正在看消息");
  assert.equal(activityPhrase("unknown"), "{name} 正在研究");
  assert.equal(activityPhrase("typing", false), "群里正在讨论");
});

test("a row's text is one plain line: marks and line breaks gone, long text cut with an ellipsis", () => {
  assert.equal(oneLine("**看多**\n\n理由：`PE` 偏低  > 行业"), "看多 理由： PE 偏低 行业");
  assert.equal(oneLine("长".repeat(100)), `${"长".repeat(80)}…`);
  assert.equal(oneLine("短", 80), "短");
  assert.equal(oneLine(null), "");
  assert.equal(oneLine("abcdef", 3), "abc…");
});

test("a row shows the newest spoken message (not a system notice), else the topic, else nothing", () => {
  const msg = (id, kind, author, text) => ({ id, run_id: null, kind, bot_id: kind === "user" ? null : "b1", author, text, created_at: "2026-12-30T01:00:00Z", mentions: [], quote_ids: [], sources: [] });
  const talk = room({ messages: [msg("1", "user", "我", "看看苹果"), msg("2", "report", "Mia", "我先说结论\n估值偏高"), msg("3", "system", "", "本轮结束")] });
  assert.equal(lastMessage(talk).id, "2");
  assert.deepEqual(rowPreview(talk), { kind: "message", who: "Mia", text: "我先说结论 估值偏高", from: "bot" });
  const mine = room({ messages: [msg("1", "report", "Mia", "好"), msg("2", "user", "我", "继续")] });
  assert.deepEqual(rowPreview(mine), { kind: "message", who: "", text: "继续", from: "user" });
  assert.deepEqual(rowPreview(room({ messages: [], topic: "苹果 财报" })), { kind: "topic", who: "", text: "苹果 财报", from: "none" });
  assert.deepEqual(rowPreview(room({ messages: [msg("1", "system", "", "x")], topic: "" })), { kind: "none", who: "", text: "", from: "none" });
  assert.equal(lastMessage(null), null);
});

test("unread: only a group the reader has seen before and that has moved on since", () => {
  const A = "11111111-1111-4111-8111-111111111111", B = "22222222-2222-4222-8222-222222222222";
  const seen = { [A]: "2026-12-30T01:00:00Z" };
  assert.equal(isUnread(room({ id: A, updated_at: "2026-12-30T01:00:05Z" }), seen), true);
  assert.equal(isUnread(room({ id: A, updated_at: "2026-12-30T01:00:00Z" }), seen), false);
  assert.equal(isUnread(room({ id: A, updated_at: "2026-12-30T00:59:00Z" }), seen), false);
  assert.equal(isUnread(room({ id: B, updated_at: "2026-12-30T05:00:00Z" }), seen), false);
  assert.equal(isUnread(null, seen), false);
  assert.equal(isUnread(room({ id: A }), null), false);
});

test("seen stamps: marking never goes back, a first visit is a baseline, junk in storage is ignored", () => {
  const A = "11111111-1111-4111-8111-111111111111", B = "22222222-2222-4222-8222-222222222222";
  const one = markSeen({}, A, "2026-12-30T01:00:00Z");
  assert.deepEqual(one, { [A]: "2026-12-30T01:00:00Z" });
  assert.equal(markSeen(one, A, "2026-12-30T00:00:00Z"), one);
  assert.equal(markSeen(one, A, "2026-12-30T01:00:00Z"), one);
  assert.equal(markSeen(one, "not-an-id", "2026-12-30T05:00:00Z"), one);
  assert.equal(markSeen(one, B, "soon"), one);
  assert.equal(markSeen(one, A, "2026-12-30T02:00:00Z")[A], "2026-12-30T02:00:00Z");
  const base = baselineSeen(one, [{ id: A, updated_at: "2026-12-30T09:00:00Z" }, { id: B, updated_at: "2026-12-30T03:00:00Z" }]);
  assert.deepEqual(base, { [A]: "2026-12-30T01:00:00Z", [B]: "2026-12-30T03:00:00Z" });
  assert.equal(baselineSeen(base, [{ id: A, updated_at: "2026-12-30T09:00:00Z" }]), base);
  assert.equal(baselineSeen(base, null), base);
  assert.deepEqual(parseSeen(serializeSeen(base)), base);
  for (const junk of ["", null, undefined, "{", "[]", "3", JSON.stringify({ x: "2026-12-30T01:00:00Z", [A]: 5, [B]: "nope" })]) assert.deepEqual(parseSeen(junk), {});
});

test("only the newest 200 seen stamps are kept", () => {
  const seen = {};
  for (let n = 0; n < 230; n += 1) seen[`00000000-0000-4000-8000-${String(n).padStart(12, "0")}`] = new Date(Date.UTC(2026, 0, 1, 0, 0, n)).toISOString();
  const kept = parseSeen(serializeSeen(seen));
  assert.equal(Object.keys(kept).length, 200);
  assert.ok("00000000-0000-4000-8000-000000000229" in kept);
  assert.ok(!("00000000-0000-4000-8000-000000000000" in kept));
});

test("the header's people: members whose bot is known, in the room's order", () => {
  const bots = [{ id: "b2", name: "Ray" }, { id: "b1", name: "Mia" }];
  assert.deepEqual(knownMembers(room(), bots).map((row) => [row.member.bot_id, row.bot.name]), [["b1", "Mia"], ["b2", "Ray"]]);
  assert.deepEqual(knownMembers(room(), []), []);
  assert.deepEqual(knownMembers(null, bots), []);
});

test("the run badge text still follows the run, and a quiet conversation has none", () => {
  assert.equal(runBadge(room({ mode: "chat" })), null);
  assert.equal(runBadge(room({ mode: "chat", run: run("running", { mode: "chat" }) })).label, "研究中");
});
