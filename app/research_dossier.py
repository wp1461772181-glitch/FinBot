"""The research dossier of one company (owner only): what the owner holds and follows, his view and its history with the assumption checks,
the company's recent filings, and the chat answers he pinned to it.

``GET /agent-chat/dossiers/{symbol}`` reads everything live (nothing is cached or copied), so a view, a check or a filing that arrived since the
last visit is already in it.  A section that fails to read is left empty and named in ``unavailable``; the others still answer.  A pin is only a
reference to a turn: the question and the final answer are read from the live turn each time, and a turn whose conversation is archived, a
test-harness (``ruler``) one, not the owner's, or whose turn is not complete shows nothing.  Unpinning removes the pin and never the chat.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import delete, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import agent_context as layers
from . import portfolio
from .agent_chat_models import (AgentConversation, AgentMessage, AgentResearchQueue, DossierPin, OwnerView, PortfolioTransaction,
                                ViewAssumption, ViewAssumptionCheck)
from .database import SessionLocal
from .models import SecFilingInventory
from .symbols import normalize_market_symbol

log = logging.getLogger(__name__)

MAX_VIEWS = 20
MAX_CHECK_ROWS = 500          # newest checks read for the whole company
MAX_CHECKS_PER_ASSUMPTION = 10
MAX_FILINGS = 20
MAX_NOTES = 30
MAX_PINS = MAX_NOTES          # per owner and company: every pin can be shown, none is hidden behind the page limit
QUESTION_CHARS = 1000
ANSWER_CHARS = 6000
VERDICTS = ("holds", "broken", "unknown")
FORM_TITLES = {"10-K": "10-K 年报", "10-Q": "10-Q 季报", "8-K": "8-K 临时公告", "DEF 14A": "DEF 14A 股东大会委托书",
               "20-F": "20-F 年报", "40-F": "40-F 年报"}


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/agent-chat/dossiers", tags=["dossier"], dependencies=[Depends(_no_store)])


class PinBody(BaseModel):
    conversation_id: uuid.UUID
    turn_id: uuid.UUID


def _owner(x_chat_session: str | None = Header(default=None)) -> str:
    from .agent_chat_identity import owner_credential_matches
    from .agent_chat_store import owner_hash
    if not x_chat_session or not owner_credential_matches(x_chat_session):
        raise HTTPException(403, "owner_only")
    return owner_hash(x_chat_session)


def _symbol(value: str) -> str:
    try:
        return normalize_market_symbol(value)
    except ValueError:
        raise HTTPException(422, "invalid_symbol") from None


# --- small helpers ------------------------------------------------------------------------------------------------

def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _cut(value, limit: int) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _safe_url(value) -> str | None:
    """The URL when it is a plain http(s) address (no credentials, no spaces or control characters), else None."""
    if not isinstance(value, str) or not value or len(value) > 2048 or any(ch.isspace() or ord(ch) < 32 for ch in value):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host or "@" in parts.netloc:
        return None
    return value


def _evidence(value) -> dict:
    value = value if isinstance(value, dict) else {}
    out = {}
    url = _safe_url(value.get("source_url"))
    if url:
        out["source_url"] = url
    for key, limit in (("location", 200), ("quote", 400)):
        if isinstance(value.get(key), str) and value[key].strip():
            out[key] = _cut(value[key], limit)
    return out


def _flags(value) -> list[str]:
    return [_cut(flag, 40) for flag in (value if isinstance(value, list) else []) if isinstance(flag, str) and flag.strip()][:8]


def _check(row: ViewAssumptionCheck) -> dict:
    return {"id": str(row.id), "verdict": row.verdict if row.verdict in VERDICTS else "unknown", "reason": row.reason or "",
            "form": row.form, "accession_number": row.accession_number, "period_end": _iso(row.period_end), "filed_at": _iso(row.filed_at),
            "created_at": _iso(row.created_at), "flags": _flags(row.flags), "evidence": _evidence(row.evidence), "judged_by": row.judged_by}


# --- sections -----------------------------------------------------------------------------------------------------

def _held(db, owner: str, symbol: str) -> bool:
    rows = db.scalars(select(PortfolioTransaction).where(PortfolioTransaction.owner_hash == owner, PortfolioTransaction.symbol == symbol))
    position = portfolio.replay([portfolio._row_to_txn(row) for row in rows]).positions.get(symbol)
    return bool(position and position.shares > 0)


def _watched(db, owner: str, symbol: str) -> bool:
    row = db.get(AgentResearchQueue, owner)
    for item in (row.symbols if row and isinstance(row.symbols, list) else []):
        try:
            if normalize_market_symbol(item) == symbol:
                return True
        except ValueError:
            continue
    return False


def _views(db, owner: str, symbol: str) -> list[dict]:
    views = db.scalars(select(OwnerView).where(OwnerView.owner_hash == owner, OwnerView.symbol == symbol)
                       .order_by(OwnerView.created_at.desc(), OwnerView.ended_at.is_(None).desc(), OwnerView.id).limit(MAX_VIEWS)).all()
    if not views:
        return []
    ids = [view.id for view in views]
    assumptions = db.scalars(select(ViewAssumption).where(ViewAssumption.owner_hash == owner, ViewAssumption.view_id.in_(ids))
                             .order_by(ViewAssumption.ordinal, ViewAssumption.created_at, ViewAssumption.id)).all()
    checks: dict[uuid.UUID, list[dict]] = {}
    for row in db.scalars(select(ViewAssumptionCheck).where(ViewAssumptionCheck.owner_hash == owner, ViewAssumptionCheck.view_id.in_(ids))
                          .order_by(func.coalesce(ViewAssumptionCheck.filed_at, ViewAssumptionCheck.created_at).desc(),
                                    ViewAssumptionCheck.created_at.desc(), ViewAssumptionCheck.id).limit(MAX_CHECK_ROWS)):
        mine = checks.setdefault(row.assumption_id, [])
        if len(mine) < MAX_CHECKS_PER_ASSUMPTION:
            mine.append(_check(row))
    by_view: dict[uuid.UUID, list[dict]] = {}
    for a in assumptions:
        by_view.setdefault(a.view_id, []).append({"id": str(a.id), "text": a.text, "falsifier": a.falsifier, "kind": a.kind, "status": a.status,
                                                  "checks": checks.get(a.id, [])})
    return [{"id": str(v.id), "text": v.text, "quote": v.quote, "status": v.status, "created_at": _iso(v.created_at), "ended_at": _iso(v.ended_at),
             "assumptions": by_view.get(v.id, [])} for v in views]


def _filings(db, owner: str, symbol: str) -> list[dict]:
    # Columns only: a row also carries the whole filing text.
    forms = list({symbol, symbol.replace(".", "-")})
    rows = db.execute(select(SecFilingInventory.form, SecFilingInventory.accession_number, SecFilingInventory.filed_at, SecFilingInventory.source_url)
                      .where(SecFilingInventory.symbol.in_(forms), SecFilingInventory.review_status != "rejected")
                      .order_by(SecFilingInventory.filed_at.desc(), SecFilingInventory.observed_at.desc(), SecFilingInventory.id).limit(MAX_FILINGS))
    return [{"form": r.form, "accession_number": r.accession_number, "filed_at": _iso(r.filed_at), "source_url": _safe_url(r.source_url),
             "title": FORM_TITLES.get(r.form, r.form)} for r in rows]


def _visible_conversation(owner: str):
    """The conditions under which a conversation may show its turns in a dossier."""
    return (AgentConversation.owner_hash == owner, AgentConversation.archived_at.is_(None),
            or_(AgentConversation.origin.is_(None), AgentConversation.origin != "ruler"))


def _turn_texts(db, pairs: list[tuple[uuid.UUID, uuid.UUID]]) -> dict[tuple[uuid.UUID, uuid.UUID], tuple[str, str]]:
    """``(question, answer, answered_at)`` of each complete turn among ``pairs`` (one query), keyed by (conversation id, turn id): the user's
    message(s) the final answer replied to, that answer and its creation time.  Tool rows, tool-request rows and attachments are not read.  A turn still running, failed or
    cancelled, or without a final answer, is left out."""
    if not pairs:
        return {}
    rows = db.execute(select(AgentMessage.id, AgentMessage.conversation_id, AgentMessage.turn_id, AgentMessage.role, AgentMessage.content,
                             AgentMessage.status, AgentMessage.tool_calls, AgentMessage.created_at)
                      .where(tuple_(AgentMessage.conversation_id, AgentMessage.turn_id).in_(pairs), AgentMessage.role.in_(("user", "assistant")))
                      .order_by(AgentMessage.conversation_id, AgentMessage.turn_id, AgentMessage.sequence)).all()
    grouped: dict[tuple[uuid.UUID, uuid.UUID], list] = {}
    for row in rows:
        grouped.setdefault((row.conversation_id, row.turn_id), []).append(row)
    out = {}
    for key, group in grouped.items():
        final = group[-1]
        if (group[0].role != "user" or final.role != "assistant" or final.status != "complete" or not (final.content or "").strip()
                or (isinstance(final.tool_calls, dict) and final.tool_calls.get("calls"))):
            continue
        users = [row for row in group if row.role == "user"]
        named = layers.reply_to_of({"tool_calls": final.tool_calls})
        users = ([row for row in users if str(row.id) in named] or users) if named else users
        question = "\n\n".join(row.content.strip() for row in users if (row.content or "").strip())
        if question:
            out[key] = (_cut(question, QUESTION_CHARS), _cut(final.content, ANSWER_CHARS), final.created_at)
    return out


def _shown_pins(db, owner: str, symbol: str) -> list[tuple]:
    """``(pin, (question, answer, answered_at))`` of every pin that shows now: its conversation is the owner's, not archived and not a ruler one,
    and its turn still has a complete answer.  Pins that show nothing are skipped (not counted, not deleted).  Read before any cap."""
    pins = db.execute(select(DossierPin.id, DossierPin.conversation_id, DossierPin.turn_id, DossierPin.created_at, AgentConversation.bot_id)
                      .join(AgentConversation, AgentConversation.id == DossierPin.conversation_id)
                      .where(DossierPin.owner_hash == owner, DossierPin.symbol == symbol, *_visible_conversation(owner))
                      .order_by(DossierPin.created_at.desc(), DossierPin.id)).all()
    texts = _turn_texts(db, [(p.conversation_id, p.turn_id) for p in pins])
    return [(pin, texts[(pin.conversation_id, pin.turn_id)]) for pin in pins if (pin.conversation_id, pin.turn_id) in texts]


def _notes(db, owner: str, symbol: str) -> list[dict]:
    found_pins = _shown_pins(db, owner, symbol)
    # Newest original answer first (``at`` is when the answer was written, not when it was pinned); ties: later pin, then id.
    found_pins.sort(key=lambda item: item[0].id)
    found_pins.sort(key=lambda item: item[0].created_at, reverse=True)
    found_pins.sort(key=lambda item: item[1][2], reverse=True)
    return [{"id": str(pin.id), "conversation_id": str(pin.conversation_id), "turn_id": str(pin.turn_id),
             "bot_id": str(pin.bot_id) if pin.bot_id else None, "question": found[0], "answer": found[1], "at": _iso(found[2])}
            for pin, found in found_pins[:MAX_NOTES]]


# --- the dossier --------------------------------------------------------------------------------------------------

def collect(owner_hash: str, symbol: str) -> dict:
    """The dossier of ``symbol`` for one owner (sync; the route runs it in a thread).  Raises ValueError for a symbol that is no ticker."""
    symbol = normalize_market_symbol(symbol)
    from .owner_views import display_name
    out = {"symbol": symbol, "name": display_name(symbol), "as_of": datetime.now(UTC).isoformat(), "held": False, "watched": False,
           "views": [], "filings": [], "notes": [], "unavailable": []}
    with SessionLocal() as db:
        for key, read in (("held", _held), ("watched", _watched), ("views", _views), ("filings", _filings), ("notes", _notes)):
            try:
                out[key] = read(db, owner_hash, symbol)
            except Exception as exc:  # noqa: BLE001 - one section failing must not take the others with it
                db.rollback()
                log.warning("dossier section %s failed: %s", key, type(exc).__name__)
                out["unavailable"].append(key)
    return out


def _pin(owner: str, symbol: str, conversation_id: uuid.UUID, turn_id: uuid.UUID) -> dict:
    mine = (DossierPin.owner_hash == owner, DossierPin.symbol == symbol, DossierPin.conversation_id == conversation_id, DossierPin.turn_id == turn_id)
    with SessionLocal() as db:
        visible = db.scalar(select(AgentConversation.id).where(AgentConversation.id == conversation_id, *_visible_conversation(owner)))
        if visible is None or (conversation_id, turn_id) not in _turn_texts(db, [(conversation_id, turn_id)]):
            raise HTTPException(404, "turn_not_found")
        from .owner_views import _lock
        _lock(db, owner, symbol)         # one saver per company (until commit): two saves at the limit cannot both pass the count
        found = db.scalar(select(DossierPin.id).where(*mine))
        if found is None:
            if len(_shown_pins(db, owner, symbol)) >= MAX_PINS:       # only pins that show count: archived, ruler or answerless ones do not
                raise HTTPException(409, "too_many_notes")
            found = db.scalar(pg_insert(DossierPin).values(owner_hash=owner, symbol=symbol, conversation_id=conversation_id, turn_id=turn_id)
                              .on_conflict_do_nothing().returning(DossierPin.id))
            db.commit()
            found = found or db.scalar(select(DossierPin.id).where(*mine))      # None from the insert: a second request pinned it first
        return {"saved": True, "id": str(found)}


def _unpin(owner: str, symbol: str, note_id: uuid.UUID) -> dict:
    with SessionLocal() as db:
        done = db.execute(delete(DossierPin).where(DossierPin.id == note_id, DossierPin.owner_hash == owner, DossierPin.symbol == symbol))
        db.commit()
        return {"removed": done.rowcount > 0}


@router.get("/{symbol}")
async def get_dossier(symbol: str, owner: str = Depends(_owner)):
    return await asyncio.to_thread(collect, owner, _symbol(symbol))


@router.post("/{symbol}/notes")
async def pin_note(symbol: str, body: PinBody, owner: str = Depends(_owner)):
    return await asyncio.to_thread(_pin, owner, _symbol(symbol), body.conversation_id, body.turn_id)


@router.delete("/{symbol}/notes/{note_id}")
async def unpin_note(symbol: str, note_id: uuid.UUID, owner: str = Depends(_owner)):
    return await asyncio.to_thread(_unpin, owner, _symbol(symbol), note_id)
