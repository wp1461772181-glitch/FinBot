"""Thesis tracking WP3: the numeric check by code (``app/thesis_numeric.py``).  Disposable Postgres, no network, no model.

Filings are seeded as stored ``content_financials`` and turned into facts by the real ``company_facts.refresh``, so the period and derivation
logic the check leans on is exercised for real; a few tests then change a stored row directly to reach a state the builder only makes rarely.
"""
import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import delete, select, update

from app import company_facts as cf
from app import thesis_metrics as metrics
from app import thesis_numeric as numeric
from app.database import Base, SessionLocal, engine
from app.models import CompanyFact, CompanyRatio, SecFilingInventory
from tests.sw1_filings import drop, new_symbol, p, seed

FORBIDDEN = ("买入", "卖出", "买进", "卖掉", "证伪", "看法被", "建议", "应该")


@pytest.fixture
def world(disposable_database):
    Base.metadata.create_all(engine)
    made = {"ids": [], "symbols": []}

    def put(filings, symbol=None, refresh=True):
        symbol = symbol or new_symbol()
        made["symbols"].append(symbol)
        made["ids"] += seed(symbol, filings)
        if refresh:
            cf.refresh(symbol)
        return symbol
    yield put
    drop(made["ids"])
    with SessionLocal() as db:
        for symbol in made["symbols"]:
            db.execute(delete(CompanyFact).where(CompanyFact.symbol == symbol))
            db.execute(delete(CompanyRatio).where(CompanyRatio.symbol == symbol))
        db.commit()


def flow(metric, periods, unit="USD"):
    return {"metric": metric, "label": metric, "concept": f"us-gaap:{metric}", "unit": unit, "periods": periods}


def press(metric, end, value, months, fy, fp):
    period = {"unit": "USD", "value": value, "start": None, "end": end, "fiscal_period": fp, "fiscal_year": fy,
              "basis": "press_release_unaudited", "span_months": months}
    return {"metric": metric, "label": metric, "concept": "press_release", "unit": "USD", "basis": "press_release_unaudited", "periods": [period]}


def accession(symbol, form, filed=None):
    with SessionLocal() as db:
        query = select(SecFilingInventory.accession_number).where(SecFilingInventory.symbol == symbol, SecFilingInventory.form == form)
        if filed:
            query = query.where(SecFilingInventory.filed_at == filed)
        return db.scalars(query.order_by(SecFilingInventory.filed_at.desc())).first()


def run(symbol, accession_number, metric, comparator, low, high=None):
    """check() with the guarantees every result must keep: JSON-safe evidence, a reason inside 240 characters, none of the forbidden words."""
    result = numeric.check(symbol, {"metric": metric, "comparator": comparator, "threshold_low": low, "threshold_high": high}, accession_number)
    if result["state"] == "done":
        json.dumps(result["evidence"])
        assert 0 < len(result["reason"]) <= 240, result["reason"]
        assert not [w for w in FORBIDDEN if w in result["reason"]], result["reason"]
        assert result["verdict"] in ("holds", "broken", "unknown")
    return result


# --- one 10-Q with every figure the catalog names ----------------------------------------------------------------

Q3_START, Q3_END = "2026-03-29", "2026-06-27"
PY_START, PY_END = "2025-03-30", "2025-06-28"
Q2_START, Q2_END = "2025-12-28", "2026-03-28"


def q3_10q(extra=()):
    """FY2026 Q3 10-Q (September year end) with the year-ago comparative, a nine-month figure and the balance sheet date."""
    return [
        flow("revenue", [p(Q3_START, Q3_END, 100_000, 2026, "Q3"), p(PY_START, PY_END, 80_000, 2026, "Q3"), p("2025-09-28", Q3_END, 348_000, 2026, "Q3")]),
        flow("cost_of_revenue", [p(Q3_START, Q3_END, 40_000, 2026, "Q3"), p(PY_START, PY_END, 36_000, 2026, "Q3")]),
        flow("gross_profit", [p(Q3_START, Q3_END, 60_000, 2026, "Q3"), p(PY_START, PY_END, 44_000, 2026, "Q3"), p("2025-09-28", Q3_END, 170_000, 2026, "Q3")]),
        flow("operating_income", [p(Q3_START, Q3_END, 30_000, 2026, "Q3"), p(PY_START, PY_END, 20_000, 2026, "Q3")]),
        flow("net_income", [p(Q3_START, Q3_END, 20_000, 2026, "Q3"), p(PY_START, PY_END, 16_000, 2026, "Q3")]),
        flow("operating_cash_flow", [p(Q3_START, Q3_END, 25_000, 2026, "Q3"), p(PY_START, PY_END, 21_000, 2026, "Q3")]),
        flow("total_assets", [p(None, Q3_END, 500_000, 2026, "Q3")]),
        flow("cash_and_equivalents", [p(None, Q3_END, 90_000, 2026, "Q3")]),
        flow("total_liabilities", [p(None, Q3_END, 300_000, 2026, "Q3")]),
        flow("stockholders_equity", [p(None, Q3_END, 200_000, 2026, "Q3")]),
        *extra]


def q2_10q():
    return [flow("revenue", [p(Q2_START, Q2_END, 90_000, 2026, "Q2")]), flow("gross_profit", [p(Q2_START, Q2_END, 50_000, 2026, "Q2")]),
            flow("net_income", [p(Q2_START, Q2_END, 10_000, 2026, "Q2")])]


@pytest.fixture
def aapl(world):
    symbol = world([{"form": "10-Q", "filed": date(2026, 5, 2), "figures": q2_10q()}, {"form": "10-Q", "filed": date(2026, 8, 1), "figures": q3_10q()}])
    return symbol, accession(symbol, "10-Q", date(2026, 8, 1))


