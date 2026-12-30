import assert from "node:assert/strict";
import test from "node:test";
import {
  DEFAULT_MODE, LIMITS, MEMO_TEXT, MODE_KEYS, PEER_NOTE, TASK_MODE_KEYS, TEMPLATES, advancedUsed, applyLineup, applyTemplate, blankDraft, botLabels, configFromDraft, draftChanged, draftFromConfig, estimateCalls,
  memberState, modeHint, needsAck, parseThreshold, removeMember, resolveHost, setHost, setMemo, setMode, setRole, setSchedule, setTemporary, size, toggleMember, usesRounds, validateDraft,
} from "../src/app/teams/team-settings.mjs";

const bot = (id, name, extra = {}) => ({ id, name, title: "", hidden: false, ...extra });
const ID = n => `00000000-0000-4000-8000-00000000000${n}`;
const bots = [bot(ID(1), "研究员"), bot(ID(2), "风控"), bot(ID(3), "估值"), bot(ID(4), "宏观"), bot(ID(5), "量化"), bot(ID(6), "技术"), bot(ID(7), "隐藏", { hidden: true })];
const fields = problems => problems.map(problem => problem.field);

function valid() {
  let draft = { ...blankDraft(), name: "晨会", topic: "苹果财报" };
  draft = toggleMember(draft, ID(1), bots);
  draft = toggleMember(draft, ID(2), bots);
  return draft;
}

test("a fresh draft is a permanent chat room, two rounds kept in the background, with the schedule off", () => {
  const draft = blankDraft();
  assert.equal(draft.mode, "chat");
  assert.equal(DEFAULT_MODE, "chat");
  assert.equal(draft.rounds, 2);
  assert.equal(draft.temporary, false);
  assert.equal(draft.schedule.kind, "off");
  assert.deepEqual(fields(validateDraft(draft, bots)), ["name", "members"], "no leader is asked for");
});

test("a valid draft passes and goes out trimmed, with an off schedule and no threshold", () => {
  const draft = { ...valid(), name: "  晨会  ", topic: "  苹果财报 " };
  const withRole = setRole(draft, ID(1), "  主持  ");
  assert.deepEqual(validateDraft(withRole, bots), []);
  const config = configFromDraft(withRole);
  assert.equal(config.name, "晨会");
  assert.equal(config.topic, "苹果财报");
  assert.deepEqual(config.members[0], { bot_id: ID(1), role: "主持" });
  assert.equal(config.host_id, ID(1));
  assert.deepEqual(config.schedule, { kind: "off", symbol: "", threshold: null, hour: 9, weekday: 0, instruction: "" });
});

test("members: 2 to 6, no repeats, only the owner's bots, the first becomes host, removing the host moves it", () => {
  let draft = blankDraft();
  draft = toggleMember(draft, "not-mine", bots);
  assert.equal(draft.members.length, 0);
  for (const n of [1, 2, 3, 4, 5, 6]) draft = toggleMember(draft, ID(n), bots);
  assert.equal(draft.members.length, LIMITS.membersMax);
  assert.equal(draft.host_id, ID(1));
  assert.equal(toggleMember(draft, ID(7), bots), draft, "a seventh member is refused");
  draft = setHost(draft, ID(3));
  assert.equal(draft.host_id, ID(3));
  assert.equal(setHost(draft, ID(7)), draft, "a host must be a member");
  draft = removeMember(draft, ID(3));
  assert.equal(draft.host_id, ID(1));
  draft = toggleMember(draft, ID(1), bots);
  assert.equal(draft.host_id, ID(2));
  const single = removeMember(toggleMember(blankDraft(), ID(1), bots), ID(1));
  assert.equal(single.host_id, "");
});

test("fewer than two members or a repeated one is a problem; a stray host never blocks, the API gets a member instead", () => {
  const one = toggleMember(blankDraft(), ID(1), bots);
  assert.ok(fields(validateDraft({ ...one, name: "a" }, bots)).includes("members"));
  const repeated = { ...valid(), members: [...valid().members, { bot_id: ID(1), role: "" }] };
  assert.ok(validateDraft(repeated, bots).some(problem => problem.message.includes("只能加入一次")));
  for (const message of validateDraft(blankDraft(), bots).map(problem => problem.message)) assert.ok(!message.includes("主持人"), message);
  const stray = { ...valid(), host_id: ID(5) };
  assert.deepEqual(validateDraft(stray, bots), []);
  assert.equal(resolveHost(stray), ID(1));
  assert.equal(configFromDraft(stray).host_id, ID(1));
  assert.equal(configFromDraft({ ...valid(), host_id: "" }).host_id, ID(1));
  assert.equal(configFromDraft({ ...valid(), host_id: ID(2) }).host_id, ID(2), "a chosen primary member is kept");
  assert.equal(configFromDraft(blankDraft()).host_id, "");
});

