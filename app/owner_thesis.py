"""The assumptions (依据) behind the owner's view of a company, and the checks of them against filings (thesis tracking, WP1: the data layer).

An assumption hangs on one version of a view (``owner_views`` row).  A ``numeric`` one names a catalog metric (``thesis_metrics``), a comparator
and a threshold in the metric's own unit; code checks it later.  A ``textual`` one carries only words and is read by the model.  Neither ever
changes the view: this module writes ``view_assumptions`` and ``view_assumption_checks`` only (no ``memory_events``, ruling 16).

Writes take the same advisory lock as ``owner_views`` (one writer per owner and company), so they serialize with view writes.  The model decides
which old assumptions carry over to a new version (ruling 6); carried-over ones are NEW rows on the new version and the old row is ``replaced``.
Errors are ``ThesisError`` with a short code; the rejected text is never echoed.
"""
from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select

from . import owner_views, thesis_metrics as metrics
from .agent_chat_models import OwnerView, ViewAssumption, ViewAssumptionCheck
from .database import SessionLocal
from .owner_views import ACTIVE, _lock, _uuid, resolve_symbol

TEXT_MAX_CHARS = 120
FALSIFIER_MAX_CHARS = 200
REASON_MAX_CHARS = 240
MAX_ACTIVE = 8
KINDS = ("numeric", "textual")
ORIGINS = ("split_by_model", "typed")
PERIOD_BASES = ("quarter",)                    # v1 (ruling 7); annual is reserved
VERDICTS = ("holds", "broken", "unknown")
JUDGES = ("code", "model")
REPLACED, WITHDRAWN = "replaced", "withdrawn"
RATIO_SANITY_LIMIT = Decimal(5)                # |threshold| above this on a ratio metric is almost surely a percent written as 70 (500% is not a margin)
THRESHOLD_LIMIT = Decimal("1e15")              # the column is Numeric(24, 8)


class ThesisError(ValueError):
    """A short code the caller may show; never the rejected text."""


def _now(at) -> datetime:
    return at or datetime.now(UTC)


def _decimal(value) -> Decimal:
    if value is None or value == "":
        raise ThesisError("threshold_missing")
    if isinstance(value, bool):
        raise ThesisError("threshold_invalid")
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ThesisError("threshold_invalid") from None
    if not number.is_finite() or abs(number) >= THRESHOLD_LIMIT:
        raise ThesisError("threshold_invalid")
    return number


def _clean(spec: dict) -> dict:
    """Validate one assumption as the model or the page gave it and return its normalized fields (falsifier defaulted for numeric ones).

    Threshold rules: ``between`` needs ``threshold_low < threshold_high`` (equal ends are not a range: use gte/lte); any other comparator takes
    ``threshold_low`` alone.  A ``ratio`` metric whose threshold is above 5 in absolute value is rejected as ``threshold_unit`` (the model wrote
    70 for 70%); ``pp`` metrics are percentage points, so 5 means five points, and ``usd`` is dollars."""
    if not isinstance(spec, dict):
        raise ThesisError("invalid_assumption")
    text = " ".join(str(spec.get("text") or "").split())
    if not text or len(text) > TEXT_MAX_CHARS:
        raise ThesisError("invalid_assumption_text")
    kind = spec.get("kind")
    if kind not in KINDS:
        raise ThesisError("invalid_kind")
    origin = spec.get("origin") or "split_by_model"
    if origin not in ORIGINS:
        raise ThesisError("invalid_origin")
    basis = spec.get("period_basis") or "quarter"
    if basis not in PERIOD_BASES:
        raise ThesisError("invalid_period_basis")
    falsifier = " ".join(str(spec.get("falsifier") or "").split())
    if len(falsifier) > FALSIFIER_MAX_CHARS:
        raise ThesisError("invalid_falsifier")
    fields = {"text": text, "kind": kind, "origin": origin, "period_basis": basis, "metric": None, "comparator": None,
              "threshold_low": None, "threshold_high": None}
    given = [spec.get(k) for k in ("metric", "comparator", "threshold_low", "threshold_high")]
    if kind == "textual":
        if any(v not in (None, "") for v in given):
            raise ThesisError("textual_has_numeric_fields")
        if not falsifier:
            raise ThesisError("falsifier_required")
        fields["falsifier"] = falsifier
        return fields
    metric, comparator = spec.get("metric"), spec.get("comparator")
    if metric not in metrics.METRICS:
        raise ThesisError("metric_unknown")
    if comparator not in metrics.COMPARATORS:
        raise ThesisError("comparator_invalid")
    low = _decimal(spec.get("threshold_low"))
    high = None
    if comparator == "between":
        high = _decimal(spec.get("threshold_high"))
        if not low < high:
            raise ThesisError("threshold_range")
    elif spec.get("threshold_high") not in (None, ""):
        raise ThesisError("threshold_high_unexpected")
    if metrics.unit_of(metric) == metrics.RATIO and any(abs(v) > RATIO_SANITY_LIMIT for v in (low, high) if v is not None):
        raise ThesisError("threshold_unit")
    fields.update(metric=metric, comparator=comparator, threshold_low=low, threshold_high=high,
                  falsifier=falsifier or metrics.default_falsifier(metric, comparator, low, high))
    if len(fields["falsifier"]) > FALSIFIER_MAX_CHARS:
        raise ThesisError("invalid_falsifier")
    return fields