_QOQ_PP = (Decimal("0.6") - Decimal("0.55555556")) * 100
EXPECTED = {
    "revenue": "100000", "cost_of_revenue": "40000", "gross_profit": "60000", "operating_income": "30000", "net_income": "20000",
    "operating_cash_flow": "25000", "total_assets": "500000", "cash_and_equivalents": "90000", "total_liabilities": "300000",
    "stockholders_equity": "200000", "gross_margin": "0.6", "operating_margin": "0.3", "net_margin": "0.2", "revenue_yoy": "0.25",
    "revenue_qoq": "0.11111111", "net_income_yoy": "0.25", "net_income_qoq": "1", "gross_margin_change_yoy_pp": "5",
    "gross_margin_change_qoq_pp": format(_QOQ_PP.normalize(), "f"),
}


def test_the_catalog_and_the_expectations_name_the_same_keys():
    assert set(EXPECTED) == set(metrics.METRICS)


@pytest.mark.parametrize("key", list(EXPECTED))
def test_every_catalog_key_reads_its_own_row(aapl, key):
    symbol, acc = aapl
    result = run(symbol, acc, key, "gte", "0")
    assert result["state"] == "done" and result["verdict"] == "holds", result
    evidence = result["evidence"]
    assert evidence["value"] == EXPECTED[key] and evidence["metric"] == key and evidence["unit"] == metrics.unit_of(key)
    assert evidence["period_end"] == Q3_END and evidence["fiscal_label"] == "FY2026 Q3" and evidence["form"] == "10-Q"
    assert evidence["accession_number"] == acc and evidence["source_url"] and evidence["basis"] == "reported"
    table = "company_facts" if metrics.unit_of(key) == metrics.USD else "company_ratios"
    assert evidence["table"] == table and bool(evidence["fact_id"]) == (table == "company_facts") and bool(evidence["ratio_id"]) == (table == "company_ratios")
    assert result["period_end"] == date(2026, 6, 27) and result["form"] == "10-Q" and result["filed_at"] == date(2026, 8, 1) and result["flags"] == []
    assert "本季" in result["reason"] and "FY2026 Q3" in result["reason"]


def test_instant_metrics_come_from_the_instant_span_not_a_quarter(aapl):
    symbol, acc = aapl
    with SessionLocal() as db:
        rows = db.scalars(select(CompanyFact).where(CompanyFact.symbol == symbol, CompanyFact.metric == "total_assets")).all()
    assert [(r.span, r.period_end) for r in rows] == [("instant", date(2026, 6, 27))]
    assert run(symbol, acc, "total_assets", "gte", "500000")["verdict"] == "holds"
    assert "本季末总资产" in run(symbol, acc, "total_assets", "gte", "500000")["reason"]


# --- comparators at the edge --------------------------------------------------------------------------------------

@pytest.mark.parametrize("comparator,threshold,verdict", [
    ("gt", "0.6", "broken"), ("gt", "0.59999999", "holds"), ("gt", "0.60000001", "broken"),
    ("gte", "0.6", "holds"), ("gte", "0.59999999", "holds"), ("gte", "0.60000001", "broken"),
    ("lt", "0.6", "broken"), ("lt", "0.59999999", "broken"), ("lt", "0.60000001", "holds"),
    ("lte", "0.6", "holds"), ("lte", "0.59999999", "broken"), ("lte", "0.60000001", "holds"),
])
def test_each_comparator_at_just_below_and_just_above_the_threshold(aapl, comparator, threshold, verdict):
    symbol, acc = aapl
    result = run(symbol, acc, "gross_margin", comparator, threshold)
    assert result["verdict"] == verdict, result["reason"]
    assert result["reason"].startswith("成立" if verdict == "holds" else "不成立")


@pytest.mark.parametrize("low,high,verdict", [
    ("0.6", "0.7", "holds"), ("0.5", "0.6", "holds"), ("0.5", "0.7", "holds"), ("0.60000001", "0.7", "broken"), ("0.5", "0.59999999", "broken"),
    ("0.1", "0.2", "broken"), ("0.9", "1", "broken"),
])
def test_between_includes_both_ends(aapl, low, high, verdict):
    symbol, acc = aapl
    result = run(symbol, acc, "gross_margin", "between", low, high)
    assert result["verdict"] == verdict, result["reason"]
    assert ("之间" in result["reason"]) and (("不在" in result["reason"]) == (verdict == "broken"))


def test_the_threshold_may_be_a_decimal_string_a_decimal_an_int_or_a_float(aapl):
    symbol, acc = aapl
    for given in ("0.60", Decimal("0.6"), 0.6):
        assert run(symbol, acc, "gross_margin", "gte", given)["verdict"] == "holds"
        assert run(symbol, acc, "gross_margin", "gt", given)["verdict"] == "broken"
    assert run(symbol, acc, "revenue", "gte", 100_000)["verdict"] == "holds"