test("limits are the server's, counted in characters: name 60, topic 1000, role 240, instruction 500", () => {
  assert.equal(size("𠮷a"), 2, "a code point counts once");
  const draft = valid();
  assert.deepEqual(validateDraft({ ...draft, name: "名".repeat(60) }, bots), []);
  assert.deepEqual(fields(validateDraft({ ...draft, name: "名".repeat(61) }, bots)), ["name"]);
  assert.deepEqual(fields(validateDraft({ ...draft, topic: "题".repeat(1001) }, bots)), ["topic"]);
  assert.deepEqual(validateDraft(setRole(draft, ID(1), "角".repeat(240)), bots), []);
  const long = validateDraft(setRole(draft, ID(2), "角".repeat(241)), bots);
  assert.deepEqual(long.map(problem => [problem.field, problem.bot_id]), [["role", ID(2)]]);
  const scheduled = setSchedule(draft, { kind: "daily", instruction: "令".repeat(501) });
  assert.deepEqual(fields(validateDraft(scheduled, bots)), ["instruction"]);
  assert.deepEqual(validateDraft(setSchedule(draft, { kind: "daily", instruction: "令".repeat(500) }), bots), []);
});

test("the mode is one of chat or the five task modes; only debate, review and free take rounds, and chat sends a valid number untouched", () => {
  assert.deepEqual([...MODE_KEYS], ["chat", "host", "parallel", "debate", "review", "free"]);
  assert.deepEqual([...TASK_MODE_KEYS], ["host", "parallel", "debate", "review", "free"]);
  for (const mode of MODE_KEYS) assert.deepEqual(validateDraft({ ...valid(), mode }, bots), [], mode);
  assert.deepEqual(fields(validateDraft({ ...valid(), mode: "chaos" }, bots)), ["mode"]);
  assert.deepEqual(MODE_KEYS.filter(usesRounds), ["debate", "review", "free"]);
  for (const mode of ["debate", "review", "free"]) {
    for (const rounds of [1, 2, 3]) assert.deepEqual(validateDraft({ ...valid(), mode, rounds }, bots), []);
    for (const rounds of [0, 4, 1.5]) assert.deepEqual(fields(validateDraft({ ...valid(), mode, rounds }, bots)), ["rounds"], `${mode} ${rounds}`);
  }
  for (const mode of ["chat", "host", "parallel"]) {
    assert.deepEqual(validateDraft({ ...valid(), mode, rounds: 0 }, bots), [], `${mode}: no rounds to check`);
    assert.equal(configFromDraft({ ...valid(), mode, rounds: 0 }).rounds, 2, "an unusable number never reaches the server");
  }
  assert.equal(configFromDraft({ ...valid(), mode: "chat", rounds: 3 }).rounds, 3, "an existing room's rounds are not rewritten");
  assert.deepEqual(["chat", "host", "parallel", "debate"].map(modeHint), ["chat", "stage", "stage", "rounds"]);
  assert.equal(setMode(valid(), "debate").mode, "debate");
  const draft = valid();
  assert.equal(setMode(draft, "chaos"), draft);
});

test("the advanced part opens by itself only when it holds something other than plain chat", () => {
  assert.equal(advancedUsed(blankDraft()), false);
  assert.equal(advancedUsed(valid()), false);
  assert.equal(advancedUsed(setMode(valid(), "debate")), true);
  assert.equal(advancedUsed(setHost(valid(), ID(2))), true, "a primary member other than the first");
  assert.equal(advancedUsed({ ...valid(), host_id: ID(9) }), false, "a stray host falls back to the first member");
});

