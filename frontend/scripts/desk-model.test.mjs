import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { EMPTY_DESK, acceptHint, activeKey, chipInfo, deskReducer, formatAsOf, hintKey, isDeskKind, isLatest, liveEventKind, ownsLastAnswer, panelSignal, sameScope } from "../src/app/desk/desk-model.mjs";

const src = (name) => readFileSync(new URL(`../src/${name}`, import.meta.url), "utf8");
const scope = { botId: "bot-1", conversationId: "conv-1" };
const run = (actions, from = EMPTY_DESK) => actions.reduce((state, action) => deskReducer(state, { scope, ...action }), from);
const seen = (viewId, latest = true, kind = "routines") => ({ type: "inline-seen", viewId, kind, latest });
const inline = (viewId, kind = "routines") => ({ surface: "inline", viewId, kind });
const hint = (extra = {}) => ({ kind: "routines", surface: "inline", ids: ["a", "b", "c"], as_of: "2026-12-30T06:50:00Z", ...extra });

test("a restore leaves the newest inline card as the current reference; older cards mounting later (earlier history) do not take it", () => {
  let state = run([seen("t1"), seen("t2"), seen("t3")]);
  assert.deepEqual(state.active, inline("t3"));
  state = run([seen("t0", false)], state);
  assert.deepEqual(state.active, inline("t3"), "an older card prepended by 'load earlier' is not the reference");
});

test("a fresh answer's card takes over; ordinary newer answers (no action) and a remount of another card do not", () => {
  let state = run([seen("t1"), seen("t2")]);
  state = run([{ type: "activate", target: inline("t1"), selection: "x" }], state);
  assert.deepEqual(state.active, inline("t1"));
  assert.equal(state.selection, "x");
  state = run([seen("t2")], state);
  assert.deepEqual(state.active, inline("t1"), "t2 was seen already: remounting it is not a new answer");
  state = run([seen("t4")], state);
  assert.deepEqual(state.active, inline("t4"));
  assert.equal(state.selection, null);
});

test("an inline card never takes the reference from the panel", () => {
  let state = run([{ type: "panel", signal: "memory" }]);
  assert.deepEqual(state.active, { surface: "panel", kind: "memory" });
  state = run([seen("t9")], state);
  assert.deepEqual(state.active, { surface: "panel", kind: "memory" });
});

test("removing the chip dismisses the card until the reader uses it again; a card that is gone and comes back is the reference again", () => {
  let state = run([seen("t1"), { type: "dismiss" }]);
  assert.equal(state.active, null);
  state = run([{ type: "inline-gone", viewId: "t1" }, seen("t1")], state);
  assert.equal(state.active, null, "dismissed: a remount does not bring it back");
  state = run([seen("t2")], state);
  assert.deepEqual(state.active, inline("t2"), "a new answer's card is a new reference");
  state = run([{ type: "inline-gone", viewId: "t2" }, seen("t2")], state);
  assert.deepEqual(state.active, inline("t2"), "a restore that remounts the reference keeps it");
  state = run([{ type: "dismiss" }, { type: "activate", target: inline("t2") }], state);
  assert.deepEqual(state.active, inline("t2"));
});

test("expanding to the panel keeps the selection of the same view; switching the panel to another view drops it", () => {
  let state = run([seen("t1", true, "portfolio"), { type: "activate", target: inline("t1", "portfolio"), selection: "AAPL" }]);
  state = run([{ type: "expand", kind: "portfolio", from: inline("t1", "portfolio") }], state);
  assert.deepEqual(state.active, { surface: "panel", kind: "portfolio" });
  assert.equal(state.selection, "AAPL");
  state = run([{ type: "panel", signal: "portfolio" }], state);
  assert.equal(state.selection, "AAPL", "the panel signal that follows the expand changes nothing");
  state = run([{ type: "panel", signal: "memory" }], state);
  assert.deepEqual(state.active, { surface: "panel", kind: "memory" });
  assert.equal(state.selection, null);
  const other = run([seen("t2", true, "routines")]);
  assert.equal(run([{ type: "expand", kind: "memory", from: inline("t2", "routines") }], other).selection, null);
});

test("the panel is the reference only while it shows a view: closing, another tab or 概览 clear it", () => {
  const shown = run([{ type: "panel", signal: "routines" }]);
  assert.equal(run([{ type: "panel", signal: "closed" }], shown).active, null);
  assert.equal(run([{ type: "panel", signal: "away" }], shown).active, null);
  const withInline = run([seen("t1")]);
  assert.deepEqual(run([{ type: "panel", signal: "closed" }, { type: "panel", signal: "away" }], withInline).active, inline("t1"), "an inline reference outlives the panel");
});

