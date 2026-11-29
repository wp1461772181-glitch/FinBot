"""The owner's backstage: endpoints over what the assistant did (answers and their courses, model-call usage, confirmation cards,
the outbox, the duty log, the changes to his memory).

Every route answers 403 ``owner_only`` to anyone but the owner (the same check as the other owner pages).  Every route is a GET and
writes nothing, except ``POST /backstage/feedback``: the owner's 「有用／没用」 on a duty or brief message (``alert_feedback``).
The 回答 tab also shows his 「好／不好」 on each answer (``answer_feedback``, written from the chat page and the kernel, not here).
Stored records come in two shapes (the kernel's turn, the old engine's) and some are null or damaged; every reader below
takes what it finds and shows what it can.  A card's button value (``confirm:``, ``authorize:``, ``change:``, ``reply:``,
``cancel:``) never leaves this module: the detail and the lists strip any that a stored record carries.

Days in the usage totals are UTC: the app has no timezone setting for the owner (``agent_telegram.CAP_TIMEZONE`` is the daily
message cap's own constant, not his setting), and the response says so.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.routing import APIRoute
from sqlalchemy import String, Text, and_, case, cast, exists, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import aliased

from .kernel.lazy import effective_name
from . import alert_feedback, answer_feedback, channels, memory_events, quality_review
from .agent_chat_models import AgentBot, AgentConversation, AgentConversationTitle, AgentMessage, ModelCall
from .agent_chat_store import owner_hash as hash_of
from .agent_workflow.models import AgentConsent
from .database import SessionLocal
from .duty_log import DECISIONS, DUTY_TITLE, OUTCOMES, DutyLog
from .model_usage import missing_price



class _NoStoreRoute(APIRoute):
    """Every response of the backstage (answers, refusals and validation errors too) is marked ``Cache-Control: no-store``."""

    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                response = await original(request)
            except HTTPException as exc:
                exc.headers = {**(exc.headers or {}), "Cache-Control": "no-store"}
                raise
            except RequestValidationError as exc:
                response = await request_validation_exception_handler(request, exc)
            response.headers["Cache-Control"] = "no-store"
            return response
        return handler


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/backstage", tags=["backstage"], route_class=_NoStoreRoute)

STATUSES = ("failed", "cancelled", "succeeded", "waiting_for_input", "incomplete")
MIN_DAY, MAX_DAY = date(2000, 1, 1), date(2100, 12, 31)
GROUPS = ("day", "model", "bot", "purpose")
PREVIEW_CHARS = 200
PENDING_WINDOW = timedelta(minutes=2)       # a turn that ended less than this ago may still have ledger rows on their way
MAX_LIMIT = 200
MAX_DAYS = 400
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_BUTTON = re.compile(r"\b(?:confirm|authorize|change|reply|cancel):[A-Za-z0-9_\-]{16,}(?::[A-Za-z0-9_\-]*)*")
_SECRET_KEYS = {"identity_credential", "api_key", "authorization", "token", "capability", "secret", "password", "bearer"}
_TITLE_KEYS = ("title", "headline", "label", "name", "symbol")
_TRACE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MAX_PARSE = 2_000_000


def _owner(x_chat_session: str | None) -> str:
    from .agent_chat_stream import _owner_only
    return hash_of(_owner_only(x_chat_session))


# --- small readers ------------------------------------------------------------------------------------------------

def scrub(value):
    """``value`` with every card button value replaced and every credential-named key dropped, however deep."""
    if isinstance(value, str):
        return _BUTTON.sub("[已移除]", value)
    if isinstance(value, dict):
        return {key: scrub(item) for key, item in value.items() if str(key).lower() not in _SECRET_KEYS}
    if isinstance(value, (list, tuple)):
        return [scrub(item) for item in value]
    return value


def _record(value) -> dict:
    """A stored message's ``tool_calls`` as a dict: whatever else is stored there (null, text, a list) is no record."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value) -> list:
    return value if isinstance(value, list) else []


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _answered(db, conversation_id, record) -> list[dict]:
    """The messages the answer says it answered, in its own order, each as 「回答了：…」 (the first 60 characters of the question)."""
    from .agent_context import reply_quote
    wanted = []
    for item in _list(record.get("reply_to")):
        try:
            wanted.append(uuid.UUID(str(item)))
        except ValueError:
            continue
    if not wanted:
        return []
    rows = {row.id: row.content for row in db.scalars(select(AgentMessage).where(AgentMessage.conversation_id == conversation_id,
                                                                                  AgentMessage.id.in_(wanted)))}
    return [{"message_id": str(i), "text": _question(reply_quote(rows[i])), "label": f"回答了：{_question(reply_quote(rows[i]))}"} for i in wanted if i in rows]


def _iso(value):
    return value.isoformat() if value is not None else None


def _question(text) -> str:
    """The user's line of a turn.  A press on a card is stored as its button value: shown as what it was, never as the value."""
    text = text or ""
    if text.startswith("reply:"):
        return text[len("reply:"):]
    if re.match(r"(?:confirm|authorize|change|cancel):", text):
        return "（卡片按钮）"
    return scrub(text)


def _cursor(created_at, identity) -> str:
    return f"{(created_at.astimezone(UTC) - _EPOCH) // timedelta(microseconds=1)}.{identity}"


def _parse_cursor(value):
    if not value:
        return None
    try:
        micros, identity = value.split(".", 1)
        return _EPOCH + timedelta(microseconds=int(micros)), uuid.UUID(identity)
    except (ValueError, OverflowError):
        raise HTTPException(400, "invalid_before") from None


def _uuid_or_400(value, code):
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise HTTPException(400, code) from None


def _bot_names(db, owner) -> dict:
    return {str(row.id): row.name for row in db.scalars(select(AgentBot).where(AgentBot.owner_hash == owner))}


def is_tool_round(row) -> bool:
    """A stored tool round (the kernel and the old engine store each one as an assistant row with ``calls``, no text and no ``audit``):
    never an answer.  A turn whose last assistant row is one stopped there."""
    record = _record(row.tool_calls)
    return (row.status == "complete" and not (row.content or "").strip() and isinstance(record.get("calls"), list)
            and "audit" not in record)


def derive_status(message_status, terminal) -> str:
    """The turn's outcome from the message's own status and the kernel's ``terminal_status`` (failed beats cancelled beats waiting)."""
    if message_status == "failed" or terminal == "failed":
        return "failed"
    if message_status == "cancelled":
        return "cancelled"
    return "waiting_for_input" if terminal == "waiting_for_input" else "succeeded"


def _engine(record) -> str:
    return "v2" if record.get("route") == "K" else "v1"


def _tier(record):
    return _dict(record.get("audit")).get("tier") or record.get("tier")


def _total_ms(record):
    given = _number(record.get("thinking_ms"))
    if given is not None:
        return round(given)
    lines = [_number(_dict(call).get("ms")) for call in _list(_dict(record.get("audit")).get("calls"))]
    lines = [value for value in lines if value is not None]
    return round(sum(lines)) if lines else None


def _percentile(values, fraction):
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


# --- answers: list -------------------------------------------------------------------------------------------------

def _jsonb(alias):
    """``alias.tool_calls`` as jsonb.  A stored NUL escape is legal JSON but not jsonb: it is swapped for a space of the same length
    first (the swap keeps every other escape valid), so one such row cannot make a list fail."""
    return cast(func.replace(cast(alias.tool_calls, Text), "\\u0000", "\\u0020"), JSONB)


def _json_text(alias, *path):
    """A text field of ``alias.tool_calls`` by path: NULL for a record that is null, text, a list or lacks the field (never an error)."""
    return func.jsonb_extract_path_text(_jsonb(alias), *path)


def _incomplete_clause(F):
    """The turn has no final assistant row, or its last assistant row is a tool round."""
    calls = func.jsonb_typeof(func.jsonb_extract_path(_jsonb(F), "calls"))
    return or_(F.id.is_(None), and_(F.status == "complete", func.btrim(func.coalesce(F.content, "")) == "", calls == "array",
                                    func.jsonb_extract_path(_jsonb(F), "audit").is_(None)))


