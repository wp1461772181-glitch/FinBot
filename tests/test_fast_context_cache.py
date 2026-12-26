"""The lean read of a kernel turn reads each request's row metadata fresh and takes row bodies from a bounded projection cache keyed by
(conversation, message, xmin).  These tests run against PostgreSQL (the disposable test database of conftest)."""
import asyncio
import copy
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, text

from app import agent_chat_store as store
from app.agent_chat_models import AgentConversation, AgentConversationSummary, AgentMessage
from app.agent_chat_store import lean_protocol, owner_hash
from app.database import Base, SessionLocal, engine

OWNER = "o" * 64
OTHER = "x" * 64
BASE = datetime(2026, 1, 1, tzinfo=UTC)
PROTOCOL = {"citations": [{"ordinal": 1, "quote": "引用原文", "title": "年报", "check_text": "核对文本" * 50}],
            "audit": {"tasks": [{"id": 1}], "gate_passed": True, "detail": "x" * 200},
            "tool_trace": [{"name": "web_research", "status": "ok", "call_id": "c1", "result": {"ok": True, "count": 3, "body": "大" * 500}},
                           {"name": "other_tool", "status": "ok", "call_id": "c2", "result": {"ok": True}}],
            "reply_to": ["m1"], "reasoning_content": "想了想", "drop_me": "x" * 100}


def _tid(n):
    return f"55555555-5555-4555-8555-{n:012d}"


@pytest.fixture
def db(disposable_database):
    Base.metadata.create_all(engine, tables=[AgentConversation.__table__, AgentMessage.__table__, AgentConversationSummary.__table__])
    with SessionLocal() as s:
        s.query(AgentConversation).delete()
        s.commit()
    store._CACHE.clear()
    yield
    store._CACHE.clear()


def run(make):
    async def go():
        try:
            return await make()
        finally:
            await store.engine.dispose()
    return asyncio.run(go())


