import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { changeChatMode } from "../src/chat-identity.mjs";
import {
  SHOW_WORKSPACE_EVENT, WORKSPACE_HINT_TTL_MS, announceWorkspace, createWorkspaceHints, panelRequest, parseWorkspaceView,
  sanitizeWorkspaceHint, withCleanWorkspaceView, workspaceContextField, workspaceHintForSend,
} from "../src/workspace-view.mjs";

function memory() {
  const map = new Map();
  return { getItem: k => (map.has(k) ? map.get(k) : null), setItem: (k, v) => void map.set(k, String(v)), removeItem: k => void map.delete(k), key: i => [...map.keys()][i] ?? null, get length() { return map.size; } };
}
const NOW = Date.parse("2026-12-30T06:50:00.000Z");
const U1 = "11111111-1111-4111-8111-111111111111", U2 = "22222222-2222-4222-8222-222222222222", U3 = "33333333-3333-4333-8333-333333333333";
const hint = (extra = {}) => ({ kind: "routines", surface: "inline", ids: [U1, U2], as_of: new Date(NOW - 1000).toISOString(), ...extra });
function setup() {
  const local = memory(), clock = { now: NOW };
  changeChatMode(local, memory(), "personal", "cred-1");
  const hints = createWorkspaceHints({ storage: () => local, now: () => clock.now });
  return { local, clock, hints };
}

test("parseWorkspaceView accepts only the three kinds with inline or panel", () => {
  assert.deepEqual(parseWorkspaceView({ kind: "memory", display: "panel", extra: 1 }), { kind: "memory", display: "panel" });
  assert.deepEqual(parseWorkspaceView({ kind: "routines", display: "inline" }), { kind: "routines", display: "inline" });
  for (const bad of [null, undefined, "routines", [], {}, { kind: "settings", display: "inline" }, { kind: "portfolio", display: "page" }, { kind: "portfolio" }, { kind: "Portfolio", display: "inline" }]) assert.equal(parseWorkspaceView(bad), null);
});

test("a restored message keeps a clean workspace_view on an assistant answer only", () => {
  assert.deepEqual(withCleanWorkspaceView({ role: "assistant", content: "x", workspace_view: { kind: "portfolio", display: "inline", junk: true } }), { role: "assistant", content: "x", workspace_view: { kind: "portfolio", display: "inline" } });
  assert.equal("workspace_view" in withCleanWorkspaceView({ role: "assistant", content: "x", workspace_view: { kind: "nope", display: "inline" } }), false);
  assert.equal("workspace_view" in withCleanWorkspaceView({ role: "user", content: "x", workspace_view: { kind: "memory", display: "inline" } }), false);
  const plain = { role: "assistant", content: "x" };
  assert.equal(withCleanWorkspaceView(plain), plain);
});

test("only an explicit panel on a live foreground owner answer asks the page to open the panel", () => {
  const all = { live: true, foreground: true, personal: true };
  assert.equal(panelRequest({ kind: "memory", display: "panel" }, all), "memory");
  assert.equal(panelRequest({ kind: "memory", display: "inline" }, all), null);
  for (const off of ["live", "foreground", "personal"]) assert.equal(panelRequest({ kind: "memory", display: "panel" }, { ...all, [off]: false }), null);
  assert.equal(panelRequest({ kind: "memory", display: "panel" }), null);
  assert.equal(panelRequest({ kind: "settings", display: "panel" }, all), null);
});

test("announceWorkspace dispatches finbot:show-workspace with kind and bot only", () => {
  const events = [], host = { CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } }, dispatchEvent: e => events.push(e) };
  assert.equal(announceWorkspace(host, "portfolio", "bot-1"), true);
  assert.equal(announceWorkspace(host, "memory", null), true);
  assert.equal(announceWorkspace(host, "page", null), false);
  assert.deepEqual(events.map(e => [e.type, e.detail]), [[SHOW_WORKSPACE_EVENT, { kind: "portfolio", botId: "bot-1" }], [SHOW_WORKSPACE_EVENT, { kind: "memory", botId: null }]]);
  assert.equal(SHOW_WORKSPACE_EVENT, "finbot:show-workspace");
});

test("sanitize keeps order, dedupes, limits to ten, lowercases uuids and drops a selection outside the list", () => {
  const clean = sanitizeWorkspaceHint(hint({ ids: [U2.toUpperCase(), U1, U2], selected: U1.toUpperCase() }), NOW);
  assert.deepEqual(clean, { kind: "routines", surface: "inline", ids: [U2, U1], selected: U1, as_of: new Date(NOW - 1000).toISOString() });
  assert.equal("selected" in sanitizeWorkspaceHint(hint({ selected: U3 }), NOW), false);
  assert.equal("selected" in sanitizeWorkspaceHint(hint({ selected: 5 }), NOW), false);
  const many = Array.from({ length: 12 }, (_, i) => `00000000-0000-4000-8000-${String(i).padStart(12, "0")}`);
  assert.deepEqual(sanitizeWorkspaceHint(hint({ ids: many }), NOW).ids, many.slice(0, 10));
  assert.deepEqual(sanitizeWorkspaceHint({ kind: "portfolio", surface: "panel", ids: ["NVDA", "BRK.B", "0700.HK"], selected: "NVDA", as_of: new Date(NOW).toISOString() }, NOW).ids, ["NVDA", "BRK.B", "0700.HK"]);
});

