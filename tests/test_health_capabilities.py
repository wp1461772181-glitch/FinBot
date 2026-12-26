from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import health_capabilities as hc
from app import system_health as sh
from app.agent_chat_models import (AgentConversation, AgentConversationSummary, AgentMessage, DossierPin, ModelCall, ViewAssumption,
                                   ViewAssumptionCheck)

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
OWNER = "owner-hash"
TABLES = (AgentConversation, AgentMessage, AgentConversationSummary, DossierPin, ModelCall, ViewAssumption, ViewAssumptionCheck)


def ago(**kwargs) -> datetime:
    return NOW - timedelta(**kwargs)


def ledger(*marks: str) -> list:
    return [(mark == "o", None if mark == "o" else mark, ago(days=i + 1)) for i, mark in enumerate(marks)]


@pytest.fixture()
def engine():
    engine = create_engine("sqlite://")
    for model in TABLES:
        model.__table__.create(engine)
    return engine


@pytest.fixture(autouse=True)
def fresh_cache():
    hc._CACHE.clear()
    yield
    hc._CACHE.clear()


# --- turn vectors ---------------------------------------------------------------------------------------------------

def test_turn_vectors_off_is_inactive_not_ok(monkeypatch):
    monkeypatch.setattr("app.turn_vectors.enabled", lambda: False)
    item = hc._turn_vectors(OWNER, NOW)
    assert item["state"] == "inactive" and item["pending"] is None


def test_turn_vectors_read_never_waits_for_status_and_starts_one_refresh(monkeypatch):
    monkeypatch.setattr("app.turn_vectors.enabled", lambda: True)
    monkeypatch.setattr("app.turn_vectors.status", lambda owner: pytest.fail("status must not run in the request"))
    started = []
    monkeypatch.setattr(hc, "_spawn", lambda target, owner: started.append((target, owner)))
    first, second = hc._turn_vectors(OWNER, NOW), hc._turn_vectors(OWNER, NOW)
    assert first["state"] == second["state"] == "unmeasured" and first["refreshing"] is True
    assert started == [(hc._refresh, OWNER)]                    # the second read sees the refresh already running


def test_turn_vectors_cached_status_current_and_pending(monkeypatch):
    monkeypatch.setattr("app.turn_vectors.enabled", lambda: True)
    monkeypatch.setattr("app.turn_vectors.status", lambda owner: {"turns": 100, "current": 90, "pending": 10})
    clock = [1000.0]
    monkeypatch.setattr(hc, "_clock", lambda: clock[0])
    started = []
    monkeypatch.setattr(hc, "_spawn", lambda target, owner: (started.append(owner), target(owner)))     # run it inline
    hc._turn_vectors(OWNER, NOW)
    clock[0] += 30
    item = hc._turn_vectors(OWNER, NOW)
    assert (item["turns"], item["current"], item["pending"], item["state"], item["age_seconds"]) == (100, 90, 10, "stale", 30)
    assert len(started) == 1                                    # still fresh: no second refresh
    clock[0] += hc.CACHE_TTL + 1
    stale = hc._turn_vectors(OWNER, NOW)
    assert stale["turns"] == 100 and len(started) == 2          # the old value is returned while the refresh runs


def test_turn_vectors_small_backlog_and_empty_are_not_alarms(monkeypatch):
    monkeypatch.setattr("app.turn_vectors.enabled", lambda: True)
    monkeypatch.setattr(hc, "_spawn", lambda target, owner: target(owner))
    values = iter([{"turns": 50, "current": 47, "pending": 3}, {"turns": 0, "current": 0, "pending": 0}])
    monkeypatch.setattr("app.turn_vectors.status", lambda owner: next(values))
    hc._turn_vectors(OWNER, NOW)
    assert hc._turn_vectors(OWNER, NOW)["state"] == "ok"
    hc._CACHE.clear()
    hc._turn_vectors(OWNER, NOW)
    assert hc._turn_vectors(OWNER, NOW)["state"] == "idle"


def test_turn_vectors_failed_refresh_is_unknown_and_retried_later(monkeypatch):
    monkeypatch.setattr("app.turn_vectors.enabled", lambda: True)

    def boom(owner):
        raise RuntimeError("password=hunter2 host=db.internal")
    monkeypatch.setattr("app.turn_vectors.status", boom)
    clock = [1000.0]
    monkeypatch.setattr(hc, "_clock", lambda: clock[0])
    started = []
    monkeypatch.setattr(hc, "_spawn", lambda target, owner: (started.append(owner), target(owner)))
    hc._turn_vectors(OWNER, NOW)
    item = hc._turn_vectors(OWNER, NOW)
    assert item["state"] == "unknown" and "hunter2" not in repr(item) and len(started) == 1
    clock[0] += hc.RETRY_AFTER + 1
    hc._turn_vectors(OWNER, NOW)
    assert len(started) == 2


