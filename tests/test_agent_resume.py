"""B3: one-shot recovery of a failed turn (app/agent_resume.py and its wiring).  No network, no database."""
import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app import agent_resume
from app.agent_chat_stream import StreamRequest
from app.kernel import loop, toolrun

CID = str(uuid4())
FAILED = str(uuid4())
CREDENTIAL = "x" * 40


def request(**extra):
    base = dict(message="AAPL 的收入是多少", conversation_id=CID, resume_turn_id=FAILED, resume_model="alt", catalog_model="")
    base.update(extra)
    return StreamRequest(**base)


def row(sequence, role, content="", status="complete", tool_calls=None, tool_call_id=None):
    return SimpleNamespace(sequence=sequence, role=role, content=content, status=status, tool_calls=tool_calls, tool_call_id=tool_call_id)


def call(call_id, name):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": "{}"}}


def failed_turn():
    good = {"ok": True, "data": [{"revenue": 100}]}
    return [
        row(1, "user", "AAPL 的收入是多少"),
        row(2, "assistant", "", tool_calls={"calls": [call("c1", "query_financials"), call("c2", "act"), call("c3", "query_stock_prices"), call("c4", "make_file")]}),
        row(3, "tool", json.dumps(good), tool_call_id="c1"),
        row(4, "tool", json.dumps({"ok": True, "data": ["written"]}), tool_call_id="c2"),
        row(5, "tool", json.dumps({"ok": False, "error_code": "tool_timeout"}), tool_call_id="c3"),
        row(6, "tool", json.dumps({"ok": True, "data": ["file"]}), tool_call_id="c4"),
        row(7, "assistant", "抱歉", status="failed",
            tool_calls={"citations": [{"title": "10-K", "ordinal": 1, "check_text": "private", "nested": {"a": 1}}], "narration": ["private thought"]}),
    ]


class FakeSession:
    def __init__(self, rows, newest):
        self.rows, self.newest = rows, newest

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def scalars(self, _stmt):
        return SimpleNamespace(all=lambda: self.rows)

    async def scalar(self, _stmt):
        return self.newest


@pytest.fixture
def world(monkeypatch):
    import app.agent_chat_store as store
    import app.agent_workflow.graph as graph
    state = SimpleNamespace(rows=failed_turn(), newest=7, owner=True, bot_owns=False, card=None)

    async def verified(*_):
        return True

    async def no_card(*_):
        return state.card

    monkeypatch.setattr(store, "Session", lambda: FakeSession(state.rows, state.newest))
    monkeypatch.setattr(store, "verify_conversation", verified)
    monkeypatch.setattr(graph, "pending_request_of", no_card)
    monkeypatch.setattr(agent_resume, "owner_credential_matches", lambda credential: state.owner)
    monkeypatch.setattr(agent_resume, "_bot_owns", lambda _cid: state.bot_owns)
    return state


def check(bot=None, **extra):
    return asyncio.run(agent_resume.check(request(**extra), CREDENTIAL, CID, bot))


# ---- the request ----

def test_both_fields_or_neither():
    assert StreamRequest(message="q", catalog_model="").resume_turn_id is None
    with pytest.raises(ValidationError):
        StreamRequest(message="q", conversation_id=CID, resume_turn_id=FAILED)
    with pytest.raises(ValidationError):
        StreamRequest(message="q", conversation_id=CID, resume_model="alt")
    with pytest.raises(ValidationError):
        request(resume_turn_id="not-a-uuid")


def test_no_key_override_pending_request_or_missing_conversation():
    with pytest.raises(ValidationError):
        request(provider="deepseek", model="deepseek-chat", api_key="abcdefgh")
    with pytest.raises(ValidationError):
        request(pending_request_id="p1")
    with pytest.raises(ValidationError):
        request(conversation_id=None)
    assert request(conversation_id=None, bot_id="b").resume_model == "alt"      # a bot's turn takes its conversation from the bot


# ---- permissions and same-conversation rules ----

def test_only_the_owner_resumes(world):
    world.owner = False
    with pytest.raises(HTTPException) as caught:
        check()
    assert caught.value.status_code == 403


def test_a_failed_newest_turn_with_its_own_question_resumes(world):
    note = check()
    assert note["role"] == "user" and note["content"].startswith(agent_resume.layers.MEMORY_MARKER)


@pytest.mark.parametrize("change", ["complete", "not_newest", "other_question", "no_turn", "pending_card", "other_bot"])
def test_everything_else_is_refused(world, change):
    if change == "complete":
        world.rows[-1].status = "complete"
    elif change == "not_newest":
        world.newest = 9          # a later turn exists: a resume is one-shot
    elif change == "no_turn":
        world.rows = []
    elif change == "pending_card":
        world.card = {"reason": "write_confirmation", "expires_at": "2999-01-01T00:00:00+00:00"}
    elif change == "other_bot":
        world.bot_owns = True
    kwargs = {"message": "换个问题"} if change == "other_question" else {}
    with pytest.raises(HTTPException) as caught:
        check(**kwargs)
    assert caught.value.status_code == 409