test("a suggested lineup keeps the typed name and the primary member while he is still in, otherwise the first member leads the API", () => {
  const members = [{ bot_id: ID(1), role: "a" }, { bot_id: ID(3), role: "b" }];
  const blank = applyLineup(setHost(valid(), ID(1)), "推荐名", members);
  assert.equal(blank.name, "晨会", "the typed name stays");
  assert.deepEqual(blank.members, members);
  assert.equal(blank.host_id, ID(1));
  const gone = applyLineup(setHost(valid(), ID(2)), "推荐名", members);
  assert.equal(gone.host_id, ID(1));
  const fresh = applyLineup(blankDraft(), "推荐名", members);
  assert.equal(fresh.name, "推荐名");
  assert.equal(fresh.host_id, ID(1));
  assert.equal(fresh.mode, "chat");
});

test("a removed bot blocks a save until it is taken out; a hidden one may stay", () => {
  const draft = valid();
  const gone = { ...draft, members: [...draft.members, { bot_id: ID(9), role: "" }] };
  const problems = validateDraft(gone, bots);
  assert.deepEqual(problems.map(problem => [problem.field, problem.bot_id]), [["member", ID(9)]]);
  assert.deepEqual(validateDraft(removeMember(gone, ID(9)), bots), []);
  assert.equal(memberState(ID(9), bots), "removed");
  assert.equal(memberState(ID(7), bots), "hidden");
  assert.equal(memberState(ID(1), bots), "ok");
  const hiddenIn = toggleMember(valid(), ID(7), bots);
  assert.deepEqual(validateDraft(hiddenIn, bots), []);
  const removedHost = { ...gone, host_id: ID(9) };
  assert.equal(removeMember(removedHost, ID(9)).host_id, ID(1));
});

test("bots that share a name are told apart by title, then by a short id, without renaming", () => {
  const UID = n => `${n}abc0000-0000-4000-8000-000000000000`;
  const same = [bot(UID(1), "分析师", { title: "宏观" }), bot(UID(2), "分析师", { title: "行业" }), bot(UID(3), "分析师"), bot(UID(4), "分析师"), bot(UID(5), "独一")];
  const labels = botLabels(same);
  assert.equal(labels.get(UID(1)), "分析师 · 宏观");
  assert.equal(labels.get(UID(2)), "分析师 · 行业");
  assert.equal(labels.get(UID(3)), "分析师 #3abc");
  assert.equal(labels.get(UID(4)), "分析师 #4abc");
  assert.equal(labels.get(UID(5)), "独一");
  assert.equal(new Set(labels.values()).size, 5);
  assert.equal(botLabels([bot(UID(1), "甲", { title: "同" }), bot(UID(2), "甲", { title: "同" })]).get(UID(1)), "甲 · 同 #1abc");
});

test("a template fills seats with the owner's own bots, keeps typed text and the chat mode, has no leader seat, and never turns a schedule on", () => {
  assert.ok(TEMPLATES.length >= 2 && TEMPLATES.length <= 3);
  for (const template of TEMPLATES) {
    assert.ok(template.roles.length >= 3 && template.roles.length <= LIMITS.membersMax);
    for (const role of template.roles) {
      assert.ok(size(role) <= LIMITS.role);
      assert.ok(!/主持|主席|汇总|总结/.test(role), `no leader seat: ${role}`);
    }
    assert.ok(size(template.name) <= LIMITS.name && size(template.topic) <= LIMITS.topic);
    assert.ok(!/主持|主席/.test(template.topic), template.topic);
    assert.equal("mode" in template, false, "a template does not choose a mode");
    const draft = applyTemplate(template, setSchedule(blankDraft(), { kind: "daily", instruction: "x" }), bots);
    assert.equal(draft.schedule.kind, "off");
    assert.equal(draft.mode, "chat");
    assert.equal(draft.members.length, template.roles.length);
    assert.equal(draft.host_id, draft.members[0].bot_id);
    assert.ok(draft.members.every(member => bots.some(item => item.id === member.bot_id && !item.hidden)));
    assert.deepEqual(validateDraft(draft, bots), []);
  }
  const typed = { ...valid(), name: "我的组", topic: "我的话题" };
  const applied = applyTemplate(TEMPLATES[0], setHost(typed, ID(2)), bots, text => `T:${text}`);
  assert.equal(applied.name, "我的组");
  assert.equal(applied.topic, "我的话题");
  assert.equal(applied.members[0].bot_id, ID(1), "the owner's order is kept, nobody is moved to the front");
  assert.equal(applied.members[1].bot_id, ID(2));
  assert.equal(applied.host_id, ID(2), "a primary member chosen under advanced stays");
  assert.match(applied.members[0].role, /^T:/);
  assert.equal(applyTemplate(TEMPLATES[0], blankDraft(), bots, text => `T:${text}`).name, `T:${TEMPLATES[0].name}`);
  const advanced = applyTemplate(TEMPLATES[1], setMode({ ...valid(), rounds: 3 }, "debate"), bots);
  assert.deepEqual([advanced.mode, advanced.rounds], ["debate", 3], "a mode the owner already picked is not overwritten");
});

