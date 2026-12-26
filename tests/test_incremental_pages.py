"""The history page of a long conversation is chosen in SQL from narrow turn metadata, only the chosen turns' rows are read, and an
idle poll that matches the conversation's version answers ``unchanged`` before any row body is read.  The real-database tests run against
PostgreSQL (the disposable test database of conftest)."""
import asyncio
import json
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.agent_chat_models import AgentConversation, AgentConversationSummary, AgentMessage
from app.agent_chat_store import _eligible_turn_groups, _is_postgres, _select_message_page, compaction_notices, owner_hash
from app.database import Base, SessionLocal, engine

OWNER = "o" * 64
OTHER = "x" * 64
CALLS = {"calls": [{"id": "call-1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}]}
BASE = datetime(2026, 1, 1, tzinfo=UTC)


def _tid(n):
    return f"44444444-4444-4444-8444-{n:012d}"


@pytest.fixture
def db(disposable_database):
    Base.metadata.create_all(engine, tables=[AgentConversation.__table__, AgentMessage.__table__, AgentConversationSummary.__table__])
    with SessionLocal() as s:
        s.query(AgentConversation).delete()
        s.commit()


def run(make):
    """Run one coroutine on its own loop; the store's pool is bound to a loop, so it is closed afterwards."""
    from app import agent_chat_store as store

    async def go():
        try:
            return await make()
        finally:
            await store.engine.dispose()
    return asyncio.run(go())


def seed(credential, rows):
    """rows: (sequence, turn number, role, status, tool_calls, content); only the first three are required.  Returns the conversation id."""
    with SessionLocal() as s:
        conversation = AgentConversation(owner_hash=owner_hash(credential))
        s.add(conversation)
        s.flush()
        for item in rows:
            sequence, turn, role, *rest = item
            status = rest[0] if len(rest) > 0 else "complete"
            calls = rest[1] if len(rest) > 1 else None
            content = rest[2] if len(rest) > 2 else f"{role} {sequence} 内容"
            s.add(AgentMessage(conversation_id=conversation.id, turn_id=uuid.UUID(_tid(turn)), sequence=sequence, role=role, content=content,
                               tool_calls=calls, status=status, created_at=BASE + timedelta(seconds=sequence)))
        s.commit()
        return str(conversation.id)


def simple_turns(credential, count, size=0):
    rows = []
    for n in range(1, count + 1):
        rows.append((2 * n - 1, n, "user", "complete", None, f"问题 {n}" + "问" * size))
        rows.append((2 * n, n, "assistant", "complete", None, f"回答 {n}" + "答" * size))
    return seed(credential, rows)


# A conversation with every kind of turn the page has to choose among (turn number: what it is).
MIXED = [
    (1, 1, "user"), (2, 1, "assistant"),                                                    # 1 plain
    (3, 2, "user"), (4, 3, "user"), (5, 2, "assistant", "complete", CALLS), (6, 2, "tool"),  # 2 and 3 ran together:
    (7, 3, "assistant"), (8, 2, "assistant"),                                               #   3 is answered before 2 ends
    (9, 4, "user"), (10, 4, "assistant", "running"),                                        # 4 not finished
    (11, 5, "assistant"), (12, 5, "assistant"),                                             # 5 does not start with the owner
    (13, 6, "user"), (14, 6, "assistant", "complete", CALLS),                               # 6 ends on a tool request: still running
    (15, 7, "user"), (16, 7, "assistant", "failed"),                                        # 7 failed
    (17, 8, "user"), (18, 8, "user"), (19, 8, "assistant"),                                 # 8 two messages of the owner
    (20, 9, "user"), (21, 9, "assistant", "cancelled", {"citations": []}),                  # 9 cancelled, protocol without calls
    (22, 10, "user"), (23, 10, "assistant", "complete", {"calls": []}),                     # 10 empty calls: an answer
    (24, 11, "user"), (25, 11, "assistant", "complete", ["x"]),                             # 11 protocol is not an object: an answer
    (26, 12, "user"), (27, 12, "assistant", "complete", {"calls": "x"}),                    # 12 truthy calls: running
    (28, 13, "user"), (29, 13, "assistant", "complete", {"calls": {}}),                     # 13 empty calls: an answer
    (30, 14, "user"), (31, 14, "assistant", "complete", {"calls": {"a": 1}}),               # 14 truthy calls: running
    (32, 15, "user"), (33, 15, "assistant", "complete", "calls"),                           # 15 protocol is a string: an answer
]
MIXED_ELIGIBLE = {1, 2, 3, 7, 8, 9, 10, 11, 13, 15}


def oracle(cid, before=None, limit=20):
    """The earlier choice, made in Python over every row of the conversation."""
    with SessionLocal() as s:
        rows = s.query(AgentMessage).filter(AgentMessage.conversation_id == uuid.UUID(cid)).order_by(AgentMessage.sequence).all()
        selected, has_more, next_before = _select_message_page(_eligible_turn_groups(rows), before, limit)
        return [str(m.id) for group in selected for m in group], has_more, next_before


def page(cid, credential=OWNER, **kwargs):
    from app import agent_chat_store as store
    return run(lambda: store.owned_message_page(cid, credential, **kwargs))


def version(cid, credential=OWNER):
    from app import agent_chat_store as store
    return run(lambda: store.message_version(cid, credential))


def ids(result):
    return [m["id"] for m in result["messages"]]


@contextmanager
def watching():
    """Every statement the store sends, and how many message rows were built from them."""
    from app import agent_chat_store as store
    statements, loaded = [], []
    sync_engine = store.engine.sync_engine

    def before(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    def load(target, context):
        loaded.append(target.id)

    event.listen(sync_engine, "before_cursor_execute", before)
    event.listen(AgentMessage, "load", load)
    try:
        yield statements, loaded
    finally:
        event.remove(sync_engine, "before_cursor_execute", before)
        event.remove(AgentMessage, "load", load)


# ---- the choice of turns -----------------------------------------------------------------------------------------------------

def test_sql_choice_matches_the_python_choice_for_every_kind_of_turn(db):
    cid = seed(OWNER, MIXED)
    everything = page(cid, limit_turns=None)
    turns = {m["turn_id"] for m in everything["messages"]}
    assert turns == {_tid(n) for n in MIXED_ELIGIBLE}
    assert everything["has_more"] is False and everything["next_before"] is None
    for limit in (1, 2, 3, 4, 5, 9, 10, 11, 50, None):
        for before in (None, 1, 2, 3, 4, 7, 8, 9, 10, 17, 19, 21, 23, 25, 29, 33, 34, 1000):
            expected_ids, expected_more, expected_before = oracle(cid, before, limit)
            got = page(cid, before_sequence=before, limit_turns=limit)
            assert (ids(got), got["has_more"], got["next_before"]) == (expected_ids, expected_more, expected_before), (limit, before)


def test_following_next_before_walks_every_turn_once_even_when_turns_overlap(db):
    cid = seed(OWNER, MIXED)
    seen, before = [], None
    for _ in range(20):
        got = page(cid, before_sequence=before, limit_turns=2)
        assert (ids(got), got["has_more"], got["next_before"]) == oracle(cid, before, 2)
        seen.append(ids(got))
        if not got["has_more"]:
            break
        before = got["next_before"]
    flat = [i for chunk in seen for i in chunk]
    assert len(flat) == len(set(flat))
    assert set(flat) == set(ids(page(cid, limit_turns=None)))
    assert len(seen) == 5


def test_a_page_lists_whole_turns_in_the_order_they_were_answered_with_their_own_rows(db):
    cid = seed(OWNER, MIXED)
    got = page(cid, limit_turns=None)
    turn_order = []
    for m in got["messages"]:
        if m["turn_id"] not in turn_order:
            turn_order.append(m["turn_id"])
    assert turn_order == [_tid(n) for n in (1, 3, 2, 7, 8, 9, 10, 11, 13, 15)]      # 3 was answered (row 7) before 2 ended (row 8)
    turn_two = [m for m in got["messages"] if m["turn_id"] == _tid(2)]
    assert [m["role"] for m in turn_two] == ["user", "assistant", "tool", "assistant"]
    assert turn_two[1]["tool_calls"] == CALLS
    assert all(m["id"] and m["content"] for m in got["messages"])


def test_limits_are_clamped_like_before(db):
    cid = simple_turns(OWNER, 7)
    assert len(ids(page(cid, limit_turns=0))) == 2          # at least one turn
    assert len(ids(page(cid, limit_turns=1000))) == 14
    assert page(cid, limit_turns=2)["next_before"] == 11 and page(cid, limit_turns=2)["has_more"] is True


def test_a_conversation_with_nothing_complete_is_an_empty_page(db):
    cid = seed(OWNER, [(1, 1, "user"), (2, 1, "assistant", "running")])
    got = page(cid, limit_turns=6)
    assert got["messages"] == [] and got["has_more"] is False and got["next_before"] is None and got["compactions"] == []


def test_wrong_owner_unknown_or_malformed_conversation_gets_nothing(db):
    mine = simple_turns(OWNER, 3)
    theirs = simple_turns(OTHER, 2)
    assert page(mine, OTHER) is None and page(theirs, OWNER) is None
    assert page(str(uuid.uuid4()), OWNER) is None
    assert version(mine, OTHER) is None and version(theirs, OWNER) is None
    assert version(str(uuid.uuid4()), OWNER) is None and version("not-an-id", OWNER) is None
    got = page(mine, OWNER, limit_turns=None)
    assert len(got["messages"]) == 6
    with SessionLocal() as s:
        mine_rows = {str(m.id) for m in s.query(AgentMessage).filter(AgentMessage.conversation_id == uuid.UUID(mine))}
    assert set(ids(got)) == mine_rows           # nothing of the other owner's conversation came along, though turn ids are shared


def test_compaction_notices_are_the_same_as_from_every_row(db):
    cid = simple_turns(OWNER, 4)
    summary = json.dumps({"v": 2, "turns_compacted": 2, "total_compacted": 2, "focus": "测试"}, ensure_ascii=False)
    with SessionLocal() as s:
        s.add(AgentConversationSummary(conversation_id=uuid.UUID(cid), seq=1, from_sequence=1, upto_sequence=4, content=summary,
                                       created_at=BASE + timedelta(seconds=4, milliseconds=500)))
        s.add(AgentConversationSummary(conversation_id=uuid.UUID(cid), seq=2, from_sequence=1, upto_sequence=4, content="旧的自由文本",
                                       created_at=BASE + timedelta(seconds=6)))
        s.commit()
        rows = s.query(AgentMessage).filter(AgentMessage.conversation_id == uuid.UUID(cid)).order_by(AgentMessage.sequence).all()
        versions = s.query(AgentConversationSummary).filter(AgentConversationSummary.conversation_id == uuid.UUID(cid)).all()
        expected = compaction_notices(rows, versions)
    assert len(expected) == 1 and expected[0]["after_turn_id"] == _tid(2)
    got = page(cid, limit_turns=2)
    assert got["compactions"] == expected


# ---- no full materialization -----------------------------------------------------------------------------------------------------

def test_only_the_chosen_turns_rows_are_read(db):
    cid = simple_turns(OWNER, 40, size=20_000)
    from app import agent_chat_store as store
    with watching() as (statements, loaded):
        got = page(cid, limit_turns=3)
    assert len(got["messages"]) == 6 and got["has_more"] is True
    assert len(loaded) == 6 and set(str(i) for i in loaded) == set(ids(got))
    bodies = [s for s in statements if "agent_messages.content" in s]
    assert len(bodies) == 1 and "agent_messages.turn_id IN" in bodies[0] and "agent_messages.conversation_id" in bodies[0]
    metadata = [s for s in statements if "array_agg" in s]
    assert metadata and all("content" not in s and "FROM agent_messages WHERE conversation_id" in s for s in metadata)
    # tool_calls is only looked into on the few final rows being considered, chosen by id
    assert all(("m.id IN" in s) or ("turn_id IN" in s) for s in statements if "tool_calls" in s)
    assert not [s for s in statements if "agent_messages" in s and "ORDER BY agent_messages.sequence ASC" in s and "turn_id IN" not in s
                and "agent_messages.content" in s]
    assert store.engine is not None


def test_a_page_beyond_the_first_reads_only_its_own_turns(db):
    cid = simple_turns(OWNER, 30, size=5_000)
    with watching() as (statements, loaded):
        got = page(cid, before_sequence=41, limit_turns=4)
    assert len(got["messages"]) == 8 and got["messages"][0]["turn_id"] == _tid(17) and got["messages"][-1]["turn_id"] == _tid(20)
    assert len(loaded) == 8


def test_legacy_all_turns_reads_complete_turns_only_and_keeps_old_callers_working(db):
    cid = seed(OWNER, MIXED)
    from app import agent_chat_store as store
    messages = run(lambda: store.owned_messages(cid, OWNER))
    assert {m["turn_id"] for m in messages} == {_tid(n) for n in MIXED_ELIGIBLE}
    assert run(lambda: store.owned_messages(cid, OTHER)) is None


def test_a_stand_in_session_is_not_taken_for_postgres():
    assert _is_postgres(object()) is False


# ---- the version of a conversation -----------------------------------------------------------------------------------------------

def test_version_is_stable_while_nothing_is_written_and_reading_does_not_change_it(db):
    cid = simple_turns(OWNER, 3)
    first = version(cid)
    assert isinstance(first, str) and first and first == version(cid)
    page(cid, limit_turns=2)
    page(cid, limit_turns=None)
    assert version(cid) == first
    other = simple_turns(OWNER, 2)
    assert version(other) != first            # another conversation has its own


def test_version_reads_no_message_body_in_one_statement(db):
    cid = simple_turns(OWNER, 30, size=20_000)
    with watching() as (statements, loaded):
        assert version(cid)
    assert len(statements) == 1 and loaded == []
    assert "content" not in statements[0] and "tool_calls" not in statements[0] and "xmin" in statements[0]


def test_a_new_row_changes_the_version(db):
    from app import agent_chat_store as store
    cid = simple_turns(OWNER, 2)
    before = version(cid)

    async def add():
        await store.append_message(cid, _tid(3), "user", "新的问题")
    run(add)
    after_user = version(cid)
    assert after_user != before

    async def answer():
        await store.append_message(cid, _tid(3), "assistant", "新的回答")
    run(answer)
    assert version(cid) not in {before, after_user}


def test_rewriting_a_row_in_place_changes_the_version_and_the_page_shows_it(db):
    """The figure check is stored on the answer after the answer: same id, same sequence, only the row's content differs."""
    cid = simple_turns(OWNER, 2)
    before = version(cid)
    with SessionLocal() as s:
        final = s.query(AgentMessage).filter(AgentMessage.conversation_id == uuid.UUID(cid), AgentMessage.sequence == 4).one()
        final.tool_calls = {"reconciliation": {"checked": 3, "unmatched": []}}
        s.commit()
    assert version(cid) != before
    assert [m for m in page(cid)["messages"] if m["role"] == "assistant"][-1]["tool_calls"] == {"reconciliation": {"checked": 3, "unmatched": []}}
    again = version(cid)
    with SessionLocal() as s:
        final = s.query(AgentMessage).filter(AgentMessage.conversation_id == uuid.UUID(cid), AgentMessage.sequence == 4).one()
        final.status = "failed"       # a second rewrite of the same row
        s.commit()
    assert version(cid) != again


def test_moving_a_row_to_another_turn_changes_the_version_and_the_page(db):
    from app import agent_chat_store as store
    cid = seed(OWNER, [(1, 1, "user"), (2, 2, "user"), (3, 1, "assistant"), (4, 2, "assistant")])
    before = version(cid)
    with SessionLocal() as s:
        moved = s.query(AgentMessage).filter(AgentMessage.conversation_id == uuid.UUID(cid), AgentMessage.sequence == 2).one()
        moved_id = str(moved.id)
    assert run(lambda: store.move_message(cid, moved_id, _tid(1))) is True
    assert version(cid) != before
    got = page(cid, limit_turns=None)
    assert [(m["turn_id"], m["sequence"] if "sequence" in m else m["content"]) for m in got["messages"] if m["id"] == moved_id][0][0] == _tid(1)
    assert [m["turn_id"] for m in got["messages"]].count(_tid(1)) == 3


def test_a_deleted_row_and_a_new_summary_change_the_version(db):
    cid = simple_turns(OWNER, 3)
    v0 = version(cid)
    with SessionLocal() as s:
        s.add(AgentConversationSummary(conversation_id=uuid.UUID(cid), seq=1, from_sequence=1, upto_sequence=2,
                                       content=json.dumps({"v": 2, "turns_compacted": 1, "total_compacted": 1})))
        s.commit()
    v1 = version(cid)
    assert v1 != v0
    with SessionLocal() as s:
        s.query(AgentMessage).filter(AgentMessage.conversation_id == uuid.UUID(cid), AgentMessage.sequence == 6).delete()
        s.commit()
    v2 = version(cid)
    assert v2 not in {v0, v1}


def test_a_write_to_another_conversation_leaves_the_version_alone(db):
    from app import agent_chat_store as store
    mine = simple_turns(OWNER, 2)
    other = simple_turns(OWNER, 2)
    before = version(mine)

    async def add():
        await store.append_message(other, _tid(9), "user", "别处的问题")
    run(add)
    assert version(mine) == before


def test_a_write_after_the_version_was_taken_shows_in_the_next_version(db):
    """The browser keeps the version taken before its page was read; a row written afterwards must make the next poll differ."""
    from app import agent_chat_store as store
    cid = simple_turns(OWNER, 2)
    taken = version(cid)
    got = page(cid)

    async def add():
        await store.append_message(cid, _tid(8), "user", "页面读完之后")
    run(add)
    assert version(cid) != taken and "页面读完之后" not in json.dumps(got, ensure_ascii=False)


# ---- the endpoint ------------------------------------------------------------------------------------------------------------------

def get(cid, credential=OWNER, **kwargs):
    from app import agent_chat_stream as stream
    kwargs.setdefault("before", None)
    kwargs.setdefault("limit", 6)
    kwargs.setdefault("poll", True)
    kwargs.setdefault("since", None)
    return run(lambda: stream.get_messages(conversation_id=cid, x_chat_session=credential, **kwargs))


def test_first_poll_has_the_normal_shape_and_a_version(db):
    cid = simple_turns(OWNER, 9)
    body = get(cid)
    assert set(body) == {"messages", "has_more", "next_before", "compactions", "version"}
    assert body["version"] == version(cid)
    assert [m["content"] for m in body["messages"] if m["role"] == "user"] == [f"问题 {n}" for n in range(4, 10)]
    assert body["has_more"] is True and body["next_before"] == 7
    plain = get(cid, poll=False)
    assert plain == {k: v for k, v in body.items() if k != "version"}
    wide = get(cid, limit=20, poll=False)["messages"]
    assert len(wide) == 18
    assert [m["role"] for m in wide] == ["user", "assistant"] * 9
    assert [m["content"] for m in wide if m["role"] == "user"] == [f"问题 {n}" for n in range(1, 10)]


def test_a_poll_that_matches_is_unchanged_and_never_reads_a_row_body(db, monkeypatch):
    from app import agent_chat_stream as stream
    cid = simple_turns(OWNER, 9, size=1000)
    first = get(cid)

    async def forbidden(*args, **kwargs):
        raise AssertionError("a row body was loaded for an unchanged poll")
    monkeypatch.setattr(stream, "owned_message_page", forbidden)
    monkeypatch.setattr(stream, "message_texts", forbidden, raising=False)
    with watching() as (statements, loaded):
        body = get(cid, since=first["version"])
    assert body == {"unchanged": True, "version": first["version"], "messages": [], "has_more": False, "next_before": None}
    assert loaded == [] and len(statements) == 1 and "content" not in statements[0] and "tool_calls" not in statements[0]


def test_after_a_change_the_poll_returns_the_latest_turns_and_a_new_version(db):
    from app import agent_chat_store as store
    cid = simple_turns(OWNER, 9)
    first = get(cid)

    async def add():
        await store.append_message(cid, _tid(10), "user", "第十个问题")
        await store.append_message(cid, _tid(10), "assistant", "第十个回答")
    run(add)
    body = get(cid, since=first["version"])
    assert "unchanged" not in body and body["version"] != first["version"]
    assert [m["content"] for m in body["messages"] if m["role"] == "assistant"][-1] == "第十个回答"
    assert body["next_before"] == oracle(cid, None, 6)[2]
    assert get(cid, since=body["version"])["unchanged"] is True


def test_a_reconciliation_written_to_an_old_answer_is_not_hidden_by_unchanged(db):
    cid = simple_turns(OWNER, 9)
    first = get(cid)
    with SessionLocal() as s:
        final = s.query(AgentMessage).filter(AgentMessage.conversation_id == uuid.UUID(cid), AgentMessage.sequence == 18).one()
        final.tool_calls = {"reconciliation": {"checked": 1, "unmatched": ["营收"]}}
        s.commit()
    body = get(cid, since=first["version"])
    assert "unchanged" not in body
    assert body["messages"][-1]["reconciliation"] == {"checked": 1, "unmatched": ["营收"]}


def test_a_since_that_does_not_match_gets_the_latest_six_turns(db):
    cid = simple_turns(OWNER, 20)
    body = get(cid, since="something-the-browser-made-up")
    assert "unchanged" not in body and len(body["messages"]) == 12 and body["has_more"] is True
    assert body["messages"][-1]["content"] == "回答 20" and body["version"] == version(cid)


def test_poll_needs_the_owner_of_the_conversation_and_a_session(db):
    cid = simple_turns(OWNER, 3)
    token = version(cid)
    for credential in (OTHER, "z" * 64):
        with pytest.raises(HTTPException) as caught:
            get(cid, credential, since=token)
        assert caught.value.status_code == 404
    with pytest.raises(HTTPException) as caught:
        get(str(uuid.uuid4()), OWNER, since=token)
    assert caught.value.status_code == 404
    with pytest.raises(HTTPException) as caught:
        get(cid, None, since=token)
    assert caught.value.status_code == 404


def test_poll_is_for_the_newest_turns_only_and_since_alone_changes_nothing(db):
    cid = simple_turns(OWNER, 9)
    token = version(cid)
    older = get(cid, before=9, since=token)                     # a page behind the newest is never "unchanged" and has no version
    assert "unchanged" not in older and "version" not in older and len(older["messages"]) == 8
    plain = get(cid, poll=False, since=token)
    assert "unchanged" not in plain and "version" not in plain


def test_the_route_takes_poll_and_since_and_other_requests_are_unchanged(monkeypatch):
    from app import agent_chat_store as store
    from app import agent_chat_stream as stream

    async def current(conversation_id, credential):
        return None if credential == "stranger" else "v-1"

    async def one_page(*args, **kwargs):
        one_page.calls.append(kwargs)
        return {"messages": [{"id": "u1", "role": "user", "content": "问", "status": "complete", "turn_id": "t1", "tool_calls": None},
                             {"id": "a1", "role": "assistant", "content": "答", "status": "complete", "turn_id": "t1", "tool_calls": None}],
                "has_more": False, "next_before": None}
    one_page.calls = []
    monkeypatch.setattr(store, "message_version", current)
    monkeypatch.setattr(stream, "owned_message_page", one_page)
    app = FastAPI()
    app.include_router(stream.router)
    client = TestClient(app)
    url = "/agent-chat/conversations/c1/messages"
    headers = {"X-Chat-Session": "g" * 48}

    same = client.get(url, params={"poll": "true", "since": "v-1", "limit": 6}, headers=headers)
    assert same.status_code == 200
    assert same.json() == {"unchanged": True, "version": "v-1", "messages": [], "has_more": False, "next_before": None}
    assert one_page.calls == []

    fresh = client.get(url, params={"poll": "true", "since": "stale", "limit": 6}, headers=headers).json()
    assert fresh["version"] == "v-1" and [m["role"] for m in fresh["messages"]] == ["user", "assistant"] and fresh["compactions"] == []
    assert one_page.calls[-1]["limit_turns"] == 6 and one_page.calls[-1]["before_sequence"] is None

    ordinary = client.get(url, params={"limit": 6, "since": "v-1"}, headers=headers).json()
    assert "version" not in ordinary and "unchanged" not in ordinary
    assert client.get(url, params={"poll": "true", "since": "v-1"}, headers={"X-Chat-Session": "stranger"}).status_code == 404
    assert client.get(url, params={"poll": "true"}).status_code == 404
    assert client.get(url, params={"poll": "true", "since": "x" * 300}, headers=headers).status_code == 422
