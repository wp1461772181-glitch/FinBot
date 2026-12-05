"""The owner's own view of each company (「你的看法」): what he said he thinks of it, in his words, with a history.

A view is one line the model renders (``text``) next to the owner's own words (``quote``), found in a message of the turn that recorded it.
It is not evidence and it authorizes nothing: it only lets the next turn know what the owner already thinks.  One version is active per
(owner, symbol); recording a new one marks the old ``superseded`` (with its end date), ``drop`` marks the active one ``dropped``.  Nothing
is deleted here; only the owner, on the web page, removes one version (``delete_version``, which takes the version's reviews and assumptions with it).
Every change takes ``by`` (a ``memory_events.Actor``; None is unknown) and is recorded in ``memory_events`` before its commit (5d-2).
"""
from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, select, text as sql

from . import memory_events
from .agent_chat_models import OwnerView, ViewAssumption, ViewAssumptionCheck, ViewReview
from .company_directory import ALIASES
from .database import SessionLocal
from .symbols import normalize_market_symbol

log = logging.getLogger(__name__)

TEXT_MAX_CHARS = 200
QUOTE_MAX_CHARS = 400
QUOTE_MIN_CHARS = 4          # after whitespace folding: a view's own rule (remember keeps profile.QUOTE_MIN_CHARS); a trivial quote could anchor any text
ACTIVE, SUPERSEDED, DROPPED, ARCHIVED = "active", "superseded", "dropped", "archived"
STATUS_LABELS = {SUPERSEDED: "已更新", DROPPED: "已撤回", ARCHIVED: "已归档"}
ARCHIVE_REASON_MAX = 80
RESTORE_BLOCKED = "这家公司已有一条当前看法，先撤回它再恢复"
NOT_RECOGNIZED = "没认出是哪家公司；用代码再说一次"


class ViewError(ValueError):
    """A short code the caller may show; never the rejected text."""


def resolve_symbol(value) -> str | None:
    """The ticker a company name or ticker names: the 2a name table first (「英伟达」, nvidia), else the ticker itself; None when it is neither."""
    word = " ".join(str(value or "").split()).casefold()
    if not word:
        return None
    if word in ALIASES:
        return ALIASES[word]
    try:
        return normalize_market_symbol(word)
    except ValueError:
        return None


def display_name(symbol: str) -> str:
    """The Chinese name the owner uses for a company, else its ticker."""
    from .company_directory import COMPANIES
    return next((n for n in COMPANIES.get(symbol, ()) if not n.isascii()), symbol)


def _plain(value: str) -> str:
    return " ".join(str(value or "").split()).casefold()


def _uuid(value) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def serialize(row: OwnerView) -> dict:
    return {"id": str(row.id), "symbol": row.symbol, "text": row.text, "quote": row.quote, "status": row.status,
            "status_label": STATUS_LABELS.get(row.status, ""), "source_message_id": str(row.source_message_id) if row.source_message_id else None,
            "conversation_id": str(row.conversation_id) if row.conversation_id else None, "turn_id": str(row.turn_id) if row.turn_id else None,
            "created_at": row.created_at.isoformat() if row.created_at else None, "ended_at": row.ended_at.isoformat() if row.ended_at else None,
            "archived_reason": row.archived_reason}


def ensure_archive_column() -> None:
    """Add the archive reason (stage 4c) to a table made before it.  A fresh database gets it from the model."""
    from .database import engine
    with engine.begin() as connection:
        connection.execute(sql("ALTER TABLE owner_views ADD COLUMN IF NOT EXISTS archived_reason VARCHAR(80)"))


