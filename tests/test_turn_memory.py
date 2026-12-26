"""Owner memory of earlier turns (app/turn_memory.py).  Disposable Postgres; no network, no model."""
import sys
import types
import uuid
from datetime import UTC, datetime

import pytest

from app import turn_memory
from app.agent_chat_models import AgentBot, AgentConversation, AgentMessage
from app.agent_chat_store import owner_hash
from app.database import Base, SessionLocal, engine

OWNER = "o" * 40
OTHER = "p" * 40
BOT_A, BOT_B = uuid.uuid4(), uuid.uuid4()
TABLES = [AgentConversation.__table__, AgentMessage.__table__, AgentBot.__table__]


def at(day, hour=10):
    return datetime(2026, 12, day, hour, tzinfo=UTC)


@pytest.fixture
def memory(disposable_database):
    Base.metadata.create_all(engine, tables=TABLES)
    wipe()
    with SessionLocal() as db:
        db.add_all([AgentBot(id=BOT_A, owner_hash=owner_hash(OWNER), name="主助手"), AgentBot(id=BOT_B, owner_hash=owner_hash(OWNER), name="研究员")])
        db.commit()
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
        db.add(AgentMessage(conversation_id=cid, turn_id=turn, sequence=seq, role=role, content=content, created_at=at(day), **kwargs))
        db.commit()


def turn(cid, question, answer, seq=1, day=10, tool_calls=None):
    t = uuid.uuid4()
    say(cid, t, seq, "user", question, day)
    say(cid, t, seq + 1, "assistant", answer, day, tool_calls=tool_calls)
    return t


def ids(hits):
    return [h["turn_id"] for h in hits]


def test_exact_phrase_beats_newer_and_more_repeated_partial_matches(memory):
    cid = conversation()
    old = turn(cid, "随便问问", "宁德时代毛利率约 25%，储能占比在升。", day=1)
    for day in range(2, 20):
        turn(cid, "宁德时代怎么样", "宁德时代、宁德时代、毛利率，毛利率，说了很多。", seq=1 + 2 * day, day=day)
    hits = turn_memory.find(owner_hash(OWNER), "宁德时代毛利率约 25%", 3)
    assert ids(hits) == [str(old)]
    assert hits[0]["matched_by"] == "exact" and hits[0]["role"] == "assistant"
    assert "毛利率约 25%" in hits[0]["snippet"]


def test_hit_shape_names_bot_date_sequence_and_saved_sources(memory):
    cid = conversation()
    cites = {"citations": [{"ordinal": 2, "title": "年报"}, {"ordinal": 1, "title": "公告"}, {"ordinal": 2, "title": "重复"}]}
    t = turn(cid, "问问估值", "苹果估值偏高。", day=7, tool_calls=cites)
    [hit] = turn_memory.find(owner_hash(OWNER), "苹果估值")
    assert hit == {"conversation_id": str(cid), "turn_id": str(t), "bot_id": str(BOT_A), "bot_name": "主助手", "role": "assistant",
                   "sequence": 2, "date": "2026-12-07", "snippet": "苹果估值偏高。", "saved_sources": [1, 2], "matched_by": "exact"}


def test_all_terms_in_any_order_and_one_hit_per_turn(memory):
    cid = conversation()
    both = turn(cid, "NVDA 估值贵不贵", "估值偏高，NVDA 毛利率很高。")      # question and answer both match: one hit
    turn(cid, "只问估值", "估值看 PE。", seq=3)
    hits = turn_memory.find(owner_hash(OWNER), "估值 nvda")
    assert ids(hits) == [str(both)]
    assert hits[0]["matched_by"] == "all_terms"


def test_dates_are_inclusive_utc_days(memory):
    cid = conversation()
    a = turn(cid, "特斯拉交付量", "交付量下滑。", day=3)
    b = turn(cid, "特斯拉交付量再问", "交付量回升。", seq=3, day=5)
    c = turn(cid, "特斯拉交付量三问", "交付量持平。", seq=5, day=8)
    owner = owner_hash(OWNER)
    assert ids(turn_memory.find(owner, "特斯拉交付量")) == [str(c), str(b), str(a)]       # newest first
    assert ids(turn_memory.find(owner, "特斯拉交付量", after="2026-12-05", before="2026-12-05")) == [str(b)]
    assert ids(turn_memory.find(owner, "特斯拉交付量", before="2026-12-04")) == [str(a)]
    assert turn_memory.find(owner, "特斯拉交付量", after="not-a-date") == []