def test_units_ratio_is_a_decimal_pp_is_points_usd_is_dollars(aapl):
    symbol, acc = aapl
    # ratio 0.70 against a 60% margin: broken; the same number written as 70 would be a percent, not a ratio
    assert run(symbol, acc, "gross_margin", "gte", "0.70")["verdict"] == "broken"
    # pp: the stored change is already x100, so 5 means five points and it equals the threshold
    at = run(symbol, acc, "gross_margin_change_yoy_pp", "gte", "5")
    assert at["verdict"] == "holds" and "5 个百分点" in at["reason"]
    assert run(symbol, acc, "gross_margin_change_yoy_pp", "gt", "5")["verdict"] == "broken"
    assert run(symbol, acc, "gross_margin_change_yoy_pp", "gt", "0.05")["verdict"] == "holds"       # 0.05 points, not 5%
    # usd: dollars
    assert run(symbol, acc, "revenue", "gte", "100000")["verdict"] == "holds"
    assert run(symbol, acc, "revenue", "gt", "100000")["verdict"] == "broken"
    assert run(symbol, acc, "revenue", "gte", "1000000000")["verdict"] == "broken"


# --- reason lines ------------------------------------------------------------------------------------------------

def test_reason_lines_are_exact(aapl):
    symbol, acc = aapl
    assert run(symbol, acc, "gross_margin", "gte", "0.7")["reason"] == "不成立：本季毛利率 60%（FY2026 Q3，10-Q），低于 70%"
    assert run(symbol, acc, "revenue_yoy", "gte", "0.2")["reason"] == "成立：本季营收同比增速 25%（FY2026 Q3，10-Q），不低于 20%"
    assert run(symbol, acc, "gross_margin", "between", "0.5", "0.55")["reason"] == "不成立：本季毛利率 60%（FY2026 Q3，10-Q），不在 50% 至 55% 之间"
    assert run(symbol, acc, "revenue", "lt", "1000000")["reason"] == "成立：本季营收 $10 万（FY2026 Q3，10-Q），低于 $100 万"
    assert run(symbol, acc, "gross_margin_change_yoy_pp", "gt", "5")["reason"] == "不成立：本季毛利率同比变化 5 个百分点（FY2026 Q3，10-Q），不高于 5 个百分点"


def _gross_margin_filing(revenue, gross_profit, cost=None):
    figs = [flow("revenue", [p(Q3_START, Q3_END, revenue, 2026, "Q3")]), flow("gross_profit", [p(Q3_START, Q3_END, gross_profit, 2026, "Q3")])]
    if cost is not None:
        figs.append(flow("cost_of_revenue", [p(Q3_START, Q3_END, cost, 2026, "Q3")]))
    return [{"form": "10-Q", "filed": date(2026, 8, 1), "figures": figs}]


def test_a_value_that_rounds_to_the_threshold_is_written_with_more_digits(world):
    symbol = world(_gross_margin_filing(100_000, 69_996))
    acc = accession(symbol, "10-Q")
    result = run(symbol, acc, "gross_margin", "gte", "0.70")
    assert result["verdict"] == "broken"
    assert result["reason"] == "不成立：本季毛利率 69.996%（FY2026 Q3，10-Q），低于 70%"
    just_over = world(_gross_margin_filing(100_000, 70_004))
    over = run(just_over, accession(just_over, "10-Q"), "gross_margin", "gt", "0.70")
    assert over["verdict"] == "holds" and over["reason"] == "成立：本季毛利率 70.004%（FY2026 Q3，10-Q），高于 70%"
    equal = world(_gross_margin_filing(100_000, 70_000))
    same = run(equal, accession(equal, "10-Q"), "gross_margin", "gt", "0.70")
    assert same["verdict"] == "broken" and same["reason"] == "不成立：本季毛利率 70%（FY2026 Q3，10-Q），不高于 70%"


def test_the_writing_rule_extends_digits_for_usd_pp_and_between():
    shown, ends = metrics.format_against("revenue", Decimal("1229999999"), [Decimal("1230000000")])
    assert shown == "$12.29999999 亿" and ends == ["$12.3 亿"]
    shown, ends = metrics.format_against("gross_margin_change_yoy_pp", Decimal("4.99999"), [Decimal("5")])
    assert shown == "4.99999 个百分点" and ends == ["5 个百分点"]
    shown, ends = metrics.format_against("gross_margin", Decimal("0.60001"), [Decimal("0.5"), Decimal("0.60000")])
    assert shown == "60.001%" and ends == ["50%", "60%"]
    assert metrics.format_against("gross_margin", Decimal("0.6"), [Decimal("0.6")]) == ("60%", ["60%"])         # equal: nothing to separate
    assert metrics.format_value("gross_margin", Decimal("-0.00001")) == "0%"                                     # never '-0%'
    assert metrics.format_value("gross_margin", "0.682") == "68.2%" and metrics.format_value("revenue", 1.23e9) == "$12.3 亿"


def test_one_line_writes_its_dollar_figures_on_one_scale():
    # Across the 万/亿 boundary the two figures used to be written on different scales ('$10000 万' against '$1 亿').
    assert metrics.format_against("revenue", Decimal("99999600"), [Decimal("100000000")]) == ("$0.999996 亿", ["$1 亿"])
    assert metrics.format_against("revenue", Decimal("100000400"), [Decimal("100000000")]) == ("$1.000004 亿", ["$1 亿"])
    # Across the plain-dollar/万 boundary.
    assert metrics.format_against("revenue", Decimal("9999.6"), [Decimal("10000")]) == ("$0.99996 万", ["$1 万"])
    # Between: both ends and the value share the larger scale.
    assert metrics.format_against("revenue", Decimal("99999600"), [Decimal("50000000"), Decimal("100000000")]) == ("$0.999996 亿", ["$0.5 亿", "$1 亿"])
    # Figures far apart keep their own scales (nothing to confuse, and '$0 亿' would be wrong), and a single number is written as before.
    assert metrics.format_against("revenue", Decimal("50"), [Decimal("100000000")]) == ("$50", ["$1 亿"])
    assert metrics.format_against("revenue", Decimal("100000"), [Decimal("1000000")]) == ("$10 万", ["$100 万"])
    assert metrics.format_value("revenue", Decimal("99999600")) == "$10000 万" and metrics.format_value("revenue", 1.23e9) == "$12.3 亿"