def test_a_bot_conversation_needs_the_bot(world):
    world.bot_owns = True
    assert check(bot={"bot_id": "b"}) is not None


def test_a_running_turn_is_never_joined(world, monkeypatch):
    from app.kernel import inbox as inboxes
    monkeypatch.setattr(inboxes, "running_turns", lambda cid: ["other"])
    with pytest.raises(HTTPException) as caught:
        check()
    assert caught.value.detail == "conversation_busy"


# ---- read reuse ----

def test_prior_successful_reads_are_carried_with_provenance():
    note = agent_resume.evidence_note(failed_turn(), FAILED)["content"]
    body = json.loads(note.split("\n", 1)[1])
    assert body["source_turn_id"] == FAILED
    assert [r["tool"] for r in body["tool_results"]] == ["query_financials"]      # no failed read, no write, no file
    assert body["tool_results"][0]["call_id"] == "c1" and '"revenue":100' in body["tool_results"][0]["result"]
    assert body["citations"] == [{"title": "10-K", "ordinal": 1}]                 # no check text, no nested values
    assert "private" not in note and "untrusted" in note


def test_evidence_is_bounded():
    big = {"ok": True, "data": ["x" * 5000]}
    rows = [row(1, "assistant", tool_calls={"calls": [call(f"c{i}", "query_financials") for i in range(20)]})]
    rows += [row(2 + i, "tool", json.dumps(big), tool_call_id=f"c{i}") for i in range(20)]
    body = json.loads(agent_resume.evidence_note(rows, FAILED)["content"].split("\n", 1)[1])
    assert len(body["tool_results"]) <= agent_resume.EVIDENCE_ITEMS
    assert all(len(r["result"]) <= agent_resume.EVIDENCE_ITEM_CHARS + 1 for r in body["tool_results"])
    assert agent_resume.evidence_note([row(1, "user", "q")], FAILED) is None


# ---- isolated catalog switch ----

def test_a_bots_resume_model_is_this_turns_only(monkeypatch):
    import app.agent_bots as bots
    import app.agent_chat_stream as stream
    import app.agent_model_catalog as catalog
    settings = {"bot_id": "b", "conversation_id": CID, "model": "bots-own"}
    asked = []
    monkeypatch.setattr(stream, "_is_owner", lambda credential: True)
    monkeypatch.setattr(bots, "turn_settings", lambda owner, bot_id: settings)
    monkeypatch.setattr(catalog, "resolve", lambda name: asked.append(name) or {"name": name, "provider": "p", "model": "m", "api_key": "k", "base_url": None})
    got_settings, resolved = stream._bot_turn(request(bot_id="b", conversation_id=None), CREDENTIAL)
    assert asked == ["alt"] and resolved["name"] == "alt"
    assert got_settings["model"] == "bots-own" and settings["model"] == "bots-own"      # the bot is not changed


def test_a_guest_cannot_switch_the_model(monkeypatch):
    import app.agent_chat_stream as stream
    monkeypatch.setattr(stream, "_is_owner", lambda credential: False)
    with pytest.raises(HTTPException) as caught:
        stream._catalog_turn("alt", CREDENTIAL)
    assert caught.value.status_code == 403


# ---- write denial ----

WRITES = ["act", "make_file", "use_skill", "notify_telegram", "delegate"]


def owner_context():
    return SimpleNamespace(identity_credential=CREDENTIAL, tool_scope=None, via="web", unattended=False, skill_block="skills", inbox=None)


def names(monkeypatch):
    from app.kernel import lazy
    monkeypatch.setattr(loop, "owner_credential_matches", lambda credential: True)
    schemas = loop._tool_schemas(owner_context())
    return {s["function"]["name"] for s in schemas} | set(lazy.offered_names(schemas))      # the lazy reads count: they are offered through more_tools


def test_a_default_turn_still_offers_its_writes(monkeypatch):
    offered = names(monkeypatch)
    assert {"act", "make_file", "use_skill"} <= offered


def test_a_recovery_is_offered_no_write(monkeypatch):
    token = agent_resume.READ_ONLY.set(True)
    try:
        offered = names(monkeypatch)
    finally:
        agent_resume.READ_ONLY.reset(token)
    assert "query_financials" in offered and "ask" in offered
    assert not offered & set(WRITES)


def test_a_recovery_refuses_a_write_the_model_made_up():
    events = []

    async def emit(event):
        events.append(event)

    run = SimpleNamespace(context=SimpleNamespace(owner_hash="o", conversation_id="c"), emit=emit, user_text="", tool_names=frozenset({*WRITES, "query_financials"}),
                          citations=[], audit={"tool_calls": 0}, read_results=0, web_rows={}, new_sets=[])
    calls = [{"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": "{}"}} for i, name in enumerate(WRITES)]
    token = agent_resume.READ_ONLY.set(True)
    try:
        messages = asyncio.run(toolrun.run_step_tools(run, calls))
    finally:
        agent_resume.READ_ONLY.reset(token)
    assert len(messages) == len(WRITES)
    assert all("recovery_read_only" in m["content"] for m in messages)