def _lock(db, owner_hash: str, symbol: str) -> None:
    # One writer per (owner, company): two turns finishing together cannot both leave an active version.
    db.execute(sql("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"views:{owner_hash}:{symbol}"})


def _active(db, owner_hash: str, symbol: str) -> OwnerView | None:
    return db.scalar(select(OwnerView).where(OwnerView.owner_hash == owner_hash, OwnerView.symbol == symbol, OwnerView.status == ACTIVE))


def _event(db, row: OwnerView, action: str, by, *, words: bool = True, **fields) -> None:
    """Record one change of ``row`` in the caller's session (``memory_events.log``); ``words`` False once its words are gone."""
    memory_events.log(db, row.owner_hash, target="view", item_id=row.id, action=action, by=by, text=row.text if words else None,
                      symbol=row.symbol, **fields)


def record(owner_hash: str, symbol: str, text: str, quote: str, source_message_id=None, conversation_id=None, turn_id=None,
           *, at: datetime | None = None, by: memory_events.Actor | None = None) -> dict:
    """Make ``text`` the active view of ``symbol``; the one it replaces is kept, marked superseded at the same moment.

    Returns ``{status: recorded|unchanged, view, replaced}`` (``replaced`` is the earlier version, or None).  The quote is the caller's to
    check against the owner's message; here only its shape is."""
    symbol = resolve_symbol(symbol)
    text, quote = " ".join(str(text or "").split()), " ".join(str(quote or "").split())
    if not symbol:
        raise ViewError("company_not_recognized")
    if not text or len(text) > TEXT_MAX_CHARS:
        raise ViewError("invalid_view_text")
    if len("".join(quote.split())) < QUOTE_MIN_CHARS:
        raise ViewError("view_quote_too_short")
    if len(quote) > QUOTE_MAX_CHARS:
        raise ViewError("invalid_view_quote")
    now = at or datetime.now(UTC)
    with SessionLocal() as db:
        _lock(db, owner_hash, symbol)
        old = _active(db, owner_hash, symbol)
        if old and _plain(old.text) == _plain(text):
            return {"status": "unchanged", "view": serialize(old), "replaced": None}
        replaced = None
        if old:
            old.status, old.ended_at = SUPERSEDED, now
            db.flush()          # the old version leaves the active slot before the new one takes it
            replaced = serialize(old)
        row = OwnerView(owner_hash=owner_hash, symbol=symbol, text=text, quote=quote, source_message_id=_uuid(source_message_id),
                        conversation_id=_uuid(conversation_id), turn_id=_uuid(turn_id), status=ACTIVE, created_at=now)
        db.add(row)
        db.flush()
        _event(db, row, "recorded", by, at=now, basis={"quote": memory_events.quote_basis(quote, text), "message_id": row.source_message_id,
                                                      "conversation_id": row.conversation_id, "turn_id": row.turn_id})
        if old:
            _event(db, old, "superseded", by, at=now, basis={"by_item": row.id})
        db.commit()
        return {"status": "recorded", "view": serialize(row), "replaced": replaced}


def drop(owner_hash: str, symbol: str, *, at: datetime | None = None, by: memory_events.Actor | None = None) -> dict | None:
    """Withdraw the active view of ``symbol`` (it stays in the history as dropped); None when there is none."""
    symbol = resolve_symbol(symbol)
    if not symbol:
        return None
    with SessionLocal() as db:
        _lock(db, owner_hash, symbol)
        row = _active(db, owner_hash, symbol)
        if row is None:
            return None
        row.status, row.ended_at = DROPPED, at or datetime.now(UTC)
        _event(db, row, "dropped", by, at=row.ended_at)
        db.commit()
        return serialize(row)


def current(owner_hash: str, symbols) -> dict[str, dict]:
    """The active view of each of ``symbols`` that has one, by symbol."""
    wanted = [s for s in dict.fromkeys(symbols or ()) if s]
    if not owner_hash or not wanted:
        return {}
    with SessionLocal() as db:
        rows = db.scalars(select(OwnerView).where(OwnerView.owner_hash == owner_hash, OwnerView.status == ACTIVE, OwnerView.symbol.in_(wanted)))
        return {row.symbol: serialize(row) for row in rows}


def all_current(owner_hash: str) -> list[dict]:
    """Every active view the owner has, newest first (the memory page)."""
    with SessionLocal() as db:
        rows = db.scalars(select(OwnerView).where(OwnerView.owner_hash == owner_hash, OwnerView.status == ACTIVE).order_by(OwnerView.created_at.desc()))
        return [serialize(row) for row in rows]


def history(owner_hash: str, symbol: str) -> list[dict]:
    """Every version of the owner's view of one company, newest first (the active one, if any, leads).  Each carries ``review``: the latest
    look back at it (stage 4d, ``view_review.serialize``), or None."""
    symbol = resolve_symbol(symbol)
    if not symbol:
        return []
    with SessionLocal() as db:
        rows = db.scalars(select(OwnerView).where(OwnerView.owner_hash == owner_hash, OwnerView.symbol == symbol)
                          .order_by(OwnerView.created_at.desc(), OwnerView.ended_at.is_(None).desc()))
        versions = [serialize(row) for row in rows]
    reviews = _reviews_of(owner_hash, [v["id"] for v in versions])
    return [{**v, "review": reviews.get(v["id"])} for v in versions]


def _reviews_of(owner_hash: str, ids) -> dict:
    """The latest look back of each version id (string -> serialized); a failed read of it (an addition) leaves the versions as they were."""
    if not ids:
        return {}
    try:
        from . import view_review
        with SessionLocal() as db:
            return view_review.latest_by_view(db, owner_hash, [uuid.UUID(i) for i in ids])
    except Exception as exc:  # noqa: BLE001
        log.warning("reading the reviews of a view history failed: %s", type(exc).__name__)
        return {}


def all_versions(owner_hash: str) -> list[dict]:
    """Every version of every company's view, grouped as ``{symbol, name, current, versions}`` (the memory page and the export).  Companies with
    a current view come first, the one most recently said first; the others follow by their newest version.  Versions are newest first, each as
    ``history`` gives it (with ``review``); ``current`` is the active one (the same dict) or None."""
    with SessionLocal() as db:
        rows = db.scalars(select(OwnerView).where(OwnerView.owner_hash == owner_hash)
                          .order_by(OwnerView.created_at.desc(), OwnerView.ended_at.is_(None).desc()))
        versions = [serialize(row) for row in rows]
    reviews = _reviews_of(owner_hash, [v["id"] for v in versions])
    grouped: dict[str, list[dict]] = {}
    for version in versions:
        grouped.setdefault(version["symbol"], []).append({**version, "review": reviews.get(version["id"])})
    groups = []
    for symbol, items in grouped.items():
        groups.append({"symbol": symbol, "name": display_name(symbol), "current": next((v for v in items if v["status"] == ACTIVE), None), "versions": items})
    groups.sort(key=lambda g: (g["current"] or g["versions"][0])["created_at"] or "", reverse=True)       # newest current (else newest version) first
    groups.sort(key=lambda g: g["current"] is None)                                                     # stable: the ones with a current view lead
    return groups


def delete_version(owner_hash: str, view_id: str, by: memory_events.Actor | None = None) -> bool:
    """The owner removes one version on the web page.  Another owner's id, or one that is not an id, deletes nothing.  Its words leave the
    change log too."""
    key = _uuid(view_id)
    if key is None:
        return False
    with SessionLocal() as db:
        row = db.get(OwnerView, key)
        if row is None or row.owner_hash != owner_hash:
            return False
        _lock(db, owner_hash, row.symbol)      # one writer per company: a drop or archive at the same moment cannot log its words after the scrub
        db.refresh(row)
        _event(db, row, "deleted", by, words=False)
        memory_events.scrub(db, owner_hash, "view", row.id)
        db.execute(delete(ViewReview).where(ViewReview.owner_hash == owner_hash, ViewReview.view_id == key))
        db.execute(delete(ViewAssumptionCheck).where(ViewAssumptionCheck.owner_hash == owner_hash, ViewAssumptionCheck.view_id == key))
        db.execute(delete(ViewAssumption).where(ViewAssumption.owner_hash == owner_hash, ViewAssumption.view_id == key))
        db.delete(row)
        db.commit()
        return True


def archive(owner_hash: str, view_id, reason: str, *, at: datetime | None = None, by: memory_events.Actor | None = None) -> dict | None:
    """The quarterly settle sets an active view aside: status ``archived`` with the end date and the reason.  Kept, and restorable.  None when
    the id is not an active view of this owner."""
    key = _uuid(view_id)
    if key is None:
        return None
    with SessionLocal() as db:
        row = db.get(OwnerView, key)
        if row is None or row.owner_hash != owner_hash:
            return None
        _lock(db, owner_hash, row.symbol)
        db.refresh(row)
        if row.status != ACTIVE:
            return None
        row.status, row.ended_at, row.archived_reason = ARCHIVED, at or datetime.now(UTC), " ".join(str(reason or "").split())[:ARCHIVE_REASON_MAX]
        _event(db, row, "archived", by, at=row.ended_at, reason=row.archived_reason)
        db.commit()
        return serialize(row)


def restore(owner_hash: str, view_id, by: memory_events.Actor | None = None) -> dict | None:
    """The owner brings an archived view back (the memory page).  None when it is not his archived view; ``ViewError("view_active_exists")``
    when the company already has a current one (he withdraws that first)."""
    key = _uuid(view_id)
    if key is None:
        return None
    with SessionLocal() as db:
        row = db.get(OwnerView, key)
        if row is None or row.owner_hash != owner_hash or row.status != ARCHIVED:
            return None
        _lock(db, owner_hash, row.symbol)
        db.refresh(row)
        if row.status != ARCHIVED:
            return None
        if _active(db, owner_hash, row.symbol) is not None:
            raise ViewError("view_active_exists")
        row.status, row.ended_at, row.archived_reason = ACTIVE, None, None
        _event(db, row, "restored", by)
        db.commit()
        return serialize(row)