def test_turn_vector_cache_is_bounded_per_owner(monkeypatch):
    monkeypatch.setattr("app.turn_vectors.status", lambda owner: {"turns": 1, "current": 1, "pending": 0})
    monkeypatch.setattr(hc, "_spawn", lambda target, owner: target(owner))
    for i in range(hc.MAX_OWNERS + 5):
        hc._turn_snapshot(f"owner-{i}")
    assert len(hc._CACHE) <= hc.MAX_OWNERS and f"owner-{hc.MAX_OWNERS + 4}" in hc._CACHE


# --- memory model ---------------------------------------------------------------------------------------------------

def _memory(monkeypatch, engine, rows, resolved=({"name": "memory-model", "api_key": "sk-secret", "base_url": "https://internal.example"}, {"source": "role"}),
            others=()):
    """``rows`` are calls of the current model ("memory-model"); ``others`` are extra ModelCall rows of anything else."""
    def resolve(owner, role):
        assert (owner, role) == (OWNER, "memory")
        if isinstance(resolved, Exception):
            raise resolved
        return resolved
    monkeypatch.setattr("app.agent_model_roles.resolve_with_source", resolve)
    with Session(engine) as db:
        for ok, error, at in rows:
            _call(db, ok, error, at)
        for kwargs in others:
            _call(db, **{"ok": True, "error": None, "at": ago(days=1), **kwargs})
        db.flush()
        return hc._memory_model(OWNER, NOW, db)


_call_ids = iter(range(1, 10_000))


def _call(db, ok, error, at, catalog_name="memory-model", owner=OWNER, purpose="memory"):
    db.add(ModelCall(id=next(_call_ids), created_at=at, owner_hash=owner, purpose=purpose, provider="p", model="provider-id",
                     catalog_name=catalog_name, ok=ok, error=error))


def test_configured_memory_model_without_calls_is_unmeasured_never_ok(monkeypatch, engine):
    item = _memory(monkeypatch, engine, [])
    assert item["state"] == "unmeasured" and item["model"] == "memory-model" and item["last_ok_at"] is None
    assert "sk-secret" not in repr(item) and "internal.example" not in repr(item)


def test_memory_model_state_comes_from_real_calls(monkeypatch, engine):
    assert _memory(monkeypatch, engine, ledger("o"))["state"] == "ok"
    failing = _memory(monkeypatch, engine, ledger("provider_invalid_key", "provider_invalid_key", "timeout", "o"))
    assert failing["state"] == "failing" and failing["last_code"] == "provider_invalid_key" and failing["last_ok_at"] is not None
    assert _memory(monkeypatch, engine, ledger("Bearer sk-x", "o"))["last_code"] == "error"


def test_no_usable_memory_model_is_inactive(monkeypatch, engine):
    item = _memory(monkeypatch, engine, ledger("o"), resolved=RuntimeError("no key sk-abc"))
    assert (item["state"], item["model"], item["reason"]) == ("inactive", None, "no_model") and "sk-abc" not in repr(item)


def test_a_reused_catalog_name_with_a_different_model_is_unmeasured(monkeypatch, engine):
    item = _memory(monkeypatch, engine, ledger("o"),
                   resolved=({"name": "memory-model", "model": "replacement-id", "provider": "p"}, {"source": "role"}))
    assert item["state"] == "unmeasured"


def test_calls_of_a_previous_model_say_nothing_about_the_current_one(monkeypatch, engine):
    old_failures = [{"catalog_name": "old-model", "ok": False, "error": "timeout", "at": ago(days=i)} for i in range(1, 5)]
    item = _memory(monkeypatch, engine, [], others=old_failures)
    assert item["state"] == "unmeasured" and item["last_failure_at"] is None and item["last_ok_at"] is None      # old failures do not condemn it
    old_ok = [{"catalog_name": "old-model", "at": ago(hours=1)}, {"catalog_name": None, "at": ago(hours=1)}]
    assert _memory(monkeypatch, engine, [], others=old_ok)["state"] == "unmeasured"                              # old successes do not vouch for it


def test_memory_evidence_is_the_current_models_own_owner_and_purpose(monkeypatch, engine):
    others = [{"owner": "other", "at": ago(hours=1)}, {"purpose": "summary", "at": ago(hours=1)},
              {"catalog_name": "old-model", "ok": False, "error": "timeout", "at": ago(hours=1)}]
    item = _memory(monkeypatch, engine, [(False, "timeout", ago(days=2)), (True, None, ago(days=3))], others=others)
    assert item["last_ok_at"].startswith("2026-12-23") and item["failure_count"] == 1       # only its own two calls were counted


