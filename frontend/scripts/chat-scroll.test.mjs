import test from "node:test";
import assert from "node:assert/strict";
import { FOLLOW_SLACK, bottomScrollTop, distanceFromBottom, keepPositionAfterPrepend, newestOwnKey, nextFollowing, pinPlan, reachedBottom } from "../src/chat-scroll.mjs";

const box = (scrollHeight, scrollTop, clientHeight = 500) => ({ scrollHeight, scrollTop, clientHeight });

test("new text below a box that did not move keeps the follow, however long it is", () => {
  assert.equal(distanceFromBottom(box(2000, 1500)), 0);
  assert.equal(nextFollowing(true, box(2000, 1500), box(2000, 1500)), true);
  assert.equal(nextFollowing(true, box(2000, 1500), box(2600, 1500)), true);
});

test("the smallest move up lets go, also with new text in the same moment (12-04: within 90px it was pulled back every time)", () => {
  assert.equal(nextFollowing(true, box(2000, 1500), box(2000, 1495)), false);
  assert.equal(nextFollowing(true, box(2000, 1500), box(2040, 1490)), false);
});

test("once let go, new text and reading on downwards do not take hold before the bottom", () => {
  assert.equal(nextFollowing(false, box(2000, 1495), box(2400, 1495)), false);
  assert.equal(nextFollowing(false, box(2000, 900), box(2000, 1400)), false);
  assert.equal(nextFollowing(false, box(2000, 1490), box(2000, 1490)), false);      // near the bottom but not moving: the reader's
});

test("reaching the bottom on the way down takes hold again", () => {
  assert.equal(nextFollowing(false, box(2000, 900), box(2000, 1500)), true);
  assert.equal(nextFollowing(false, box(2000, 1400), box(2000, 1500 - (FOLLOW_SLACK - 1))), true);
  assert.equal(nextFollowing(false, box(2000, 1400), box(2000, 1500 - FOLLOW_SLACK)), false);
});

test("text that got shorter, or a taller box, is not the reader moving up", () => {
  assert.equal(nextFollowing(true, box(2000, 1500), box(1700, 1200)), true);         // clamped to the new bottom
  assert.equal(nextFollowing(true, box(2000, 1500), box(1900, 1390, 500)), false);   // 110 up for 100 shorter: the reader too
  assert.equal(nextFollowing(true, box(2000, 1500), box(1900, 1400, 480)), true);
  assert.equal(nextFollowing(true, box(2000, 1500), box(2000, 1400, 600)), true);    // the composer shrank: the box is taller
});

test("a thread shorter than the box is at its bottom", () => {
  assert.equal(nextFollowing(false, box(300, 0), box(300, 0)), true);
  assert.equal(bottomScrollTop(box(300, 0)), 0);
});

test("the newest message sent in this tab is told from stored ones and answers", () => {
  assert.equal(newestOwnKey([]), null);
  assert.equal(newestOwnKey([{ role: "user" }, { role: "assistant", client_key: "a1" }]), null);
  assert.equal(newestOwnKey([{ role: "user", client_key: "u1" }, { role: "assistant", client_key: "a1" }, { role: "user", client_key: "u2" }, { role: "assistant", client_key: "a2" }]), "u2");
});

test("the bottom position is the content height minus the box", () => {
  assert.equal(bottomScrollTop(box(2000, 0)), 1500);
});

test("an answer is followed until its start reaches the top, then held there", () => {
  assert.deepEqual(pinPlan(box(2000, 1400), 1700), { top: 1500, hold: false });      // its start is still inside the screen
  assert.deepEqual(pinPlan(box(2600, 1500), 1700), { top: 1700, hold: true });       // one big piece of text carried it past
  assert.deepEqual(pinPlan(box(2200, 1699), 1700), { top: 1700, hold: false });      // exactly at the top: nothing is below yet
});

test("without an answer to hold, the bottom is the place", () => {
  assert.deepEqual(pinPlan(box(2600, 1500), null), { top: 2100, hold: false });
});

test("holding never moves the reader back up", () => {
  assert.deepEqual(pinPlan(box(2600, 1900), 1700), { top: 1900, hold: true });
});

test("only a move down to the bottom asks for the rest (a box that was clamped there does not)", () => {
  assert.equal(reachedBottom(false, true, box(2000, 900), box(2000, 1500)), true);
  assert.equal(reachedBottom(false, true, box(2000, 1400), box(1800, 1300)), false);
  assert.equal(reachedBottom(true, true, box(2000, 1500), box(2100, 1600)), false);  // it followed already
});

test("older messages put above keep the line the reader was on", () => {
  assert.equal(keepPositionAfterPrepend({ scrollHeight: 1000, scrollTop: 12 }, 1800), 812);
});
