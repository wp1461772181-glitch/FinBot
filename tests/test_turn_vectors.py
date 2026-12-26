"""Past turns are found by meaning, for the owner only, in the scope asked for, and nothing is embedded unless it is switched on."""
import time
import uuid

import pytest
from sqlalchemy.dialects import postgresql

from app import turn_vectors as tv
from app.agent_chat_models import AgentConversation, AgentMessage, AgentTask, AgentTaskRun, AgentTurnVector
from app.database import Base, SessionLocal, engine

OWNER, OTHER = "o" * 64, "x" * 64
TOPICS = (("电动车", "tsla", "特斯拉", "续航"), ("芯片", "nvda", "英伟达", "gpu"), ("做饭", "菜谱"))


def fake_embed(texts, **_kwargs):
    """A unit vector on the axis of the first topic a text mentions (none: an axis of its own), so meaning is the topic."""
    fake_embed.calls.append(list(texts))
    out = []
    for text in texts:
        axis = next((i for i, words in enumerate(TOPICS) if any(w in text.casefold() for w in words)), 9)
        out.append([1.0 if i == axis else 0.0 for i in range(1024)])
    return out


@pytest.fixture(autouse=True)
def world(monkeypatch, disposable_database):
    import app.main  # noqa: F401  (every table's model)
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        for model in (AgentTurnVector, AgentTaskRun, AgentTask, AgentMessage, AgentConversation):
            db.query(model).delete()
        db.commit()
    fake_embed.calls = []
    monkeypatch.delenv(tv.ENV, raising=False)
    monkeypatch.setattr(tv, "_down_until", 0.0)
    monkeypatch.setattr(tv, "_queries", type(tv._queries)())


def _turn(question, answer, *, owner=OWNER, bot_id=None, origin=None, archived=False, final_status="complete", final_tool_calls=None,
          user_head="", cid=None):
    """One conversation with one turn: question, an empty tool-calling answer, a tool row, then the final answer.  Returns (cid, turn, final id)."""
    cid, turn, final = cid or uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with SessionLocal() as db:
        if db.get(AgentConversation, cid) is None:
            db.add(AgentConversation(id=cid, owner_hash=owner, bot_id=bot_id, origin=origin,
                                     archived_at=tv.func.now() if archived else None))
            db.flush()
        top = db.scalar(tv.select(tv.func.coalesce(tv.func.max(AgentMessage.sequence), 0)).where(AgentMessage.conversation_id == cid))
        rows = [("user", user_head + question, None, None, "complete", None),
                ("assistant", "", {"calls": [{"id": "c1"}]}, None, "complete", None),
                ("tool", "TOOLSECRET 原始结果", None, "c1", "complete", None),
                ("assistant", answer, final_tool_calls or {"audit": {}}, None, final_status, final)]
        for i, (role, content, calls, call_id, status, mid) in enumerate(rows, 1):
            db.add(AgentMessage(**({"id": mid} if mid else {}), conversation_id=cid, turn_id=turn, sequence=top + i, role=role,
                                content=content, tool_calls=calls, tool_call_id=call_id, status=status))
        db.commit()
    return str(cid), str(turn), final


def _ranked(query, **kwargs):
    return tv.rank(OWNER, query, embedder=fake_embed, **kwargs)


def _index_all(owner=OWNER):
    return tv.backfill(owner, limit=100, embedder=fake_embed)


def test_nothing_is_embedded_unless_switched_on(monkeypatch, capsys):
    cid, turn, _ = _turn("特斯拉的续航怎么样", "续航约 600 公里")
    assert tv.index_turn(cid, turn, owner=OWNER) == "off" and tv.rank(OWNER, "电动车") == [] and tv.schedule(cid, turn) is False
    monkeypatch.setattr(tv, "configured_owner", lambda: OWNER)
    monkeypatch.setattr(tv, "_external", lambda timeout: (_ for _ in ()).throw(AssertionError("went to the network")))
    assert tv.main(["--apply", "--limit", "5"]) == 2 and tv.main([]) == 0
    printed = capsys.readouterr().out
    assert '"pending": 1' in printed and "续航" not in printed and "特斯拉" not in printed       # counts only


