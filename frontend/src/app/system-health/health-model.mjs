// System health (owner): the words and the notice rule for GET /agent-chat/system-health.  The server sends area ids, states and short codes only;
// every sentence is chosen here.  HEALTH_PHRASES lists them all for the phrase catalog.

export const AREA_LABELS = {
  chat_model: "对话模型", release_figures: "财报数字提取", news_model: "新闻模型", market_data: "行情数据", news_feed: "新闻来源",
  telegram_delivery: "Telegram 消息发送", wechat_delivery: "微信消息发送",
};
export const STATE_LABELS = {
  failing: "持续失败", degraded: "最近失败", recovered: "已恢复", ok: "正常", stale: "数据偏旧", idle: "近期没有记录", unknown: "暂时读不到",
};
export const CODE_TEXT = {
  provider_insufficient_balance: "模型账户余额不足", provider_invalid_key: "密钥被拒绝", provider_model_access_denied: "没有该模型的使用权限",
  provider_workspace_required: "模型账户需要先选择工作区", provider_sdk_missing: "服务器缺少模型组件", ingestion_failed: "行情拉取失败",
  timeout: "请求超时", delivery_failed: "消息发送失败", error: "出错了，原因未记录",
};
const MODEL_AREAS = new Set(["chat_model", "release_figures", "news_model"]);
export const MODEL_ACTION = "请到模型设置检查密钥、余额和所选模型。";
export const OTHER_ACTION = "系统会自动重试；长时间不恢复，请检查服务器网络和数据来源。";
export const DELIVERY_ACTION = "这里只统计消息发送结果，不代表服务是否在线。请检查渠道绑定和机器人是否在运行。";
export const STALE_ACTION = "这里的数据比预期旧，来源可能没有更新。";
export const IDLE_ACTION = "最近 7 天没有记录，无法判断是否正常。";
export const WARNING_TITLE = "系统出现持续故障";
export const WARNING_VIEW = "查看";

// Capabilities (`health.capabilities`): what the owner can rely on.  "未启用" (off or not set up) and "尚无数据" (on, but nothing measured yet)
// are never shown as normal: a configured model is not a working model.
export const CAPABILITY_LABELS = {
  turn_vectors: "对话语义索引", memory_model: "记忆整理模型", view_checks: "观点依据自动核对", dossier_pins: "研究档案引用", summary_backlog: "长对话摘要",
};
export const CAPABILITY_STATE_LABELS = { ...STATE_LABELS, inactive: "未启用", unmeasured: "尚无数据" };
const CAP = {
  indexed: "已建立索引", pending: "待建立索引", measuredAgo: "统计时间（分钟前）", model: "当前模型", lastOk: "最近成功", lastFail: "最近失败", lastCheck: "最近核对",
  active: "生效的依据", holds: "成立", broken: "已被推翻", unknown: "无法判断", unchecked: "还没核对", due: "待核对", textSkipped: "未核对的文字类依据",
  pins: "固定的引用", lost: "已失效的引用", archived: "在已归档对话中（正常）", chats: "近期活跃对话", behind: "摘要明显落后",
  turnOff: "未开启。需要时请在服务器环境设置 FINBOT_TURN_VECTORS=1。",
  turnWait: "正在统计，稍后点刷新查看。", turnUnknown: "统计失败，系统会稍后重试。",
  turnBehind: "有较多对话还没建立索引。请在服务器上运行对话索引补全命令。",
  memoryNone: "没有可用的记忆整理模型。请到模型设置添加模型，并为「记忆」选择一个。",
  memoryUnmeasured: "已配置，但近期没有实际运行记录，还不能确认可用。记忆整理约每月运行一次，这里不会主动试用模型。",
  memoryFail: "记忆整理最近运行失败。请到模型设置检查密钥、余额和所选模型。",
  viewsIdle: "目前没有生效的依据，不需要核对。",
  viewsOff: "已有生效的依据，但自动核对已关闭。需要时请在服务器环境设置 FINBOT_THESIS_CHECK=1。",
  viewsUnmeasured: "还没有核对记录，可能是自依据建立后还没有新的财报。",
  viewsUnknown: "有依据无法判断，通常是缺少财报数据或模型没有响应。请检查模型设置，或把依据改写得更具体。",
  viewsStale: "有依据等待核对，但已超过 3 天没有新的核对结果。请检查模型设置和服务器日志。",
  textOff: "文字类依据的核对已关闭（FINBOT_THESIS_TEXT=0），数字类依据不受影响。",
  pinsIdle: "还没有固定到研究档案的对话。",
  pinsLost: "这些引用对应的对话或回答已不存在。请到对应公司的研究档案里取消固定。",
  summaryIdle: "近期没有活跃对话。",
  summaryBehind: "有长对话的摘要明显落后。下次在该对话里发言时系统会重试；长期不恢复，请检查模型设置。",
  summaryFail: "生成摘要最近失败。请到模型设置检查密钥、余额和所选模型。",
  notRead: "暂时读不到，刷新后重试。",
};
export const CAPABILITY_SECTION = "功能可用性";
export const CAPABILITY_PHRASES = [CAPABILITY_SECTION, ...Object.values(CAP)];
export const HEALTH_PHRASES = [...new Set([
  ...Object.values(AREA_LABELS), ...Object.values(STATE_LABELS), ...Object.values(CODE_TEXT),
  MODEL_ACTION, OTHER_ACTION, DELIVERY_ACTION, STALE_ACTION, IDLE_ACTION, WARNING_TITLE, WARNING_VIEW,
  ...Object.values(CAPABILITY_LABELS), ...Object.values(CAPABILITY_STATE_LABELS), ...CAPABILITY_PHRASES,
])];

