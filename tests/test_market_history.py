"""A stock's saved history reaches as far back as the benchmark's; a short one is filled, and only on --apply."""

from datetime import UTC, date, datetime, timedelta

import pytest

from app.database import Base, SessionLocal, engine
from app.market_data import YAHOO_SOURCE, DailyPrice, MarketDataError
from app.market_data_ingestion import ingest_market_data
from app.market_history import _first_saved, backfill, history_start
from app.market_time import _xnys_calendar_for_year
from app.models import MarketPrice, MarketPriceRevision

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
BENCH_FIRST = date(2026, 6, 1)
SHORT_FIRST = date(2026, 11, 2)


@pytest.fixture(autouse=True)
def price_tables(disposable_database):
    Base.metadata.create_all(bind=engine)
    _clear()
    yield
    _clear()


def _clear():
    with SessionLocal() as db:
        for model in (MarketPriceRevision, MarketPrice):
            db.query(model).filter(model.symbol.in_(("SPY", "AMD", "AAPL", "INTC"))).delete(synchronize_session=False)
        db.commit()


def _days(symbol, start, end):
    sessions = _xnys_calendar_for_year(2026).sessions_in_range(start.isoformat(), end.isoformat())
    return [DailyPrice(symbol=symbol, trading_date=day.date(), open=10.0, high=11.0, low=9.0, close=10.5, volume=1000) for day in sessions]


def _provider(calls):
    def fetch(symbol, start, end):
        calls.append((symbol, start, end))
        return _days(symbol, start, end)
    return fetch


@pytest.fixture()
def seeded():
    ingest_market_data(["SPY"], BENCH_FIRST, date(2026, 12, 4), NOW, fetcher=_provider([]))
    ingest_market_data(["AMD"], SHORT_FIRST, date(2026, 12, 4), NOW, fetcher=_provider([]))
    ingest_market_data(["AAPL"], BENCH_FIRST, date(2026, 12, 4), NOW, fetcher=_provider([]))


def test_history_starts_where_the_benchmark_does_and_a_year_back_on_an_empty_install(seeded):
    with SessionLocal() as db:
        assert history_start(db, date(2026, 12, 4)) == BENCH_FIRST
        for model in (MarketPriceRevision, MarketPrice):
            db.query(model).filter(model.symbol == "SPY").delete()
        db.commit()
        assert history_start(db, date(2026, 12, 4)) == date(2026, 12, 4) - timedelta(days=370)


def test_the_plan_reads_only_and_apply_fills_the_sessions_before_the_first_saved_one(seeded):
    calls = []
    plan = backfill(["AMD", "AAPL", "INTC"], fetcher=_provider(calls), now=NOW)
    assert calls == []
    assert plan["AMD"] == {"status": "short", "first": "2026-11-02", "from": "2026-06-01", "through": "2026-11-01"}
    assert plan["AAPL"]["status"] == "complete" and plan["INTC"]["status"] == "no_prices_yet"

    done = backfill(["AMD", "AAPL"], apply=True, fetcher=_provider(calls), now=NOW)
    assert calls == [("AMD", BENCH_FIRST, date(2026, 11, 1))]            # only the gap, only the short stock
    assert done["AMD"]["status"] == "filled" and done["AMD"]["first"] == "2026-06-01" and done["AMD"]["inserted_count"] == len(_days("AMD", BENCH_FIRST, date(2026, 11, 1)))
    with SessionLocal() as db:
        assert _first_saved(db, "AMD", YAHOO_SOURCE) == BENCH_FIRST
    # again: nothing left to do, the provider is not asked
    assert backfill(["AMD"], apply=True, fetcher=_provider(calls), now=NOW)["AMD"]["status"] == "complete" and len(calls) == 1


def test_a_stock_the_provider_has_nothing_earlier_for_and_a_provider_failure_are_reported_not_raised(seeded):
    assert backfill(["AMD"], apply=True, fetcher=lambda *_: [], now=NOW)["AMD"]["status"] == "nothing_earlier"

    def broken(*_):
        raise MarketDataError("provider down")
    report = backfill(["AMD"], apply=True, fetcher=broken, now=NOW)["AMD"]
    assert report["status"] == "failed" and report["error"] == "MarketDataError" and "reason" not in report


def test_a_session_with_no_trade_is_stored_and_a_refused_row_says_which_check_refused_it(seeded):
    def with_volume(volume):
        def fetch(symbol, start, end):
            rows = _days(symbol, start, end)
            return [DailyPrice(symbol=symbol, trading_date=rows[0].trading_date, open=10.0, high=10.0, low=10.0, close=10.0, volume=volume), *rows[1:]]
        return fetch
    refused = backfill(["AMD"], apply=True, fetcher=with_volume(-1), now=NOW)["AMD"]
    assert refused["status"] == "failed" and refused["reason"] == "provider row volume must be a non-negative integer"
    assert backfill(["AMD"], apply=True, fetcher=with_volume(0), now=NOW)["AMD"]["status"] == "filled"
    with SessionLocal() as db:
        assert db.query(MarketPriceRevision).filter_by(symbol="AMD", trading_date=BENCH_FIRST).one().volume == 0


def test_the_initialise_button_seeds_as_far_back_as_the_benchmark(seeded, client, monkeypatch):
    import app.main as main
    asked = []
    monkeypatch.setattr(main, "fetch_daily_prices", _provider(asked))
    monkeypatch.setattr(main, "latest_completed_xnys_session", lambda _now: date(2026, 12, 4))
    body = client.post("/market-data/INTC/initialize").json()
    assert asked == [("INTC", BENCH_FIRST, date(2026, 12, 4))] and body["from"] == "2026-06-01"