def test_switched_on_the_hook_and_the_command_line_use_the_embedding_service(monkeypatch):
    monkeypatch.setenv(tv.ENV, "1")
    monkeypatch.setattr(tv, "_external", lambda timeout: fake_embed)
    monkeypatch.setattr(tv, "configured_owner", lambda: OWNER)
    first, turn, _ = _turn("特斯拉的续航怎么样", "续航约 600 公里")
    assert tv.schedule(first, turn) is True
    for _ in range(100):
        if not tv._backlog:
            break
        time.sleep(0.05)
    assert tv.status()["current"] == 1 and [c for c, _t, _s in tv.rank(OWNER, "电动车")] == [first]
    _turn("英伟达 GPU 供给", "供给偏紧")
    assert tv.main(["--apply", "--limit", "5"]) == 0 and tv.status() == {"turns": 2, "current": 2, "pending": 0}
    assert tv.main(["--apply"]) == 2 and tv.main(["--apply", "--limit", "5000"]) == 2        # a limit is asked for


def test_only_the_question_and_the_final_answer_are_embedded():
    long_answer = "开头" + "中间" * 800 + "结论：看好电动车"
    _turn("特斯拉怎么看", long_answer, user_head="")
    _turn("别的问题", "答案", final_status="failed")                                           # no final answer: not indexed
    _turn("例行", "任务结果", final_tool_calls={"task_post": {"task_id": None}})              # a routine post is not an answer
    _turn("x", "哈哈", user_head="【例行任务结果】")                                            # a system head is not his question
    assert _index_all()["embedded"] == 1
    (text,) = [t for call in fake_embed.calls for t in call]
    assert text.startswith("开头") and text.endswith("结论：看好电动车\n特斯拉怎么看") and "TOOLSECRET" not in text
    assert len(text) <= tv.QUESTION_CHARS + tv.ANSWER_HEAD + tv.ANSWER_TAIL + 20 and "{" not in text


def test_a_scheduled_task_run_and_an_evaluation_run_are_not_indexed():
    run, _t, _f = _turn("特斯拉", "电动车")
    ruler, _t2, _f2 = _turn("特斯拉", "电动车", origin="ruler")
    with SessionLocal() as db:
        db.add(AgentTaskRun(owner_hash=OWNER, task_id=uuid.uuid4(), status="done", conversation_id=uuid.UUID(run)))
        db.commit()
    assert _index_all()["embedded"] == 0 and tv.status(OWNER)["turns"] == 0 and ruler != run


def test_rank_is_owner_only_and_the_bot_scope_is_applied_before_the_limit():
    bot1, bot2 = uuid.uuid4(), uuid.uuid4()
    default_line, _t, _f = _turn("特斯拉 1", "电动车")
    one, _t1, _f1 = _turn("特斯拉 2", "电动车", bot_id=bot1)
    two, _t2, _f2 = _turn("特斯拉 3", "电动车", bot_id=bot2)
    strangers = [_turn("特斯拉 别人", "电动车", owner=OTHER)[0] for _ in range(3)]          # newer than all of his
    assert _index_all(OWNER)["embedded"] == 3 and tv.backfill(OTHER, limit=10, embedder=fake_embed)["embedded"] == 3
    everything = {c for c, _t, _s in _ranked("电动车")}
    assert everything == {default_line, one, two} and not everything & set(strangers)       # the default bot: all of his
    assert [c for c, _t, _s in _ranked("电动车", bot_ids=[str(bot1)])] == [one]               # a specialist: its own line
    assert _ranked("电动车", bot_ids=[bot1, bot2]) and _ranked("电动车", bot_ids=[]) == []
    assert _ranked("电动车", bot_ids=["not-a-uuid"]) == [] and len(_ranked("电动车", limit=2)) == 2
    assert [c for c, _t, _s in _ranked("电动车", bot_ids=[str(bot1)], limit=1)] == [one]
    assert {c for c, _t, _s in tv.rank(OTHER, "电动车", embedder=fake_embed)} == set(strangers)    # and he sees only his own


def test_rank_returns_strings_sorted_by_relevance_and_nothing_below_the_floor():
    car, car_turn, _f = _turn("特斯拉", "电动车")
    chip, _t, _f2 = _turn("英伟达", "GPU")
    _index_all()
    (hit,) = _ranked("电动车")
    assert hit[:2] == (car, car_turn) and isinstance(hit[2], float) and hit[2] >= tv.FLOOR
    assert _ranked("做饭的菜谱") == [] and chip


def test_an_archived_conversation_and_a_deleted_answer_leave_the_results_at_once():
    kept, _t, _f = _turn("特斯拉", "电动车")
    archived, _t2, _f2 = _turn("特斯拉", "电动车")
    gone, _t3, gone_final = _turn("特斯拉", "电动车")
    _index_all()
    assert len(_ranked("电动车")) == 3
    with SessionLocal() as db:
        db.get(AgentConversation, uuid.UUID(archived)).archived_at = tv.func.now()
        db.delete(db.get(AgentMessage, gone_final))
        db.commit()
    assert [c for c, _t, _s in _ranked("电动车")] == [kept]


