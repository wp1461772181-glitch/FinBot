"""「今天」 recent questions (app/today.py ``_topics`` / ``_recent``): different questions, a long chat may give several,
repeats and bare follow-ups are left out, and every row names its exact turn."""
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app import today
from app.agent_chat_models import AgentBot, AgentConversation, AgentMessage
from app.attachments import Attachment
from app.database import Base, SessionLocal, engine

OWNER = "a" * 64
NOW = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
NAMES = ["苹果服务收入的增速能否持续", "英伟达数据中心毛利率走势如何", "微软云业务资本开支会不会过高", "特斯拉交付量下滑的原因是什么",
         "亚马逊广告业务对利润的贡献有多大", "谷歌搜索份额被 AI 侵蚀了吗"]      # six different questions


def _row(conversation, text, minutes_ago, bot=None):
    return (conversation, uuid.uuid4(), text, NOW - timedelta(minutes=minutes_ago), bot)


def _questions(rows):
    return [p[3] for p in today._topics(rows)]


def test_a_long_conversation_gives_several_different_questions():
    chat = uuid.uuid4()
    rows = [_row(chat, "苹果服务收入的增速能否持续", 10), _row(chat, "英伟达数据中心毛利率走势如何", 20),
            _row(chat, "微软云业务资本开支会不会过高", 30)]
    assert _questions(rows) == ["苹果服务收入的增速能否持续", "英伟达数据中心毛利率走势如何", "微软云业务资本开支会不会过高"]


def test_repeats_and_light_rewordings_keep_only_the_newest():
    chat = uuid.uuid4()
    rows = [_row(chat, "英伟达数据中心毛利率走势如何？", 5), _row(chat, "英伟达数据中心毛利率走势如何", 10),
            _row(uuid.uuid4(), "英伟达 数据中心 毛利率走势 如何?", 15), _row(chat, "特斯拉交付量下滑的原因是什么", 20)]
    assert _questions(rows) == ["英伟达数据中心毛利率走势如何？", "特斯拉交付量下滑的原因是什么"]


def test_questions_that_differ_in_a_number_are_different_questions():
    chat = uuid.uuid4()
    rows = [_row(chat, "AAPL Q3 财报里服务收入占比是多少", 5), _row(chat, "AAPL Q2 财报里服务收入占比是多少", 10)]
    assert _questions(rows) == ["AAPL Q3 财报里服务收入占比是多少", "AAPL Q2 财报里服务收入占比是多少"]


def test_bare_follow_ups_are_not_topics_and_short_ones_only_fill_gaps():
    chat = uuid.uuid4()
    rows = [_row(chat, "继续", 1), _row(chat, "好的，谢谢", 2), _row(chat, "yes", 3), _row(chat, "Continue.", 4), _row(chat, "为什么？", 5),
            _row(chat, "那 NVDA 呢", 6), _row(chat, "特斯拉交付量下滑的原因是什么", 7)]
    assert _questions(rows) == ["那 NVDA 呢", "特斯拉交付量下滑的原因是什么"]
    many = [_row(uuid.uuid4(), name, n + 10) for n, name in enumerate(NAMES)]
    assert "那 NVDA 呢" not in _questions([_row(chat, "那 NVDA 呢", 1), *many])      # six real topics already fill the list


def test_one_conversation_does_not_take_the_whole_list_when_others_have_questions():
    long_chat, other = uuid.uuid4(), uuid.uuid4()
    rows = [_row(long_chat, name, n) for n, name in enumerate(NAMES)]
    rows.append(_row(other, "比特币减半后矿企的成本曲线如何", 100))
    picked = today._topics(rows)
    assert len(picked) == today.MAX_RECENT == 6
    assert any(p[0] == other for p in picked) and sum(p[0] == long_chat for p in picked) == 5
    assert [p[4] for p in picked] == sorted((p[4] for p in picked), reverse=True)


def test_private_text_and_too_short_questions_are_dropped():
    chat = uuid.uuid4()
    rows = [_row(chat, "我的 api_key=abcdefghijkl 帮我记下", 1), _row(chat, "好", 2), _row(chat, "英伟达数据中心毛利率走势如何", 3)]
    assert _questions(rows) == ["英伟达数据中心毛利率走势如何"]


@pytest.fixture
def tables(disposable_database):
    models = [Attachment, AgentMessage, AgentConversation, AgentBot]

    def clear():
        with SessionLocal() as db:
            for model in models:
                db.query(model).delete()
            db.commit()
    Base.metadata.create_all(engine, tables=[m.__table__ for m in models])
    clear()
    yield
    clear()


def test_every_row_names_its_exact_turn_in_the_long_conversation(tables):
    chat, bot = uuid.uuid4(), uuid.uuid4()
    asked = [("苹果服务收入的增速能否持续", 3), ("英伟达数据中心毛利率走势如何", 2), ("微软云业务资本开支会不会过高", 1)]
    turns, rows = {}, [AgentBot(id=bot, owner_hash=OWNER, name="研究组"),
                       AgentConversation(id=chat, owner_hash=OWNER, bot_id=bot, created_at=NOW - timedelta(days=4))]
    for n, (text, days) in enumerate(asked):
        turns[text] = uuid.uuid4()
        at = NOW - timedelta(days=days)
        rows += [AgentMessage(conversation_id=chat, turn_id=turns[text], sequence=2 * n + 1, role="user", content=text, created_at=at),
                 AgentMessage(conversation_id=chat, turn_id=turns[text], sequence=2 * n + 2, role="assistant", content="答复",
                              created_at=at + timedelta(seconds=5))]
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()
    recent = today.collect(OWNER, NOW)["recent"]
    assert [(r["question"], r["turn_id"], r["conversation_id"], r["bot_id"], r["bot_name"]) for r in recent] == [
        (text, str(turns[text]), str(chat), str(bot), "研究组") for text, _days in reversed(asked)]
