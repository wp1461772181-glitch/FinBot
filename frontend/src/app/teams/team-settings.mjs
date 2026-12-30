// The pure side of the 小组设置 dialog (TeamSettings.tsx): the draft a form edits, its checks (the server's limits), the member rules,
// the finance starting points and what ends up on the wire.  Every sentence is a Chinese key; the component wraps it with t().
// Nothing here reads the DOM, the network or the clock.

export const LIMITS = Object.freeze({ name: 60, topic: 1000, role: 240, instruction: 500, membersMin: 2, membersMax: 6, roundsMin: 1, roundsMax: 3, symbol: 16 });
export const MODE_KEYS = Object.freeze(["host", "parallel", "debate", "review", "free"]);
export const SCHEDULE_KINDS = Object.freeze(["off", "daily", "weekly", "filing", "price_above", "price_below"]);
export const SCHEDULE_LABELS = Object.freeze({
  off: "关闭", daily: "每天定时", weekly: "每周定时", filing: "出现新的 SEC 文件", price_above: "价格上穿阈值", price_below: "价格下穿阈值",
});
export const WEEKDAY_LABELS = Object.freeze(["周一", "周二", "周三", "周四", "周五", "周六", "周日"]);

const SYMBOL = /^[A-Z0-9][A-Z0-9.\-^=]*$/;
const PRICE_KINDS = ["price_above", "price_below"];

/** Characters as the server counts them (code points), not UTF-16 units. */
export function size(text) { return [...String(text ?? "")].length; }

export function blankSchedule() { return { kind: "off", symbol: "", threshold: "", hour: 9, weekday: 0, instruction: "" }; }

export function blankDraft() {
  return { name: "", topic: "", host_id: "", members: [], mode: "host", rounds: 2, temporary: false, schedule: blankSchedule() };
}

function clampInt(value, low, high, fallback) {
  const number = typeof value === "number" ? value : Number.NaN;
  return Number.isInteger(number) && number >= low && number <= high ? number : fallback;
}

/** A form draft from a Config (a room, a clone or a template seed).  Missing parts take safe defaults; a temporary room has no schedule. */
export function draftFromConfig(config) {
  const source = config ?? {};
  const members = Array.isArray(source.members) ? source.members.filter(member => member && typeof member.bot_id === "string")
    .map(member => ({ bot_id: member.bot_id, role: typeof member.role === "string" ? member.role : "" })) : [];
  const temporary = source.temporary === true;
  const schedule = source.schedule ?? {};
  const kind = SCHEDULE_KINDS.includes(schedule.kind) && !temporary ? schedule.kind : "off";
  const base = blankSchedule();
  return {
    name: typeof source.name === "string" ? source.name : "",
    topic: typeof source.topic === "string" ? source.topic : "",
    host_id: typeof source.host_id === "string" ? source.host_id : "",
    members,
    mode: MODE_KEYS.includes(source.mode) ? source.mode : "host",
    rounds: clampInt(source.rounds, LIMITS.roundsMin, LIMITS.roundsMax, 2),
    temporary,
    schedule: kind === "off" ? base : {
      kind,
      symbol: typeof schedule.symbol === "string" ? schedule.symbol : "",
      threshold: typeof schedule.threshold === "number" && Number.isFinite(schedule.threshold) ? String(schedule.threshold) : "",
      hour: clampInt(schedule.hour, 0, 23, base.hour),
      weekday: clampInt(schedule.weekday, 0, 6, base.weekday),
      instruction: typeof schedule.instruction === "string" ? schedule.instruction : "",
    },
  };
}

/** A price threshold typed as text: a plain positive decimal, or null. */
export function parseThreshold(text) {
  const value = String(text ?? "").trim();
  if (!/^\d+(\.\d+)?$/.test(value)) return null;
  const number = Number(value);
  return Number.isFinite(number) && number > 0 ? number : null;
}

/** The Config the server takes.  Text is trimmed, the symbol upper-cased, a threshold sent only for the price kinds, and a temporary room always has the schedule off. */
export function configFromDraft(draft) {
  const schedule = draft.schedule;
  const on = !draft.temporary && schedule.kind !== "off";
  return {
    name: draft.name.trim(),
    topic: draft.topic.trim(),
    host_id: draft.host_id,
    members: draft.members.map(member => ({ bot_id: member.bot_id, role: member.role.trim() })),
    mode: draft.mode,
    rounds: draft.rounds,
    temporary: draft.temporary,
    schedule: on ? {
      kind: schedule.kind,
      symbol: schedule.symbol.trim().toUpperCase(),
      threshold: PRICE_KINDS.includes(schedule.kind) ? parseThreshold(schedule.threshold) : null,
      hour: schedule.hour,
      weekday: schedule.weekday,
      instruction: schedule.instruction.trim(),
    } : { kind: "off", symbol: "", threshold: null, hour: 9, weekday: 0, instruction: "" },
  };
}