test("sanitize fails closed on any bad kind, surface, id or timestamp, and never carries other fields", () => {
  const bad = [
    hint({ kind: "settings" }), hint({ surface: "page" }), hint({ ids: [] }), hint({ ids: "x" }), hint({ ids: [U1, "not-a-uuid"] }), hint({ ids: [U1, 5] }),
    { ...hint(), kind: "portfolio", ids: ["nvda"] }, { ...hint(), kind: "portfolio", ids: ["NV DA"] }, { ...hint(), kind: "portfolio", ids: [U1] },
    hint({ as_of: "yesterday" }), hint({ as_of: "2026-12-30T14:49:00+08:00" }), hint({ as_of: undefined }),
    hint({ as_of: new Date(NOW - WORKSPACE_HINT_TTL_MS - 1000).toISOString() }), hint({ as_of: new Date(NOW + 10 * 60 * 1000).toISOString() }), null, "x", [],
  ];
  for (const item of bad) assert.equal(sanitizeWorkspaceHint(item, NOW), null, JSON.stringify(item));
  const clean = sanitizeWorkspaceHint({ ...hint(), title: "My routine", note: "free text", rows: [{ id: U1 }] }, NOW);
  assert.deepEqual(Object.keys(clean).sort(), ["as_of", "ids", "kind", "surface"]);
});

test("a published hint is read back for its own bot and conversation only", () => {
  const { hints } = setup();
  hints.publish("bot-a", "conv-1", hint());
  assert.deepEqual(hints.get("bot-a", "conv-1").ids, [U1, U2]);
  assert.equal(hints.get("bot-b", "conv-1"), undefined);
  assert.equal(hints.get("bot-a", "conv-2"), undefined);
  assert.equal(hints.get(null, "conv-1"), undefined);
  assert.equal(hints.get(undefined, "conv-1"), undefined);
  hints.publish(null, null, hint({ kind: "memory" }));
  assert.equal(hints.get(null, null).kind, "memory");
  const copy = hints.get(null, null); copy.ids.push("x");
  assert.deepEqual(hints.get(null, null).ids, [U1, U2]);
});

test("cleanup removes only the hint its own publish made", () => {
  const { hints } = setup();
  const first = hints.publish("bot-a", null, hint({ ids: [U1] }));
  const second = hints.publish("bot-a", null, hint({ ids: [U2] }));
  first();
  assert.deepEqual(hints.get("bot-a", null).ids, [U2]);
  second();
  assert.equal(hints.get("bot-a", null), undefined);
  second();
  assert.equal(hints.get("bot-a", null), undefined);
});

test("an invalid hint is not stored and its cleanup does nothing", () => {
  const { hints } = setup();
  hints.publish("bot-a", null, hint({ ids: [U1] }));
  const off = hints.publish("bot-a", null, hint({ ids: ["bad"] }));
  assert.deepEqual(hints.get("bot-a", null).ids, [U1]);
  off();
  assert.deepEqual(hints.get("bot-a", null).ids, [U1]);
  assert.equal(typeof hints.publish(5, null, hint()), "function");
});

test("a hint expires after thirty minutes", () => {
  const { hints, clock } = setup();
  hints.publish("bot-a", null, hint({ as_of: new Date(NOW).toISOString() }));
  clock.now = NOW + WORKSPACE_HINT_TTL_MS;
  assert.ok(hints.get("bot-a", null));
  clock.now = NOW + WORKSPACE_HINT_TTL_MS + 1;
  assert.equal(hints.get("bot-a", null), undefined);
  clock.now = NOW;
  assert.equal(hints.get("bot-a", null), undefined, "an expired hint is gone, not revived");
});

test("a hint whose data is older than thirty minutes is dropped even when published a moment ago", () => {
  const { hints, clock } = setup();
  hints.publish("bot-a", null, hint({ as_of: new Date(NOW - WORKSPACE_HINT_TTL_MS + 60 * 1000).toISOString() }));
  assert.ok(hints.get("bot-a", null));
  clock.now = NOW + 2 * 60 * 1000;
  assert.equal(hints.get("bot-a", null), undefined);
});

