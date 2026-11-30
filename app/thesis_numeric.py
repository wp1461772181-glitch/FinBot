"""Thesis tracking WP3: the numeric check of one assumption against one filing, by code alone (design 4.2, rulings 7, 8, 18).

A pure read: no write, no model, no arithmetic that makes a figure (only a Decimal comparison and the writing of numbers).  It reads the rows
``company_facts`` already stored.  The only way it says ``broken`` is a stored, ``ok`` figure that fails the comparison literally; every doubt
(a row that failed its own check, a missing figure, a unit that is not dollars, an assumption it cannot read) is ``unknown`` with the reason.

Which quarter a filing reports (rule 1).  ``company_facts`` keys a row by (metric, period_end, span) and stamps it with the accession of the
filing it was taken from; where several filings state one period the newest periodic filing wins (``company_facts._stated``: ``setdefault``
over the filings newest first), so a filing's comparative columns (the year-ago quarter, restated) are stamped with the *newer* filing's
accession only when that one repeats them, and otherwise keep this filing's.  Hence the quarter of filing F is the newest ``period_end`` among
``CompanyFact(metric='revenue', span='quarter', accession_number=F)``, any status.  Two traps are closed here:
* a 10-K states no quarter: its Q4 is the derived ``annual - ytd9`` row, stamped with the later parent's accession (the 10-K,
  ``company_facts._derive``: ``later = big if big.filed_at >= small.filed_at``);
* if the filing's own current quarter has no revenue row (so only a comparative carries its accession), "newest" would be last year's quarter
  and the verdict would be about the wrong period.  So the picked ``period_end`` must equal the filing's own period end, the newest end among
  all its figures (``figure_rows``); otherwise the figures are not in yet (``pending``).

Superseded (8-K).  ``company_facts._stated`` takes a press release's rows only while ``max(period_end of its rows) > latest_report`` where
``latest_report`` is the newest ``period_end`` of any periodic filing's figures.  Once a 10-Q/10-K reaches that period (or any later one) the
release's rows are all dropped, its accession vanishes from ``company_facts``, and it can never come back.  The check reproduces that rule from
the stored filings (same ``_filings`` and ``figure_rows``) and answers ``superseded`` only when the release has no row in ``company_facts``
and the rule says it is dropped; an 8-K that merely has not been turned into rows yet is ``pending``.  (If the facts are stale and still hold
the release's rows, the release is checked as a release; the 10-Q's own check follows, ruling 7 and design 4.6.)

Comparison.  ``gt gte lt lte`` are literal; ``between`` is inclusive at both ends.  Decimals are compared as stored, no tolerance and no
rounding.  Units: usd in dollars (a row whose unit is not USD is ``unknown``), ratio as a decimal (0.70), pp as points (the stored ratio is
already x100).
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import UUID

from sqlalchemy import select

from . import company_facts as cf, thesis_metrics as metrics
from .agent_workflow.financials import PRESS_RELEASE_BASIS, figure_rows
from .database import SessionLocal
from .models import CompanyFact, CompanyRatio, SecFilingInventory

REASON_MAX = 240
FLAG_UNAUDITED = "basis_unaudited"
FLAG_CAUTION = "caution_mark"
FLAG_OTHER_FILING = "from_other_filing"
_QUOTE_MAX = 160       # how much of a stored reason an ``unknown`` line quotes, so the whole line stays inside REASON_MAX
_COVERED_FORMS = cf.PERIODIC_FORMS + ("8-K",)
_INSTANT = ("total_assets", "cash_and_equivalents", "total_liabilities", "stockholders_equity")


# --- the filing ------------------------------------------------------------------------------------------------

def _filing_row(db, symbol: str, accession: str):
    return db.scalars(select(SecFilingInventory).where(
        SecFilingInventory.symbol == symbol, SecFilingInventory.accession_number == accession)).first()


def _as_filing(row) -> dict:
    return {"id": row.id, "symbol": row.symbol, "form": row.form, "accession_number": row.accession_number, "filed_at": row.filed_at,
            "source_url": row.source_url, "content_source_url": row.content_source_url, "content_financials": row.content_financials}


def _own_rows(filing: dict) -> list[dict]:
    """The figure rows ``company_facts`` would read from this filing (a release only counts its press-release-basis rows)."""
    rows = figure_rows(filing)
    if filing["form"] == "8-K":
        rows = [r for r in rows if r.get("basis") == PRESS_RELEASE_BASIS]
    return rows


def _own_end(rows: list[dict]) -> date | None:
    """The period end of the filing itself: the newest end among all its figures (``other`` spans included, so an odd row can only make the
    filing look *not yet covered*, never make a comparative look like the filing's quarter)."""
    ends = [r["period_end"][:10] for r in rows if r.get("period_end")]
    return date.fromisoformat(max(ends)) if ends else None


def _dropped_release(db, symbol: str, filing: dict, rows: list[dict]) -> bool:
    """``company_facts._stated``'s rule for an 8-K: its rows are taken only while its newest period is ahead of every periodic report."""
    counted = [r for r in rows if r["period_span"] != "other"]
    if not counted:
        return False
    latest_report = ""
    for periodic in cf._filings(db, symbol):
        if periodic["form"] in cf.PERIODIC_FORMS:
            for row in figure_rows(periodic):
                latest_report = max(latest_report, row["period_end"][:10])
    return max(r["period_end"][:10] for r in counted) <= latest_report


def _anchor(db, symbol: str, accession: str):
    """The quarter this filing reports: its newest ``span='quarter'`` revenue row, any status (see the module doc)."""
    return db.scalars(select(CompanyFact).where(
        CompanyFact.symbol == symbol, CompanyFact.metric == "revenue", CompanyFact.span == "quarter",
        CompanyFact.accession_number == accession).order_by(CompanyFact.period_end.desc())).first()


def _held_by_later_periodic(db, symbol: str, row, holder) -> bool:
    """True only for a real restatement: the revenue row of this filing's quarter carries the accession of a PERIODIC filing filed strictly
    later than ``row``.  A press-release row, a periodic filing filed earlier (or the same day), or an accession the inventory does not know
    is stale facts, not a restatement."""
    accession, basis = holder
    if basis == PRESS_RELEASE_BASIS:
        return False
    other = _filing_row(db, symbol, accession)
    return other is not None and other.form in cf.PERIODIC_FORMS and other.filed_at is not None and row.filed_at is not None \
        and other.filed_at > row.filed_at


def _resolve(db, symbol: str, accession: str) -> dict:
    """What is known about one filing: ``{"state": "pending"|"superseded"|"ready", ...}`` plus the inventory row's fields and, when ready, the anchor."""
    row = _filing_row(db, symbol, accession)
    if row is None:
        return {"state": "pending", "why": "filing_unknown", "filing": None}
    info = {"filing": row, "form": row.form, "filed_at": row.filed_at, "source_url": row.source_url}
    if row.form not in _COVERED_FORMS:
        return {**info, "state": "pending", "why": "form_not_covered"}
    anchor = _anchor(db, symbol, accession)
    filing = _as_filing(row)
    rows = _own_rows(filing) if row.content_status == "fetched" and row.content_financials else []
    end = _own_end(rows)
    if anchor is not None and end is not None and anchor.period_end == end:
        return {**info, "state": "ready", "anchor": anchor}
    if row.content_status != "fetched":
        return {**info, "state": "pending", "why": "not_fetched"}
    if not rows:
        return {**info, "state": "pending", "why": "no_figures"}
    if anchor is None and row.form == "8-K" and _dropped_release(db, symbol, filing, rows):
        return {**info, "state": "superseded"}
    if anchor is None:
        holder = db.execute(select(CompanyFact.accession_number, CompanyFact.basis).where(
            CompanyFact.symbol == symbol, CompanyFact.metric == "revenue", CompanyFact.span == "quarter", CompanyFact.period_end == end)).first()
        if holder is not None and _held_by_later_periodic(db, symbol, row, holder):
            # A newer periodic report restated this filing's quarter and took the row's accession: the figure exists, but not as this filing's.
            return {**info, "state": "pending", "why": "period_taken_by_later_filing"}
        # No row yet, or the row is held by an earlier filing or a press-release row: the facts are stale (this filing's figures are stored, the
        # rebuild has not run or failed), which a later ``company_facts.refresh`` fixes.
        return {**info, "state": "pending", "why": "facts_not_ready"}
    return {**info, "state": "pending", "why": "current_quarter_missing"}


def filing_status(symbol: str, accession_number: str, *, db=None) -> dict:
    """For the scan (WP5): is this filing's quarter in ``company_facts`` yet, and what is the filing?
    ``{known, form, filed_at, source_url, state, why}`` with ``state`` in ``ready`` / ``pending`` / ``superseded`` (``why`` is a code on pending).
    Which ``why`` codes WP5 may retry and which are settled (waiting does not change them):
    * retryable: ``filing_unknown`` (the inventory has not listed it yet), ``not_fetched`` (content not downloaded yet), ``facts_not_ready``
      (this filing's figures are stored but ``company_facts`` still holds that quarter from an earlier filing or a press release, or has no
      row yet: ``company_facts.refresh`` has not rebuilt, or failed);
    * permanent: ``form_not_covered`` (not a 10-Q/10-K/8-K), ``no_figures`` (fetched, nothing readable in it), ``period_taken_by_later_filing``
      (a periodic report filed later restated this quarter and owns its row for good), ``current_quarter_missing`` (the filing's own quarter has
      no revenue row although its comparatives do; only a re-fetch of the filing changes that).
    Read only."""
    symbol = (symbol or "").strip().upper()
    session = db or SessionLocal()
    try:
        found = _resolve(session, symbol, str(accession_number or "").strip())
        return {"known": found["filing"] is not None, "form": found.get("form"), "filed_at": found.get("filed_at"), "source_url": found.get("source_url"),
                "state": found["state"], "why": found.get("why")}
    finally:
        if db is None:
            session.close()


# --- reading the assumption ------------------------------------------------------------------------------------

def _decimal(value) -> Decimal | None:
    if value is None or isinstance(value, bool) or (isinstance(value, str) and not value.strip()):
        return None
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _plain(number: Decimal) -> str:
    return format(number.normalize(), "f") if number != 0 else "0"


def holds(comparator: str, value: Decimal, low: Decimal, high: Decimal | None) -> bool | None:
    """The literal comparison; ``between`` includes both ends.  None for a comparator it does not know."""
    if comparator == "gt":
        return value > low
    if comparator == "gte":
        return value >= low
    if comparator == "lt":
        return value < low
    if comparator == "lte":
        return value <= low
    if comparator == "between" and high is not None:
        return low <= value <= high
    return None


def _fiscal_label(anchor) -> str:
    if anchor.fiscal_year and anchor.fiscal_period:
        return f"FY{anchor.fiscal_year} {anchor.fiscal_period}"
    return anchor.period_end.isoformat()


def _quote(text) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= _QUOTE_MAX else text[:_QUOTE_MAX - 1] + "…"


def _where(form: str | None, basis: str | None, label: str) -> str:
    """The bracket after the figure: fiscal quarter, form, and the unaudited note for a press release number."""
    parts = [label, form or "申报"]
    if basis == PRESS_RELEASE_BASIS:
        parts[-1] = f"{form} 新闻稿数字，未经审计" if form == "8-K" else f"{form}，含新闻稿数字，未经审计"
    return "（" + "，".join(parts) + "）"


def _name(metric: str, instant: bool) -> str:
    base = metrics.label_of(metric).removeprefix("单季")
    return f"本季末{base}" if instant else f"本季{base}"


def _cut(text: str) -> str:
    return text if len(text) <= REASON_MAX else text[:REASON_MAX - 1] + "…"


def _evidence(metric: str, anchor, source, kind: str, value, status: str, comparator, low, high, source_url, basis, form, accession) -> dict:
    return {"metric": metric, "label": metrics.label_of(metric), "period_end": anchor.period_end.isoformat(), "fiscal_label": _fiscal_label(anchor),
            "value": _plain(value) if value is not None else None, "unit": metrics.unit_of(metric), "basis": basis, "stored_status": status,
            "table": kind, "fact_id": str(source.id) if kind == "company_facts" else None,
            "ratio_id": str(source.id) if kind == "company_ratios" else None, "revenue_fact_id": str(anchor.id),
            "accession_number": accession, "form": form, "source_url": source_url, "comparator": comparator,
            "threshold_low": _plain(low) if low is not None else None, "threshold_high": _plain(high) if high is not None else None}


def _done(verdict: str, anchor, reason: str, evidence: dict | None, flags: list[str], filing: dict) -> dict:
    return {"state": "done", "verdict": verdict, "period_end": anchor.period_end, "form": filing["form"], "filed_at": filing["filed_at"],
            "evidence": evidence or {}, "reason": _cut(reason), "flags": flags}


def _unreadable(anchor, metric, comparator, low, high, label: str, filing_row) -> dict:
    """``unknown`` for an assumption the code cannot read (or cannot compare): never ``broken``.  Says which quarter was meant like every other line."""
    name = _name(metric, metric in _INSTANT) if isinstance(metric, str) and metric in metrics.METRICS else "本季"
    reason = f"判断不了：{name}{_where(filing_row.form, None, label)}——这条依据的指标、比较方式或阈值读不出来，代码没法核（请到依据里重新确认）"
    evidence = {"metric": metric if isinstance(metric, str) else None, "comparator": comparator if isinstance(comparator, str) else None,
                "threshold_low": _plain(low) if low is not None else None, "threshold_high": _plain(high) if high is not None else None,
                "period_end": anchor.period_end.isoformat(), "fiscal_label": label, "form": filing_row.form,
                "accession_number": filing_row.accession_number}
    return _done("unknown", anchor, reason, evidence, ["assumption_unreadable"], {"form": filing_row.form, "filed_at": filing_row.filed_at})


def _parents(db, ratio) -> list:
    ids = [UUID(str(p)) for p in ratio.parents or [] if _is_uuid(p)]
    return list(db.scalars(select(CompanyFact).where(CompanyFact.id.in_(ids)))) if ids else []


def _marked(db, anchor, source, kind: str) -> str | None:
    """The caution sentence a stored figure carries (``company_facts.is_mark``): on the figure itself, or for a ratio on its revenue and its parents."""
    candidates = [source] if kind == "company_facts" else [anchor]
    if kind == "company_ratios":
        ids = []
        for parent in source.parents or []:
            try:
                ids.append(UUID(str(parent)))
            except ValueError:
                continue
        if ids:
            candidates += list(db.scalars(select(CompanyFact).where(CompanyFact.id.in_(ids))))
    for fact in candidates:
        if fact.status == "ok" and cf.is_mark(fact.reason):
            return fact.reason
    return None


def check(symbol: str, assumption: dict, accession_number: str, *, db=None) -> dict:
    """Check one numeric assumption (``metric``, ``comparator``, ``threshold_low``, ``threshold_high``: Decimal, int or decimal string) against
    the quarter that filing ``accession_number`` reports.  Returns ``{"state": "pending", "why": code}``, ``{"state": "superseded"}`` or
    ``{"state": "done", verdict, period_end, form, filed_at, evidence, reason, flags}`` (module doc).  Read only."""
    symbol = (symbol or "").strip().upper()
    accession = str(accession_number or "").strip()
    session = db or SessionLocal()
    try:
        found = _resolve(session, symbol, accession)
        if found["state"] == "pending":
            return {"state": "pending", "why": found["why"]}
        if found["state"] == "superseded":
            return {"state": "superseded"}
        return _check_ready(session, symbol, assumption or {}, accession, found)
    finally:
        if db is None:
            session.close()


def _check_ready(db, symbol: str, assumption: dict, accession: str, found: dict) -> dict:
    anchor, filing_row = found["anchor"], found["filing"]
    filing = {"form": filing_row.form, "filed_at": filing_row.filed_at}
    metric, comparator = assumption.get("metric"), assumption.get("comparator")
    label = _fiscal_label(anchor)
    unit = metrics.unit_of(metric) if isinstance(metric, str) else None
    low, high = _decimal(assumption.get("threshold_low")), _decimal(assumption.get("threshold_high"))
    readable = unit is not None and comparator in metrics.COMPARATORS and low is not None and (comparator != "between" or (high is not None and low < high)) \
        and (comparator == "between" or high is None)
    flags: list[str] = []
    if not readable:
        return _unreadable(anchor, metric, comparator, low, high, label, filing_row)
    instant = metric in _INSTANT
    # Read the stored row (never a float, never recomputed).
    if unit == metrics.USD:
        kind, source = "company_facts", db.scalars(select(CompanyFact).where(
            CompanyFact.symbol == symbol, CompanyFact.metric == metric, CompanyFact.period_end == anchor.period_end,
            CompanyFact.span == ("instant" if instant else "quarter"))).first()
    else:
        kind, source = "company_ratios", db.scalars(select(CompanyRatio).where(
            CompanyRatio.symbol == symbol, CompanyRatio.name == metric, CompanyRatio.period_end == anchor.period_end, CompanyRatio.span == "quarter")).first()
    name = _name(metric, instant)
    if source is None:
        if anchor.basis == PRESS_RELEASE_BASIS:
            flags.append(FLAG_UNAUDITED)
            reason = f"判断不了：{name}{_where(anchor.form, anchor.basis, label)}——新闻稿里没有这个数，10-Q 出来后会再核"
        else:
            reason = f"判断不了：{name}{_where(anchor.form, anchor.basis, label)}——这份申报里没有取到这个数"
        return _done("unknown", anchor, reason, _evidence(metric, anchor, anchor, "none", None, "missing", comparator, low, high, anchor.source_url,
                                                          anchor.basis, anchor.form, anchor.accession_number), flags, filing)
    form = source.form if kind == "company_facts" else anchor.form
    accession_of = source.accession_number if kind == "company_facts" else anchor.accession_number
    url = source.source_url if kind == "company_facts" else (anchor.source_url or filing_row.source_url)
    basis = source.basis
    if basis == PRESS_RELEASE_BASIS:
        flags.append(FLAG_UNAUDITED)
    others: list[tuple[str, str | None]] = []          # (accession, form) of the filings the figure really comes from, when not the checked one
    if kind == "company_facts":
        if accession_of != accession:
            others.append((accession_of, form))
    else:
        # A ratio is anchored on this filing, but it was built from parent facts that a later filing may have restated.  Only the parents of the
        # checked quarter itself count: the base of a qoq/yoy ratio (the earlier quarter) belongs to an earlier filing by nature.
        for parent in _parents(db, source):
            if parent.period_end == anchor.period_end and parent.accession_number != accession and (parent.accession_number, parent.form) not in others:
                others.append((parent.accession_number, parent.form))
        others.sort(reverse=True)           # deterministic: the newest accession number first
        if others:
            accession_of, form = others[0]
    if others:
        flags.append(FLAG_OTHER_FILING)
    mark = _marked(db, anchor, source, kind)
    if mark:
        flags.append(FLAG_CAUTION)
    evidence = _evidence(metric, anchor, source, kind, source.value, source.status, comparator, low, high, url, basis, form, accession_of)
    if mark:
        evidence["caution"] = mark
    if others:
        evidence["checked_accession"] = accession
        evidence["source_accessions"] = [{"accession_number": a, "form": f} for a, f in others]
    bracket = _where(form, basis, label)
    if source.status != "ok" or source.value is None:
        stored = source.reason
        if kind == "company_ratios" and source.status == "check_failed":
            parent_reasons = [f.reason for f in db.scalars(select(CompanyFact).where(CompanyFact.id.in_([UUID(str(p)) for p in source.parents or [] if _is_uuid(p)])))
                              if f.status == "check_failed" and f.reason]
            if parent_reasons:
                stored = f"{stored}；{parent_reasons[0]}"
        return _done("unknown", anchor, f"判断不了：{name}{bracket}库里没有可用的数——库里记的原因：{_quote(stored or source.status)}", evidence, flags, filing)
    if unit == metrics.USD and (source.unit or "").upper() != "USD":
        return _done("unknown", anchor, f"判断不了：{name}{bracket}这份申报不是以美元计（{source.unit or '单位未知'}），不和美元阈值比", evidence, flags, filing)
    value = Decimal(source.value)
    ok = holds(comparator, value, low, high)
    if ok is None:          # a comparison the code could not make is never a failed one
        return _unreadable(anchor, metric, comparator, low, high, label, filing_row)
    shown, ends = metrics.format_against(metric, value, [low] if comparator != "between" else [low, high])
    if comparator == "between":
        phrase = f"在 {ends[0]} 至 {ends[1]} 之间" if ok else f"不在 {ends[0]} 至 {ends[1]} 之间"
    else:
        phrase = f"{metrics._HOLDS[comparator] if ok else metrics._NEGATION[comparator]} {ends[0]}"
    head = "成立" if ok else "不成立"
    reason = f"{head}：{name} {shown}{bracket}，{phrase}"
    evidence["value_shown"] = shown
    return _done("holds" if ok else "broken", anchor, reason, evidence, flags, filing)


def _is_uuid(value) -> bool:
    try:
        UUID(str(value))
        return True
    except ValueError:
        return False