def test_a_changed_model_is_measured_by_its_own_calls(monkeypatch, engine):
    resolved = ({"name": "new-model"}, {"source": "role"})
    own = [{"catalog_name": "new-model", "at": ago(hours=2)}]
    item = _memory(monkeypatch, engine, [(False, "timeout", ago(days=1))], resolved=resolved, others=own)
    assert item["model"] == "new-model" and item["state"] == "ok" and item["failure_count"] == 0


# --- view checks ----------------------------------------------------------------------------------------------------

def _assumption(db, *, owner=OWNER, kind="numeric", status="active") -> uuid.UUID:
    row = ViewAssumption(owner_hash=owner, view_id=uuid.uuid4(), symbol="AAPL", text="t", falsifier="f", kind=kind, status=status, created_at=ago(days=30))
    db.add(row)
    db.flush()
    return row.id


def _check(db, assumption_id, verdict, when, owner=OWNER, filed=None):
    db.add(ViewAssumptionCheck(owner_hash=owner, assumption_id=assumption_id, view_id=uuid.uuid4(), symbol="AAPL",
                               accession_number=uuid.uuid4().hex[:20], verdict=verdict, judged_by="code", created_at=when, filed_at=filed))


def _views(monkeypatch, db, due=0):
    monkeypatch.setattr("app.thesis_scan._plan", lambda owner, now: [{}] * due)
    return hc._view_checks(OWNER, NOW, db)


def test_no_active_assumption_is_idle(monkeypatch, engine):
    with Session(engine) as db:
        _assumption(db, status="withdrawn")
        _assumption(db, owner="other")
        assert _views(monkeypatch, db)["state"] == "idle"


def test_switch_off_with_active_assumptions_is_inactive(monkeypatch, engine):
    monkeypatch.setenv("FINBOT_THESIS_CHECK", "0")
    with Session(engine) as db:
        _assumption(db)
        item = _views(monkeypatch, db)
    assert item["state"] == "inactive" and item["enabled"] is False and item["active"] == 1


def test_active_but_never_checked_is_unmeasured(monkeypatch, engine):
    with Session(engine) as db:
        _assumption(db)
        item = _views(monkeypatch, db)
    assert item["state"] == "unmeasured" and item["unchecked"] == 1 and item["last_check_at"] is None


def test_checks_use_each_assumptions_newest_verdict(monkeypatch, engine):
    with Session(engine) as db:
        a, b, c = _assumption(db, kind="textual"), _assumption(db), _assumption(db)
        _check(db, a, "unknown", ago(days=20))
        _check(db, a, "holds", ago(days=2))                # the newer verdict wins
        _check(db, b, "broken", ago(days=1))
        _check(db, c, "holds", ago(days=1), owner="other")
        db.flush()
        item = _views(monkeypatch, db)
    assert (item["holds"], item["broken"], item["unknown"], item["unchecked"]) == (1, 1, 0, 1)
    assert item["state"] == "ok" and item["textual"] == 1 and item["last_check_at"].startswith("2026-12-25")


def test_unknown_verdict_is_degraded_and_old_backlog_is_stale(monkeypatch, engine):
    with Session(engine) as db:
        a = _assumption(db)
        _check(db, a, "unknown", ago(hours=5))
        db.flush()
        assert _views(monkeypatch, db)["state"] == "degraded"
        db.query(ViewAssumptionCheck).delete()
        _check(db, a, "holds", ago(days=10))
        db.flush()
        assert _views(monkeypatch, db, due=2)["state"] == "stale"
        assert _views(monkeypatch, db, due=0)["state"] == "ok"


def test_a_backfilled_old_filing_does_not_replace_the_latest_verdict(monkeypatch, engine):
    with Session(engine) as db:
        a = _assumption(db)
        _check(db, a, "holds", ago(days=20), filed=ago(days=10))         # the newest filing holds
        _check(db, a, "unknown", ago(hours=1), filed=ago(days=400))      # an old filing, checked (backfilled) just now
        db.flush()
        item = _views(monkeypatch, db)
    assert (item["holds"], item["unknown"]) == (1, 0) and item["state"] == "ok"
    assert item["last_check_at"].startswith("2026-12-26")                # the scan did run recently


