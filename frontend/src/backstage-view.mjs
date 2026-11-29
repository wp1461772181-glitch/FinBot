// 后台 (the owner's read-only backstage): what the tabs show, as plain rows.  Pure: no React, no window, no fetch.
//
// The API's answers (app/backstage_api.py) go in; rows of display text come out.  A phrase that needs translating is returned as its Chinese
// source text (the component passes it through t()); numbers, times and ids are returned ready to print.  Nothing here guesses a value the API
// did not give: a cost the API could not price is 「未设价格」, a missing figure is a dash.
import { toolLabel } from "./agent-tool-labels.mjs";
import { paths } from "./routes.mjs";

const DASH = "—";

/**
 * The words a sentence is put together from: the translation function and the punctuation of the interface language.  The default is Chinese as written here
 * (what the tests read); a component passes `{ t, colon: colon(), comma: comma(), list: comma(), parens }` from i18n so a composed line reads right in English too.
 */
export const ZH_WORDS = Object.freeze({ t: (phrase) => phrase, colon: "：", comma: "，", list: "、", parens: (value) => `（${value}）` });
const SEARCH_MAX = 100;

// ---- the shared small formatters ---------------------------------------------------------------------------------

/** "850 ms", "2.5 s", "1 min 2 s"; a dash when there is no figure. */
export function formatMs(ms) {
  if (typeof ms !== "number" || !Number.isFinite(ms)) return DASH;
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`;
  const seconds = Math.round(ms / 1000);
  return `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

/** 1,870; a dash when there is no figure. */
export function formatTokens(count) {
  return typeof count === "number" && Number.isFinite(count) ? Math.round(count).toLocaleString("en-US") : DASH;
}

/** A dollar figure: two decimals, four under ten cents (a routine call costs a fraction of a cent), the digits that matter under 0.0001. */
export function formatUsd(value) {
  if (typeof value !== "number" || !Number.isFinite(value)) return DASH;
  if (value > 0 && value < 0.0001) return `$${value.toFixed(8).replace(/0+$/, "")}`;
  if (value > 0 && value < 0.1) return `$${value.toFixed(4)}`;
  return `$${value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

/**
 * The cost cell.  `amount` is a number; `unpriced` is a call (or calls) that used a model with no price set (the page says 「未设价格」, never a figure it made up);
 * `none` is no model call at all; `unrecorded` is a turn (or call) the ledger never booked, not a missing price; `pending` is a turn whose ledger rows are still being written (记账中).  `hadCalls` says whether anything was called;
 * `state` is the server's own `cost_state` when it gave one (an older answer has none and the page judges from the figure).
 */
export function costCell(cost, hadCalls, state) {
  if (state === "pending") return { kind: "pending", amount: "" };
  if (state === "unrecorded") return { kind: "unrecorded", amount: "" };
  if (typeof cost === "number" && Number.isFinite(cost)) return { kind: "amount", amount: formatUsd(cost) };
  if (state === "none") return { kind: "none", amount: "" };
  if (state === "unpriced") return { kind: "unpriced", amount: "" };
  return { kind: hadCalls ? "unpriced" : "none", amount: "" };
}

/** "11-13 01:50" in the zone given (the browser's own when none is). */
export function formatTime(value, timeZone) {
  const date = new Date(value ?? "");
  if (value === null || value === undefined || Number.isNaN(date.getTime())) return DASH;
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-GB", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23", ...(timeZone ? { timeZone } : {}) })
    .formatToParts(date).map((part) => [part.type, part.value]));
  return `${parts.month}-${parts.day} ${parts.hour}:${parts.minute}`;
}

const TIERS = { low: "低档", mid: "中档", high: "高档", max: "深度研究" };
/** 低档 / 中档 / 高档, or a dash. */
export function tierLabel(tier) {
  return TIERS[tier] ?? DASH;
}

const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const list = (value) => (Array.isArray(value) ? value : []);
const text = (value) => (typeof value === "string" ? value.trim() : "");

// ---- 回答 ----------------------------------------------------------------------------------------------------------

export const ANSWER_FILTER_DEFAULTS = Object.freeze({ botId: "", engine: "", status: "", highTier: false, slow: false, reconcileFlagged: false, feedbackBad: false, q: "", before: "" });
export const ANSWER_ENGINES = [{ value: "v2", label: "新流程" }, { value: "v1", label: "旧流程" }];
export const ANSWER_STATUSES = ["succeeded", "failed", "cancelled", "waiting_for_input", "incomplete"];

const STATUS = {
  succeeded: { label: "已回答", kind: "success" },
  failed: { label: "失败", kind: "failure" },
  cancelled: { label: "已取消", kind: "neutral" },
  waiting_for_input: { label: "等你回复", kind: "action" },
  incomplete: { label: "没有完成", kind: "failure" },
};
/** `{ label, kind }` of an answer's status (kind is a StatusBadge kind); an unknown status is shown as it came. */
export function answerStatus(status) {
  return STATUS[status] ?? { label: text(status) || DASH, kind: "neutral" };
}

function paramsOf(entries) {
  const params = new URLSearchParams();
  for (const [key, value] of entries) if (value !== "" && value !== null && value !== undefined && value !== false) params.set(key, String(value));
  const out = params.toString();
  return out ? `?${out}` : "";
}

/** The query string of the answers list: only what is set.  「只看用了高档的」 is tier=high, 「只看慢的」 is slow=1, 「数字没对上」 is reconcile=flagged,
 * 「被点不好的」 is feedback=bad; the search text is cut to the 100 characters the API takes. */
export function answersQuery(filters) {
  const f = { ...ANSWER_FILTER_DEFAULTS, ...filters };
  return paramsOf([["bot_id", f.botId], ["engine", f.engine], ["status", f.status], ["tier", f.highTier ? "high" : ""], ["slow", f.slow ? "1" : ""],
    ["reconcile", f.reconcileFlagged ? "flagged" : ""], ["feedback", f.feedbackBad ? "bad" : ""], ["q", text(f.q).slice(0, SEARCH_MAX)], ["before", f.before]]);
}

/** "?before=<cursor>" for the lists that only page (操作记录, 提醒投递). */
export function pagedQuery(before) {
  return paramsOf([["before", before]]);
}

/** The rule line shown with 「只看慢的」: the API names the p90 it used. */
export function slowRuleText(thresholdMs, w = ZH_WORDS) {
  return typeof thresholdMs === "number" && Number.isFinite(thresholdMs) ? `${w.t("慢的标准：耗时高于本页回答的 90 分位")}${w.parens(formatMs(thresholdMs))}` : "";
}

/** One line of the answers table. */
export function answerRow(item, timeZone, w = ZH_WORDS) {
  const calls = Number(item?.model_calls) || 0;
  const total = Number(item?.tokens?.total) || 0;
  return {
    id: item?.message_id ?? "",
    time: formatTime(item?.created_at, timeZone),
    bot: text(item?.bot_name) || DASH,
    question: text(item?.question) || w.t("（没有问题文字）"),
    status: answerStatus(item?.status),
    tier: w.t(tierLabel(item?.tier)),
    time_taken: formatMs(item?.total_ms),
    calls: calls > 0 ? String(calls) : DASH,
    tokens: total > 0 ? formatTokens(total) : DASH,
    cost: costCell(item?.cost_usd, calls > 0 || total > 0, item?.cost_state),
    old_engine: item?.engine === "v1",
    feedback: ANSWER_VERDICT_LABELS[item?.feedback] ? w.t(ANSWER_VERDICT_LABELS[item.feedback]) : "",
  };
}

/** The owner's 「好／不好」 on an answer (5d-3a), as the backstage words it. */
const ANSWER_VERDICT_LABELS = { good: "你点了好", bad: "你点了不好" };

/** The detail's 「你的评价」: his verdict and, with 不好, his reason; null when he gave none. */
export function answerFeedbackBlock(detail, w = ZH_WORDS) {
  const verdict = detail?.feedback?.verdict;
  if (!ANSWER_VERDICT_LABELS[verdict]) return null;
  const reason = verdict === "bad" ? text(detail.feedback.reason) : "";
  return { verdict, text: w.t(ANSWER_VERDICT_LABELS[verdict]), reason: reason ? `${w.t("原因")}${w.colon}${reason}` : "" };
}

/** The lines above the timeline: an old-engine record, a turn that did not finish, a switch to the backup model. */
export function answerNotes(detail, w = ZH_WORDS) {
  const notes = [];
  if (detail?.engine === "v1") notes.push({ kind: "old_engine", text: w.t("旧流程的记录，只有部分经过") });
  if (detail?.status === "incomplete") notes.push({ kind: "incomplete", text: w.t("这一轮没有答完，下面是它留下的记录") });
  if (detail?.ordered === false && list(detail?.events).length > 1) notes.push({ kind: "unordered", text: w.t("这条记录没有时间顺序，按类别排列") });
  const backup = detail?.backup_model;
  if (isObject(backup) && (backup.from || backup.to)) notes.push({ kind: "backup", text: `${w.t("改用备用模型")}${w.colon}${backup.from ?? DASH} → ${backup.to ?? DASH}${backup.reason ? w.parens(backup.reason) : ""}` });
  const brought = list(detail?.latest_known).filter((symbol) => typeof symbol === "string" && symbol);
  if (brought.length) notes.push({ kind: "latest_known", text: `${w.t("系统带上了")}${w.colon}${brought.join(w.list)}` });
  if (detail?.cost_state === "unrecorded") notes.push({ kind: "unrecorded", text: w.t("这一轮没有记账（早于记账功能，或记账丢失）") });
  if (detail?.cost_state === "pending") notes.push({ kind: "pending", text: w.t("记账中：有些调用的费用还在写入，稍后再看") });
  const lacking = list(detail?.missing_prices).map((name) => w.t(PRICE_NAMES[name] ?? text(name))).filter(Boolean);
  if (detail?.cost_state === "unpriced" && lacking.length) notes.push({ kind: "unpriced", text: `${w.t("未设价格的调用缺")}${w.colon}${lacking.join(w.list)}` });
  return notes;
}

/** One line per helper (小助手) the turn handed work to: the model, how many steps, what it read, whether it finished, how long.  Nothing when there were none. */
export function helperLines(detail, w = ZH_WORDS) {
  return list(detail?.helpers).filter(isObject).map((helper, index) => {
    const steps = Number(helper.steps);
    const tools = [...new Set(list(helper.tools).filter((name) => typeof name === "string" && name).map((name) => w.t(toolLabel(name))))];
    const seconds = Number(helper.seconds);
    const parts = [w.t("小助手"), text(helper.model), Number.isFinite(steps) && helper.steps !== null ? `${steps} ${w.t("步")}` : "",
      tools.length ? `${w.t("读了")} ${tools.join(w.list)}` : "", helper.complete === false ? w.t("未做完") : helper.complete === true ? w.t("已做完") : "",
      Number.isFinite(seconds) && helper.seconds !== null && helper.seconds !== "" ? formatMs(seconds * 1000) : ""].filter(Boolean);
    return { id: text(helper.call_id) || `helper-${index}`, complete: helper.complete !== false, text: parts.join(" · ") };
  });
}

/** The fixed line under the flagged lines of the figure check: the owner judges, the check does not. */
export const RECONCILE_NOTE = "这些数字在这一轮读到的资料里都找不到；不一定是错，可能是模型自己的知识或算法，请对照原文判断。";

/**
 * The detail's 「数字对账结果」 block (5d-1): how many figures were checked, each flagged line with its values, and the fixed note under them; a check that
 * failed says so.  Null when the answer was not checked (an old turn, the switch off, a guest's).
 */
export function reconcileBlock(detail, w = ZH_WORDS) {
  const found = detail?.reconciliation;
  if (!isObject(found)) return null;
  const title = w.t("数字对账结果");
  if (found.state === "error" || text(found.error)) {
    return { kind: "error", title, checked: "", text: `${w.t("对账没有做完")}${w.colon}${text(found.error) || w.t("未知原因")}`, lines: [], note: "" };
  }
  const lines = list(found.flagged).filter(isObject).map((item) => ({ line: text(item.line), values: list(item.values).filter((value) => typeof value === "string" && value).join(w.list) }))
    .filter((item) => item.line);
  const figures = typeof found.figures === "number" && Number.isFinite(found.figures) ? `${w.t("查过的数字")}${w.colon}${found.figures}` : "";
  return { kind: lines.length ? "flagged" : "clean", title, checked: figures, text: lines.length ? "" : w.t("没有找不到出处的数字。"), lines, note: lines.length ? w.t(RECONCILE_NOTE) : "" };
}

function compactJson(value, max = 600) {
  if (!isObject(value) || Object.keys(value).length === 0) return "";
  let out = "";
  try { out = JSON.stringify(value); } catch { return ""; }
  return out.length > max ? `${out.slice(0, max)}…` : out;
}

function toolResultText(result, w) {
  if (!isObject(result)) return w.t("没有结果记录");
  if (result.ok === false) return `${w.t("失败")}${w.colon}${text(result.error_code) || w.t("未知原因")}`;
  const titles = list(result.row_titles).filter((title) => typeof title === "string" && title);
  return `${w.t("成功")}${typeof result.count === "number" ? `${w.comma}${w.t("共")} ${result.count} ${w.t("条")}` : ""}${titles.length ? `${w.colon}${titles.join(w.list)}` : ""}`;
}

function targetText(target) {
  if (!isObject(target)) return "";
  return text(target.kind) || [text(target.symbol), text(target.title)].filter(Boolean).join(" ");
}

/** The vertical timeline of one turn, in the order it happened: question, narration, model calls, tool calls, the card and what became of it, the answer. */
export function detailTimeline(detail, timeZone, w = ZH_WORDS) {
  if (!isObject(detail)) return [];
  const steps = [];
  if (text(detail.question)) steps.push({ kind: "question", title: w.t("问题"), text: detail.question });
  const offsets = { offset: "", done_offset: "" };
  const narrations = list(detail.narration).map((line) => (text(line) ? { kind: "narration", title: w.t("过程"), text: line, ...offsets } : null));
  const models = list(detail.model_calls).map((call) => {
    if (!isObject(call)) return null;
    const total = Number(call.tokens?.total) || 0;
    return { kind: "model", title: text(call.catalog_name) || text(call.model) || w.t("未知模型"), tier: w.t(tierLabel(call.tier)), purpose: text(call.purpose), attempt: Number(call.attempt) || 1,
      ok: call.ok !== false, error: text(call.error), ms: formatMs(call.ms), tokens: total > 0 ? formatTokens(total) : DASH, cost: costCell(call.cost_usd, total > 0, call.recorded === false ? "unrecorded" : undefined), time: formatTime(call.at, timeZone),
      images: Number(call.images) > 0 ? Number(call.images) : 0, ...offsets };
  });
  const tools = list(detail.tool_calls).map((call) => (isObject(call)
    ? { kind: "tool", id: call.call_id, title: w.t(toolLabel(call.name)) || w.t("未知工具"), name: text(call.name), arguments: compactJson(call.arguments), state: text(call.status) || "unfinished", result: toolResultText(call.result, w), ...offsets }
    : null));
  const body = [];
  const used = new Set();
  const place = (step) => { if (step && !used.has(step)) { used.add(step); body.push(step); return step; } return null; };
  const since = (ms) => (typeof ms === "number" && Number.isFinite(ms) && ms >= 0 ? `+${formatMs(ms)}` : "");
  if (detail.ordered === true) {
    for (const event of list(detail.events)) {
      if (!isObject(event)) continue;
      const done = event.kind === "tool_done";
      const step = event.kind === "narration" ? narrations[event.index] : event.kind === "model_call" ? models[event.index]
        : event.kind === "tool_call" || done ? tools.find((candidate) => candidate && candidate.id !== undefined && candidate.id === event.call_id) : null;
      if (!step) continue;
      if (done) step.done_offset = since(event.at_ms);
      else if (place(step)) step.offset = since(event.at_ms);
    }
  }
  for (const group of [narrations, models, tools]) for (const step of group) place(step);
  steps.push(...body.map(({ id, ...step }) => step));
  const card = detail.card;
  if (isObject(card)) {
    const consent = isObject(card.consent) ? card.consent : null;
    const state = consent ? operationStatus({ status: consent.status, expired: consent.expired, decided_at: consent.decided_at }) : null;
    const stateLabel = state ? w.t(state.label) : "";
    steps.push({ kind: "card", title: text(card.title) || w.t("确认卡片"), text: text(card.question), targets: list(card.targets).map(targetText).filter(Boolean),
      choices: list(card.choices).map((choice) => text(choice?.label)).filter(Boolean), state });
    if (consent && state && (consent.status !== "proposed" || consent.expired)) steps.push({ kind: "card_result", title: stateLabel, time: formatTime(consent.decided_at, timeZone), result: operationResultText(consent.result, w) });
  }
  if (text(detail.answer)) steps.push({ kind: "answer", title: w.t("回答"), text: detail.answer });
  return steps;
}

// ---- 用量 ----------------------------------------------------------------------------------------------------------

export const USAGE_GROUPS = [{ value: "day", label: "按天" }, { value: "model", label: "按模型" }, { value: "bot", label: "按 bot" }, { value: "purpose", label: "按用途" }];
export const USAGE_PRESETS = [7, 30];

/** The last `days` UTC days ending at `today` (YYYY-MM-DD), both ends included.  The API's days are UTC days. */
export function usageRange(days, today) {
  const end = new Date(`${today}T00:00:00Z`);
  const start = new Date(end);
  start.setUTCDate(start.getUTCDate() - (days - 1));
  return { from: start.toISOString().slice(0, 10), to: today };
}

/** "?from=&to=&group=" with only what is set. */
export function usageQuery({ from, to, group }) {
  return paramsOf([["from", from], ["to", to], ["group", group]]);
}

const PRICE_NAMES = { input: "输入价", output: "输出价", cache_read: "缓存读取价", cache_write: "缓存写入价",
  // Calls that belong to no model entry (the test before saving one, the knowledge index's embedding): priced under 「其他调用的价格」 on settings → models (11-29)
  no_entry: "不属于任何模型条目的调用（保存模型前的连接测试、知识库向量化）：在「设置 → 模型」的「其他调用的价格」里填" };
const PURPOSES = { chat: "对话", summary: "摘要", profile: "画像", judge: "核查", forecast: "预测", earnings: "财报", material_analysis: "材料分析", news: "新闻", routine: "例行任务", duty: "值班", helper: "小助手", memory: "记忆整理", quality: "每周自检",
  query_expansion: "查询扩展", localization: "翻译", knowledge: "知识库", other: "其他" };

/** The name of a group: a purpose in words; a day, a model and a bot as the API labels them. */
export function usageGroupLabel(group, row, w = ZH_WORDS) {
  if (group === "purpose") return PURPOSES[row?.key] ? w.t(PURPOSES[row.key]) : text(row?.label) || text(row?.key);
  return text(row?.label) === "（无）" ? w.t("（无）") : text(row?.label) || text(row?.key);
}

function usageFields(g, w) {
  const tokens = isObject(g?.tokens) ? g.tokens : {};
  const calls = Number(g?.calls) || 0;
  return { calls: String(calls), failed: String(Number(g?.failed_calls) || 0), input: formatTokens(tokens.input ?? 0), output: formatTokens(tokens.output ?? 0),
    cache: `${formatTokens(tokens.cache_read ?? 0)} / ${formatTokens(tokens.cache_write ?? 0)}`, p50: formatMs(g?.ms_p50), cost: costCell(g?.cost_usd, calls > 0),
    missing: list(g?.missing_prices).map((name) => w.t(PRICE_NAMES[name] ?? text(name))).filter(Boolean), unpriced_calls: Number(g?.unpriced_calls) || 0 };
}

/** One line of the usage table. */
export function usageRow(g, group, w = ZH_WORDS) {
  return { key: text(g?.key), label: usageGroupLabel(group, g, w), ...usageFields(g, w) };
}

/** The totals line. */
export function usageTotalsRow(totals, w = ZH_WORDS) {
  return { key: "total", label: w.t("合计"), ...usageFields(totals, w) };
}

// ---- 操作记录 ------------------------------------------------------------------------------------------------------

const OPERATION_STATUS = {
  proposed: { label: "等待确认", kind: "action" },
  executing: { label: "执行中", kind: "progress" },
  complete: { label: "已完成", kind: "success" },
  cancelled: { label: "已取消", kind: "neutral" },
  cancelling: { label: "取消中", kind: "progress" },
};

/** A card's state.  A card that lapsed and that nobody decided says so in those words; one pressed after it lapsed is just 已过期. */
export function operationStatus({ status, expired, decided_at: decidedAt }) {
  if (status === "expired" || (status === "proposed" && expired)) return { label: decidedAt ? "已过期" : "已过期，未处理", kind: "neutral" };
  return OPERATION_STATUS[status] ?? { label: text(status) || DASH, kind: "neutral" };
}

function operationResultText(result, w) {
  if (!isObject(result)) return DASH;
  const outcomes = list(result.outcomes).filter(isObject);
  const failed = outcomes.filter((outcome) => outcome.ok === false);
  if (result.ok === false || failed.length) return `${w.t("失败")}${w.colon}${failed.map((outcome) => text(outcome.error_code)).filter(Boolean).join(w.list) || w.t("未知原因")}`;
  return w.t("成功");
}

/** One line of the confirmation cards table. */
export function operationRow(item, timeZone, w = ZH_WORDS) {
  const operations = list(item?.operations).map((operation) => w.t(toolLabel(operation?.name))).filter(Boolean).join(w.list);
  const targets = list(item?.targets).map(targetText).filter(Boolean).join(w.list);
  return {
    id: item?.id ?? "",
    time: formatTime(item?.created_at, timeZone),
    bot: text(item?.bot_name) || DASH,
    what: text(item?.title) || w.t("操作"),
    detail: [operations, targets].filter(Boolean).join(" · "),
    status: operationStatus(item ?? {}),
    decided_at: formatTime(item?.decided_at, timeZone),
    result: operationResultText(item?.result, w),
  };
}

// ---- 提醒投递 ------------------------------------------------------------------------------------------------------

const SOURCES = { notify: "提醒", routine: "任务", duty: "值班", brief: "早间简报", sentinel: "盯盘提醒", prep: "财报前瞻" };
const CHANNELS = { telegram: "Telegram", wechat: "微信", pushover: "Pushover" };

function deliveryStatus(item) {
  if (item?.status === "sent") return item.failure === "partial" ? { label: "部分送达", kind: "action" } : { label: "已发送", kind: "success" };
  if (item?.status === "pending") return { label: "等待发送", kind: "progress" };
  if (item?.status === "failed") return item.failure === "expired" ? { label: "过期未发", kind: "failure" } : { label: "发送失败", kind: "failure" };
  return { label: text(item?.status) || DASH, kind: "neutral" };
}

/** One line of the outbox table.  `feedback` is null except on a duty or brief row: then its group id and the verdict given (null for none yet). */
export function deliveryRow(item, timeZone, w = ZH_WORDS) {
  const group = text(item?.group_id) || text(item?.id);
  return {
    id: item?.id ?? "",
    time: formatTime(item?.created_at, timeZone),
    source: SOURCES[item?.source] ?? (text(item?.source) || DASH),
    channel: CHANNELS[item?.channel] ?? (text(item?.channel) || DASH),
    status: deliveryStatus(item),
    acked: item?.acked_at ? formatTime(item.acked_at, timeZone) : item?.status === "sent" ? w.t("未确认") : DASH,
    text: text(item?.text),
    feedback: FEEDBACK_SOURCES.includes(item?.source) && group ? { group, verdict: FEEDBACK_VERDICTS.includes(item?.feedback) ? item.feedback : null } : null,
  };
}

/** The outbox sources a 「有用／没用」 is asked for, and the two buttons (labels are Chinese source text for t()). */
export const FEEDBACK_SOURCES = ["duty", "brief"];
export const FEEDBACK_VERDICTS = ["useful", "not_useful"];
export const FEEDBACK_CHOICES = [{ verdict: "useful", label: "有用" }, { verdict: "not_useful", label: "没用" }];
export const FEEDBACK_FAILED = "没记上";

/** The body of POST /backstage/feedback for one duty or brief message. */
export function feedbackBody(group, verdict) {
  return { target: "outbox", target_id: group, verdict };
}

// ---- 值班 ----------------------------------------------------------------------------------------------------------

const DUTY_DECISIONS = {
  tell_now: { label: "告诉你", kind: "action" },
  digest: { label: "攒进简报", kind: "neutral" },
  record: { label: "只记下", kind: "neutral" },
  ignore: { label: "不理会", kind: "neutral" },
};
const DUTY_OUTCOMES = {
  failed: { label: "失败", kind: "failure" },
  no_decision: { label: "没有决定", kind: "neutral" },
  dropped: { label: "丢弃", kind: "neutral" },
  skipped_off: { label: "已关闭", kind: "neutral" },
};
const DUTY_MODES = { shadow: "只观察", on: "已开启", off: "已关闭" };
const DUTY_MODE_LINES = {
  shadow: "现在只观察：它会判断，但不会发消息给你。",
  on: "已开启：『告诉你』的会按你的通道设置发出。",
  off: "已关闭",
};

/** What the agent did with an alert: its decision when it made one, else how the wake-up ended. */
export function dutyDecision(item) {
  return DUTY_DECISIONS[item?.decision] ?? DUTY_OUTCOMES[item?.outcome] ?? { label: text(item?.outcome) || DASH, kind: "neutral" };
}

/** Whether a 「告诉你」 message went out: only said in mode 开启 (a mode that only observes sends nothing, and says so by its tag). */
export function dutyDelivery(item) {
  if (item?.decision !== "tell_now" || !item?.delivery) return "";
  if (item.delivery === "queued") return "已发出";
  if (item.delivery === "capped") return "超过今天的上限，没发";
  if (item.delivery === "held_night") return "夜里压住，没发";      // the sentinel held the alert for the 08:00 digest; nothing is sent at night
  if (item.delivery === "briefed") return "已随早间简报发出";      // the morning brief carried the held message
  return "发送失败";
}

/** The sentence at the top of the tab: the mode now, in plain words (an unknown mode says nothing rather than guess). */
export function dutyModeLine(mode) {
  return DUTY_MODE_LINES[mode] ?? "";
}

/** One line of the duty table.  `open` is the id the drawer takes (null when the turn left no record). */
export function dutyRow(item, timeZone, w = ZH_WORDS) {
  return {
    id: String(item?.id ?? ""),
    time: formatTime(item?.created_at, timeZone),
    symbol: text(item?.symbol) || DASH,
    what: text(item?.what) || DASH,
    decision: dutyDecision(item ?? {}),
    reason: text(item?.reason),
    message: text(item?.message),
    delivery: dutyDelivery(item),
    mode: DUTY_MODES[item?.mode] ? w.t(DUTY_MODES[item.mode]) : DASH,
    open: typeof item?.message_id === "string" && item.message_id ? item.message_id : null,
  };
}

// ---- 记忆变更 ------------------------------------------------------------------------------------------------------

/** The filters of the memory-changes tab: 对象 (target), 变更 (a group of actions), 谁改的 (by), the search text and the cursor. */
export const MEMORY_FILTER_DEFAULTS = Object.freeze({ target: "", change: "", by: "", q: "", before: "" });
export const MEMORY_TARGETS = [{ value: "profile", label: "记忆" }, { value: "view", label: "看法" }];
/** 变更: each choice is the API actions it stands for (the API takes several joined by commas). */
export const MEMORY_CHANGES = [
  { value: "recorded", label: "记下", actions: ["added", "recorded"] },
  { value: "guessed", label: "推测", actions: ["noticed", "proposed"] },
  { value: "confirmed", label: "确认", actions: ["confirmed", "settled"] },
  { value: "edited", label: "修改", actions: ["edited", "moved"] },
  { value: "archived", label: "归档", actions: ["archived", "superseded", "dropped"] },
  { value: "restored", label: "恢复", actions: ["restored"] },
  { value: "deleted", label: "删除", actions: ["deleted", "rejected"] },
];
export const MEMORY_BYS = [
  { value: "chat", label: "对话里" }, { value: "page", label: "记忆页" }, { value: "review", label: "每月整理" }, { value: "settle", label: "季度沉淀" },
  { value: "template", label: "角色模板" }, { value: "extract", label: "旧流程提取" },
];
/** The fixed line under the table. */
export const MEMORY_NOTE = "标「补记」的是这一栏上线前的变更，按记忆里已有的时间推出来的；那之前的修改和删除没有留下记录。";
export const MEMORY_GONE = "（已删除，内容不保留）";

const MEMORY_ACTION_LABELS = {
  profile: { added: "记下", noticed: "推测", proposed: "推测", confirmed: "确认", edited: "修改", moved: "改范围", archived: "归档", restored: "恢复",
    settled: "转为长期", rejected: "否掉推测", deleted: "删除" },
  view: { recorded: "记下", superseded: "被取代", dropped: "撤回", archived: "归档", restored: "恢复", deleted: "删除" },
};
const MEMORY_BY_LABELS = { ...Object.fromEntries(MEMORY_BYS.map((by) => [by.value, by.label])), unknown: "不明" };
// The reasons the code gives; anything else (the quarterly settle's own sentence) is shown as written.
const MEMORY_REASONS = { replaced: "同一主题有了新的一条", cap: "超过 30 条上限", limit: "待确认的推测超过 20 条", stale: "60 天没有回应", restated: "你自己又说了一遍",
  bot_deleted: "所属的 bot 被删除" };

/** The query string of the memory-changes list: only what is set; 变更 becomes the actions it stands for; the search text is cut to 100 characters. */
export function memoryQuery(filters) {
  const f = { ...MEMORY_FILTER_DEFAULTS, ...filters };
  const change = MEMORY_CHANGES.find((choice) => choice.value === f.change);
  return paramsOf([["target", MEMORY_TARGETS.some((choice) => choice.value === f.target) ? f.target : ""], ["action", change ? change.actions.join(",") : ""],
    ["by", MEMORY_BYS.some((choice) => choice.value === f.by) ? f.by : ""], ["q", text(f.q).slice(0, SEARCH_MAX)], ["before", f.before]]);
}

function layerName(layer, w) {
  if (!isObject(layer)) return DASH;
  return layer.id ? text(layer.name) || w.t("已删除的 bot") : w.t("全局");
}

/**
 * One line of the memory-changes table.  `what` is the object (记忆, a bot's memory, or 看法 · the company); `content` the words (an edit shows old → new; a deleted
 * or rejected item, and an earlier change of one, keeps none); `basis` the pieces it rests on (his quote, how many examples, the reason, a layer move); `link` opens
 * the conversation it came from; `reconstructed` is 「补记」 for a change rebuilt from the timestamps the rows already had.
 */
export function memoryRow(item, timeZone, w = ZH_WORDS) {
  const view = item?.target === "view";
  const action = text(item?.action);
  const symbol = text(item?.symbol), company = text(item?.company), bot = text(item?.bot);
  const named = company && company !== symbol ? `${company}${w.parens(symbol)}` : symbol || company;
  const owner = bot || (item?.bot_deleted === true ? w.t("已删除的 bot") : "");
  const what = view ? (named ? `${w.t("看法")} · ${named}` : w.t("看法")) : owner ? `${w.t("记忆")} · ${owner}` : w.t("记忆");
  const words = text(item?.text), before = text(item?.before);
  const gone = action === "deleted" || action === "rejected" || !words;
  const basis = [];
  const quote = text(item?.quote);
  if (quote) basis.push(`「${quote}」`);
  const examples = list(item?.examples).filter(isObject).length;
  if (examples) basis.push(`${w.t("例句")}${w.colon}${examples}`);
  const reason = text(item?.reason);
  if (reason) basis.push(`${w.t("原因")}${w.colon}${MEMORY_REASONS[reason] ? w.t(MEMORY_REASONS[reason]) : reason}`);
  if (action === "moved") basis.push(`${w.t("范围")}${w.colon}${layerName(item?.from_bot, w)} → ${layerName(item?.to_bot, w)}`);
  const conversation = text(item?.conversation_id);
  const label = MEMORY_ACTION_LABELS[view ? "view" : "profile"][action];
  return {
    id: text(item?.id),
    time: formatTime(item?.at, timeZone),
    what,
    action: label ? w.t(label) : action || DASH,
    content: gone ? w.t(MEMORY_GONE) : action === "edited" && before ? `${before} → ${words}` : words,
    gone,
    by: MEMORY_BY_LABELS[item?.by] ? w.t(MEMORY_BY_LABELS[item.by]) : text(item?.by) || DASH,
    basis,
    link: conversation ? { label: w.t("查看原对话"), to: paths.chatConversation(conversation) } : null,
    reconstructed: item?.reconstructed === true ? w.t("补记") : "",
  };
}

// ---- 质量 (5d-3b) ------------------------------------------------------------------------------------------------------

export const EARLY_RUN = "（早期记录，没有题库说明）";

/** One week of his 「好／不好」: the week as 「11-23 那周」, the two counts. */
export function qualityWeekRow(item, w = ZH_WORDS) {
  const start = text(item?.week_start);
  const [, month, day] = start.split("-");
  return { id: start, week: month && day ? w.t("{date} 那周").replace("{date}", `${month}-${day}`) : DASH, good: String(Number(item?.good) || 0), bad: String(Number(item?.bad) || 0) };
}

const TIER_ORDER = ["low", "mid", "high", "max"];

/** One day of the tier distribution (section 8 item 4): his turns, how many ended at each tier and went up, each with its share; where they began. */
export function tierDayRow(item, w = ZH_WORDS) {
  const day = text(item?.day);
  const [, month, date] = day.split("-");
  const turns = Number(item?.turns) || 0;
  const share = (n) => (turns ? `${n}（${Math.round((n / turns) * 100)}%）` : DASH);
  const end = isObject(item?.end) ? item.end : {}, start = isObject(item?.start) ? item.start : {};
  const began = TIER_ORDER.filter(tier => Number(start[tier]) > 0).map(tier => `${tier} ${Number(start[tier])}`);
  return { id: day, day: month && date ? `${month}-${date}` : DASH, turns: String(turns),
    low: share(Number(end.low) || 0), mid: share(Number(end.mid) || 0), high: share(Number(end.high) || 0), max: share(Number(end.max) || 0),
    escalated: share(Number(item?.escalated) || 0), start: began.length ? began.join(w.list) : DASH };
}

/** One answer he marked 不好: when, which bot, the question, his reason (and that he said it in a conversation). */
export function badAnswerRow(item, timeZone, w = ZH_WORDS) {
  const reason = text(item?.reason);
  return {
    id: text(item?.message_id),
    time: formatTime(item?.at, timeZone),
    bot: text(item?.bot) || DASH,
    question: text(item?.question) || w.t("（没有问题文字）"),
    reason: reason || w.t("（没写原因）"),
    said: item?.channel === "chat" ? w.t("在对话里说的") : "",
  };
}

/** One ruler run: when, its name (and note, or that it is an early one), how many turns, the pass rate, the median and P90 times, the cases that failed. */
export function rulerRunRow(item, timeZone, w = ZH_WORDS) {
  const rate = Number(item?.pass_rate);
  const failed = list(item?.failed).filter(isObject).map((row) => text(row.case_id)).filter(Boolean);
  return {
    id: text(item?.name),
    time: formatTime(item?.at, timeZone),
    name: text(item?.name) || DASH,
    note: text(item?.note) || (item?.meta === false ? w.t(EARLY_RUN) : ""),
    turns: Number.isFinite(Number(item?.turns)) && item?.turns !== null ? String(item.turns) : DASH,
    pass_rate: Number.isFinite(rate) && item?.pass_rate !== null ? `${(rate * 100).toFixed(1)}%` : DASH,
    p50: formatMs(item?.total_ms_p50),
    p90: formatMs(item?.total_ms_p90),
    failed: failed.length ? failed.join(", ") : w.t("全过"),
    all_passed: failed.length === 0,
  };
}

/** The weekly self-check's categories, in the order the report lists them (5d-3c). */
export const QUALITY_CATEGORIES = ["缺数据", "工具没用对", "想得太浅", "记错偏好", "说得不清楚", "其他", "没归类"];

/** One weekly self-check as the 质量 tab shows it: the period, the counts, each category with how many, what to fix first, the answers sorted. */
export function weeklyReportView(report, timeZone, w = ZH_WORDS) {
  const counts = isObject(report?.categories) ? report.categories : {};
  const order = [...QUALITY_CATEGORIES, ...Object.keys(counts).filter((name) => !QUALITY_CATEGORIES.includes(name))];
  const empty = report?.status === "empty";
  return {
    id: text(report?.id),
    period: `${formatTime(report?.period_start, timeZone)} – ${formatTime(report?.period_end, timeZone)}`,
    counts: `${w.t("好")} ${Number(report?.good) || 0} · ${w.t("不好")} ${Number(report?.bad) || 0}`,
    empty,
    note: empty ? w.t("这一周没有被点「不好」的回答，没有调用模型。") : "",
    categories: order.filter((name) => Number(counts[name]) > 0).map((name) => ({ name: w.t(name), count: String(Number(counts[name])) })),
    next: text(report?.next),
    items: list(report?.items).filter(isObject).map((item) => ({
      id: text(item.message_id), category: w.t(text(item.category) || "没归类"), question: text(item.question) || w.t("（没有问题文字）"),
      reason: text(item.reason), why: text(item.why),
    })),
    model: text(report?.model),
  };
}
