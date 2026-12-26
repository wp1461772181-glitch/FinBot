"""Owner history search and the read of one earlier turn (app/chat_history_search.py).  Disposable Postgres; no network, no model."""
import uuid
from datetime import UTC, datetime

import pytest

from app.agent_chat_models import AgentConversation, AgentConversationTitle, AgentMessage
from app.agent_chat_store import owner_hash
from app.attachments import Attachment
from app.database import Base, SessionLocal, engine

OWNER = "o" * 40
OTHER = "p" * 40
GUEST = "g" * 40
H = {"X-Chat-Session": OWNER}
BOT_A, BOT_B = uuid.uuid4(), uuid.uuid4()
TABLES = [AgentConversation.__table__, AgentMessage.__table__, AgentConversationTitle.__table__, Attachment.__table__]


def at(day, hour=10):
    return datetime(2026, 12, day, hour, tzinfo=UTC)


@pytest.fixture
def owner(monkeypatch, disposable_database):
    Base.metadata.create_all(engine, tables=TABLES)
    wipe()
    import app.agent_chat_identity as identity
    import app.agent_chat_stream as stream
    for module in (identity, stream):
        monkeypatch.setattr(module, "owner_credential_matches", lambda c: c == OWNER, raising=False)
    yield
    wipe()


def wipe():
    with SessionLocal() as db:
        for table in reversed(TABLES):
            db.execute(table.delete())
        db.commit()


def conversation(who=OWNER, bot=BOT_A, **kwargs):
    with SessionLocal() as db:
        row = AgentConversation(owner_hash=owner_hash(who), bot_id=bot, **kwargs)
        db.add(row)
        db.commit()
        return row.id


def say(cid, turn, seq, role, content, day=10, **kwargs):
    with SessionLocal() as db:
        row = AgentMessage(conversation_id=cid, turn_id=turn, sequence=seq, role=role, content=content, created_at=at(day), **kwargs)
        db.add(row)
        db.commit()
        return row.id


def turn(cid, question, answer, seq=1, day=10, tool_calls=None):
    t = uuid.uuid4()
    q = say(cid, t, seq, "user", question, day)
    a = say(cid, t, seq + 1, "assistant", answer, day, tool_calls=tool_calls)
    return t, q, a


def search(client, **params):
    response = client.get("/agent-chat/history/search", params=params, headers=H)
    assert response.status_code == 200, response.text
    return response.json()


def texts(result):
    return [(i["role"], i["snippet"]) for i in result["items"]]


def test_matches_all_terms_case_insensitive_chinese_and_literal(owner, client):
    cid = conversation()
    turn(cid, "英伟达 NVDA 的估值贵不贵？", "按 forward PE 看，估值偏高。")
    turn(cid, "苹果的 100% 增长是真的吗", "不是，那是 50% 的增长。")
    assert len(search(client, q="nvda 估值")["items"]) == 1          # only the question holds both terms
    assert len(search(client, q="估值")["items"]) == 2               # question and answer
    assert len(search(client, q="forward pe")["items"]) == 1      # case-insensitive; only the answer holds it
    assert len(search(client, q="100%")["items"]) == 1            # % is literal, not a wildcard
    assert search(client, q="1_0%")["items"] == []                # _ is literal too
    assert search(client, q="英伟达 特斯拉")["items"] == []         # every term must match


def test_kind_and_snippet(owner, client):
    cid = conversation()
    turn(cid, "宁德时代的毛利率怎么样", "宁德时代毛利率约 25%。")
    assert [i["role"] for i in search(client, q="宁德时代", kind="user")["items"]] == ["user"]
    assert [i["role"] for i in search(client, q="宁德时代", kind="assistant")["items"]] == ["assistant"]
    assert "宁德时代" in search(client, q="宁德时代", kind="user")["items"][0]["snippet"]
    assert search(client, q="宁德时代", kind="file")["items"] == []


def test_invalid_input_is_rejected(owner, client):
    for params in ({"q": "  "}, {"q": "a", "kind": "bogus"}, {"q": "a", "bot_id": "nope"}, {"q": "a", "after": "yesterday"},
                   {"q": "a", "limit": 0}, {"q": "a", "limit": 500}, {"q": "a", "offset": -1}, {"q": "a" * 201}):
        assert client.get("/agent-chat/history/search", params=params, headers=H).status_code == 422, params
    assert client.get("/agent-chat/history/search", params={"q": "a"}).status_code == 403
    assert client.get("/agent-chat/history/search", params={"q": "a"}, headers={"X-Chat-Session": GUEST}).status_code == 403


