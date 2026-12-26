"""tool_progress events and "answer now": a finished read is announced at once, the step's result order is unchanged, and an answer-now
request stops the wait for lookups still out (never a write), is owned by its turn and goes away with it.

No network, no database: ``tools.invoke`` is replaced by scripts.
"""
import asyncio
import json
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import agent_chat_stream as stream
from app.agent_workflow import tools
from app.kernel import inbox as inboxes
from app.kernel import toolrun

CONVERSATION = "11111111-1111-1111-1111-111111111111"
CRED = "c" * 40


def row(row_id):
    return {"id": row_id, "symbol": "AAPL", "source_type": "official_filing", "excerpt": "Revenue was 100 and cost was 40 (USD billions)."}


def call(call_id, name, args):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def make_run(events, box=None):
    async def emit(event):
        events.append(event)

    names = frozenset({"query_financials", "web_research", "act"})
    return SimpleNamespace(context=SimpleNamespace(query_expander=None, owner_hash="o", conversation_id="c"), emit=emit, user_text="", tool_names=names,
                           citations=[], audit={"tool_calls": 0}, read_results=0, web_rows={}, new_sets=[], inbox=box)


def install(monkeypatch, handler):
    async def fake_invoke(name, args, context, *, emit=None, page_chars=None):
        return await handler(name, args)

    monkeypatch.setattr(tools, "invoke", fake_invoke)


def ok(symbol):
    return {"ok": True, "data": [row(symbol)], "source": "saved"}


# --- tool_progress ---------------------------------------------------------------------------------------------------------------

def test_fast_read_is_announced_before_the_slow_one_and_the_final_order_is_unchanged(monkeypatch):
    async def handler(name, args):
        await asyncio.sleep(args["wait"])
        return ok(args["symbol"])

    install(monkeypatch, handler)
    events = []
    run = make_run(events)
    messages = asyncio.run(toolrun.run_step_tools(run, [call("c1", "query_financials", {"symbol": "SLOW", "wait": 0.2}),
                                                         call("c2", "query_financials", {"symbol": "FAST", "wait": 0})]))
    progress = [e for e in events if e["event"] == "tool_progress"]
    assert [(e["call_id"], e["status"]) for e in progress] == [("c2", "ready"), ("c1", "ready")]
    assert progress[0]["elapsed_ms"] < progress[1]["elapsed_ms"]
    assert progress[1]["elapsed_ms"] >= 150
    # The first announcement is out before the slow read is back and before any result is sent.
    kinds = [(e["event"], e.get("call_id")) for e in events]
    assert kinds.index(("tool_progress", "c2")) < kinds.index(("tool_progress", "c1"))
    assert kinds.index(("tool_progress", "c1")) < kinds.index(("tool_result", "c1"))
    # Order of the results and the numbering of the citations are still the call order.
    assert [m["tool_call_id"] for m in messages] == ["c1", "c2"]
    assert [e["call_id"] for e in events if e["event"] == "tool_result"] == ["c1", "c2"]
    assert [c["source_id"] for c in run.citations] == ["SLOW", "FAST"]


def test_progress_carries_no_data_and_is_sent_before_anything_is_numbered(monkeypatch):
    seen = {}

    async def handler(name, args):
        return ok("R1")

    async def emit_probe(event):
        if event["event"] == "tool_progress":
            seen["citations_then"] = len(run.citations)
            seen["event"] = event

    install(monkeypatch, handler)
    run = make_run([])
    run.emit = emit_probe
    asyncio.run(toolrun.run_step_tools(run, [call("c1", "query_financials", {"symbol": "A"}),
                                             call("c2", "query_financials", {"symbol": "OK"})]))
    assert seen["citations_then"] == 0
    assert set(seen["event"]) == {"event", "call_id", "name", "elapsed_ms", "status"}
    assert seen["event"]["name"] == "query_financials"


def test_a_failed_read_is_announced_as_failed_and_a_broken_emit_does_not_fail_the_read(monkeypatch):
    async def handler(name, args):
        if args["symbol"] == "BAD":
            raise RuntimeError("boom")
        if args["symbol"] == "EMPTY":
            return {"ok": False, "data": [], "error_code": "no_source"}
        return ok("R1")

    install(monkeypatch, handler)
    events = []
    asyncio.run(toolrun.run_step_tools(make_run(events), [call("c1", "query_financials", {"symbol": "BAD"}),
                                                          call("c2", "query_financials", {"symbol": "EMPTY"})]))
    assert {e["call_id"]: e["status"] for e in events if e["event"] == "tool_progress"} == {"c1": "failed", "c2": "failed"}

    async def broken(event):
        if event["event"] == "tool_progress":
            raise RuntimeError("client gone")

    run = make_run([])
    run.emit = broken
    messages = asyncio.run(toolrun.run_step_tools(run, [call("c1", "query_financials", {"symbol": "OK"}),
                                                        call("c2", "query_financials", {"symbol": "OK"})]))
    assert json.loads(messages[0]["content"])["data"][0]["citation"] == "[1]"


# --- answer now ------------------------------------------------------------------------------------------------------------------

