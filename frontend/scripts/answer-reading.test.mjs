import assert from "node:assert/strict";
import test from "node:test";
import {
  OUTLINE_MAX_ITEMS, OUTLINE_MIN_CHARS, OUTLINE_TITLE_MAX, buildOutline, cleanCell, cleanTitle, scanHeadings, tableText, worthOutline,
} from "../src/answer-reading.mjs";

const pad = "正文。".repeat(OUTLINE_MIN_CHARS);
const doc = (...heads) => heads.map(h => `${h}\n\n${pad.slice(0, 600)}`).join("\n\n");

test("scanHeadings reads ATX headings and ignores fenced code", () => {
  const md = ["# 总览", "文字", "```md", "# 代码里的注释", "```", "## 细节 ##", "   ### 缩进三格", "    # 缩进四格是代码", "~~~", "## 波浪线围栏内", "~~~", "#没有空格", "####### 七个井号"].join("\n");
  assert.deepEqual(scanHeadings(md), [{ level: 1, text: "总览" }, { level: 2, text: "细节" }, { level: 3, text: "缩进三格" }]);
});

test("scanHeadings: a fence closes only with the same character and at least the same length", () => {
  const md = ["````", "```", "# 仍在围栏内", "````", "# 围栏外"].join("\n");
  assert.deepEqual(scanHeadings(md), [{ level: 1, text: "围栏外" }]);
  assert.deepEqual(scanHeadings("```x```\n# 行内代码不是围栏"), [{ level: 1, text: "行内代码不是围栏" }]);
});

test("scanHeadings handles CRLF, an unclosed fence, C#, and bad input", () => {
  assert.deepEqual(scanHeadings("# 一\r\n## 二\r\n"), [{ level: 1, text: "一" }, { level: 2, text: "二" }]);
  assert.deepEqual(scanHeadings("# 开头\n```\n# 到结尾都在围栏内"), [{ level: 1, text: "开头" }]);
  assert.deepEqual(scanHeadings("# C#"), [{ level: 1, text: "C#" }]);
  assert.deepEqual(scanHeadings("#  \n##\n"), []);
  assert.deepEqual(scanHeadings(null), []);
});

test("worthOutline needs both length and three headings (fenced ones do not count)", () => {
  assert.equal(worthOutline(doc("# 一", "## 二", "## 三")), true);
  assert.equal(worthOutline(doc("# 一", "## 二")), false);
  assert.equal(worthOutline("# 一\n## 二\n## 三"), false);
  assert.equal(worthOutline(`${doc("# 一", "## 二")}\n\`\`\`\n# 三\n\`\`\``), false);
  assert.equal(worthOutline(undefined), false);
  assert.equal(worthOutline("x".repeat(OUTLINE_MIN_CHARS - 1)), false);
});

test("buildOutline nests by level and keeps each heading's place in the answer", () => {
  const out = buildOutline([{ level: 1, text: "甲" }, { level: 3, text: "跳级" }, { level: 2, text: "乙" }, { level: 3, text: "丙" }, { level: 1, text: "丁" }]);
  assert.deepEqual(out.map(i => [i.index, i.depth, i.parent]), [[0, 0, ""], [1, 1, "甲"], [2, 1, "甲"], [3, 2, "乙"], [4, 0, ""]]);
});

test("buildOutline caps depth at 2 and starts a shallower heading back at the top", () => {
  const out = buildOutline([{ level: 2, text: "a" }, { level: 3, text: "b" }, { level: 4, text: "c" }, { level: 5, text: "d" }, { level: 1, text: "e" }]);
  assert.deepEqual(out.map(i => i.depth), [0, 1, 2, 2, 0]);
});

test("buildOutline numbers duplicate titles and keeps their own index", () => {
  const out = buildOutline([{ level: 2, text: "小结" }, { level: 2, text: "风险" }, { level: 3, text: "小结" }, { level: 2, text: "小结" }]);
  assert.deepEqual(out.filter(i => i.text === "小结").map(i => [i.index, i.nth, i.total, i.parent]), [[0, 1, 3, ""], [2, 2, 3, "风险"], [3, 3, 3, ""]]);
  assert.deepEqual(out.find(i => i.text === "风险"), { index: 1, level: 2, depth: 0, text: "风险", parent: "", nth: 1, total: 1 });
});

test("buildOutline skips empty headings without shifting the later indexes, and needs three usable ones", () => {
  const out = buildOutline([{ level: 1, text: "一" }, { level: 2, text: "  " }, { level: 2, text: "二" }, { level: 2, text: "三" }]);
  assert.deepEqual(out.map(i => i.index), [0, 2, 3]);
  assert.deepEqual(buildOutline([{ level: 1, text: "一" }, { level: 2, text: "" }, { level: 2, text: "二" }]), []);
  assert.deepEqual(buildOutline(null), []);
  assert.deepEqual(buildOutline([{ level: Number.NaN, text: "a" }, { level: 99, text: "b" }, { level: 0, text: "c" }]).map(i => i.level), [1, 6, 1]);
});

test("buildOutline caps the list and shortens long titles on one line", () => {
  const many = Array.from({ length: OUTLINE_MAX_ITEMS + 10 }, (_, i) => ({ level: 2, text: `节 ${i}` }));
  assert.equal(buildOutline(many).length, OUTLINE_MAX_ITEMS);
  const long = cleanTitle(`很长\n的标题 ${"字".repeat(200)}`);
  assert.equal(Array.from(long).length, OUTLINE_TITLE_MAX);
  assert.ok(long.endsWith("…") && !long.includes("\n"));
  assert.equal(cleanTitle("  短  标题 "), "短 标题");
});

test("tableText gives tab-separated rows with each cell on one line", () => {
  assert.equal(tableText([["名称", "金额"], ["营收\n（合计）", " 12\t亿 "], ["", ""], ["利润", "3"]]), "名称\t金额\n营收 （合计）\t12 亿\n利润\t3");
  assert.equal(cleanCell(null), "");
  assert.equal(tableText([]), "");
  assert.equal(tableText(null), "");
  assert.equal(tableText([["a", undefined], null]), "a\t");
});
