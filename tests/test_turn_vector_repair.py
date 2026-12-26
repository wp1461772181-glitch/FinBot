"""A vector whose answer row was written again without a change of text (the reconciliation) is repaired without embedding; a changed text is not."""
import time
import uuid

import pytest

from app import turn_vectors as tv
from app.agent_chat_models import AgentConversation, AgentMessage, AgentTask, AgentTaskRun, AgentTurnVector
from app.database import Base, SessionLocal, engine
from app.kernel import reconcile

OWNER, OTHER = "o" * 64, "x" * 64
TOPICS = (("电动车", "tsla", "特斯拉", "续航"), ("芯片", "nvda", "英伟达", "gpu"))


def fake_embed(texts, **_kwargs):
    fake_embed.calls.append(list(texts))
    out = []
    for text in texts:
        # turn_text() puts the answer first, then a newline, then the question: mixed text is classified by the answer line, any other text by the whole query.
        folded = text.split("\n", 1)[0].casefold()
        axis = next((i for i, words in enumerate(TOPICS) if any(w in folded for w in words)), 9)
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
    monkeypatch.setattr(tv, "_retry_after", 0.0)
    monkeypatch.setattr(tv, "_retry_failures", 0)
    monkeypatch.setattr(tv, "_queries", type(tv._queries)())


def _turn(question, answer, *, owner=OWNER):
    """One conversation, one turn: question, a tool request, a tool row, the final answer.  Returns (conversation id, turn id, question id, final id)."""
    cid, turn, ask, final = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with SessionLocal() as db:
        db.add(AgentConversation(id=cid, owner_hash=owner))
        db.flush()
        rows = [("user", question, None, None, ask), ("assistant", "", {"calls": [{"id": "c1"}]}, None, None),
                ("tool", "TOOLSECRET", None, "c1", None), ("assistant", answer, {"citations": [{"id": "1"}]}, None, final)]
        for i, (role, content, calls, call_id, mid) in enumerate(rows, 1):
            db.add(AgentMessage(**({"id": mid} if mid else {}), conversation_id=cid, turn_id=turn, sequence=i, role=role, content=content,
                                tool_calls=calls, tool_call_id=call_id, status="complete"))
        db.commit()
    return str(cid), str(turn), ask, final


def _edit(message_id, **values):
    with SessionLocal() as db:
        for key, value in values.items():
            setattr(db.get(AgentMessage, message_id), key, value)
        db.commit()


def _ranked(query, owner=OWNER):
    kept = list(fake_embed.calls)                       # the query's own embedding is not a turn being embedded
    hits = [c for c, _t, _s in tv.rank(owner, query, embedder=fake_embed)]
    fake_embed.calls = kept
    return hits


def _marker(cid, turn):
    with SessionLocal() as db:
        return db.get(AgentTurnVector, (uuid.UUID(cid), uuid.UUID(turn))).source_version


def _indexed(question="特斯拉怎么看", answer="电动车续航不错"):
    cid, turn, ask, final = _turn(question, answer)
    assert tv.index_turn(cid, turn, owner=OWNER, embedder=fake_embed) == "indexed"
    fake_embed.calls = []
    return cid, turn, ask, final


def test_a_reconciliation_write_makes_the_marker_stale_and_repair_refreshes_it_without_embedding():
    cid, turn, _ask, final = _indexed()
    before = _marker(cid, turn)
    assert reconcile.store(final, {"version": 1, "figures": 0, "flagged": []})
    assert tv.status(OWNER) == {"turns": 1, "current": 0, "pending": 1} and _ranked("电动车") == []           # xmin is the fast check
    assert tv.repair(OWNER, model=tv._model()) == {"repaired": 1, "stale": 0}
    assert _marker(cid, turn) != before and fake_embed.calls == []
    assert tv.status(OWNER) == {"turns": 1, "current": 1, "pending": 0} and _ranked("电动车") == [cid]
    assert tv.repair(OWNER, model=tv._model()) == {"repaired": 0, "stale": 0}