def test_scope_default_bot_sees_all_specialist_only_own_empty_none(memory):
    owner = owner_hash(OWNER)
    a = turn(conversation(bot=BOT_A), "比亚迪销量", "比亚迪销量创新高。")
    b = turn(conversation(bot=BOT_B), "比亚迪销量研究", "比亚迪销量拆解。", day=11)
    assert set(ids(turn_memory.find(owner, "比亚迪销量"))) == {str(a), str(b)}
    assert ids(turn_memory.find(owner, "比亚迪销量", bot_ids=[str(BOT_B)])) == [str(b)]
    assert turn_memory.find(owner, "比亚迪销量", bot_ids=[str(BOT_B)])[0]["bot_name"] == "研究员"
    assert ids(turn_memory.find(owner, "比亚迪销量", bot_ids=[BOT_A])) == [str(a)]
    assert turn_memory.find(owner, "比亚迪销量", bot_ids=[]) == []
    assert turn_memory.find(owner, "比亚迪销量", bot_ids=["not-a-uuid"]) == []


def test_other_owner_archived_and_ruler_conversations_are_never_found(memory):
    turn(conversation(who=OTHER), "茅台库存", "茅台库存充足。")
    turn(conversation(archived_at=at(9)), "茅台库存", "茅台库存紧张。")
    turn(conversation(origin="ruler"), "茅台库存", "茅台库存测试。")
    mine = turn(conversation(), "茅台库存", "茅台库存正常。")
    assert ids(turn_memory.find(owner_hash(OWNER), "茅台库存")) == [str(mine)]
    assert ids(turn_memory.find(owner_hash(OTHER), "茅台库存")) != [str(mine)]


def test_hidden_rows_are_not_found(memory):
    cid = conversation()
    t = uuid.uuid4()
    say(cid, t, 1, "user", "查一下招商银行")
    say(cid, t, 2, "assistant", "招商银行步骤：先调用工具", tool_calls={"calls": [{"id": "c1", "name": "x"}]})
    say(cid, t, 3, "tool", "招商银行 工具结果 机密数据", tool_call_id="c1")
    say(cid, t, 4, "assistant", "招商银行失败的回答", status="failed")
    owner = owner_hash(OWNER)
    assert turn_memory.find(owner, "工具结果") == []
    assert turn_memory.find(owner, "步骤") == []
    assert turn_memory.find(owner, "失败的回答") == []
    [hit] = turn_memory.find(owner, "招商银行")
    assert hit["role"] == "user" and hit["snippet"] == "查一下招商银行"


def test_system_posts_under_the_owner_role_are_not_found(memory):
    from app.agent_tasks import POST_NOTE
    cid = conversation()
    t = uuid.uuid4()
    say(cid, t, 1, "user", f"【例行任务结果】盐湖股份日报\n{POST_NOTE}")
    assert turn_memory.find(owner_hash(OWNER), "盐湖股份日报") == []


def test_partial_fallback_needs_enough_terms_and_filler_finds_nothing(memory):
    cid = conversation()
    t = turn(cid, "聊聊储能", "宁德时代的储能业务毛利率在回升。")
    turn(cid, "天气", "今天晴，适合散步。", seq=3)
    owner = owner_hash(OWNER)
    [hit] = turn_memory.find(owner, "宁德时代储能业务的毛利怎样")      # no phrase, not all words; most bigrams are there
    assert hit["turn_id"] == str(t) and hit["matched_by"] == "partial"
    assert turn_memory.find(owner, "我们上次聊过什么") == []                  # only filler words
    assert turn_memory.find(owner, "时代周刊封面人物评选") == []                 # one shared bigram is not a match


def test_exclude_turn_limit_and_blank_query(memory):
    cid = conversation()
    turns = [turn(cid, f"港股通 第{i}问", "港股通回答", seq=1 + 2 * i, day=10 + i) for i in range(5)]
    owner = owner_hash(OWNER)
    hits = turn_memory.find(owner, "港股通", 3, exclude_turn_id=str(turns[-1]))
    assert ids(hits) == [str(t) for t in reversed(turns[1:4])]
    assert turn_memory.find(owner, "   ") == []
    assert turn_memory.find("", "港股通") == []


def _vectors(monkeypatch, ranked, calls=None):
    module = types.ModuleType("app.turn_vectors")

    def rank(owner, query, *, bot_ids=None, limit=24, timeout=2.0):
        if calls is not None:
            calls.append((owner, query, bot_ids))
        return ranked() if callable(ranked) else ranked
    module.rank = rank
    monkeypatch.setitem(sys.modules, "app.turn_vectors", module)
    import app
    monkeypatch.setattr(app, "turn_vectors", module, raising=False)


