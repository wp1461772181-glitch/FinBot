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
export const HEALTH_PHRASES = [...new Set([
  ...Object.values(AREA_LABELS), ...Object.values(STATE_LABELS), ...Object.values(CODE_TEXT),
  MODEL_ACTION, OTHER_ACTION, DELIVERY_ACTION, STALE_ACTION, IDLE_ACTION, WARNING_TITLE, WARNING_VIEW,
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