def validate(spec: dict) -> dict:
    """The public face of ``_clean``: the normalized fields of one assumption, or ``ThesisError`` with a code.  The kernel calls it before a card
    exists, so a configuration that cannot run is turned back to the model while it can still fix it, and nothing is written."""
    return _clean(spec)


def _num(value):
    return format(value.normalize(), "f") if value is not None else None


def serialize_assumption(row: ViewAssumption) -> dict:
    """Thresholds go out as plain decimal strings (0.7, not 0.70000000): no float, no exponent."""
    return {"id": str(row.id), "view_id": str(row.view_id), "symbol": row.symbol, "ordinal": row.ordinal, "text": row.text, "falsifier": row.falsifier,
            "kind": row.kind, "metric": row.metric, "metric_label": metrics.label_of(row.metric) if row.metric else None,
            "comparator": row.comparator, "threshold_low": _num(row.threshold_low), "threshold_high": _num(row.threshold_high),
            "period_basis": row.period_basis, "origin": row.origin, "status": row.status,
            "replaced_by": str(row.replaced_by) if row.replaced_by else None,
            "created_at": row.created_at.isoformat() if row.created_at else None, "ended_at": row.ended_at.isoformat() if row.ended_at else None}


def serialize_check(row: ViewAssumptionCheck) -> dict:
    return {"id": str(row.id), "assumption_id": str(row.assumption_id), "view_id": str(row.view_id), "symbol": row.symbol,
            "accession_number": row.accession_number, "form": row.form, "filed_at": row.filed_at.isoformat() if row.filed_at else None,
            "period_end": row.period_end.isoformat() if row.period_end else None, "verdict": row.verdict, "judged_by": row.judged_by,
            "evidence": row.evidence or {}, "reason": row.reason, "flags": list(row.flags or []), "model": row.model,
            "notified_at": row.notified_at.isoformat() if row.notified_at else None,
            "created_at": row.created_at.isoformat() if row.created_at else None}


def _active_count(db, owner_hash: str, view_id) -> int:
    return len(db.scalars(select(ViewAssumption.id).where(ViewAssumption.owner_hash == owner_hash, ViewAssumption.view_id == view_id,
                                                          ViewAssumption.status == ACTIVE)).all())


def _next_ordinal(db, owner_hash: str, view_id) -> int:
    top = db.scalars(select(ViewAssumption.ordinal).where(ViewAssumption.owner_hash == owner_hash, ViewAssumption.view_id == view_id)
                     .order_by(ViewAssumption.ordinal.desc()).limit(1)).first()
    return 0 if top is None else top + 1


def _insert(db, owner_hash: str, view: OwnerView, fields: dict, ordinal: int, now: datetime) -> ViewAssumption:
    row = ViewAssumption(owner_hash=owner_hash, view_id=view.id, symbol=view.symbol, ordinal=ordinal, status=ACTIVE, created_at=now, **fields)
    db.add(row)
    db.flush()
    return row


def _retire(db, old: ViewAssumption, status: str, new: ViewAssumption | None, now: datetime) -> None:
    old.status, old.ended_at, old.replaced_by = status, now, (new.id if new else None)


def _own_view(db, owner_hash: str, view_id) -> OwnerView:
    """Lock the company of the view and return the view, which must be this owner's and active.  The row is re-read after the lock."""
    key = _uuid(view_id)
    view = db.get(OwnerView, key) if key else None
    if view is None or view.owner_hash != owner_hash:
        raise ThesisError("view_not_found")
    _lock(db, owner_hash, view.symbol)
    db.refresh(view)
    if view.status != ACTIVE:
        raise ThesisError("view_not_active")
    return view