export const usesModelSettings = (id) => MODEL_AREAS.has(id);
export const usesDelivery = (id) => id === "telegram_delivery" || id === "wechat_delivery";
export const failingAreas = (health) => (health?.areas ?? []).filter((area) => area.state === "failing");
export const codeText = (code) => (code && code in CODE_TEXT ? CODE_TEXT[code] : code ? CODE_TEXT.error : "");

/** What to do about an area, or "" when nothing is needed. */
export function actionFor(area) {
  if (area.state === "failing" || area.state === "degraded") {
    return usesModelSettings(area.id) ? MODEL_ACTION : usesDelivery(area.id) ? DELIVERY_ACTION : OTHER_ACTION;
  }
  if (area.state === "stale") return STALE_ACTION;
  if (area.state === "idle") return IDLE_ACTION;
  return "";
}

/**
 * Which failing areas deserve a warning now, and the record to keep (area id -> when it was warned, ms).  One warning per continuing fault:
 * a fault already warned about stays quiet across refreshes and reloads; it is warned about again only after a success was recorded since
 * (the server's `last_ok_at`), and the record of an area is dropped as soon as it is no longer failing.  An unreadable area keeps its record.
 */
export function reconcileNotices(stored, health, nowMs) {
  const next = { ...(stored && typeof stored === "object" ? stored : {}) };
  const notify = [];
  for (const area of health?.areas ?? []) {
    if (area.state === "unknown") continue;
    if (area.state !== "failing") { delete next[area.id]; continue; }
    const warnedAt = Number(next[area.id]);
    const okAfter = area.last_ok_at ? Date.parse(area.last_ok_at) : NaN;
    if (!Number.isFinite(warnedAt) || (Number.isFinite(okAfter) && okAfter > warnedAt)) { notify.push(area); next[area.id] = nowMs; }
  }
  return { notify, next };
}

const num = (value) => (Number.isFinite(Number(value)) ? Number(value) : 0);
const MODEL_CAPABILITIES = new Set(["memory_model", "summary_backlog", "view_checks"]);
const needsModels = (item) => MODEL_CAPABILITIES.has(item.id) && (["failing", "degraded", "stale"].includes(item.state) || item.id === "memory_model" && item.state === "inactive");