def test_backfill_is_bounded_idempotent_and_survives_failures():
    for i in range(5):
        _turn(f"特斯拉 {i}", "电动车")
    assert tv.backfill(OWNER, limit=3, embedder=fake_embed) == {"embedded": 3, "failed": 0, "skipped": 0}
    assert tv.status(OWNER) == {"turns": 5, "current": 3, "pending": 2}
    flaky_calls = []

    def flaky(texts):
        flaky_calls.append(len(texts))
        raise RuntimeError("down")
    assert tv.backfill(OWNER, limit=10, embedder=flaky, batch=1) == {"embedded": 0, "failed": 2, "skipped": 0}
    fake_embed.calls = []
    assert tv.backfill(OWNER, limit=10, embedder=fake_embed)["embedded"] == 2 and tv.status(OWNER)["pending"] == 0
    assert tv.backfill(OWNER, limit=10, embedder=fake_embed) == {"embedded": 0, "failed": 0, "skipped": 0} and len(fake_embed.calls) == 1
    assert tv.backfill(OWNER, limit=0, embedder=fake_embed)["embedded"] == 0


def test_a_new_final_answer_a_new_version_and_another_model_make_a_vector_stale(monkeypatch):
    cid, turn, _f = _turn("怎么看", "电动车")
    assert tv.index_turn(cid, turn, owner=OWNER, embedder=fake_embed) == "indexed"
    assert tv.index_turn(cid, turn, owner=OWNER, embedder=fake_embed) == "current" and len(fake_embed.calls) == 1
    with SessionLocal() as db:                                                                  # the answer is written again, about something else
        top = db.scalar(tv.select(tv.func.max(AgentMessage.sequence)).where(AgentMessage.conversation_id == uuid.UUID(cid)))
        db.add(AgentMessage(conversation_id=uuid.UUID(cid), turn_id=uuid.UUID(turn), sequence=top + 1, role="assistant", content="英伟达 GPU", status="complete"))
        db.commit()
    assert tv.status(OWNER)["pending"] == 1
    assert tv.index_turn(cid, turn, owner=OWNER, embedder=fake_embed) == "indexed" and tv.status(OWNER)["pending"] == 0
    assert _ranked("芯片") and _ranked("电动车") == []
    assert tv.rank(OWNER, "芯片", embedder=fake_embed, model="another-model") == []             # a vector of another model is not comparable
    monkeypatch.setattr(tv, "VERSION", tv.VERSION + 1)
    assert _ranked("芯片") == [] and tv.status(OWNER)["pending"] == 1
    assert tv.backfill(OWNER, limit=5, embedder=fake_embed)["embedded"] == 1 and _ranked("芯片")


def _add_assistant(cid, turn, content, *, status="complete", tool_calls=None):
    with SessionLocal() as db:
        top = db.scalar(tv.select(tv.func.max(AgentMessage.sequence)).where(AgentMessage.conversation_id == uuid.UUID(cid)))
        db.add(AgentMessage(conversation_id=uuid.UUID(cid), turn_id=uuid.UUID(turn), sequence=top + 1, role="assistant", content=content,
                            status=status, tool_calls=tool_calls))
        db.commit()


def _edit(message_id, **values):
    with SessionLocal() as db:
        for key, value in values.items():
            setattr(db.get(AgentMessage, message_id), key, value)
        db.commit()


def test_rows_that_cannot_be_indexed_are_not_counted_and_never_starve_the_backfill():
    first, _t, _f = _turn("特斯拉 老", "电动车")
    second, _t2, _f2 = _turn("英伟达 老", "GPU")
    for i in range(5):                                                                          # five newer turns that cannot be embedded
        _turn(f"特斯拉 {i}", "有内容的工具请求", final_tool_calls={"calls": [{"id": "c9"}]})   # a tool request, even with content
    _turn("澄清", "请选择", final_tool_calls={"clarification": {"request_id": "r"}})
    _turn("例行", "任务结果", final_tool_calls={"task_post": {"task_id": None}})
    _turn("x", "哈哈", user_head="【例行任务结果】")
    _turn("别人", "电动车", owner=OTHER)
    assert tv.status(OWNER) == {"turns": 2, "current": 0, "pending": 2}
    assert tv.backfill(OWNER, limit=2, embedder=fake_embed, batch=1) == {"embedded": 2, "failed": 0, "skipped": 0}
    assert {c for c, _t3, _s in _ranked("电动车")} == {first} and {c for c, _t4, _s in _ranked("芯片")} == {second}
    assert tv.status(OWNER) == {"turns": 2, "current": 2, "pending": 0}
    assert all("TOOLSECRET" not in t and "工具请求" not in t for call in fake_embed.calls for t in call)
    statement = tv._finals(OWNER, "m", *tv._row())
    assert "tool_calls" not in str(statement.compile(dialect=postgresql.dialect())).split("WHERE")[0]    # no JSON sidecar is read