def _status_clause(F, status):
    own, terminal = F.status, func.coalesce(_json_text(F, "audit", "terminal_status"), "")
    incomplete = _incomplete_clause(F)
    if status == "incomplete":
        return incomplete
    if status == "failed":
        return and_(~incomplete, or_(own == "failed", terminal == "failed"))
    if status == "cancelled":
        return and_(~incomplete, own == "cancelled", terminal != "failed")
    if status == "waiting_for_input":
        return and_(~incomplete, own.notin_(("failed", "cancelled")), terminal == "waiting_for_input")
    return and_(~incomplete, own.notin_(("failed", "cancelled")), terminal.notin_(("failed", "waiting_for_input")))


def _like(text):
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _ledger_by_turn(db, turn_ids) -> dict:
    """Per turn: calls, tokens, cache, how many calls have no price, and the models' names, from the ledger."""
    if not turn_ids:
        return {}
    L = ModelCall
    totals = db.execute(select(
        L.turn_id, func.count(), func.sum(L.input_tokens + L.output_tokens + L.cache_read_tokens + L.cache_write_tokens),
        func.sum(L.cache_read_tokens), func.sum(L.cache_write_tokens), func.count().filter(L.cost_usd.is_(None)),
        func.sum(L.cost_usd), func.count().filter(L.ok.is_(True), L.purpose == "chat")).where(L.turn_id.in_(turn_ids)).group_by(L.turn_id)).all()
    names = {}
    for turn_id, name in db.execute(select(L.turn_id, func.coalesce(L.catalog_name, L.model)).where(L.turn_id.in_(turn_ids))
                                    .group_by(L.turn_id, func.coalesce(L.catalog_name, L.model)).order_by(func.min(L.created_at))):
        names.setdefault(turn_id, []).append(name)
    # What keeps a turn's unpriced calls unpriced: the catalog entry each one ran under, and whether it used cache tokens.
    lacking = {}
    for turn_id, name, read, write in db.execute(select(L.turn_id, L.catalog_name, func.bool_or(L.cache_read_tokens > 0), func.bool_or(L.cache_write_tokens > 0))
                                                 .where(L.turn_id.in_(turn_ids), L.cost_usd.is_(None)).group_by(L.turn_id, L.catalog_name)):
        lacking.setdefault(turn_id, []).append((name, bool(read), bool(write)))
    return {row[0]: {"calls": row[1], "tokens": int(row[2] or 0), "cache_read": int(row[3] or 0), "cache_write": int(row[4] or 0),
                     "unpriced": row[5], "cost": row[6], "ok_chat_calls": row[7], "models": names.get(row[0], []),
                     "lacking": lacking.get(row[0], [])} for row in totals}


def _missing_names(lacking) -> list:
    """The catalog prices (input, output, cache_read, cache_write) whose absence keeps these calls unpriced, as the entries are now."""
    lacking = list(lacking)
    if not lacking:
        return []
    from . import agent_model_catalog as catalog
    try:
        by_name = {item["name"]: item for item in catalog.entries()[0]}
    except Exception:  # noqa: BLE001 - a catalog that cannot be read leaves the names out; the state still says unpriced
        by_name = {}
    found = set()
    for name, read, write in lacking:
        found |= _missing_prices(by_name.get(name), read, write)
    return sorted(found)


def _aware(value):
    return value if value is None or value.tzinfo else value.replace(tzinfo=UTC)


def cost_state(*, calls, ok_chat, expected, unpriced, ended_at, now, incomplete=False) -> str:
    """``pending`` (the turn ended under two minutes ago and its ledger rows may still be on their way: fewer chat rows than the audit counted, or
    a turn that never finished and so has no count to check), ``none`` (no model call), ``unrecorded`` (the audit counted calls and the ledger has
    fewer rows for good: history from before the ledger, or lost rows; nothing says a price was missing), ``unpriced`` (the ledger rows are all
    there and some call has no price), else ``priced``."""
    ended = _aware(ended_at)
    recent = ended is not None and now - ended < PENDING_WINDOW
    if recent and (incomplete or ok_chat < expected):
        return "pending"
    if not calls and not expected:
        return "none"
    if ok_chat < expected:
        return "unrecorded"
    return "unpriced" if unpriced else "priced"


def _expected_chat_calls(audit: dict, audit_calls: list) -> int:
    """How many ``chat`` ledger rows the turn should have: the audit's model calls less the helpers' (those are ``helper`` rows)."""
    total = _number(audit.get("model_calls")) or len(audit_calls)
    helped = sum(_number(_dict(item).get("model_calls")) or 0 for item in _list(audit.get("helpers")))
    return max(0, total - helped)


def _helpers(audit: dict) -> list[dict]:
    """The turn's helpers, one line each: the model, how many steps, which tools, whether it finished, how long."""
    lines = []
    for item in _list(audit.get("helpers")):
        item = _dict(item)
        if not item:
            continue
        lines.append({"call_id": scrub(item.get("call_id")), "model": scrub(item.get("model")), "steps": _number(item.get("steps")),
                      "model_calls": _number(item.get("model_calls")), "tokens": _number(item.get("token_usage")), "complete": item.get("complete"),
                      "seconds": _number(item.get("seconds")), "tools": [scrub(name) for name in _list(item.get("tools")) if isinstance(name, str)]})
    return lines


def _flagged(found: dict) -> list[dict]:
    """The flagged lines of a stored check, each ``{"line", "values"}``; what is damaged is left out."""
    lines = []
    for item in map(_dict, _list(found.get("flagged"))):
        if isinstance(item.get("line"), str) and item["line"].strip():
            lines.append({"line": scrub(item["line"])[:PREVIEW_CHARS],
                          "values": [scrub(value) for value in _list(item.get("values")) if isinstance(value, str) and value]})
    return lines


def reconcile_state(record) -> str | None:
    """The 5d-1 figure check of an answer: ``flagged`` (a line no source of the turn holds), ``clean``, ``error``, or None (not checked)."""
    found = _dict(record.get("reconciliation"))
    if not found:
        return None
    if found.get("error"):
        return "error"
    # The same test as the list filter (_reconcile_flagged_clause): a non-empty list.
    return "flagged" if _list(found.get("flagged")) else "clean"


def _reconciliation(record) -> dict | None:
    """The detail's view of the figure check: how many figures, the flagged lines with their values, or the error; None when not checked."""
    state = reconcile_state(record)
    if state is None:
        return None
    found = _dict(record.get("reconciliation"))
    return {"state": state, "figures": _number(found.get("figures")), "flagged": _flagged(found),
            "error": scrub(found.get("error")) if isinstance(found.get("error"), str) else None}


def _reconcile_flagged_clause(F):
    """The final row's check has at least one flagged line (``reconciliation.flagged`` is a non-empty list)."""
    flagged = func.jsonb_extract_path(_jsonb(F), "reconciliation", "flagged")
    return case((func.jsonb_typeof(flagged) == "array", func.jsonb_array_length(flagged)), else_=0) > 0


