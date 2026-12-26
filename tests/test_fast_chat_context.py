"""The lean read of a kernel turn's history (``conversation_context(..., lean=True)``).
"""
import asyncio
import json
from uuid import UUID

import pytest

import app.agent_context as layers
from app.agent_workflow.semantic import hydrate_legacy_web_sets, legacy_web_source_choices
from test_agent_chat_stream import stream_fixture  # noqa: F401  (the SSE fixture of the sibling module)
from test_kernel_wiring import Wiring

TURN = "11111111-1111-4111-8111-{:012d}"
UID = "22222222-2222-4222-8222-{:012d}"
MINE = "owner-credential-" + "f" * 40
THEIRS = "other-credential-" + "e" * 40

# What the tests plant in the payloads; none of it may come back from a lean read.
TOOL_BODY = "TOOLBODY" * 5000
CHECK_BLOB = "CHECKTEXT" * 4000
TRACE_BLOB = "TRACERESULT" * 4000
AUDIT_BLOB = "AUDITCALLS" * 4000
NODES_BLOB = "CITATIONNODES" * 4000
HEAVY = ("TOOLBODY", "CHECKTEXT", "TRACERESULT", "AUDITCALLS", "CITATIONNODES")

A_TURN, B_TURN, WEB_TURN = 13, 14, 15           # A and B ran together; the web turn is a legacy one the hydration reads


# --- the conversation -------------------------------------------------------------------------------------------

def answer_protocol(n, *, reply_to=None):
    """What a kernel answer stores beside its text: everything a lean read may leave out, and everything it must keep."""
    return {
        "route": "K", "tier": "mid", "narration": "说明", "checklist": [], "thinking_ms": 1234.5,
        "reply_to": [UID.format(reply_to or n)],
        "audit": {"engine": "v2", "terminal_status": "succeeded", "model_calls": 2, "tasks": [], "gate_passed": False,
                  "calls": [{"blob": AUDIT_BLOB}]},
        "tool_trace": [{"name": "search_news", "status": "complete", "call_id": f"c{n}", "result": {"ok": True, "count": 3, "data": [TRACE_BLOB]}},
                       {"name": "web_research", "status": "failed", "call_id": f"w{n}", "result": "boom"},
                       5],
        "trace": [{"blob": TRACE_BLOB}], "citation_nodes": [{"blob": NODES_BLOB}], "clarification": {"question": "?"},
        "citations": [{"ordinal": 1, "title": f"Filing {n}", "source_type": "official_filing", "quote": "snapshot quote",
                       "figures": "1,158", "check_text": CHECK_BLOB},
                      {"ordinal": 2, "title": "Page", "source_type": "web", "source_url": "https://example.com/p", "quote": "web quote",
                       "observed_at": "2026-01-01T00:00:00Z", "unavailable": False},
                      "not a mapping"],
    }


def conversation_rows():
    """The stored rows, oldest first: plain turns (a third with a tool batch), two turns that ran together, a legacy web answer, and at the end
    three turns that did not finish."""
    rows = []

    def add(turn, role, content="", **extra):
        rows.append({"turn": TURN.format(turn), "role": role, "content": content, **extra})

    def ask(n):
        add(n, "user", f"问题{n} 苹果营收是多少", id=UID.format(n))

    def tool_batch(n):
        add(n, "assistant", "", tool_calls={"calls": [{"id": f"c{n}", "type": "function", "function": {"name": "search_news", "arguments": "{}"}}],
                                            "reasoning_content": "先查一下", "reasoning_details": [{"type": "text", "text": "想"}]})
        add(n, "tool", TOOL_BODY, tool_call_id=f"c{n}")

    for n in range(1, 13):
        ask(n)
        if n % 3 == 0:
            tool_batch(n)
        add(n, "assistant", f"答复{n} [1] [2]" + "。" * 40, tool_calls=answer_protocol(n))
    ask(A_TURN)
    ask(B_TURN)
    tool_batch(A_TURN)
    add(B_TURN, "assistant", "B 的答复 [1]" + "。" * 20, tool_calls=answer_protocol(B_TURN))     # B answers first
    add(A_TURN, "assistant", "A 的答复 [1]" + "。" * 20, tool_calls=answer_protocol(A_TURN))
    ask(WEB_TURN)
    add(WEB_TURN, "assistant", "网页上说 [1]", tool_calls={
        "route": "K", "reply_to": [UID.format(WEB_TURN)],
        "audit": {"engine": "v2", "gate_passed": True, "calls": [{"blob": AUDIT_BLOB}],
                  "tasks": [{"route": "public_web_research", "status": "succeeded", "task_id": "web-1",
                             "scope": {"symbol": "AAPL", "limit": 10.5}}]},
        "tool_trace": [{"name": "search_news", "status": "complete", "call_id": "n1", "result": {"ok": True, "data": [TRACE_BLOB]}},
                       {"name": "web_research", "status": "complete", "call_id": "w1",
                        "result": {"ok": True, "count": 1, "data": [{"excerpt": TRACE_BLOB}]}}],
        "citations": [{"ordinal": 1, "title": "Example", "source_type": "web", "source_url": "https://example.com/article",
                       "quote": "页面摘录", "observed_at": "2026-01-01T00:00:00Z", "published_at": "2025-12-31",
                       "check_text": CHECK_BLOB}]})
    ask(16)
    add(16, "assistant", "答复16", tool_calls=answer_protocol(16))
    ask(17)                                                                                  # cancelled, with a sidecar
    add(17, "assistant", "答到一半", status="cancelled", tool_calls={"citations": answer_protocol(17)["citations"], "tool_trace": [{"name": "x", "result": TRACE_BLOB}]})
    ask(18)                                                                                  # cut off on a tool row
    tool_batch(18)
    ask(19)
    add(19, "assistant", "", status="failed")
    return rows


