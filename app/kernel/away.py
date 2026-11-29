"""「这段时间」 (docs/finbot-humanlike-plan-2026-11-28, D2): what changed for his things while he was away.

When he comes back to a conversation after ``loop.GAP_HOURS`` or more, the scene says how long it has been; this adds what moved meanwhile
among his holdings and his research queue (a price move of at least ``MOVE_PCT``), the filings that came in for them, and the trades he
recorded.  Everything here is the system's own data (prices, form codes, his ledger): no headline or page text, so it is not outside text.
Each part that cannot be read is left out; none may stop a turn.
"""
from __future__ import annotations

import logging
from datetime import UTC, date, datetime, time as clock, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

log = logging.getLogger(__name__)

NY = ZoneInfo("America/New_York")
MOVE_PCT = 3.0          # a move smaller than this is not worth his attention after a break
MAX_MOVES = 5
MAX_FILINGS = 5
CLOSE = clock(16, 0)


def _symbols(db, owner_hash: str) -> tuple[list[str], list[str]]:
    """(his holdings, the rest of his research queue), each sorted."""
    from .. import portfolio
    from ..agent_chat_models import AgentResearchQueue
    held: set[str] = set()
    try:
        txns = [portfolio._row_to_txn(r) for r in portfolio.load_transactions(db, owner_hash)]
        held = {s for s, p in portfolio.replay(txns).positions.items() if p.shares > 0 and s}
    except Exception:  # noqa: BLE001 - a ledger that cannot be replayed leaves the holdings out
        log.info("away: holdings unreadable", exc_info=True)
    row = db.get(AgentResearchQueue, owner_hash)
    queue = {str(s).strip().upper() for s in ((row.symbols if row else None) or []) if isinstance(s, str) and s.strip()}
    return sorted(held), sorted(queue - held)


def _closed_by(at: datetime) -> date:
    """The last trading date whose close was known at ``at`` (weekends skipped; holidays fall back to the bar before by the query)."""
    local = at.astimezone(NY)
    day = local.date() if local.time() >= CLOSE else local.date() - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _moves(db, symbols: list[str], since: datetime, now: datetime) -> dict[str, tuple[float, float, float]]:
    """symbol -> (price then, price now, percent): then is the last close known when he last wrote, now the sentinel's intraday price
    (30 minutes at most) or else the newest close.  Moves under ``MOVE_PCT`` are left out."""
    from .. import latest_known
    from ..models import MarketPrice
    if not symbols:
        return {}
    intraday = latest_known._sentinel_prices(symbols, now)
    base_day = _closed_by(since)
    found = {}
    for symbol in symbols:
        then = db.scalar(select(MarketPrice.close).where(MarketPrice.symbol == symbol, MarketPrice.trading_date <= base_day)
                         .order_by(MarketPrice.trading_date.desc(), MarketPrice.fetched_at.desc()).limit(1))
        if symbol in intraday:
            latest = intraday[symbol][0]
        else:
            latest = db.scalar(select(MarketPrice.close).where(MarketPrice.symbol == symbol, MarketPrice.trading_date > base_day)
                               .order_by(MarketPrice.trading_date.desc(), MarketPrice.fetched_at.desc()).limit(1))
        if not then or not latest:
            continue
        pct = (float(latest) - float(then)) / float(then) * 100
        if abs(pct) >= MOVE_PCT:
            found[symbol] = (float(then), float(latest), pct)
    return found


def _move_text(symbol: str, move: tuple[float, float, float]) -> str:
    then, latest, pct = move
    return f"{symbol} {'涨' if pct > 0 else '跌'} {abs(pct):.1f}%（{then:,.2f} → {latest:,.2f} 美元）"


def _filings(db, symbols: list[str], since: datetime) -> list[str]:
    from ..models import SecFilingInventory
    if not symbols:
        return []
    rows = db.execute(select(SecFilingInventory.symbol, SecFilingInventory.form, SecFilingInventory.filed_at)
                      .where(SecFilingInventory.symbol.in_(symbols), SecFilingInventory.observed_at > since,
                             SecFilingInventory.review_status != "rejected")
                      .order_by(SecFilingInventory.observed_at.desc()).limit(MAX_FILINGS)).all()
    return [f"{symbol} {form}（{filed:%m-%d}）" for symbol, form, filed in rows]


def _trades(db, owner_hash: str, since: datetime) -> tuple[list[str], int]:
    from ..agent_chat_models import PortfolioTransaction
    rows = db.execute(select(PortfolioTransaction.symbol, PortfolioTransaction.kind)
                      .where(PortfolioTransaction.owner_hash == owner_hash, PortfolioTransaction.created_at > since)).all()
    return sorted({s for s, _ in rows if s}), len(rows)


def lines(owner_hash: str, since: datetime, now: datetime | None = None) -> list[str]:
    """The 「这段时间」 lines (empty when nothing moved).  Synchronous: the caller runs it in a thread."""
    from ..database import SessionLocal
    now = now or datetime.now(UTC)
    since = since if since.tzinfo else since.replace(tzinfo=UTC)
    out: list[str] = []
    with SessionLocal() as db:
        try:
            held, queue = _symbols(db, owner_hash)
        except Exception:  # noqa: BLE001
            log.info("away: symbols unreadable", exc_info=True)
            return []
        try:
            moves = _moves(db, held + queue, since, now)
            for label, group in (("持仓", held), ("研究队列", queue)):
                shown = sorted((s for s in group if s in moves), key=lambda s: -abs(moves[s][2]))[:MAX_MOVES]
                if shown:
                    out.append(f"- {label}里动得多的：" + "；".join(_move_text(s, moves[s]) for s in shown))
        except Exception:  # noqa: BLE001
            log.info("away: prices unreadable", exc_info=True)
            db.rollback()
        try:
            filings = _filings(db, held + queue, since)
            if filings:
                out.append("- 新到的公告：" + "、".join(filings))
        except Exception:  # noqa: BLE001
            log.info("away: filings unreadable", exc_info=True)
            db.rollback()
        try:
            symbols, count = _trades(db, owner_hash, since)
            if count:
                out.append(f"- 他记了 {count} 笔账" + (f"（{'、'.join(symbols)}）" if symbols else ""))
        except Exception:  # noqa: BLE001
            log.info("away: ledger unreadable", exc_info=True)
    if out:
        out.insert(0, f"这段时间他的东西有这些变化（涨跌从他上次说话时已知的收盘价算起，只列 {MOVE_PCT:g}% 以上的）：")
    return out
