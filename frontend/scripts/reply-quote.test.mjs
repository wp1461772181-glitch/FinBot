import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
// The pure part of quoting.  It is a .ts file with a type import only, so it needs a Node that strips types (22.18+).
import { cleanQuoteText, joinSegments, listMarker, messageQuote, placeButton, selectionQuote } from "../src/app/chat/use-reply-range.ts";
import { createReplyDrafts } from "../src/reply-drafts.mjs";

const seg = (text, block, extra = {}) => ({ text, block, ...extra });

test("a selection across list items keeps one line and one marker per item", () => {
  const a = {}, b = {}, c = {};
  const text = joinSegments([seg("\n", "ul"), seg("第一项", a, { marker: listMarker(false, 0, 0) }), seg("\n", "ul"), seg("第二项", b, { marker: listMarker(false, 0, 0) }), seg("第三", c)]);
  assert.equal(text, "- 第一项\n- 第二项\n第三");
});

test("numbered items keep their own numbers, nested ones are indented", () => {
  const a = {}, b = {};
  assert.equal(joinSegments([seg("三", a, { marker: listMarker(true, 3, 0) }), seg("子项", b, { marker: listMarker(false, 0, 1) })]), "3. 三\n  - 子项".trim());
});

test("inline pieces of one block stay on one line; blanks collapse", () => {
  const p = {};
  assert.equal(joinSegments([seg("总收入 ", p), seg("增长", p), seg(" ", p), seg("12%", p)]), "总收入 增长 12%");
  assert.equal(joinSegments([seg("a\n  b", p)]), "a b");
});

test("preformatted text keeps its lines and indent", () => {
  const pre = {};
  assert.equal(joinSegments([seg("a = 1\n  b = 2\n", pre, { pre: true })]), "a = 1\n  b = 2");
});

test("whitespace between blocks is dropped", () => {
  assert.equal(joinSegments([seg("\n  ", {}), seg("甲", {}), seg("\n", {}), seg("乙", {})]), "甲\n乙");
  assert.equal(joinSegments([seg("  ", {})]), "");
});

test("cleanQuoteText never shortens, only tidies", () => {
  const long = "字".repeat(50000);
  assert.equal(cleanQuoteText(long), long);
  assert.equal(cleanQuoteText("a  \r\n\r\n\r\n\r\nb \n"), "a\n\nb");
});

test("selectionQuote and messageQuote have exactly the wire fields", () => {
  assert.deepEqual(selectionQuote(" 要点 ", { role: "assistant", turn: "t1", conversation: "c1" }), { role: "assistant", kind: "selection", text: "要点", turn_id: "t1", conversation_id: "c1" });
  assert.deepEqual(selectionQuote("x", { role: "user" }), { role: "user", kind: "selection", text: "x" });
  assert.equal(selectionQuote("  ", { role: "user" }), null);
  assert.equal(selectionQuote("x", { role: "tool" }), null);
  assert.deepEqual(messageQuote({ role: "user", content: " 问题\n", turn_id: "t2" }, null), { role: "user", kind: "message", text: " 问题\n", turn_id: "t2" });
  assert.equal(messageQuote({ role: "tool", content: "x" }), null);
  assert.equal(messageQuote({ role: "assistant", content: " " }), null);
});

test("release takes out the quotes of the ticket and spares those added meanwhile", () => {
  const q = (text) => ({ role: "user", kind: "message", text });
  const drafts = createReplyDrafts();
  drafts.add("l1", q("a")); drafts.add("l1", q("b"));
  const ticket = drafts.take("l1");
  assert.deepEqual(ticket.quotes.map(x => x.text), ["a", "b"]);
  assert.equal(drafts.take("l2"), null);                                  // another line takes nothing
  assert.equal(drafts.add("l1", q("late")), "added");                     // added while the message goes out
  drafts.release(ticket);
  assert.deepEqual(drafts.quotes("l1").map(x => x.text), ["late"]);
  drafts.release(ticket);                                                 // a second release changes nothing
  assert.deepEqual(drafts.quotes("l1").map(x => x.text), ["late"]);
  drafts.release(null);
  assert.deepEqual(drafts.quotes("l1").map(x => x.text), ["late"]);
});

test("release does nothing once the basket moved to another line; restore brings the quotes back in front", () => {
  const q = (text) => ({ role: "assistant", kind: "selection", text });
  const drafts = createReplyDrafts();
  drafts.add("l1", q("a"));
  const ticket = drafts.take("l1");
  drafts.move("l2");
  drafts.release(ticket);
  assert.deepEqual(drafts.quotes("l2").map(x => x.text), ["a"]);
  const other = createReplyDrafts();
  other.add("l1", q("a")); const sent = other.take("l1"); other.release(sent); other.add("l1", q("late"));
  other.restore(sent);
  assert.deepEqual(other.quotes("l1").map(x => x.text), ["a", "late"]);
});

test("placeButton: under the last line, over it when low, inside the screen, none when scrolled away", () => {
  const view = { w: 400, h: 800 }, line = { left: 10, right: 50, top: 100, bottom: 120 };
  assert.deepEqual(placeButton(line, view), { left: 82, top: 128 });                       // x clamped so the button stays inside
  assert.equal(placeButton({ ...line, top: 740, bottom: 760 }, view).top, 740 - 8 - 44);   // no room below: over the line
  assert.equal(placeButton({ left: 390, right: 399, top: 300, bottom: 320 }, view).left, 400 - 8 - 74);
  assert.equal(placeButton({ ...line, top: -40, bottom: -20 }, view), null);
  assert.equal(placeButton({ ...line, top: 900, bottom: 920 }, view), null);
});

test("wiring: the provider sends the quotes of its line, composer shows them, message marks its text and offers the whole-message quote", () => {
  const read = name => readFileSync(new URL(`../src/app/chat/${name}`, import.meta.url), "utf8");
  const composer = read("Composer.tsx"), message = read("Message.tsx"), provider = read("ChatSessionProvider.tsx");
  assert.match(composer, /useReplyDraft\(line\)/);
  assert.match(composer, /<ReplyChips line=\{line\} quotes=\{quotes\} \/>/);
  assert.match(composer, /<ReplySelectionButton line=\{line\} draftBox=\{draftBox\} \/>/);
  assert.match(composer, /c\.send\(event, readyFiles, /);
  assert.doesNotMatch(composer, /sentQuotes/);                       // the composer no longer builds the quotes itself
  assert.match(provider, /const ticket = replyDrafts\.take\(fileLine\(botRef\.current\)\)/);
  assert.match(provider, /withinLimits\(ticket\.quotes\)/);
  assert.match(provider, /ticket \? \{ quotes: ticket\.quotes, ticket \} : undefined/);
  assert.match(provider, /replyDrafts\.release\(reply\?\.ticket\)/);
  assert.match(provider, /replyDrafts\.restore\(reply\?\.ticket\)/);
  assert.match(message, /data-testid="quote-answer"/);
  assert.match(message, /data-testid="quote-question"/);
  assert.match(message, /<SentQuotes items=\{m\.reply_quotes\} \/>/);
  assert.match(message, /"data-reply-source": ""/);
});