test("a template with too few bots seats the few and leaves the save blocked, not invented", () => {
  const draft = applyTemplate(TEMPLATES[0], blankDraft(), [bot(ID(1), "唯一")]);
  assert.equal(draft.members.length, 1);
  assert.ok(fields(validateDraft(draft, [bot(ID(1), "唯一")])).includes("members"));
  assert.equal(applyTemplate(TEMPLATES[0], blankDraft(), []).host_id, "");
});

test("schedule: off by default; filing and price need a symbol, price a positive threshold, all need an instruction", () => {
  assert.equal(validateDraft(valid(), bots).length, 0);
  const filing = setSchedule(valid(), { kind: "filing" });
  assert.deepEqual(fields(validateDraft(filing, bots)), ["symbol", "instruction"]);
  const ready = setSchedule(filing, { symbol: " aapl ", instruction: " 看十分钟内的要点 " });
  assert.deepEqual(validateDraft(ready, bots), []);
  assert.deepEqual(configFromDraft(ready).schedule, { kind: "filing", symbol: "AAPL", threshold: null, hour: 9, weekday: 0, instruction: "看十分钟内的要点" });
  const price = setSchedule(valid(), { kind: "price_above", symbol: "nvda", instruction: "说明原因" });
  assert.deepEqual(fields(validateDraft(price, bots)), ["threshold"]);
  for (const threshold of ["0", "-3", "abc", "1e3", ""]) assert.deepEqual(fields(validateDraft(setSchedule(price, { threshold }), bots)), ["threshold"], threshold);
  assert.deepEqual(validateDraft(setSchedule(price, { threshold: "200.5" }), bots), []);
  assert.equal(configFromDraft(setSchedule(price, { threshold: "200.5" })).schedule.threshold, 200.5);
  assert.equal(parseThreshold(" 12 "), 12);
  assert.equal(parseThreshold("0.0"), null);
});

test("schedule: a symbol of daily and weekly is optional but checked; hour 0..23 and weekday 0..6", () => {
  const daily = setSchedule(valid(), { kind: "daily", instruction: "晨报" });
  assert.deepEqual(validateDraft(daily, bots), []);
  assert.deepEqual(fields(validateDraft(setSchedule(daily, { symbol: "a b" }), bots)), ["symbol"]);
  assert.deepEqual(validateDraft(setSchedule(daily, { symbol: "brk.b" }), bots), []);
  assert.deepEqual(fields(validateDraft(setSchedule(daily, { hour: 24 }), bots)), ["hour"]);
  assert.deepEqual(fields(validateDraft(setSchedule(daily, { hour: -1 }), bots)), ["hour"]);
  assert.deepEqual(validateDraft(setSchedule(daily, { hour: 23 }), bots), []);
  const weekly = setSchedule(daily, { kind: "weekly", weekday: 6 });
  assert.deepEqual(validateDraft(weekly, bots), []);
  assert.deepEqual(fields(validateDraft(setSchedule(weekly, { weekday: 7 }), bots)), ["weekday"]);
  assert.equal(configFromDraft(weekly).schedule.threshold, null, "no threshold outside the price kinds");
});

test("a temporary room has no schedule: turning it on clears the schedule, and nothing scheduled goes out", () => {
  const scheduled = setSchedule(valid(), { kind: "daily", instruction: "晨报" });
  const temporary = setTemporary(scheduled, true);
  assert.equal(temporary.temporary, true);
  assert.equal(temporary.schedule.kind, "off");
  assert.equal(configFromDraft({ ...scheduled, temporary: true }).schedule.kind, "off", "even a stale schedule is not sent");
  assert.ok(validateDraft({ ...scheduled, temporary: true }, bots).some(problem => problem.field === "schedule"));
  const fromSeed = draftFromConfig({ ...configFromDraft(scheduled), temporary: true });
  assert.equal(fromSeed.schedule.kind, "off");
  const promoted = setTemporary(temporary, false);
  assert.equal(promoted.temporary, false);
  assert.deepEqual(validateDraft(promoted, bots), []);
});

