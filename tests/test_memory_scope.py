"""Who may read which earlier conversation (app/recall_access.py) and what recall_conversations / read_turn / read_past_conversation return:
the owner's only; the default bot every live line, a specialist its own, an empty scope nothing; archived and ruler conversations never;
dates bound what is shown; this turn itself is left out.  Memory, not evidence."""
import asyncio
import sys
import types
import uuid

import pytest

from app import recall_access as access
from app.agent_chat_models import AgentConversation, AgentConversationSummary, AgentMessage
from app.agent_chat_store import owner_hash
from app.database import Base, SessionLocal, engine

OWNER = "owner"
BOT_A, BOT_B = str(uuid.uuid4()), str(uuid.uuid4())


def _tid(n):
    return f"33333333-3333-4333-8333-{n:012d}"


def _ctx(credential=OWNER, cid="", **bot):
    from app.agent_workflow.state import AgentRuntimeContext
    return AgentRuntimeContext("custom", "test", "dummy", identity_credential=credential, owner_hash=owner_hash(credential),
                               conversation_id=cid or str(uuid.uuid4()), **bot)


# --- scope -------------------------------------------------------------------------------------------------------------

def test_scope_default_all_specialist_own_unknown_bot_nothing_no_bot_legacy():
    assert access.bot_scope(_ctx(bot_id=BOT_A, bot_is_default=True)) is None
    assert access.bot_scope(_ctx(bot_id=BOT_A)) == [BOT_A]
    assert access.bot_scope(_ctx(bot_id="not-an-id")) == []
    assert access.bot_scope(_ctx(bot_name="抓新闻")) == []
    assert access.bot_scope(_ctx()) is None


def test_dates_are_inclusive_and_a_row_without_a_day_is_outside_any_bound():
    assert access.in_range("2026-05-02", "2026-05-02", "2026-05-02")
    assert not access.in_range("2026-05-01", "2026-05-02", None)
    assert not access.in_range("2026-05-03", None, "2026-05-02")
    assert not access.in_range(None, "2026-05-02", None) and access.in_range(None, None, None)


# --- recall_rows with the retrieval pieces stubbed ----------------------------------------------------------------------

def _hit(cid, turn, **more):
    return {"conversation_id": cid, "turn_id": turn, "bot_id": BOT_A, "bot_name": "苹果", "role": "assistant", "sequence": 2,
            "date": "2026-05-02", "snippet": "当时说过的话", "saved_sources": [1], "matched_by": "字面", **more}


@pytest.fixture
def stubs(monkeypatch):
    import app
    from app import agent_recall as recall
    calls = {}
    rows = [{"kind": "summary", "conversation_id": "c-old", "title": "旧", "date": "2026-01-01", "summary": "一月的摘要", "bot_id": None, "bot_name": None},
            {"kind": "summary", "conversation_id": "c-new", "title": "新", "date": "2026-05-02", "summary": "五月的摘要", "bot_id": BOT_A, "bot_name": "苹果"}]
    monkeypatch.setattr(recall, "search", lambda owner, query, limit, **kw: calls.setdefault("search", (limit, kw)) and rows)
    monkeypatch.setattr(access, "drop_ruler", lambda owner, found: found)
    memory = types.SimpleNamespace(find=lambda owner, query, limit=5, **kw: calls.setdefault("find", (limit, kw)) and
                                   [_hit("c-new", _tid(1)), _hit("c-other", _tid(2), bot_name="新闻"), _hit("c-new", _tid(9))])
    timeline = types.SimpleNamespace(annotate=lambda owner, hits, **kw: [{**h, "timeline": "当时的说法"} for h in hits])
    for name, module in (("turn_memory", memory), ("memory_timeline", timeline)):
        monkeypatch.setitem(sys.modules, f"app.{name}", module)
        monkeypatch.setattr(app, name, module, raising=False)
    return calls


