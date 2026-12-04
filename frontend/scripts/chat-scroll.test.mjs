import test from "node:test";
import assert from "node:assert/strict";
import { FOLLOW_SLACK, bottomScrollTop, distanceFromBottom, keepPositionAfterPrepend, newestOwnKey, nextFollowing } from "../src/chat-scroll.mjs";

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

test("older messages put above keep the line the reader was on", () => {
  assert.equal(keepPositionAfterPrepend({ scrollHeight: 1000, scrollTop: 12 }, 1800), 812);
});
