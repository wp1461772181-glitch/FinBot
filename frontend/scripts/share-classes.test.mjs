import assert from "node:assert/strict";
import test from "node:test";
import { collectTargets, suggestTargets } from "../src/research-draft.mjs";

const selected = list => list.filter(item => item.selected).map(item => item.symbol).sort();
const symbols = list => list.map(item => item.symbol);

test("an explicit GOOG is not joined by GOOGL from the company name", () => {
  const list = suggestTargets({ question: "谷歌 GOOG", answer: "谷歌（GOOG）", ambient: ["AAPL"] });
  assert.deepEqual(selected(list), ["GOOG"]);
});

test("an explicit GOOGL is not joined by GOOG, and both are selected when both are written", () => {
  assert.deepEqual(selected(suggestTargets({ question: "谷歌 GOOGL", answer: "谷歌（GOOGL）" })), ["GOOGL"]);
  const both = suggestTargets({ question: "比较 $GOOG 和 $GOOGL", answer: "谷歌（GOOG）与（GOOGL）" });
  assert.deepEqual(selected(both), ["GOOG", "GOOGL"]);
});

test("an explicit BRK.B or BRK-B is not repeated by the company name", () => {
  const dot = suggestTargets({ question: "伯克希尔 $BRK.B", answer: "伯克希尔（BRK.B）" });
  assert.deepEqual(symbols(dot), ["BRK.B"]);
  assert.deepEqual(selected(dot), ["BRK.B"]);
  const dash = suggestTargets({ question: "伯克希尔 $BRK-B", answer: "伯克希尔（BRK-B）" });
  assert.deepEqual(symbols(dash), ["BRK-B"]);
  assert.deepEqual(selected(dash), ["BRK-B"]);
});

test("a company name alone still selects its usual code", () => {
  assert.deepEqual(selected(suggestTargets({ question: "谷歌怎么样", answer: "谷歌最近……" })), ["GOOGL"]);
  assert.deepEqual(selected(suggestTargets({ question: "伯克希尔", answer: "伯克希尔持有……" })), ["BRK-B"]);
});

test("the workspace symbol is offered but not selected when the question is about another company", () => {
  const list = suggestTargets({ question: "$NVDA 财报", answer: "英伟达（NVDA）", ambient: ["AAPL"] });
  assert.deepEqual(selected(list), ["NVDA"]);
  assert.ok(symbols(list).includes("AAPL"));
  assert.deepEqual(selected(suggestTargets({ question: "你好", answer: "你好", ambient: ["AAPL"] })), []);
});

test("another share class of the workspace symbol stays unselected", () => {
  const list = suggestTargets({ question: "$GOOG", answer: "（GOOG）", ambient: ["GOOGL"] });
  assert.deepEqual(selected(list), ["GOOG"]);
});

test("several explicit codes are all offered", () => {
  const list = suggestTargets({ question: "$NVDA 和 $AMD", answer: "（NVDA）（AMD）" });
  assert.deepEqual(selected(list), ["AMD", "NVDA"]);
});

test("a typed code of any share class is accepted", () => {
  const typed = collectTargets(["GOOG"], "googl brk.b brk-a");
  assert.deepEqual(typed.symbols, ["GOOG", "GOOGL", "BRK.B", "BRK-A"]);
  assert.deepEqual(typed.invalid, []);
});