async def seed(store, rows, *, credential=MINE):
    """Store ``rows`` as a conversation of ``credential``; each row gets its ``sequence``."""
    from app.agent_chat_models import AgentMessage
    cid = await store.create_conversation(credential)
    async with store.Session() as s:
        for sequence, row in enumerate(rows, 1):
            row["sequence"] = sequence
            s.add(AgentMessage(**({"id": UUID(row["id"])} if row.get("id") else {}), conversation_id=UUID(cid), turn_id=UUID(row["turn"]),
                               sequence=sequence, role=row["role"], content=row["content"], tool_calls=row.get("tool_calls"),
                               tool_call_id=row.get("tool_call_id"), status=row.get("status", "complete")))
        await s.commit()
    return cid


def run(exercise):
    """One event loop per test over the disposable database; the store's pooled connections are dropped before it ends."""
    from app import agent_chat_store as store
    from app.agent_chat_models import AgentConversation, AgentConversationSummary, AgentConversationTitle, AgentMessage
    from app.database import Base, engine
    Base.metadata.create_all(engine, tables=[AgentConversation.__table__, AgentMessage.__table__,
                                              AgentConversationTitle.__table__, AgentConversationSummary.__table__])

    async def wrapper():
        try:
            return await exercise(store)
        finally:
            await store.engine.dispose()

    return asyncio.run(wrapper())


# --- what a request is made of ----------------------------------------------------------------------------------

def model_ready(context):
    """Everything the stream builds from a context before the first model call: the history messages, the unfinished turns, the memory note,
    the usage, and the evidence the legacy hydration seeds from the raw rows."""
    if context.get("inline_catalogue"):
        history = layers.inline_history_messages(context)
    else:
        history = layers.history_messages(context["half_turns"], omitted=len(context["overflow"]))
        for group in layers.complete_turns(context["l1_rows"]):
            history.extend(layers.project_turn_history(group))
    history = history + layers.unfinished_messages(context["unfinished"], "the-current-turn")
    return {"history": history, "memory": layers.summary_message(context["segments"], kernel=True),
            "catalogue_message": layers.render_citation_catalogue(context["catalogue"]),
            "usage": layers.history_usage(context), "compact": layers.should_compact(context),
            "legacy_sets": hydrate_legacy_web_sets(context["l1_rows"], owner="owner", conversation="conversation"),
            "choices": legacy_web_source_choices(context["l1_rows"])}


def assert_same_context(lean, full, label):
    """Every part of a context but the raw rows is identical; the raw rows differ only where the lean read trims them."""
    from app.agent_chat_store import lean_row
    assert set(lean) == set(full), label
    for key in full:
        if key != "l1_rows":
            assert lean[key] == full[key], f"{label}: {key}"
    assert lean["l1_rows"] == [lean_row(row) for row in full["l1_rows"]], label
    assert model_ready(lean) == model_ready(full), label


def no_heavy_payload(value):
    text = json.dumps(value, ensure_ascii=False, default=str)
    return not any(marker in text for marker in HEAVY)


SMALL = {"l1_bytes": 2500, "l2_bytes": 2500}


