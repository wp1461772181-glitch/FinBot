"""C1: the Today page's last stored close and next report date per company (``app.today_market``; real PostgreSQL, no fetch)."""
from datetime import UTC, date, datetime, timedelta

import pytest

from app import today_market
from app.database import Base, SessionLocal, engine
from app.earnings_calendar import EarningsCalendar
from app.models import MarketPrice

SYMBOLS = ["TMKA", "TMKB", "TMKC", "TMKD", "TMKE"]
NOW = datetime(2026, 12, 26, 9, 57, tzinfo=UTC)          # Saturday 04:57 US Eastern, the 26th
FETCHED = datetime(2026, 12, 24, 22, 0, tzinfo=UTC)


def _clean(db):
    db.query(MarketPrice).filter(MarketPrice.symbol.in_(SYMBOLS)).delete(synchronize_session=False)
    db.query(EarningsCalendar).filter(EarningsCalendar.symbol.in_(SYMBOLS)).delete(synchronize_session=False)
    db.commit()


@pytest.fixture(autouse=True)
def world(disposable_database):
    Base.metadata.create_all(engine, tables=[MarketPrice.__table__, EarningsCalendar.__table__])
    with SessionLocal() as db:
        _clean(db)
    yield
    with SessionLocal() as db:
        _clean(db)


def _price(symbol, day, close, fetched=FETCHED, source="s1"):
    return MarketPrice(symbol=symbol, trading_date=day, open=1, high=1, low=1, close=close, volume=1, source=source, fetched_at=fetched)


def _report(symbol, day, quarter=4, eps_actual=None):
    return EarningsCalendar(symbol=symbol, report_date=day, fiscal_year=2026, fiscal_quarter=quarter, eps_actual=eps_actual,
                            source="test", fetched_at=FETCHED)


def _run(companies, now=NOW):
    with SessionLocal() as db:
        today_market.enrich(db, companies, now)


def test_latest_close_with_its_trading_day_and_next_report_date():
    with SessionLocal() as db:
        db.add_all([_price("TMKA", date(2026, 12, 23), 100.5), _price("TMKA", date(2026, 12, 24), 101.25),
                    _report("TMKA", date(2026, 10, 29), quarter=3, eps_actual=0.5), _report("TMKA", date(2027, 1, 28)),
                    _report("TMKA", date(2027, 4, 29), quarter=1)])
        db.commit()
    company = {"symbol": "TMKA", "name": "A"}
    _run([company])
    assert company == {"symbol": "TMKA", "name": "A", "close": 101.25, "price_date": "2026-12-24", "earnings_date": "2027-01-28"}


def test_duplicate_trading_day_takes_the_newest_fetch():
    day = date(2026, 12, 24)
    with SessionLocal() as db:
        db.add_all([_price("TMKA", day, 99.0, fetched=FETCHED, source="s1"),
                    _price("TMKA", day, 102.0, fetched=FETCHED + timedelta(hours=3), source="s2"),
                    _price("TMKA", day, 98.0, fetched=FETCHED - timedelta(hours=3), source="s3")])
        db.commit()
    company = {"symbol": "tmka"}
    _run([company])
    assert (company["close"], company["price_date"]) == (102.0, "2026-12-24")


def test_future_and_nonpositive_rows_are_ignored_and_older_good_data_is_kept():
    with SessionLocal() as db:
        db.add_all([_price("TMKA", date(2026, 12, 29), 150.0),                   # after today (US Eastern)
                    _price("TMKA", date(2026, 12, 24), 0.0), _price("TMKA", date(2026, 12, 23), -3.0),
                    _price("TMKA", date(2026, 12, 22), float("nan")), _price("TMKA", date(2026, 12, 21), 97.0),
                    _price("TMKB", date(2026, 12, 29), 150.0), _price("TMKC", date(2026, 12, 24), 0.0)])
        db.commit()
    a, b, c = {"symbol": "TMKA"}, {"symbol": "TMKB"}, {"symbol": "TMKC"}
    _run([a, b, c])
    assert (a["close"], a["price_date"]) == (97.0, "2026-12-21")
    assert b == {"symbol": "TMKB"} and c == {"symbol": "TMKC"}


def test_today_is_the_us_eastern_date_not_the_utc_date():
    with SessionLocal() as db:
        db.add_all([_price("TMKA", date(2026, 12, 25), 10.0), _price("TMKA", date(2026, 12, 26), 11.0)])
        db.commit()
    company = {"symbol": "TMKA"}
    _run([company], now=datetime(2026, 12, 26, 3, 0, tzinfo=UTC))          # still the 25th in New York
    assert (company["close"], company["price_date"]) == (10.0, "2026-12-25")


def test_report_today_counts_until_its_actuals_are_out_and_a_past_report_does_not():
    with SessionLocal() as db:
        db.add_all([_report("TMKA", date(2026, 12, 26)), _report("TMKB", date(2026, 12, 26), eps_actual=1.0),
                    _report("TMKC", date(2026, 12, 25))])
        db.commit()
    a, b, c = {"symbol": "TMKA"}, {"symbol": "TMKB"}, {"symbol": "TMKC"}
    _run([a, b, c])
    assert a == {"symbol": "TMKA", "earnings_date": "2026-12-26"}
    assert b == {"symbol": "TMKB"} and c == {"symbol": "TMKC"}


def test_only_the_named_companies_are_touched_and_nothing_is_invented():
    with SessionLocal() as db:
        db.add_all([_price("TMKA", date(2026, 12, 24), 10.0), _price("TMKD", date(2026, 12, 24), 20.0),
                    _report("TMKD", date(2027, 1, 5))])
        db.commit()
    a, nameless, unknown, odd = {"symbol": "TMKA"}, {"name": "x"}, {"symbol": "TMKE"}, {"symbol": 7}
    _run([a, nameless, unknown, odd, "not a dict"])
    assert a == {"symbol": "TMKA", "close": 10.0, "price_date": "2026-12-24"}
    assert nameless == {"name": "x"} and unknown == {"symbol": "TMKE"} and odd == {"symbol": 7}


def test_empty_input_is_a_no_op_and_a_naive_now_is_read_as_utc():
    _run([])
    with SessionLocal() as db:
        db.add(_price("TMKA", date(2026, 12, 24), 10.0))
        db.commit()
    company = {"symbol": "TMKA"}
    _run([company], now=NOW.replace(tzinfo=None))
    assert company["close"] == 10.0


def test_at_most_120_distinct_symbols_are_looked_up(monkeypatch):
    seen = []
    monkeypatch.setattr(today_market.earnings_calendar, "upcoming", lambda symbols, today, session=None: seen.append(list(symbols)) or {})
    companies = [{"symbol": f"Z{i:03d}"} for i in range(130)] + [{"symbol": "z000"}]
    _run(companies)
    assert len(seen[0]) == 120 and seen[0][0] == "Z000" and len(set(seen[0])) == 120
