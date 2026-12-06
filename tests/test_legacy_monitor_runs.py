"""The legacy official monitor (OFFICIAL_MONITOR_MODE unset, the box's setting) records each pass where the status readers look."""
import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app import background, official_monitor
from app.agent_chat_store import owner_hash
from app.agent_workflow import tools
from app.agent_workflow.state import AgentRuntimeContext
from app.database import Base, SessionLocal, engine
from app.forecast_v2_models import OfficialMonitorRunV2
from app.official_monitor import OfficialMonitorResult, SymbolMonitorResult
from app.official_monitor_v2 import _prior_watermarks

OLD = datetime(2026, 10, 31, 3, tzinfo=UTC)


@pytest.fixture
def runs(disposable_database, monkeypatch):
    Base.metadata.create_all(engine)
    monkeypatch.delenv("OFFICIAL_MONITOR_MODE", raising=False)
    monkeypatch.setattr(tools, "owner_credential_matches", lambda value: value == "owner")
    with SessionLocal() as db:
        db.query(OfficialMonitorRunV2).delete(synchronize_session=False)
        # the last V2 run, weeks old: what the status tool used to report as the newest
        db.add(OfficialMonitorRunV2(status="succeeded", started_at=OLD, completed_at=OLD, per_symbol_results={"AAPL": {}},
                                    last_success_watermark={"AAPL": {"scanned_through_date": "2026-10-31"}}))
        db.commit()
    yield
    with SessionLocal() as db:
        db.query(OfficialMonitorRunV2).delete(synchronize_session=False)
        db.commit()


def _rows():
    with SessionLocal() as db:
        return list(db.query(OfficialMonitorRunV2).order_by(OfficialMonitorRunV2.started_at.desc()))


def test_a_legacy_pass_is_recorded_and_the_status_tool_reports_it(runs, monkeypatch):
    now = datetime.now(UTC)
    monkeypatch.setattr(official_monitor, "run_once", lambda **kw: OfficialMonitorResult(observed_at=now, symbols=[
        SymbolMonitorResult(symbol="AAPL", discovered_count=3, created_count=1, skipped_count=2),
        SymbolMonitorResult(symbol="NVDA", error="SEC returned 429")]))
    background.run_sec_monitor()
    newest = _rows()[0]
    assert newest.status == "partial" and newest.started_at == now
    assert newest.per_symbol_results["AAPL"]["created_count"] == 1
    assert newest.error_summary == {"NVDA": "SEC returned 429"}
    assert newest.next_due_at == now + timedelta(hours=1) and newest.last_success_watermark is None

    context = AgentRuntimeContext("custom", "test", "dummy", identity_credential="owner", owner_hash=owner_hash("owner"))
    r = asyncio.run(tools.invoke("query_system_status", {"kind": "monitor", "limit": 1}, context))
    assert r["ok"] and r["data"][0]["status"] == "partial"
    assert r["data"][0]["error_summary"] == {"NVDA": "SEC returned 429"}
    r = asyncio.run(tools.invoke("query_system_status", {"kind": "monitor", "symbol": "AAPL", "limit": 1}, context))
    assert r["ok"] and r["data"][0]["status"] == "partial"


def test_a_clean_pass_is_succeeded(runs, monkeypatch):
    now = datetime.now(UTC)
    monkeypatch.setattr(official_monitor, "run_once", lambda **kw: OfficialMonitorResult(observed_at=now, symbols=[
        SymbolMonitorResult(symbol="AAPL")]))
    background.run_sec_monitor()
    assert _rows()[0].status == "succeeded" and _rows()[0].error_summary is None


def test_a_pass_that_raises_is_recorded_as_failed_and_still_raises(runs, monkeypatch):
    def boom(**kw):
        raise RuntimeError("database went away")
    monkeypatch.setattr(official_monitor, "run_once", boom)
    with pytest.raises(RuntimeError):
        background.run_sec_monitor()
    newest = _rows()[0]
    assert newest.status == "failed" and newest.error_summary == {"monitor": "RuntimeError: database went away"}