def cases(rows):
    """Reads to compare: the default and a small budget (so every layer holds turns), plain and anchored, and cut as a separate turn is."""
    b_answer = next(r["sequence"] for r in rows if r["turn"] == TURN.format(B_TURN) and r["role"] == "assistant")
    return {
        "default": {}, "default anchored": {"anchored": True}, "small": SMALL, "small anchored": {**SMALL, "anchored": True},
        "cut between the answers of turns that ran together": {**SMALL, "anchored": True, "upto_sequence": b_answer},
        "cut at 30": {**SMALL, "upto_sequence": 30},
        "turn A set aside": {**SMALL, "anchored": True, "exclude_turns": [TURN.format(A_TURN)]},
        "turn B and the web turn set aside": {**SMALL, "exclude_turns": [TURN.format(B_TURN), UUID(TURN.format(WEB_TURN))]},
    }


# --- the lean form, row by row ----------------------------------------------------------------------------------

def test_lean_protocol_keeps_what_a_turn_reads_and_drops_the_rest():
    from app.agent_chat_store import lean_protocol
    full = answer_protocol(1)
    lean = lean_protocol(full)
    assert set(lean) == {"reply_to", "audit", "tool_trace", "citations"}
    assert lean["reply_to"] == full["reply_to"]
    assert lean["audit"] == {"tasks": [], "gate_passed": False}
    assert lean["tool_trace"] == [{"name": "web_research", "status": "failed", "call_id": "w1", "result": None}]
    first, second, third = lean["citations"]
    full_first = full["citations"][0]
    assert first == {**{key: full_first[key] for key in ("ordinal", "title", "source_type", "quote", "unavailable", "derived", "parents")
                        if key in full_first},
                     "check_text": "",                                   # the key stays: the hydration marks such a citation incomplete
                     **({"calculation": {key: full_first["calculation"][key] for key in ("parents",) if key in full_first["calculation"]}}
                        if isinstance(full_first.get("calculation"), dict) else {})}
    assert second == full["citations"][1] and third == "not a mapping"
    assert no_heavy_payload(lean)
    assert lean_protocol(lean) == lean                                   # idempotent
    request = {"calls": [{"id": "c"}], "reasoning_content": "r", "reasoning_details": [{"a": 1}], "unrelated": 1}
    assert lean_protocol(request) == {"calls": [{"id": "c"}], "reasoning_content": "r", "reasoning_details": [{"a": 1}]}
    huge = {"ordinal": 1, "title": "t", "source_type": "doc", "quote": "q" * 500, "check_text": "x" * 1000, "derived": True,
            "unavailable": False, "parents": [7], "extra": {"deep": [{"blob": "z" * 100000}]},
            "calculation": {"parents": [1, 2], "steps": ["s" * 100000], "inputs": {"a": {"b": "c" * 100000}}}}
    short = {"ordinal": 2, "title": "u", "source_type": "doc", "quote": "k" * 128, "extra": {"deep": "y" * 1000}}
    web = {"ordinal": 3, "source_type": "web", "quote": "w" * 500, "check_text": "c" * 1000, "extra": {"nested": {"a": [1, 2]}},
           "calculation": {"parents": [1], "steps": ["s"]}}
    compact = lean_protocol({"citations": [huge, short, web, "not a mapping"]})["citations"]
    assert compact[0] == {"ordinal": 1, "title": "t", "source_type": "doc", "quote": "q", "check_text": "", "derived": True,
                          "unavailable": False, "parents": [7], "calculation": {"parents": [1, 2]}}
    assert compact[1] == {"ordinal": 2, "title": "u", "source_type": "doc", "quote": "k" * 128}
    assert compact[2] == {**web, "check_text": ""} and compact[2]["quote"] == "w" * 500
    assert compact[3] == "not a mapping"
    assert len(repr(compact[0])) < 1000
    assert lean_protocol({"citations": compact})["citations"] == compact


@pytest.mark.parametrize("value", [None, [{"id": "c"}], "text", 7])
def test_lean_protocol_passes_through_what_is_not_a_mapping(value):
    from app.agent_chat_store import lean_protocol
    assert lean_protocol(value) == value


def test_lean_protocol_leaves_a_sidecar_of_another_shape_as_it_is():
    from app.agent_chat_store import lean_protocol
    odd = {"citations": None, "audit": "x", "tool_trace": {"name": "web_research"}}
    assert lean_protocol(odd) == odd


def test_a_trace_result_keeps_only_ok_and_count():
    from app.agent_chat_store import lean_protocol
    trace = [{"name": "web_research", "status": "complete", "call_id": "w", "extra": 1, "result": {"ok": True, "data": [TRACE_BLOB]}}]
    assert lean_protocol({"tool_trace": trace})["tool_trace"] == [
        {"name": "web_research", "status": "complete", "call_id": "w", "result": {"ok": True, "count": None}}]