def _list_item(asked, final, bot_id, ledger, bots, now, source="chat") -> dict:
    """One turn: ``asked`` is its user row, ``final`` its last assistant row (None when there is none).  A tool round is not an answer:
    a turn that stopped at one (or never got one) is ``incomplete`` and its item carries the question's id."""
    incomplete = final is None or is_tool_round(final)
    record = {} if incomplete else _record(final.tool_calls)
    audit = _dict(record.get("audit"))
    audit_calls = [_dict(call) for call in _list(audit.get("calls"))]
    expected = _expected_chat_calls(audit, audit_calls)
    if ledger:
        calls, tokens = ledger["calls"], {"total": ledger["tokens"], "cache_read": ledger["cache_read"], "cache_write": ledger["cache_write"]}
        models = ledger["models"]
        # Rows are written a moment after the turn: a cost is the turn's only when every call it made has landed and has a price.
        cost = ledger["cost"] if not ledger["unpriced"] and ledger["ok_chat_calls"] >= expected else None
        state = cost_state(calls=calls, ok_chat=ledger["ok_chat_calls"], expected=expected, unpriced=ledger["unpriced"],
                           ended_at=(final or asked).created_at, now=now, incomplete=incomplete)
        missing = _missing_names(ledger["lacking"]) if state == "unpriced" else []
    else:
        calls = expected
        tokens = {"total": _number(audit.get("token_usage")) or 0, "cache_read": _number(audit.get("cache_read_tokens")) or 0,
                  "cache_write": _number(audit.get("cache_write_tokens")) or 0}
        models = list(dict.fromkeys(str(call["model"]) for call in audit_calls if call.get("model")))
        cost = None
        state = cost_state(calls=0, ok_chat=0, expected=expected, unpriced=0, ended_at=(final or asked).created_at, now=now, incomplete=incomplete)
        missing = []
    writes = [_dict(item).get("outcome") for item in _list(audit.get("writes")) if _dict(item).get("outcome")]
    shown = asked if incomplete else final
    return {"message_id": str(shown.id), "conversation_id": str(asked.conversation_id), "source": source, "bot_id": str(bot_id) if bot_id else None,
            "bot_name": bots.get(str(bot_id)) if bot_id else None, "created_at": _iso(shown.created_at),
            "question": _question(asked.content)[:PREVIEW_CHARS], "answer": "" if incomplete else scrub(final.content or "")[:PREVIEW_CHARS],
            "engine": None if incomplete else _engine(record),
            "status": "incomplete" if incomplete else derive_status(final.status, audit.get("terminal_status")),
            "tier": _tier(record), "models": scrub(models), "total_ms": _total_ms(record), "model_calls": calls, "tokens": tokens,
            "cost_usd": cost, "cost_state": state, "missing_prices": missing,
            "tool_count": _number(audit.get("tool_calls")) if _number(audit.get("tool_calls")) is not None else len(_list(record.get("tool_trace"))),
            "write_outcomes": writes, "write_outcome": audit.get("write_outcome"),
            "reconcile": None if incomplete else reconcile_state(record)}


@router.get("/answers")
def answers(x_chat_session: str | None = Header(default=None), bot_id: str | None = None,
            engine: str | None = Query(default=None), status: str | None = None, tier: str | None = None, slow: int = 0,
            source: str | None = Query(default=None), reconcile: str | None = Query(default=None),
            feedback: str | None = Query(default=None),
            q: str | None = Query(default=None, max_length=100), before: str | None = None,
            limit: int = Query(default=50, ge=1, le=MAX_LIMIT)):
    """The owner's turns, newest question first: one item per turn, from its stored rows and the model-call ledger.  A turn with no
    final assistant row (or only tool rounds) is ``incomplete``.  ``reconcile=flagged`` keeps the answers whose figure check (5d-1)
    found a line no source of the turn holds; ``feedback=bad`` the answers he marked 「不好」 (5d-3a).  Each item's ``feedback`` is his
    verdict on the answer (``good``, ``bad`` or null)."""
    owner = _owner(x_chat_session)
    if (engine not in (None, "v1", "v2") or (status is not None and status not in STATUSES) or source not in (None, "chat", "duty")
            or reconcile not in (None, "flagged") or feedback not in (None, "bad")):
        raise HTTPException(400, "invalid_filter")
    bot = _uuid_or_400(bot_id, "invalid_bot_id") if bot_id else None
    cursor = _parse_cursor(before)
    M, C, F = AgentMessage, AgentConversation, aliased(AgentMessage)
    later, earlier = aliased(AgentMessage), aliased(AgentMessage)
    last_assistant = (select(later.id).where(later.turn_id == M.turn_id, later.conversation_id == M.conversation_id,
                                             later.role == "assistant").order_by(later.sequence.desc()).limit(1).correlate(M).scalar_subquery())
    # The wake turns (kernel.wake) live in one hidden, archived conversation of the owner's, titled DUTY_TITLE: the list leaves them out unless asked.
    is_duty = and_(C.archived_at.is_not(None), exists().where(AgentConversationTitle.conversation_id == C.id, AgentConversationTitle.title == DUTY_TITLE))
    query = (select(M, F, C.bot_id, is_duty).select_from(M).join(C, C.id == M.conversation_id).outerjoin(F, F.id == last_assistant)
             .where(C.owner_hash == owner, M.role == "user",
                    ~exists().where(earlier.turn_id == M.turn_id, earlier.conversation_id == M.conversation_id, earlier.role == "user",
                                    earlier.sequence < M.sequence)))
    query = query.where(is_duty if source == "duty" else ~is_duty)
    if bot:
        query = query.where(C.bot_id == bot)
    if engine:
        route = func.coalesce(_json_text(F, "route"), "")
        query = query.where(route == "K" if engine == "v2" else route != "K", ~_incomplete_clause(F))
    if status:
        query = query.where(_status_clause(F, status))
    if tier:
        query = query.where(func.coalesce(_json_text(F, "audit", "tier"), _json_text(F, "tier")) == tier)
    if reconcile:
        query = query.where(~_incomplete_clause(F), _reconcile_flagged_clause(F))
    if feedback:
        AF = answer_feedback.AnswerFeedback
        query = query.where(exists().where(AF.owner_hash == owner, AF.message_id == F.id, AF.verdict == feedback))
    if q and q.strip():
        pattern = _like(q.strip())
        query = query.where(or_(M.content.ilike(pattern, escape="\\"), F.content.ilike(pattern, escape="\\")))
    if cursor:
        query = query.where(tuple_(M.created_at, M.id) < tuple_(cursor[0], cursor[1]))
    now = datetime.now(UTC)
    with SessionLocal() as db:
        rows = db.execute(query.order_by(M.created_at.desc(), M.id.desc()).limit(limit + 1)).all()
        more, rows = len(rows) > limit, rows[:limit]
        ledger = _ledger_by_turn(db, [row[0].turn_id for row in rows])
        bots = _bot_names(db, owner)
        items = [_list_item(asked, final, bot_of, ledger.get(asked.turn_id), bots, now, "duty" if duty else "chat") for asked, final, bot_of, duty in rows]
        next_before = _cursor(rows[-1][0].created_at, rows[-1][0].id) if more else None
    # His 「好／不好」 on each answer (an incomplete turn has no answer to rate: its item carries the question's id, which has none).
    try:
        given = answer_feedback.of(owner, [item["message_id"] for item in items if item["status"] != "incomplete"])
    except Exception:  # noqa: BLE001 - his verdicts are a column of the list, not a reason to fail it
        logger.warning("answer feedback unreadable for the answers list", exc_info=True)
        given = {}
    for item in items:
        item["feedback"] = (given.get(item["message_id"]) or {}).get("verdict") if item["status"] != "incomplete" else None
    threshold = None
    if slow:
        timed = [item["total_ms"] for item in items if item["total_ms"] is not None]
        threshold = _percentile(timed, 0.9) if timed else None
        items = [item for item in items if threshold is not None and item["total_ms"] is not None and item["total_ms"] > threshold]
    return {"items": items, "next_before": next_before, "slow_threshold_ms": threshold,
            "slow_rule": "total_ms above the p90 of the turns in this page's window" if slow else None}


# --- answers: detail -------------------------------------------------------------------------------------------------

def _row_titles(rows) -> list:
    titles = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        for key in _TITLE_KEYS:
            if isinstance(row.get(key), str) and row[key].strip():
                titles.append(scrub(row[key])[:120])
                break
        if len(titles) == 3:
            break
    return titles


def _result_summary(content, traced) -> dict | None:
    """ok, error code, row count and the first rows' titles of one tool call, from its stored result (else from the trace)."""
    parsed = None
    if isinstance(content, str) and len(content) <= _MAX_PARSE:
        try:
            parsed = json.loads(content)
        except ValueError:
            parsed = None
    if isinstance(parsed, dict):
        data = parsed.get("data")
        return {"ok": parsed.get("ok"), "error_code": parsed.get("error_code") if isinstance(parsed.get("error_code"), str) else None,
                "count": len(data) if isinstance(data, list) else None, "row_titles": _row_titles(data) if isinstance(data, list) else []}
    if isinstance(traced, dict):
        return {"ok": traced.get("ok"), "error_code": traced.get("error_code"), "count": traced.get("count"), "row_titles": []}
    return None