def _own_assumption(db, owner_hash: str, assumption_id) -> ViewAssumption:
    key = _uuid(assumption_id)
    row = db.get(ViewAssumption, key) if key else None
    if row is None or row.owner_hash != owner_hash:
        raise ThesisError("assumption_not_found")
    return row


def record(owner_hash: str, view_id, assumptions: list[dict], *, carry_over: dict | None = None, at: datetime | None = None) -> dict:
    """Add ``assumptions`` to the active view ``view_id``; all or none.  ``carry_over`` maps an index into ``assumptions`` to the id of an old
    active assumption of the same company on another version: the new row is created, the old one becomes ``replaced`` (``replaced_by`` the
    new row, ``ended_at`` now).  Old assumptions not named here are left as they are (their version is no longer active, so nothing checks
    them) and nothing is copied for the model.  At most ``MAX_ACTIVE`` active ones per view.

    Returns ``{view_id, symbol, assumptions: [serialized new], replaced: [serialized old]}``."""
    cleaned = [_clean(spec) for spec in (assumptions or [])]
    if not cleaned:
        raise ThesisError("no_assumptions")
    carry = dict(carry_over or {})
    for index in carry:
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(cleaned):
            raise ThesisError("carry_over_invalid")
    now = _now(at)
    with SessionLocal() as db:
        view = _own_view(db, owner_hash, view_id)
        if _active_count(db, owner_hash, view.id) + len(cleaned) > MAX_ACTIVE:
            raise ThesisError("too_many_assumptions")
        olds: dict[int, ViewAssumption] = {}
        for index, old_id in carry.items():
            old = _own_assumption(db, owner_hash, old_id)
            if old.symbol != view.symbol or old.view_id == view.id or old.status != ACTIVE or old.id in {o.id for o in olds.values()}:
                raise ThesisError("carry_over_invalid")
            olds[index] = old
        ordinal = _next_ordinal(db, owner_hash, view.id)
        created, replaced = [], []
        for index, fields in enumerate(cleaned):
            row = _insert(db, owner_hash, view, fields, ordinal + index, now)
            created.append(row)
            if index in olds:
                _retire(db, olds[index], REPLACED, row, now)
                replaced.append(olds[index])
        db.commit()
        return {"view_id": str(view.id), "symbol": view.symbol, "assumptions": [serialize_assumption(r) for r in created],
                "replaced": [serialize_assumption(r) for r in replaced]}


def update(owner_hash: str, symbol: str, changes: list[dict], *, at: datetime | None = None) -> dict:
    """Edit the assumptions of the company's active view in one go; all or none.  Each change is one of

    ``{"op": "change", "assumption_id": id, "assumption": {...}}``  the old row becomes ``replaced`` (``replaced_by`` the new, same ordinal);
    ``{"op": "add", "assumption": {...}}``                          a new row at the end;
    ``{"op": "withdraw", "assumption_id": id}``                     the row becomes ``withdrawn`` with ``ended_at``.

    Only active assumptions of the active view of ``symbol`` can be changed or withdrawn.  Returns ``{view_id, symbol, applied: [{op, old, new}]}``
    (``old``/``new`` serialized or None), enough for the answer line and for an undo."""
    symbol = resolve_symbol(symbol)
    if not symbol:
        raise ThesisError("company_not_recognized")
    if not changes:
        raise ThesisError("no_changes")
    plan = []
    for change in changes:
        op = change.get("op") if isinstance(change, dict) else None
        if op not in ("change", "add", "withdraw"):
            raise ThesisError("invalid_op")
        plan.append((op, change.get("assumption_id"), _clean(change.get("assumption")) if op != "withdraw" else None))
    now = _now(at)
    with SessionLocal() as db:
        view = db.scalar(select(OwnerView).where(OwnerView.owner_hash == owner_hash, OwnerView.symbol == symbol, OwnerView.status == ACTIVE))
        if view is None:
            raise ThesisError("no_active_view")
        view = _own_view(db, owner_hash, view.id)
        applied, touched = [], set()
        for op, assumption_id, fields in plan:
            old = None
            if op != "add":
                old = _own_assumption(db, owner_hash, assumption_id)
                if old.view_id != view.id or old.status != ACTIVE or old.id in touched:
                    raise ThesisError("assumption_not_found")
                touched.add(old.id)
            new = None
            if op == "withdraw":
                _retire(db, old, WITHDRAWN, None, now)
            else:
                new = _insert(db, owner_hash, view, fields, old.ordinal if old else _next_ordinal(db, owner_hash, view.id), now)
                if old:
                    _retire(db, old, REPLACED, new, now)
            db.flush()
            applied.append({"op": op, "old": serialize_assumption(old) if old else None, "new": serialize_assumption(new) if new else None})
        if _active_count(db, owner_hash, view.id) > MAX_ACTIVE:
            raise ThesisError("too_many_assumptions")
        db.commit()
        return {"view_id": str(view.id), "symbol": symbol, "applied": applied}


