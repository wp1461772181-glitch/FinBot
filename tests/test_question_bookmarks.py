import hashlib
import uuid
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import question_bookmarks as bookmarks
from app.agent_chat_models import AgentConversation, AgentConversationTitle, AgentMessage, QuestionBookmark
from app.agent_tasks import POST_NOTE
from app.database import Base, SessionLocal, engine


def _hash(credential: str) -> str:
    return hashlib.sha256(credential.encode()).hexdigest()


def _person():
    credential = f"owner-{uuid.uuid4().hex}"
    return {"credential": credential, "hash": _hash(credential), "headers": {"X-Chat-Session": credential}}


@pytest.fixture()
def api(monkeypatch):
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr("app.agent_chat_identity.owner_credential_matches", lambda value: str(value).startswith("owner-"))
    app = FastAPI()
    app.include_router(bookmarks.router)
    return TestClient(app)


@pytest.fixture()
def owner():
    return _person()


@pytest.fixture()
def other():
    return _person()


def _chat(owner_hash, turns, **conversation):
    """One conversation with ``turns``: each a list of (role, content, status, tool_calls).  Returns (conversation id, [turn ids])."""
    cid, tids = uuid.uuid4(), []
    with SessionLocal() as db:
        db.add(AgentConversation(id=cid, owner_hash=owner_hash, **conversation))
        db.flush()
        sequence = 0
        for rows in turns:
            tid = uuid.uuid4()
            tids.append(tid)
            for role, content, status, calls in rows:
                sequence += 1
                db.add(AgentMessage(conversation_id=cid, turn_id=tid, sequence=sequence, role=role, content=content, status=status, tool_calls=calls))
        db.commit()
    return cid, tids


def _turn(question="NVDA 还能买吗？", answer="先看估值。"):
    return [("user", question, "complete", None), ("assistant", answer, "complete", None)]


def _url(cid, tid):
    return f"/agent-chat/bookmarks/{cid}/{tid}"


def _save(api, person, cid, tid):
    return api.put(_url(cid, tid), headers=person["headers"])


def _list(api, person, **params):
    got = api.get("/agent-chat/bookmarks", params=params, headers=person["headers"])
    assert got.status_code == 200
    return got.json()


def _count(where=None):
    with SessionLocal() as db:
        query = select(func.count()).select_from(QuestionBookmark)
        return db.scalar(query.where(where) if where is not None else query)


def test_owner_only_and_no_store(api, owner):
    cid, (tid,) = _chat(owner["hash"], [_turn()])
    assert api.get("/agent-chat/bookmarks").status_code == 403
    assert api.get("/agent-chat/bookmarks", headers={"X-Chat-Session": "guest-1"}).status_code == 403
    assert api.put(_url(cid, tid)).status_code == 403
    assert api.delete(_url(cid, tid), headers={"X-Chat-Session": "guest-1"}).status_code == 403
    got = api.get("/agent-chat/bookmarks", headers=owner["headers"])
    assert got.headers["cache-control"] == "no-store"
    assert api.put(_url(cid, tid), headers=owner["headers"]).headers["cache-control"] == "no-store"


def test_save_list_and_remove_are_idempotent(api, owner):
    bot = uuid.uuid4()
    cid, (tid,) = _chat(owner["hash"], [_turn("茅台怎么看？", "先看估值。")], bot_id=bot)
    assert _list(api, owner) == {"items": [], "has_more": False}
    for _ in range(2):
        put = _save(api, owner, cid, tid)
        assert put.status_code == 200 and put.json() == {"saved": True}
    assert _count(QuestionBookmark.conversation_id == cid) == 1
    body = _list(api, owner, conversation_id=str(cid))
    assert body["has_more"] is False and len(body["items"]) == 1
    item = body["items"][0]
    assert set(item) == {"conversation_id", "turn_id", "bot_id", "question", "created_at", "saved_at"}
    assert (item["conversation_id"], item["turn_id"], item["bot_id"], item["question"]) == (str(cid), str(tid), str(bot), "茅台怎么看？")
    with SessionLocal() as db:
        asked = db.scalar(select(AgentMessage.created_at).where(AgentMessage.conversation_id == cid, AgentMessage.role == "user"))
    assert datetime.fromisoformat(item["created_at"]) == asked
    assert datetime.fromisoformat(item["saved_at"]).tzinfo is not None
    for _ in range(2):
        gone = api.delete(_url(cid, tid), headers=owner["headers"])
        assert gone.status_code == 200 and gone.json() == {"saved": False}
    assert _list(api, owner)["items"] == []
    with SessionLocal() as db:       # the chat itself is untouched
        assert db.scalar(select(func.count()).select_from(AgentMessage).where(AgentMessage.conversation_id == cid)) == 2
        assert db.get(AgentConversation, cid) is not None