def test_semantic_hits_fill_in_when_nothing_matches_by_words(memory, monkeypatch):
    cid = conversation()
    near = turn(cid, "新能源车的电池成本", "电池成本在下降。")
    other_cid = conversation(who=OTHER)
    foreign = turn(other_cid, "别人的电池", "别人的回答。")
    calls = []
    _vectors(monkeypatch, [(str(cid), str(near), 0.82), (str(uuid.uuid4()), str(uuid.uuid4()), 0.9), (str(other_cid), str(foreign), 0.8)], calls)
    owner = owner_hash(OWNER)
    hits = turn_memory.find(owner, "上次锂电开销", bot_ids=[str(BOT_A)])
    assert ids(hits) == [str(near)] and hits[0]["matched_by"] == "meaning"
    assert calls == [(owner, "锂电开销", [str(BOT_A)])]
    assert hits[0]["role"] == "assistant"


def test_semantic_is_skipped_when_words_match_and_when_preloading(memory, monkeypatch):
    cid = conversation()
    t = turn(cid, "光伏组件价格", "光伏组件价格下跌。")
    calls = []
    _vectors(monkeypatch, [], calls)
    owner = owner_hash(OWNER)
    assert ids(turn_memory.find(owner, "光伏组件价格")) == [str(t)]
    assert turn_memory.find(owner, "太阳能板报价", preload=True) == []
    assert calls == []


def test_semantic_failure_falls_back_to_words(memory, monkeypatch):
    cid = conversation()
    t = turn(cid, "光伏组件价格", "光伏组件价格下跌。")

    def broken():
        raise TimeoutError("slow")
    _vectors(monkeypatch, broken)
    assert ids(turn_memory.find(owner_hash(OWNER), "光伏组件价格走势如何")) == [str(t)]


def test_preload_uses_the_same_words_search(memory):
    cid = conversation()
    t = turn(cid, "宁德时代毛利率", "毛利率约 25%。")
    hits = turn_memory.find(owner_hash(OWNER), "宁德时代毛利率", preload=True)
    assert ids(hits) == [str(t)] and hits[0]["matched_by"] == "exact"


# --- conversational questions: the substantive phrase, found cheaply --------------------------------------------------------

@pytest.mark.parametrize("question, cores, framed", [
    ("我们之前聊过的供应商保证金回收节奏，当时具体说了什么", ["供应商保证金回收节奏"], True),
    ("咱们之前聊过的“纸月计划复盘暗号”，是什么来着", ["纸月计划复盘暗号"], True),
    ("请回顾一下之前提到的库存跌价准备率，当时我们怎么看", ["库存跌价准备率"], True),
    ("之前聊过的“我们之前聊过的暗号”是什么", ["我们之前聊过的暗号"], True),      # words inside a quoted term stay
    ("请问关于申请材料清单，之前说过什么", ["申请材料清单"], True),                # "请" inside a phrase stays
    ("我们上次聊过什么", [], True),
    ("宁德时代毛利率约 25%", ["宁德时代毛利率约 25%"], False),
    ("和讯网研报", ["和讯网研报"], False),
])
def test_cores_drop_the_words_around_the_phrase_only(question, cores, framed):
    assert turn_memory._cores(question) == (cores, framed)


def _record_scans(monkeypatch, found=()):
    calls = []

    def fake(owner, scope, terms, need, lower, upper, **kwargs):
        calls.append((list(terms), need, kwargs["timeout_ms"]))
        return list(found)
    monkeypatch.setattr(turn_memory, "_scan", fake)
    return calls


@pytest.mark.parametrize("question", [
    "我们之前聊过的供应商保证金回收节奏，当时具体说了什么",
    "咱们之前聊过的“供应商保证金回收节奏”，是什么来着",
    "请回顾一下之前提到的供应商保证金回收节奏，当时我们怎么看",
])
def test_preload_finds_the_phrase_behind_a_conversational_question(memory, question):
    cid = conversation()
    t = turn(cid, "随便问问", "供应商保证金回收节奏按季度，第一季度回收三成。", day=2)
    for day in range(3, 9):
        turn(cid, f"别的问题{day}", "与此无关的回答。", seq=1 + 2 * day, day=day)
    hits = turn_memory.find(owner_hash(OWNER), question, 3, preload=True)
    assert ids(hits) == [str(t)] and hits[0]["matched_by"] == "exact"
    assert "供应商保证金回收节奏" in hits[0]["snippet"]


def test_preload_searches_the_phrase_once_without_the_heavy_partial_step(memory, monkeypatch):
    calls = _record_scans(monkeypatch)
    assert turn_memory.find(owner_hash(OWNER), "咱们之前聊过的“纸月计划复盘暗号”，是什么来着", preload=True) == []
    assert [c[0] for c in calls] == [["纸月计划复盘暗号"]]         # the whole sentence and the 12-term partial are not run
    assert all(c[1] is None and 0 < c[2] <= turn_memory.PRELOAD_TIMEOUT_MS for c in calls)


def test_preload_of_a_plain_phrase_keeps_the_raw_exact_search(memory, monkeypatch):
    calls = _record_scans(monkeypatch)
    turn_memory.find(owner_hash(OWNER), "宁德时代毛利率", preload=True)
    assert [c[0] for c in calls] == [["宁德时代毛利率"]]