def _with_checks(db, owner_hash: str, rows) -> list[dict]:
    """Serialize ``rows`` each with ``checks`` (newest FILING first, by filed_at or else created_at) and ``latest_check`` (the current state of the
    assumption, or None): a check written late for an earlier filing never replaces the one of a later filing."""
    ids = [r.id for r in rows]
    by_assumption: dict[uuid.UUID, list[dict]] = {}
    if ids:
        for check in db.scalars(select(ViewAssumptionCheck).where(ViewAssumptionCheck.owner_hash == owner_hash, ViewAssumptionCheck.assumption_id.in_(ids))
                                .order_by(func.coalesce(ViewAssumptionCheck.filed_at, ViewAssumptionCheck.created_at).desc(),
                                          ViewAssumptionCheck.created_at.desc(), ViewAssumptionCheck.id.desc())):
            by_assumption.setdefault(check.assumption_id, []).append(serialize_check(check))
    return [{**serialize_assumption(r), "checks": by_assumption.get(r.id, []), "latest_check": (by_assumption.get(r.id) or [None])[0]} for r in rows]


def for_view(owner_hash: str, view_id, include_inactive: bool = False) -> list[dict]:
    """The assumptions of one version in ordinal order (only the active ones unless ``include_inactive``), each with its checks."""
    key = _uuid(view_id)
    if key is None:
        return []
    with SessionLocal() as db:
        query = select(ViewAssumption).where(ViewAssumption.owner_hash == owner_hash, ViewAssumption.view_id == key)
        if not include_inactive:
            query = query.where(ViewAssumption.status == ACTIVE)
        return _with_checks(db, owner_hash, db.scalars(query.order_by(ViewAssumption.ordinal, ViewAssumption.created_at)).all())


def active_for_symbol(owner_hash: str, symbol: str) -> list[dict]:
    """The active assumptions on the company's active view (what the scan checks), each with its checks; empty when there is no view or none."""
    symbol = resolve_symbol(symbol)
    if not symbol:
        return []
    with SessionLocal() as db:
        view = db.scalar(select(OwnerView).where(OwnerView.owner_hash == owner_hash, OwnerView.symbol == symbol, OwnerView.status == ACTIVE))
        if view is None:
            return []
        rows = db.scalars(select(ViewAssumption).where(ViewAssumption.owner_hash == owner_hash, ViewAssumption.view_id == view.id,
                                                       ViewAssumption.status == ACTIVE).order_by(ViewAssumption.ordinal, ViewAssumption.created_at)).all()
        return _with_checks(db, owner_hash, rows)


def history_for_views(owner_hash: str, view_ids) -> dict[str, list[dict]]:
    """Every assumption (any status) of each version id, grouped by view id (string) in ordinal order, each with its checks newest first."""
    keys = [k for k in (_uuid(v) for v in dict.fromkeys(view_ids or ())) if k]
    if not owner_hash or not keys:
        return {}
    with SessionLocal() as db:
        rows = db.scalars(select(ViewAssumption).where(ViewAssumption.owner_hash == owner_hash, ViewAssumption.view_id.in_(keys))
                          .order_by(ViewAssumption.ordinal, ViewAssumption.created_at)).all()
        grouped: dict[str, list[dict]] = {}
        for item in _with_checks(db, owner_hash, rows):
            grouped.setdefault(item["view_id"], []).append(item)
        return grouped