def _tool_calls(turn_rows, record) -> list:
    traced = {_dict(item).get("call_id"): _dict(item) for item in _list(record.get("tool_trace"))}
    results = {row.tool_call_id: row.content for row in turn_rows if row.role == "tool"}
    found = []
    for row in turn_rows:
        if row.role != "assistant":
            continue
        for call in _list(_record(row.tool_calls).get("calls")):
            call = _dict(call)
            function = _dict(call.get("function"))
            raw = function.get("arguments")
            try:
                arguments = json.loads(raw) if isinstance(raw, str) else raw
            except ValueError:
                arguments = None
            if arguments is None and isinstance(raw, str):
                arguments = {"_raw": scrub(raw)[:500]}
            call_id = call.get("id")
            result = _result_summary(results.get(call_id), _dict(traced.get(call_id)).get("result"))
            ok = result.get("ok") if result else None
            found.append({"call_id": call_id, "name": effective_name(function) or call.get("name"), "arguments": scrub(arguments or {}),
                          "status": "unfinished" if result is None else "complete" if ok is True else "failed" if ok is False else "complete",
                          "result": result})
    return found


def _call_line(*, tier, model, catalog_name, purpose, ms, tokens, attempt, ok, error, cost, at, recorded=True, images=None) -> dict:
    """One model call.  ``recorded`` is whether the ledger has a row for it: a call shown from the audit has none (its price is unknown, not missing).
    ``images``: the pictures it sent (files plan step 4), so a call that cost more because of them is told apart."""
    return {"recorded": recorded, "tier": tier, "model": model, "catalog_name": catalog_name, "purpose": purpose, "ms": ms, "tokens": tokens,
            "attempt": attempt, "ok": ok, "error": error, "cost_usd": cost, "priced": cost is not None, "at": at, "images": images or 0}


def _model_calls(db, turn_id, record):
    """(lines, source, rows): the ledger's rows of the turn when they are all there, else the audit's lines; ``rows`` are all the ledger has."""
    audit_calls = [_dict(call) for call in _list(_dict(record.get("audit")).get("calls"))]
    rows = list(db.scalars(select(ModelCall).where(ModelCall.turn_id == turn_id).order_by(ModelCall.created_at, ModelCall.id)))
    chat_ok = [row for row in rows if row.purpose == "chat" and row.ok]
    if rows and (not audit_calls or len(chat_ok) >= len(audit_calls)):
        tiers = {row.id: _dict(call).get("tier") for row, call in zip(chat_ok, audit_calls, strict=False)} if len(chat_ok) == len(audit_calls) else {}
        lines = [_call_line(tier=tiers.get(row.id), model=row.model, catalog_name=row.catalog_name, purpose=row.purpose, ms=row.ms,
                            tokens={"input": row.input_tokens, "output": row.output_tokens, "cache_read": row.cache_read_tokens,
                                    "cache_write": row.cache_write_tokens,
                                    "total": row.input_tokens + row.output_tokens + row.cache_read_tokens + row.cache_write_tokens},
                            attempt=row.attempt, ok=row.ok, error=row.error, cost=row.cost_usd, at=_iso(row.created_at),
                            images=getattr(row, "images", None)) for row in rows]
        return lines, "ledger", rows
    if audit_calls:
        return [_call_line(tier=call.get("tier"), model=call.get("model"), catalog_name=None, purpose="chat", ms=call.get("ms"),
                           tokens={"input": None, "output": None, "cache_read": call.get("cache_read"), "cache_write": call.get("cache_write"),
                                   "total": call.get("tokens")}, attempt=None, ok=None, error=None, cost=None, at=None, recorded=False)
                for call in audit_calls], "audit", rows
    return [], "none", rows


def _model_positions(source, rows, audit_calls) -> dict:
    """Which entry of ``model_calls`` each of the audit's calls (the kernel timeline's ``call`` index) is: by order among the chat rows that
    succeeded, when they are as many as the audit's lines (the same match that gives a row its tier); by position when the lines are shown."""
    if source == "audit":
        return {i: i for i in range(len(audit_calls))}
    if source != "ledger" or not audit_calls:
        return {}
    chat_ok = [position for position, row in enumerate(rows) if row.purpose == "chat" and row.ok]
    return dict(enumerate(chat_ok)) if len(chat_ok) == len(audit_calls) else {}


def _event(kind, at_ms=None, step=None, **ref) -> dict:
    return {"kind": kind, "at_ms": at_ms, "step": step, **ref}


def _events(record, narration, model_count, positions, tool_calls) -> tuple[bool, list]:
    """The detail's events in the order they happened, as references into ``narration``, ``model_calls`` and ``tool_calls``.

    With the kernel's ``audit.timeline`` they are interleaved by it (``ordered`` true; entries that do not point at anything are dropped; a
    failed attempt, which the timeline does not know, sits before the call that followed it, and rows after the last call go last).  Without it
    (an older record, or a damaged one) they keep the kind order: narration, model calls, tool calls."""
    ids = [call.get("call_id") for call in tool_calls if isinstance(call.get("call_id"), str)]
    taken = set()
    def number(value):
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
    ordered, placed, mapped = [], set(), set(positions.values())
    for entry in _list(_dict(record.get("audit")).get("timeline")):
        entry = _dict(entry)
        kind, at_ms, step = entry.get("kind"), number(entry.get("at_ms")), number(entry.get("step"))
        index, call_id = number(entry.get("index")), entry.get("call_id")
        if at_ms is None or not isinstance(kind, str) or (call_id is not None and not isinstance(call_id, str)):
            continue
        if kind == "say" and index is not None and index < len(narration) and ("say", index) not in taken:
            taken.add(("say", index))
            ordered.append(_event("narration", at_ms, step, index=index))
        elif kind == "call" and index in positions and positions[index] not in placed:
            position = positions[index]
            for earlier in range(position):         # attempts the timeline does not know come before the call that followed them
                if earlier not in mapped and earlier not in placed and earlier < model_count:
                    placed.add(earlier)
                    ordered.append(_event("model_call", index=earlier))
            placed.add(position)
            ordered.append(_event("model_call", at_ms, step, index=position))
        elif kind in ("tool", "tool_done") and call_id in ids and (kind, call_id) not in taken:
            taken.add((kind, call_id))
            ordered.append(_event("tool_call" if kind == "tool" else "tool_done", at_ms, step, call_id=call_id))
    if not ordered:
        return False, [*(_event("narration", index=i) for i in range(len(narration))), *(_event("model_call", index=i) for i in range(model_count)),
                       *(_event("tool_call", call_id=i) for i in ids if i is not None)]
    ordered += [_event("model_call", index=i) for i in range(model_count) if i not in placed]
    ordered += [_event("narration", index=i) for i in range(len(narration)) if ("say", i) not in taken]
    ordered += [_event("tool_call", call_id=i) for i in ids if i is not None and ("tool", i) not in taken]
    return True, ordered


def _kind(value) -> str:
    return value.split(":", 1)[0] if isinstance(value, str) and ":" in value else "other"


def _consent_item(row, now) -> dict:
    """One confirmation card as the owner saw it: never the capability hash, the payload digest or the operations' arguments."""
    from .kernel.act import tier_of
    expired = row.status == "proposed" and row.expires_at <= now
    result = _dict(row.result)
    outcomes = [{"ok": _dict(item).get("ok"), "error_code": _dict(item).get("error_code")} for item in _list(result.get("data"))]
    names = []
    for operation in _list(row.operations):
        name = _dict(operation).get("name")
        if isinstance(name, str):
            try:
                tier = tier_of(name)
            except Exception:  # noqa: BLE001 - an operation the kernel no longer knows has no tier to show
                tier = None
            names.append({"name": name, "tier": tier})
    display = _dict(row.display)
    return {"id": str(row.id), "conversation_id": row.conversation_id, "created_at": _iso(row.created_at), "expires_at": _iso(row.expires_at),
            "title": scrub(display.get("title")), "targets": scrub(_list(display.get("targets"))), "operations": names,
            "status": row.status, "expired": expired, "decided_at": _iso(row.decided_at),
            "result": {"ok": result.get("ok"), "status": result.get("status"), "outcomes": outcomes} if result else None}


def _card(db, owner, record, now) -> dict | None:
    stored = _dict(record.get("clarification"))
    if not stored:
        return None
    display = _dict(stored.get("display"))
    card = {"request_id": stored.get("request_id"), "reason": stored.get("reason"), "title": scrub(display.get("title")),
            "targets": scrub(_list(display.get("targets"))), "question": scrub(stored.get("question")),
            "choices": [{"label": scrub(_dict(choice).get("label")), "kind": _kind(_dict(choice).get("value"))}
                        for choice in _list(stored.get("choices"))], "consent": None}
    try:
        row = db.get(AgentConsent, uuid.UUID(str(stored.get("request_id"))))
    except ValueError:
        row = None
    if row is not None and row.owner_hash == owner:
        item = _consent_item(row, now)
        card["consent"] = {key: item[key] for key in ("status", "expired", "decided_at", "operations", "result")}
    return card


