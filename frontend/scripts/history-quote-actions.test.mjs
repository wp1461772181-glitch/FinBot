import assert from "node:assert/strict";
import test from "node:test";
import { answerQuote, hitSnippetQuote, memorySnippetQuote, quoteStillWanted, snippetQuote } from "../src/history-quote.mjs";
import { MAX_QUOTE_CHARS, cleanQuote, createReplyDrafts } from "../src/reply-drafts.mjs";

const hit = (over = {}) => ({ conversationId: "c1", turnId: "t1", botId: "b1", messageId: "m1", role: "assistant", createdAt: "2026-03-04T01:00:00Z", title: "茅台", snippet: "毛利率稳定，……尾部关键词：渠道库存", ...over });

test("a hit's snippet is quoted whole, with its origin and the right speaker", () => {
  const tail = `${"前文".repeat(300)}远处的关键词`;
  const quote = hitSnippetQuote(hit({ snippet: tail }));
  assert.deepEqual(quote, { role: "assistant", kind: "selection", text: tail, turn_id: "t1", conversation_id: "c1" });
  assert.ok(quote.text.endsWith("远处的关键词"));
  assert.equal(hitSnippetQuote(hit({ role: "user" })).role, "user");
  assert.equal(hitSnippetQuote(hit({ role: "file" })).role, "user");
});

test("a hit without text or origin gives no quote", () => {
  assert.equal(hitSnippetQuote(hit({ snippet: "  \n" })), null);
  assert.equal(hitSnippetQuote(hit({ turnId: "" })), null);
  assert.equal(hitSnippetQuote(hit({ conversationId: "" })), null);
  assert.equal(hitSnippetQuote(null), null);
});

test("a memory excerpt is quoted only when the source says who spoke", () => {
  const item = { conversation_id: "c9", turn_id: "t9", role: "user", snippet: "先观望" };
  assert.deepEqual(memorySnippetQuote(item), { role: "user", kind: "selection", text: "先观望", turn_id: "t9", conversation_id: "c9" });
  assert.equal(memorySnippetQuote({ ...item, role: "" }), null);
  assert.equal(memorySnippetQuote({ ...item, snippet: "" }), null);
});

test("snippetQuote refuses an unknown speaker", () => {
  assert.equal(snippetQuote({ role: "tool", text: "x", turnId: "t", conversationId: "c" }), null);
});

test("the whole answer is a message quote, untouched", () => {
  const answer = "  第一段\n\n第二段  ";
  const built = answerQuote({ answer, turnId: "t1", conversationId: "c1" });
  assert.deepEqual(built, { ok: true, quote: { role: "assistant", kind: "message", text: answer, turn_id: "t1", conversation_id: "c1" } });
});

test("an answer over the basket's limit is refused, never cut; exactly the limit fits", () => {
  assert.deepEqual(answerQuote({ answer: "字".repeat(MAX_QUOTE_CHARS + 1), turnId: "t", conversationId: "c" }), { ok: false, reason: "long" });
  assert.equal(answerQuote({ answer: "字".repeat(MAX_QUOTE_CHARS), turnId: "t", conversationId: "c" }).ok, true);
  // Counted in code points, as the basket counts: 40000 astral characters are 80000 UTF-16 units but fit.
  assert.equal(answerQuote({ answer: "😀".repeat(MAX_QUOTE_CHARS), turnId: "t", conversationId: "c" }).ok, true);
});

test("an empty answer or a missing origin is refused with its reason", () => {
  assert.deepEqual(answerQuote({ answer: " ", turnId: "t", conversationId: "c" }), { ok: false, reason: "empty" });
  assert.deepEqual(answerQuote({ answer: "x", turnId: "", conversationId: "c" }), { ok: false, reason: "origin" });
  assert.deepEqual(answerQuote({ answer: "x", turnId: "t", conversationId: null }), { ok: false, reason: "origin" });
});

test("both quote kinds are accepted by the basket, and a snippet and its whole answer are two quotes", () => {
  const drafts = createReplyDrafts({ owner: () => "u1" });
  const snippet = hitSnippetQuote(hit()), whole = answerQuote({ answer: "完整回答", turnId: "t1", conversationId: "c1" }).quote;
  assert.deepEqual(cleanQuote(snippet), snippet);
  assert.deepEqual(cleanQuote(whole), whole);
  assert.equal(drafts.add("b1", snippet), "added");
  assert.equal(drafts.add("b1", whole), "added");
  assert.equal(drafts.add("b1", whole), "duplicate");
  assert.equal(drafts.quotes("b1").length, 2);
});

test("a late reply is dropped when the login, line, conversation or request changed", () => {
  const asked = { line: "b1", conversationId: "c1", token: 3, owner: "u1" };
  assert.equal(quoteStillWanted(asked, { line: "b1", conversationId: "c1", token: 3, owner: "u1" }), true);
  assert.equal(quoteStillWanted(asked, { line: "b1", conversationId: "c1", token: 3, owner: "u2" }), false);
  assert.equal(quoteStillWanted(asked, { line: "b1", conversationId: "c1", token: 3, owner: "" }), false);
  assert.equal(quoteStillWanted(asked, { line: "b2", conversationId: "c1", token: 3, owner: "u1" }), false);
  assert.equal(quoteStillWanted(asked, { line: "b1", conversationId: "c1", token: 4, owner: "u1" }), false);
  // Callers that do not pass an owner behave as before.
  assert.equal(quoteStillWanted({ line: "b1", conversationId: "c1", token: 1 }, { line: "b1", conversationId: "c1", token: 1 }), true);
});