def test_recall_rows_pass_scope_and_dates_to_the_turn_search_and_leave_this_turn_out(stubs):
    rows = access.recall_rows(OWNER, "苹果", 3, bot_ids=[BOT_A], turn_id=_tid(9), after="2026-05-01", before="2026-05-31")
    assert stubs["find"][1] == {"bot_ids": [BOT_A], "after": "2026-05-01", "before": "2026-05-31", "exclude_turn_id": _tid(9)}
    by_id = {r["conversation_id"]: r for r in rows}
    assert "c-old" not in by_id and "一月的摘要" not in str(rows)           # the summary outside the dates does not leak
    assert [m["turn_id"] for m in by_id["c-new"]["matches"]] == [_tid(1)]    # this turn is not its own memory
    match = by_id["c-new"]["matches"][0]
    assert match["bot_name"] == "苹果" and match["date"] == "2026-05-02" and match["timeline"] == "当时的说法" and match["matched_by"] == "字面"
    other = by_id["c-other"]                                                  # a conversation only the turns found: named by its hit
    assert other["bot_name"] == "新闻" and other["summary"] == "" and other["matches"][0]["conversation_id"] == "c-other"
    assert "search" not in stubs                                              # dated search: no summary (dated by its update) is asked for


def test_a_ranged_search_returns_only_dated_hits(stubs, monkeypatch):
    monkeypatch.setattr(sys.modules["app.turn_memory"], "find", lambda owner, query, limit=5, **kw: [_hit("c-new", _tid(1)), _hit("c-x", _tid(2), date=None)])
    rows = access.recall_rows(OWNER, "苹果", 3, bot_ids=None, after="2026-05-01")
    assert [r["conversation_id"] for r in rows] == ["c-new"] and "search" not in stubs


def test_accurate_turn_hits_skip_the_summary_search_and_its_embedding(stubs):
    info = {}
    rows = access.recall_rows(OWNER, "苹果", 3, bot_ids=None, info=info)
    assert "search" not in stubs and {r["conversation_id"] for r in rows} == {"c-new", "c-other"}
    assert info["by_meaning"] == "literal_turns"


def test_without_turn_hits_the_summaries_answer(stubs, monkeypatch):
    monkeypatch.setattr(sys.modules["app.turn_memory"], "find", lambda *a, **k: [])
    rows = access.recall_rows(OWNER, "苹果", 3, bot_ids=None)
    assert "search" in stubs and {r["conversation_id"] for r in rows} == {"c-old", "c-new"}


def test_a_failing_turn_index_falls_back_to_the_summaries(stubs, monkeypatch, caplog):
    def down(*a, **k):
        raise ConnectionError("https://openrouter.example/key-123")
    monkeypatch.setattr(sys.modules["app.turn_memory"], "find", down)
    rows = access.recall_rows(OWNER, "苹果", 3, bot_ids=None)
    assert {r["conversation_id"] for r in rows} == {"c-old", "c-new"} and "key-123" not in caplog.text and "ConnectionError" in caplog.text


def test_the_question_just_saved_is_not_an_earlier_memory(stubs, monkeypatch):
    monkeypatch.setattr(sys.modules["app.turn_memory"], "find", lambda *a, **k: [])
    from app import agent_recall as recall
    asked = {"kind": "questions", "conversation_id": "c-here", "title": "", "date": "2026-05-02", "summary": "刚存下的这个问题", "bot_id": None, "bot_name": None}
    monkeypatch.setattr(recall, "search", lambda *a, **k: [asked, {**asked, "kind": "summary", "summary": "之前的摘要"}])
    monkeypatch.setattr(access, "_current_conversation", lambda turn_id: "c-here")
    rows = access.recall_rows(OWNER, "苹果", 3, bot_ids=[BOT_A], turn_id=_tid(9))
    assert [r["summary"] for r in rows] == ["之前的摘要"]


def test_hits_without_a_bot_are_named_from_their_conversation(db):
    from app.agent_chat_models import AgentBot
    Base.metadata.create_all(engine, tables=[AgentBot.__table__])
    cid = _conversation(OWNER, 1, bot_id=BOT_A)
    with SessionLocal() as s:
        s.merge(AgentBot(id=uuid.UUID(BOT_A), owner_hash=owner_hash(OWNER), name="苹果"))
        s.commit()
    [hit] = access._name_bots(owner_hash(OWNER), [{"conversation_id": cid, "turn_id": _tid(1), "bot_name": None}])
    assert hit["bot_name"] == "苹果" and hit["bot_id"] == BOT_A


def test_an_empty_scope_finds_nothing_and_asks_nobody(stubs):
    assert access.recall_rows(OWNER, "苹果", 3, bot_ids=[]) == [] and "find" not in stubs and "search" not in stubs


def test_the_limit_is_capped_at_five(stubs):
    access.recall_rows(OWNER, "苹果", 50, bot_ids=None)
    assert stubs["find"][0] == 5