def test_lean_rows_blank_a_tool_body_and_only_that():
    from app.agent_chat_store import lean_row
    rows = conversation_rows()
    tool = next(r for r in rows if r["role"] == "tool")
    user = {"role": "user", "content": "q", "tool_calls": None}
    answer = {"role": "assistant", "content": "a", "tool_calls": answer_protocol(1)}
    assert lean_row({**tool}) == {**tool, "content": ""} and lean_row(user) is user
    assert lean_row(answer)["content"] == "a" and no_heavy_payload(lean_row(answer))


def test_what_the_layers_read_of_a_group_is_the_same_in_the_lean_rows():
    """The contract of the lean form, with no database: the projection, the byte count and the catalogue entry of a turn do not change."""
    from app.agent_chat_store import lean_row
    group = [{"role": "user", "content": "问题", "turn_id": "t", "sequence": 1, "status": "complete", "id": UID.format(1)},
             {"role": "assistant", "content": "", "turn_id": "t", "sequence": 2, "status": "complete",
              "tool_calls": {"calls": [{"id": "c"}], "reasoning_content": "r"}},
             {"role": "tool", "content": TOOL_BODY, "turn_id": "t", "sequence": 3, "status": "complete", "tool_call_id": "c"},
             {"role": "assistant", "content": "答 [1] [2]", "turn_id": "t", "sequence": 4, "status": "complete", "tool_calls": answer_protocol(1)}]
    group[-1]["tool_calls"]["citations"][1]["derived"] = True
    group[-1]["tool_calls"]["citations"][1]["parents"] = [1]
    lean = [lean_row(row) for row in group]
    assert layers.project_turn_history(lean) == layers.project_turn_history(group)
    assert [layers.row_bytes(r) for r in lean] == [layers.row_bytes(r) for r in group]
    entry = layers.turn_catalogue_entry(group)
    assert entry is not None and layers.turn_catalogue_entry(lean) == entry
    assert layers.turn_tools(lean) == layers.turn_tools(group)
    assert ([layers.history_message_payload(r) for r in lean if r["role"] != "tool"]
            == [layers.history_message_payload(r) for r in group if r["role"] != "tool"])
    assert layers.layer_rows(lean, [])["l1_bytes"] == layers.layer_rows(group, [])["l1_bytes"]


def test_a_lean_context_is_the_full_context_in_every_layer_and_message(disposable_database):
    rows = conversation_rows()

    async def exercise(store):
        cid = await seed(store, rows)
        found = {}
        for label, kwargs in cases(rows).items():
            found[label] = (await store.conversation_context(cid, MINE, lean=True, **kwargs),
                            await store.conversation_context(cid, MINE, **kwargs))
        return found

    found = run(exercise)
    assert len(found) == 8
    for label, (lean, full) in found.items():
        assert_same_context(lean, full, label)
        assert no_heavy_payload(lean["l1_rows"]), label
    lean, full = found["small anchored"]
    assert lean["l1_turns"] and lean["half_turns"] and lean["overflow"], "the budget must spread the turns over every layer"
    assert [u["state"] for u in lean["unfinished"]] == ["cancelled", "interrupted", "failed"]
    assert lean["inline_catalogue"] is True and lean["catalogue"]
    assert not no_heavy_payload(full["l1_rows"])                 # the full read is what it was: tool bodies and checking text included
    sets = model_ready(lean)["legacy_sets"]
    assert sets and sets[-1]["items"][0]["citation"]["evidence_incomplete"] is True and sets == model_ready(full)["legacy_sets"]
    assert model_ready(lean)["choices"] == model_ready(full)["choices"] and model_ready(lean)["choices"]


# --- the stream's side ------------------------------------------------------------------------------------------

@pytest.fixture
def wiring(stream_fixture, monkeypatch):  # noqa: F811
    return Wiring(stream_fixture, monkeypatch)


def test_a_kernel_turn_reads_its_history_lean_and_anchored(wiring):
    wiring.bot["engine"] = "v2"
    wiring.model([(["好"], [])])
    seen = []

    async def recorded(*args, **kwargs):
        seen.append(kwargs)
        return {"l1_rows": []}

    wiring.monkeypatch.setattr(wiring.stream, "conversation_context", recorded)
    wiring.bot_turn()
    assert len(seen) == 1 and seen[0].get("anchored") is True and seen[0].get("lean") is True
