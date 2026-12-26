"""The scan behind thesis tracking (design 4.1, 4.6, 4.7): every 600 s each active assumption of the owner's active views is checked against
each 10-Q, 10-K and earnings 8-K filed AFTER the assumption was made, once.  Nothing here reads a filing older than the assumption.

* Numeric assumptions go to ``thesis_numeric.check`` (code, no model).  Text assumptions go to ``thesis_reader.check_text``, ONE call per
  (company, filing) for all the text assumptions that are due; the reader module is imported lazily (``_reader``).
* "Filed after" compares the filing time with ``view_assumptions.created_at``.  The filing time is the acceptance time in ``accepted_at`` when it
  parses and lies within a day of ``filed_at``; otherwise the START of the ``filed_at`` day (UTC), so a filing of unknown hour is never counted
  as later than it really was.
* Pending (numbers or text not in yet) waits up to ``PENDING_HOURS`` from availability (the later of the filing time and when the inventory saw
  it); after that the assumption gets an ``unknown`` row.  A superseded 8-K release gets no row.  A pending filing costs no work budget, so it
  never keeps a ready one from being checked.
* A model that gives no usable answer for an assumption (or fails) is retried with backoff (in memory, so a restart starts counting again) up to
  ``MAX_ATTEMPTS`` times, then the assumption gets an ``unknown`` row.
* Writes: one transaction per (company, filing), after the advisory lock of the company, with the view and each assumption re-read: a change of
  the owner in the meantime wins.  The unique ``(assumption_id, accession_number)`` makes a rerun write nothing.  No transaction is open while the
  model works.
* A check that turns an assumption to ``broken``, or from ``broken`` to ``holds``, goes into the inbox in the same transaction as its rows (one
  item per filing; ``unknown`` never counts as a change and the baseline is the last holds/broken, so a repeated verdict is silent).  A check
  older than one already stored for the assumption is history and says nothing.  Nothing is sent outside the app.
"""
from __future__ import annotations

import hashlib
import logging
import os
import uuid
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import func, select

from . import owner_thesis, thesis_numeric as numeric
from .agent_chat_models import EarningsEvent, EarningsHistory, OwnerView, ViewAssumption, ViewAssumptionCheck
from .database import SessionLocal
from .models import SecFilingInventory
from .owner_views import ACTIVE, _lock

log = logging.getLogger(__name__)

FORMS = ("10-Q", "10-K", "8-K")
PENDING_HOURS = 48
MAX_ATTEMPTS = 3                  # model attempts per (assumption, filing), design 4.7
BACKOFF_SECONDS = 600             # after the n-th failure the next attempt waits BACKOFF_SECONDS * 2 ** (n - 1)
MAX_WORK_PER_RUN = 20             # (company, filing) groups that wrote or asked the model; pending and backed-off ones do not count
MAX_FILINGS_PER_SYMBOL = 12       # work per company per run, oldest first (pending and backed-off ones do not count): the rest is taken next run
TEXT_OFF = ("0", "off", "false", "no")    # FINBOT_THESIS_TEXT: text assumptions are skipped entirely (no job, no retry, no unknown); numeric goes on
REASON_FIGURES = "系统没能从这份申报里取到数字"
REASON_TEXT = "系统没能取到这份申报的正文"
REASON_MODEL = "模型没有响应，这次没能核对"
NO_REASON = "（模型没有写理由）"
FLAG_FIGURES_MISSING, FLAG_TEXT_MISSING, FLAG_MODEL_MISSING = "figures_missing", "text_missing", "model_no_answer"

# (assumption id, accession) -> (failures so far, earliest next attempt)
_FAILED: dict[tuple[str, str], tuple[int, datetime]] = {}


def _reader():
    from . import thesis_reader
    return thesis_reader


# --- when a filing counts ---------------------------------------------------------------------------------------

