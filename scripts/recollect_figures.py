"""Collect the XBRL figures of a company's stored filings again and rebuild its facts (after a change to how figures are chosen:
11-29, revenue takes the total when two revenue tags state the same period).

    python scripts/recollect_figures.py GPRE BE              # preview: what would change, nothing written
    python scripts/recollect_figures.py GPRE BE --write      # store the new figures and rebuild company_facts for each symbol

Only the figures of 10-K / 10-Q / 20-F filings whose body is already stored are asked for again (one SEC request per tag); the bodies are
not fetched.  A filing SEC does not answer for keeps the figures it has.  The preview prints, per filing and metric, the tag and the newest
period's value before and after.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


def _newest(figure: dict) -> tuple:
    periods = [p for p in figure.get("periods") or [] if isinstance(p, dict)]
    top = max(periods, key=lambda p: (str(p.get("end")), str(p.get("start") or "")), default={})
    return figure.get("concept"), top.get("start"), top.get("end"), top.get("value")


def _shown(entry: tuple | None) -> str:
    if not entry:
        return "(none)"
    concept, _start, end, value = entry
    return f"{concept} {value:,} ({end})" if isinstance(value, int) else f"{concept} {value} ({end})"


def changes(old: list | None, new: list | None) -> list[str]:
    """One line per metric whose tag or newest value differs between two stored payloads."""
    before = {f.get("metric"): _newest(f) for f in old or [] if isinstance(f, dict)}
    after = {f.get("metric"): _newest(f) for f in new or [] if isinstance(f, dict)}
    return [f"{metric}: {_shown(before.get(metric))} -> {_shown(after.get(metric))}"
            for metric in sorted(set(before) | set(after)) if before.get(metric) != after.get(metric)]


def _failed(symbol: str) -> list[str]:
    """The symbol's facts that fail a check now, one line each: printed before a write, to tell what the rebuild added or cleared."""
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import CompanyFact
    with SessionLocal() as db:
        rows = db.scalars(select(CompanyFact).where(CompanyFact.symbol == symbol, CompanyFact.status == "check_failed")
                          .order_by(CompanyFact.period_end.desc(), CompanyFact.metric)).all()
        return [f"{r.metric} {r.period_end} {r.span}" for r in rows]


def recollect(symbol: str, *, write: bool, provider=None) -> dict:
    from sqlalchemy import select

    from app import company_facts
    from app.database import SessionLocal
    from app.models import SecFilingInventory
    from app.sec_filings import SecEdgarProvider
    from app.xbrl_financials import FACT_FORMS, as_payload, collect, could_not_ask

    provider = provider or SecEdgarProvider()
    out = {"symbol": symbol, "filings": 0, "changed": [], "unanswered": 0}
    with SessionLocal() as db:
        filings = db.scalars(select(SecFilingInventory).where(
            SecFilingInventory.symbol == symbol, SecFilingInventory.form.in_(sorted(FACT_FORMS)), SecFilingInventory.content_status == "fetched",
            SecFilingInventory.content_financials.is_not(None)).order_by(SecFilingInventory.filed_at.desc())).all()
        for filing in filings:
            out["filings"] += 1
            errors: list = []
            payload = as_payload(collect(provider, filing.cik, form=filing.form, filed_at=filing.filed_at, errors=errors)) or None
            had = {f.get("metric") for f in filing.content_financials or [] if isinstance(f, dict)}
            got = {f.get("metric") for f in payload or []}
            if not payload or any(could_not_ask(exc) for exc in errors) or not had <= got:
                # SEC did not answer in full this time (a rate limit, a timeout, a metric it gave before and not now): what is stored stays.
                out["unanswered"] += 1
                continue
            differ = changes(filing.content_financials, payload)
            if differ:
                out["changed"].append({"form": filing.form, "filed_at": filing.filed_at.isoformat(), "changes": differ})
                if write:
                    filing.content_financials = payload
        if write:
            db.commit()
    out["checks_before"] = _failed(symbol)
    if write:
        done = company_facts.refresh(symbol)
        out["facts"] = {k: done[k] for k in ("facts", "ratios", "check_failures", "cautions")}
    return out


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("symbols", nargs="+")
    parser.add_argument("--write", action="store_true", help="store the new figures and rebuild the facts (default: preview only)")
    args = parser.parse_args(argv)
    for symbol in args.symbols:
        result = recollect(symbol.strip().upper(), write=args.write)
        print(f"{result['symbol']}: {result['filings']} filings, {len(result['changed'])} with changes, {result['unanswered']} unanswered"
              + ("" if args.write else "  (preview, nothing written)"))
        for item in result["changed"]:
            print(f"  {item['form']} {item['filed_at']}")
            for line in item["changes"]:
                print(f"    {line}")
        print(f"  failed checks before: {result['checks_before'] or 'none'}")
        if args.write:
            facts = result["facts"]
            print(f"  facts rebuilt: {facts['facts']} facts, {facts['ratios']} ratios, {len(facts['check_failures'])} failed checks, {len(facts['cautions'])} marks")
            for kind in ("check_failures", "cautions"):
                for item in facts[kind]:
                    print(f"    {'failed check' if kind == 'check_failures' else 'mark'}: {item['metric']} {item['period_end']} {item['span']}: {item['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