export function draftChanged(a, b) { return JSON.stringify(configFromDraft(a)) !== JSON.stringify(configFromDraft(b)); }

/** How a member's bot stands in the owner's list: usable, hidden (still usable) or removed (gone: it cannot stay in the group). */
export function memberState(botId, bots) {
  const bot = bots.find(item => item.id === botId);
  return !bot ? "removed" : bot.hidden ? "hidden" : "ok";
}

/** A label per bot id; bots that share a name get their title and, when still alike, a short id, so nobody has to rename a bot to tell them apart. */
export function botLabels(bots) {
  const key = bot => bot.name.trim().toLowerCase();
  const counts = new Map();
  for (const bot of bots) counts.set(key(bot), (counts.get(key(bot)) ?? 0) + 1);
  const withTitle = bot => (counts.get(key(bot)) ?? 0) > 1 && bot.title.trim() ? `${bot.name} · ${bot.title.trim()}` : bot.name;
  const second = new Map();
  for (const bot of bots) second.set(withTitle(bot), (second.get(withTitle(bot)) ?? 0) + 1);
  return new Map(bots.map(bot => [bot.id, (second.get(withTitle(bot)) ?? 0) > 1 ? `${withTitle(bot)} #${bot.id.slice(0, 4)}` : withTitle(bot)]));
}

export function removeMember(draft, botId) {
  if (!draft.members.some(member => member.bot_id === botId)) return draft;
  const members = draft.members.filter(member => member.bot_id !== botId);
  return { ...draft, members, host_id: draft.host_id === botId ? (members[0]?.bot_id ?? "") : draft.host_id };
}

/** Ticking a bot adds it (at most 6, only a bot the owner has); ticking it again removes it.  The first member becomes the host until one is chosen. */
export function toggleMember(draft, botId, bots) {
  if (draft.members.some(member => member.bot_id === botId)) return removeMember(draft, botId);
  if (draft.members.length >= LIMITS.membersMax || !bots.some(bot => bot.id === botId)) return draft;
  return { ...draft, members: [...draft.members, { bot_id: botId, role: "" }], host_id: draft.host_id && draft.members.some(m => m.bot_id === draft.host_id) ? draft.host_id : botId };
}

export function setHost(draft, botId) {
  return draft.members.some(member => member.bot_id === botId) ? { ...draft, host_id: botId } : draft;
}

export function setRole(draft, botId, role) {
  return { ...draft, members: draft.members.map(member => member.bot_id === botId ? { ...member, role } : member) };
}

/** A scratch room has no triggers: turning it on clears the schedule. */
export function setTemporary(draft, on) {
  return { ...draft, temporary: on, schedule: on ? blankSchedule() : draft.schedule };
}

export function setSchedule(draft, patch) { return { ...draft, schedule: { ...draft.schedule, ...patch } }; }

/** Model calls one run makes at most about: every member speaks in every round.  A host's plan and summary come on top. */
export function estimateCalls(draft) { return draft.members.length * draft.rounds; }

/** Whether turning the schedule on (or changing it) needs the owner to tick the cost notice: only when it differs from what was saved. */
export function needsAck(draft, base) {
  if (draft.temporary || draft.schedule.kind === "off") return false;
  return JSON.stringify(configFromDraft(draft).schedule) !== JSON.stringify(configFromDraft(base ?? blankDraft()).schedule);
}

/** Finance starting points.  roles[0] is the host.  None turns a schedule on; they never name a bot, the owner's own bots take the seats. */
export const TEMPLATES = Object.freeze([
  { id: "committee", name: "投资委员会", mode: "host", rounds: 2,
    topic: "围绕一个投资标的开会：先各自独立研究，再由主持人汇总分歧，给出需要决策的结论。",
    roles: ["主席：拆解问题、控制讨论节奏，最后汇总结论和未解决的分歧。", "基本面研究员：看业务、行业位置和增长来源。", "估值与财务分析师：看财务质量、估值和关键假设。", "风险官：专门找风险、反例和会让判断失效的条件。"] },
  { id: "bullbear", name: "多空辩论", mode: "debate", rounds: 3,
    topic: "就一个标的做多空辩论：双方各自陈述，互相质疑，主持人最后说明哪一方的证据更扎实。",
    roles: ["主持人：保持中立，要求双方给出证据，最后总结胜负依据。", "多方：论证买入或持有的理由，并回应空方的质疑。", "空方：论证风险和回避的理由，并回应多方的质疑。"] },
  { id: "earnings", name: "财报研究", mode: "parallel", rounds: 2,
    topic: "拆读一份财报：各位成员同时从自己的角度读，再汇总成一份财报要点。",
    roles: ["主持人：把财报拆成几个问题分给成员，最后汇总要点。", "业绩与指引：收入、利润、指引与市场预期的差异。", "财务质量：现金流、应收、存货和一次性项目。", "风险与反方：管理层表述里经不起推敲的地方。"] },
]);

