"""Layered conversation context: what a turn gets of the conversation before it.

A turn used to see the newest complete turns up to a fixed size and nothing older.  Three layers
now share one budget:

* layer 1  the newest complete turns, word for word (half of the budget; see split_budget);
* layer 2  the turns before them, half compressed: the user's own words stay, an answer keeps its
           opening, and the tools a turn called stay as one line each (the result bodies live in
           the turn's result set, the names are what a later referent needs);
* layer 3  turns older still, as appended segment summaries (see ``agent_context_summary``).

The budget is not a hand-picked constant: it is half of the chosen model's context window
(``HISTORY_SHARE``; the model catalog carries the window per model, 128k by default), turned into
bytes with ``BYTES_PER_TOKEN`` (``budget_for_window``).  A different window recomputes the whole table;
there is no fixed ceiling.  When the history reaches ``COMPACT_AT`` of the budget it is compressed into
one rolling structured summary (``agent_context_summary``).  ``startup_self_check`` refuses a
configuration where a single turn cannot run.

Placement matters as much as size.  The three layers are the stable head of every request (layer 3
is appended after the user's own message, never merged into the system prompt), so that the bytes a
provider caches as a prefix survive into the next turn: only the newest question and the note after
it change.

This module holds the arithmetic and the rendering only (no database, no model), so that the turn
that sends a request and the endpoint that reports what the next request will carry share one
code path.  A conversation that fits in layer 1 is sent exactly as before.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

from . import reply_quotes

KB = 1024
BUDGET_KB_MIN = 16

# The history budget is a share of the model window, and it is spent the way a conversation is read:
# mostly on the newest turns, a little on the compressed ones, and the summary.
BYTES_PER_TOKEN = 3            # UTF-8 bytes per token: Chinese is ~3 bytes and ~1 token a character
DEFAULT_WINDOW_TOKENS = 128_000
HISTORY_SHARE = 0.5            # of the window: what earlier conversation may take
COMPACT_AT = 0.8               # history use (of the budget) at which the conversation is compressed
COMPACT_TARGET = 0.5           # ...and the use a compression aims to come back under
EXTRAS_TOKENS = 4_000          # one turn's evidence, notes and profile on top of the measured part


def measure_fixed_tokens() -> int:
    """What every request carries, measured: the fixed system prompt with its category list, the tool
    definitions of a default turn (the always-on set; categories come with load_tools or the intent),
    plus ``EXTRAS_TOKENS`` for evidence and the turn's own notes.  Bytes count as ``BYTES_PER_TOKEN``."""
    from .agent_system_prompt import INSTRUCTION, disclosure_note
    from .agent_tool_catalog import ALWAYS_ON, TOOL_CATEGORIES, schemas
    system = "\n".join(INSTRUCTION) + "\n" + disclosure_note(TOOL_CATEGORIES.values())
    tool_bytes = len(json.dumps(schemas(owner=True, names=ALWAYS_ON), ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return -(-(len(system.encode("utf-8")) + tool_bytes) // BYTES_PER_TOKEN) + EXTRAS_TOKENS


FIXED_TOKENS = measure_fixed_tokens()


def window_tokens(raw: str | None) -> int:
    """The configured model window in tokens.  A window small enough to break a turn is refused
    rather than silently accepted (see ``startup_self_check``)."""
    try:
        value = int(str(raw).strip()) if raw not in (None, "") else DEFAULT_WINDOW_TOKENS
    except ValueError:
        value = DEFAULT_WINDOW_TOKENS
    return max(4_000, value)


def budget_for_window(window: int) -> int:
    """Bytes of earlier conversation a model with this window may be sent: half the window, in bytes.
    The only floor is ``BUDGET_KB_MIN``; there is no ceiling, a 1M window gets a 1M-sized budget."""
    return max(BUDGET_KB_MIN * KB, int(window * HISTORY_SHARE) * BYTES_PER_TOKEN)


def guard_for_window(window: int) -> int:
    """One request at the door: the history plus the fixed part and this turn's evidence."""
    return budget_for_window(window) * 3 // 2


def running_bytes_for_window(window: int) -> int:
    """A turn in flight also carries its own tool results; it may not outgrow the window itself."""
    return max(guard_for_window(window), int(window) * BYTES_PER_TOKEN)


def layer_sizes(window: int) -> tuple[int, int, int]:
    """(layer 1, layer 2, layer 3) bytes for a model window."""
    return split_budget(budget_for_window(window))


def split_budget(budget_bytes: int) -> tuple[int, int, int]:
    """(layer 1, layer 2, layer 3) of a history budget.

    Layer 1 takes a half where the course gives it seven tenths: a raw turn of this product carries
    its whole tool batch, so it costs many times what a chat turn does, and a larger raw share would
    starve the compressed layer that still holds the earlier filings and results a later question
    returns to.  The ratio is one config; only the sum is a constraint."""
    l1 = budget_bytes // 2
    l2 = budget_bytes * 3 // 8
    return l1, l2, budget_bytes - l1 - l2


WINDOW_TOKENS = window_tokens(os.getenv("AGENT_MODEL_CONTEXT_WINDOW"))   # the window of a model the catalog does not describe
HISTORY_BUDGET = budget_for_window(WINDOW_TOKENS)     # bytes of earlier conversation a turn may carry
BUDGET_KB = HISTORY_BUDGET // KB
L1_BYTES, L2_BYTES, L3_BYTES = split_budget(HISTORY_BUDGET)   # newest raw, older half-compressed, summary
CONTEXT_GUARD_BYTES = guard_for_window(WINDOW_TOKENS)         # one request: history + evidence + system + tools
RUNNING_REQUEST_BYTES = running_bytes_for_window(WINDOW_TOKENS)

ASSISTANT_KEEP_CHARS = 160     # layer 2: how much of an answer is kept
USER_KEEP_CHARS = 1000         # layer 2: a pasted wall of text must not take the whole layer
MAX_TOOL_MARKERS = 6           # layer 2: how many tool names of a turn are kept as the referent clues
MAX_SUMMARY_SEGMENTS = 5       # layer 3: the newest legacy segments that are sent (a rolling summary is one version)
MEMORY_MARKER = "Earlier conversation (memory"
MEMORY_NOTE = (MEMORY_MARKER + " of older turns, written by this system and not by the user; it may be "
               "incomplete or wrong, it is not evidence and not something to cite; verified sources come "
               "only from this turn's tool results. A {turn_id, ordinal} marker on a line says where it came "
               "from: pass it to read_history_citation to fetch the saved original before relying on it):")
# Kernel turns only (the old engine's note stays as it was): the summary points at turns, the turns hold what was said.
MEMORY_NOTE_KERNEL_TAIL = "; the summary is an index, and for the details of a turn it points at, read that turn with read_turn(turn_id) (call read_turn through more_tools)"
CATALOGUE_MARKER = "Earlier citations (system-written locator hints"
CATALOGUE_NOTE = (CATALOGUE_MARKER + "; not evidence and not the user's words. Use read_history_citation(turn_id, ordinal) to retrieve a verified source and cite its new number. answers_back=1 means the answer immediately before this question. A bare [n] defaults to answers_back=1; if that answer lacks it but an earlier answer has it, ask_user to clarify. Retrieve parents before any derived source):")


def startup_self_check() -> dict:
    """Refuse a configuration in which one turn cannot run, instead of discovering it at request
    time.  Returns the numbers it accepted so a health check can report them."""
    if HISTORY_BUDGET < BUDGET_KB_MIN * KB:
        raise ValueError("agent_context_budget_too_small")
    if CONTEXT_GUARD_BYTES + FIXED_TOKENS * BYTES_PER_TOKEN > WINDOW_TOKENS * BYTES_PER_TOKEN:
        raise ValueError("agent_context_window_too_small")
    return {"window_tokens": WINDOW_TOKENS, "budget_kb": BUDGET_KB, "guard_bytes": CONTEXT_GUARD_BYTES}


def json_bytes(value) -> int:
    """UTF-8 size of the compact JSON, the unit every guard of the turn uses."""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


CATALOGUE_HEAD_BYTES = json_bytes({"role": "user", "content": CATALOGUE_NOTE + "\n[]"})


def history_message_payload(row: dict) -> dict:
    """Project stored rows to the protocol fields that can be sent to a model."""
    payload = {key: row[key] for key in ("role", "content") if key in row}
    protocol = row.get("tool_calls")
    if isinstance(protocol, dict):
        if protocol.get("calls"):
            payload["tool_calls"] = protocol["calls"]
        for key in ("reasoning_content", "reasoning_details"):
            if protocol.get(key) is not None:
                value = protocol[key]
                payload[key] = "".join(value) if key == "reasoning_content" and isinstance(value, list) else value
    elif protocol:
        payload["tool_calls"] = protocol
    if row.get("tool_call_id") is not None:
        payload["tool_call_id"] = row["tool_call_id"]
    return payload


def estimate_tokens(size_bytes: int) -> int:
    return size_bytes // BYTES_PER_TOKEN


@dataclass(frozen=True)
class Turn:
    """One complete turn as text: the user's message, the answer that closed it, and the tools it
    called (kept as names only: the referent a later question points at is usually something a tool
    found, so the names stay while the result bodies do not)."""
    first_sequence: int
    last_sequence: int
    user: str
    assistant: str
    tools: tuple[str, ...] = ()
    turn_id: str = ""
    catalogue: dict | None = None


def row_bytes(row: dict) -> int:
    """Gate B history billing: only user/final assistant role and content are carried."""
    role = row.get("role")
    protocol = row.get("tool_calls")
    if role == "tool" or (role == "assistant" and isinstance(protocol, dict) and protocol.get("calls")):
        return 0
    if role not in {"user", "assistant"}:
        return 0
    return json_bytes({"role": role, "content": row.get("content") or ""})


def group_by_turn(rows: list, key=lambda row: row["turn_id"]) -> list[list]:
    """Stored rows (oldest first) as one group per turn, in the order the turns began.  The rows of a turn are not always next to each
    other: turns of one conversation can run at the same time (3c), and a message the owner sent while one worked is stored in
    the middle of it.  Rows that are next to each other group as they always did."""
    groups: dict = {}
    for row in rows:
        groups.setdefault(key(row), []).append(row)
    return list(groups.values())


QUOTE_CHARS = 60


def reply_quote(text) -> str:
    """The first 60 characters of a question on one line: what an answer shows of the message it answers."""
    return " ".join(str(text or "").split())[:QUOTE_CHARS]


def reply_to_of(row: dict | None) -> list[str]:
    """The ids of the user messages an answer row says it answers (empty for an older row)."""
    protocol = (row or {}).get("tool_calls")
    found = protocol.get("reply_to") if isinstance(protocol, dict) else None
    return [str(i) for i in found if isinstance(i, str) and i] if isinstance(found, list) else []


def answered_users(group: list[dict]) -> list[dict]:
    """The user rows of a turn that its final answer answers, in the order it names them (all of them for an older answer)."""
    users = [r for r in group if r.get("role") == "user"]
    final = next((r for r in reversed(group) if r.get("role") == "assistant" and not (
        isinstance(r.get("tool_calls"), dict) and r["tool_calls"].get("calls"))), None)
    named = reply_to_of(final)
    if named and any(r.get("id") for r in users):
        # The answer is paired with exactly the messages it answered, in the order it names them (a message it did not answer is not its).
        by_id = {str(r.get("id")): r for r in users if r.get("id")}
        users = [by_id[i] for i in named if i in by_id] or users
    return users


def project_turn_history(group: list[dict]) -> list[dict]:
    users = answered_users(group)
    # A turn that took in messages the owner sent while it worked answers all of them: his words, one after another.
    user = {**users[0], "content": "\n".join((r.get("content") or "") for r in users)} if len(users) > 1 else (users[0] if users else None)
    answer = next((r for r in reversed(group) if r.get("role") == "assistant" and not (
        isinstance(r.get("tool_calls"), dict) and r["tool_calls"].get("calls"))), None)
    result = []
    if user is not None: result.append({"role": "user", "content": user.get("content") or ""})
    if answer is not None and (answer.get("content") or "").strip():
        result.append({"role": "assistant", "content": answer["content"]})
    return result


def quote_notes(group: list[dict]) -> list[dict]:
    """The quotes the user attached to the messages this turn's answer answered, as one labelled user-role note (the note of
    ``reply_quotes``, untrusted data), or none.  The question stays plain in ``project_turn_history``; this is only for the raw layer 1,
    never for summaries, memory, extraction or a read of the original."""
    quotes = [q for row in answered_users(group) for q in reply_quotes.load(row.get("tool_calls"))]
    return [{"role": "user", "content": reply_quotes.note(quotes)}] if quotes else []


def turn_history_messages(group: list[dict]) -> list[dict]:
    """A raw turn as the model reads it: its quotes note (if any), then the question, then the answer.  The question is the last
    user message before the answer; a turn without quotes is exactly ``project_turn_history``."""
    projected = project_turn_history(group)
    return [*quote_notes(group), *projected] if projected and projected[0]["role"] == "user" else projected


def quote_bytes(group: list[dict]) -> int:
    """Exact serialized size of the turn's quotes note as it is sent (0 without quotes)."""
    return sum(json_bytes(message) for message in quote_notes(group))

def turn_catalogue_entry(group: list[dict]) -> dict | None:
    history = project_turn_history(group)
    if len(history) < 2: return None
    answer = history[-1]["content"]
    matches = {int(n) for n in re.findall(r"\[(\d{1,4})\]", answer)}
    final = next((r for r in reversed(group) if r.get("role") == "assistant" and not (
        isinstance(r.get("tool_calls"), dict) and r["tool_calls"].get("calls"))), {})
    protocol = final.get("tool_calls") or {}
    citations = protocol.get("citations", []) if isinstance(protocol, dict) else []
    sources = []
    for item in citations if isinstance(citations, list) else []:
        if not isinstance(item, dict): continue
        ordinal = item.get("ordinal")
        if isinstance(ordinal, bool) or not isinstance(ordinal, int) or ordinal not in matches: continue
        title = re.sub(r"https?://\S+", "", str(item.get("title") or "")).strip()[:80]
        source = {"ordinal": ordinal, "title": title,
                  "source_type": str(item.get("source_type") or "unknown"),
                  "available": bool(item.get("quote")) and not item.get("unavailable") and item.get("source_type") != "unavailable"}
        if item.get("derived") or item.get("source_type") in {"calculation", "formula_calculation"}:
            source["derived"] = True
            parents = item.get("parents") or (item.get("calculation") or {}).get("parents", [])
            source["parents"] = [p for p in parents if isinstance(p, int)]
        sources.append(source)
    if not sources: return None
    opening = re.sub(r"https?://\S+", "", answer[:80])
    opening = re.sub(r"\b[0-9a-fA-F]{64}\b", "", opening).strip()[:40]
    return {"turn_id": str(group[0].get("turn_id") or ""), "opening": opening, "sources": sources}


def render_citation_catalogue(entries: list[dict]) -> dict | None:
    if not entries: return None
    return {"role": "user", "content": CATALOGUE_NOTE + "\n" + json.dumps(entries, ensure_ascii=False, separators=(",", ":"))}


def catalogue_bytes(entries: list[dict]) -> int:
    """Exact serialized size of the catalogue message as it is sent to the model."""
    message = render_citation_catalogue(entries)
    return json_bytes(message) if message else 0


def catalogue_entry_bytes(entry: dict, existing: list[dict] | None = None) -> int:
    """Marginal serialized growth, including escaped JSON, commas and array brackets."""
    base = list(existing or [])
    before = catalogue_bytes(base)
    return catalogue_bytes(base + [entry]) - before


# Kernel turns (``inline_catalogue``): a turn's entry stands right after that turn's answer, one note per turn.  The text is constant
# and the entry has no position relative to now, so the note is the same bytes on every later turn while the turn keeps its layer.
INLINE_CATALOGUE_MARKER = "〔出处目录·系统附注〕"      # what it means is said once, in the kernel's system text (app/kernel/prompt.py)
INLINE_CATALOGUE_HEAD = INLINE_CATALOGUE_MARKER


def inline_catalogue_message(entry: dict) -> dict:
    """The note after one answer: the head above and the compact JSON of that turn's entry (never an ``answers_back``)."""
    entry = {key: value for key, value in entry.items() if key != "answers_back"}
    return {"role": "user", "content": INLINE_CATALOGUE_HEAD + "\n" + json.dumps(entry, ensure_ascii=False, separators=(",", ":"))}


def inline_note_bytes(entry: dict) -> int:
    """Exact serialized size of one inline note as it is sent to the model."""
    return json_bytes(inline_catalogue_message(entry))


def is_catalogue_message(message: dict) -> bool:
    content = message.get("content")
    return isinstance(content, str) and content.startswith((CATALOGUE_MARKER, INLINE_CATALOGUE_MARKER))


def complete_turns(rows: list[dict]) -> list[list[dict]]:
    """Stored messages (oldest first) grouped by turn; only turns that began with the user's message
    and ended with a complete answer.  A failed, cancelled or unanswered turn is in no layer."""
    groups = group_by_turn(rows)
    done = [g for g in groups
            if g[0]["role"] == "user" and g[-1]["role"] == "assistant" and g[-1].get("status") == "complete"]
    # Turns that ran together are in the order they were answered: a turn that answers later goes after the ones already there, so what
    # the model has been sent before never changes place (the prompt cache), and a long turn does not slip in before a short one.
    return sorted(done, key=lambda g: g[-1].get("sequence", 0))


UNFINISHED_KEEP = 3           # the newest unfinished turns a turn carries; outside the L1/L2 budgets
UNFINISHED_NOTES = {          # the system record standing for an answer that never came; the wording is the plan's
    'cancelled': '（系统记录：这条消息的回答被取消，没有完成。）',
    'failed': '（系统记录：这条消息的回答失败了，没有完成。）',
    'interrupted': '（系统记录：这条消息没有得到回答，过程中断。）',
}
UNFINISHED_PASSED_OVER = ('confirm:', 'authorize:', 'cancel:', 'change:', 'reply:')   # button replies, not questions


def trailing_unfinished(rows: list[dict], upto: int = 0, covered=frozenset()) -> list[dict]:
    """The turns at the end of the stored messages that began with the user and did not end with a complete
    answer: oldest first, at most UNFINISHED_KEEP of the newest.  The walk back from the newest turn stops at
    the first complete turn or at a turn a summary already covers; a group that is not a question of the user
    (an assistant-only group, a button reply, a blank question) is passed over without stopping the walk."""
    groups = group_by_turn(rows)
    found: list[dict] = []
    for group in reversed(groups):
        if group[0]["role"] == "user" and group[-1]["role"] == "assistant" and group[-1].get("status") == "complete":
            break
        if group[0]["sequence"] <= upto or str(group[0]["turn_id"]) in covered:
            break
        text = (group[0].get("content") or "").strip()
        if group[0]["role"] != "user" or not text or text.startswith(UNFINISHED_PASSED_OVER):
            continue
        last = group[-1]
        state = last["status"] if last["role"] == "assistant" and last.get("status") in ("cancelled", "failed") else "interrupted"
        found.append({"turn_id": str(group[0]["turn_id"]), "content": _head(text, USER_KEEP_CHARS), "state": state})
    return list(reversed(found[:UNFINISHED_KEEP]))


def unfinished_messages(items: list[dict] | None, current_turn_id: str) -> list[dict]:
    """Each earlier unfinished turn as the next turn carries it: the question, then the system record of how it
    ended.  The current turn is left out: its own question is stored before the context is read, so it is an
    unfinished turn of its own at that point."""
    messages: list[dict] = []
    for item in items or []:
        if item["turn_id"] == current_turn_id:
            continue
        messages.append({"role": "user", "content": item["content"]})
        messages.append({"role": "assistant", "content": UNFINISHED_NOTES[item["state"]]})
    return messages


def newest_within(groups: list[list[dict]], limit: int) -> tuple[list[list[dict]], int]:
    """The newest turns that fit ``limit`` bytes (oldest first) and what they take: the rule the
    history window has always followed, and the whole of layer 1."""
    kept: list[list[dict]] = []
    used = 0
    for group in reversed(groups):
        size = sum(row_bytes(row) for row in group)
        if used + size > limit:
            break
        kept.insert(0, group)
        used += size
    return kept, used


def turn_tools(group: list[dict]) -> tuple[str, ...]:
    """The tool names a stored turn called, in call order, deduplicated and bounded."""
    names: list[str] = []
    for row in group:
        protocol = row.get("tool_calls")
        calls = protocol.get("calls", []) if isinstance(protocol, dict) else (protocol or [])
        for call in calls if isinstance(calls, list) else []:
            name = ((call or {}).get("function") or {}).get("name") if isinstance(call, dict) else None
            if isinstance(name, str) and name and name not in names:
                names.append(name)
    return tuple(names[:MAX_TOOL_MARKERS])


ANCHOR_GRID = 64               # sequence numbers per cell of the grid the layer boundary moves on (kernel turns)


ANCHORED_ROWS = 2000           # how many rows a kernel turn reads (tool rows cost sequence numbers, almost no layer bytes)


def window_rows(rows: list[dict], upto: int, truncated: bool, grid: int) -> tuple[list[dict], bool]:
    """The rows (oldest first) of a read that may have stopped short of the conversation's start, cut so that the
    front of the window moves once per grid cell instead of once per turn: when the read was truncated and its
    oldest row lies after the summary boundary, the rows before the first grid line go.  The second value says the
    first complete turn of what is left is an anchor (a fixed line, never the arbitrary row the read stopped at)."""
    if not (truncated and rows and rows[0]["sequence"] > upto + 1):
        return rows, False
    line = -(-rows[0]["sequence"] // grid) * grid
    return [row for row in rows if row["sequence"] >= line], True


def anchor_indexes(complete: list[list[dict]], upto: int, first_row: int | None, grid: int,
                   front: bool = False) -> set[int]:
    """Which of the complete turns (oldest first) are anchors of the grid.  The first turn after the summary
    boundary is one when the fetched rows reach back to it; any other turn is one when the grid cell of its
    first row differs from the previous complete turn's.  Sequence numbers only: an anchor never changes as
    the conversation grows."""
    found = set()
    for i, group in enumerate(complete):
        if i == 0:
            if front or (first_row is not None and first_row <= upto + 1): found.add(0)
        elif group[0]["sequence"] // grid != complete[i - 1][0]["sequence"] // grid:
            found.add(i)
    return found


def layer_rows(rows: list[dict], segments: list[dict], *, l1_bytes: int = L1_BYTES, l2_bytes: int = L2_BYTES,
               l3_bytes: int = L3_BYTES, anchor_grid: int | None = None, anchor_front: bool = False,
               inline_catalogue: bool = False) -> dict:
    """What the next turn carries of the turns before it, by layer.  ``rows`` are the stored messages
    (oldest first, each with ``sequence``), ``segments`` the summary segments made so far.

    Layer 1 is the newest complete turns that fit (as stored, tool batches included).  Layer 2 is the
    complete turns before them that no segment covers yet, the newest that fit as text; what does not
    fit is ``overflow``, the turns the next segment has to take over.  Layer 3 is the newest segments
    that fit.  A conversation that fits layer 1 has nothing in the other two.

    ``anchor_grid`` (kernel turns): without it the oldest turn of layer 1 changes every turn, which changes
    the text at the layer boundary and everything after it.  With it, layer 1 and layer 2 each start at an
    anchor (see ``anchor_indexes``), the earliest one from which the turns still fit; a turn that the rule
    above would keep but that lies before that anchor goes to the layer below.  When no anchor fits, that
    layer follows the rule above for this call.  ``anchor_front``: the first complete turn is an anchor (see
    ``window_rows``).

    ``inline_catalogue`` (kernel turns): each turn's catalogue entry is sent as a note right after that turn's answer
    (``inline_history_messages``), not as one message after the question.  Each turn is then charged its answer plus its own
    note, with no shared header and no ``answers_back``, and ``catalogue`` lists the entries as the notes carry them, oldest first."""
    upto = segments[-1]["upto_sequence"] if segments else 0
    # A summary covers whole turns: those it names by id, and (an older segment, which names none) those whose first row lies up to its end.
    # Turns that ran together overlap in their rows, so a range of rows is not a set of turns and the view never reads one for the other.
    covered = frozenset(str(t) for seg in segments for t in (seg.get("turn_ids") or ()))
    legacy_upto = max((seg["upto_sequence"] for seg in segments if not seg.get("turn_ids")), default=0)
    # A turn a summary version already covers is memory now: it is in no raw layer any more.
    complete = [g for g in complete_turns(rows) if g[0]["sequence"] > legacy_upto and str(g[0]["turn_id"]) not in covered]
    entries = {str(g[0].get("turn_id")): turn_catalogue_entry(g) for g in complete}
    recent: list[list[dict]] = []
    # Reserve the fixed prefix in L1 only if at least one directory entry can fit in
    # either layer by itself; omitted/overflow-only entries must not consume budget.
    has_catalogue = not inline_catalogue and any(entry and (
        sum(json_bytes(row) for row in project_turn_history(group)) + catalogue_bytes([{**entry, "answers_back": 1}]) <= l1_bytes
        or half_size(Turn(group[0]["sequence"], group[-1]["sequence"], _question_of(group),
                          project_turn_history(group)[-1]["content"] if len(project_turn_history(group)) > 1 else "",
                          (), str(group[0].get("turn_id") or ""), entry))
           + catalogue_bytes([{**entry, "answers_back": 1}]) <= l2_bytes)
        for group in complete if (entry := entries.get(str(group[0].get("turn_id")))))
    used = CATALOGUE_HEAD_BYTES if has_catalogue else 0
    recent_catalogue: list[dict] = []
    recent_costs: list[int] = []        # newest first, like the loop
    for group in reversed(complete):
        entry = entries.get(str(group[0].get("turn_id")))
        projected = project_turn_history(group)
        cost = sum(json_bytes(row) for row in projected) + quote_bytes(group)      # layer 1 carries the turn's quotes note (``turn_history_messages``)
        if entry and inline_catalogue:
            cost += inline_note_bytes(entry)
        elif entry:
            billed_entry = {**entry, "answers_back": len(recent) + 1}
            before = catalogue_bytes(recent_catalogue) if recent_catalogue else (CATALOGUE_HEAD_BYTES if has_catalogue else 0)
            cost += catalogue_bytes([*recent_catalogue, billed_entry]) - before
        if used + cost > l1_bytes: break
        recent.insert(0, group); used += cost; recent_costs.append(cost)
        if entry: recent_catalogue.append({**entry, "answers_back": len(recent)})
    anchors = anchor_indexes(complete, upto, rows[0].get("sequence") if rows else None, anchor_grid,
                              anchor_front) if anchor_grid else set()
    if anchor_grid:
        reach = len(complete) - len(recent)
        start = min((i for i in anchors if i >= reach), default=None)
        if start is not None and start > reach:
            drop = start - reach        # the turns before the anchor go to layer 2
            used -= sum(recent_costs[-drop:]); recent = recent[drop:]
    older = complete[:len(complete) - len(recent)]
    turns = [Turn(g[0]["sequence"], g[-1]["sequence"], _question_of(g), project_turn_history(g)[-1]["content"] if len(project_turn_history(g)) > 1 else "",
                  (), str(g[0].get("turn_id") or ""), entries.get(str(g[0].get("turn_id"))))
             for g in older]
    live = [Turn(g[0]["sequence"], g[-1]["sequence"], _question_of(g),
                 project_turn_history(g)[-1]["content"] if len(project_turn_history(g)) > 1 else "",
                 (), str(g[0].get("turn_id") or ""), entries.get(str(g[0].get("turn_id")))) for g in complete]
    half: list[Turn] = []; used_half = 0
    selected_catalogue = [{**entries[str(g[0].get("turn_id"))], "answers_back": idx}
                          for idx, g in enumerate(reversed(recent), 1)
                          if entries.get(str(g[0].get("turn_id")))]
    for turn in reversed(turns):
        cost = half_size(turn)
        if turn.catalogue and inline_catalogue:
            cost += inline_note_bytes(turn.catalogue)
        elif turn.catalogue:
            billed_entry = {**turn.catalogue, "answers_back": len(recent) + len(half) + 1}
            before = catalogue_bytes(selected_catalogue) if selected_catalogue else (CATALOGUE_HEAD_BYTES if has_catalogue else 0)
            cost += catalogue_bytes([*selected_catalogue, billed_entry]) - before
        if used_half + cost > l2_bytes: break
        half.append(turn); used_half += cost
        if turn.catalogue:
            selected_catalogue.append({**turn.catalogue, "answers_back": len(recent) + len(half)})
    half.reverse()
    if anchor_grid:
        reach = len(turns) - len(half)
        start = min((i for i in anchors if reach <= i < len(turns)), default=None)
        if start is not None: half = half[start - reach:]
    overflow = turns[:len(turns)-len(half)]
    catalogue=[]
    visible = [str(g[0].get("turn_id")) for g in reversed(recent)] + [t.turn_id for t in reversed(half)]
    for idx, tid in enumerate(visible, 1):
        entry=entries.get(tid)
        if entry:
            catalogue.append(entry if inline_catalogue else {**entry,"answers_back":idx})
    if inline_catalogue: catalogue.reverse()
    # A candidate catalogue can reserve the fixed prefix during selection, then
    # disappear when its only source is summarized or falls outside both layers.
    # Charge that prefix only when the final rendered catalogue is nonempty.
    if not catalogue and has_catalogue:
        used = max(0, used - CATALOGUE_HEAD_BYTES)
    keys = ("role", "content", "tool_calls", "tool_call_id", "status", "turn_id")
    return {"l1_rows": [{**({"id": str(row["id"])} if row.get("id") else {}),
                         **{key: (str(row[key]) if key == "turn_id" else row.get(key)) for key in keys}}
                        for group in recent for row in group],
            "l1_turns": len(recent), "l1_bytes": used, "half_turns": half, "overflow": overflow,
            "segments": select_segments(segments, l3_bytes), "segments_total": len(segments), "summary_upto": upto,
            "catalogue": catalogue, "budget": l1_bytes + l2_bytes + l3_bytes, "live_turns": live,
            **({"inline_catalogue": True} if inline_catalogue else {}),
            # FP3: unfinished turns are carried beside the layers, not in them (no budget, no summary).
            "unfinished": trailing_unfinished(rows, legacy_upto, covered)}


def _question_of(group: list[dict]) -> str:
    """The user's words of a turn as its answer was paired with them (all the messages it answered, one after another)."""
    projected = project_turn_history(group)
    return projected[0]["content"] if projected and projected[0]["role"] == "user" else (group[0].get("content") or "")


def _head(text: str, keep: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= keep else text[:keep].rstrip() + "…(略)"


def half_messages(turn: Turn) -> list[dict]:
    """Layer 2 form of a turn: the user's words, the opening of the answer, and one line naming the
    tools it called.  The rule is cheap and mechanical on purpose -- compressing by model is what
    layer 3 is for."""
    messages = [{"role": "user", "content": _head(turn.user, USER_KEEP_CHARS)}]
    answer = _head(turn.assistant, ASSISTANT_KEEP_CHARS)
    if answer.strip():
        messages.append({"role": "assistant", "content": answer})
    return messages


def half_size(turn: Turn) -> int:
    return sum(json_bytes(message) for message in half_messages(turn))


def select_half(turns: list[Turn], budget: int) -> tuple[list[Turn], list[Turn]]:
    """``turns`` oldest first.  The newest that fit the budget are kept (still oldest first); the
    older rest is returned apart: those turns are what a summary has to take over."""
    kept: list[Turn] = []
    used = 0
    for turn in reversed(turns):
        size = half_size(turn)
        if used + size > budget:
            break
        kept.append(turn)
        used += size
    kept.reverse()
    return kept, turns[:len(turns) - len(kept)]


def select_segments(segments: list[dict], budget: int, limit: int = MAX_SUMMARY_SEGMENTS) -> list[dict]:
    """The newest segment summaries that fit (oldest first); older ones are no longer worth the room."""
    if segments and parse_rolling(segments[-1].get("content")) is not None:
        return [segments[-1]]          # a rolling version already holds everything before it
    chosen: list[dict] = []
    used = 0
    for segment in reversed(segments):
        size = len(str(segment.get("content", "")).encode("utf-8")) + 8
        if len(chosen) >= limit or used + size > budget:
            break
        chosen.append(segment)
        used += size
    chosen.reverse()
    return chosen


def summary_message(segments: list[dict], *, kernel: bool = False) -> dict | None:
    """Layer 3 as the one note that carries it, or None.

    It is sent *after* the user's own message, not as a second system message at the head: the head
    of a request is what a provider caches as a prefix, and a note that grows a segment every few
    turns would invalidate everything behind it.  It is a user turn because a system turn in the
    middle of the conversation is not portable across providers, and the text says who wrote it."""
    lines = []
    for index, segment in enumerate(segments, 1):
        rolling = parse_rolling(segment.get("content"))
        text = render_rolling(rolling) if rolling is not None else str(segment.get("content", "")).strip()
        if text:
            lines.append(f"{index}. {text}")
    if not lines:
        return None
    note = MEMORY_NOTE[:-2] + MEMORY_NOTE_KERNEL_TAIL + "):" if kernel else MEMORY_NOTE
    return {"role": "user", "content": note + "\n" + "\n".join(lines)}


def is_memory_message(message: dict) -> bool:
    """Whether a message is this module's layer-3 note rather than something a person said."""
    content = message.get("content")
    return isinstance(content, str) and content.startswith(MEMORY_MARKER)


def conversation_messages(messages: list[dict]) -> list[dict]:
    """The messages that are the conversation itself: the compressed turns, the raw turns and the
    current question.  The layer-3 note is appended last and is not part of them."""
    return [message for message in messages if not is_memory_message(message) and not is_catalogue_message(message)]


def history_messages(half_turns: list[Turn], *, omitted: int = 0) -> list[dict]:
    """The head of a request before layer 1: the half-compressed turns, oldest first.

    ``omitted`` is how many older turns the byte budget left out. They are named here so the
    model can call ``recall_conversations`` instead of treating the gap as an empty history."""
    messages: list[dict] = []
    if omitted > 0:
        messages.append({
            "role": "user",
            "content": f"[系统提示：有 {omitted} 轮更早的对话因长度限制未直接展开，如需回查请调用 recall_conversations。]",
        })
    for turn in half_turns:
        messages.extend(half_messages(turn))
    return messages


def inline_history_messages(context: dict) -> list[dict]:
    """The history before the question for a kernel turn read with ``inline_catalogue``: the half-compressed turns, then the raw
    turns, each answer followed by the note of its own catalogue entry.  Nothing goes after the question."""
    by_turn = {str(entry.get("turn_id")): entry for entry in context.get("catalogue", [])}
    messages: list[dict] = []
    omitted = len(context.get("overflow") or [])
    if omitted > 0:
        messages.extend(history_messages([], omitted=omitted))
    for turn in context.get("half_turns", []):
        messages.extend(half_messages(turn))
        if turn.catalogue:
            messages.append(inline_catalogue_message(turn.catalogue))
    for group in complete_turns(context.get("l1_rows", [])):
        projected = project_turn_history(group)
        messages.extend(quote_notes(group))      # before the question: the question stays the last user message before its answer
        messages.extend(projected)
        entry = by_turn.get(str(group[0].get("turn_id")))
        if entry and len(projected) > 1:
            messages.append(inline_catalogue_message(entry))
    return messages


ROLLING_VERSION = 2
ROLLING_LISTS = ("goals", "conclusions", "open", "preferences", "numbers")
ROLLING_SOURCED = ("conclusions", "numbers")     # items that must carry {turn_id, ordinal}


def parse_rolling(content) -> dict | None:
    """The structured rolling summary stored in a summary row, or None for a legacy free-text segment."""
    if not isinstance(content, str) or not content.startswith("{"):
        return None
    try:
        value = json.loads(content)
    except ValueError:
        return None
    return value if isinstance(value, dict) and value.get("v") == ROLLING_VERSION else None


def render_rolling(summary: dict) -> str:
    """The summary as the note's text.  Every conclusion and number shows its source marker, which
    ``read_history_citation(turn_id, ordinal)`` takes to fetch the saved original."""
    titles = {"goals": "目标", "conclusions": "结论与出处", "open": "未办完", "preferences": "偏好", "numbers": "关键数字"}
    lines = []
    for key in ROLLING_LISTS:
        items = summary.get(key) or []
        parts = []
        for item in items:
            if isinstance(item, dict):
                parts.append(f"{item.get('text', '')} {{turn_id={item.get('turn_id')}, ordinal={item.get('ordinal')}}}")
            else:
                parts.append(str(item))
        if parts:
            lines.append(f"{titles[key]}: " + "; ".join(parts))
    return "\n".join(lines)


def history_usage(context: dict) -> dict:
    """How much of the history budget the next turn would spend: the summary note, the raw turns, and
    every turn not yet summarized at its half-compressed size (the part layer 2 may have to drop)."""
    note = summary_message(context.get("segments", []))
    pending = sum(half_size(t) for t in [*context.get("half_turns", []), *context.get("overflow", [])])
    if context.get("inline_catalogue"):      # the notes of the half-compressed turns are part of what the turn carries
        pending += sum(inline_note_bytes(t.catalogue) for t in context.get("half_turns", []) if t.catalogue)
    used = (json_bytes(note) if note else 0) + int(context.get("l1_bytes", 0)) + pending
    budget = int(context.get("budget") or HISTORY_BUDGET)
    return {"bytes": used, "budget": budget, "fraction": used / budget if budget else 0.0}


def should_compact(context: dict) -> bool:
    """Compress at ``COMPACT_AT`` of the budget, and also when the budget has already left turns out.

    A turn that fits neither layer is ``overflow`` even while the counted fraction is still under
    the line. Waiting for the fraction would leave those turns unsummarized and unmentioned."""
    if context.get("overflow"):
        return True
    return history_usage(context)["fraction"] >= COMPACT_AT


def usage_report(*, system_bytes: int, tools_bytes: int, summary_bytes: int, summary_segments: int,
                 half_bytes: int, half_turns: int, recent_bytes: int, recent_turns: int,
                 hidden_turns: int, budget_bytes: int | None = None) -> dict:
    """The numbers of the context card.  "Remaining" is the room left in this product's history
    budget; it is not the window of whatever model the user chose (that is not known here)."""
    budget_bytes = int(budget_bytes or HISTORY_BUDGET)
    fixed = system_bytes + tools_bytes
    history = summary_bytes + half_bytes + recent_bytes
    capacity = fixed + budget_bytes
    remaining = max(0, budget_bytes - history)
    used_fraction = history / budget_bytes if budget_bytes else 0.0

    def part(key: str, size: int, **extra) -> dict:
        return {"key": key, "bytes": size, "tokens": estimate_tokens(size), **extra}

    return {
        "budget_kb": budget_bytes // KB,
        "budget_bytes": budget_bytes,
        "compact_at_percent": round(100 * COMPACT_AT),
        "history_used_percent": round(100 * used_fraction),
        "will_compact": used_fraction >= COMPACT_AT or hidden_turns > 0,
        "capacity_bytes": capacity,
        "used_bytes": fixed + history,
        "remaining_bytes": remaining,
        "remaining_percent": max(0, min(100, round(100 * remaining / capacity))) if capacity else 0,
        "compressing": bool(half_turns or summary_segments or hidden_turns),
        "hidden_turns": hidden_turns,
        "parts": [
            part("system", system_bytes),
            part("tools", tools_bytes),
            part("summary", summary_bytes, segments=summary_segments),
            part("compressed", half_bytes, turns=half_turns),
            part("recent", recent_bytes, turns=recent_turns),
            part("free", remaining),
        ],
    }
