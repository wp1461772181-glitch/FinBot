"""Owner-only system health: ``GET /agent-chat/system-health``.

A passive, read-only look at what the app already recorded: the model-call ledger (``model_calls``: the chat model, the
release-figures job, the news model), the market-data ingestion runs and the newest news item.  Nothing is called, nothing is
sent and nothing is written; a quiet area is reported as ``idle`` or ``stale``, never as healthy by guess.

Each area answers with a ``state``:

- ``failing``    the newest ``SUSTAINED_FAILURES`` attempts or more failed in a row (a continuing fault; the page warns once)
- ``degraded``   the newest attempt failed, but fewer than that in a row
- ``recovered``  the newest attempt succeeded after a sustained failure in the last ``RECOVERED_HOURS`` hours
- ``ok``         the newest attempt succeeded
- ``stale``      the data is older than it should be (market data, news feed)
- ``idle``       no attempt in the last ``LOOKBACK_DAYS`` days: no signal
- ``unknown``    the record could not be read

Only a status code from ``SAFE_CODES`` is returned for a failure (the ledger already keeps codes, never text); anything else becomes ``error``.
``telegram_delivery`` and ``wechat_delivery`` count only the outbound results the app recorded for the owner (``sent`` / ``failed``
outbox rows of that channel).  They say nothing about whether the Telegram or WeChat service is up, and read no message text or destination.

``capabilities`` (``health_capabilities``) is a separate list of owner capability checks (turn vectors, memory model, view checks, dossier
pins, summary backlog).  It never changes ``areas`` or ``overall``.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Header

from .agent_chat_stream import _owner_only

log = logging.getLogger(__name__)
router = APIRouter(prefix="/agent-chat/system-health", tags=["system-health"])

SUSTAINED_FAILURES = 3
LOOKBACK_DAYS = 7
RECOVERED_HOURS = 24
ROW_LIMIT = 200
MARKET_STALE_DAYS = 4        # a long weekend plus a day
NEWS_STALE_HOURS = 48
DELIVERY_FAILED = "delivery_failed"
DELIVERY_CHANNELS = (("telegram_delivery", "telegram"), ("wechat_delivery", "wechat"))
# The only failure codes that may leave the server: known provider and subsystem codes, none of which carries text or a secret.
SAFE_CODES = frozenset({
    "error", "timeout", "ingestion_failed", DELIVERY_FAILED,
    "provider_error", "provider_timeout", "provider_network_error", "provider_invalid_key", "provider_model_access_denied",
    "provider_rate_or_quota_error", "provider_insufficient_balance", "provider_workspace_required", "provider_sdk_missing",
    "provider_redirect_rejected", "provider_model_unavailable_or_invalid_request", "provider_refusal",
    "provider_incomplete_stream", "provider_incomplete_response", "provider_incompatible_response", "provider_empty_or_invalid_answer",
})

# (attempt ok, safe code or None, when) newest first
Row = tuple[bool, str | None, datetime]


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _code(value) -> str | None:
    text = str(value or "").strip().lower()
    return text if text in SAFE_CODES else ("error" if text else None)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def summarize(rows: list[Row], now: datetime) -> dict:
    """The state of one area from its attempts, newest first."""
    if not rows:
        return {"state": "idle", "streak": 0, "since": None, "last_attempt_at": None, "last_ok_at": None,
                "last_failure_at": None, "last_code": None, "ok_count": 0, "failure_count": 0}
    rows = [(bool(ok), None if ok else _code(code) or "error", _utc(at)) for ok, code, at in rows]
    last_ok = next((row[2] for row in rows if row[0]), None)
    failed = [row for row in rows if not row[0]]
    leading = next((i for i, row in enumerate(rows) if row[0]), len(rows))     # failures in a row, newest first
    since = rows[leading - 1][2] if leading else None                          # when the continuing fault began
    if leading >= SUSTAINED_FAILURES:
        state = "failing"
    elif leading:
        state = "degraded"
    else:
        state = "ok"
        # A sustained run of failures just behind the newest successes: a fault that has cleared.
        rest = rows[next((i for i, row in enumerate(rows) if not row[0]), len(rows)):]
        run = next((i for i, row in enumerate(rest) if row[0]), len(rest))
        if run >= SUSTAINED_FAILURES and now - rest[0][2] <= timedelta(hours=RECOVERED_HOURS):
            state = "recovered"
    return {"state": state, "streak": leading, "since": _iso(since), "last_attempt_at": _iso(rows[0][2]),
            "last_ok_at": _iso(last_ok), "last_failure_at": _iso(failed[0][2]) if failed else None,
            "last_code": failed[0][1] if failed else None, "ok_count": len(rows) - len(failed), "failure_count": len(failed)}


def _area(area_id: str, rows: list[Row], now: datetime, **extra) -> dict:
    return {"id": area_id, **summarize(rows, now), **extra}


def _ledger_rows(db, since: datetime, *conditions) -> list[Row]:
    from sqlalchemy import select
    from .agent_chat_models import ModelCall
    query = (select(ModelCall.ok, ModelCall.error, ModelCall.created_at)
             .where(ModelCall.created_at >= since, *conditions).order_by(ModelCall.created_at.desc()).limit(ROW_LIMIT))
    return [(ok, error, at) for ok, error, at in db.execute(query).all()]


def _market_rows(db, since: datetime) -> list[Row]:
    from sqlalchemy import select
    from .models import IngestionRun
    query = (select(IngestionRun.status, IngestionRun.started_at)
             .where(IngestionRun.started_at >= since, IngestionRun.status.in_(("completed", "failed")))
             .order_by(IngestionRun.started_at.desc()).limit(ROW_LIMIT))
    return [(status == "completed", None if status == "completed" else "ingestion_failed", at) for status, at in db.execute(query).all()]


def _delivery_rows(db, since: datetime, owner: str, channel: str) -> list[Row]:
    """Outbound results of one channel for the owner: only the status and the times are read, never the text or a destination."""
    from sqlalchemy import select
    from .agent_chat_models import AgentTelegramMessage as Message
    query = (select(Message.status, Message.created_at, Message.sent_at)
             .where(Message.owner_hash == owner, Message.channel == channel, Message.created_at >= since,
                    Message.status.in_(("sent", "failed")))
             .order_by(Message.created_at.desc()).limit(ROW_LIMIT))
    rows = [(status == "sent", None if status == "sent" else DELIVERY_FAILED,
             _utc(sent_at or created_at) if status == "sent" else _utc(created_at)) for status, created_at, sent_at in db.execute(query).all()]
    return sorted(rows, key=lambda row: row[2], reverse=True)


def _newest_news(db) -> datetime | None:
    from sqlalchemy import func, select
    from .agent_chat_models import NewsItem
    value = db.execute(select(func.max(NewsItem.fetched_at))).scalar()
    return _utc(value) if value else None


def _release_extras() -> dict:
    """Pending releases and how long the model still cools down (A1), both None when they cannot be read."""
    extras: dict = {"pending": None, "waiting_seconds": None}
    try:
        from . import release_figures
        extras["pending"] = len(release_figures.find_candidates())
    except Exception as exc:  # noqa: BLE001 - a missing table or database is "unknown", not an error page
        log.debug("system health: pending releases not read (%s)", type(exc).__name__)
    try:
        from . import release_figures
        with release_figures._MODEL_LOCK:
            if release_figures._MODEL.get("key") is not None:
                extras["waiting_seconds"] = max(0, int(release_figures._MODEL["until"] - release_figures._clock()))
    except Exception as exc:  # noqa: BLE001
        log.debug("system health: cooldown not read (%s)", type(exc).__name__)
    return extras


def build_health(owner: str, now: datetime | None = None, db_factory=None) -> dict:
    """The read-only aggregate.  Every area is read on its own, so one unreadable table leaves the others standing."""
    from .agent_chat_models import ModelCall
    from . import release_figures
    now = _utc(now or datetime.now(UTC))
    since = now - timedelta(days=LOOKBACK_DAYS)
    if db_factory is None:
        from .database import SessionLocal as db_factory
    areas: list[dict] = []

    def read(area_id: str, reader, **extra):
        try:
            with db_factory() as db:
                areas.append(_area(area_id, reader(db), now, **extra))
        except Exception as exc:  # noqa: BLE001
            log.debug("system health: %s not read (%s)", area_id, type(exc).__name__)
            areas.append({"id": area_id, "state": "unknown", "streak": 0, "since": None, "last_attempt_at": None, "last_ok_at": None,
                          "last_failure_at": None, "last_code": None, "ok_count": 0, "failure_count": 0, **extra})

    read("chat_model", lambda db: _ledger_rows(db, since, ModelCall.purpose == "chat", ModelCall.owner_hash == owner))
    read("release_figures", lambda db: _ledger_rows(db, since, ModelCall.job == release_figures.JOB), **_release_extras())
    read("news_model", lambda db: _ledger_rows(db, since, ModelCall.purpose == "news"))
    read("market_data", lambda db: _market_rows(db, since))
    _stale(areas, "market_data", now, timedelta(days=MARKET_STALE_DAYS))
    try:
        with db_factory() as db:
            newest = _newest_news(db)
        feed = {"id": "news_feed", "state": "idle", "streak": 0, "since": None, "last_attempt_at": None, "last_ok_at": _iso(newest),
                "last_failure_at": None, "last_code": None, "ok_count": 0, "failure_count": 0}
        if newest:
            feed["state"] = "stale" if now - newest > timedelta(hours=NEWS_STALE_HOURS) else "ok"
            feed["last_attempt_at"] = _iso(newest)
    except Exception as exc:  # noqa: BLE001
        log.debug("system health: news feed not read (%s)", type(exc).__name__)
        feed = {"id": "news_feed", "state": "unknown", "streak": 0, "since": None, "last_attempt_at": None, "last_ok_at": None,
                "last_failure_at": None, "last_code": None, "ok_count": 0, "failure_count": 0}
    areas.append(feed)
    for area_id, channel in DELIVERY_CHANNELS:
        read(area_id, lambda db, channel=channel: _delivery_rows(db, since, owner, channel))
    states = {area["state"] for area in areas}
    overall = "failing" if "failing" in states else "degraded" if states & {"degraded", "stale"} else "ok" if states & {"ok", "recovered"} else "idle"
    return {"checked_at": now.isoformat(), "overall": overall, "areas": areas, "capabilities": _capabilities(owner, now, db_factory)}


def _capabilities(owner: str, now: datetime, db_factory) -> list[dict]:
    """The owner's capability items (``health_capabilities``); they do not move ``overall``.  An empty list means they could not be read."""
    try:
        from . import health_capabilities
        return health_capabilities.collect(owner, now, db_factory)
    except Exception as exc:  # noqa: BLE001
        log.debug("system health: capabilities not read (%s)", type(exc).__name__)
        return []


def _stale(areas: list[dict], area_id: str, now: datetime, age: timedelta) -> None:
    """A market-data area whose newest finished run is old is ``stale``, unless it is failing."""
    for area in areas:
        if area["id"] == area_id and area["state"] in {"ok", "recovered"} and area["last_ok_at"]:
            if now - datetime.fromisoformat(area["last_ok_at"]) > age:
                area["state"] = "stale"


@router.get("")
def get_system_health(x_chat_session: str | None = Header(default=None)):
    """Owner only (a guest or no session: 403 ``owner_only``).  Every GET passes the public middleware, so the check is this handler's own."""
    from .agent_chat_store import owner_hash
    credential = _owner_only(x_chat_session)
    return build_health(owner_hash(credential))