def test_preload_of_pure_filler_reads_nothing(memory, monkeypatch):
    calls = _record_scans(monkeypatch)
    turn(conversation(), "我们上次聊过什么", "聊过很多。")
    assert turn_memory.find(owner_hash(OWNER), "我们上次聊过什么", preload=True) == []
    assert turn_memory.find(owner_hash(OWNER), "还记得吗，之前说过的", preload=True) == []
    assert calls == []


def test_preload_with_several_phrases_falls_back_to_the_longest_one(memory, monkeypatch):
    calls = _record_scans(monkeypatch)
    turn_memory.find(owner_hash(OWNER), "之前聊过的存货周转天数，还有“纸月计划”", preload=True)
    assert [c[0] for c in calls] == [["存货周转天数", "纸月计划"], ["存货周转天数"]]


def test_preload_does_not_start_a_step_without_time_left():
    now = turn_memory.time.monotonic()
    assert turn_memory._statement_ms(True, now - 1) is None
    assert turn_memory._statement_ms(True, now + turn_memory.PRELOAD_RESERVE + 0.05) is None
    assert 0 < turn_memory._statement_ms(True, now + turn_memory.PRELOAD_BUDGET) <= turn_memory.PRELOAD_TIMEOUT_MS
    assert turn_memory._statement_ms(False, now + 1) == 0 and turn_memory._statement_ms(False, now - 1) is None


def test_database_limit_ends_a_preload_quietly_but_not_a_search(memory, monkeypatch):
    from sqlalchemy.exc import OperationalError

    def slow(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("canceling statement due to statement timeout"))
    monkeypatch.setattr(turn_memory, "_scan", slow)
    owner = owner_hash(OWNER)
    assert turn_memory.find(owner, "之前聊过的纸月计划", preload=True) == []
    with pytest.raises(OperationalError):
        turn_memory.find(owner, "之前聊过的纸月计划")


def test_search_tries_the_whole_question_first_then_the_phrase(memory):
    cid = conversation()
    asked = "我们之前聊过的应收账款周转天数，当时具体说了什么"
    again = turn(cid, asked, "应收账款周转天数是 42 天。", day=2)
    newer = turn(cid, "应收账款周转天数多少", "最新是 40 天。", seq=3, day=6)
    hits = turn_memory.find(owner_hash(OWNER), asked)
    assert ids(hits) == [str(again), str(newer)]
    assert [h["matched_by"] for h in hits] == ["exact", "exact"]


def test_search_still_falls_back_to_meaning_and_partial_for_a_conversational_question(memory, monkeypatch):
    cid = conversation()
    near = turn(cid, "新能源车的电池成本", "电池成本在下降。")
    _vectors(monkeypatch, [(str(cid), str(near), 0.82)])
    hits = turn_memory.find(owner_hash(OWNER), "我们之前聊过的锂电开销，当时怎么说")
    assert ids(hits) == [str(near)] and hits[0]["matched_by"] == "meaning"


def test_missing_vector_module_and_blank_caller_are_not_errors(memory, monkeypatch):
    import app
    monkeypatch.setitem(sys.modules, "app.turn_vectors", None)
    monkeypatch.delattr(app, "turn_vectors", raising=False)
    cid = conversation()
    t = turn(cid, "光伏组件价格", "光伏组件价格下跌。")
    assert turn_memory.find(owner_hash(OWNER), "太阳能板报价") == []
    assert ids(turn_memory.find(owner_hash(OWNER), "之前聊过的光伏组件价格")) == [str(t)]
    for caller in ("", "   ", None):
        assert turn_memory.find(caller, "光伏组件价格") == []
        assert turn_memory.find(caller, "光伏组件价格", preload=True) == []


def test_same_turn_id_in_two_conversations_is_two_turns_with_their_own_saved_sources(memory):
    owner = owner_hash(OWNER)
    shared = uuid.uuid4()
    first, second = conversation(), conversation(bot=BOT_B)
    for cid, ordinal, day in ((first, 3, 4), (second, 7, 6)):
        say(cid, shared, 1, "user", "共享轮次估值", day)
        say(cid, shared, 2, "assistant", "共享轮次估值结论。", day, tool_calls={"citations": [{"ordinal": ordinal, "title": "来源"}]})
    hits = turn_memory.find(owner, "共享轮次估值")
    assert [(h["conversation_id"], h["turn_id"]) for h in hits] == [(str(second), str(shared)), (str(first), str(shared))]
    assert [h["saved_sources"] for h in hits] == [[7], [3]]
    assert turn_memory.find(owner, "共享轮次估值", exclude_turn_id=str(shared)) == []      # the running turn is still left out by its id
