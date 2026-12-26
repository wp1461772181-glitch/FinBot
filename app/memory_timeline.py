"""Dates and succession for recalled conversation hits (``annotate``).

A hit from an old conversation is what was said then.  ``annotate`` adds ``timeline``, one short Chinese line, so the model can tell a dated past
statement from what is current: when it was said, and what became of the owner's views (``owner_views``) and profile items
(``agent_profile``) that were recorded in the same turn: still current, superseded, withdrawn, archived, or only a guess.

Only real links count: a view's own ``conversation_id``/``turn_id``, or a view's or profile item's ``source_message_id`` (a message of the turn).  A
successor is the item a ``memory_events`` row names (``basis.by_item``), or, for a view, the version created at the very moment it ended.
A shared topic or company links nothing.  The line gives status and dates, never the words of a version that is no longer current, and
never a date that is not stored.  Only the owner's own conversations in ``bot_ids`` are read (None: all; an empty list: none), and a successor
outside that scope is not mentioned.  Memory, not evidence: nothing here is numbered or cited.  Reads only; a failed read leaves the hits as given.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime

from sqlalchemy import and_, or_, select

from . import memory_events
from .agent_chat_models import AgentConversation, AgentMessage, AgentProfileItem, MemoryEvent, OwnerView
from .agent_profile import FINGERPRINT_PREFIX, KIND_LABELS
from .database import SessionLocal
from .owner_views import display_name

log = logging.getLogger(__name__)

TIMELINE_MAX_CHARS = 200
FACTS_PER_HIT = 3
ENDING_ACTIONS = ("superseded", "archived", "dropped")      # the memory_events actions that end an item
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_WHO = {"user": "你当时说的话", "assistant": "助手当时的回答"}
_SUCCESSOR_STATE = {"active": "现行", "superseded": "后来又被更新", "dropped": "后来已撤回", "archived": "后来已归档", "proposed": "仍是推测"}


def _uuid(value) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _day(value) -> str | None:
    """A stored time as its UTC date; None when there is none."""
    if not isinstance(value, datetime):
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(UTC).strftime("%Y-%m-%d")


def _cap(value: str) -> str:
    return value if len(value) <= TIMELINE_MAX_CHARS else value[:TIMELINE_MAX_CHARS - 1] + "…"


def _visible(db, owner: str, ids, wanted) -> set:
    """The ids among ``ids`` of the owner's listed (unarchived, non-ruler) conversations that the scope ``wanted`` (bot UUIDs, None: all) reaches."""
    if not ids:
        return set()
    statement = select(AgentConversation.id).where(AgentConversation.id.in_(list(ids)), AgentConversation.owner_hash == owner,
                                                   AgentConversation.archived_at.is_(None),
                                                   or_(AgentConversation.origin.is_(None), AgentConversation.origin != "ruler"))
    if wanted is not None:
        statement = statement.where(AgentConversation.bot_id.in_(wanted))
    return set(db.scalars(statement))


def _events(owner: str, ids) -> dict:
    """item id -> {at, reason, next}: the latest event that ended it.  The table is an addition; a failed read gives {}."""
    if not ids:
        return {}
    try:
        with SessionLocal() as db:
            rows = db.execute(select(MemoryEvent.item_id, MemoryEvent.at, MemoryEvent.reason, MemoryEvent.basis)
                              .where(MemoryEvent.owner_hash == owner, MemoryEvent.item_id.in_(list(ids)), MemoryEvent.action.in_(ENDING_ACTIONS))
                              .order_by(MemoryEvent.at)).all()
    except Exception as exc:  # noqa: BLE001
        log.warning("reading the memory events for a timeline failed: %s", type(exc).__name__)
        return {}
    return {item_id: {"at": at, "reason": reason, "next": _uuid(basis.get("by_item")) if isinstance(basis, dict) else None}
            for item_id, at, reason, basis in rows}