def test_a_dollar_value_just_under_the_next_scale_is_not_written_on_a_different_scale(world):
    symbol = world([{"form": "10-Q", "filed": date(2026, 8, 1), "figures": [flow("revenue", [p(Q3_START, Q3_END, 99_999_600, 2026, "Q3")])]}])
    result = run(symbol, accession(symbol, "10-Q"), "revenue", "gte", "100000000")
    assert result["verdict"] == "broken" and result["reason"] == "不成立：本季营收 $0.999996 亿（FY2026 Q3，10-Q），低于 $1 亿"
    small = world([{"form": "10-Q", "filed": date(2026, 8, 1), "figures": [flow("revenue", [p(Q3_START, Q3_END, 9_999, 2026, "Q3")])]}])      # dollars are stored whole
    assert run(small, accession(small, "10-Q"), "revenue", "gte", "10000")["reason"] == "不成立：本季营收 $0.9999 万（FY2026 Q3，10-Q），低于 $1 万"


def test_a_rounding_case_for_usd_through_the_check(world):
    symbol = world([{"form": "10-Q", "filed": date(2026, 8, 1), "figures": [flow("revenue", [p(Q3_START, Q3_END, 1_229_999_999, 2026, "Q3")])]}])
    result = run(symbol, accession(symbol, "10-Q"), "revenue", "gte", "1230000000")
    assert result["verdict"] == "broken" and result["reason"] == "不成立：本季营收 $12.29999999 亿（FY2026 Q3，10-Q），低于 $12.3 亿"


# --- rows the builder could not use -------------------------------------------------------------------------------

def test_not_meaningful_growth_is_unknown_and_quotes_the_stored_reason(world):
    figs = q3_10q()
    figs[4] = flow("net_income", [p(Q3_START, Q3_END, 20_000, 2026, "Q3"), p(PY_START, PY_END, -5_000, 2026, "Q3")])
    symbol = world([{"form": "10-Q", "filed": date(2026, 8, 1), "figures": figs}])
    acc = accession(symbol, "10-Q")
    with SessionLocal() as db:
        stored = db.scalars(select(CompanyRatio).where(CompanyRatio.symbol == symbol, CompanyRatio.name == "net_income_yoy")).one()
    assert stored.status == "not_meaningful" and stored.value is None
    result = run(symbol, acc, "net_income_yoy", "gte", "0.1")
    assert result["verdict"] == "unknown" and stored.reason in result["reason"] and "no percentage on a zero or negative base" in result["reason"]
    assert result["reason"].startswith("判断不了：本季净利润同比增速（FY2026 Q3，10-Q）") and result["evidence"]["stored_status"] == "not_meaningful"
    assert f"库里记的原因：{stored.reason}" in result["reason"]          # the raw English note is introduced as the system's own, verbatim
    assert result["evidence"]["value"] is None


def test_check_failed_figures_are_unknown_with_the_stored_reason(world):
    symbol = world(_gross_margin_filing(100_000, 90_000, cost=40_000))          # 100000 - 40000 != 90000
    acc = accession(symbol, "10-Q")
    gross = run(symbol, acc, "gross_profit", "gte", "1")
    assert gross["verdict"] == "unknown" and "the three disagree" in gross["reason"] and gross["evidence"]["stored_status"] == "check_failed"
    margin = run(symbol, acc, "gross_margin", "gte", "0.5")
    assert margin["verdict"] == "unknown" and "check_failed" in margin["reason"] and "the three disagree" in margin["reason"]
    assert "库里记的原因：" in gross["reason"] and "库里记的原因：" in margin["reason"]
    assert run(symbol, acc, "revenue", "gte", "1")["verdict"] == "unknown"             # the revenue row itself is marked too
    assert run(symbol, acc, "gross_margin", "lt", "0.99")["verdict"] == "unknown"      # whatever the comparison would say


def test_a_missing_metric_in_a_10q_is_unknown(aapl):
    symbol, acc = aapl
    with SessionLocal() as db:
        db.execute(delete(CompanyFact).where(CompanyFact.symbol == symbol, CompanyFact.metric == "operating_cash_flow"))
        db.commit()
    result = run(symbol, acc, "operating_cash_flow", "gte", "1")
    assert result["verdict"] == "unknown" and result["reason"] == "判断不了：本季经营现金流（FY2026 Q3，10-Q）——这份申报里没有取到这个数"


def test_a_missing_growth_base_is_unknown(world):
    symbol = world(_gross_margin_filing(100_000, 60_000))
    result = run(symbol, accession(symbol, "10-Q"), "revenue_yoy", "gte", "0.2")
    assert result["verdict"] == "unknown" and "没有取到" in result["reason"]


def test_a_filing_not_in_us_dollars_is_not_compared_with_a_dollar_threshold(world):
    figs = [flow("revenue", [p(Q3_START, Q3_END, 100_000, 2026, "Q3", unit="JPY")], unit="JPY"),
            flow("gross_profit", [p(Q3_START, Q3_END, 60_000, 2026, "Q3", unit="JPY")], unit="JPY")]
    symbol = world([{"form": "10-Q", "filed": date(2026, 8, 1), "figures": figs}])
    acc = accession(symbol, "10-Q")
    result = run(symbol, acc, "revenue", "gte", "1")
    assert result["verdict"] == "unknown" and "JPY" in result["reason"]
    assert run(symbol, acc, "gross_margin", "gte", "0.5")["verdict"] == "holds"            # a ratio has no currency