def test_answer_now_stops_waiting_keeps_finished_reads_and_skips_the_rest(monkeypatch):
    cancelled = []

    async def handler(name, args):
        if args["symbol"] == "SLOW":
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.append(args["symbol"])
                raise
        return ok(args["symbol"])

    install(monkeypatch, handler)
    events = []
    box = inboxes.Inbox("t1")
    run = make_run(events, box)

    async def scenario():
        step = asyncio.ensure_future(toolrun.run_step_tools(run, [call("c1", "query_financials", {"symbol": "SLOW"}),
                                                                   call("c2", "query_financials", {"symbol": "FAST"})]))
        while not any(e["event"] == "tool_progress" for e in events):
            await asyncio.sleep(0.01)
        assert not step.done()
        assert box.ask_answer_now() is True
        return await asyncio.wait_for(step, 2)

    started = time.monotonic()
    messages = asyncio.run(scenario())
    assert time.monotonic() - started < 2
    assert cancelled == ["SLOW"]
    assert [m["tool_call_id"] for m in messages] == ["c1", "c2"]          # the protocol is whole: one outcome per call, in call order
    skipped, kept = (json.loads(m["content"]) for m in messages)
    assert skipped["ok"] is False and skipped["error_code"] == "answer_now_skipped" and skipped["hint"] == toolrun.ANSWER_NOW_SKIPPED
    assert kept["data"][0]["citation"] == "[1]"                           # the finished read is numbered as if nothing had happened
    assert [c["source_id"] for c in run.citations] == ["FAST"]
    assert [e["call_id"] for e in events if e["event"] == "tool_result"] == ["c1", "c2"]


def test_answer_now_asked_before_the_step_starts_no_read(monkeypatch):
    invoked = []

    async def handler(name, args):
        invoked.append(args)
        return ok("R1")

    install(monkeypatch, handler)
    box = inboxes.Inbox("t1")
    box.ask_answer_now()
    events = []
    messages = asyncio.run(toolrun.run_step_tools(make_run(events, box), [call("c1", "query_financials", {"symbol": "A"}),
                                                                           call("c2", "web_research", {"query": "x"})]))
    assert invoked == []
    assert [m["tool_call_id"] for m in messages] == ["c1", "c2"]
    assert all(json.loads(m["content"])["error_code"] == "answer_now_skipped" for m in messages)


def test_answer_now_never_cancels_or_repeats_a_write(monkeypatch):
    writes = []

    async def handler(name, args):
        await asyncio.sleep(30)

    async def fake_act(run, args):
        await asyncio.sleep(0.1)         # the signal arrives while the write is running
        writes.append(args)
        return {"ok": True, "data": [{"status": "done"}]}

    install(monkeypatch, handler)
    monkeypatch.setattr(toolrun.act, "handle", fake_act)
    box = inboxes.Inbox("t1")
    run = make_run([], box)

    async def scenario():
        step = asyncio.ensure_future(toolrun.run_step_tools(run, [call("c1", "web_research", {"query": "x"}), call("c2", "act", {"operation": "o"})]))
        await asyncio.sleep(0.05)
        box.ask_answer_now()
        return await asyncio.wait_for(step, 2)

    messages = asyncio.run(scenario())
    assert writes == [{"operation": "o"}]
    assert json.loads(messages[0]["content"])["error_code"] == "answer_now_skipped"
    written = json.loads(messages[1]["content"])
    assert written["ok"] is True and written["data"] == [{"status": "done"}]


def test_a_turn_without_an_inbox_waits_as_before(monkeypatch):
    async def handler(name, args):
        await asyncio.sleep(0.1)
        return ok(args["symbol"])

    install(monkeypatch, handler)
    messages = asyncio.run(toolrun.run_step_tools(make_run([]), [call("c1", "query_financials", {"symbol": "A"})]))
    assert json.loads(messages[0]["content"])["data"][0]["citation"] == "[1]"


# --- the endpoint: ownership and cleanup ---------------------------------------------------------------------------------------------

@pytest.fixture
def registry(monkeypatch):
    async def verified(conversation_id, session):
        return conversation_id == CONVERSATION and session == CRED

    monkeypatch.setattr(stream, "verify_conversation", verified)
    inboxes.ACTIVE.clear()
    yield
    inboxes.ACTIVE.clear()


def ask(conversation, turn, session=CRED):
    return asyncio.run(stream.answer_now_endpoint(conversation, stream.AnswerNowBody(turn_id=turn), session))


def test_the_signal_reaches_only_the_named_turn_of_the_callers_conversation(registry):
    mine, sibling, other = inboxes.Inbox("turn-a"), inboxes.Inbox("turn-b"), inboxes.Inbox("turn-a")
    inboxes.register(CONVERSATION, mine)
    inboxes.register(CONVERSATION, sibling)
    inboxes.register("22222222-2222-2222-2222-222222222222", other)
    assert ask(CONVERSATION, "turn-a") == {"accepted": True}
    assert mine.answer_now.is_set() and not sibling.answer_now.is_set() and not other.answer_now.is_set()
    assert ask(CONVERSATION, "no-such-turn") == {"accepted": False}


def test_the_session_must_own_the_conversation(registry):
    box = inboxes.Inbox("turn-a")
    inboxes.register(CONVERSATION, box)
    with pytest.raises(HTTPException) as short:
        ask(CONVERSATION, "turn-a", session="short")
    assert short.value.status_code == 401
    with pytest.raises(HTTPException) as foreign:
        ask(CONVERSATION, "turn-a", session="z" * 40)
    assert foreign.value.status_code == 404
    assert not box.answer_now.is_set()


def test_nothing_is_accepted_once_the_turn_is_closed_or_gone(registry):
    box = inboxes.Inbox("turn-a")
    inboxes.register(CONVERSATION, box)
    box.close()
    assert ask(CONVERSATION, "turn-a") == {"accepted": False} and not box.answer_now.is_set()
    inboxes.unregister(CONVERSATION, box)
    assert inboxes.find_turn(CONVERSATION, "turn-a") is None
    assert ask(CONVERSATION, "turn-a") == {"accepted": False}
    assert inboxes.ACTIVE == {}