def test_legacy_rows_do_not_become_the_v2_cursor(runs):
    official_monitor.record_run(started_at=datetime.now(UTC), result=OfficialMonitorResult(observed_at=datetime.now(UTC), symbols=[]))
    with SessionLocal() as db:
        assert _prior_watermarks(db=db, before_run_id=_rows()[0].id) == {"AAPL": {"scanned_through_date": "2026-10-31"}}


def test_a_failure_to_record_never_stops_the_monitor(runs, monkeypatch):
    def broken():
        raise RuntimeError("no database")
    monkeypatch.setattr(official_monitor, "SessionLocal", broken)
    official_monitor.record_run(started_at=datetime.now(UTC), error="x")      # logged, not raised


def test_a_guest_sees_the_run_status_but_not_its_error_text(runs, monkeypatch):
    monkeypatch.setattr(official_monitor, "run_once", lambda **kw: OfficialMonitorResult(observed_at=datetime.now(UTC), symbols=[
        SymbolMonitorResult(symbol="NVDA", error="SEC returned 429")]))
    background.run_sec_monitor()
    context = AgentRuntimeContext("custom", "test", "dummy", identity_credential="guest", owner_hash=owner_hash("guest"))
    r = asyncio.run(tools.invoke("query_system_status", {"kind": "monitor", "limit": 1}, context))
    assert r["ok"] and r["data"][0]["status"] == "failed" and "error_summary" not in r["data"][0]


def test_a_ticker_sec_does_not_list_is_not_a_failure(runs, monkeypatch):
    # An ETF the owner holds (ITA, SMH) files nothing with SEC: every pass would otherwise be "partial" and the monitor "degraded".
    from app.sec_filings import SecTickerNotListedError

    def scan(*, symbol, **kw):
        if symbol == "SMH":
            raise SecTickerNotListedError("SEC does not list this ticker; check the symbol spelling or share class")
        return [], 0, 0
    monkeypatch.setattr(official_monitor, "scan_sec_filings", scan)
    monkeypatch.setattr(official_monitor, "_latest_observed_root", lambda **kw: None)
    with SessionLocal() as db:
        result = official_monitor.run_once(db=db, provider=object(), symbols=["AAPL", "SMH"], revision_callback=lambda **kw: None)
    official_monitor.record_run(started_at=result.observed_at, result=result)
    newest = _rows()[0]
    assert newest.status == "succeeded" and newest.error_summary is None
    assert newest.per_symbol_results["SMH"] == {"not_listed": True}


def test_only_unlisted_tickers_and_one_failure_is_failed(runs):
    result = OfficialMonitorResult(observed_at=datetime.now(UTC), symbols=[
        SymbolMonitorResult(symbol="SMH", not_listed=True), SymbolMonitorResult(symbol="AAPL", error="SEC returned 503")])
    official_monitor.record_run(started_at=result.observed_at, result=result)
    assert _rows()[0].status == "failed"


def test_the_unlisted_error_is_still_a_sec_filings_error():
    from app.sec_filings import SecFilingsError, SecTickerNotListedError
    assert issubclass(SecTickerNotListedError, SecFilingsError)    # every existing handler still catches it


def test_the_monitor_logs_a_summary_line_not_every_filing(runs, monkeypatch, caplog):
    monkeypatch.setattr(official_monitor, "run_once", lambda **kw: OfficialMonitorResult(observed_at=datetime.now(UTC), symbols=[
        SymbolMonitorResult(symbol="AAPL", created_count=2), SymbolMonitorResult(symbol="SMH", not_listed=True),
        SymbolMonitorResult(symbol="NVDA", error="SEC returned 429")]))
    with caplog.at_level("INFO", logger="app.background"):
        background.run_sec_monitor()
    assert "sec monitor: symbols=3 new=2 not_listed=1 errors=['NVDA']" in caplog.text