def test_an_assumption_the_code_cannot_read_is_unknown_not_broken(aapl):
    symbol, acc = aapl
    for bad in ({"metric": "ebitda", "comparator": "gte", "threshold_low": "1"}, {"metric": "revenue", "comparator": "near", "threshold_low": "1"},
                {"metric": "revenue", "comparator": "gte", "threshold_low": None}, {"metric": "revenue", "comparator": "gte", "threshold_low": "abc"},
                {"metric": "revenue", "comparator": "between", "threshold_low": "1", "threshold_high": None},
                {"metric": "revenue", "comparator": "between", "threshold_low": "5", "threshold_high": "1"}, {}):
        result = numeric.check(symbol, bad, acc)
        assert result["state"] == "done" and result["verdict"] == "unknown" and "assumption_unreadable" in result["flags"], bad
        assert "本季" in result["reason"] and "FY2026 Q3" in result["reason"] and result["reason"].startswith("判断不了："), result["reason"]
        json.dumps(result["evidence"])
        assert result["evidence"]["period_end"] == Q3_END and result["evidence"]["fiscal_label"] == "FY2026 Q3" and result["evidence"]["accession_number"] == acc
    named = numeric.check(symbol, {"metric": "revenue", "comparator": "near", "threshold_low": "1"}, acc)
    assert named["reason"].startswith("判断不了：本季营收（FY2026 Q3，10-Q）——")


def test_a_comparison_the_code_cannot_make_is_unknown_never_broken(aapl, monkeypatch):
    symbol, acc = aapl
    monkeypatch.setattr(numeric, "holds", lambda *args: None)
    result = numeric.check(symbol, {"metric": "revenue", "comparator": "gte", "threshold_low": "1"}, acc)
    assert result["state"] == "done" and result["verdict"] == "unknown" and result["flags"] == ["assumption_unreadable"]
    assert "本季" in result["reason"] and "FY2026 Q3" in result["reason"] and result["evidence"]["accession_number"] == acc


def test_a_caution_mark_is_a_flag_and_leaves_the_reason_alone(world):
    figs = [flow("revenue", [p(Q3_START, Q3_END, 100, 2026, "Q3")]), flow("net_income", [p(Q3_START, Q3_END, 300, 2026, "Q3")])]
    symbol = world([{"form": "10-Q", "filed": date(2026, 8, 1), "figures": figs}])
    acc = accession(symbol, "10-Q")
    result = run(symbol, acc, "revenue", "gte", "50")
    assert result["verdict"] == "holds" and numeric.FLAG_CAUTION in result["flags"] and cf.is_mark(result["evidence"]["caution"])
    assert result["reason"] == "成立：本季营收 $100（FY2026 Q3，10-Q），不低于 $50"
    assert numeric.FLAG_CAUTION not in run(symbol, acc, "net_income", "gte", "1")["flags"]          # the mark sits on the revenue row only
    margin_flags = run(symbol, acc, "net_margin", "gte", "1")["flags"]                                # a ratio resting on the marked revenue carries it
    assert numeric.FLAG_CAUTION in margin_flags


# --- which quarter a filing reports ------------------------------------------------------------------------------

def test_a_10q_is_checked_for_its_own_quarter_not_its_restated_comparatives(aapl):
    symbol, acc = aapl
    with SessionLocal() as db:
        year_ago = db.scalars(select(CompanyFact).where(CompanyFact.symbol == symbol, CompanyFact.metric == "revenue",
                                                        CompanyFact.period_end == date(2025, 6, 28), CompanyFact.span == "quarter")).one()
    assert year_ago.accession_number == acc and year_ago.period_end < date(2026, 6, 27)       # the comparative carries this filing's accession too
    result = run(symbol, acc, "revenue", "gte", "1")
    assert result["period_end"] == date(2026, 6, 27) and result["evidence"]["value"] == "100000"
    q2 = run(symbol, accession(symbol, "10-Q", date(2026, 5, 2)), "revenue", "gte", "1")
    assert q2["period_end"] == date(2026, 3, 28) and q2["evidence"]["value"] == "90000" and q2["evidence"]["fiscal_label"] == "FY2026 Q2"


def test_a_comparative_alone_is_never_taken_for_the_filings_quarter(world):
    # The only revenue row carrying this accession is last year's quarter; the filing's own end (its gross profit) is later.
    figs = [flow("revenue", [p(PY_START, PY_END, 80_000, 2026, "Q3")]), flow("gross_profit", [p(Q3_START, Q3_END, 60_000, 2026, "Q3")])]
    symbol = world([{"form": "10-Q", "filed": date(2026, 8, 1), "figures": figs}])
    acc = accession(symbol, "10-Q")
    assert numeric.check(symbol, {"metric": "revenue", "comparator": "gte", "threshold_low": "1"}, acc) == {"state": "pending", "why": "current_quarter_missing"}


def test_a_quarter_a_newer_report_took_over_is_pending_with_its_own_code(world):
    older = [flow("revenue", [p(Q2_START, Q2_END, 90_000, 2026, "Q2")])]
    newer = [flow("revenue", [p(Q3_START, Q3_END, 100_000, 2026, "Q3"), p(Q2_START, Q2_END, 91_000, 2026, "Q3")])]       # restates Q2
    symbol = world([{"form": "10-Q", "filed": date(2026, 5, 2), "figures": older}, {"form": "10-Q", "filed": date(2026, 8, 1), "figures": newer}])
    result = numeric.check(symbol, {"metric": "revenue", "comparator": "gte", "threshold_low": "1"}, accession(symbol, "10-Q", date(2026, 5, 2)))
    assert result == {"state": "pending", "why": "period_taken_by_later_filing"}