/**
 * A template onto the draft: the owner's chosen members first (the host leads), then other visible bots, up to the template's seats.
 * The name, topic and members already typed are kept; mode and rounds follow the template; the schedule is always off.
 */
export function applyTemplate(template, draft, bots, translate = text => text) {
  const known = new Set(bots.map(bot => bot.id));
  const chosen = [...draft.members].filter(member => known.has(member.bot_id)).sort((a, b) => Number(b.bot_id === draft.host_id) - Number(a.bot_id === draft.host_id)).map(member => member.bot_id);
  const rest = bots.filter(bot => !bot.hidden && !chosen.includes(bot.id)).map(bot => bot.id);
  const ids = [...chosen, ...rest].slice(0, Math.min(template.roles.length, LIMITS.membersMax));
  return {
    ...draft,
    name: draft.name.trim() ? draft.name : translate(template.name),
    topic: draft.topic.trim() ? draft.topic : translate(template.topic),
    members: ids.map((id, at) => ({ bot_id: id, role: translate(template.roles[at]) })),
    host_id: ids[0] ?? "",
    mode: template.mode,
    rounds: template.rounds,
    schedule: blankSchedule(),
  };
}

/** Every problem that stops a save, in form order: {field, message, index?, bot_id?}.  The limits are the server's. */
export function validateDraft(draft, bots) {
  const problems = [];
  const add = (field, message, extra = {}) => problems.push({ field, message, ...extra });
  const name = draft.name.trim();
  if (!name) add("name", "请填写小组名称。");
  else if (size(name) > LIMITS.name) add("name", "名称最多 60 个字。");
  if (size(draft.topic.trim()) > LIMITS.topic) add("topic", "话题最多 1000 个字。");

  const ids = draft.members.map(member => member.bot_id);
  if (ids.length < LIMITS.membersMin) add("members", "至少选择 2 位成员，其中包含主持人。");
  if (ids.length > LIMITS.membersMax) add("members", "最多选择 6 位成员。");
  if (new Set(ids).size !== ids.length) add("members", "同一个 bot 只能加入一次。");
  if (!ids.includes(draft.host_id)) add("host", "请选择主持人，主持人必须是小组成员。");
  draft.members.forEach((member, index) => {
    if (memberState(member.bot_id, bots) === "removed") add("member", "这位成员的 bot 已被移除，请先把它从小组中去掉。", { index, bot_id: member.bot_id });
    if (size(member.role.trim()) > LIMITS.role) add("role", "角色说明最多 240 个字。", { index, bot_id: member.bot_id });
  });

  if (!MODE_KEYS.includes(draft.mode)) add("mode", "讨论方式无效。");
  if (!Number.isInteger(draft.rounds) || draft.rounds < LIMITS.roundsMin || draft.rounds > LIMITS.roundsMax) add("rounds", "轮数需要在 1 到 3 之间。");

  const schedule = draft.schedule;
  if (schedule.kind !== "off" && !SCHEDULE_KINDS.includes(schedule.kind)) add("schedule", "触发方式无效。");
  else if (schedule.kind !== "off" && draft.temporary) add("schedule", "临时小组不能设置定时或触发。");
  else if (schedule.kind !== "off") {
    const symbol = schedule.symbol.trim().toUpperCase();
    const needsSymbol = schedule.kind === "filing" || PRICE_KINDS.includes(schedule.kind);
    if (!symbol && needsSymbol) add("symbol", "请填写股票代码，例如 AAPL。");
    else if (symbol && (!SYMBOL.test(symbol) || size(symbol) > LIMITS.symbol)) add("symbol", "股票代码只能包含字母、数字和 . - ^ = 符号，最长 16 位。");
    if (PRICE_KINDS.includes(schedule.kind) && parseThreshold(schedule.threshold) === null) add("threshold", "请填写大于 0 的价格阈值。");
    if (schedule.kind === "daily" || schedule.kind === "weekly") {
      if (!Number.isInteger(schedule.hour) || schedule.hour < 0 || schedule.hour > 23) add("hour", "整点需要在 0 到 23 之间。");
    }
    if (schedule.kind === "weekly" && (!Number.isInteger(schedule.weekday) || schedule.weekday < 0 || schedule.weekday > 6)) add("weekday", "星期无效。");
    const instruction = schedule.instruction.trim();
    if (!instruction) add("instruction", "请写下触发后要让小组做什么。");
    else if (size(instruction) > LIMITS.instruction) add("instruction", "触发说明最多 500 个字。");
  }
  return problems;
}
