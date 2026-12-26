import { agentChatUrl } from "../agent-chat-url.mjs";
import { answerNowRequest, answerNowResult, type AnswerNowResult } from "../chat-turn-actions.mjs";
import { chatCredential, configuredApiBaseUrl } from "./base";

/** 用已有资料回答: ask the server to write the answer from what the turn has already read.  Never throws: a failed request is `unreachable`. */
export async function answerNowAgentTurn(conversationId: string, turnId: string): Promise<AnswerNowResult> {
  const base = agentChatUrl("stream", configuredApiBaseUrl).replace(/stream$/, "");
  const request = answerNowRequest(base, conversationId, turnId);
  const controller = new AbortController(), timer = window.setTimeout(() => controller.abort(), 8000);
  try {
    const response = await fetch(request.url, { method: "POST", signal: controller.signal, cache: "no-store",
      headers: { Accept: "application/json", "Content-Type": "application/json", "X-Chat-Session": chatCredential() }, body: request.body });
    const data = await response.json().catch(() => null);
    return answerNowResult(response.status, data);
  } catch { return { accepted: false, reason: "unreachable" }; }
  finally { window.clearTimeout(timer); }
}