def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def filing_time(filed_at: date, accepted_at: str | None) -> datetime:
    """Deterministic time of a filing: its SEC acceptance time when readable and consistent with ``filed_at``, else the start of its day (UTC)."""
    start = datetime.combine(filed_at, time.min, tzinfo=UTC)
    value = (accepted_at or "").strip()
    parsed = None
    if value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            parsed = None
        if parsed is None and len(value) == 14 and value.isdigit():
            try:
                parsed = datetime.strptime(value, "%Y%m%d%H%M%S").replace(tzinfo=UTC)
            except ValueError:
                parsed = None
    if parsed is None or parsed.tzinfo is None:
        return start
    parsed = parsed.astimezone(UTC)
    return parsed if abs((parsed.date() - filed_at).days) <= 1 else start


# --- what is due ------------------------------------------------------------------------------------------------

def _earnings_accessions(db, owner_hash: str, symbol: str) -> set[str]:
    events = db.scalars(select(EarningsEvent.accession).where(EarningsEvent.owner_hash == owner_hash, EarningsEvent.symbol == symbol))
    history = db.scalars(select(EarningsHistory.accession).where(EarningsHistory.symbol == symbol))
    return set(events) | set(history)


def _text_on() -> bool:
    return os.environ.get("FINBOT_THESIS_TEXT", "1").strip().lower() not in TEXT_OFF


def _plan(owner_hash: str, now: datetime) -> list[dict]:
    """The due (company, filing) groups, oldest filing first.  Reads only; no filing text.  Rejected filings are not due; text assumptions are
    not due while ``FINBOT_THESIS_TEXT`` is off.  The per-company cap is on work (see ``run``), not on what is due."""
    jobs: list[dict] = []
    text_on = _text_on()
    with SessionLocal() as db:
        for view in db.scalars(select(OwnerView).where(OwnerView.owner_hash == owner_hash, OwnerView.status == ACTIVE).order_by(OwnerView.symbol)):
            rows = db.scalars(select(ViewAssumption).where(ViewAssumption.owner_hash == owner_hash, ViewAssumption.view_id == view.id,
                                                           ViewAssumption.status == ACTIVE).order_by(ViewAssumption.ordinal, ViewAssumption.created_at)).all()
            if not rows:
                continue
            done = {(c.assumption_id, c.accession_number) for c in db.execute(
                select(ViewAssumptionCheck.assumption_id, ViewAssumptionCheck.accession_number).where(
                    ViewAssumptionCheck.owner_hash == owner_hash, ViewAssumptionCheck.assumption_id.in_([r.id for r in rows])))}
            earnings = _earnings_accessions(db, owner_hash, view.symbol)
            first = min(_aware(r.created_at) for r in rows)
            filings = db.execute(select(
                SecFilingInventory.form, SecFilingInventory.accession_number, SecFilingInventory.filed_at, SecFilingInventory.accepted_at,
                SecFilingInventory.observed_at, SecFilingInventory.source_url, SecFilingInventory.content_source_url,
                SecFilingInventory.content_status, func.coalesce(func.length(SecFilingInventory.content_text), 0)).where(
                SecFilingInventory.symbol == view.symbol, SecFilingInventory.form.in_(FORMS), SecFilingInventory.review_status != "rejected",
                SecFilingInventory.filed_at >= first.date() - timedelta(days=1), SecFilingInventory.filed_at <= now.date())
                .order_by(SecFilingInventory.filed_at, SecFilingInventory.accession_number)).all()
            for form, accession, filed_at, accepted_at, observed_at, source_url, content_url, status, text_length in filings:
                if form == "8-K" and accession not in earnings:
                    continue
                at = filing_time(filed_at, accepted_at)
                if at > now:
                    continue
                todo = [r for r in rows if _aware(r.created_at) < at and (r.id, accession) not in done and (text_on or r.kind != "textual")]
                if not todo:
                    continue
                jobs.append({"symbol": view.symbol, "view_id": view.id, "accession": accession, "form": form, "filed_at": filed_at, "time": at,
                             "available": max(at, _aware(observed_at)), "source_url": content_url or source_url,
                             "text_ready": status == "fetched" and bool(text_length),
                             "assumptions": [owner_thesis.serialize_assumption(r) for r in todo]})
    jobs.sort(key=lambda j: (j["time"], j["symbol"], j["accession"]))
    return jobs