def _langfuse_url(record):
    from .observability import _config
    trace_id = _dict(record.get("audit")).get("trace_id") or record.get("trace_id")
    config = _config()
    if config is None or not isinstance(trace_id, str) or not _TRACE_ID.match(trace_id):
        return None
    return f"{config[2].rstrip('/')}/trace/{trace_id}"


@router.get("/answers/{message_id}")
def answer(message_id: str, x_chat_session: str | None = Header(default=None)):
    """The whole course of one turn in time order: the question, each model call, narration, checklist, each tool call, citations,
    write proposals and outcomes, the final answer.  The id is the one the list gives: the final answer's, or the question's when the
    turn has no final answer (the question's id of any turn opens it too).  An old-engine, damaged or unfinished turn shows what it has
    and says ``partial``."""
    owner = _owner(x_chat_session)
    try:
        identity = uuid.UUID(message_id)
    except ValueError:
        raise HTTPException(404, "not_found") from None
    now = datetime.now(UTC)
    with SessionLocal() as db:
        found = db.execute(select(AgentMessage, AgentConversation.bot_id).join(AgentConversation, AgentConversation.id == AgentMessage.conversation_id)
                           .where(AgentMessage.id == identity, AgentConversation.owner_hash == owner)).first()
        if found is None:
            raise HTTPException(404, "not_found")
        opened, bot_id = found
        turn_rows = list(db.scalars(select(AgentMessage).where(AgentMessage.turn_id == opened.turn_id,
                                                               AgentMessage.conversation_id == opened.conversation_id)
                                    .order_by(AgentMessage.sequence)))
        assistants = [row for row in turn_rows if row.role == "assistant"]
        final = assistants[-1] if assistants else None
        asked_row = next((row for row in turn_rows if row.role == "user"), None)
        # Only the turn's question or its last assistant row open it: an earlier tool round is not an answer.
        if opened.role not in ("user", "assistant") or (opened.role == "assistant" and opened is not final and opened.id != final.id):
            raise HTTPException(404, "not_found")
        incomplete = final is None or is_tool_round(final)
        record = {} if incomplete else _record(final.tool_calls)
        audit = _dict(record.get("audit"))
        calls, source, ledger_rows = _model_calls(db, opened.turn_id, record)
        card = _card(db, owner, record, now)
        answered = _answered(db, opened.conversation_id, record)
        bot_name = _bot_names(db, owner).get(str(bot_id)) if bot_id else None
        audit_calls = _list(audit.get("calls"))
        expected = _expected_chat_calls(audit, audit_calls)
        lacking = [(row.catalog_name, row.cache_read_tokens > 0, row.cache_write_tokens > 0) for row in ledger_rows if row.cost_usd is None]
        state = cost_state(calls=len(ledger_rows) or (expected if source == "audit" else 0), ok_chat=sum(1 for row in ledger_rows if row.purpose == "chat" and row.ok),
                           expected=expected, unpriced=len(lacking), ended_at=(final or opened).created_at, now=now, incomplete=incomplete)
        missing = _missing_names(lacking) if state == "unpriced" else []
        positions = _model_positions(source, ledger_rows, audit_calls)
    shown = asked_row if incomplete and asked_row is not None else final or opened
    engine = None if incomplete else _engine(record)
    try:
        given = None if incomplete else answer_feedback.of(owner, [str(final.id)]).get(str(final.id))
    except Exception:  # noqa: BLE001 - the detail still opens without his verdict
        logger.warning("answer feedback unreadable for an answer's detail", exc_info=True)
        given = None
    citations = [{"ordinal": item.get("ordinal"), "title": scrub(item.get("title")), "url": scrub(item.get("url")),
                  "source_type": item.get("source_type")} for item in map(_dict, _list(record.get("citations"))) if item]
    fallback = audit.get("fallback")
    narration = scrub([line for line in _list(record.get("narration")) if isinstance(line, str)])
    tool_calls = _tool_calls(turn_rows, record)
    ordered, events = _events(record, narration, len(calls), positions, tool_calls)
    return {"message_id": str(shown.id), "conversation_id": str(opened.conversation_id), "turn_id": str(opened.turn_id),
            "bot_id": str(bot_id) if bot_id else None, "bot_name": bot_name, "created_at": _iso(shown.created_at),
            "engine": engine, "partial": engine != "v2",
            "status": "incomplete" if incomplete else derive_status(final.status, audit.get("terminal_status")),
            "tier": _tier(record), "total_ms": _total_ms(record), "question": _question(asked_row.content if asked_row else ""),
            "model_calls": calls, "model_calls_source": source, "cost_state": state, "missing_prices": missing,
            "narration": narration, "ordered": ordered, "events": events,
            "checklist": scrub(_list(record.get("checklist"))), "tool_calls": tool_calls, "citations": citations,
            "answered": answered,
            "writes": scrub([item for item in _list(audit.get("writes")) if isinstance(item, dict)]),
            "write_outcome": audit.get("write_outcome"), "card": card, "answer": "" if incomplete else scrub(final.content or ""),
            "reconciliation": None if incomplete else _reconciliation(record),
            "feedback": {"verdict": given["verdict"], "reason": scrub(given["reason"]) if given["reason"] else None} if given else None,
            "backup_model": scrub(fallback) if isinstance(fallback, dict) else None, "helpers": _helpers(audit),
            "latest_known": [scrub(symbol) for symbol in _list(audit.get("latest_known"))[:6] if isinstance(symbol, str)], "langfuse_url": _langfuse_url(record)}


# --- usage ---------------------------------------------------------------------------------------------------------

def _aggregates():
    L = ModelCall
    return [func.count(), func.count().filter(L.ok.is_(False)), func.coalesce(func.sum(L.input_tokens), 0),
            func.coalesce(func.sum(L.output_tokens), 0), func.coalesce(func.sum(L.cache_read_tokens), 0),
            func.coalesce(func.sum(L.cache_write_tokens), 0), func.percentile_cont(0.5).within_group(L.ms),
            func.coalesce(func.sum(L.cost_usd), 0.0), func.count().filter(L.cost_usd.is_(None))]


NO_ENTRY = "no_entry"


def _usage_line(values, missing=()) -> dict:
    """``cost_usd`` sums the priced calls and is null when none was priced (never a made-up zero); ``missing_prices`` names the
    catalog prices (input, output, cache_read, cache_write) whose absence keeps this group's calls unpriced."""
    calls, failed, plain, output, read, write, p50, cost, unpriced = values
    return {"calls": calls, "failed_calls": failed, "tokens": {"input": int(plain), "output": int(output), "cache_read": int(read),
                                                                "cache_write": int(write)},
            "ms_p50": float(p50) if p50 is not None else None, "cost_usd": float(cost) if calls > unpriced else None,
            "unpriced_calls": unpriced, "missing_prices": sorted(missing)}


def _missing_prices(entry, cache_read, cache_write) -> set:
    """Every price of catalog ``entry`` that a call (with or without cache tokens) needs and lacks, as ``missing_price`` names them."""
    entry, found = dict(entry or {}), set()
    row = {"cache_read_tokens": 1 if cache_read else 0, "cache_write_tokens": 1 if cache_write else 0}
    while (name := missing_price(row, entry)) is not None and name not in found:
        found.add(name)
        entry[f"price_{name}"] = 0.0
    return found


def _day(value, code):
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise HTTPException(400, code) from None
    if not MIN_DAY <= day <= MAX_DAY:
        raise HTTPException(422, "invalid_range")
    return day