def _stale_rows(symbol, accession_number, holder_accession, basis=None):
    """Hand the revenue-bearing rows of one filing to another accession: the facts as they stand before ``company_facts.refresh`` catches up."""
    with SessionLocal() as db:
        values = {"accession_number": holder_accession}
        if basis:
            values["basis"] = basis
        db.execute(update(CompanyFact).where(CompanyFact.symbol == symbol, CompanyFact.accession_number == accession_number).values(**values))
        db.commit()


def test_a_quarter_still_held_by_an_earlier_filing_is_facts_not_ready_and_retryable(world):
    symbol = world([{"form": "10-Q", "filed": date(2026, 5, 2), "figures": q2_10q()}, {"form": "10-Q", "filed": date(2026, 8, 1), "figures": q3_10q()}])
    earlier, acc = accession(symbol, "10-Q", date(2026, 5, 2)), accession(symbol, "10-Q", date(2026, 8, 1))
    _stale_rows(symbol, acc, earlier)           # the Q3 filing's content is stored, but the rebuild has not given its accession to the rows yet
    assumption = {"metric": "revenue", "comparator": "gte", "threshold_low": "1"}
    assert numeric.check(symbol, assumption, acc) == {"state": "pending", "why": "facts_not_ready"}
    status = numeric.filing_status(symbol, acc)
    assert status["state"] == "pending" and status["why"] == "facts_not_ready"
    cf.refresh(symbol)                           # the rebuild runs: the same call is now ready
    assert numeric.check(symbol, assumption, acc)["state"] == "done"


def test_a_quarter_still_held_by_a_press_release_row_is_facts_not_ready(world):
    symbol = world([{"form": "8-K", "filed": date(2026, 7, 20), "figures": [press("revenue", Q3_END, 100_000, 3, 2026, "Q3")]},
                    {"form": "10-Q", "filed": date(2026, 8, 1), "figures": q3_10q()}])
    acc = accession(symbol, "10-Q")
    _stale_rows(symbol, acc, accession(symbol, "8-K"), basis="press_release_unaudited")
    assert numeric.check(symbol, {"metric": "revenue", "comparator": "gte", "threshold_low": "1"}, acc) == {"state": "pending", "why": "facts_not_ready"}


def test_filing_status_documents_which_pending_codes_are_retryable():
    doc = numeric.filing_status.__doc__
    for code in ("facts_not_ready", "period_taken_by_later_filing", "retryable", "permanent"):
        assert code in doc


def tenk_world(world):
    tenq = q3_10q()
    tenk = [flow("revenue", [p("2025-09-28", "2026-09-26", 478_834, 2026, "FY"), p("2024-09-29", "2025-09-27", 416_161, 2026, "FY")]),
            flow("gross_profit", [p("2025-09-28", "2026-09-26", 233_602, 2026, "FY"), p("2024-09-29", "2025-09-27", 195_201, 2026, "FY")]),
            flow("total_assets", [p(None, "2026-09-26", 520_000, 2026, "FY")])]
    return world([{"form": "10-Q", "filed": date(2026, 8, 1), "figures": tenq}, {"form": "10-K", "filed": date(2026, 11, 3), "figures": tenk}])


def test_a_10k_is_checked_for_its_derived_fourth_quarter(world):
    symbol = tenk_world(world)
    acc = accession(symbol, "10-K")
    with SessionLocal() as db:
        q4 = db.scalars(select(CompanyFact).where(CompanyFact.symbol == symbol, CompanyFact.metric == "revenue", CompanyFact.span == "quarter",
                                                  CompanyFact.period_end == date(2026, 9, 26))).one()
    assert q4.kind == "derived" and q4.formula == "annual - ytd9" and q4.accession_number == acc and int(q4.value) == 478_834 - 348_000
    result = run(symbol, acc, "revenue", "gte", "130834")
    assert result["verdict"] == "holds" and result["period_end"] == date(2026, 9, 26) and result["form"] == "10-K"
    assert result["reason"] == "成立：本季营收 $13.1 万（FY2026 Q4，10-K），不低于 $13.1 万"
    assert result["evidence"]["fiscal_label"] == "FY2026 Q4" and result["evidence"]["value"] == "130834" and result["evidence"]["form"] == "10-K"
    margin = run(symbol, acc, "gross_margin", "gte", "0.4")
    assert margin["period_end"] == date(2026, 9, 26)
    assert Decimal(margin["evidence"]["value"]) == (Decimal(233_602 - 170_000) / Decimal(130_834)).quantize(Decimal("0.00000001"))
    assert run(symbol, acc, "total_assets", "gte", "520000")["verdict"] == "holds"               # the instant at the year end
    # the 10-Q before it is still its own Q3
    assert run(symbol, accession(symbol, "10-Q"), "revenue", "gte", "1")["period_end"] == date(2026, 6, 27)


def test_a_10k_without_a_derivable_fourth_quarter_is_pending(world):
    tenk = [flow("revenue", [p("2025-09-28", "2026-09-26", 478_834, 2026, "FY")])]
    symbol = world([{"form": "10-K", "filed": date(2026, 11, 3), "figures": tenk}])
    assert numeric.check(symbol, {"metric": "revenue", "comparator": "gte", "threshold_low": "1"}, accession(symbol, "10-K"))["state"] == "pending"