def test_only_own_live_visible_text_is_searched(owner, client):
    mine = conversation()
    turn(mine, "我的问题 token甲", "我的回答")
    other = conversation(OTHER)
    turn(other, "别人的问题 token甲", "别人的回答 token甲")
    gone = conversation(archived_at=at(11))
    turn(gone, "已删除的问题 token甲", "已删除的回答")
    ruler = conversation(origin="ruler")
    turn(ruler, "评测问题 token甲", "评测回答")
    t = uuid.uuid4()
    say(mine, t, 10, "user", "工具问题 token甲")
    say(mine, t, 11, "assistant", "正在调用 token甲", tool_calls={"calls": [{"id": "c1"}], "reasoning_content": "token甲 private"})
    say(mine, t, 12, "tool", "tool result token甲", tool_call_id="c1")
    say(mine, t, 13, "assistant", "失败的回答 token甲", status="failed")
    found = search(client, q="token甲")["items"]
    assert sorted(i["snippet"] for i in found) == ["工具问题 token甲", "我的问题 token甲"]
    assert {i["conversation_id"] for i in found} == {str(mine)}
    assert "private" not in str(found)


def test_newest_first_paging_title_and_bot_filter(owner, client):
    a, b = conversation(bot=BOT_A), conversation(bot=BOT_B)
    for day in (1, 2, 3):
        turn(a, f"第{day}天 苹果", "好的", seq=day * 2 - 1, day=day)
    turn(b, "另一个助理 苹果", "收到", day=4)
    with SessionLocal() as db:
        db.add(AgentConversationTitle(conversation_id=b, title="我的标题"))
        db.commit()
    everything = search(client, q="苹果", kind="user")
    assert [i["created_at"][:10] for i in everything["items"]] == ["2026-12-04", "2026-12-03", "2026-12-02", "2026-12-01"]
    assert everything["items"][0]["title"] == "我的标题" and everything["items"][0]["bot_id"] == str(BOT_B)
    assert everything["items"][1]["title"].startswith("第1天")
    first = search(client, q="苹果", kind="user", limit=3)
    assert len(first["items"]) == 3 and first["has_more"]
    rest = search(client, q="苹果", kind="user", limit=3, offset=3)
    assert len(rest["items"]) == 1 and not rest["has_more"]
    assert [i["bot_id"] for i in search(client, q="苹果", kind="user", bot_id=str(BOT_A))["items"]] == [str(BOT_A)] * 3
    assert set(first["items"][0]) == {"conversation_id", "bot_id", "turn_id", "message_id", "role", "created_at", "title", "snippet"}


def test_date_filters_are_whole_days_in_utc(owner, client):
    cid = conversation()
    for day in (1, 5, 9):
        turn(cid, "区间 问题", "区间 回答", day=day)
    days = lambda **p: sorted({i["created_at"][8:10] for i in search(client, q="区间", **p)["items"]})
    assert days(after="2026-12-05") == ["05", "09"]
    assert days(before="2026-12-05") == ["01", "05"]
    assert days(after="2026-12-02", before="2026-12-08") == ["05"]
    assert days(after="2026-12-05T11:00:00Z") == ["09"]
    assert days(before="2026-12-05T09:59:59Z") == ["01"]
    assert days(after="2026-12-10") == []


def test_files_are_found_by_name_and_stay_owned(owner, client):
    cid = conversation()
    t, q, _ = turn(cid, "看看这个文件", "已读完", day=3)
    other = conversation(OTHER)
    ot, _, _ = turn(other, "别人的文件", "好", day=3)
    with SessionLocal() as db:
        db.add_all([Attachment(owner_hash=owner_hash(OWNER), conversation_id=cid, turn_id=t, filename="英伟达财报Q3.pdf", kind="pdf",
                               media_type="application/pdf", size=1, sha256="0" * 64, created_at=at(3)),
                    Attachment(owner_hash=owner_hash(OWNER), conversation_id=cid, turn_id=None, filename="英伟达未发送.pdf", kind="pdf",
                               media_type="application/pdf", size=1, sha256="1" * 64, created_at=at(3)),
                    Attachment(owner_hash=owner_hash(OTHER), conversation_id=other, turn_id=ot, filename="英伟达别人的.pdf", kind="pdf",
                               media_type="application/pdf", size=1, sha256="2" * 64, created_at=at(3))])
        db.commit()
    files = search(client, q="英伟达 q3.PDF", kind="file")["items"]
    assert len(files) == 1
    assert files[0]["role"] == "file" and files[0]["snippet"] == "英伟达财报Q3.pdf"
    assert files[0]["turn_id"] == str(t) and files[0]["message_id"] == str(q) and files[0]["conversation_id"] == str(cid)
    assert [i["role"] for i in search(client, q="英伟达")["items"]] == ["file"]
    assert search(client, q="英伟达", kind="user")["items"] == []
    assert len(search(client, q="英伟达", after="2026-12-04")["items"]) == 0


