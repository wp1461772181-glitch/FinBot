import assert from "node:assert/strict";
import test from "node:test";
import { MAX_QUOTE_CHARS, MAX_QUOTES, cleanQuote, cleanQuotes, createReplyDrafts, messageQuotes, turnQuotes, withCleanQuotes, withinLimits, wireQuotes } from "../src/reply-drafts.mjs";

const quote = (text, extra = {}) => ({ role: "assistant", kind: "selection", text, ...extra });
const setup = () => { const state = { owner: "a" }; return { drafts: createReplyDrafts({ owner: () => state.owner }), state }; };

test("quotes are kept in order on one line, and the other line sees none", () => {
  const { drafts } = setup();
  assert.equal(drafts.add("bot-a", quote("one")), "added");
  assert.equal(drafts.add("bot-a", quote("two", { role: "user", kind: "message" })), "added");
  assert.deepEqual(drafts.quotes("bot-a").map(q => q.text), ["one", "two"]);
  assert.equal(drafts.quotes("bot-b").length, 0);
  assert.equal(drafts.other("bot-b"), 2);
  assert.equal(drafts.other("bot-a"), 0);
});

test("the same quote from the same place is not added twice, a different place is", () => {
  const { drafts } = setup();
  assert.equal(drafts.add("l", quote("x", { turn_id: "t1", conversation_id: "c1" })), "added");
  assert.equal(drafts.add("l", quote("x", { turn_id: "t1", conversation_id: "c1" })), "duplicate");
  assert.equal(drafts.add("l", quote("x", { turn_id: "t2", conversation_id: "c1" })), "added");
  assert.equal(drafts.add("l", quote("x", { turn_id: "t1", conversation_id: "c2" })), "added");
  assert.equal(drafts.add("l", quote("x", { role: "user" })), "added");
  assert.equal(drafts.add("l", quote("x", { kind: "message" })), "added");
  assert.equal(drafts.add("l", quote("   ")), "duplicate");
  assert.equal(drafts.quotes("l").length, 5);
});

test("at most ten quotes", () => {
  const { drafts } = setup();
  for (let i = 0; i < MAX_QUOTES; i += 1) assert.equal(drafts.add("l", quote(`q${i}`)), "added");
  assert.equal(drafts.add("l", quote("one more")), "full");
  assert.equal(drafts.quotes("l").length, MAX_QUOTES);
});

test("the text limit counts code points, and nothing is cut", () => {
  const { drafts } = setup();
  const half = "😀".repeat(MAX_QUOTE_CHARS / 2);          // 20000 code points, 40000 UTF-16 units
  assert.equal(drafts.add("l", quote(half)), "added");
  assert.equal(drafts.add("l", quote(`${"😀".repeat(MAX_QUOTE_CHARS / 2)}`, { turn_id: "t" })), "added");   // exactly 40000 in all
  assert.equal(drafts.add("l", quote("a", { turn_id: "u" })), "long");
  assert.equal(drafts.quotes("l")[0].text, half);
  assert.equal(drafts.add("m", quote("y".repeat(MAX_QUOTE_CHARS + 1))), "long");
  assert.equal(drafts.quotes("m").length, 0);
});

test("the basket moves only on purpose", () => {
  const { drafts } = setup();
  drafts.add("a", quote("one"));
  drafts.add("a", quote("two"));
  assert.equal(drafts.take("b"), null);                    // another line's send never takes them
  drafts.move("b");
  assert.equal(drafts.quotes("a").length, 0);
  assert.equal(drafts.quotes("b").length, 2);
  assert.equal(drafts.other("a"), 2);
  assert.equal(drafts.add("a", quote("three")), "added");   // adding on another line brings the basket along
  assert.deepEqual(drafts.quotes("a").map(q => q.text), ["one", "two", "three"]);
  assert.equal(drafts.other("b"), 3);
  drafts.remove("b", 0);                                    // not this line's: no effect
  assert.equal(drafts.quotes("a").length, 3);
  drafts.remove("a", 0);
  assert.deepEqual(drafts.quotes("a").map(q => q.text), ["two", "three"]);
  drafts.clear("b");
  assert.equal(drafts.quotes("a").length, 2);
  drafts.clear("a");
  assert.equal(drafts.other("b"), 0);
  drafts.move("b");                                         // an empty basket has nothing to bring
  assert.equal(drafts.add("c", quote("fresh")), "added");
  assert.equal(drafts.quotes("c").length, 1);
});

test("a sent snapshot leaves the basket and keeps the quotes added meanwhile", () => {
  const { drafts } = setup();
  drafts.add("a", quote("one"));
  drafts.add("a", quote("two"));
  const ticket = drafts.take("a");
  assert.deepEqual(ticket.quotes.map(q => q.text), ["one", "two"]);
  assert.equal(drafts.quotes("a").length, 2);               // taking changes nothing
  drafts.add("a", quote("late"));
  drafts.release(ticket);
  assert.deepEqual(drafts.quotes("a").map(q => q.text), ["late"]);
  drafts.release(ticket);                                   // twice is harmless
  assert.deepEqual(drafts.quotes("a").map(q => q.text), ["late"]);
});

test("a message that did not go out gets its quotes back, in front, once", () => {
  const { drafts } = setup();
  drafts.add("a", quote("one"));
  const ticket = drafts.take("a");
  drafts.release(ticket);
  drafts.add("a", quote("late"));
  drafts.restore(ticket);
  drafts.restore(ticket);
  assert.deepEqual(drafts.quotes("a").map(q => q.text), ["one", "late"]);
});