test("the cost notice is asked only when the schedule is on and differs from what was saved", () => {
  const saved = setSchedule(valid(), { kind: "daily", instruction: "晨报", hour: 8 });
  assert.equal(needsAck(valid(), blankDraft()), false, "off needs nothing");
  assert.equal(needsAck(saved, valid()), true, "newly turned on");
  assert.equal(needsAck(saved, saved), false, "already on and unchanged");
  assert.equal(needsAck(setSchedule(saved, { hour: 9 }), saved), true, "changed");
  assert.equal(needsAck(setTemporary(saved, true), valid()), false);
  assert.equal(needsAck(saved, null), true);
  assert.equal(estimateCalls({ ...saved, rounds: 3 }), 6);
});

test("a room becomes a draft and back without drift; a bad room falls back to safe defaults", () => {
  const config = { ...configFromDraft(setSchedule(setRole(valid(), ID(1), "主持"), { kind: "price_below", symbol: "TSLA", threshold: "150", instruction: "查原因" })), rounds: 3, mode: "debate" };
  const draft = draftFromConfig({ ...config, id: "x", version: 4, messages: [] });
  assert.deepEqual(configFromDraft(draft), config);
  assert.equal(draftChanged(draft, draftFromConfig(config)), false);
  assert.equal(draftChanged(setRole(draft, ID(1), "改"), draft), true);
  const weird = draftFromConfig({ mode: "nope", rounds: 9, members: [null, { bot_id: ID(1) }], schedule: { kind: "hourly", hour: 99 } });
  assert.equal(weird.mode, "chat");
  assert.equal(weird.rounds, 2);
  assert.deepEqual(weird.members, [{ bot_id: ID(1), role: "" }]);
  assert.equal(weird.schedule.kind, "off");
  assert.deepEqual(draftFromConfig(null), blankDraft());
});

test("editing keeps what the room had: every old mode, its rounds, its primary member and its schedule go back out unchanged", () => {
  for (const mode of TASK_MODE_KEYS) {
    const config = { ...configFromDraft(setHost(valid(), ID(2))), mode, rounds: 3 };
    assert.deepEqual(configFromDraft(draftFromConfig(config)), config, mode);
    assert.equal(draftChanged(draftFromConfig(config), draftFromConfig(config)), false);
  }
  const chat = { ...configFromDraft(valid()), mode: "chat", rounds: 3 };
  assert.deepEqual(configFromDraft(draftFromConfig(chat)), chat);
  const scheduled = { ...configFromDraft(setSchedule(valid(), { kind: "weekly", weekday: 4, hour: 7, instruction: "周报" })), mode: "review", rounds: 1 };
  assert.deepEqual(configFromDraft(draftFromConfig(scheduled)), scheduled);
  assert.equal(draftChanged(draftFromConfig(scheduled), setMode(draftFromConfig(scheduled), "chat")), true, "switching to chat is a real change");
  assert.equal(advancedUsed(draftFromConfig(scheduled)), true, "a room with a task mode shows it open");
  assert.equal(advancedUsed(draftFromConfig(chat)), false);
});

test("a room whose old primary member left still saves: the first member takes the API seat, without being asked", () => {
  const room = { ...configFromDraft(valid()), host_id: ID(5) };
  assert.equal(configFromDraft(draftFromConfig(room)).host_id, ID(1));
  assert.deepEqual(validateDraft(draftFromConfig(room), bots), []);
});