test("带回对话 keeps the panel's context after the drawer closes, until the reader leaves for another tab, reopens it or removes the chip", () => {
  let state = run([{ type: "panel", signal: "routines" }, { type: "carry" }, { type: "panel", signal: "closed" }]);
  assert.deepEqual(state.active, { surface: "panel", kind: "routines" });
  assert.equal(state.carry, true);
  assert.equal(run([{ type: "panel", signal: "away" }], state).active, null);
  assert.equal(run([{ type: "dismiss" }], state).active, null);
  state = run([{ type: "panel", signal: "routines" }], state);
  assert.equal(state.carry, false, "the card is live again");
  assert.deepEqual(state.active, { surface: "panel", kind: "routines" });
  assert.equal(run([{ type: "carry" }]).carry, false, "nothing to bring back without the panel as the reference");
});

test("without 带回对话 a closed drawer clears the context", () => {
  assert.equal(run([{ type: "panel", signal: "memory" }, { type: "panel", signal: "closed" }]).active, null);
});

test("a change of bot or conversation starts over; a new conversation getting its id does not", () => {
  const before = run([seen("t1")]);
  assert.equal(deskReducer(before, { scope: { botId: "bot-2", conversationId: "conv-1" }, type: "panel", signal: "closed" }).active, null);
  assert.equal(deskReducer(before, { scope: { botId: "bot-1", conversationId: "conv-2" }, type: "panel", signal: "closed" }).active, null);
  assert.equal(deskReducer(before, { scope: { botId: "bot-1", conversationId: null }, type: "panel", signal: "closed" }).active, null);
  const fresh = deskReducer(EMPTY_DESK, { scope: { botId: "bot-1", conversationId: null }, ...seen("t1") });
  const named = deskReducer(fresh, { scope, type: "panel", signal: "closed" });
  assert.deepEqual(named.active, inline("t1"));
  assert.deepEqual(named.scope, scope);
  assert.equal(sameScope({ botId: null, conversationId: null }, { botId: null, conversationId: null }), true);
  assert.equal(sameScope({ botId: "a", conversationId: "x" }, { botId: "a", conversationId: null }), false);
});

test("the reducer returns the same state for a repeated action (no render loop)", () => {
  const state = run([seen("t1"), { type: "panel", signal: "closed" }]);
  assert.equal(deskReducer(state, { scope, ...seen("t1") }), state);
  assert.equal(deskReducer(state, { scope, type: "panel", signal: "closed" }), state);
  assert.equal(deskReducer(state, { scope, type: "activate", target: inline("t1") }), state);
  assert.equal(deskReducer(state, { scope, type: "carry" }), state);
  assert.equal(deskReducer(state, { scope, type: "inline-gone", viewId: "nobody" }), state);
  assert.equal(deskReducer(state, { scope, type: "inline-seen", viewId: "t1", kind: "bogus", latest: true }), state, "an unknown kind is ignored");
});

test("only the active view's hint counts, and a card that is gone cannot clear a brought-back context", () => {
  const panel = { surface: "panel", kind: "routines" };
  const state = { active: panel, carry: false, panelMounted: true };
  assert.equal(acceptHint(state, "panel", hint({ surface: "panel" })), "set");
  assert.equal(acceptHint(state, "panel", null), "clear");
  assert.equal(acceptHint(state, "inline:t1", hint()), "ignore", "a late hint of a card that is not active");
  assert.equal(acceptHint(state, "panel", hint({ surface: "panel", kind: "memory" })), "ignore", "the kind must be the active one's");
  assert.equal(acceptHint(state, "panel", hint({ surface: "inline" })), "ignore", "the surface must be the active one's");
  assert.equal(acceptHint({ active: null, carry: false, panelMounted: false }, "panel", hint({ surface: "panel" })), "ignore");
  assert.equal(acceptHint({ active: panel, carry: true, panelMounted: false }, "panel", null), "ignore");
  assert.equal(acceptHint({ active: panel, carry: true, panelMounted: true }, "panel", null), "clear");
  assert.equal(activeKey(inline("t1")), "inline:t1");
  assert.equal(activeKey(panel), "panel");
  assert.equal(activeKey(null), null);
});

