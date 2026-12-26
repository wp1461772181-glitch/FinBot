from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import system_health as sh

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def at(minutes_ago: int) -> datetime:
    return NOW - timedelta(minutes=minutes_ago)


def rows(*marks: str) -> list:
    """'o' = ok, a word = a failure with that code; newest first, one minute apart."""
    return [(mark == "o", None if mark == "o" else mark, at(i + 1)) for i, mark in enumerate(marks)]


def client(monkeypatch, owner_ok: bool = True) -> TestClient:
    monkeypatch.setattr("app.agent_chat_identity.owner_credential_matches", lambda value: owner_ok and value == "owner-session")
    monkeypatch.setattr("app.agent_chat_store.owner_hash", lambda value: "owner-hash")
    monkeypatch.setattr(sh, "build_health", lambda owner, **_: {"checked_at": NOW.isoformat(), "overall": "ok", "areas": [], "owner": owner})
    app = FastAPI()
    app.include_router(sh.router)
    return TestClient(app)


def test_guest_and_missing_session_are_refused(monkeypatch):
    http = client(monkeypatch)
    assert http.get("/agent-chat/system-health").status_code == 403
    assert http.get("/agent-chat/system-health", headers={"X-Chat-Session": "a-guest-session"}).status_code == 403
    assert http.get("/agent-chat/system-health", headers={"X-Chat-Session": "a-guest-session"}).json() == {"detail": "owner_only"}


def test_owner_gets_the_aggregate_for_their_own_hash(monkeypatch):
    body = client(monkeypatch).get("/agent-chat/system-health", headers={"X-Chat-Session": "owner-session"}).json()
    assert body["owner"] == "owner-hash" and body["overall"] == "ok"


def test_no_attempts_is_idle_not_healthy():
    state = sh.summarize([], NOW)
    assert state["state"] == "idle" and state["last_attempt_at"] is None and state["streak"] == 0


def test_a_success_is_ok():
    state = sh.summarize(rows("o", "o"), NOW)
    assert (state["state"], state["streak"], state["ok_count"], state["failure_count"]) == ("ok", 0, 2, 0)


def test_one_or_two_failures_in_a_row_are_degraded_not_failing():
    assert sh.summarize(rows("provider_invalid_key", "o"), NOW)["state"] == "degraded"
    assert sh.summarize(rows("a", "a", "o"), NOW)["state"] == "degraded"


def test_three_failures_in_a_row_are_a_continuing_fault():
    state = sh.summarize(rows("provider_invalid_key", "provider_invalid_key", "timeout", "o"), NOW)
    assert state["state"] == "failing" and state["streak"] == 3
    assert state["last_code"] == "provider_invalid_key"
    assert state["since"] == at(3).isoformat()          # the oldest failure of the run
    assert state["last_ok_at"] == at(4).isoformat()


def test_a_success_ends_the_fault_and_is_reported_as_recovered():
    state = sh.summarize(rows("o", "a", "a", "a", "o"), NOW)
    assert state["state"] == "recovered" and state["streak"] == 0
    assert state["last_ok_at"] == at(1).isoformat()


def test_a_recovery_older_than_a_day_is_plain_ok():
    old = [(ok, code, when - timedelta(days=2)) for ok, code, when in rows("o", "a", "a", "a")]
    assert sh.summarize(old, NOW)["state"] == "ok"


def test_a_code_that_is_not_a_short_code_is_never_returned():
    state = sh.summarize(rows("Bearer sk-secret key=abc failed", "x", "x"), NOW)
    assert state["last_code"] == "error"
    assert "sk-" not in repr(state)


def test_only_known_codes_pass_the_allowlist_and_look_alikes_collapse():
    assert sh._code("provider_invalid_key") == "provider_invalid_key"
    assert sh._code(" Timeout ") == "timeout"
    assert sh._code("provider_new_unknown_code") == "error"         # well-formed, but not on the list
    assert sh._code("sk_live_abc123") == "error"
    assert sh._code(None) is None and sh._code("") is None


def _fake_reads(monkeypatch, *, ledger, market=(), news=None, delivery=None):
    monkeypatch.setattr(sh, "_ledger_rows", lambda db, since, *conditions: list(ledger))
    monkeypatch.setattr(sh, "_market_rows", lambda db, since: list(market))
    monkeypatch.setattr(sh, "_newest_news", lambda db: news)
    monkeypatch.setattr(sh, "_delivery_rows", lambda db, since, owner, channel: list((delivery or {}).get(channel, [])))
    monkeypatch.setattr(sh, "_release_extras", lambda: {"pending": 2, "waiting_seconds": None})


