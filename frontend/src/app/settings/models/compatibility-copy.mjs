// 兼容性测试 of the model dialog: the Chinese sentences of its stages and what the server's stage codes mean (pure, so node tests read them).
// The server sends stage ids, statuses and short codes only; every sentence is chosen here, through the phrase catalog (COMPATIBILITY_PHRASES lists them all).
import { effortLabel } from "../../../model-effort.mjs";

export const STAGE_ORDER = ["connection", "reasoning", "tool_call", "round_trip", "streaming", "image"];
export const STAGE_LABELS = { connection: "基本连接", reasoning: "推理档位", tool_call: "工具调用", round_trip: "工具结果回传", streaming: "流式输出", image: "图片输入" };
export const STATUS_LABELS = { ok: "通过", failed: "失败", skipped: "未运行", unsupported: "不支持", buffered: "整段返回" };

export const TITLE = "兼容性测试";
export const BASIC_NOTE = "「测试并保存」只检查连接。";
export const COST_NOTE = "本次测试会发起 3 至 5 次计费请求，使用模拟数据，不会保存设置或执行工具。";
export const TIER_LABEL = "推理档位（可选）";
export const TIER_NONE = "不测试推理档位";
export const IMAGE_LABEL = "同时测试图片输入";
export const RUN_LABEL = "开始兼容性测试";
export const RUNNING_LABEL = "正在测试…";
export const CANCEL_LABEL = "取消兼容性测试";
export const RUNNING_NOTE = "正在测试，可能需要一两分钟…";
export const FAILED_FALLBACK = "兼容性测试没有完成，请重试。";
export const SUMMARY_OK = "基本连接、工具调用和工具结果回传都通过。";
export const SUMMARY_FAILED = "有项目没有通过，下面是每一项的结果。";
export const NEEDS_KEY = "请填写 API key 或环境变量名。";
export const NEEDS_MODEL = "请填写 Model ID。";

const SKIPPED = "前面的项目没有通过，这一项没有运行。";
const TIER_TESTED = "已测试档位：{tier}，实际发送：{sent}";
const TIER_UNSUPPORTED = "这个模型或服务商没有可发送的推理档位，没有测试。";
const STREAMED = "文字是边写边收到的（{pieces} 段）。";
const UNKNOWN_CODE = "出了问题（{code}）。";

/** What each short code of the server means.  An unknown code is shown as itself, never hidden. */
export const CODE_TEXT = {
  provider_invalid_key: "服务商不接受这个 key。",
  provider_model_access_denied: "这个 key 无权使用该模型。",
  provider_model_unavailable_or_invalid_request: "服务商不认这个 Model ID，或拒绝了这次请求。",
  provider_rate_or_quota_error: "服务商限流或额度不足。",
  provider_insufficient_balance: "服务商账户余额不足。",
  custom_endpoint_not_supported: "兼容性测试不支持这个自定义接口地址。",
  provider_timeout: "等待服务商超时。",
  stage_timeout: "这一项等待超时。",
  time_budget_exhausted: "总时间用完了，这一项没有运行。",
  provider_network_error: "连不上服务商。",
  provider_redirect_rejected: "接口地址发生了跳转，已拒绝。",
  provider_empty_or_invalid_answer: "服务商返回了空回答。",
  provider_incompatible_response: "服务商的返回格式和预期不一致。",
  provider_incomplete_stream: "服务商的返回中途断了。",
  provider_incomplete_response: "服务商的返回不完整。",
  provider_protocol_incompatible: "服务商不接受带推理或工具记录的请求格式。",
  provider_response_too_large: "服务商的返回过大。",
  provider_error: "服务商返回了错误。",
  tools_not_accepted: "服务商拒绝了带工具定义的请求，这个模型可能不支持工具调用。",
  tool_call_not_made: "模型没有调用工具，直接用文字回答了。",
  tool_call_wrong_tool: "模型没有调用要求的 calculate，调用了别的工具。",
  tool_arguments_invalid: "模型的工具调用参数不是有效的 JSON。",
  tool_call_too_many: "模型一次请求了过多的工具。",
  tool_call_batch_too_large: "模型一次请求了过多的工具。",
  tool_result_not_accepted: "服务商拒绝了带工具结果的请求。",
  further_tool_request: "拿到结果后模型又请求了工具，没有直接回答。",
  answer_empty: "拿到工具结果后模型没有给出文字回答。",
  code_not_echoed: "模型回答了，但没有写出工具结果里的校验码。",
  reasoning_tier_not_accepted: "服务商拒绝了这个推理档位。",
  image_not_accepted: "服务商拒绝了带图片的请求。",
  image_not_recognised: "模型回答了，但没有认出图片的颜色。",
  no_image_input: "模型目录显示这个模型不能看图，没有发送图片。",
  no_text: "没有收到文字。",
  text_received_not_incremental: "文字收到了，但是整段一次返回的，不是边写边出。",
};