def test_backfill_reads_one_page_at_a_time_and_rechecks_eligibility_before_each():
    cids = [_turn(f"特斯拉 {i}", "电动车")[0] for i in range(5)]                                  # cids[4] is the newest
    sizes = []

    def archiving(texts):
        sizes.append(len(texts))
        if len(sizes) == 1:                                                                     # the owner archives two waiting turns meanwhile
            with SessionLocal() as db:
                for cid in (cids[0], cids[2]):
                    db.get(AgentConversation, uuid.UUID(cid)).archived_at = tv.func.now()
                db.commit()
        return fake_embed(texts)
    assert tv.backfill(OWNER, limit=10, embedder=archiving, batch=2) == {"embedded": 3, "failed": 0, "skipped": 0}
    assert sizes == [2, 1] and {c for c, _t, _s in _ranked("电动车")} == {cids[1], cids[3], cids[4]}
    assert tv.backfill(OWNER, limit=2, embedder=fake_embed, batch=5) == {"embedded": 0, "failed": 0, "skipped": 0}     # nothing left to do


def test_backfill_is_off_unless_switched_on(monkeypatch):
    _turn("特斯拉", "电动车")
    monkeypatch.setattr(tv, "_external", lambda timeout: (_ for _ in ()).throw(AssertionError("went to the network")))
    assert tv.backfill(OWNER, limit=5) == {"embedded": 0, "failed": 0, "skipped": 0} and tv.status(OWNER)["current"] == 0


def test_a_vector_is_not_used_after_its_question_or_answer_was_edited_in_place():
    cid, turn, final = _turn("怎么看", "电动车")
    _index_all()
    assert [c for c, _t, _s in _ranked("电动车")] == [cid] and tv.status(OWNER)["current"] == 1
    _edit(final, content="英伟达 GPU 供给")                                                       # the same row, other words
    assert _ranked("电动车") == [] and _ranked("芯片") == [] and tv.status(OWNER) == {"turns": 1, "current": 0, "pending": 1}
    assert tv.index_turn(cid, turn, owner=OWNER, embedder=fake_embed) == "indexed" and [c for c, _t, _s in _ranked("芯片")] == [cid]
    with SessionLocal() as db:
        question = db.scalar(tv.select(AgentMessage.id).where(AgentMessage.conversation_id == uuid.UUID(cid), AgentMessage.role == "user"))
    _edit(question, content="特斯拉")                                                             # the question is edited too
    assert _ranked("芯片") == [] and tv.status(OWNER)["pending"] == 1
    assert _index_all()["embedded"] == 1 and tv.status(OWNER)["pending"] == 0 and _ranked("电动车") and _ranked("芯片") == []


def test_an_older_final_is_not_live_once_a_later_assistant_row_exists():
    cid, turn, _final = _turn("怎么看", "电动车")
    _index_all()
    assert len(_ranked("电动车")) == 1
    _add_assistant(cid, turn, "", status="complete", tool_calls={"calls": [{"id": "c2"}]})       # the turn goes on with a new tool request
    assert _ranked("电动车") == [] and tv.status(OWNER) == {"turns": 0, "current": 0, "pending": 0}
    _add_assistant(cid, turn, "新的答案是芯片", status="complete")
    assert _ranked("电动车") == [] and tv.status(OWNER)["pending"] == 1                          # the new final answer has no vector yet
    assert _index_all()["embedded"] == 1 and [c for c, _t, _s in _ranked("芯片")] == [cid] and _ranked("电动车") == []
    _add_assistant(cid, turn, "半截", status="failed")                                            # a failed last row: the turn has no final answer
    assert _ranked("芯片") == [] and tv.status(OWNER)["turns"] == 0


def test_a_failing_embedder_gives_no_results_not_an_error_and_a_question_is_embedded_once():
    _turn("特斯拉", "电动车")
    _index_all()

    def broken(_texts):
        raise RuntimeError("secret-key-in-message")
    assert tv.rank(OWNER, "电动车", embedder=broken) == []
    fake_embed.calls = []
    assert _ranked("电动车") and _ranked("电动车") and len(fake_embed.calls) == 1               # the second asks the cache
    assert tv.index_turn(str(uuid.uuid4()), str(uuid.uuid4()), owner=OWNER, embedder=broken) == "skipped"