def test_aggregate_names_every_area_and_marks_the_failing_one(monkeypatch):
    _fake_reads(monkeypatch, ledger=rows("a", "a", "a", "o"), market=rows("o"), news=at(60))
    health = sh.build_health("owner-hash", now=NOW, db_factory=lambda: nullcontext())
    by_id = {area["id"]: area for area in health["areas"]}
    assert list(by_id) == ["chat_model", "release_figures", "news_model", "market_data", "news_feed", "telegram_delivery", "wechat_delivery"]
    assert health["overall"] == "failing" and by_id["chat_model"]["state"] == "failing"
    assert by_id["release_figures"]["pending"] == 2
    assert by_id["market_data"]["state"] == "ok" and by_id["news_feed"]["state"] == "ok"
    assert by_id["telegram_delivery"]["state"] == by_id["wechat_delivery"]["state"] == "idle"     # no records: no signal


def test_each_delivery_channel_is_its_own_area(monkeypatch):
    failed = rows(*["delivery_failed"] * 3)
    _fake_reads(monkeypatch, ledger=[], delivery={"telegram": failed, "wechat": rows("o")})
    health = sh.build_health("owner-hash", now=NOW, db_factory=lambda: nullcontext())
    by_id = {area["id"]: area for area in health["areas"]}
    assert (by_id["telegram_delivery"]["state"], by_id["wechat_delivery"]["state"]) == ("failing", "ok")
    assert by_id["telegram_delivery"]["last_code"] == "delivery_failed"


def test_delivery_rows_are_scoped_to_owner_and_channel_and_carry_no_text_or_raw_error():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.agent_chat_models import AgentTelegramMessage as Message
    engine = create_engine("sqlite://")
    Message.__table__.create(engine)

    def message(owner, channel, status, minutes_ago, source="notify", **extra):
        return Message(owner_hash=owner, channel=channel, status=status, source=source, text="secret body 12345",
                       created_at=at(minutes_ago), sent_at=at(minutes_ago) if status == "sent" else None, **extra)
    with Session(engine) as db:
        db.add_all([
            message("owner-hash", "telegram", "sent", 5, source="reply"),
            message("owner-hash", "telegram", "failed", 3, failure="Bearer sk-secret"),
            message("owner-hash", "telegram", "pending", 2),
            message("owner-hash", "wechat", "failed", 4),
            message("other-hash", "telegram", "failed", 1),
            message("owner-hash", "telegram", "failed", 60 * 24 * 30),           # outside the window
        ])
        db.commit()
        since = NOW - timedelta(days=sh.LOOKBACK_DAYS)
        telegram = sh._delivery_rows(db, since, "owner-hash", "telegram")
        wechat = sh._delivery_rows(db, since, "owner-hash", "wechat")
    assert [(ok, code) for ok, code, _ in telegram] == [(False, "delivery_failed"), (True, None)]      # newest first, no pending
    assert [(ok, code) for ok, code, _ in wechat] == [(False, "delivery_failed")]
    assert "sk-secret" not in repr(telegram) and "secret body" not in repr(telegram)
    state = sh.summarize(telegram, NOW)
    assert state["last_code"] == "delivery_failed" and "sk-secret" not in repr(state)


def test_old_market_data_and_news_are_stale_and_unread_areas_are_unknown(monkeypatch):
    _fake_reads(monkeypatch, ledger=[], market=[(True, None, NOW - timedelta(days=6))], news=NOW - timedelta(days=3))
    health = sh.build_health("owner-hash", now=NOW, db_factory=lambda: nullcontext())
    by_id = {area["id"]: area for area in health["areas"]}
    assert (by_id["market_data"]["state"], by_id["news_feed"]["state"], by_id["chat_model"]["state"]) == ("stale", "stale", "idle")

    def broken(db, since):
        raise RuntimeError("password=hunter2 host=db.internal")
    monkeypatch.setattr(sh, "_market_rows", broken)
    health = sh.build_health("owner-hash", now=NOW, db_factory=lambda: nullcontext())
    market = next(area for area in health["areas"] if area["id"] == "market_data")
    assert market["state"] == "unknown" and "hunter2" not in repr(health)