export const COMPATIBILITY_PHRASES = [...new Set([
  ...Object.values(STAGE_LABELS), ...Object.values(STATUS_LABELS), ...Object.values(CODE_TEXT),
  TITLE, BASIC_NOTE, COST_NOTE, TIER_LABEL, TIER_NONE, IMAGE_LABEL, RUN_LABEL, RUNNING_LABEL, CANCEL_LABEL, RUNNING_NOTE, FAILED_FALLBACK,
  SUMMARY_OK, SUMMARY_FAILED, SKIPPED, TIER_TESTED, TIER_UNSUPPORTED, STREAMED, UNKNOWN_CODE])];

/** Replaces each {name} of an already translated sentence. */
export function fill(text, vars = {}) {
  return String(text).replace(/\{(\w+)\}/g, (whole, name) => (name in vars ? String(vars[name]) : whole));
}

function codeDetail(code) {
  if (!code) return null;
  return code in CODE_TEXT ? { text: CODE_TEXT[code], vars: {} } : { text: UNKNOWN_CODE, vars: { code: String(code).slice(0, 64) } };
}

/**
 * One stage of the server's answer as the dialog shows it: the label and status (phrases to translate), and an optional detail
 * sentence with its values.  `translate` names the values that are themselves phrases (a tier's label).
 * A stage that passed says only what was really measured; a buffered stream is never shown as a pass.
 */
export function stageView(stage) {
  const { id, status } = stage;
  let detail = null;
  if (status === "skipped") detail = { text: SKIPPED, vars: {} };
  else if (id === "reasoning" && status === "unsupported") detail = { text: TIER_UNSUPPORTED, vars: {} };
  else if (id === "reasoning" && stage.tier) {
    const base = { text: TIER_TESTED, vars: { tier: effortLabel(stage.tier), sent: stage.sent ?? "" }, translate: ["tier"] };
    detail = status === "ok" ? base : (codeDetail(stage.code) ?? base);
  } else if (id === "streaming" && status === "ok") detail = { text: STREAMED, vars: { pieces: stage.pieces ?? 0 } };
  else if (status !== "ok") detail = codeDetail(stage.code);
  return { id, label: STAGE_LABELS[id] ?? id, status, statusLabel: STATUS_LABELS[status] ?? status, detail, ms: stage.ms ?? null };
}

/** The stages in display order (the server's order, with any it does not know last). */
export function stageViews(result) {
  const known = (id) => { const at = STAGE_ORDER.indexOf(id); return at < 0 ? STAGE_ORDER.length : at; };
  return [...(result?.stages ?? [])].sort((a, b) => known(a.id) - known(b.id)).map(stageView);
}

/** The line above the stages. */
export function summaryOf(result) {
  return result?.ok ? SUMMARY_OK : SUMMARY_FAILED;
}

/** The request of the test: the entry's own probe (key, env var or stored key), the tier when one is chosen, the picture when asked. */
export function compatibilityBody(probe, tier, image) {
  if (!probe) return null;
  return { ...probe, ...(tier ? { reasoning_effort: tier } : {}), ...(image ? { image: true } : {}) };
}

/** Why the test cannot be started yet, as a phrase, or "" when it can. */
export function startProblem(probe, model) {
  if (!String(model ?? "").trim()) return NEEDS_MODEL;
  return probe ? "" : NEEDS_KEY;
}
