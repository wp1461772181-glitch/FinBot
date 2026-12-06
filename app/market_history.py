"""How far back a stock's saved daily prices go, and filling the gap for stocks that were seeded short.

A stock's history starts where the benchmark's does: the chart pairs every
candle with the benchmark close, and the stocks the box started with all go
back to the same first session.  A stock added later used to get one year.

    python -m app.market_history            # plan: who is short, and by how much (reads only)
    python -m app.market_history --apply    # fetch and store the missing earlier sessions
    python -m app.market_history AMD INTC   # only these symbols
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, date, datetime, timedelta
from typing import Callable

from sqlalchemy import func, select

FALLBACK_SEED_DAYS = 370


def _first_saved(db, symbol: str, source: str) -> date | None:
    from .models import MarketPrice, MarketPriceRevision

    firsts = [
        db.scalar(select(func.min(model.trading_date)).where(model.symbol == symbol, model.source == source))
        for model in (MarketPriceRevision, MarketPrice)
    ]
    return min((day for day in firsts if day is not None), default=None)


def history_start(db, end: date) -> date:
    """The first session a stock's history should reach: the benchmark's first saved one, or a year before ``end`` on an empty install."""
    from .features import BENCHMARK_SYMBOL
    from .market_data import YAHOO_SOURCE

    first = _first_saved(db, BENCHMARK_SYMBOL, YAHOO_SOURCE)
    return first if first is not None and first < end else end - timedelta(days=FALLBACK_SEED_DAYS)


def backfill(symbols: list[str] | None = None, *, apply: bool = False, fetcher: Callable | None = None, now: datetime | None = None) -> dict[str, dict[str, object]]:
    """For each stock whose saved history starts after the benchmark's, fetch the sessions before its first saved one.

    Without ``apply`` nothing is fetched or written.  Safe to run again: a stock that already reaches back, or one the provider has
    nothing earlier for, changes nothing.  One stock's provider failure is reported and does not stop the others.
    """
    from .active_symbols import active_symbols
    from .database import SessionLocal
    from .features import BENCHMARK_SYMBOL
    from .market_data import YAHOO_SOURCE, fetch_daily_prices, normalize_market_symbol
    from .market_data_ingestion import ingest_market_data

    instant = (now or datetime.now(UTC)).astimezone(UTC)
    with SessionLocal() as db:
        wanted = [normalize_market_symbol(symbol) for symbol in symbols] if symbols else [s for s in active_symbols(db) if s != BENCHMARK_SYMBOL]
        target = history_start(db, instant.date())
        firsts = {symbol: _first_saved(db, symbol, YAHOO_SOURCE) for symbol in wanted}
    results: dict[str, dict[str, object]] = {}
    for symbol in wanted:
        first = firsts[symbol]
        if first is None:
            results[symbol] = {"status": "no_prices_yet"}   # the first seed is the refresh job's and the initialise button's
            continue
        if first <= target:
            results[symbol] = {"status": "complete", "first": first.isoformat()}
            continue
        entry: dict[str, object] = {"status": "short", "first": first.isoformat(), "from": target.isoformat(), "through": (first - timedelta(days=1)).isoformat()}
        if apply:
            try:
                summary = ingest_market_data([symbol], target, first - timedelta(days=1), instant, fetcher=fetcher or fetch_daily_prices)
                entry.update(status="filled" if summary.inserted_count else "nothing_earlier", inserted_count=summary.inserted_count)
                with SessionLocal() as db:
                    entry["first"] = _first_saved(db, symbol, YAHOO_SOURCE).isoformat()
            except Exception as exc:   # one stock's failure is its own line in the report
                # A ValueError's text is this system's own (which check refused the rows); a provider error's may quote the response.
                entry.update(status="failed", error=type(exc).__name__, **({"reason": str(exc)[:200]} if isinstance(exc, ValueError) else {}))
        results[symbol] = entry
    return results


def main(argv: list[str] | None = None) -> int:
    from pathlib import Path

    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("symbols", nargs="*")
    parser.add_argument("--apply", action="store_true", help="fetch and store; without it only the plan is printed")
    args = parser.parse_args(argv)
    results = backfill(args.symbols or None, apply=args.apply)
    print(json.dumps(results, ensure_ascii=False, indent=1))
    return 1 if any(entry["status"] == "failed" for entry in results.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
