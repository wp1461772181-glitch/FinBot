"""「这段时间」 (docs/finbot-humanlike-plan-2026-11-28, D2): when he comes back after a while, what moved among his holdings and his research
queue and the filings that came in for them."""
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app import latest_known
from app.agent_chat_models import AgentResearchQueue, PortfolioTransaction
from app.database import Base, SessionLocal, engine
from app.kernel import away
from app.models import MarketPrice, MarketPriceRevision, SecFilingInventory

OWNER = "a" * 64
# He last wrote on Monday 11-23 at 10:00 New York time: the close known then is Friday 11-20's.  Now is Thursday 11-26 evening.
SINCE = datetime(2026, 11, 23, 15, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 27, 1, 0, tzinfo=UTC)


@pytest.fixture
def world(disposable_database, monkeypatch):
    tables = [AgentResearchQueue.__table__, PortfolioTransaction.__table__, MarketPrice.__table__, MarketPriceRevision.__table__,
              SecFilingInventory.__table__]
    Base.metadata.create_all(engine, tables=tables)
    monkeypatch.setattr(latest_known, "_sentinel_prices", lambda symbols, now: {})

    def wipe():
        with SessionLocal() as db:
            for model in (AgentResearchQueue, PortfolioTransaction, MarketPriceRevision, MarketPrice, SecFilingInventory):     # revisions point at bars
                db.query(model).delete()
            db.commit()
    wipe()
    with SessionLocal() as db:
        db.add(PortfolioTransaction(owner_hash=OWNER, symbol="NVDA", kind="opening", quantity=Decimal(10), price=Decimal(100),
                                    occurred_on=date(2026, 11, 1), created_at=SINCE - timedelta(days=20)))
        db.add(PortfolioTransaction(owner_hash=OWNER, symbol="AAPL", kind="opening", quantity=Decimal(5), price=Decimal(200),
                                    occurred_on=date(2026, 11, 1), created_at=SINCE - timedelta(days=20)))
        db.add(AgentResearchQueue(owner_hash=OWNER, symbols=["ARDT", "NVDA"]))
        for symbol, before, after in (("NVDA", 100.0, 106.5), ("AAPL", 200.0, 201.0), ("ARDT", 20.0, 17.0)):
            for day, close in ((date(2026, 11, 20), before), (date(2026, 11, 26), after)):
                db.add(MarketPrice(symbol=symbol, trading_date=day, open=close, high=close, low=close, close=close, volume=1, source="t",
                                   fetched_at=datetime.combine(day, datetime.min.time(), UTC) + timedelta(hours=22)))
        db.commit()
    yield
    wipe()


def _filing(symbol, form, observed):
    with SessionLocal() as db:
        db.add(SecFilingInventory(symbol=symbol, cik="0000000001", accession_number=f"0000000001-26-{uuid.uuid4().int % 10**6:06d}", form=form,
                                  filed_at=observed.date(), accepted_at=None, primary_document="a.htm", source_url="https://www.sec.gov/x",
                                  source="sec-edgar", review_status="pending_review", content_status="fetched", observed_at=observed,
                                  related_attachment_status="not_applicable"))
        db.commit()


def test_what_moved_among_his_holdings_and_queue_since_he_last_wrote(world):
    _filing("NVDA", "8-K", SINCE + timedelta(days=1))
    _filing("AAPL", "10-Q", SINCE - timedelta(days=2))          # came in before he last wrote: not new
    with SessionLocal() as db:
        db.add(PortfolioTransaction(owner_hash=OWNER, symbol="NVDA", kind="buy", quantity=Decimal(1), price=Decimal(105),
                                    occurred_on=date(2026, 11, 25), created_at=SINCE + timedelta(days=2)))
        db.commit()
    lines = away.lines(OWNER, SINCE, NOW)
    assert lines[0].startswith("这段时间他的东西有这些变化")
    assert "- 持仓里动得多的：NVDA 涨 6.5%（100.00 → 106.50 美元）" in lines          # AAPL moved 0.5%: not listed
    assert "- 研究队列里动得多的：ARDT 跌 15.0%（20.00 → 17.00 美元）" in lines        # NVDA is a holding, not listed twice
    assert "- 新到的公告：NVDA 8-K（11-24）" in lines
    assert not any("记了" in line for line in lines)            # his own trades are not told back to him
    assert not any("AAPL" in line for line in lines)


def test_nothing_moved_says_nothing(world):
    assert away.lines(OWNER, NOW - timedelta(hours=1), NOW) == []


def test_the_intraday_price_wins_when_the_sentinel_has_one(world, monkeypatch):
    monkeypatch.setattr(latest_known, "_sentinel_prices", lambda symbols, now: {"AAPL": (190.0, now)})
    assert "- 持仓里动得多的：NVDA 涨 6.5%（100.00 → 106.50 美元）；AAPL 跌 5.0%（200.00 → 190.00 美元）" in away.lines(OWNER, SINCE, NOW)


def test_the_close_known_when_he_wrote():
    assert away._closed_by(datetime(2026, 11, 23, 15, 0, tzinfo=UTC)) == date(2026, 11, 20)      # Monday morning: Friday's close
    assert away._closed_by(datetime(2026, 11, 23, 22, 0, tzinfo=UTC)) == date(2026, 11, 23)      # Monday after the close
    assert away._closed_by(datetime(2026, 11, 22, 15, 0, tzinfo=UTC)) == date(2026, 11, 20)      # Sunday


def test_a_broken_part_leaves_the_rest(world, monkeypatch):
    monkeypatch.setattr(away, "_moves", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("prices")))
    _filing("NVDA", "8-K", SINCE + timedelta(days=1))
    assert away.lines(OWNER, SINCE, NOW)[1:] == ["- 新到的公告：NVDA 8-K（11-24）"]