def test_get_writes_nothing(api, owner):
    cid, (tid,) = _chat(owner["hash"], [_turn()])
    _save(api, owner, cid, tid)
    before = _count()
    _list(api, owner, q="估值")
    _list(api, owner)
    assert _count() == before


def test_other_owner_cannot_save_see_or_remove(api, owner, other):
    cid, (tid,) = _chat(owner["hash"], [_turn()])
    assert _save(api, other, cid, tid).status_code == 404
    assert _save(api, other, uuid.uuid4(), uuid.uuid4()).status_code == 404     # same answer as a turn that does not exist: no owner info leaks
    _save(api, owner, cid, tid)
    assert _list(api, other)["items"] == []
    assert _list(api, other, conversation_id=str(cid))["items"] == []
    assert api.delete(_url(cid, tid), headers=other["headers"]).json() == {"saved": False}
    assert len(_list(api, owner)["items"]) == 1
    assert _count(QuestionBookmark.owner_hash == other["hash"]) == 0


def test_archived_ruler_and_system_turns_are_hidden_not_deleted(api, owner):
    live, (live_turn,) = _chat(owner["hash"], [_turn("活跃问题")])
    archived, (archived_turn,) = _chat(owner["hash"], [_turn("归档问题")])
    ruler, (ruler_turn,) = _chat(owner["hash"], [_turn("测试问题")], origin="ruler")
    system, (system_turn,) = _chat(owner["hash"], [[("user", f"【例行任务结果】日报\n{POST_NOTE}", "complete", None),
                                                    ("assistant", "已完成", "complete", None)]])
    tool_only, (tool_turn,) = _chat(owner["hash"], [[("assistant", "无提问", "complete", None), ("tool", "工具结果", "complete", None)]])
    assert _save(api, owner, live, live_turn).status_code == 200
    assert _save(api, owner, archived, archived_turn).status_code == 200
    for cid, tid in ((ruler, ruler_turn), (system, system_turn), (tool_only, tool_turn)):
        assert _save(api, owner, cid, tid).status_code == 404
    with SessionLocal() as db:
        db.add_all([QuestionBookmark(owner_hash=owner["hash"], conversation_id=ruler, turn_id=ruler_turn),
                    QuestionBookmark(owner_hash=owner["hash"], conversation_id=system, turn_id=system_turn),
                    QuestionBookmark(owner_hash=owner["hash"], conversation_id=tool_only, turn_id=tool_turn)])
        db.commit()
    assert {i["question"] for i in _list(api, owner)["items"]} == {"活跃问题", "归档问题"}

    with SessionLocal() as db:
        db.get(AgentConversation, archived).archived_at = datetime.now(UTC)
        db.commit()
    assert [i["question"] for i in _list(api, owner)["items"]] == ["活跃问题"]
    assert _save(api, owner, archived, archived_turn).status_code == 404
    assert _count(QuestionBookmark.conversation_id == archived) == 1           # hidden, not deleted
    with SessionLocal() as db:
        assert db.get(AgentConversation, archived) is not None
        db.get(AgentConversation, archived).archived_at = None
        db.commit()
    assert {i["question"] for i in _list(api, owner)["items"]} == {"活跃问题", "归档问题"}
    assert api.delete(_url(archived, archived_turn), headers=owner["headers"]).json() == {"saved": False}
    assert _count(QuestionBookmark.conversation_id == archived) == 0