def test_a_changed_answer_or_question_stays_invalid_until_it_is_embedded_again():
    cid, turn, ask, final = _indexed()
    reconcile.store(final, {"version": 1})
    _edit(final, content="英伟达 GPU 供给")
    assert tv.repair(OWNER, model=tv._model()) == {"repaired": 0, "stale": 1}
    assert _ranked("电动车") == [] and _ranked("芯片") == [] and tv.status(OWNER)["pending"] == 1
    assert tv.backfill(OWNER, limit=5, embedder=fake_embed) == {"embedded": 1, "failed": 0, "skipped": 0}
    assert _ranked("芯片") == [cid] and _ranked("电动车") == []
    fake_embed.calls = []
    _edit(ask, content="特斯拉续航")                                                                                      # the question changes
    assert tv.repair(OWNER, model=tv._model())["stale"] == 1 and _ranked("电动车") == []
    assert tv.backfill(OWNER, limit=5, embedder=fake_embed)["embedded"] == 1 and len(fake_embed.calls) == 1


def test_backfill_and_the_command_line_do_not_embed_unchanged_text_again(monkeypatch):
    cid, turn, _ask, final = _indexed()
    reconcile.store(final, {"version": 1})
    assert tv.status(OWNER)["pending"] == 1
    assert tv.backfill(OWNER, limit=5, embedder=fake_embed) == {"embedded": 0, "failed": 0, "skipped": 0}
    assert fake_embed.calls == [] and tv.status(OWNER)["pending"] == 0 and _ranked("电动车") == [cid]
    reconcile.store(final, {"version": 2})
    monkeypatch.setenv(tv.ENV, "1")
    monkeypatch.setattr(tv, "configured_owner", lambda: OWNER)
    monkeypatch.setattr(tv, "_external", lambda timeout: (lambda texts: (_ for _ in ()).throw(AssertionError("embedded unchanged text"))))
    assert tv.main(["--apply", "--limit", "5"]) == 0 and tv.status() == {"turns": 1, "current": 1, "pending": 0}


def test_index_turn_repairs_the_marker_of_an_unchanged_text_and_embeds_a_changed_one():
    cid, turn, _ask, final = _indexed()
    reconcile.store(final, {"version": 1})
    assert tv.index_turn(cid, turn, owner=OWNER, embedder=fake_embed) == "repaired" and fake_embed.calls == []
    assert tv.index_turn(cid, turn, owner=OWNER, embedder=fake_embed) == "current"
    _edit(final, content="英伟达 GPU")
    assert tv.index_turn(cid, turn, owner=OWNER, embedder=fake_embed) == "indexed" and len(fake_embed.calls) == 1


def test_a_reconciliation_write_while_the_vector_is_being_made_is_repaired_later():
    cid, turn, _ask, final = _turn("特斯拉怎么看", "电动车续航不错")

    def embed_while_reconciling(texts, **kwargs):
        reconcile.store(final, {"version": 1})                      # the sidecar is written between the read and the vector's write
        return fake_embed(texts, **kwargs)
    assert tv.index_turn(cid, turn, owner=OWNER, embedder=embed_while_reconciling) == "indexed"
    assert tv.status(OWNER)["pending"] == 1 and _ranked("电动车") == []
    fake_embed.calls = []
    assert tv.maintain(OWNER, embedder=fake_embed)["repaired"] == 1 and fake_embed.calls == []
    assert _ranked("电动车") == [cid]


def test_a_text_change_while_the_vector_is_being_made_is_not_repaired():
    cid, turn, _ask, final = _turn("特斯拉怎么看", "电动车续航不错")

    def embed_while_editing(texts, **kwargs):
        _edit(final, content="英伟达 GPU")
        return fake_embed(texts, **kwargs)
    assert tv.index_turn(cid, turn, owner=OWNER, embedder=embed_while_editing) == "indexed"
    assert _ranked("电动车") == [] and _ranked("芯片") == []                                                   # the vector is of the old text
    assert tv.repair(OWNER, model=tv._model()) == {"repaired": 0, "stale": 1}
    assert tv.backfill(OWNER, limit=5, embedder=fake_embed)["embedded"] == 1 and _ranked("芯片") == [cid]


def test_repair_stays_with_the_owner_and_skips_archived_conversations():
    mine, _t, _a, mine_final = _indexed()
    archived, archived_turn, _a2, archived_final = _indexed("特斯拉 2", "电动车 2")
    other, other_turn, _a3, other_final = _turn("特斯拉 3", "电动车 3", owner=OTHER)
    assert tv.index_turn(other, other_turn, owner=OTHER, embedder=fake_embed) == "indexed"
    for message_id in (mine_final, archived_final, other_final):
        reconcile.store(message_id, {"version": 1})
    with SessionLocal() as db:
        db.get(AgentConversation, uuid.UUID(archived)).archived_at = tv.func.now()
        db.commit()
    before = _marker(archived, archived_turn), _marker(other, other_turn)
    assert tv.repair(OWNER, model=tv._model()) == {"repaired": 1, "stale": 0}
    assert (_marker(archived, archived_turn), _marker(other, other_turn)) == before
    assert _ranked("电动车") == [mine] and _ranked("电动车", OTHER) == []                                       # the other owner's is still stale