def test_verdict_order_ties_fall_back_to_created_at_then_id(monkeypatch, engine):
    with Session(engine) as db:
        a, b = _assumption(db), _assumption(db)
        _check(db, a, "broken", ago(days=3), filed=ago(days=5))
        _check(db, a, "holds", ago(days=2), filed=ago(days=5))           # same filing time: the later created_at wins
        _check(db, b, "unknown", ago(days=9))                            # no filed_at: created_at stands in for it
        _check(db, b, "broken", ago(days=4), filed=ago(days=6))          # filed 6 days ago, newer than the 9 days of the other
        db.flush()
        item = _views(monkeypatch, db)
    assert (item["holds"], item["broken"], item["unknown"]) == (1, 1, 0)


def test_many_unrelated_checks_do_not_hide_an_active_assumptions_verdict(monkeypatch, engine):
    with Session(engine) as db:
        a, withdrawn, other = _assumption(db), _assumption(db, status="withdrawn"), _assumption(db, owner="other")
        _check(db, a, "broken", ago(days=40))
        for i in range(1100):                                            # more newer checks than any row limit, of assumptions not asked about
            _check(db, withdrawn, "holds", ago(minutes=i + 1))
            _check(db, other, "holds", ago(minutes=i + 1), owner="other")
        db.flush()
        item = _views(monkeypatch, db)
    assert (item["broken"], item["holds"], item["unchecked"]) == (1, 0, 0)


def test_a_fresh_check_with_due_items_is_not_an_alarm(monkeypatch, engine):
    with Session(engine) as db:
        _check(db, _assumption(db), "holds", ago(hours=6))
        item = _views(monkeypatch, db, due=3)
    assert item["state"] == "ok" and item["due"] == 3


# --- dossier pins ---------------------------------------------------------------------------------------------------

def test_dossier_pins_count_orphans_and_missing_turns_but_not_archived(engine):
    with Session(engine) as db:
        live, archived = uuid.uuid4(), uuid.uuid4()
        db.add_all([AgentConversation(id=live, owner_hash=OWNER), AgentConversation(id=archived, owner_hash=OWNER, archived_at=ago(days=1))])
        good, gone = uuid.uuid4(), uuid.uuid4()
        db.add(AgentMessage(conversation_id=live, turn_id=good, sequence=1, role="user", content="q"))
        db.add(AgentMessage(conversation_id=archived, turn_id=gone, sequence=1, role="user", content="q"))
        db.add_all([
            DossierPin(owner_hash=OWNER, symbol="AAPL", conversation_id=live, turn_id=good),          # fine
            DossierPin(owner_hash=OWNER, symbol="AAPL", conversation_id=live, turn_id=uuid.uuid4()),  # turn is gone
            DossierPin(owner_hash=OWNER, symbol="AAPL", conversation_id=archived, turn_id=gone),      # archived on purpose
            DossierPin(owner_hash=OWNER, symbol="MSFT", conversation_id=uuid.uuid4(), turn_id=uuid.uuid4()),   # no conversation
            DossierPin(owner_hash="other", symbol="MSFT", conversation_id=uuid.uuid4(), turn_id=uuid.uuid4()),
        ])
        db.flush()
        item = hc._dossier_pins(OWNER, NOW, db)
    assert (item["pins"], item["missing"], item["orphan"], item["archived"], item["state"]) == (4, 1, 1, 1, "degraded")


def test_dossier_without_pins_is_idle_and_clean_pins_are_ok(engine):
    with Session(engine) as db:
        assert hc._dossier_pins(OWNER, NOW, db)["state"] == "idle"
        conversation, turn = uuid.uuid4(), uuid.uuid4()
        db.add(AgentConversation(id=conversation, owner_hash=OWNER))
        db.add(AgentMessage(conversation_id=conversation, turn_id=turn, sequence=1, role="assistant", content="a"))
        db.add(DossierPin(owner_hash=OWNER, symbol="AAPL", conversation_id=conversation, turn_id=turn))
        db.flush()
        assert hc._dossier_pins(OWNER, NOW, db)["state"] == "ok"


# --- summary backlog ------------------------------------------------------------------------------------------------

def _chat(db, chars: int, *, last=ago(hours=5), owner=OWNER, origin=None, archived=None, summary_upto: int | None = None) -> uuid.UUID:
    cid = uuid.uuid4()
    db.add(AgentConversation(id=cid, owner_hash=owner, origin=origin, archived_at=archived, updated_at=last, created_at=ago(days=3)))
    db.add(AgentMessage(conversation_id=cid, turn_id=uuid.uuid4(), sequence=1, role="user", content="x" * 10, created_at=last))
    db.add(AgentMessage(conversation_id=cid, turn_id=uuid.uuid4(), sequence=2, role="assistant", content="y" * chars, created_at=last))
    if summary_upto is not None:
        db.add(AgentConversationSummary(conversation_id=cid, seq=1, from_sequence=1, upto_sequence=summary_upto, content="s", created_at=ago(hours=4)))
    return cid


