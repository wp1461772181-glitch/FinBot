// The two actions beside a running answer: 用已有资料回答 (answer now) and 转到后台 (stop watching, the server goes on).  Pure functions only: no React, no DOM.
// Going to the background never cancels the turn: the page lets go of the stream and treats the turn like one whose connection dropped.
import { dropDetached, loadDetached } from "./chat-detached.mjs";

const QUESTION_MAX = 4000;
const REJECTED = [404, 409, 410, 422];

/** What the two buttons act on: the stream that is writing an answer, once the server has named its turn and conversation.  Null: show no buttons. */
export function turnControlTarget({ state, archive, handle, fallbackConversationId }) {
  if (state !== "sending" || archive || !handle || handle.dead || handle.answer === false) return null;
  const conversationId = handle.conversationId ?? fallbackConversationId ?? null, turnId = handle.turnId ?? null;
  if (!conversationId || !turnId) return null;
  return { conversationId, turnId, detachable: handle.detachable === true };
}

/** The request for 用已有资料回答. */
export function answerNowRequest(base, conversationId, turnId) {
  return { url: `${base}conversations/${encodeURIComponent(conversationId)}/answer-now`, body: JSON.stringify({ turn_id: turnId }) };
}

/** The reply as the page reads it: `accepted`, or why not: "rejected" (the server said no) or "unreachable" (no usable reply). */
export function answerNowResult(status, data) {
  if (status >= 200 && status < 300) {
    if (!data || typeof data !== "object" || typeof data.accepted !== "boolean") return { accepted: false, reason: "unreachable" };
    return data.accepted ? { accepted: true } : { accepted: false, reason: "rejected" };
  }
  return { accepted: false, reason: REJECTED.includes(status) ? "rejected" : "unreachable" };
}

/** The sentence under the buttons for what became of the request. */
export function answerNowNote(result) {
  if (result.accepted) return "已请求用已有资料回答。";
  return result.reason === "rejected" ? "这一轮现在不能改为直接回答。" : "没能连上服务器，稍后再试。";
}

/**
 * What 转到后台 does, or null when it cannot (the server did not say it keeps the turn when the page leaves).  `record` is the local note to write
 * (null when the one there already names this turn); `background` is the banner state.
 */
export function backgroundPlan({ target, messages, userKey, marker, now, mode }) {
  if (!target || !target.detachable || !target.conversationId || !target.turnId) return null;
  const same = marker && marker.turnId === target.turnId && marker.gone !== true;
  const asked = (messages ?? []).find(m => m.role === "user" && m.client_key === userKey)?.content;
  const record = same ? null : { turnId: target.turnId, question: String(asked ?? "").slice(0, QUESTION_MAX), at: now, ...(mode ? { mode } : {}) };
  return { conversationId: target.conversationId, record, background: { conversationId: target.conversationId, turnId: target.turnId, reason: "manual", at: same ? marker.at : now } };
}

/** Clear the local note only when it is this turn's and this user's.  A newer turn's note, or another user's, stays.  True when it was dropped. */
export function dropDetachedIfSame(storage, conversationId, turnId, mode) {
  const record = loadDetached(storage, conversationId);
  if (!record || !turnId || record.turnId !== turnId) return false;
  if (record.mode && mode && record.mode !== mode) return false;
  dropDetached(storage, conversationId);
  return true;
}

/** The lines (not the one on screen) that wait for a turn in the background, each with the conversation to read.  A line that moved on to another conversation is left out. */
export function backgroundTargets(entries, activeLine) {
  const targets = [];
  for (const [line, s] of entries ?? []) {
    const bg = s?.background;
    if (line === activeLine || !bg?.conversationId || s.conversationId !== bg.conversationId) continue;
    targets.push({ line, conversationId: bg.conversationId });
  }
  return targets;
}

/** One string for a set of targets: the watcher restarts only when it changes. */
export function targetsKey(targets) {
  return targets.map(x => `${x.line}\u0000${x.conversationId}`).join("\u0001");
}