def test_the_periodic_pass_is_off_unless_switched_on_and_embeds_nothing_hidden(monkeypatch):
    cid, turn, ask, final = _turn("特斯拉怎么看", "电动车续航不错")
    monkeypatch.setattr(tv, "configured_owner", lambda: OWNER)
    monkeypatch.setattr(tv, "_external", lambda timeout: (lambda texts: (_ for _ in ()).throw(AssertionError("went to the network"))))
    assert tv.maintain() == {"repaired": 0, "stale": 0, "embedded": 0, "failed": 0, "skipped": 0}
    monkeypatch.setenv(tv.ENV, "1")
    monkeypatch.setattr(tv, "_external", lambda timeout: fake_embed)
    assert tv.maintain(limit=5)["embedded"] == 1
    (text,) = [t for call in fake_embed.calls for t in call]
    assert "TOOLSECRET" not in text and "citations" not in text and text == tv.turn_text("特斯拉怎么看", "电动车续航不错")
    assert tv.maintain(limit=5)["embedded"] == 0 and len(fake_embed.calls) == 1


def test_the_periodic_pass_backs_off_after_a_failed_embedding_but_still_repairs(monkeypatch):
    cid, turn, _ask, final = _indexed()
    _turn("英伟达 GPU", "芯片供给")
    reconcile.store(final, {"version": 1})

    def down(texts):
        raise RuntimeError("down")
    first = tv.maintain(OWNER, embedder=down, limit=5)
    assert first["repaired"] == 1 and first["failed"] == 1 and tv._retry_failures == 1 and tv._retry_after > time.monotonic()
    second = tv.maintain(OWNER, embedder=fake_embed, limit=5)                 # inside the back-off: no embedding
    assert second["embedded"] == 0 and fake_embed.calls == []
    monkeypatch.setattr(tv, "_retry_after", 0.0)
    assert tv.maintain(OWNER, embedder=fake_embed, limit=5)["embedded"] == 1 and tv._retry_failures == 0


def test_the_periodic_pass_survives_a_missing_owner_or_database_error(monkeypatch):
    monkeypatch.setenv(tv.ENV, "1")
    monkeypatch.setattr(tv, "configured_owner", lambda: None)
    assert tv.maintain()["embedded"] == 0
    monkeypatch.setattr(tv, "configured_owner", lambda: (_ for _ in ()).throw(RuntimeError("not ready")))
    assert tv.maintain() == {"repaired": 0, "stale": 0, "embedded": 0, "failed": 0, "skipped": 0}


# --- opt-in: the marker is refreshed right after the sidecar write, with no 600 s gap ---------------------------------

@pytest.fixture
def optin(monkeypatch):
    monkeypatch.setenv(tv.ENV, "1")
    monkeypatch.setattr(tv, "configured_owner", lambda: OWNER)
    monkeypatch.setattr(tv, "_external", lambda timeout: (lambda texts: (_ for _ in ()).throw(AssertionError("went to the network"))))


def test_opt_in_the_sidecar_write_refreshes_the_marker_at_once_without_embedding(optin):
    cid, turn, _ask, final = _indexed()
    before = _marker(cid, turn)
    assert reconcile.store(final, {"version": 1, "figures": 0, "flagged": []})
    assert _marker(cid, turn) != before and fake_embed.calls == []
    assert tv.status(OWNER) == {"turns": 1, "current": 1, "pending": 0} and _ranked("电动车") == [cid]
    assert tv.repair(OWNER, model=tv._model()) == {"repaired": 0, "stale": 0}
    assert tv.index_turn(cid, turn, owner=OWNER, embedder=fake_embed) == "current" and fake_embed.calls == []