def _later_10q(world, symbol):
    """The next 10-Q (FY2027 Q1) restates the year-end balance sheet the 10-K reported, so the instant row now carries the 10-Q's accession."""
    figs = [flow("revenue", [p("2026-09-27", "2026-12-26", 110_000, 2027, "Q1")]), flow("total_assets", [p(None, "2026-12-26", 540_000, 2027, "Q1"), p(None, "2026-09-26", 525_000, 2027, "Q1")])]
    world([{"form": "10-Q", "filed": date(2027, 2, 5), "figures": figs}], symbol=symbol, refresh=False)
    cf.refresh(symbol)
    return accession(symbol, "10-Q", date(2027, 2, 5))


def test_a_fact_restated_by_a_later_filing_is_flagged_and_names_that_filing(world):
    symbol = tenk_world(world)
    acc = accession(symbol, "10-K")
    before = run(symbol, acc, "total_assets", "gte", "1")
    assert before["flags"] == [] and "checked_accession" not in before["evidence"]
    later = _later_10q(world, symbol)
    result = run(symbol, acc, "total_assets", "gte", "520000")
    assert result["verdict"] == "holds" and numeric.FLAG_OTHER_FILING in result["flags"]           # the stored figure for that date is the 10-Q's 525000
    assert result["evidence"]["value"] == "525000" and result["evidence"]["accession_number"] == later and result["evidence"]["form"] == "10-Q"
    assert result["evidence"]["checked_accession"] == acc and result["evidence"]["source_accessions"] == [{"accession_number": later, "form": "10-Q"}]
    assert "（FY2026 Q4，10-Q）" in result["reason"] and "10-K" not in result["reason"]


def test_a_ratio_built_from_a_fact_another_filing_took_is_flagged_too(world):
    symbol = tenk_world(world)
    acc = accession(symbol, "10-K")
    later = _later_10q(world, symbol)
    clean = run(symbol, acc, "gross_margin", "gte", "0.4")
    assert numeric.FLAG_OTHER_FILING not in clean["flags"] and clean["evidence"]["accession_number"] == acc
    with SessionLocal() as db:       # a later report took the Q4 gross profit (the revenue row, the anchor, stays the 10-K's)
        db.execute(update(CompanyFact).where(CompanyFact.symbol == symbol, CompanyFact.metric == "gross_profit", CompanyFact.span == "quarter",
                                             CompanyFact.period_end == date(2026, 9, 26)).values(accession_number=later, form="10-Q"))
        db.commit()
    result = run(symbol, acc, "gross_margin", "gte", "0.4")
    assert numeric.FLAG_OTHER_FILING in result["flags"] and result["verdict"] == clean["verdict"] and result["evidence"]["value"] == clean["evidence"]["value"]
    assert result["evidence"]["accession_number"] == later and result["evidence"]["form"] == "10-Q" and result["evidence"]["checked_accession"] == acc
    assert result["evidence"]["source_accessions"] == [{"accession_number": later, "form": "10-Q"}]
    assert "（FY2026 Q4，10-Q）" in result["reason"]


# --- press releases ----------------------------------------------------------------------------------------------

RELEASE_END = "2026-09-26"


def release(with_cash_flow=False):
    figs = [press("revenue", RELEASE_END, 120_000, 3, 2026, "Q4"), press("gross_profit", RELEASE_END, 84_000, 3, 2026, "Q4"),
            press("net_income", RELEASE_END, 30_000, 3, 2026, "Q4"), press("total_assets", RELEASE_END, 530_000, None, 2026, "Q4")]
    if with_cash_flow:
        figs.append(press("operating_cash_flow", RELEASE_END, 40_000, 3, 2026, "Q4"))
    return figs


def test_a_press_release_is_checked_with_the_unaudited_note_and_flag(world):
    symbol = world([{"form": "10-Q", "filed": date(2026, 8, 1), "figures": q3_10q()}, {"form": "8-K", "filed": date(2026, 10, 30), "figures": release()}])
    acc = accession(symbol, "8-K")
    result = run(symbol, acc, "gross_margin", "gte", "0.75")
    assert result["verdict"] == "broken"
    assert result["reason"] == "不成立：本季毛利率 70%（FY2026 Q4，8-K 新闻稿数字，未经审计），低于 75%"
    assert result["flags"] == [numeric.FLAG_UNAUDITED] and result["evidence"]["basis"] == "press_release_unaudited" and result["form"] == "8-K"
    assert result["period_end"] == date(2026, 9, 26) and result["evidence"]["accession_number"] == acc
    held = run(symbol, acc, "revenue", "gte", "120000")
    assert held["verdict"] == "holds" and held["flags"] == [numeric.FLAG_UNAUDITED] and "新闻稿数字，未经审计" in held["reason"]
    # revenue_yoy would need last year's Q4 (not stored) so it is unknown; a ratio against the Q3 10-Q is the release's quarter-on-quarter
    qoq = run(symbol, acc, "revenue_qoq", "gte", "0.1")
    assert qoq["verdict"] == "holds" and numeric.FLAG_UNAUDITED in qoq["flags"] and qoq["evidence"]["value"] == "0.2"
    assert run(symbol, acc, "total_assets", "gte", "500000")["evidence"]["table"] == "company_facts"


def test_a_metric_the_release_lacks_says_so_and_promises_the_10q(world):
    symbol = world([{"form": "8-K", "filed": date(2026, 10, 30), "figures": release()}])
    acc = accession(symbol, "8-K")
    result = run(symbol, acc, "operating_cash_flow", "gte", "1")
    assert result["verdict"] == "unknown" and numeric.FLAG_UNAUDITED in result["flags"]
    assert result["reason"] == "判断不了：本季经营现金流（FY2026 Q4，8-K 新闻稿数字，未经审计）——新闻稿里没有这个数，10-Q 出来后会再核"