test("a hint belongs to the login that published it: another login, logout and guests get none", () => {
  const { hints, local } = setup();
  hints.publish("bot-a", null, hint());
  assert.ok(hints.get("bot-a", null));
  changeChatMode(local, memory(), "personal", "cred-2");      // another login: the draft id is rotated
  assert.equal(hints.get("bot-a", null), undefined);
  changeChatMode(local, memory(), "personal", "cred-2");
  assert.equal(hints.get("bot-a", null), undefined, "and it does not come back");
  hints.publish("bot-a", null, hint());
  changeChatMode(local, memory(), "guest");
  assert.equal(hints.get("bot-a", null), undefined);
  const guest = memory(), guestHints = createWorkspaceHints({ storage: () => guest, now: () => NOW });
  guestHints.publish("bot-a", null, hint());
  assert.equal(guestHints.get("bot-a", null), undefined);
  const none = createWorkspaceHints({ storage: () => undefined, now: () => NOW });
  none.publish("bot-a", null, hint());
  assert.equal(none.get("bot-a", null), undefined);
});

test("the same login signing in again keeps its hint", () => {
  const { hints, local } = setup();
  hints.publish("bot-a", null, hint());
  changeChatMode(local, memory(), "personal", "cred-1");
  assert.ok(hints.get("bot-a", null));
});

test("a hint is never written to storage", () => {
  const { hints, local } = setup();
  hints.publish("bot-a", "conv-1", hint({ selected: U1 }));
  const keys = [...Array(local.length).keys()].map(i => local.key(i));
  for (const key of keys) assert.equal(local.getItem(key).includes(U1), false, key);
});

test("only a regular owner message takes a hint", () => {
  const read = (bot, conversation) => ({ kind: "memory", surface: "panel", ids: [U1], as_of: "x", bot, conversation });
  const base = { personal: true, botId: "bot-a", conversationId: "conv-1" };
  assert.deepEqual(workspaceHintForSend(base, read).bot, "bot-a");
  assert.equal(workspaceHintForSend(base, read).conversation, "conv-1");
  for (const off of [{ personal: false }, { interject: true }, { retry: true }, { resume: true }, { card: true }, { personal: undefined }]) assert.equal(workspaceHintForSend({ ...base, ...off }, read), undefined, JSON.stringify(off));
  assert.equal(workspaceHintForSend(undefined, read), undefined);
});

test("the request body carries workspace_context as sanitized, and not for a resume or a card's answer", () => {
  const wire = workspaceContextField(hint({ selected: U2, title: "x" }), { now: NOW });
  assert.deepEqual(wire, { workspace_context: { kind: "routines", surface: "inline", ids: [U1, U2], selected: U2, as_of: new Date(NOW - 1000).toISOString() } });
  assert.deepEqual(JSON.parse(JSON.stringify({ message: "hi", ...wire })).workspace_context.ids, [U1, U2]);
  assert.deepEqual(workspaceContextField(hint(), { now: NOW, resume: { turn_id: "t", model: "m" } }), {});
  assert.deepEqual(workspaceContextField(hint(), { now: NOW, pendingRequestId: "r" }), {});
  assert.deepEqual(workspaceContextField(undefined), {});
  assert.deepEqual(workspaceContextField(hint({ ids: ["bad"] }), { now: NOW }), {});
  assert.deepEqual(workspaceContextField(hint({ as_of: new Date(NOW - WORKSPACE_HINT_TTL_MS - 1).toISOString() }), { now: NOW }), {});
});

test("the wiring: stream request, provider and message use the shared helpers", () => {
  const api = readFileSync(new URL("../src/api/conversations.ts", import.meta.url), "utf8");
  assert.match(api, /workspaceHint\?: WorkspaceHint\): Promise<string>/);
  assert.match(api, /\.\.\.workspaceContextField\(workspaceHint, \{ resume, pendingRequestId \}\)/);
  assert.match(api, /withCleanWorkspaceView\(withCleanQuotes\(m\)\)/);
  assert.match(api, /workspace_view\?: WorkspaceView/);
  const provider = readFileSync(new URL("../src/app/chat/ChatSessionProvider.tsx", import.meta.url), "utf8");
  assert.match(provider, /event\.event === "workspace_view"/);
  assert.match(provider, /\.\.\.\(workspaceView \? \{ workspace_view: workspaceView \} : \{\}\)/);
  assert.match(provider, /resume,quotes,workspaceHint\)/);
  assert.match(provider, /workspaceHintForSend\(\{ personal: getChatMode\(\) === "personal", interject, retry: Boolean\(base\), resume: Boolean\(resume\), card: Boolean\(pendingRequestId\)/);
  const message = readFileSync(new URL("../src/app/chat/Message.tsx", import.meta.url), "utf8");
  assert.match(message, /import \{ DeskInline \} from "\.\.\/desk\/Desk"/);
  assert.match(message, /<DeskInline kind=\{liveView\.kind\} viewId=/);
});