test("a release does not touch a basket that moved to another line", () => {
  const { drafts } = setup();
  drafts.add("a", quote("one"));
  const ticket = drafts.take("a");
  drafts.move("b");
  drafts.release(ticket);
  assert.equal(drafts.quotes("b").length, 1);
});

test("another login starts with an empty basket and old tickets do nothing", () => {
  const { drafts, state } = setup();
  drafts.add("a", quote("one"));
  const ticket = drafts.take("a");
  state.owner = "b";
  assert.equal(drafts.quotes("a").length, 0);
  assert.equal(drafts.other("z"), 0);
  assert.equal(drafts.add("a", quote("mine")), "added");
  drafts.restore(ticket);
  drafts.release(ticket);
  assert.deepEqual(drafts.quotes("a").map(q => q.text), ["mine"]);
  state.owner = "a";
  assert.equal(drafts.quotes("a").length, 0);
});

test("a failed send leaves newer quotes on another line alone", () => {
  const { drafts } = setup();
  drafts.add("a", quote("one"));
  const ticket = drafts.take("a");
  drafts.release(ticket);
  drafts.add("b", quote("newer"));
  drafts.restore(ticket);
  assert.deepEqual(drafts.quotes("b").map(q => q.text), ["newer"]);
  assert.equal(drafts.quotes("a").length, 0);
  assert.equal(drafts.other("a"), 1);
});

test("a failed send with a basket moved to another line does not take it back", () => {
  const { drafts } = setup();
  drafts.add("a", quote("one"));
  const ticket = drafts.take("a");
  drafts.move("b");                                         // still in the basket (not released), now on line b
  drafts.restore(ticket);
  assert.deepEqual(drafts.quotes("b").map(q => q.text), ["one"]);
  assert.equal(drafts.quotes("a").length, 0);
});

test("a failed send with an empty basket restores onto its own line", () => {
  const { drafts } = setup();
  drafts.add("a", quote("one"));
  const ticket = drafts.take("a");
  drafts.release(ticket);
  drafts.restore(ticket);
  assert.deepEqual(drafts.quotes("a").map(q => q.text), ["one"]);
});

test("a resume or a pending-request answer sends no quotes; a normal send or retry does", () => {
  const list = [quote("one"), { role: "x", kind: "message", text: "bad" }];
  assert.deepEqual(wireQuotes(list, { resume: { turn_id: "t1", model: "m" } }), []);
  assert.deepEqual(wireQuotes(list, { pendingRequestId: "p1" }), []);
  assert.deepEqual(wireQuotes(list, {}), [quote("one")]);
  assert.deepEqual(wireQuotes(list), [quote("one")]);
  assert.deepEqual(wireQuotes(undefined), []);
});

test("listeners hear every change and can stop", () => {
  const { drafts } = setup();
  let heard = 0;
  const stop = drafts.subscribe(() => { heard += 1; });
  drafts.add("a", quote("one"));
  drafts.add("a", quote("one"));
  drafts.move("b");
  assert.equal(heard, 2);
  stop();
  drafts.clear("b");
  assert.equal(heard, 2);
});

test("a quote goes out with its known fields only", () => {
  assert.deepEqual(cleanQuote({ role: "user", kind: "message", text: "hi", turn_id: "t", conversation_id: "c", extra: 1, html: "<b>" }), { role: "user", kind: "message", text: "hi", turn_id: "t", conversation_id: "c" });
  assert.deepEqual(cleanQuote({ role: "user", kind: "message", text: "hi", turn_id: "" }), { role: "user", kind: "message", text: "hi" });
  assert.equal(cleanQuote({ role: "tool", kind: "message", text: "hi" }), null);
  assert.equal(cleanQuote({ role: "user", kind: "other", text: "hi" }), null);
  assert.equal(cleanQuote({ role: "user", kind: "message", text: 5 }), null);
  assert.deepEqual(cleanQuotes("nope"), []);
  assert.equal(withinLimits(Array.from({ length: MAX_QUOTES + 1 }, () => quote("a"))), false);
});

test("a restored message keeps only usable quotes, and only on the reader's own message", () => {
  const raw = [quote("ok"), { role: "x", kind: "message", text: "bad" }];
  assert.deepEqual(withCleanQuotes({ role: "user", content: "q", reply_quotes: raw }).reply_quotes, [quote("ok")]);
  assert.equal("reply_quotes" in withCleanQuotes({ role: "user", content: "q", reply_quotes: [{}] }), false);
  assert.equal("reply_quotes" in withCleanQuotes({ role: "assistant", content: "a", reply_quotes: raw }), false);
  const plain = { role: "user", content: "q" };
  assert.equal(withCleanQuotes(plain), plain);
});

test("a retry reads the quotes from the message itself", () => {
  const thread = [
    { role: "user", content: "q1", turn_id: "t1", reply_quotes: [quote("one")] },
    { role: "assistant", content: "", turn_id: "t1", status: "failed" },
    { role: "user", content: "q2", turn_id: "t2" },
    { role: "assistant", content: "", turn_id: "t2", status: "failed" },
  ];
  assert.deepEqual(messageQuotes(thread, 0), [quote("one")]);
  assert.deepEqual(messageQuotes(thread, 2), []);
  assert.deepEqual(turnQuotes(thread.slice(0, 2), "t1"), [quote("one")]);
  assert.deepEqual(turnQuotes(thread, "t2"), []);
  assert.deepEqual(turnQuotes([{ role: "user", content: "q", reply_quotes: [quote("one")] }, { role: "assistant", content: "", turn_id: "t9", status: "failed" }], "t9"), [quote("one")]);
});
