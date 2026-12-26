"""Owner capability health, the ``capabilities`` list of ``GET /agent-chat/system-health``.

Read-only and passive: it reads what the app already recorded for the owner and calls no model and no service.  Every item answers with an
``id`` and a ``state``; the page chooses the words.  Besides the states of ``system_health`` (``ok`` ``degraded`` ``failing`` ``recovered``
``stale`` ``idle`` ``unknown``) there are two that say why nothing is measured:

- ``inactive``    the capability is switched off or not set up (so nothing is expected of it)
- ``unmeasured``  it is on, but there is no real signal yet: being configured is never reported as healthy

Items: ``turn_vectors`` (turn semantic coverage), ``memory_model`` (the memory role's model and its real calls), ``view_checks``
(the automatic checks of the owner's view assumptions), ``dossier_pins`` (pins whose turn is gone), ``summary_backlog`` (long chats
whose summary lags far behind).  One unreadable item is ``unknown`` and leaves the others standing.

``turn_vectors.status`` can take more than 20 seconds on a large box, so it never runs in a request: a per-owner process-local cache is
refreshed by one background thread, and a read returns what is cached (``unmeasured`` until the first refresh ends).
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta

log = logging.getLogger(__name__)

MEMORY_LOOKBACK_DAYS = 45           # the memory review runs about monthly
SUMMARY_LOOKBACK_DAYS = 7
CHAT_RECENT_DAYS = 14               # only chats active this recently are looked at for the summary backlog
CHAT_LIMIT = 50
BEHIND_FACTOR = 3                   # unsummarized text beyond this many history budgets is "far behind" (a summary starts at 1)
SETTLED_HOURS = 1                   # a chat written to within this time may be mid-turn: not counted
CATALOG_NAME_LEN = 40               # ModelCall.catalog_name is stored cut to this length
BACKLOG_STALE_DAYS = 3
DEFAULT_BACKLOG = 8                 # turn_vectors.HOOK_BACKLOG when it cannot be read

CACHE_TTL = 600.0                   # seconds a turn-vector status is reused
RETRY_AFTER = 120.0                 # seconds after a failed refresh before the next try
MAX_OWNERS = 8

_clock = time.monotonic
_CACHE: dict[str, dict] = {}
_LOCK = threading.Lock()


def _spawn(target, owner: str) -> None:
    threading.Thread(target=target, args=(owner,), daemon=True, name="health-turn-vectors").start()


def _entry() -> dict:
    return {"value": None, "at": None, "failed_at": None, "running": False, "touched": 0.0}


def _refresh(owner: str) -> None:
    value = None
    try:
        from . import turn_vectors
        raw = turn_vectors.status(owner)
        value = {key: max(0, int(raw.get(key) or 0)) for key in ("turns", "current", "pending")}
    except Exception as exc:  # noqa: BLE001 - the page says "unknown"; the reason stays out of it
        log.debug("health: turn vectors not read (%s)", type(exc).__name__)
    with _LOCK:
        entry = _CACHE.setdefault(owner, _entry())
        entry["running"] = False
        if value is None:
            entry["failed_at"] = _clock()
        else:
            entry.update(value=value, at=_clock(), failed_at=None)


def _turn_snapshot(owner: str) -> dict:
    """The cached status of the owner (a copy); starts a background refresh when it is missing or older than ``CACHE_TTL``."""
    now = _clock()
    with _LOCK:
        entry = _CACHE.setdefault(owner, _entry())
        entry["touched"] = now
        while len(_CACHE) > MAX_OWNERS:                 # bounded: the least recently read owner that is not refreshing goes
            idle = [key for key in _CACHE if key != owner and not _CACHE[key]["running"]]
            if not idle:
                break
            del _CACHE[min(idle, key=lambda key: _CACHE[key]["touched"])]
        due = (not entry["running"] and (entry["at"] is None or now - entry["at"] > CACHE_TTL)
               and (entry["failed_at"] is None or now - entry["failed_at"] > RETRY_AFTER))
        if due:
            entry["running"] = True
        snapshot = dict(entry)
    if due:
        try:
            _spawn(_refresh, owner)
        except Exception as exc:  # noqa: BLE001
            log.debug("health: turn vectors refresh not started (%s)", type(exc).__name__)
            with _LOCK:
                _CACHE.setdefault(owner, _entry()).update(running=False, failed_at=_clock())
    snapshot["age"] = None if snapshot["at"] is None else max(0, int(now - snapshot["at"]))
    return snapshot


def _turn_vectors(owner: str, now: datetime) -> dict:
    from . import turn_vectors
    if not turn_vectors.enabled():
        return {"id": "turn_vectors", "state": "inactive", "turns": None, "current": None, "pending": None}
    snap = _turn_snapshot(owner)
    value = snap["value"]
    if value is None:
        # Nothing measured yet: reading is under way, or the last try failed (and is tried again later).
        return {"id": "turn_vectors", "state": "unknown" if snap["failed_at"] is not None else "unmeasured",
                "turns": None, "current": None, "pending": None, "refreshing": snap["running"]}
    limit = getattr(turn_vectors, "HOOK_BACKLOG", DEFAULT_BACKLOG)
    state = "idle" if not value["turns"] else "stale" if value["pending"] > limit else "ok"
    return {"id": "turn_vectors", "state": state, **value, "age_seconds": snap["age"], "refreshing": snap["running"],
            "refresh_failed": snap["failed_at"] is not None}


def _memory_model(owner: str, now: datetime, db) -> dict:
    from . import agent_model_roles as roles, system_health as sh
    from .agent_chat_models import ModelCall
    model = source = None
    try:
        settings, info = roles.resolve_with_source(owner, "memory")
        model, source = str(settings.get("name") or "")[:80] or None, info.get("source")       # the entry's name only, never a key or an endpoint
    except Exception as exc:  # noqa: BLE001 - no usable model (catalog empty, no key)
        log.debug("health: memory model not resolved (%s)", type(exc).__name__)
    if model is None:
        return {"id": "memory_model", "state": "inactive", "model": None, "source": None, "reason": "no_model"}
    since = now - timedelta(days=MEMORY_LOOKBACK_DAYS)
    # The ledger records the catalog entry's name in ``catalog_name`` (``model`` is the provider's id): only calls of the model in use
    # now count, so a model that was replaced can neither fail nor vouch for the current one.
    conditions = [ModelCall.purpose == "memory", ModelCall.owner_hash == owner,
                  ModelCall.catalog_name == model[:CATALOG_NAME_LEN]]
    if settings.get("model"):
        conditions.append(ModelCall.model == str(settings["model"])[:160])
    if settings.get("provider"):
        conditions.append(ModelCall.provider == str(settings["provider"])[:32])
    summary = sh.summarize(sh._ledger_rows(db, since, *conditions), now)
    state = "unmeasured" if summary["state"] == "idle" else summary["state"]       # configured, but never seen working
    return {"id": "memory_model", **summary, "state": state, "model": model, "source": source, "lookback_days": MEMORY_LOOKBACK_DAYS}


def _view_checks(owner: str, now: datetime, db) -> dict:
    from sqlalchemy import func, select
    from . import system_health as sh
    from .agent_chat_models import ViewAssumption as Assumption, ViewAssumptionCheck as Check
    from .agent_workflow.fp_flags import flag
    enabled, text_on = flag("FINBOT_THESIS_CHECK", True), flag("FINBOT_THESIS_TEXT", True)
    active = db.execute(select(Assumption.id, Assumption.kind).where(Assumption.owner_hash == owner, Assumption.status == "active")).all()
    textual = sum(1 for _, kind in active if kind == "textual")
    item = {"id": "view_checks", "enabled": enabled, "text_enabled": text_on, "active": len(active), "textual": textual,
            "last_check_at": None, "holds": 0, "broken": 0, "unknown": 0, "unchecked": 0, "due": None}
    if not active:
        return {**item, "state": "idle"}                       # nothing to check is not a fault
    if not enabled:
        return {**item, "state": "inactive"}
    ids = {row[0] for row in active}
    # The current verdict of an assumption is its newest FILING's, in the order owner_thesis uses; a late-written check of an old
    # filing does not replace it.  Ranked in the database over the owner's active assumptions only, so no row limit can hide one.
    mine = select(Assumption.id).where(Assumption.owner_hash == owner, Assumption.status == "active")
    rank = func.row_number().over(partition_by=Check.assumption_id,
                                  order_by=(func.coalesce(Check.filed_at, Check.created_at).desc(), Check.created_at.desc(), Check.id.desc())).label("rank")
    ranked = select(Check.assumption_id.label("assumption_id"), Check.verdict.label("verdict"), rank).where(
        Check.owner_hash == owner, Check.assumption_id.in_(mine)).subquery()
    newest = {assumption_id: verdict for assumption_id, verdict in db.execute(
        select(ranked.c.assumption_id, ranked.c.verdict).where(ranked.c.rank == 1)) if assumption_id in ids}
    last = db.scalar(select(func.max(Check.created_at)).where(Check.owner_hash == owner))      # when a check last ran, of any assumption
    latest = sh._utc(last) if last is not None else None
    for verdict in newest.values():
        if verdict in ("holds", "broken", "unknown"):
            item[verdict] += 1
    item["unchecked"] = len(ids) - len(newest)
    item["last_check_at"] = sh._iso(latest)
    try:
        from . import thesis_scan
        item["due"] = len(thesis_scan._plan(owner, now))
    except Exception as exc:  # noqa: BLE001 - the backlog stays unmeasured
        log.debug("health: due checks not read (%s)", type(exc).__name__)
    if item["unknown"]:
        state = "degraded"
    elif item["due"] and (latest is None or now - latest > timedelta(days=BACKLOG_STALE_DAYS)):
        state = "stale"
    else:
        state = "unmeasured" if latest is None else "ok"
    return {**item, "state": state}


def _dossier_pins(owner: str, now: datetime, db) -> dict:
    """Pins whose conversation or turn no longer exists.  A pin on an archived conversation is intended and counted apart."""
    from sqlalchemy import exists, func, select
    from .agent_chat_models import AgentConversation as Conversation, AgentMessage as Message, DossierPin as Pin
    mine = exists().where(Conversation.id == Pin.conversation_id, Conversation.owner_hash == owner)
    live = exists().where(Conversation.id == Pin.conversation_id, Conversation.owner_hash == owner, Conversation.archived_at.is_(None))
    turn = exists().where(Message.conversation_id == Pin.conversation_id, Message.turn_id == Pin.turn_id)

    def count(*conditions) -> int:
        return int(db.scalar(select(func.count()).select_from(Pin).where(Pin.owner_hash == owner, *conditions)) or 0)
    total, orphan = count(), count(~mine)
    missing, archived = count(mine, live, ~turn), count(mine, ~live)
    state = "idle" if not total else "degraded" if orphan + missing else "ok"
    return {"id": "dossier_pins", "state": state, "pins": total, "orphan": orphan, "missing": missing, "archived": archived}


def _summary_backlog(owner: str, now: datetime, db) -> dict:
    """Recent chats whose text not yet summarized is far beyond the history budget.  A long chat that is still inside the budget (or
    that is being written to) is normal and never counted."""
    from sqlalchemy import func, or_, select
    from . import agent_context, system_health as sh
    from .agent_chat_models import (AgentConversation as Conversation, AgentConversationSummary as Summary, AgentMessage as Message, ModelCall)
    ids = [row[0] for row in db.execute(
        select(Conversation.id).where(Conversation.owner_hash == owner, Conversation.archived_at.is_(None),
                                      or_(Conversation.origin.is_(None), Conversation.origin != "ruler"),
                                      Conversation.updated_at >= now - timedelta(days=CHAT_RECENT_DAYS))
        .order_by(Conversation.updated_at.desc()).limit(CHAT_LIMIT))]
    since = now - timedelta(days=SUMMARY_LOOKBACK_DAYS)
    calls = sh.summarize(sh._ledger_rows(db, since, ModelCall.purpose == "summary", ModelCall.owner_hash == owner), now)
    item = {"id": "summary_backlog", "chats": len(ids), "behind": 0, "last_summary_at": None, "last_failure_at": calls["last_failure_at"],
            "last_code": calls["last_code"], "failure_count": calls["failure_count"], "last_ok_at": calls["last_ok_at"]}
    if not ids:
        return {**item, "state": "idle"}
    covered = (select(Summary.conversation_id.label("cid"), func.max(Summary.upto_sequence).label("upto"), func.max(Summary.created_at).label("at"))
               .where(Summary.conversation_id.in_(ids)).group_by(Summary.conversation_id).subquery())
    latest = db.scalar(select(func.max(covered.c.at)))
    item["last_summary_at"] = sh._iso(sh._utc(latest)) if latest else None
    rows = db.execute(
        select(Message.conversation_id, func.coalesce(func.sum(func.length(Message.content)), 0), func.max(Message.created_at))
        .select_from(Message).outerjoin(covered, covered.c.cid == Message.conversation_id)
        .where(Message.conversation_id.in_(ids), Message.role.in_(("user", "assistant")), Message.sequence > func.coalesce(covered.c.upto, 0))
        .group_by(Message.conversation_id)).all()
    limit = BEHIND_FACTOR * agent_context.HISTORY_BUDGET
    settled = now - timedelta(hours=SETTLED_HOURS)
    item["behind"] = sum(1 for _, chars, last in rows if int(chars or 0) > limit and last is not None and sh._utc(last) <= settled)
    if not item["behind"]:
        return {**item, "state": "ok"}
    return {**item, "state": "degraded" if calls["state"] in ("failing", "degraded") else "stale"}


READERS = (("turn_vectors", False, _turn_vectors), ("memory_model", True, _memory_model), ("view_checks", True, _view_checks),
           ("dossier_pins", True, _dossier_pins), ("summary_backlog", True, _summary_backlog))


def collect(owner: str, now: datetime, db_factory) -> list[dict]:
    """Every capability item, each read on its own: one that cannot be read is ``unknown``, the others stand."""
    items = []
    for item_id, needs_db, reader in READERS:
        try:
            if needs_db:
                with db_factory() as db:
                    items.append(reader(owner, now, db))
            else:
                items.append(reader(owner, now))
        except Exception as exc:  # noqa: BLE001 - never the text of the error
            log.debug("health: %s not read (%s)", item_id, type(exc).__name__)
            items.append({"id": item_id, "state": "unknown"})
    return items