# --- one group --------------------------------------------------------------------------------------------------

def _expired(job: dict, now: datetime) -> bool:
    return now - job["available"] >= timedelta(hours=PENDING_HOURS)


def _result(assumption: dict, verdict: str, reason: str, *, judged_by: str, evidence: dict | None = None, flags: list | None = None,
            model: str | None = None, period_end: date | None = None) -> dict:
    return {"assumption": assumption, "verdict": verdict, "reason": reason, "judged_by": judged_by, "evidence": evidence or {},
            "flags": list(flags or []), "model": model, "period_end": period_end}


def _numeric(job: dict, assumption: dict, now: datetime, stats: dict) -> dict | None:
    try:
        out = numeric.check(job["symbol"], assumption, job["accession"])
    except Exception as exc:  # noqa: BLE001 - one unreadable assumption must not stop the others
        log.warning("thesis numeric check failed: %s", type(exc).__name__)
        stats["errors"] += 1
        return None
    if out["state"] == "superseded":
        stats["superseded"] += 1
        return None
    if out["state"] == "pending":
        if not _expired(job, now):
            stats["pending"] += 1
            return None
        return _result(assumption, "unknown", REASON_FIGURES, judged_by="code", evidence={"pending_why": out.get("why")}, flags=[FLAG_FIGURES_MISSING])
    return _result(assumption, out["verdict"], out["reason"], judged_by="code", evidence=out["evidence"], flags=out["flags"], period_end=out["period_end"])


def _content(job: dict) -> dict | None:
    with SessionLocal() as db:
        row = db.execute(select(SecFilingInventory.content_text).where(
            SecFilingInventory.symbol == job["symbol"], SecFilingInventory.accession_number == job["accession"])).first()
    text = row[0] if row else None
    if not text:
        return None
    return {"accession_number": job["accession"], "form": job["form"], "filed_at": job["filed_at"].isoformat(), "source_url": job["source_url"],
            "content_text": text}


def _answer(raw) -> dict | None:
    """One reader answer in shape, or None (missing, unknown verdict, not a dict): the caller counts it as a failed attempt."""
    if not isinstance(raw, dict) or raw.get("verdict") not in owner_thesis.VERDICTS:
        return None
    evidence = raw.get("evidence") if isinstance(raw.get("evidence"), dict) else {}
    return {"verdict": raw["verdict"], "reason": str(raw.get("reason") or "").strip() or NO_REASON,
            "evidence": {k: str(evidence.get(k) or "") for k in ("quote", "location", "source_url")},
            "flags": [f for f in (raw.get("flags") or []) if isinstance(f, str)], "model": str(raw.get("model") or "")[:80] or None}


def _backed_off(assumption: dict, accession: str, now: datetime) -> bool:
    failed = _FAILED.get((assumption["id"], accession))
    return failed is not None and now < failed[1]


def _textual(owner_hash: str, job: dict, assumptions: list[dict], now: datetime, stats: dict) -> list[dict]:
    """The text assumptions of one filing, in ONE reader call; the ones it did not answer are retried later, or become ``unknown`` at the cap."""
    if not job["text_ready"]:
        if not _expired(job, now):
            stats["pending"] += len(assumptions)
            return []
        return [_result(a, "unknown", REASON_TEXT, judged_by="code", evidence={"pending_why": "not_fetched"}, flags=[FLAG_TEXT_MISSING]) for a in assumptions]
    due = [a for a in assumptions if not _backed_off(a, job["accession"], now)]
    stats["backed_off"] += len(assumptions) - len(due)
    filing = _content(job) if due else None
    if filing is None:
        return []
    try:
        answers = _reader().check_text(owner_hash, job["symbol"], filing, due)
    except Exception as exc:  # noqa: BLE001 - a model that fails is retried, never fatal
        log.warning("thesis reader failed: %s", type(exc).__name__)
        answers = {}
    answers = answers if isinstance(answers, dict) else {}
    results = []
    for assumption in due:
        key = (assumption["id"], job["accession"])
        answer = _answer(answers.get(assumption["id"]))
        if answer is not None:
            _FAILED.pop(key, None)
            results.append(_result(assumption, answer["verdict"], answer["reason"], judged_by="model", evidence=answer["evidence"],
                                   flags=answer["flags"], model=answer["model"]))
            continue
        attempts = _FAILED.get(key, (0, now))[0] + 1
        if attempts >= MAX_ATTEMPTS:
            _FAILED.pop(key, None)
            results.append(_result(assumption, "unknown", REASON_MODEL, judged_by="model", flags=[FLAG_MODEL_MISSING]))
        else:
            _FAILED[key] = (attempts, now + timedelta(seconds=BACKOFF_SECONDS * 2 ** (attempts - 1)))
            stats["retry"] += 1
    return results