@router.get("/usage")
def usage(x_chat_session: str | None = Header(default=None), group: str = "day",
          from_: str | None = Query(default=None, alias="from"), to: str | None = None):
    """Model-call totals per day, model, bot or purpose over an inclusive range of UTC days (default: the last 30 days)."""
    owner = _owner(x_chat_session)
    if group not in GROUPS:
        raise HTTPException(400, "invalid_group")
    last = _day(to, "invalid_to") if to else datetime.now(UTC).date()
    first = _day(from_, "invalid_from") if from_ else last - timedelta(days=29)
    if first > last or (last - first).days >= MAX_DAYS:
        raise HTTPException(400, "invalid_range")
    L = ModelCall
    start = datetime(first.year, first.month, first.day, tzinfo=UTC)
    end = datetime(last.year, last.month, last.day, tzinfo=UTC) + timedelta(days=1)
    where = (L.created_at >= start, L.created_at < end, or_(L.owner_hash == owner, L.owner_hash.is_(None)))
    key = {"day": func.to_char(func.timezone("UTC", L.created_at), "YYYY-MM-DD"), "model": func.coalesce(L.catalog_name, L.model),
           "bot": func.coalesce(cast(L.bot_id, String), "none"), "purpose": L.purpose}[group]
    with SessionLocal() as db:
        total_row = db.execute(select(*_aggregates()).where(*where)).one()
        rows = db.execute(select(key, *_aggregates()).where(*where).group_by(key)).all()
        bots = _bot_names(db, owner) if group == "bot" else {}
        # What keeps the unpriced calls unpriced: per group, the catalog entry's prices as they are now.
        unpriced = db.execute(select(key, L.catalog_name, L.model, func.bool_or(L.cache_read_tokens > 0), func.bool_or(L.cache_write_tokens > 0))
                              .where(*where, L.cost_usd.is_(None)).group_by(key, L.catalog_name, L.model)).all()
        from . import agent_model_catalog as catalog
        by_name = {item["name"]: item for item in catalog.entries()[0]} if unpriced else {}
        from . import model_side_prices
        side = model_side_prices.as_entries(db, {m for _k, c, m, _r, _w in unpriced if c is None})
    missing, every = {}, set()
    for name, catalog_name, model, read, write in unpriced:
        # A call with no catalog entry (the model test before saving, the knowledge index's embedding) is priced under 「设置 → 模型 →
        # 其他调用的价格」 (11-29, section 8 item 5); until it is, it is named for what it is.
        if catalog_name is None:
            found = {NO_ENTRY} if model not in side else _missing_prices(side[model], read, write)
        else:
            found = _missing_prices(by_name.get(catalog_name), read, write)
        missing.setdefault(name if name is not None else "none", set()).update(found)
        every |= found
    totals = _usage_line(total_row, every)
    groups = []
    for row in rows:
        name = row[0] if row[0] is not None else "none"
        label = (bots.get(name) or name[:8]) if group == "bot" and name != "none" else "（无）" if group == "bot" else name
        groups.append({"key": name, "label": label, **_usage_line(row[1:], missing.get(name, ()))})
    groups.sort(key=(lambda g: g["key"]) if group == "day" else (lambda g: (-g["calls"], g["key"])))
    return {"from": first.isoformat(), "to": last.isoformat(), "group": group, "timezone": "UTC",
            "timezone_note": "No owner timezone is configured, so days are UTC days (00:00 to 24:00 UTC).",
            "totals": totals, "groups": groups}


# --- operations ----------------------------------------------------------------------------------------------------

@router.get("/operations")
def operations(x_chat_session: str | None = Header(default=None), limit: int = Query(default=50, ge=1, le=MAX_LIMIT),
               before: str | None = None):
    """Confirmation cards, newest first, with their state and result summary (never the hash, the digest or the arguments)."""
    owner = _owner(x_chat_session)
    cursor = _parse_cursor(before)
    A = AgentConsent
    query = select(A).where(A.owner_hash == owner)
    if cursor:
        query = query.where(tuple_(A.created_at, A.id) < tuple_(cursor[0], cursor[1]))
    now = datetime.now(UTC)
    with SessionLocal() as db:
        rows = list(db.scalars(query.order_by(A.created_at.desc(), A.id.desc()).limit(limit + 1)))
        more, rows = len(rows) > limit, rows[:limit]
        bots = _bot_names(db, owner)
        conversations = {}
        ids = set()
        for row in rows:
            try:
                ids.add(uuid.UUID(row.conversation_id))
            except ValueError:
                pass
        if ids:
            conversations = {str(c.id): c.bot_id for c in db.scalars(select(AgentConversation).where(AgentConversation.id.in_(ids),
                                                                                                       AgentConversation.owner_hash == owner))}
        items = []
        for row in rows:
            item = _consent_item(row, now)
            bot = conversations.get(row.conversation_id)
            items.append({**item, "bot_id": str(bot) if bot else None, "bot_name": bots.get(str(bot)) if bot else None})
        next_before = _cursor(rows[-1].created_at, rows[-1].id) if more else None
    return {"items": items, "next_before": next_before}


# --- deliveries ----------------------------------------------------------------------------------------------------

@router.get("/deliveries")
def deliveries(x_chat_session: str | None = Header(default=None), limit: int = Query(default=50, ge=1, le=MAX_LIMIT),
               before: str | None = None):
    """The outbox list ``channels.deliveries`` builds (proactive messages, newest first), with paging.  A duty or brief row also carries its
    group (its own id when it has none) and the owner's 「有用／没用」 on it (``feedback``: useful, not_useful or null)."""
    owner = _owner(x_chat_session)
    cursor = _parse_cursor(before)
    rows = channels.deliveries(owner, limit + 1, cursor)
    more, rows = len(rows) > limit, rows[:limit]
    next_before = _cursor(datetime.fromisoformat(rows[-1]["created_at"]), rows[-1]["id"]) if more else None
    rated = [row for row in rows if row["source"] in alert_feedback.SOURCES]
    for row in rated:
        row["group_id"] = row["group_id"] or row["id"]
    given = alert_feedback.verdicts(owner, "outbox", [row["group_id"] for row in rated])
    items = [{**row, "feedback": given.get(row["group_id"]) if row["source"] in alert_feedback.SOURCES else None} for row in rows]
    return {"items": items, "next_before": next_before}


FEEDBACK_KEYS = {"target", "target_id", "verdict"}


@router.post("/feedback")
async def feedback(request: Request, x_chat_session: str | None = Header(default=None)):
    """The owner's 「有用／没用」 on one duty or brief message: ``{"target": "outbox", "target_id": "<group id>", "verdict": "useful" |
    "not_useful"}``.  Anything else is 400 ``invalid_feedback``; a group that is not one of his duty or brief messages is 404.  Returns the row."""
    owner = _owner(x_chat_session)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "invalid_feedback") from None
    if not isinstance(body, dict) or set(body) != FEEDBACK_KEYS or body["target"] != "outbox" or body["verdict"] not in alert_feedback.VERDICTS:
        raise HTTPException(400, "invalid_feedback")
    try:
        group = alert_feedback.check_target("outbox", body["target_id"])
    except ValueError:
        raise HTTPException(400, "invalid_feedback") from None
    return await asyncio.to_thread(_record_feedback, owner, group, body["verdict"])


def _record_feedback(owner: str, group: str, verdict: str) -> dict:
    from .agent_chat_models import AgentTelegramMessage as T
    identity = uuid.UUID(group)
    with SessionLocal() as db:
        found = db.scalar(select(T.id).where(T.owner_hash == owner, T.source.in_(alert_feedback.SOURCES),
                                             or_(T.group_id == identity, and_(T.group_id.is_(None), T.id == identity))).limit(1))
    if found is None:
        raise HTTPException(404, "not_found")
    return alert_feedback.record(owner, "outbox", group, verdict, "web", **alert_feedback.describe(owner, "outbox", group))


# --- duty ----------------------------------------------------------------------------------------------------------

def _duty_cursor(created_at, identity) -> str:
    return f"{(created_at.astimezone(UTC) - _EPOCH) // timedelta(microseconds=1)}.{identity}"


def _parse_duty_cursor(value):
    if not value:
        return None
    try:
        micros, identity = value.split(".", 1)
        return _EPOCH + timedelta(microseconds=int(micros)), int(identity)
    except (ValueError, OverflowError):
        raise HTTPException(400, "invalid_before") from None