test("what the panel shows: a view only for the owner, on a page with a workspace tab, open, on 工作区 and not on 概览", () => {
  const base = { open: true, tab: "workspace", view: "memory", hasWorkspace: true, owner: true };
  assert.equal(panelSignal(base), "memory");
  assert.equal(panelSignal({ ...base, view: "overview" }), "away");
  assert.equal(panelSignal({ ...base, tab: "sources" }), "away");
  assert.equal(panelSignal({ ...base, open: false }), "closed");
  assert.equal(panelSignal({ ...base, owner: false }), "closed");
  assert.equal(panelSignal({ ...base, hasWorkspace: false }), "closed");
});

test("a live panel event opens only for this owner and this bot, only for the three kinds, and only on a live turn", () => {
  const page = { botId: "bot-1", owner: true, hasWorkspace: true, live: true };
  assert.equal(liveEventKind({ kind: "portfolio", botId: "bot-1" }, page), "portfolio");
  assert.equal(liveEventKind({ kind: "portfolio", botId: "bot-2" }, page), null);
  assert.equal(liveEventKind({ kind: "portfolio", botId: null }, page), null);
  assert.equal(liveEventKind({ kind: "overview", botId: "bot-1" }, page), null);
  assert.equal(liveEventKind({ kind: "memory", botId: "bot-1" }, { ...page, owner: false }), null);
  assert.equal(liveEventKind({ kind: "memory", botId: "bot-1" }, { ...page, hasWorkspace: false }), null);
  assert.equal(liveEventKind({ kind: "memory", botId: "bot-1" }, { ...page, live: false }), null, "a restore or an archive never opens the panel");
  assert.equal(liveEventKind({ kind: "memory", botId: "bot-1" }, { botId: "bot-1", owner: true, hasWorkspace: true }), null, "not marked live: not live");
  assert.equal(liveEventKind(null, page), null);
  assert.equal(liveEventKind({ kind: "memory", botId: null }, { ...page, botId: null }), "memory", "a chat with no bot");
  assert.equal(isDeskKind("routines") && isDeskKind("portfolio") && isDeskKind("memory"), true);
  assert.equal(isDeskKind("page"), false);
});

test("the newest card is the one no other card follows in the document", () => {
  const FOLLOWING = 4;
  const at = (n) => ({ n, compareDocumentPosition(other) { return other.n > n ? FOLLOWING : 2; } });
  const [a, b, c] = [at(1), at(2), at(3)];
  assert.equal(isLatest(c, [a, b, c]), true);
  assert.equal(isLatest(b, [a, b, c]), false);
  assert.equal(isLatest(a, [a]), true);
});

test("the chip: kind, the selected row's number, the read time, live or brought back", () => {
  const active = { surface: "inline", viewId: "t1", kind: "routines" };
  const info = chipInfo({ active, hint: hint({ selected: "b" }), selection: "b", carry: false });
  assert.deepEqual({ ...info, asOf: Boolean(info.asOf) }, { kind: "routines", number: 2, asOf: true, live: true });
  assert.equal(chipInfo({ active, hint: hint(), selection: null, carry: false }).number, null);
  assert.equal(chipInfo({ active, hint: hint(), selection: "zzz", carry: false }).number, null, "a selection not in the visible ids has no number");
  assert.equal(chipInfo({ active, hint: hint(), selection: null, carry: true }).live, false);
  assert.equal(chipInfo({ active, hint: hint({ kind: "memory" }), selection: null, carry: false }), null);
  assert.equal(chipInfo({ active: null, hint: hint(), selection: null, carry: false }), null);
  assert.equal(formatAsOf("nope"), "");
  assert.equal(formatAsOf(undefined), "");
  assert.notEqual(hintKey(hint()), hintKey(hint({ ids: ["b", "a", "c"] })), "the order of the rows is part of the hint");
  assert.equal(hintKey(null), "");
});

test("the desk is wired into the chat page: provider under the panel's, chip above the composer, workspace button in the header, tab body through DeskPanel", () => {
  const page = src("app/chat/ChatPage.tsx");
  assert.ok(page.indexOf("<PanelProvider") < page.indexOf("<DeskProvider>") && page.indexOf("<DeskProvider>") < page.indexOf("<ChatPageBody"));
  assert.ok(page.indexOf("<Thread") < page.indexOf("<DeskIndicator />") && page.indexOf("<DeskIndicator />") < page.indexOf("<Composer"));
  assert.match(src("app/chat/ContextPanel.tsx"), /<DeskPanel>\{workspace\?\.\(wide\)\}<\/DeskPanel>/);
  const header = src("app/chat/ChatHeader.tsx");
  assert.match(header, /<DeskButton className=\{iconButton\} \/>/);
  assert.match(header, /data-testid="side-toggle"/, "the old toggle stays");
});

