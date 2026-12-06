"""The metric catalog of the thesis tracking (design §4.2): the keys an assumption's ``metric`` may name, with the unit its threshold is
written in and a Chinese label.  Code owns it; the model picks a key, it never invents one.  Every key reads a figure already stored in
``company_facts`` / ``company_ratios``; nothing here computes a figure.

Unit kinds (the unit of ``threshold_low/high`` and of the stored value):
``usd``    US dollars, a flow (single quarter) or an instant fact;
``ratio``  a decimal, 0.70 for 70% (margins and growth rates);
``pp``     percentage points, 5 means 5 points (the two gross_margin_change keys, which the facts store already multiplied by 100).
The lookup and the comparison are in ``thesis_numeric``; the formatter below is shared so the card, the falsifier text and the reason line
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


def _places(count: int) -> Decimal:
    return Decimal(1).scaleb(-count)


def _tier_of(size: Decimal) -> str:
    return "yi" if size >= Decimal("1e8") else "wan" if size >= Decimal("1e4") else "plain"


def _fmt(metric: str, value, extra: int = 0, tier: str | None = None) -> str:
    """``format_value`` with ``extra`` more decimals (0 is the everyday text).  A rounded zero is written without a sign ('0%', never '-0%').
    ``tier`` (usd only) forces the scale ('yi' 亿, 'wan' 万, 'plain' dollars) instead of the one the figure's own size picks."""
    number = Decimal(str(value))
    unit = unit_of(metric)
    if unit == RATIO:
        return f"{_plain((number * 100).quantize(_places(2 + extra)) + 0)}%"
    if unit == PP:
        return f"{_plain(number.quantize(_places(2 + extra)) + 0)} 个百分点"
    sign, size = ("-" if number < 0 else ""), abs(number)
    tier = tier or _tier_of(size)
    if tier == "yi":
        return f"{sign}${_plain((size / Decimal('1e8')).quantize(_places(1 + extra)) + 0)} 亿"
    if tier == "wan":
        return f"{sign}${_plain((size / Decimal('1e4')).quantize(_places(1 + extra)) + 0)} 万"
    return f"{sign}${_plain(size.quantize(_places(2 + extra)))}"


def format_value(metric: str, value) -> str:
    """A figure of ``metric`` as the owner reads it: ratio 0.682 -> '68.2%', pp 5 -> '5 个百分点', usd 1.23e9 -> '$12.3 亿' (≥1e8, else 万 or plain)."""
    return _fmt(metric, value)


MAX_EXTRA_DIGITS = 14


_COMMON_TIER_SPAN = Decimal(1000)


def _common_tier(metric: str, figures: list[Decimal]) -> str | None:
    """The one dollar scale a whole comparison line is written in: the scale of the LARGEST magnitude among the value and its thresholds, so
    99,999,600 against 100,000,000 reads '$0.999996 亿 ... $1 亿' and never '$10000 万 ... $1 亿' (two scales make equal-looking digits
    impossible to tell apart).  Only when the figures are near each other (largest within 1000x of the smallest non-zero one); a line like
    '$50' against '$1 亿' keeps each figure's own scale, since a shared scale would write the small one as '$0 亿'.  None = own scales."""
    if unit_of(metric) != USD:
        return None
    sizes = [abs(f) for f in figures]
    biggest = max(sizes)
    nonzero = [s for s in sizes if s > 0]
    if not nonzero or biggest / min(nonzero) > _COMMON_TIER_SPAN:
        return None
    return _tier_of(biggest)


def format_against(metric: str, value, thresholds) -> tuple[str, list[str]]:
    """``(value text, threshold texts)`` for a comparison line.  The everyday text rounds (0.69996 and 0.70 are both '70%'), which would make a
    line read '70%，低于 70%'; so whenever the value differs from a threshold but both would be written the same, every figure of the line is
    written with one more decimal, until they differ.  Dollar figures of one line share one scale (``_common_tier``) so a value just under a 万/亿
    boundary is not written on a different scale from its threshold.  Only the writing changes: the comparison itself is done on the exact
    Decimals elsewhere."""
    exact = Decimal(str(value))
    wanted = [Decimal(str(t)) for t in thresholds]
    tier = _common_tier(metric, [exact, *wanted])
    for extra in range(MAX_EXTRA_DIGITS + 1):
        shown, marks = _fmt(metric, exact, extra, tier), [_fmt(metric, t, extra, tier) for t in wanted]
        if all(text != shown or t == exact for text, t in zip(marks, wanted)):
            return shown, marks
    return shown, marks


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


def check_line(metric: str, comparator: str, low, high=None) -> str:
    """The sentence the card (and the answer after a write in the full mode) shows for a numeric assumption: which figure code takes, and when
    it calls the assumption broken.  Written here from the validated fields, never by the model: it is the owner's chance to check that the
    mapping from his words to a metric is the one he meant (design 3.2, ruling 2)."""
    name = label_of(metric)
    if comparator == "between":
        return f"【代码查】取公司已算好的{name}，不在 {format_value(metric, low)} 至 {format_value(metric, high)} 之间 算不成立"
    return f"【代码查】取公司已算好的{name}，{_NEGATION[comparator]} {format_value(metric, low)} 算不成立"


# How the model writes a threshold, per unit kind (the lookup of record_thesis lists it next to each key).
UNIT_HINTS = {USD: "美元，$10 亿写 1000000000", RATIO: "比率，写小数：70% 写 0.70", PP: "百分点，5 个点写 5"}
# What the catalog does not have: the model writes these as textual assumptions (a model reads the filing and quotes it).
NOT_CHECKABLE = "分部收入、每股收益 EPS、资本开支、自由现金流、股数、订单和积压"


def catalog_text() -> str:
    """The catalog for the tool text: every key with its label and how its threshold is written.  Generated, so it cannot drift from ``METRICS``."""
    lines = [f"{key}（{label}；{UNIT_HINTS[unit]}）" for key, (unit, label) in METRICS.items()]
    return "；".join(lines)
