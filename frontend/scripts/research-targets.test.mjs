import assert from "node:assert/strict";
import test from "node:test";
import { MAX_TARGETS, collectTargets, parseTickers, pinTargets, scanText, structuredSymbols, suggestTargets, turnEvidence, unsavedSymbols } from "../src/research-draft.mjs";

const symbols = list => list.map(item => item.symbol);
const selected = list => list.filter(item => item.selected).map(item => item.symbol);

test("an answer that only discusses NVDA selects NVDA, not the page's AAPL", () => {
  const list = suggestTargets({ question: "这家公司的数据中心业务怎么样？", answer: "NVDA 的数据中心收入同比增长，NVDA 的毛利率保持高位。EPS 和 USD 数字见财报。", ambient: ["AAPL"] });
  assert.deepEqual(selected(list), ["NVDA"]);
  assert.deepEqual(symbols(list), ["NVDA", "AAPL"]);
  assert.deepEqual(list[1], { symbol: "AAPL", selected: false, reasons: ["workspace"] });
});

test("capitals that are not companies are never suggested", () => {
  const list = suggestTargets({ question: "FY2025 EPS 是多少 (USD)?", answer: "EPS 为 3.2 USD，FY 同比增长，CEO 说 GDP 回升 (YOY)。(A) 方案 (B) 方案" });
  assert.deepEqual(list, []);
});

test("a marked code is strong evidence, a loose mention of a known code once is only a suggestion", () => {
  assert.deepEqual(selected(suggestTargets({ answer: "看好 $MSFT 的云业务。" })), ["MSFT"]);
  assert.deepEqual(selected(suggestTargets({ answer: "微软（MSFT）的云业务。" })), ["MSFT"]);
  assert.deepEqual(selected(suggestTargets({ answer: "NASDAQ: AMD 发布了新品。" })), ["AMD"]);
  const weak = suggestTargets({ answer: "对比时提到一次 TSLA。" });
  assert.deepEqual(symbols(weak), ["TSLA"]);
  assert.deepEqual(selected(weak), []);
});

test("company names map to codes; naming it in both question and answer selects it", () => {
  const list = suggestTargets({ question: "英伟达最近的财报怎么样？", answer: "英伟达公布了季度业绩。" });
  assert.deepEqual(list, [{ symbol: "NVDA", selected: true, reasons: ["question", "answer"] }]);
  assert.deepEqual(selected(suggestTargets({ question: "苹果公司怎么样？", answer: "苹果公司的业务如下。" })), ["AAPL"]);
  assert.deepEqual(selected(suggestTargets({ question: "苹果公司怎么样？", answer: "没有提到公司。" })), []);
});

test("the question ranks above the answer and above the workspace; at most three are selected", () => {
  const list = suggestTargets({ question: "比较 $AMD 和 $INTC", answer: "NVDA 是第三家。 $AAPL $MSFT $META 也有提到。", ambient: ["TSLA"] });
  assert.deepEqual(symbols(list).slice(0, 2), ["AMD", "INTC"]);
  assert.equal(selected(list).length, 3);
  assert.equal(list.find(item => item.symbol === "TSLA").selected, false);
});

test("structured symbols from tool calls and sources are strong evidence", () => {
  const message = {
    role: "assistant", content: "已查到。",
    tool_trace: [{ name: "get_quote", arguments: { symbol: "pdd" }, status: "ok" }, { name: "x", arguments: JSON.stringify({ tickers: ["BABA", "bad ticker"] }), status: "ok" }, { name: "y", arguments: "not json", status: "ok" }],
    citations: [{ title: "Quarterly report (JD)", section: "", source_type: "filing", truncated: false }],
  };
  assert.deepEqual(structuredSymbols(message).sort(), ["BABA", "JD", "PDD"]);
  const list = suggestTargets({ answer: message.content, structured: structuredSymbols(message), ambient: ["AAPL"] });
  assert.deepEqual(selected(list).sort(), ["BABA", "JD", "PDD"]);
  assert.equal(list.at(-1).symbol, "AAPL");
});

