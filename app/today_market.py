"""Today page: the last stored close and the next expected report date for each company, from local storage only (no fetch).

``enrich`` adds ``close`` / ``price_date`` / ``earnings_date`` to a company dict only when the data exists."""
from __future__ import annotations

import math
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app import earnings_calendar
from app.models import MarketPrice

NEW_YORK = ZoneInfo("America/New_York")
MAX_SYMBOLS = 120
MAX_CLOSE = 1e12        # also keeps NaN / infinity out: PostgreSQL sorts NaN above every number


def _symbol(company: dict) -> str | None:
    value = company.get("symbol")
    return value.strip().upper() if isinstance(value, str) and value.strip() else None


def enrich(db, companies: list[dict], now: datetime) -> None:
    """Mutates each company dict that has a ``symbol``: ``close`` and ``price_date`` (the newest stored trading day not after today in US
    Eastern, newest fetch winning a duplicate day, close above zero) and ``earnings_date`` (the next report not yet out, YYYY-MM-DD)."""
    named = [(company, _symbol(company)) for company in companies or [] if isinstance(company, dict)]
    symbols = list(dict.fromkeys(symbol for _, symbol in named if symbol))[:MAX_SYMBOLS]
    if not symbols:
        return
    today = (now if now.tzinfo else now.replace(tzinfo=UTC)).astimezone(NEW_YORK).date()
    prices = {}
    rows = db.execute(
        select(MarketPrice.symbol, MarketPrice.trading_date, MarketPrice.close)
        .where(MarketPrice.symbol.in_(symbols), MarketPrice.trading_date <= today, MarketPrice.close > 0, MarketPrice.close < MAX_CLOSE)
        .distinct(MarketPrice.symbol)
        .order_by(MarketPrice.symbol, MarketPrice.trading_date.desc(), MarketPrice.fetched_at.desc())).all()
    for symbol, trading_date, close in rows:
        if close is not None and math.isfinite(close) and close > 0:
            prices[symbol] = (float(close), trading_date.isoformat())
    reports = earnings_calendar.upcoming(symbols, today, session=db)
    for company, symbol in named:
        if symbol in prices:
            company["close"], company["price_date"] = prices[symbol]
        if symbol in reports and reports[symbol].get("report_date"):
            company["earnings_date"] = reports[symbol]["report_date"]