@pytest.fixture()
def small_budget(monkeypatch):
    monkeypatch.setattr("app.agent_context.HISTORY_BUDGET", 100)         # "far behind" is then more than 300 characters
    monkeypatch.setattr(sh, "_ledger_rows", lambda db, since, *conditions: [])


def test_no_recent_chats_is_idle(engine, small_budget):
    with Session(engine) as db:
        assert hc._summary_backlog(OWNER, NOW, db)["state"] == "idle"


def test_long_chat_inside_the_budget_is_normal(engine, small_budget):
    with Session(engine) as db:
        _chat(db, 250)
        db.flush()
        item = hc._summary_backlog(OWNER, NOW, db)
    assert item["state"] == "ok" and item["behind"] == 0 and item["chats"] == 1


def test_far_behind_chat_is_stale_and_summary_failures_make_it_degraded(engine, small_budget, monkeypatch):
    with Session(engine) as db:
        _chat(db, 900)
        db.flush()
        assert hc._summary_backlog(OWNER, NOW, db)["state"] == "stale"
        monkeypatch.setattr(sh, "_ledger_rows", lambda db, since, *conditions: ledger("timeout"))
        item = hc._summary_backlog(OWNER, NOW, db)
    assert item["state"] == "degraded" and item["behind"] == 1 and item["last_code"] == "timeout"


def test_covered_recent_archived_ruler_and_other_owner_chats_are_not_behind(engine, small_budget):
    with Session(engine) as db:
        _chat(db, 900, summary_upto=2)                      # the summary covers it
        _chat(db, 900, last=ago(minutes=10))                # still being written
        _chat(db, 900, archived=ago(days=1))
        _chat(db, 900, origin="ruler")
        _chat(db, 900, owner="other")
        _chat(db, 900, last=ago(days=40))                   # not recent
        db.flush()
        item = hc._summary_backlog(OWNER, NOW, db)
    assert item["behind"] == 0 and item["state"] == "ok" and item["last_summary_at"] is not None


def test_summary_counts_only_text_after_the_summary(engine, small_budget):
    with Session(engine) as db:
        _chat(db, 900, summary_upto=1)                      # the long answer (sequence 2) is not covered
        db.flush()
        assert hc._summary_backlog(OWNER, NOW, db)["behind"] == 1


# --- collect and the aggregate --------------------------------------------------------------------------------------

def test_one_unreadable_item_is_unknown_and_the_rest_stand(monkeypatch):
    def broken(owner, now, db):
        raise RuntimeError("password=hunter2")
    monkeypatch.setattr("app.turn_vectors.enabled", lambda: False)
    monkeypatch.setattr(hc, "READERS", (("turn_vectors", False, hc._turn_vectors), ("memory_model", True, broken),
                                        ("dossier_pins", True, lambda owner, now, db: {"id": "dossier_pins", "state": "ok"})))
    items = hc.collect(OWNER, NOW, lambda: nullcontext())
    assert [(i["id"], i["state"]) for i in items] == [("turn_vectors", "inactive"), ("memory_model", "unknown"), ("dossier_pins", "ok")]
    assert "hunter2" not in repr(items)


def test_health_carries_capabilities_without_changing_areas_or_overall(monkeypatch):
    monkeypatch.setattr(sh, "_ledger_rows", lambda db, since, *conditions: [])
    monkeypatch.setattr(sh, "_market_rows", lambda db, since: [])
    monkeypatch.setattr(sh, "_newest_news", lambda db: None)
    monkeypatch.setattr(sh, "_delivery_rows", lambda db, since, owner, channel: [])
    monkeypatch.setattr(sh, "_release_extras", lambda: {"pending": None, "waiting_seconds": None})
    monkeypatch.setattr(hc, "collect", lambda owner, now, factory: [{"id": "memory_model", "state": "failing"}])
    health = sh.build_health(OWNER, now=NOW, db_factory=lambda: nullcontext())
    assert health["capabilities"] == [{"id": "memory_model", "state": "failing"}]
    assert health["overall"] == "idle" and len(health["areas"]) == 7

    def broken(owner, now, factory):
        raise RuntimeError("x")
    monkeypatch.setattr(hc, "collect", broken)
    assert sh.build_health(OWNER, now=NOW, db_factory=lambda: nullcontext())["capabilities"] == []