def _duty_item(row, opens) -> dict:
    event = _dict(row.event)
    text = event.get("text") if isinstance(event.get("text"), str) else ""
    return {"id": row.id, "created_at": _iso(row.created_at), "alert_id": row.alert_id, "symbol": scrub(event.get("symbol")) if isinstance(event.get("symbol"), str) else None,
            "kind": scrub(event.get("kind")) if isinstance(event.get("kind"), str) else None, "what": scrub(text.strip().split("\n", 1)[0]) if text.strip() else "",
            "mode": row.mode, "outcome": row.outcome, "decision": row.decision, "reason": scrub(row.reason), "message": scrub(row.message), "delivery": row.delivery,
            "turn_id": str(row.turn_id) if row.turn_id else None, "message_id": opens.get(row.turn_id), "ms": row.ms, "model_calls": row.model_calls}


@router.get("/duty")
def duty(x_chat_session: str | None = Header(default=None), decision: str | None = None, outcome: str | None = None,
         before: str | None = None, limit: int = Query(default=50, ge=1, le=MAX_LIMIT)):
    """Each time an alert woke the agent (``duty_log``), newest first: what the alert said, what it decided and why, the message when it
    told you, whether that went out.  ``mode`` is what ``FINBOT_DUTY_MODE`` says now.  ``message_id`` opens the wake turn in ``/answers/{id}``."""
    from .kernel import wake
    owner = _owner(x_chat_session)
    if (decision is not None and decision not in DECISIONS) or (outcome is not None and outcome not in OUTCOMES):
        raise HTTPException(400, "invalid_filter")
    cursor = _parse_duty_cursor(before)
    D = DutyLog
    query = select(D).where(D.owner_hash == owner)
    if decision:
        query = query.where(D.decision == decision)
    if outcome:
        query = query.where(D.outcome == outcome)
    if cursor:
        query = query.where(tuple_(D.created_at, D.id) < tuple_(cursor[0], cursor[1]))
    with SessionLocal() as db:
        rows = list(db.scalars(query.order_by(D.created_at.desc(), D.id.desc()).limit(limit + 1)))
        more, rows = len(rows) > limit, rows[:limit]
        turns = [row.turn_id for row in rows if row.turn_id]
        opens = {}
        if turns:
            for turn_id, message_id in db.execute(select(AgentMessage.turn_id, AgentMessage.id).join(AgentConversation, AgentConversation.id == AgentMessage.conversation_id)
                                                  .where(AgentMessage.turn_id.in_(turns), AgentMessage.role == "user", AgentConversation.owner_hash == owner)
                                                  .order_by(AgentMessage.sequence.desc())):
                opens[turn_id] = str(message_id)             # the earliest question of the turn wins (the order above is reversed)
        items = [_duty_item(row, opens) for row in rows]
        next_before = _duty_cursor(rows[-1].created_at, rows[-1].id) if more else None
    return {"mode": wake.mode(), "items": items, "next_before": next_before}


# --- memory changes ------------------------------------------------------------------------------------------------

def _layer_of(basis: dict, key: str, bots: dict):
    """A move's end (``basis.from_bot`` / ``to_bot``) as ``{"id", "name"}``: id null is the global layer, name null a bot that is gone."""
    if key not in basis:
        return None
    identity = basis.get(key)
    return {"id": identity, "name": bots.get(identity) if identity else None} if identity is None or isinstance(identity, str) else None


def _memory_item(event: dict, bots: dict) -> dict:
    """One change as the 「记忆变更」 tab shows it: what, who, the words (a deleted item's are gone), and what it rests on."""
    from .owner_views import display_name
    basis = _dict(event.get("basis"))
    bot, symbol = event.get("bot_id"), event.get("symbol")
    def text(value):
        return scrub(value) if isinstance(value, str) else None
    return {"id": event["id"], "at": event["at"], "target": event["target"], "action": event["action"], "by": event["by"],
            "text": text(event.get("text")), "before": text(event.get("before")), "reason": text(event.get("reason")),
            "bot": bots.get(bot) if bot else None, "bot_deleted": bool(bot) and bot not in bots, "symbol": symbol, "company": display_name(symbol) if symbol else None,
            "reconstructed": bool(event.get("reconstructed")), "quote": text(basis.get("quote")),
            "examples": scrub([item for item in _list(basis.get("examples")) if isinstance(item, dict)]),
            "conversation_id": text(basis.get("conversation_id")), "message_id": text(basis.get("message_id")),
            "run": text(basis.get("run")), "template": text(basis.get("template")),
            "from_bot": _layer_of(basis, "from_bot", bots), "to_bot": _layer_of(basis, "to_bot", bots)}


@router.get("/memory")
def memory(x_chat_session: str | None = Header(default=None), target: str | None = None, action: str | None = None, by: str | None = None,
           q: str | None = Query(default=None, max_length=100), before: str | None = None, limit: int = Query(default=50, ge=1, le=MAX_LIMIT)):
    """Every change to what the assistant keeps about the owner (his memory items and his views of companies), newest first: what was
    recorded, changed, archived, restored, confirmed or deleted, who did it (``by``) and its basis.  ``action`` takes one action or several
    joined by commas; ``q`` searches the text, an edit's old text and the reason.  Read-only (``memory_events``)."""
    owner = _owner(x_chat_session)
    actions = [part for part in action.split(",") if part] if action is not None else []
    if ((target is not None and target not in memory_events.TARGETS) or (by is not None and by not in memory_events.BYS)
            or (action is not None and (not actions or any(part not in memory_events.ACTIONS for part in actions)))):
        raise HTTPException(400, "invalid_filter")
    cursor = _parse_cursor(before)
    items, more = memory_events.page(owner, target=target, action=actions, by=by, q=q, before=cursor, limit=limit)
    with SessionLocal() as db:
        bots = _bot_names(db, owner)
        found = _conversations_of(db, owner, items)
    next_before = _cursor(datetime.fromisoformat(items[-1]["at"]), items[-1]["id"]) if more and items else None
    shown = [_memory_item(event, bots) for event in items]
    for item in shown:
        if not item["conversation_id"] and item["message_id"]:
            item["conversation_id"] = found.get(item["message_id"])
    return {"items": shown, "next_before": next_before}


def _conversations_of(db, owner, events) -> dict:
    """The conversation of each message a change names without its conversation (an item rebuilt from its row knows only his message), among
    the owner's own conversations: ``{message_id: conversation_id}``."""
    wanted = {_uuid_or_none(_dict(event.get("basis")).get("message_id")) for event in events
              if not _dict(event.get("basis")).get("conversation_id")} - {None}
    if not wanted:
        return {}
    rows = db.execute(select(AgentMessage.id, AgentMessage.conversation_id).join(AgentConversation, AgentConversation.id == AgentMessage.conversation_id)
                      .where(AgentMessage.id.in_(wanted), AgentConversation.owner_hash == owner)).all()
    return {str(message): str(conversation) for message, conversation in rows}


def _uuid_or_none(value):
    try:
        return uuid.UUID(str(value)) if value else None
    except (TypeError, ValueError):
        return None


# --- quality (5d-3b) -----------------------------------------------------------------------------------------------

QUALITY_WEEKS = 8
QUALITY_BAD = 20
RULER_RUNS = 50
RULER_FAILED = 20
_BEIJING = ZoneInfo("Asia/Shanghai")


def ruler_root() -> Path:
    """Where the ruler's runs are kept on the box (``ruler.run run --out``); ``FINBOT_RULER_OUT`` for another place."""
    return Path(os.environ.get("FINBOT_RULER_OUT") or "/opt/finbot/ruler-out")


def _week_start(at: datetime) -> date:
    local = _aware(at).astimezone(_BEIJING).date()
    return local - timedelta(days=local.weekday())


def _feedback_weeks(db, owner: str, now: datetime) -> list[dict]:
    """His verdicts by the week (Monday, Beijing time) of the answer they are on, the last ``QUALITY_WEEKS`` weeks, newest first, zeros kept."""
    AF = answer_feedback.AnswerFeedback
    this_week = _week_start(now)
    first = this_week - timedelta(weeks=QUALITY_WEEKS - 1)
    since = datetime.combine(first, datetime.min.time(), tzinfo=_BEIJING)
    rows = db.execute(select(AgentMessage.created_at, AF.verdict).join(AgentMessage, AgentMessage.id == AF.message_id)
                      .where(AF.owner_hash == owner, AgentMessage.created_at >= since)).all()
    counts = {first + timedelta(weeks=i): {"good": 0, "bad": 0} for i in range(QUALITY_WEEKS)}
    for at, verdict in rows:
        week = _week_start(at)
        if week in counts and verdict in ("good", "bad"):
            counts[week][verdict] += 1
    return [{"week_start": week.isoformat(), **counts[week]} for week in sorted(counts, reverse=True)]