def record_check(owner_hash: str, assumption_id, *, accession_number: str, verdict: str, judged_by: str, form: str | None = None,
                 filed_at: datetime | None = None, period_end: date | None = None, evidence: dict | None = None, reason: str = "",
                 flags: list | None = None, model: str | None = None, at: datetime | None = None) -> dict:
    """Write the one check of ``assumption_id`` against filing ``accession_number``.  Idempotent: when that pair already has a row nothing is
    written and ``{status: "exists", check: <the existing row>}`` comes back (a rerun of the scan, a restart).  The ``reason`` is cut at 240
    characters, not refused: it is the system's own line.  Any assumption status may be checked (a scan already under way when it was withdrawn)."""
    accession = " ".join(str(accession_number or "").split())
    if not accession or len(accession) > 32:
        raise ThesisError("invalid_accession")
    if verdict not in VERDICTS:
        raise ThesisError("invalid_verdict")
    if judged_by not in JUDGES:
        raise ThesisError("invalid_judge")
    reason = " ".join(str(reason or "").split())
    if len(reason) > REASON_MAX_CHARS:
        reason = reason[:REASON_MAX_CHARS - 1] + "…"
    with SessionLocal() as db:
        assumption = _own_assumption(db, owner_hash, assumption_id)
        _lock(db, owner_hash, assumption.symbol)
        existing = db.scalar(select(ViewAssumptionCheck).where(ViewAssumptionCheck.assumption_id == assumption.id,
                                                               ViewAssumptionCheck.accession_number == accession))
        if existing is not None:
            return {"status": "exists", "check": serialize_check(existing)}
        row = ViewAssumptionCheck(owner_hash=owner_hash, assumption_id=assumption.id, view_id=assumption.view_id, symbol=assumption.symbol,
                                  accession_number=accession, form=form, filed_at=filed_at, period_end=period_end, verdict=verdict, judged_by=judged_by,
                                  evidence=evidence or {}, reason=reason, flags=list(flags or []), model=model, created_at=_now(at))
        db.add(row)
        db.commit()
        return {"status": "recorded", "check": serialize_check(row)}


def latest_check(owner_hash: str, assumption_id) -> dict | None:
    """The newest check of one assumption (its current state), or None."""
    key = _uuid(assumption_id)
    if key is None:
        return None
    with SessionLocal() as db:
        row = db.scalar(select(ViewAssumptionCheck).where(ViewAssumptionCheck.owner_hash == owner_hash, ViewAssumptionCheck.assumption_id == key)
                        .order_by(func.coalesce(ViewAssumptionCheck.filed_at, ViewAssumptionCheck.created_at).desc(), ViewAssumptionCheck.created_at.desc(), ViewAssumptionCheck.id.desc()).limit(1))
        return serialize_check(row) if row else None


def record_thesis(owner_hash: str, symbol: str, text: str, quote: str, assumptions: list[dict], *, carry_over: dict | None = None,
                  source_message_id=None, conversation_id=None, turn_id=None, by=None) -> dict:
    """The one write behind ``record_thesis``: the view, then its assumptions.

    The view goes through ``owner_views.record`` exactly as ``record_view`` does.  When that says ``unchanged`` (his words say what the current
    version already says) the assumptions are attached to that existing version, and a ``carry_over`` is refused (they are already on it).
    The assumptions the replaced version had and the model did not carry stay ``active`` on it, which is no longer the active view, so nothing
    checks them; ``stopped`` lists them for the answer.

    Everything is validated first.  Should the assumptions still fail after the view was written (two writers racing), the error says the view
    is recorded: ``view_recorded_<code>``.

    Returns ``{status, view, replaced_view, assumptions, replaced, stopped, active}``: ``assumptions`` the new rows, ``replaced`` the old rows
    they carry on, ``stopped`` the old active ones not carried, ``active`` every active assumption of the view in its shown order."""
    for spec in assumptions or ():
        _clean(spec)
    before = active_for_symbol(owner_hash, symbol)
    result = owner_views.record(owner_hash, symbol, text, quote, source_message_id, conversation_id, turn_id, by=by)
    view, unchanged = result["view"], result["status"] == "unchanged"
    carry = dict(carry_over or {})
    try:
        if unchanged and carry:
            raise ThesisError("carry_over_invalid")
        written = record(owner_hash, view["id"], assumptions, carry_over=carry)
    except ThesisError as failure:
        if unchanged:
            raise
        raise ThesisError(f"view_recorded_{failure}") from None
    carried = {row["id"] for row in written["replaced"]}
    stopped = [] if unchanged else [row for row in before if row["id"] not in carried]
    return {"status": result["status"], "view": view, "replaced_view": result["replaced"], "assumptions": written["assumptions"],
            "replaced": written["replaced"], "stopped": stopped, "active": for_view(owner_hash, view["id"])}
