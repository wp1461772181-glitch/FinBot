// 换模型继续: pure rules for continuing one failed turn on another catalog model (no markup, no imports).

/** The failed answer that 换模型继续 can act on: the thread's last message, failed, with the turn id the server gave it.  Null before that id existed. */
export function failedTurnId(messages) {
  const tail = Array.isArray(messages) ? messages[messages.length - 1] : null;
  return tail?.role === "assistant" && tail.status === "failed" && typeof tail.turn_id === "string" && tail.turn_id ? tail.turn_id : null;
}

/**
 * What goes out for a recovery: the question and files of the failed turn itself, read from the thread (so it is right after a reload, whatever
 * was sent last).  The user line is the one of the same turn, else the nearest one before the failed answer.  Null when it cannot be told.
 */
export function recoveryPlan(messages, turnId) {
  const list = Array.isArray(messages) ? messages : [];
  if (!turnId || failedTurnId(list) !== turnId) return null;
  let user = list.findIndex((m) => m.role === "user" && m.turn_id === turnId);
  if (user < 0) for (let i = list.length - 2; i >= 0; i -= 1) if (list[i].role === "user") { user = i; break; }
  const question = user >= 0 ? list[user] : null;
  if (!question || typeof question.content !== "string" || !question.content) return null;
  const files = (Array.isArray(question.attachments) ? question.attachments : []).filter((file) => file && typeof file.id === "string" && file.id);
  return { turnId, content: question.content, files };
}

/** The request fields a recovery adds to the ordinary chat request; nothing at all when either is missing. */
export function resumeFields(resume) {
  return resume?.turn_id && resume?.model ? { resume_turn_id: resume.turn_id, resume_model: resume.model } : {};
}

/** The catalog models to offer: only the ones with a key on the server, in catalog order.  Nothing here changes the bot's or the default model. */
export function recoveryModels(catalog) {
  const models = Array.isArray(catalog?.models) ? catalog.models : [];
  return models.filter((m) => m && typeof m.name === "string" && m.name && m.key_status === "configured")
    .map((m) => ({ name: m.name, label: m.display_name || m.name }));
}

const KINDS = {
  quota: ["provider_insufficient_balance", "provider_rate_or_quota_error", "chat_capacity_reached"],
  parameter: ["provider_model_unavailable_or_invalid_request", "provider_incompatible_response", "provider_response_too_large", "provider_empty_or_invalid_answer"],
  network: ["provider_network_error", "provider_timeout", "provider_redirect_rejected", "provider_incomplete_stream", "stream_idle"],
  model: ["provider_model_access_denied", "provider_invalid_key", "provider_error", "model_key_missing", "model_not_found", "model_not_configured"],
};
const HINTS = {
  quota: "额度不足或请求被限流。换一个模型可以接着答这一轮。",
  parameter: "这个模型不接受这次请求的参数或回答格式。换一个模型可以接着答这一轮。",
  network: "网络连接中断。可以直接重试，也可以换一个模型继续。",
  model: "这个模型现在用不了。换一个模型可以接着答这一轮。",
};
const KIND_OF = new Map(Object.entries(KINDS).flatMap(([kind, codes]) => codes.map((code) => [code, kind])));

/** Which kind of trouble a failure was (quota, parameter, network, model), or null when it is none of them.  `network` is the browser's own fetch failure. */
export function failureKind(code, network = false) {
  const known = KIND_OF.get(String(code ?? "").replaceAll('"', ""));
  return known ?? (network ? "network" : null);
}

/** A short safe reason for the recovery bar.  `detail` is the error code, and only when it is on the allowlist; never the server's free text. */
export function recoveryHint(code, network = false) {
  const clean = String(code ?? "").replaceAll('"', ""), kind = failureKind(clean, network);
  return { text: HINTS[kind] ?? "这一轮没有答完。可以换一个模型继续，或重试。", detail: KIND_OF.has(clean) ? clean : null };
}

/** Said in place of 换模型继续 when the failure came before the server gave the turn an id: nothing was saved to continue from. */
export const NO_TURN_TEXT = "这一轮在开始前就失败了，没有可以接着答的内容。可以重试，或把问题放回输入框改一改再发。";

/** Putting the question back into the box never replaces what the reader already wrote there. */
export function canEditQuestion(draft) { return !String(draft ?? "").trim(); }