def test_question_is_the_owner_message_never_a_tool_row(api, owner):
    cid, (tid,) = _chat(owner["hash"], [[("user", "真正的提问", "complete", None),
                                         ("assistant", "我去查一下", "complete", {"calls": [{"id": "c1", "name": "query_x"}]}),
                                         ("tool", "工具返回里的秘密词", "complete", None),
                                         ("assistant", "结论如下", "complete", None)]])
    _save(api, owner, cid, tid)
    assert [i["question"] for i in _list(api, owner)["items"]] == ["真正的提问"]
    assert _list(api, owner, q="秘密词")["items"] == []
    assert _list(api, owner, q="我去查一下")["items"] == []          # a step that called tools is not an answer
    assert len(_list(api, owner, q="结论如下")["items"]) == 1


def test_search_by_question_answer_and_title(api, owner):
    first, (t1,) = _chat(owner["hash"], [_turn("苹果财报怎么看", "毛利率稳定")])
    second, (t2,) = _chat(owner["hash"], [_turn("英伟达估值", "增速放缓")])
    third, (t3,) = _chat(owner["hash"], [_turn("腾讯回购", "100% 回购计划")])
    for cid, tid in ((first, t1), (second, t2), (third, t3)):
        _save(api, owner, cid, tid)
    with SessionLocal() as db:
        db.add(AgentConversationTitle(conversation_id=second, title="半导体笔记"))
        db.commit()
    assert [i["turn_id"] for i in _list(api, owner, q="财报")["items"]] == [str(t1)]
    assert [i["turn_id"] for i in _list(api, owner, q="增速")["items"]] == [str(t2)]
    assert [i["turn_id"] for i in _list(api, owner, q="半导体")["items"]] == [str(t2)]
    assert [i["turn_id"] for i in _list(api, owner, q="100%")["items"]] == [str(t3)]
    assert _list(api, owner, q="%")["items"] == _list(api, owner, q="100%")["items"]      # a wildcard character means itself
    assert _list(api, owner, q="_")["items"] == []
    assert len(_list(api, owner, q="  ")["items"]) == 3                                   # blank means no filter
    assert _list(api, owner, q="没有这个词")["items"] == []
    assert [i["turn_id"] for i in _list(api, owner, conversation_id=str(first))["items"]] == [str(t1)]


def test_pagination_newest_bookmark_first(api, owner):
    for n in range(3):
        cid, (tid,) = _chat(owner["hash"], [_turn(f"问题{n}")])
        _save(api, owner, cid, tid)
    page = _list(api, owner, limit=2)
    assert [i["question"] for i in page["items"]] == ["问题2", "问题1"] and page["has_more"] is True
    page = _list(api, owner, limit=2, offset=2)
    assert [i["question"] for i in page["items"]] == ["问题0"] and page["has_more"] is False
    assert _list(api, owner, limit=3)["has_more"] is False
    assert _list(api, owner, limit=1, offset=5) == {"items": [], "has_more": False}
    for bad in ({"limit": 0}, {"limit": 101}, {"offset": -1}, {"q": "x" * 101}, {"conversation_id": "nope"}):
        assert api.get("/agent-chat/bookmarks", params=bad, headers=owner["headers"]).status_code == 422


def test_deleting_the_conversation_row_removes_its_bookmarks(api, owner):
    cid, (tid,) = _chat(owner["hash"], [_turn()])
    _save(api, owner, cid, tid)
    with SessionLocal() as db:
        db.delete(db.get(AgentConversation, cid))
        db.commit()
    assert _count(QuestionBookmark.conversation_id == cid) == 0
    assert _list(api, owner)["items"] == []


def test_routes_are_registered_as_web_only():
    from app.kernel.operation_registry import OPERATION_REGISTRY
    for method in ("PUT", "DELETE"):
        assert "exempt" in OPERATION_REGISTRY[(method, "/agent-chat/bookmarks/{conversation_id}/{turn_id}")]