def test_files_of_one_turn_have_distinct_ids_and_page_stably(owner, client):
    cid = conversation()
    t, q, _ = turn(cid, "看看这两个文件", "已读完", day=3)
    with SessionLocal() as db:
        files = [Attachment(owner_hash=owner_hash(OWNER), conversation_id=cid, turn_id=t, filename=f"财报{n}.pdf", kind="pdf",
                            media_type="application/pdf", size=1, sha256=str(n) * 64, created_at=at(3)) for n in (1, 2, 3)]
        db.add_all(files)
        db.commit()
        expected = {str(f.id) for f in files}
    everything = search(client, q="财报", kind="file", limit=50)["items"]
    assert {i["message_id"] for i in everything} == {str(q)}              # all share the turn's first user message
    assert len({i["file_id"] for i in everything}) == 3 and {i["file_id"] for i in everything} == expected
    paged, offset = [], 0
    while True:
        page = search(client, q="财报", kind="file", limit=2, offset=offset)
        paged += [i["file_id"] for i in page["items"]]
        offset += 2
        if not page["has_more"]:
            break
    assert paged == [i["file_id"] for i in everything] and len(set(paged)) == 3
    assert all("file_id" not in i for i in search(client, q="看看", kind="user")["items"])


def test_older_turns_of_a_long_conversation_are_found(owner, client):
    cid = conversation()
    for n in range(1, 31):
        turn(cid, f"第 {n} 个问题 普通", f"第 {n} 个回答", seq=n * 2 - 1, day=1 + n % 28)
    rare, _, answer = turn(cid, "很久以前问的 稀有词汇", "稀有词汇的解释", seq=61, day=1)
    found = search(client, q="稀有词汇")["items"]
    assert {i["turn_id"] for i in found} == {str(rare)} and len(found) == 2
    assert search(client, q="普通", limit=50)["has_more"] is False


# ---- one earlier turn ---------------------------------------------------------------------------------------------------

def read(client, cid, tid, headers=H):
    return client.get(f"/agent-chat/history/turns/{tid}", params={"conversation_id": str(cid)}, headers=headers)


def test_answer_is_bounded_at_40001_chars(owner, client):
    for size in (30_090, 40_000, 41_000):
        cid = conversation()
        answer = "研" * (size - 1) + "末"
        t, _, _ = turn(cid, "问题", answer)
        assert read(client, cid, t).json()["answer"] == answer[:40_001]


def test_a_turn_is_read_with_safe_sources(owner, client):
    cid = conversation()
    sources = {"calls": [], "reasoning_content": "不能出现", "citations": [
        {"ordinal": 1, "title": "英伟达 10-K", "quote": "数据中心收入 475 亿美元" + "。" * 600, "source_type": "filing", "check_text": "内部", "calculation": {"x": 1}},
        {"ordinal": 2, "title": "新闻", "quote": "原文", "source_type": "web_news", "source_url": "https://example.com/a"},
        {"ordinal": 3, "title": "坏链接", "quote": "q", "source_url": "javascript:alert(1)"},
        {"ordinal": 4, "title": "不可用", "quote": "q", "unavailable": True},
        {"ordinal": 5, "quote": "没有标题"}]}
    t, _, _ = turn(cid, "英伟达数据中心收入多少", "约 475 亿美元 [1]。", day=6, tool_calls=sources)
    say(cid, t, 3, "assistant", "后来的工具步骤", tool_calls={"calls": [{"id": "x"}]})
    body = read(client, cid, t).json()
    assert set(body) == {"question", "answer", "created_at", "sources"}
    assert body["question"] == "英伟达数据中心收入多少" and body["answer"] == "约 475 亿美元 [1]。" and body["created_at"].startswith("2026-12-06")
    assert [s["title"] for s in body["sources"]] == ["英伟达 10-K", "新闻", "坏链接"]
    assert len(body["sources"][0]["quote"]) == 500 and "url" not in body["sources"][0]
    assert body["sources"][1]["url"] == "https://example.com/a" and "url" not in body["sources"][2]
    assert all(set(s) <= {"title", "quote", "url"} for s in body["sources"])
    assert "不能出现" not in str(body) and "内部" not in str(body)


def test_a_turn_of_someone_else_or_a_deleted_or_unanswered_one_is_not_found(owner, client):
    mine = conversation()
    t, _, _ = turn(mine, "问", "答")
    other = conversation(OTHER)
    ot, _, _ = turn(other, "别人问", "别人答")
    gone = conversation(archived_at=at(11))
    gt, _, _ = turn(gone, "删了的问", "删了的答")
    open_turn = uuid.uuid4()
    say(mine, open_turn, 5, "user", "还没回答")
    assert read(client, mine, t).status_code == 200
    assert read(client, other, ot).status_code == 404            # not his conversation
    assert read(client, mine, ot).status_code == 404             # his conversation, another's turn
    assert read(client, other, t).status_code == 404             # another's conversation
    assert read(client, gone, gt).status_code == 404
    assert read(client, mine, open_turn).status_code == 404
    assert read(client, mine, "not-a-uuid").status_code == 404
    assert read(client, "bad", t).status_code == 404
    assert read(client, mine, t, headers={"X-Chat-Session": GUEST}).status_code == 403