/**
 * How one capability item is shown: `{ id, label, state, stateText, lines, action, models }`.  `lines` are `{ label, value, time?, detail? }` (a fixed
 * phrase and the figure, name or ISO time that goes with it, plus a fixed failure text); `action` is one fixed sentence or ""; `models` asks for the
 * link to the model settings.  Only a measured state ever reads as normal; a missing figure is never shown as zero.
 */
export function capabilityView(item) {
  const state = item?.state in CAPABILITY_STATE_LABELS ? item.state : "unknown";
  const view = { id: item?.id ?? "", label: CAPABILITY_LABELS[item?.id] ?? item?.id ?? "", state, stateText: CAPABILITY_STATE_LABELS[state], lines: [], action: "", models: false };
  const line = (label, value, extra = {}) => view.lines.push({ label, value, ...extra });
  const failure = (iso, code) => line(CAP.lastFail, iso, { time: true, detail: codeText(code) });
  if (state === "unknown") { view.action = CAP.notRead; return view; }
  switch (item.id) {
    case "turn_vectors": {
      if (state === "inactive") view.action = CAP.turnOff;
      else if (state === "unmeasured") view.action = CAP.turnWait;
      else {
        line(CAP.indexed, `${num(item.current)} / ${num(item.turns)}`);
        if (num(item.pending)) line(CAP.pending, num(item.pending));
        if (item.age_seconds != null) line(CAP.measuredAgo, Math.floor(num(item.age_seconds) / 60));
        if (state === "stale") view.action = CAP.turnBehind;
      }
      break;
    }
    case "memory_model": {
      if (item.model) line(CAP.model, item.model);
      if (state === "inactive") view.action = CAP.memoryNone;
      else if (state === "unmeasured") view.action = CAP.memoryUnmeasured;
      else {
        if (item.last_ok_at) line(CAP.lastOk, item.last_ok_at, { time: true });
        if (item.last_failure_at) failure(item.last_failure_at, item.last_code);
        if (state === "failing" || state === "degraded") view.action = CAP.memoryFail;
      }
      break;
    }
    case "view_checks": {
      if (state === "idle") { view.action = CAP.viewsIdle; break; }
      line(CAP.active, num(item.active));
      if (state === "inactive") { view.action = CAP.viewsOff; break; }
      if (item.last_check_at) line(CAP.lastCheck, item.last_check_at, { time: true });
      if (state !== "unmeasured") {
        line(CAP.holds, num(item.holds)); line(CAP.broken, num(item.broken)); line(CAP.unknown, num(item.unknown)); line(CAP.unchecked, num(item.unchecked));
      }
      if (num(item.due)) line(CAP.due, num(item.due));
      const textOff = item.text_enabled === false && num(item.textual) > 0;
      if (textOff) line(CAP.textSkipped, num(item.textual));
      view.action = state === "unmeasured" ? CAP.viewsUnmeasured : state === "degraded" ? CAP.viewsUnknown : state === "stale" ? CAP.viewsStale : textOff ? CAP.textOff : "";
      break;
    }
    case "dossier_pins": {
      if (state === "idle") { view.action = CAP.pinsIdle; break; }
      line(CAP.pins, num(item.pins));
      if (num(item.archived)) line(CAP.archived, num(item.archived));
      if (num(item.orphan) + num(item.missing)) { line(CAP.lost, num(item.orphan) + num(item.missing)); view.action = CAP.pinsLost; }
      break;
    }
    case "summary_backlog": {
      if (state === "idle") { view.action = CAP.summaryIdle; break; }
      line(CAP.chats, num(item.chats));
      if (num(item.behind)) line(CAP.behind, num(item.behind));
      if (item.last_failure_at && num(item.failure_count)) failure(item.last_failure_at, item.last_code);
      if (state === "degraded") view.action = CAP.summaryFail;
      else if (state === "stale") view.action = CAP.summaryBehind;
      break;
    }
    default: break;
  }
  view.models = needsModels(item);
  return view;
}

export const capabilityViews = (health) => (health?.capabilities ?? []).map(capabilityView);