test("the desk keeps nothing in storage and sends no data to the hint", () => {
  const desk = src("app/desk/Desk.tsx"), model = src("app/desk/desk-model.mjs");
  for (const text of [desk, model]) assert.doesNotMatch(text, /localStorage|sessionStorage|indexedDB/);
  assert.match(desk, /export function DeskProvider/);
  assert.match(desk, /export function DeskInline/);
  assert.match(desk, /export function DeskPanel/);
  assert.match(desk, /export function DeskIndicator/);
  assert.match(desk, /publishWorkspaceHint\(botId, conversationId, hint\)/);
});

test("a restored old card is not the implicit reference when a newer ordinary assistant answer follows it", () => {
  const messages = [
    { role: "user", content: "q1", turn_id: "t1" }, { role: "assistant", content: "a1", turn_id: "t1", id: "m1" },
    { role: "user", content: "q2", turn_id: "t2" }, { role: "assistant", content: "a2 (no card)", turn_id: "t2", id: "m2" },
  ];
  assert.equal(ownsLastAnswer(messages, "t1"), false, "the card of the first answer, a newer one came after");
  assert.equal(ownsLastAnswer(messages, "m1"), false);
  assert.equal(ownsLastAnswer(messages, "t2"), true);
  assert.equal(ownsLastAnswer(messages, "m2"), true);
  assert.equal(ownsLastAnswer(messages, "m2:routines"), true, "a suffix after the message's name still names it");
  assert.equal(ownsLastAnswer(messages, "m2x"), false, "a prefix is not a name");
  assert.equal(ownsLastAnswer([...messages, { role: "tool", content: "r", turn_id: "t1" }], "t2"), true, "tool messages are not answers");
  assert.equal(ownsLastAnswer([...messages, { role: "user", content: "q3", turn_id: "t3" }], "t2"), true, "a user message after it is not an answer");
  assert.equal(ownsLastAnswer(messages, "nobody"), false, "an id of no message is not the last answer");
  assert.equal(ownsLastAnswer([{ role: "assistant", content: "x", answer_key: "k1" }], "k1"), true);
  assert.equal(ownsLastAnswer([{ role: "assistant", content: "x", client_key: "c1" }], "c1"), true);
  assert.equal(ownsLastAnswer([], "t1"), false);
  assert.equal(ownsLastAnswer(undefined, "t1"), false);
  assert.equal(ownsLastAnswer(messages, ""), false);
  // What Desk.tsx reports as `latest`, driven through the reducer: only a card of the real last answer becomes the reference, on a restore too.
  const latestFor = (viewId) => ownsLastAnswer(messages, viewId);
  assert.equal(run([seen("t1", latestFor("t1"))]).active, null);
  assert.deepEqual(run([seen("t2", latestFor("t2"))]).active, inline("t2"));
  // …and by hand a card can still be used, whatever its position.
  assert.deepEqual(run([seen("t1", latestFor("t1")), { type: "activate", target: inline("t1"), selection: "a" }]).active, inline("t1"));
});

test("an older card that is remounted after the reference was lost does not take it back unless it owns the last answer", () => {
  let state = run([seen("t2")]);
  state = run([{ type: "inline-gone", viewId: "t2" }], state);
  state = run([seen("t2", false)], state);
  assert.equal(state.active, null);
});

test("the read time is a clean 24-hour local time, not '02:57 PM'", () => {
  const stamp = "2026-12-30T06:57:00Z", local = new Date(stamp);
  const expected = `${String(local.getHours()).padStart(2, "0")}:${String(local.getMinutes()).padStart(2, "0")}`;
  assert.equal(formatAsOf(stamp), expected);
  assert.match(formatAsOf(stamp), /^([01]\d|2[0-3]):[0-5]\d$/);
  assert.doesNotMatch(formatAsOf("2026-12-30T14:57:00Z"), /[APap][Mm]/);
  assert.equal(formatAsOf(12345), "", "only a stamp text counts");
});

