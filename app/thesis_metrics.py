"""The metric catalog of the thesis tracking (design §4.2): the keys an assumption's ``metric`` may name, with the unit its threshold is
written in and a Chinese label.  Code owns it; the model picks a key, it never invents one.  Every key reads a figure already stored in
``company_facts`` / ``company_ratios``; nothing here computes a figure.

Unit kinds (the unit of ``threshold_low/high`` and of the stored value):
``usd``    US dollars, a flow (single quarter) or an instant fact;
``ratio``  a decimal, 0.70 for 70% (margins and growth rates);
``pp``     percentage points, 5 means 5 points (the two gross_margin_change keys, which the facts store already multiplied by 100).
WP3 extends this module with the lookup and the comparison; the formatter below is shared so the card, the falsifier text and the reason line
write a number the same way.
"""
from __future__ import annotations

from decimal import Decimal

USD, RATIO, PP = "usd", "ratio", "pp"

# key -> (unit kind, Chinese label)
METRICS: dict[str, tuple[str, str]] = {
    "revenue": (USD, "单季营收"),
    "cost_of_revenue": (USD, "单季营业成本"),
    "gross_profit": (USD, "单季毛利"),
    "operating_income": (USD, "单季营业利润"),
    "net_income": (USD, "单季净利润"),
    "operating_cash_flow": (USD, "单季经营现金流"),
    "total_assets": (USD, "总资产"),
    "cash_and_equivalents": (USD, "现金及等价物"),
    "total_liabilities": (USD, "总负债"),
    "stockholders_equity": (USD, "股东权益"),
    "gross_margin": (RATIO, "毛利率"),
    "operating_margin": (RATIO, "营业利润率"),
    "net_margin": (RATIO, "净利率"),
    "revenue_yoy": (RATIO, "营收同比增速"),
    "revenue_qoq": (RATIO, "营收环比增速"),
    "net_income_yoy": (RATIO, "净利润同比增速"),
    "net_income_qoq": (RATIO, "净利润环比增速"),
    "gross_margin_change_yoy_pp": (PP, "毛利率同比变化"),
    "gross_margin_change_qoq_pp": (PP, "毛利率环比变化"),
}

# comparator -> the words for its negation, which is what the falsifier says ("毛利率低于 70%" falsifies "gross_margin gte 0.70")
COMPARATORS = ("gt", "gte", "lt", "lte", "between")
_NEGATION = {"gt": "不高于", "gte": "低于", "lt": "不低于", "lte": "高于"}
_HOLDS = {"gt": "高于", "gte": "不低于", "lt": "低于", "lte": "不高于"}


def unit_of(metric: str) -> str | None:
    entry = METRICS.get(metric)
    return entry[0] if entry else None


def label_of(metric: str) -> str:
    entry = METRICS.get(metric)
    return entry[1] if entry else metric


def _plain(number: Decimal) -> str:
    """No exponent, no trailing zeros: 70.0 -> '70', 12.30 -> '12.3'."""
    text = format(number.normalize(), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def format_value(metric: str, value) -> str:
    """A figure of ``metric`` as the owner reads it: ratio 0.682 -> '68.2%', pp 5 -> '5 个百分点', usd 1.23e9 -> '$12.3 亿' (≥1e8, else 万 or plain)."""
    number = Decimal(str(value))
    unit = unit_of(metric)
    if unit == RATIO:
        return f"{_plain((number * 100).quantize(Decimal('0.01')))}%"
    if unit == PP:
        return f"{_plain(number.quantize(Decimal('0.01')))} 个百分点"
    sign, size = ("-" if number < 0 else ""), abs(number)
    if size >= Decimal("1e8"):
        return f"{sign}${_plain((size / Decimal('1e8')).quantize(Decimal('0.1')))} 亿"
    if size >= Decimal("1e4"):
        return f"{sign}${_plain((size / Decimal('1e4')).quantize(Decimal('0.1')))} 万"
    return f"{sign}${_plain(size.quantize(Decimal('0.01')))}"


def default_falsifier(metric: str, comparator: str, low, high=None) -> str:
    """The falsifier the code writes for a numeric assumption: the negation of its comparison, in the catalog's words."""
    name = label_of(metric)
    if comparator == "between":
        return f"{name}不在 {format_value(metric, low)} 至 {format_value(metric, high)} 之间"
    return f"{name}{_NEGATION[comparator]} {format_value(metric, low)}"


def default_text(metric: str, comparator: str, low, high=None) -> str:
    """The same comparison said as it should hold (for a card line)."""
    name = label_of(metric)
    if comparator == "between":
        return f"{name}在 {format_value(metric, low)} 至 {format_value(metric, high)} 之间"
    return f"{name}{_HOLDS[comparator]} {format_value(metric, low)}"