def _view_fact(row: OwnerView) -> dict:
    return {"kind": "view", "id": row.id, "symbol": row.symbol, "status": row.status, "label": f"{display_name(row.symbol)}看法",
            "start": _day(row.created_at), "ended_at": row.ended_at, "end": _day(row.ended_at), "unconfirmed": False, "next": None, "succ": None,
            "created_at": row.created_at}


def _item_fact(row: AgentProfileItem) -> dict:
    return {"kind": "profile", "id": row.id, "status": row.status, "label": KIND_LABELS.get(row.kind, "记忆"), "start": _day(row.created_at),
            "ended_at": row.archived_at, "end": _day(row.archived_at), "next": None, "succ": None, "created_at": row.created_at,
            "unconfirmed": row.status == "proposed" or row.origin == "inferred"}


def _facts(db, owner: str, visible: set, turns: set, wanted) -> dict:
    """(conversation, turn) -> the facts recorded in that turn, oldest first.  ``visible`` and ``turns`` are the hits' own."""
    messages = {mid: (cid, tid) for mid, cid, tid in db.execute(
        select(AgentMessage.id, AgentMessage.conversation_id, AgentMessage.turn_id)
        .where(AgentMessage.conversation_id.in_(list(visible)), AgentMessage.turn_id.in_(list(turns))))}
    pairs = set(messages.values())
    views = db.scalars(select(OwnerView).where(OwnerView.owner_hash == owner,
                                               or_(and_(OwnerView.conversation_id.in_(list(visible)), OwnerView.turn_id.in_(list(turns))),
                                                   OwnerView.source_message_id.in_(list(messages)))))
    layer = AgentProfileItem.bot_id.is_(None) if wanted is None else or_(AgentProfileItem.bot_id.is_(None), AgentProfileItem.bot_id.in_(wanted))
    items = db.scalars(select(AgentProfileItem).where(AgentProfileItem.owner_hash == owner, AgentProfileItem.source_message_id.in_(list(messages)),
                                                      AgentProfileItem.status.in_(("active", "archived", "proposed")), layer))
    found: dict = {}
    for row in views:
        key = (row.conversation_id, row.turn_id) if row.conversation_id and row.turn_id else messages.get(row.source_message_id)
        if key in pairs:
            found.setdefault(key, []).append(_view_fact(row))
    for row in items:
        if not row.text.startswith(FINGERPRINT_PREFIX):
            found.setdefault(messages[row.source_message_id], []).append(_item_fact(row))
    for facts in found.values():
        facts.sort(key=lambda f: f["created_at"] or datetime.min.replace(tzinfo=UTC))
    return found


def _link_successors(db, owner: str, facts: list, wanted) -> None:
    """Fill ``end`` and ``succ`` ({day, status}) of the facts that ended, from real links only; a successor outside the scope stays None."""
    ended = [f for f in facts if f["status"] not in ("active", "proposed")]
    events = _events(owner, [f["id"] for f in ended])
    for f in ended:
        event = events.get(f["id"])
        if event:
            f["end"] = f["end"] or _day(event["at"])
            if f["kind"] == "view" or event["reason"] == memory_events.REPLACED:
                f["next"] = event["next"]
    lost = [f for f in ended if f["kind"] == "view" and f["status"] == "superseded" and not f["next"] and f["ended_at"]]
    if lost:       # no event: the version that took over was created at the moment this one ended
        later = db.scalars(select(OwnerView).where(OwnerView.owner_hash == owner, OwnerView.symbol.in_({f["symbol"] for f in lost})))
        by_start = {(row.symbol, row.created_at): row.id for row in later}
        for f in lost:
            f["next"] = by_start.get((f["symbol"], f["ended_at"]))
    view_ids = [f["next"] for f in ended if f["kind"] == "view" and f["next"]]
    item_ids = [f["next"] for f in ended if f["kind"] == "profile" and f["next"]]
    successors: dict = {}
    if view_ids:
        rows = list(db.scalars(select(OwnerView).where(OwnerView.owner_hash == owner, OwnerView.id.in_(view_ids))))
        visible = _visible(db, owner, {r.conversation_id for r in rows if r.conversation_id}, wanted)
        successors.update({r.id: r for r in rows if not r.conversation_id or r.conversation_id in visible})
    if item_ids:
        layer = AgentProfileItem.bot_id.is_(None) if wanted is None else or_(AgentProfileItem.bot_id.is_(None), AgentProfileItem.bot_id.in_(wanted))
        successors.update({r.id: r for r in db.scalars(select(AgentProfileItem).where(AgentProfileItem.owner_hash == owner,
                                                                                      AgentProfileItem.id.in_(item_ids), layer))})
    for f in ended:
        row = successors.get(f["next"])
        if row is not None:
            f["succ"] = {"day": _day(row.created_at), "status": row.status}