test("the desk is the personal owner's only: a verified session of a guest mode has none", () => {
  const desk = src("app/desk/Desk.tsx");
  assert.match(desk, /import \{ getChatMode \} from "\.\.\/\.\.\/api\/base"/);
  assert.match(desk, /const owner = c\.verified && getChatMode\(\) === "personal"/);
  assert.match(desk, /liveEventKind\([\s\S]*?live: liveTurn/, "the panel opens by itself on a live turn only");
  assert.match(desk, /liveTurn = c\.state === "sending" && !c\.restoring && !c\.archiveView/);
  assert.match(desk, /ownsLastAnswer\(messagesRef\.current, viewId\)/, "the seen registration reads the real last assistant message");
});

test("a personal chat with no bot has the workspace tab, an overview fallback and the same drawer", () => {
  const page = src("app/chat/ChatPage.tsx");
  assert.match(page, /import \{ getChatMode \} from "\.\.\/\.\.\/api\/base"/);
  assert.match(page, /const hasWorkspace = Boolean\(workspace\) \|\| getChatMode\(\) === "personal"/);
  assert.match(page, /<PanelProvider hasWorkspace=\{hasWorkspace\}>/);
  const desk = src("app/desk/Desk.tsx");
  assert.match(desk, /export function DeskPanel\(\{ children \}: \{ children\?: ReactNode \}\)/);
  assert.match(desk, /children \?\? <p data-testid="desk-overview-empty"/);
  assert.match(src("app/chat/PanelDrawer.tsx"), /<PanelTabs workspace=\{workspace\}/, "the phone drawer has the same tabs");
});

test("the workbench: no negative margin on the nav, no repeated heading above the card, 带回对话 shares the nav's row, no second active outline", () => {
  const desk = src("app/desk/Desk.tsx");
  assert.doesNotMatch(desk, /-mx-1/);
  assert.doesNotMatch(desk, /data-testid="desk-title"/, "the card carries its own title and 「实时」 label");
  const body = desk.slice(desk.indexOf("export function DeskPanel"), desk.indexOf("/** The compact chip"));
  assert.ok(body.indexOf('data-testid="desk-bring-back"') < body.indexOf("</nav>") + 400 && body.indexOf("</nav>") < body.indexOf('data-testid="desk-bring-back"'));
  assert.doesNotMatch(body, /<h2/);
  const inlineBody = desk.slice(desk.indexOf("export function DeskInline"), desk.indexOf("function PanelCard"));
  assert.doesNotMatch(inlineBody, /ring-1|ring-line-strong|data-\[active\]:ring/);
});

test("the chip says kind, live time and the selected row in one line, and its time is not locale 12-hour text", () => {
  const desk = src("app/desk/Desk.tsx");
  assert.match(desk, /info\.live \? t\("实时"\) : t\("读取于"\)/);
  assert.doesNotMatch(desk, /toLocaleTimeString/);
  assert.doesNotMatch(src("app/desk/desk-model.mjs"), /toLocaleTimeString/);
});

test("the header: 目录 keeps its height at lg, the name has room on a phone, and nothing is hidden", () => {
  const header = src("app/chat/ChatHeader.tsx");
  const outline = header.split("\n").find((line) => line.includes('data-testid="outline-button"')) ?? "";
  assert.match(outline, /lg:w-auto/, "iconButton's lg:size-9 would squash the labelled button");
  assert.match(outline, /whitespace-nowrap/);
  const side = header.split("\n").find((line) => line.includes('data-testid="side-toggle"')) ?? "";
  assert.match(side, /lg:w-auto/);
  assert.match(side, /whitespace-nowrap/);
  assert.match(header, /const iconButton = "[^"]*max-sm:size-9[^"]*max-sm:min-w-9/, "36px actions below 640px");
  assert.match(header, /<header [^>]*max-sm:gap-2[^>]*max-sm:px-3/);
  assert.match(header, /flex shrink-0 items-center gap-1 max-sm:gap-0/);
  for (const id of ["outline-button", "bookmarks-button", "about-chat", "history-search-button", "bot-settings", "side-toggle", "bot-switcher"]) assert.match(header, new RegExp(`data-testid="${id}"`));
  assert.match(header, /<DeskButton className=\{iconButton\} \/>/);
  // the avatar keeps its size and the switcher button its name and chevron
  assert.match(header, /BOT_AVATAR_SIZE\.title/);
  assert.match(header, /<span className="min-w-0 truncate">\{bot\.name\}<\/span><ChevronDown/);
});