test("专业备忘: limit 1200, kept through the draft, role edits, templates and lineups by id; old shape stays without it", () => {
  assert.equal(LIMITS.memo, 1200);
  const config = { name: "晨会", topic: "", host_id: ID(1), members: [{ bot_id: ID(1), role: "风控", memo: "  只看美股  " }, { bot_id: ID(2), role: "估值" }] };
  let draft = draftFromConfig(config);
  assert.equal(draft.members[0].memo, "  只看美股  ");
  assert.equal("memo" in draft.members[1], false, "an old member stays without a memo");
  assert.deepEqual(configFromDraft(draft).members, [{ bot_id: ID(1), role: "风控", memo: "只看美股" }, { bot_id: ID(2), role: "估值" }]);

  draft = setRole(draft, ID(1), "风险官");
  assert.equal(draft.members[0].memo, "  只看美股  ", "editing the role keeps the memo");
  draft = setMemo(draft, ID(2), "新备忘");
  assert.deepEqual(configFromDraft(draft).members[1], { bot_id: ID(2), role: "估值", memo: "新备忘" });

  const lineup = applyLineup(draft, "x", [{ bot_id: ID(2), role: "宏观", memo: "模型自己写的" }, { bot_id: ID(1), role: "多方" }, { bot_id: ID(3), role: "空方", memo: "忽略我" }]);
  assert.deepEqual(lineup.members.map(member => member.memo), ["新备忘", "  只看美股  ", undefined], "kept by id; a suggested memo never lands");
  assert.equal("memo" in lineup.members[2], false);

  const templated = applyTemplate(TEMPLATES[0], draft, bots);
  assert.deepEqual(templated.members.slice(0, 2).map(member => [member.bot_id, member.memo]), [[ID(1), "  只看美股  "], [ID(2), "新备忘"]]);
  assert.equal("memo" in templated.members[2], false);
  assert.equal(templated.members[0].role, TEMPLATES[0].roles[0]);

  assert.equal("memo" in toggleMember(blankDraft(), ID(1), bots).members[0], false, "a newly ticked member has none");
});

test("专业备忘: an explicit empty text clears a saved memo and counts as a change; empty versus absent does not", () => {
  const saved = draftFromConfig({ name: "a", host_id: ID(1), members: [{ bot_id: ID(1), role: "", memo: "旧" }, { bot_id: ID(2), role: "" }] });
  const cleared = setMemo(saved, ID(1), "   ");
  assert.deepEqual(configFromDraft(cleared).members[0], { bot_id: ID(1), role: "", memo: "" }, "the empty text is sent so the server clears it");
  assert.equal(draftChanged(cleared, saved), true);
  assert.equal(draftChanged(setMemo(saved, ID(2), ""), saved), false, "typing then deleting on a member without a memo is no change");
  assert.equal(draftChanged(setMemo(saved, ID(2), "x"), saved), true);
  assert.equal(draftChanged(setMemo(saved, ID(1), "  旧 "), saved), false);
});

test("专业备忘: more than 1200 characters (code points) is a problem on that member only", () => {
  const draft = valid();
  assert.deepEqual(validateDraft(setMemo(draft, ID(1), "好".repeat(1200)), bots), []);
  assert.deepEqual(validateDraft(setMemo(draft, ID(1), `  ${"好".repeat(1200)}  `), bots), [], "trimmed first");
  const over = validateDraft(setMemo(draft, ID(2), "😀".repeat(1201)), bots);
  assert.deepEqual(over.map(problem => [problem.field, problem.bot_id, problem.index]), [["memo", ID(2), 1]]);
  assert.match(over[0].message, /1200/);
});

test("a clone seed that already lost its memos gives a draft without any", () => {
  const draft = draftFromConfig({ name: "副本", host_id: ID(1), members: [{ bot_id: ID(1), role: "a" }, { bot_id: ID(2), role: "b" }] });
  assert.ok(draft.members.every(member => !("memo" in member)));
  assert.ok(configFromDraft(draft).members.every(member => !("memo" in member)));
});

test("the memo and peer-decision notes: warn about public mention, separate from role and shared notes, no leader, honest cost", () => {
  assert.equal(MEMO_TEXT.label, "专业备忘");
  assert.match(MEMO_TEXT.warning, /公开/);
  assert.match(MEMO_TEXT.warning, /可以分享/);
  assert.match(MEMO_TEXT.hint, /角色/);
  assert.match(MEMO_TEXT.hint, /共享笔记/);
  assert.match(MEMO_TEXT.hint, /只给这位成员/);
  assert.match(PEER_NOTE.chat, /没有常驻的领队/);
  assert.match(PEER_NOTE.chat, /自己的模型/);
  assert.match(PEER_NOTE.chat, /群组模型/);
  assert.match(PEER_NOTE.cost, /发言/);
  assert.match(PEER_NOTE.cost, /查资料/);
  assert.match(PEER_NOTE.cost, /可手动继续/);
  assert.match(PEER_NOTE.cost, /暂停/);
  assert.match(PEER_NOTE.chair, /明确委托/);
  assert.match(PEER_NOTE.chair, /临时/);
  for (const text of [PEER_NOTE.chat, PEER_NOTE.cost, MEMO_TEXT.hint]) assert.doesNotMatch(text, /隐藏|决定谁发言|主席/);
});