test("with no clear evidence nothing is selected and the list can be empty", () => {
  assert.deepEqual(suggestTargets({ question: "怎么看？", answer: "要看具体情况。" }), []);
  assert.deepEqual(suggestTargets(), []);
  assert.deepEqual(suggestTargets({ ambient: ["aapl"] }), [{ symbol: "AAPL", selected: false, reasons: ["workspace"] }]);
});

test("scanText reads marked and known codes only, with word edges", () => {
  const { marked, loose } = scanText("NVDA、AMD 和 XNVDAX；$ZZZ；(ABC)；NASDAQ:QQQ", new Set(["NVDA", "AMD"]));
  assert.deepEqual([...marked.keys()].sort(), ["ABC", "QQQ", "ZZZ"]);
  assert.deepEqual([...loose.keys()].sort(), ["AMD", "NVDA"]);
});

test("the question is the nearest user message of the same turn, else the nearest before; quotes of older turns are not read", () => {
  const old = { role: "user", content: "旧问题 AAPL", turn_id: "t1", reply_quotes: [{ role: "assistant", kind: "message", text: "TSLA" }] };
  const oldAnswer = { role: "assistant", content: "旧回答 AAPL", turn_id: "t1" };
  const ask = { role: "user", content: "NVDA 怎么样", turn_id: "t2" };
  const answer = { role: "assistant", content: "NVDA 很好", turn_id: "t2" };
  assert.deepEqual(turnEvidence([old, oldAnswer, ask, answer], answer), { question: "NVDA 怎么样", answer: "NVDA 很好", structured: [] });
  const noId = { role: "user", content: "无编号问题" };
  assert.equal(turnEvidence([old, oldAnswer, noId, { ...answer }], answer).question, "无编号问题");
  assert.equal(turnEvidence([], answer).question, "");
  assert.equal(turnEvidence(null, { role: "assistant", content: "x" }).answer, "x");
});

test("typed codes: any case, commas or spaces, no repeats, the rest reported", () => {
  assert.deepEqual(parseTickers("aapl, nvda；AAPL  brk-b 、 12345 bad!"), { symbols: ["AAPL", "NVDA", "BRK-B"], invalid: ["12345", "bad!"] });
  assert.deepEqual(parseTickers(""), { symbols: [], invalid: [] });
});

test("targets: chosen chips first, then typed codes, each once, capped", () => {
  assert.deepEqual(collectTargets(["NVDA", "AMD"], "amd msft"), { symbols: ["NVDA", "AMD", "MSFT"], invalid: [], tooMany: false });
  assert.deepEqual(collectTargets([], "AAPL"), { symbols: ["AAPL"], invalid: [], tooMany: false });
  const many = Array.from({ length: MAX_TARGETS + 1 }, (_, i) => `A${String.fromCharCode(65 + i)}`).join(" ");
  assert.equal(collectTargets([], many).tooMany, true);
  assert.equal(collectTargets([], "oops1").invalid[0], "oops1");
});

test("one pin request per distinct code; none when the answer is not saved on the server yet", () => {
  const targets = pinTargets({ symbols: ["NVDA", "AMD", "NVDA"], conversationId: "c1", turnId: "t1" });
  assert.deepEqual(targets, [
    { symbol: "NVDA", body: { conversation_id: "c1", turn_id: "t1" } },
    { symbol: "AMD", body: { conversation_id: "c1", turn_id: "t1" } },
  ]);
  assert.deepEqual(pinTargets({ symbols: ["NVDA"], conversationId: "", turnId: "t1" }), []);
  assert.deepEqual(pinTargets({ symbols: ["NVDA", "no way"], conversationId: "c1", turnId: "t1" }), []);
});

test("a retry covers only what is not saved: failed ones and new ones, never the saved", () => {
  const results = { NVDA: { ok: true }, AMD: { ok: false, message: "保存没有成功，请重试。" } };
  assert.deepEqual(unsavedSymbols(["NVDA", "AMD", "MSFT"], results), ["AMD", "MSFT"]);
  assert.deepEqual(unsavedSymbols(["NVDA"], results), []);
  assert.deepEqual(unsavedSymbols(["NVDA"], undefined), ["NVDA"]);
});