def _work(owner_hash: str, job: dict, now: datetime, stats: dict) -> int:
    """Check one group and write what is ready.  Returns the work it cost (0 when everything was pending or backed off)."""
    results, asked = [], 0
    textual = [a for a in job["assumptions"] if a["kind"] == "textual"]
    for assumption in job["assumptions"]:
        if assumption["kind"] == "numeric":
            result = _numeric(job, assumption, now, stats)
            if result is not None:
                results.append(result)
    if textual:
        before = stats["retry"]
        got = _textual(owner_hash, job, textual, now, stats)
        results += got
        asked = int(bool(got) or stats["retry"] > before)
    if results:
        stats["written"] += _write(owner_hash, job, results, now, stats)
    return 1 if results or asked else 0


# --- writing ----------------------------------------------------------------------------------------------------

def _baseline(db, assumption_id, at: datetime) -> tuple[str | None, bool]:
    """(last holds/broken verdict, True when a later filing was already checked): ``unknown`` never changes the baseline."""
    rows = db.scalars(select(ViewAssumptionCheck).where(ViewAssumptionCheck.assumption_id == assumption_id,
                                                        ViewAssumptionCheck.verdict.in_(("holds", "broken")))
                      .order_by(ViewAssumptionCheck.filed_at, ViewAssumptionCheck.created_at)).all()
    stale = any(r.filed_at is not None and _aware(r.filed_at) > at for r in rows)
    return (rows[-1].verdict if rows else None), stale


CAUTIONS = (("quote_missing", "模型没有给出原文"), ("quote_not_found", "引文没能在原文里找到"), ("unmatched_figures", "文中的数字和原文对不上"))


def _line(change: dict) -> str:
    sign, head = ("✗", "这条不成立了") if change["verdict"] == "broken" else ("✓", "这条恢复成立了")
    reason = change["reason"]
    if change["verdict"] == "broken" and "不成立" in reason:      # the reason already says it
        head = "这条有变化"
    line = f"{sign} {change['text']}——{head}：{reason}"
    quote = (change["evidence"] or {}).get("quote")
    if quote:
        line += f"\n  原文：{quote}"
    cautions = [text for flag, text in CAUTIONS if flag in change["flags"]]
    if cautions:
        line += f"\n  注意：{'、'.join(cautions)}，请自己核对"
    return line


def _notify(db, owner_hash: str, job: dict, changes: list[dict], now: datetime) -> bool:
    day = job["filed_at"].isoformat()
    where = f"{job['form']}（{day}）"
    broken = sum(1 for c in changes if c["verdict"] == "broken")
    title = f"{job['symbol']} · {where}：{len(changes)} 条依据有变化" if len(changes) > 1 else \
        f"{job['symbol']} · {where}：{'有一条依据不成立了' if broken else '有一条依据恢复成立了'}"
    body = "\n".join([f"{job['symbol']} 的 {where}对照了你的依据，有变化：", *map(_line, changes), f"来源：{job['source_url']}", "要不要改看法由你定。"])
    key = hashlib.sha1(",".join(sorted(c["assumption_id"] for c in changes)).encode()).hexdigest()[:10]
    from . import agent_tasks
    return agent_tasks.add_item(owner_hash, section="brief", kind="thesis", title=title, body=body, sources=[{"title": f"{job['symbol']} {where}", "url": job["source_url"]}],
                                payload={"symbol": job["symbol"], "accession_number": job["accession"], "form": job["form"], "filed_at": day,
                                         "source_url": job["source_url"], "changes": [{"assumption_id": c["assumption_id"], "verdict": c["verdict"],
                                                                                       "was": c["was"]} for c in changes]},
                                dedupe_key=f"thesis:{job['accession']}:{job['symbol']}:{key}", db=db, now=now, telegram=False)