def test_a_release_whose_quarter_a_10q_has_covered_is_superseded(world):
    symbol = world([{"form": "8-K", "filed": date(2026, 10, 30), "figures": release()}])
    acc = accession(symbol, "8-K")
    assert run(symbol, acc, "revenue", "gte", "1")["state"] == "done"
    assert numeric.filing_status(symbol, acc)["state"] == "ready"
    # the 10-Q for that quarter arrives: company_facts drops the release's rows and its accession is gone
    world([{"form": "10-Q", "filed": date(2026, 11, 20), "figures": [flow("revenue", [p("2026-06-28", RELEASE_END, 119_000, 2026, "Q4")])]}], symbol=symbol)
    with SessionLocal() as db:
        assert db.scalars(select(CompanyFact).where(CompanyFact.symbol == symbol, CompanyFact.accession_number == acc)).first() is None
    assert numeric.check(symbol, {"metric": "revenue", "comparator": "gte", "threshold_low": "1"}, acc) == {"state": "superseded"}
    assert numeric.filing_status(symbol, acc)["state"] == "superseded"
    tenq = accession(symbol, "10-Q")
    proper = run(symbol, tenq, "revenue", "gte", "119000")
    assert proper["verdict"] == "holds" and proper["flags"] == [] and "未经审计" not in proper["reason"] and proper["form"] == "10-Q"


def test_a_release_before_its_facts_are_built_is_pending_not_superseded(world):
    symbol = world([{"form": "8-K", "filed": date(2026, 10, 30), "figures": release()}], refresh=False)
    acc = accession(symbol, "8-K")
    assert numeric.check(symbol, {"metric": "revenue", "comparator": "gte", "threshold_low": "1"}, acc) == {"state": "pending", "why": "facts_not_ready"}
    cf.refresh(symbol)
    assert numeric.check(symbol, {"metric": "revenue", "comparator": "gte", "threshold_low": "1"}, acc)["state"] == "done"


# --- not in yet ---------------------------------------------------------------------------------------------------

def test_pending_reasons(world):
    symbol = world([{"form": "10-Q", "filed": date(2026, 8, 1), "figures": q3_10q()},
                    {"form": "10-Q", "filed": date(2026, 11, 5), "figures": None, "status": "not_fetched"},
                    {"form": "10-Q", "filed": date(2026, 11, 6), "figures": [], "status": "fetched"},
                    {"form": "40-F", "filed": date(2026, 11, 7), "figures": q3_10q()}])
    assumption = {"metric": "revenue", "comparator": "gte", "threshold_low": "1"}
    assert numeric.check(symbol, assumption, "0000000000-26-999999") == {"state": "pending", "why": "filing_unknown"}
    assert numeric.check(symbol, assumption, accession(symbol, "10-Q", date(2026, 11, 5))) == {"state": "pending", "why": "not_fetched"}
    assert numeric.check(symbol, assumption, accession(symbol, "10-Q", date(2026, 11, 6))) == {"state": "pending", "why": "no_figures"}
    assert numeric.check(symbol, assumption, accession(symbol, "40-F")) == {"state": "pending", "why": "form_not_covered"}
    other = world([{"form": "10-Q", "filed": date(2026, 8, 1), "figures": q3_10q()}])
    assert numeric.check(other, assumption, accession(symbol, "10-Q", date(2026, 8, 1))) == {"state": "pending", "why": "filing_unknown"}      # another company's accession


def test_filing_status_reports_what_the_scan_needs(aapl):
    symbol, acc = aapl
    status = numeric.filing_status(symbol.lower(), acc)
    assert status["known"] and status["state"] == "ready" and status["form"] == "10-Q" and status["filed_at"] == date(2026, 8, 1)
    assert status["source_url"].startswith("https://www.sec.gov/") and status["why"] is None
    assert numeric.filing_status(symbol, "nope") == {"known": False, "form": None, "filed_at": None, "source_url": None, "state": "pending", "why": "filing_unknown"}


# --- it only reads ------------------------------------------------------------------------------------------------

def test_check_writes_nothing(aapl):
    symbol, acc = aapl

    def snapshot():
        with SessionLocal() as db:
            facts = [(r.id, r.value, r.status, r.built_at) for r in db.scalars(select(CompanyFact).where(CompanyFact.symbol == symbol).order_by(CompanyFact.id))]
            ratios = [(r.id, r.value, r.status, r.built_at) for r in db.scalars(select(CompanyRatio).where(CompanyRatio.symbol == symbol).order_by(CompanyRatio.id))]
            return facts, ratios
    before = snapshot()
    for key in EXPECTED:
        run(symbol, acc, key, "gte", "0")
    assert snapshot() == before


def test_a_threshold_row_is_used_as_stored_not_through_a_float(world):
    """A ratio stored as 0.69999999 (8 places) is below 0.7 even though float('0.69999999') prints near it."""
    symbol = world(_gross_margin_filing(100_000, 60_000))
    acc = accession(symbol, "10-Q")
    with SessionLocal() as db:
        db.execute(update(CompanyRatio).where(CompanyRatio.symbol == symbol, CompanyRatio.name == "gross_margin").values(value=Decimal("0.69999999")))
        db.commit()
    assert run(symbol, acc, "gross_margin", "gte", "0.7")["verdict"] == "broken"
    assert run(symbol, acc, "gross_margin", "lt", "0.7")["verdict"] == "holds"
    assert run(symbol, acc, "gross_margin", "gte", "0.69999999")["verdict"] == "holds"
