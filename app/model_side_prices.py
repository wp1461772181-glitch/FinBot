"""Prices of the models the app calls outside any catalog entry (11-29, humanlike plan section 8 item 5): the connection test before an
entry is saved, and the knowledge index's embedding.  He gives them on 「设置 → 模型」 (``agent_bots_api``), with the other prices; the
ledger (``model_usage``) reads them when a row is written, so a price counts from when it is saved and earlier rows keep what they were.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select

from .agent_chat_models import ModelCall, ModelSidePrice
from .database import SessionLocal

SIDE_DAYS = 90
PRICE_MAX = 10_000.0


class SidePriceError(ValueError):
    pass


def as_entries(db, models) -> dict:
    """model -> its price as a catalog-like entry (price_input, price_output), for the models given."""
    if not models:
        return {}
    rows = db.scalars(select(ModelSidePrice).where(ModelSidePrice.model.in_(sorted(models))))
    return {r.model: {"price_input": r.price_input, "price_output": r.price_output} for r in rows}


def listing(owner: str, now: datetime | None = None) -> list[dict]:
    """The models called outside any catalog entry in the last ``SIDE_DAYS`` days (his calls, or calls tagged with no owner), what they
    were for, how often, and the price he gave each (USD per million tokens; None: not given)."""
    since = (now or datetime.now(UTC)) - timedelta(days=SIDE_DAYS)
    L = ModelCall
    with SessionLocal() as db:
        rows = db.execute(select(L.model, L.purpose, func.count()).where(L.catalog_name.is_(None), L.model != "", L.created_at >= since,
                                                                         or_(L.owner_hash == owner, L.owner_hash.is_(None)))
                          .group_by(L.model, L.purpose)).all()
        prices = as_entries(db, {r[0] for r in rows})
    items: dict[str, dict] = {}
    for model, purpose, calls in rows:
        item = items.setdefault(model, {"model": model, "purposes": [], "calls": 0, "price_input": None, "price_output": None})
        item["purposes"].append(purpose)
        item["calls"] += int(calls)
        item.update(prices.get(model, {}))
    for item in items.values():
        item["purposes"].sort()
    return sorted(items.values(), key=lambda i: (-i["calls"], i["model"]))


def _value(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (0 <= float(value) <= PRICE_MAX):
        raise SidePriceError("invalid_price")
    return float(value)


def save(model: str, price_input, price_output) -> dict:
    """Set (or, both None, clear) one model's price.  Raises SidePriceError("invalid_price") for a price outside 0..``PRICE_MAX``, or only
    one of the two given."""
    from . import model_usage
    model = str(model or "").strip()
    if not model or len(model) > 160:
        raise SidePriceError("invalid_price")
    price_input, price_output = _value(price_input), _value(price_output)
    if (price_input is None) != (price_output is None):
        raise SidePriceError("invalid_price")
    with SessionLocal() as db:
        row = db.get(ModelSidePrice, model)
        if price_input is None:
            if row is not None:
                db.delete(row)
        elif row is None:
            db.add(ModelSidePrice(model=model, price_input=price_input, price_output=price_output))
        else:
            row.price_input, row.price_output, row.updated_at = price_input, price_output, datetime.now(UTC)
        db.commit()
    model_usage.forget_prices()
    return {"model": model, "price_input": price_input, "price_output": price_output}