TIER_DAYS = 14
TIER_NAMES = ("low", "mid", "high", "max")


def _tier_days(db, owner: str, now: datetime) -> list[dict]:
    """档位分布 (humanlike plan, section 8 item 4): per Beijing day of the last ``TIER_DAYS``, newest first, zeros kept, how many of his
    turns ended at each tier, how many began where, and how many went up.  From each answer's stored audit (only the three fields are
    read); the ruler's conversations are left out.  ``start`` is counted from 11-29 on: older answers did not store it."""
    today = now.astimezone(_BEIJING).date()
    first = today - timedelta(days=TIER_DAYS - 1)
    since = datetime.combine(first, datetime.min.time(), tzinfo=_BEIJING)
    audit = AgentMessage.tool_calls["audit"]
    rows = db.execute(select(AgentMessage.turn_id, AgentMessage.created_at, audit["tier"].as_string(), audit["start_tier"].as_string(),
                             audit["escalated"].as_boolean())
                      .join(AgentConversation, AgentConversation.id == AgentMessage.conversation_id)
                      .where(AgentConversation.owner_hash == owner, or_(AgentConversation.origin.is_(None), AgentConversation.origin != "ruler"),
                             AgentMessage.role == "assistant", AgentMessage.created_at >= since)).all()
    days = {first + timedelta(days=i): {"turns": 0, "end": dict.fromkeys(TIER_NAMES, 0), "start": dict.fromkeys(TIER_NAMES, 0), "escalated": 0}
            for i in range(TIER_DAYS)}
    seen = set()
    for turn, at, tier, start, escalated in rows:
        if tier not in TIER_NAMES or turn in seen:
            continue
        seen.add(turn)
        day = days.get((at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(_BEIJING).date())
        if day is None:
            continue
        day["turns"] += 1
        day["end"][tier] += 1
        if start in TIER_NAMES:
            day["start"][start] += 1
        if escalated:
            day["escalated"] += 1
    return [{"day": day.isoformat(), **days[day]} for day in sorted(days, reverse=True)]


def _bad_answers(db, owner: str) -> list[dict]:
    """The newest answers he marked 不好, with his reason, the question of their turn and the bot."""
    AF = answer_feedback.AnswerFeedback
    rows = db.execute(select(AF, AgentMessage.created_at, AgentConversation.bot_id).join(AgentMessage, AgentMessage.id == AF.message_id)
                      .join(AgentConversation, AgentConversation.id == AF.conversation_id)
                      .where(AF.owner_hash == owner, AF.verdict == "bad", AgentConversation.owner_hash == owner)
                      .order_by(AgentMessage.created_at.desc(), AF.id.desc()).limit(QUALITY_BAD)).all()
    turns = [row[0].turn_id for row in rows]
    conversations = {row[0].conversation_id for row in rows}
    asked = {}
    if turns:
        for turn_id, content in db.execute(select(AgentMessage.turn_id, AgentMessage.content).where(AgentMessage.turn_id.in_(turns), AgentMessage.role == "user",
                                                                                                    AgentMessage.conversation_id.in_(conversations))
                                           .order_by(AgentMessage.sequence)).all():
            asked.setdefault(turn_id, content)
    bots = _bot_names(db, owner)
    return [{"message_id": str(feedback.message_id), "at": _iso(at), "rated_at": _iso(feedback.updated_at),
             "bot": bots.get(str(bot_id)) if bot_id else None, "question": _question(asked.get(feedback.turn_id) or ""),
             "reason": scrub(feedback.reason) if feedback.reason else None, "channel": feedback.channel}
            for feedback, at, bot_id in rows]


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _failed_cases(path: Path) -> list[dict]:
    failed = []
    if not path.is_file() or path.is_symlink():
        return failed
    with path.open(encoding="utf-8") as lines:
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("passed") is False:
                checks = row.get("failed_checks") if isinstance(row.get("failed_checks"), list) else []
                turn = row.get("turn_index") if isinstance(row.get("turn_index"), int) else None
                failed.append({"case_id": str(row.get("case_id") or ""), "turn": turn, "checks": [str(check) for check in checks][:5]})
                if len(failed) >= RULER_FAILED:
                    break
    return failed


def _ruler_run(directory: Path) -> dict:
    summary_path = directory / "summary.json"
    summary = _read_json(summary_path)
    if not isinstance(summary, dict):
        raise ValueError("summary is not an object")
    meta_path = directory / "meta.json"
    try:
        meta = _read_json(meta_path) if meta_path.is_file() and not meta_path.is_symlink() else None
    except (OSError, ValueError):
        meta = None                    # a broken record is no record: the run still shows, as an early one
    meta = meta if isinstance(meta, dict) else None
    finished = (meta or {}).get("finished_at")
    at = finished if isinstance(finished, str) and finished else datetime.fromtimestamp(summary_path.stat().st_mtime, UTC).isoformat()
    note, suite = (meta or {}).get("note"), (meta or {}).get("suite")
    return {"name": directory.name, "at": at, "meta": meta is not None, "suite": suite if isinstance(suite, str) else None,
            "note": note if isinstance(note, str) and note else None,
            "turns": summary.get("turns"), "pass_rate": summary.get("pass_rate"), "total_ms_p50": summary.get("total_ms_p50"),
            "total_ms_p90": summary.get("total_ms_p90"), "model_calls_mean": summary.get("model_calls_mean"),
            "failed": _failed_cases(directory / "results.jsonl")}


def ruler_runs(root: Path | None = None) -> tuple[list[dict], list[str]]:
    """Every run directly under the root that holds a summary, newest first, at most ``RULER_RUNS``; and the names of those that could not be
    read.  Only the root's own directories are read: no symlink is followed, nothing outside it is opened."""
    root = root or ruler_root()
    if not root.is_dir():
        return [], []
    runs, errors = [], []
    for directory in root.iterdir():
        if directory.is_symlink() or not directory.is_dir():
            continue
        summary = directory / "summary.json"
        if not summary.is_file() or summary.is_symlink():
            continue
        try:
            runs.append(_ruler_run(directory))
        except (OSError, ValueError, AttributeError, TypeError):
            errors.append(directory.name)
    runs.sort(key=lambda run: run["at"], reverse=True)
    return runs[:RULER_RUNS], sorted(errors)


@router.get("/quality")
def quality(x_chat_session: str | None = Header(default=None)):
    """质量: his 「好／不好」 by week and the answers he marked 不好 (``answer_feedback``), the weekly self-check's reports (``quality_review``,
    ``weekly`` null when unreadable; ``weekly_next`` when the next one is due), and every ruler run on the box with its pass rate, times and
    failed cases (``FINBOT_RULER_OUT``), and the tier distribution of the last two weeks (``tiers``, null when unreadable).  Read-only."""
    owner = _owner(x_chat_session)
    with SessionLocal() as db:
        weeks, bad = _feedback_weeks(db, owner, datetime.now(UTC)), _bad_answers(db, owner)
        try:
            tiers = _tier_days(db, owner, datetime.now(UTC))
        except Exception:  # noqa: BLE001 - one part of the tab, not a reason to fail it
            logger.warning("the tier distribution is unreadable for the quality tab", exc_info=True)
            db.rollback()
            tiers = None
    runs, errors = ruler_runs()
    try:
        weekly = quality_review.recent(owner)
    except Exception:  # noqa: BLE001 - the self-check is one part of the tab, not a reason to fail it
        logger.warning("the weekly self-check is unreadable for the quality tab", exc_info=True)
        weekly = None
    next_due = None
    try:
        from . import memory_schedule
        due = memory_schedule.next_due(quality_review.JOB, owner)
        next_due = due.isoformat() if due else None
    except Exception:  # noqa: BLE001 - the date is a hint
        next_due = None
    return {"feedback": weeks, "bad": bad, "ruler": runs, "ruler_errors": errors, "weekly": weekly, "weekly_next": next_due, "tiers": tiers}