def _fact_hint(f: dict) -> str:
    head, status, end = f"当时记下的{f['label']}", f["status"], f["end"]
    if status == "active":
        return f"{head}，现在仍有效" + ("，但属推测，未经你确认" if f["unconfirmed"] else "")
    if status == "proposed":
        return f"{head}只是推测，未经你确认"
    when = f"{end}" if end else ""
    succ = f["succ"]
    if succ:
        new = "新看法" if f["kind"] == "view" else "新条目"
        dated = f"（{succ['day']}）" if succ["day"] else ""
        return f"{head}，{when}已被{new}{dated}取代，该{new}{_SUCCESSOR_STATE.get(succ['status'], '')}"
    if f["kind"] == "view" and status == "superseded":
        return f"{head}，{when}已被新看法取代"
    return f"{head}，{when}已{'撤回' if status == 'dropped' else '归档'}，不再是当前内容"


def _order_marks(hits: list) -> dict:
    """index -> '本批里最早的一条' / '本批里最新的一条', only when the hits span at least two dates."""
    days = {i: h.get("date") for i, h in enumerate(hits) if isinstance(h.get("date"), str) and _DAY.fullmatch(h["date"])}
    if len(set(days.values())) < 2:
        return {}
    first, last = min(days.values()), max(days.values())
    return {i: "本批里最早的一条" if day == first else "本批里最新的一条" for i, day in days.items() if day in (first, last)}


def _line(hit: dict, mark: str | None, facts: list) -> str:
    day = hit.get("date") if isinstance(hit.get("date"), str) and _DAY.fullmatch(hit["date"]) else ""
    who = _WHO.get(hit.get("role"), "记录")
    parts = [f"{day} {who}，只代表当时的说法".strip()]
    if mark:
        parts.append(mark)
    parts.extend(_fact_hint(f) for f in facts[-FACTS_PER_HIT:])
    return _cap("；".join(parts))


def annotate(owner: str, hits, *, bot_ids=None) -> list[dict]:
    """The hits, same order, each of the owner's own in-scope ones with a ``timeline`` line.  ``owner`` is the owner hash.  Never raises."""
    hits = [dict(h) for h in hits or ()]
    wanted = None
    if bot_ids is not None:
        wanted = [u for u in (_uuid(b) for b in bot_ids) if u]
        if not wanted:
            return hits
    if not owner or not hits:
        return hits
    try:
        keys = [(_uuid(h.get("conversation_id")), _uuid(h.get("turn_id"))) for h in hits]
        with SessionLocal() as db:
            visible = _visible(db, owner, {c for c, _ in keys if c}, wanted)
            turns = {t for c, t in keys if c in visible and t}
            found = _facts(db, owner, visible, turns, wanted) if visible and turns else {}
            _link_successors(db, owner, [f for facts in found.values() for f in facts], wanted)
        marks = _order_marks(hits)
        for i, (hit, key) in enumerate(zip(hits, keys)):
            if key[0] in visible:
                hit["timeline"] = _line(hit, marks.get(i), found.get(key, []))
    except Exception as exc:  # noqa: BLE001
        log.warning("annotating recalled hits with a timeline failed: %s", type(exc).__name__)
        return [{k: v for k, v in h.items() if k != "timeline"} for h in hits]
    return hits