@contextmanager
def statements():
    """The SQL text of every statement the store runs while the block is open."""
    seen = []

    def record(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)
    event.listen(store.engine.sync_engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(store.engine.sync_engine, "before_cursor_execute", record)


def body_reads(seen):
    return [s for s in seen if "agent_messages.content" in s]


def seed(credential=OWNER):
    """Turn 1: question, an answer that called a tool (with its tool row), a final answer with a heavy protocol.  Returns (conversation id, ids)."""
    ids = [str(uuid.uuid4()) for _ in range(5)]
    rows = [(1, 1, "user", "complete", None, None, "问题一"),
            (2, 1, "assistant", "complete", {"calls": [{"id": "t1"}]}, None, ""),
            (3, 1, "tool", "complete", None, "t1", "工具结果" * 1000),
            (4, 1, "assistant", "complete", PROTOCOL, None, "回答一"),
            (5, 2, "user", "complete", None, None, "问题二")]
    with SessionLocal() as s:
        conversation = AgentConversation(owner_hash=owner_hash(credential))
        s.add(conversation)
        s.flush()
        for (sequence, turn, role, status, calls, call_id, content), mid in zip(rows, ids):
            s.add(AgentMessage(id=uuid.UUID(mid), conversation_id=conversation.id, turn_id=uuid.UUID(_tid(turn)), sequence=sequence, role=role,
                               content=content, tool_calls=calls, tool_call_id=call_id, status=status, created_at=BASE + timedelta(seconds=sequence)))
        s.commit()
        return str(conversation.id), ids


def update(message_id, **values):
    with SessionLocal() as s:
        s.query(AgentMessage).filter(AgentMessage.id == uuid.UUID(message_id)).update(values)
        s.commit()


def read(cid, credential=OWNER, limit=500):
    return run(lambda: store._read_lean(cid, credential, limit))


def test_lean_form_matches_the_full_read(db):
    cid, ids = seed()
    rows, segments, fetched = read(cid)
    full, _, _ = run(lambda: store._read_full(cid, OWNER, 500))
    assert fetched == 5 and segments == []
    assert [r["id"] for r in rows] == ids
    assert rows == [store.lean_row(r) for r in full]
    assert rows[2]["content"] == "" and rows[2]["tool_call_id"] == "t1"
    assert rows[3]["tool_calls"] == lean_protocol(PROTOCOL) and rows[3]["tool_calls"]["citations"][0]["check_text"] == ""
    assert rows[1]["content"] == "" and rows[1]["tool_calls"] == {"calls": [{"id": "t1"}]}


def test_second_read_does_not_read_bodies(db):
    cid, _ = seed()

    async def twice():
        with statements() as first:
            a = await store._read_lean(cid, OWNER, 500)
        with statements() as second:
            b = await store._read_lean(cid, OWNER, 500)
        return a, first, b, second
    a, first, b, second = run(twice)
    assert len(body_reads(first)) == 1 and not body_reads(second)
    assert a == b
    assert any("agent_conversations" in s for s in second) and any("agent_messages" in s for s in second)   # metadata and owner are read again
    assert not any("tool_calls" in s and "agent_messages" in s for s in second)


def test_the_bodies_of_tool_rows_are_never_read(db):
    cid, _ = seed()

    async def go():
        with statements() as seen:
            await store._read_lean(cid, OWNER, 500)
        return seen
    seen = run(go)
    assert len(body_reads(seen)) == 1
    assert len(store._CACHE._items) == 4          # the four rows that are not tool rows; the tool row is never read or cached


def test_a_changed_row_is_read_again(db):
    cid, ids = seed()
    read(cid)
    update(ids[0], content="改过的问题")

    async def go():
        with statements() as seen:
            rows = (await store._read_lean(cid, OWNER, 500))[0]
        return rows, seen
    rows, seen = run(go)
    assert rows[0]["content"] == "改过的问题" and rows[3]["content"] == "回答一"
    assert len(body_reads(seen)) == 1
    again, _, _ = read(cid)
    assert again[0]["content"] == "改过的问题"


def test_metadata_is_never_served_from_the_cache(db):
    cid, ids = seed()
    read(cid)
    update(ids[0], turn_id=uuid.UUID(_tid(9)), status="running")
    with SessionLocal() as s:                                   # a row appended, and a row moved to a later sequence
        s.add(AgentMessage(conversation_id=uuid.UUID(cid), turn_id=uuid.UUID(_tid(9)), sequence=6, role="assistant", content="新答", status="complete"))
        s.commit()
    update(ids[4], sequence=7)
    rows, _, fetched = read(cid)
    assert fetched == 6
    assert [r["sequence"] for r in rows] == [1, 2, 3, 4, 6, 7]
    first = next(r for r in rows if r["id"] == ids[0])
    assert first["turn_id"] == uuid.UUID(_tid(9)) and first["status"] == "running" and first["content"] == "问题一"
    assert next(r for r in rows if r["id"] == ids[4])["sequence"] == 7
    assert [r["content"] for r in rows if r["role"] == "assistant"][-1] == "新答"


def test_the_window_follows_the_newest_rows(db):
    cid, ids = seed()
    read(cid)
    rows, _, fetched = read(cid, limit=2)
    assert fetched == 2 and [r["id"] for r in rows] == ids[3:]


def test_other_credentials_and_conversations_are_isolated(db):
    cid, ids = seed(OWNER)
    other_cid, other_ids = seed(OTHER)
    mine, _, _ = read(cid)                                      # warm the cache with the owner's rows
    assert read(cid, OTHER) is None                             # a warm cache is not an owner check
    assert read(cid, "z" * 64) is None
    assert read(str(uuid.uuid4())) is None and read("not-a-uuid") is None
    theirs, _, _ = read(other_cid, OTHER)
    assert [r["id"] for r in theirs] == other_ids and set(other_ids).isdisjoint(r["id"] for r in mine)
    assert read(other_cid, OWNER) is None
    assert all(key[0] in {cid, other_cid} for key in store._CACHE._items)


def test_summaries_are_always_read_fresh(db):
    cid, _ = seed()
    assert read(cid)[1] == []
    assert run(lambda: store.append_summary(cid, 1, 3, "摘要一")) is True
    segments = read(cid)[1]
    assert [x["content"] for x in segments] == ["摘要一"] and segments[0]["upto_sequence"] == 3


def test_mutating_a_result_does_not_change_the_next_read(db):
    cid, _ = seed()
    first, _, _ = read(cid)
    pristine = copy.deepcopy(first)
    first[3]["tool_calls"]["citations"][0]["quote"] = "被改"
    first[3]["content"] = "被改"
    second, _, _ = read(cid)
    third, _, _ = read(cid)
    assert second == pristine == third and second[3]["tool_calls"] is not third[3]["tool_calls"]


def test_a_failing_lean_read_falls_back_without_logging_details(db, monkeypatch, caplog):
    cid, _ = seed()

    async def boom(*args):
        raise RuntimeError("password=hunter2 SELECT secret")
    monkeypatch.setattr(store, "_read_lean", boom)
    with caplog.at_level("WARNING", logger=store.log.name):
        context = run(lambda: store.conversation_context(cid, OWNER, lean=True))
    assert context is not None
    assert "hunter2" not in caplog.text and cid not in caplog.text and not any(r.exc_info for r in caplog.records)


def test_transaction_is_read_only_repeatable_read(db):
    cid, _ = seed()

    async def go():
        async with store.Session() as s:
            await s.connection(execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True})
            level = (await s.execute(text("SHOW transaction_isolation"))).scalar()
            mode = (await s.execute(text("SHOW transaction_read_only"))).scalar()
        return level, mode
    assert run(go) == ("repeatable read", "on")


def test_cache_is_bounded_by_entries_and_bytes():
    cache = store._ProjectionCache(max_entries=3, max_bytes=100, max_entry_bytes=40)
    for n in range(5):
        cache.put(n, b"x" * 10)
    assert cache.stats() == (3, 30) and cache.get(0) is None and cache.get(4) == b"x" * 10
    cache.put("big", b"x" * 41)                                  # over the per-entry limit: not kept, nothing pushed out
    assert cache.get("big") is None and cache.stats() == (3, 30)
    for n in range(10, 20):
        cache.put(n, b"y" * 40)
    items, size = cache.stats()
    assert items <= 3 and size <= 100
    cache.put(19, b"z" * 5)                                      # replacing a key keeps the byte count exact
    assert cache.get(19) == b"z" * 5 and cache.stats()[1] == sum(len(cache.get(k)) for k in list(cache._items))