def _write(owner_hash: str, job: dict, results: list[dict], now: datetime, stats: dict) -> int:
    """One transaction: lock the company, re-read the view and the assumptions, insert what is still wanted and say what changed.  Rows written."""
    ids = [uuid.UUID(r["assumption"]["id"]) for r in results]
    with SessionLocal() as db:
        _lock(db, owner_hash, job["symbol"])
        view = db.scalar(select(OwnerView).where(OwnerView.id == job["view_id"], OwnerView.owner_hash == owner_hash, OwnerView.status == ACTIVE))
        if view is None:
            stats["dropped"] += len(results)
            return 0
        live = set(db.scalars(select(ViewAssumption.id).where(ViewAssumption.id.in_(ids), ViewAssumption.owner_hash == owner_hash,
                                                              ViewAssumption.view_id == view.id, ViewAssumption.status == ACTIVE)))
        have = set(db.scalars(select(ViewAssumptionCheck.assumption_id).where(ViewAssumptionCheck.assumption_id.in_(ids),
                                                                               ViewAssumptionCheck.accession_number == job["accession"])))
        written, changes = [], []
        for result in results:
            key = uuid.UUID(result["assumption"]["id"])
            if key not in live or key in have:
                stats["dropped"] += 1
                continue
            was, stale = _baseline(db, key, job["time"])
            row = ViewAssumptionCheck(
                owner_hash=owner_hash, assumption_id=key, view_id=view.id, symbol=job["symbol"], accession_number=job["accession"], form=job["form"],
                filed_at=job["time"], period_end=result["period_end"], verdict=result["verdict"], judged_by=result["judged_by"],
                evidence=result["evidence"], reason=" ".join(result["reason"].split())[:owner_thesis.REASON_MAX_CHARS], flags=result["flags"],
                model=result["model"], created_at=now)
            db.add(row)
            written.append(row)
            if not stale and ((result["verdict"] == "broken" and was != "broken") or (result["verdict"] == "holds" and was == "broken")):
                changes.append({"assumption_id": str(key), "text": result["assumption"]["text"], "verdict": result["verdict"], "was": was,
                                "reason": row.reason, "evidence": result["evidence"], "flags": result["flags"]})
        if written:
            db.flush()
            if changes:
                _notify(db, owner_hash, job, changes, now)
                for row in written:
                    if str(row.assumption_id) in {c["assumption_id"] for c in changes}:
                        row.notified_at = now
                stats["notified"] += 1
        db.commit()
        return len(written)


# --- the run ----------------------------------------------------------------------------------------------------

def run(owner_hash: str, now: datetime | None = None) -> dict:
    """One pass for one owner.  Returns the counts ``{groups, work, written, notified, pending, retry, backed_off, superseded, dropped, errors}``.
    A group that raises is logged by class name and skipped; the others go on."""
    now = _aware(now or datetime.now(UTC))
    stats = dict.fromkeys(("written", "notified", "pending", "retry", "backed_off", "superseded", "dropped", "errors"), 0)
    jobs = _plan(owner_hash, now)
    work, per_symbol = 0, {}
    for job in jobs:
        if work >= MAX_WORK_PER_RUN:
            break
        if per_symbol.get(job["symbol"], 0) >= MAX_FILINGS_PER_SYMBOL:
            continue
        try:
            cost = _work(owner_hash, job, now, stats)
            work += cost
            per_symbol[job["symbol"]] = per_symbol.get(job["symbol"], 0) + cost
        except Exception as exc:  # noqa: BLE001 - one company must not stop the others
            log.warning("thesis scan failed for %s: %s", job["symbol"], type(exc).__name__)
            stats["errors"] += 1
    return {"groups": len(jobs), "work": work, **stats}