def test_a_failing_timeline_leaves_the_hits(stubs, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(sys.modules["app.memory_timeline"], "annotate", boom)
    rows = access.recall_rows(OWNER, "苹果", 3, bot_ids=None)
    assert any(r.get("matches") for r in rows)


def test_the_tool_arguments_validate_dates():
    from app.agent_tool_catalog import ReadTurnArgs, RecallArgs
    assert RecallArgs(query="苹果", after="2026-05-01", before="2026-05-31").limit == 3
    for bad in ({"after": "2026-13-01"}, {"before": "5/1/2026"}, {"after": "2026-06-01", "before": "2026-05-01"}):
        with pytest.raises(ValueError):
            RecallArgs(query="苹果", **bad)
    assert ReadTurnArgs(turn_id=_tid(1)).conversation_id is None
    with pytest.raises(ValueError):
        ReadTurnArgs(turn_id=_tid(1), conversation_id="nope")


# --- the database: who may read a turn or a conversation ---------------------------------------------------------------

@pytest.fixture
def db(disposable_database):
    Base.metadata.create_all(engine, tables=[AgentConversation.__table__, AgentMessage.__table__, AgentConversationSummary.__table__])
    with SessionLocal() as s:
        s.query(AgentConversation).delete()
        s.commit()


def _conversation(credential, n, *, bot_id=None, archived=False, origin=None, question="我问了什么", answer="我得到了什么"):
    from datetime import UTC, datetime

    from app import agent_chat_store as store

    async def run():
        try:
            cid = await store.create_conversation(credential)
            await store.append_message(cid, _tid(n), "user", question)
            await store.append_message(cid, _tid(n), "assistant", answer)
            return cid
        finally:
            await store.engine.dispose()
    cid = asyncio.run(run())
    with SessionLocal() as s:
        row = s.get(AgentConversation, uuid.UUID(cid))
        row.bot_id = uuid.UUID(bot_id) if bot_id else None
        row.origin = origin
        row.archived_at = datetime.now(UTC) if archived else None
        s.commit()
    return cid


def _tool(name, args, context, is_owner=True):
    from app import agent_chat_store as store
    from app.agent_workflow import tools

    async def run():
        try:
            return await tools._dispatch(name, args, context, is_owner, None)
        finally:
            await store.engine.dispose()
    return asyncio.run(run())


def test_a_conversation_is_readable_only_by_its_owner_within_scope(db):
    mine = _conversation(OWNER, 1, bot_id=BOT_A)
    theirs = _conversation("someone else", 2, bot_id=BOT_A)
    owner = owner_hash(OWNER)
    assert access.conversation_allowed(owner, mine, None) and access.conversation_allowed(owner, mine, [BOT_A])
    assert not access.conversation_allowed(owner, mine, [BOT_B]) and not access.conversation_allowed(owner, mine, [])
    assert not access.conversation_allowed(owner, theirs, None) and not access.conversation_allowed(owner, "bad", None)


def test_archived_and_ruler_conversations_are_never_readable(db):
    owner = owner_hash(OWNER)
    assert not access.conversation_allowed(owner, _conversation(OWNER, 1, archived=True), None)
    assert not access.conversation_allowed(owner, _conversation(OWNER, 2, origin="ruler"), None)


def test_read_turn_reads_the_exact_turn_of_another_conversation_with_no_citations(db):
    other = _conversation(OWNER, 5, bot_id=BOT_A, question="英伟达怎么样", answer="当时的回答")
    here = _conversation(OWNER, 6)
    got = _tool("read_turn", {"turn_id": _tid(5), "conversation_id": other}, _ctx(cid=here, bot_is_default=True, bot_id=BOT_B))
    assert got["ok"] and got["label"] == "往事，不是证据" and "不是证据" in got["note"]
    [turn] = got["data"]
    assert turn["turn_id"] == _tid(5) and turn["conversation_id"] == other
    assert turn["user_messages"] == ["英伟达怎么样"] and turn["answer"] == "当时的回答" and "sources" not in turn


def test_a_specialist_cannot_read_another_bots_turn_or_conversation(db):
    theirs = _conversation(OWNER, 5, bot_id=BOT_B)
    here = _conversation(OWNER, 6, bot_id=BOT_A)
    context = _ctx(cid=here, bot_id=BOT_A)
    refused = _tool("read_turn", {"turn_id": _tid(5), "conversation_id": theirs}, context)
    assert not refused["ok"] and refused["error_code"] == "turn_not_found"
    refused = _tool("read_past_conversation", {"conversation_id": theirs, "limit": 3, "include_user": True}, context)
    assert not refused["ok"] and refused["error_code"] == "conversation_not_found"
    own = _tool("read_past_conversation", {"conversation_id": here, "limit": 3, "include_user": True}, context)
    assert own["ok"] and own["data"][0]["conversation_id"] == here


def test_a_guest_or_an_unscoped_bot_cannot_read_across_conversations(db):
    other = _conversation(OWNER, 5)
    here = _conversation(OWNER, 6)
    guest = _tool("read_turn", {"turn_id": _tid(5), "conversation_id": other}, _ctx(cid=here), is_owner=False)
    assert not guest["ok"] and guest["error_code"] == "owner_login_required"
    nameless = _tool("read_past_conversation", {"conversation_id": other, "limit": 3, "include_user": False}, _ctx(cid=here, bot_name="没有编号"))
    assert not nameless["ok"] and nameless["error_code"] == "conversation_not_found"
    legacy = _tool("read_past_conversation", {"conversation_id": other, "limit": 3, "include_user": False}, _ctx(cid=here))
    assert legacy["ok"] and legacy["label"] == "往事，不是证据"


def test_another_owners_or_archived_conversation_is_not_found(db):
    foreign = _conversation("someone else", 5)
    archived = _conversation(OWNER, 6, archived=True)
    here = _conversation(OWNER, 7)
    for target in (foreign, archived):
        got = _tool("read_turn", {"turn_id": _tid(5 if target == foreign else 6), "conversation_id": target}, _ctx(cid=here, bot_is_default=True, bot_id=BOT_A))
        assert not got["ok"] and got["error_code"] == "turn_not_found"
        got = _tool("read_past_conversation", {"conversation_id": target, "limit": 3, "include_user": True}, _ctx(cid=here, bot_is_default=True, bot_id=BOT_A))
        assert not got["ok"] and got["error_code"] == "conversation_not_found"


def test_read_turn_of_another_conversation_names_its_bot(db):
    from app.agent_chat_models import AgentBot
    Base.metadata.create_all(engine, tables=[AgentBot.__table__])
    other = _conversation(OWNER, 5, bot_id=BOT_A, question="英伟达怎么样", answer="当时的回答")
    with SessionLocal() as s:
        s.merge(AgentBot(id=uuid.UUID(BOT_A), owner_hash=owner_hash(OWNER), name="苹果"))
        s.commit()
    turn = access.read_other_turn(owner_hash(OWNER), other, _tid(5), None)
    assert turn["bot_id"] == BOT_A and turn["bot_name"] == "苹果" and turn["cut"] is False


def test_an_answer_at_the_reader_cap_is_marked_cut(monkeypatch):
    from app import chat_history_search as history
    monkeypatch.setattr(access, "conversation_allowed", lambda *a: True)
    monkeypatch.setattr(access, "_bot_of", lambda *a: (None, None))
    cid = str(uuid.uuid4())
    monkeypatch.setattr(history, "read_turn", lambda *a: {"question": "问", "answer": "答" * history.ANSWER_MAX, "created_at": "2026-05-02T00:00:00+00:00"})
    assert access.read_other_turn(OWNER, cid, _tid(1), None)["cut"] is True
    monkeypatch.setattr(history, "read_turn", lambda *a: {"question": "问", "answer": "答", "created_at": "2026-05-02T00:00:00+00:00"})
    assert access.read_other_turn(OWNER, cid, _tid(1), None)["cut"] is False


def test_the_descriptions_say_how_to_read_an_original_from_another_bot():
    from app.agent_tool_catalog import definitions
    from app.kernel import lazy
    recall = definitions()["recall_conversations"].description
    assert "more_tools" in recall and "BOTH conversation_id and turn_id" in recall and "not evidence of a current fact" in recall
    turn = definitions()["read_turn"].description
    assert "THIS conversation" not in turn and "another conversation" in turn and "cut off" in turn
    assert "any bot" not in definitions()["read_past_conversation"].description
    assert "conversation_id" in lazy.LAZY_SUMMARIES["read_turn"] and "不是证据" in lazy.LAZY_SUMMARIES["read_past_conversation"]