def test_opt_in_a_sidecar_write_while_the_vector_is_being_made_leaves_it_current(optin):
    cid, turn, _ask, final = _turn("特斯拉怎么看", "电动车续航不错")

    def embed_while_reconciling(texts, **kwargs):
        assert reconcile.store(final, {"version": 1})               # no vector yet: the hook has nothing to refresh
        return fake_embed(texts, **kwargs)
    assert tv.index_turn(cid, turn, owner=OWNER, embedder=embed_while_reconciling) == "indexed"
    assert tv.status(OWNER) == {"turns": 1, "current": 1, "pending": 0} and _ranked("电动车") == [cid]
    assert tv.index_turn(cid, turn, owner=OWNER, embedder=fake_embed) == "current"
    assert len(fake_embed.calls) == 1                                # embedded once, never again for the same hash


def test_opt_in_a_changed_answer_is_never_marked_current(optin):
    cid, turn, _ask, final = _turn("特斯拉怎么看", "电动车续航不错")

    def embed_while_editing(texts, **kwargs):
        _edit(final, content="英伟达 GPU")                            # the text changes, then the sidecar is written
        reconcile.store(final, {"version": 1})
        return fake_embed(texts, **kwargs)
    assert tv.index_turn(cid, turn, owner=OWNER, embedder=embed_while_editing) == "indexed"
    assert tv.status(OWNER)["pending"] == 1 and _ranked("电动车") == [] and _ranked("芯片") == []
    assert tv.repair(OWNER, model=tv._model()) == {"repaired": 0, "stale": 1}
    fake_embed.calls = []
    assert tv.backfill(OWNER, limit=5, embedder=fake_embed)["embedded"] == 1 and _ranked("芯片") == [cid]

    other, _t, _a, other_final = _indexed("特斯拉 2", "电动车 2")      # a vector made before the edit: the hook leaves it stale
    _edit(other_final, content="英伟达 GPU 2")
    marker = _marker(other, _t)
    reconcile.store(other_final, {"version": 1})
    assert _marker(other, _t) == marker and tv.repair(OWNER, model=tv._model()) == {"repaired": 0, "stale": 1}


def test_opt_in_the_hook_touches_only_its_own_owner_and_pair(optin):
    mine, my_turn, _a, mine_final = _indexed()
    other, other_turn, _b, other_final = _turn("特斯拉 3", "电动车 3", owner=OTHER)
    assert tv.index_turn(other, other_turn, owner=OTHER, embedder=fake_embed) == "indexed"
    twin, twin_turn, _c, _twin_final = _indexed("特斯拉 2", "电动车 2")
    before = _marker(other, other_turn), _marker(twin, twin_turn)
    reconcile.store(other_final, {"version": 1})                      # another owner's answer: not ours to refresh
    assert tv.refresh_marker(uuid.uuid4()) == "skipped"
    assert (_marker(other, other_turn), _marker(twin, twin_turn)) == before
    assert reconcile.store(mine_final, {"version": 1}) and _marker(twin, twin_turn) == before[1]
    assert tv.status(OWNER) == {"turns": 2, "current": 2, "pending": 0}


def test_opt_in_a_failed_hook_leaves_the_pending_repair_to_the_periodic_pass(monkeypatch, optin):
    cid, turn, _ask, final = _indexed()
    monkeypatch.setattr(tv, "configured_owner", lambda: (_ for _ in ()).throw(RuntimeError("not ready")))
    assert reconcile.store(final, {"version": 1})                    # the reconciliation is stored whatever the hook does
    with SessionLocal() as db:
        assert db.get(AgentMessage, final).tool_calls["reconciliation"] == {"version": 1}
    assert tv.status(OWNER)["pending"] == 1 and _ranked("电动车") == []
    monkeypatch.setattr(tv, "configured_owner", lambda: OWNER)
    assert tv.maintain(OWNER, embedder=fake_embed)["repaired"] == 1 and fake_embed.calls == []
    assert _ranked("电动车") == [cid]


def test_opt_in_an_unavailable_owner_or_model_does_not_break_the_reconciliation(monkeypatch, optin):
    _cid, _turn_id, _ask, final = _turn("特斯拉怎么看", "电动车续航不错")
    monkeypatch.setattr(tv, "configured_owner", lambda: None)
    assert tv.refresh_marker(final) == "no_owner" and reconcile.store(final, {"version": 1})
    monkeypatch.setattr(tv, "configured_owner", lambda: OWNER)
    monkeypatch.setattr(tv, "_model", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    assert tv.refresh_marker(final) == "failed" and reconcile.store(final, {"version": 2})
    monkeypatch.delenv(tv.ENV)
    assert tv.refresh_marker(final) == "off"
