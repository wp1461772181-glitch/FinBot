"""Earnings-release reader (personal finance assistant plan, Task 8).

Reads one release the way a person who knows the business would, and says whether the stock is likely to
rise or fall — or that it cannot tell.  Four steps, only the first and last call a model:

* ``extract_release``  numbers out of the text; every number must be found verbatim in the text, else it is empty.
* ``compare``          pure Python: actual vs last quarter's guidance net of the company's habit of beating,
                       new guidance vs this quarter and vs a year ago, quality of the beat, the run-up.
* ``judge``            one model call over the facts, the comparison and management's words; every reason
                       carries a quote that must exist in the source or the reason is dropped.
* ``label_reaction``   what the market actually did (up / down / flat) — used by the blind test to score.

Model calls go straight through ``agent_chat_provider.decision_request`` (no tool loop).  Units: revenue in
$ billions, margins in percent, EPS in dollars; ``*_pct`` fields are percent, ``*_pp`` percentage points.
"""
from __future__ import annotations

import json
import re
import statistics
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

# v2 (2026-12-06): the reading call also picks management's words, and the judge reads those as commentary in place of the
# paragraphs a quote-and-verb filter chose.  A blind-test verdict for v1 does not carry over (earnings_monitor.gate_status).
READER_VERSION = "earnings-reader-v2"
ROLE = "earnings"
MIN_SIGMA_DAYS = 20
MOVE_FLOOR = 0.03
JUDGE_SOURCE_CHARS = 30_000
EXTRACT_SOURCE_CHARS = 60_000
MANAGEMENT_MAX, MANAGEMENT_QUOTE_CHARS = 3, 600

Price = tuple[date, float]


# --- the market's reaction --------------------------------------------------------------------------------

def daily_sigma(closes: list[Price], exclude_dates, n: int = 126) -> float | None:
    """Std-dev of the last ``n`` daily returns of (date, close) pairs, dropping the days in ``exclude_dates``
    (earnings-reaction days).  None when fewer than 20 returns remain."""
    returns = []
    for (_, previous), (day, close) in zip(closes[:-1], closes[1:]):
        if previous:
            returns.append((day, close / previous - 1))
    returns = [r for day, r in returns[-n:] if day not in set(exclude_dates)]
    if len(returns) < MIN_SIGMA_DAYS:
        return None
    return statistics.stdev(returns)


def label_reaction(r: float, sigma: float) -> Literal["up", "down", "flat"]:
    """up / down when the move reaches max(2σ, 3%), otherwise flat."""
    threshold = max(2 * sigma, MOVE_FLOOR)
    if r >= threshold:
        return "up"
    if r <= -threshold:
        return "down"
    return "flat"


# --- data -------------------------------------------------------------------------------------------------

@dataclass
class Guidance:
    revenue_low: float | None = None
    revenue_high: float | None = None
    gross_margin: float | None = None      # non-GAAP, percent
    eps: float | None = None               # non-GAAP, dollars

    @property
    def revenue_mid(self) -> float | None:
        if self.revenue_low is None or self.revenue_high is None:
            return None
        return (self.revenue_low + self.revenue_high) / 2


@dataclass
class ReleaseFacts:
    revenue: float | None = None
    gross_margin: float | None = None
    eps: float | None = None               # non-GAAP
    eps_gaap: float | None = None
    guidance: Guidance = field(default_factory=Guidance)     # for the next quarter
    source_text: str = ""
    # The smallest step the release's revenue figure is written to, in $ billions (「$15.0 billion」 → 0.1, 「14,300」 million → 0.001), from
    # the token as written: a float keeps no trailing zero.  None when unknown.  Recorded by code; the model is asked for nothing new.
    revenue_step: float | None = None
    unverified_fields: list[str] = field(default_factory=list)
    # What management said about what comes next, in the release's own words, as the reading model picked them (it reads the whole
    # release; a paragraph filter by quote marks and a verb list used to stand here and missed any other way of writing).  Each is
    # {"quote", "verified"}: verified says the quote was found word for word in the release.
    management: list[dict] = field(default_factory=list)


@dataclass
class HistoryQuarter:
    """A past quarter: what it reported, and what the company had guided for it the quarter before."""
    period: str
    revenue: float | None = None
    eps: float | None = None
    gross_margin: float | None = None
    guided: Guidance | None = None
    same_quarter_last_year: bool = False


@dataclass
class Comparison:
    revenue_vs_guidance_pct: float | None = None
    eps_vs_guidance_pct: float | None = None
    gross_margin_vs_guidance_pp: float | None = None
    habitual_revenue_beat_pct: float | None = None
    habitual_eps_beat_pct: float | None = None
    revenue_beat_excess_pct: float | None = None       # this beat minus the company's usual beat
    eps_beat_excess_pct: float | None = None
    new_revenue_vs_actual_pct: float | None = None
    new_eps_vs_actual_pct: float | None = None
    new_gross_margin_vs_actual_pp: float | None = None
    new_revenue_vs_year_ago_pct: float | None = None
    new_eps_vs_year_ago_pct: float | None = None
    eps_gaap_minus_nongaap: float | None = None
    pre_release_return_20d_pct: float | None = None
    pre_release_return_60d_pct: float | None = None
    history_quarters: int = 0


@dataclass
class Judgment:
    direction: Literal["up", "down", "unclear"] = "unclear"
    confidence: Literal["high", "medium", "low"] = "low"
    reasons: list[dict] = field(default_factory=list)       # [{text, quote}]
    counter_argument: str = ""
    raw: str = ""


# --- compare (pure) ---------------------------------------------------------------------------------------

def _pct(new, base):
    if new is None or base in (None, 0):
        return None
    return (new / base - 1) * 100


def _pp(new, base):
    return None if new is None or base is None else new - base


def _median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def _sub(a, b):
    return None if a is None or b is None else a - b


def compare(facts: ReleaseFacts, prior_guidance: Guidance | None, history: list[HistoryQuarter],
            prices: list[Price]) -> Comparison:
    """The checklist: actual vs last quarter's guidance (and vs the company's habitual beat), new guidance vs
    this quarter and vs the same quarter a year ago, quality of the beat, and the stock's run-up."""
    prior = prior_guidance or Guidance()
    new = facts.guidance
    c = Comparison()
    c.revenue_vs_guidance_pct = _pct(facts.revenue, prior.revenue_mid)
    c.eps_vs_guidance_pct = _pct(facts.eps, prior.eps)
    c.gross_margin_vs_guidance_pp = _pp(facts.gross_margin, prior.gross_margin)

    c.history_quarters = len(history)
    c.habitual_revenue_beat_pct = _median(_pct(h.revenue, h.guided.revenue_mid) for h in history if h.guided)
    c.habitual_eps_beat_pct = _median(_pct(h.eps, h.guided.eps) for h in history if h.guided)
    c.revenue_beat_excess_pct = _sub(c.revenue_vs_guidance_pct, c.habitual_revenue_beat_pct)
    c.eps_beat_excess_pct = _sub(c.eps_vs_guidance_pct, c.habitual_eps_beat_pct)

    c.new_revenue_vs_actual_pct = _pct(new.revenue_mid, facts.revenue)
    c.new_eps_vs_actual_pct = _pct(new.eps, facts.eps)
    c.new_gross_margin_vs_actual_pp = _pp(new.gross_margin, facts.gross_margin)
    year_ago = next((h for h in history if h.same_quarter_last_year), None)
    if year_ago is not None:
        c.new_revenue_vs_year_ago_pct = _pct(new.revenue_mid, year_ago.revenue)
        c.new_eps_vs_year_ago_pct = _pct(new.eps, year_ago.eps)

    c.eps_gaap_minus_nongaap = _sub(facts.eps_gaap, facts.eps)
    if c.eps_gaap_minus_nongaap is not None:
        c.eps_gaap_minus_nongaap = round(c.eps_gaap_minus_nongaap, 6)

    closes = [close for _, close in prices]
    for days, name in ((20, "pre_release_return_20d_pct"), (60, "pre_release_return_60d_pct")):
        if len(closes) > days:
            setattr(c, name, _pct(closes[-1], closes[-1 - days]))
    return c


# --- model plumbing ---------------------------------------------------------------------------------------

def model_for_owner(owner_hash: str | None) -> dict:
    """The 财报判断模型 chosen on the settings page (role ``earnings``), else the server's default model."""
    from . import agent_model_roles
    return agent_model_roles.resolve(owner_hash, ROLE)


async def _call_model(model: dict, system: str, user: str) -> str:
    from .agent_chat_provider import decision_request
    from .model_usage import purpose
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    with purpose("earnings"):
        _data, message = await decision_request(model["provider"], model["model"], model["api_key"], messages, [],
                                                model.get("base_url"), **({"catalog_name": model["name"]} if model.get("name") else {}))
    return str(message.get("content") or "")


def _json_object(raw: str) -> dict | None:
    raw = re.sub(r"^```(?:json)?|```$", "", (raw or "").strip(), flags=re.M).strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(raw[start:end + 1])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _in_text(quote, haystack: str) -> bool:
    return bool(quote) and isinstance(quote, str) and len(_squash(quote)) >= 4 and _squash(quote) in haystack


# --- extract_release --------------------------------------------------------------------------------------

EXTRACT_PROMPT = """你从一份上市公司财报新闻稿里抄数字。只输出一个 JSON 对象，不要解释。
每个字段给：quote（原文里连续的一小段，必须逐字照抄，含数字）、number（字符串，原样抄数字本身，如 "16.5"、"44.1"）。
区间字段（guidance_revenue）给 low、high 两个数字字符串。revenue 类字段给 unit："B"（十亿美元）或 "M"（百万美元）。
字段：
- revenue：本季营收
- gross_margin：本季 non-GAAP 毛利率（百分数，不带 %）
- eps：本季 non-GAAP 每股收益
- eps_gaap：本季 GAAP 稀释每股收益
- guidance_revenue：公司给下一季的营收指引区间
- guidance_gross_margin：下一季 non-GAAP 毛利率指引
- guidance_eps：下一季 non-GAAP 每股收益指引
- management：管理层自己对后市的说法（需求、供给、订单、行业景气、对下几个季度的把握），最多 3 条，最要紧的放前面。
  这个字段是一个数组，每条只给 quote：原文里连续的一句或一小段，逐字照抄，不翻译、不改写、不拼接。带不带引号、用什么动词都算；
  只是复述本季数字的话不算。
原文里没有的字段整个省略，不要猜，不要推算，不要换算币种。"""


def _number(token) -> float | None:
    if not isinstance(token, str):
        return None
    cleaned = token.replace(",", "").replace("$", "").replace("%", "").strip()
    try:
        return float(cleaned)
    except ValueError:
        return None


def _grounded_with_status(entry, key: str, haystack: str) -> tuple[float | None, bool]:
    if not isinstance(entry, dict):
        return None, True
    token = entry.get(key) if (isinstance(entry, dict) and key in entry and entry.get(key) is not None) else entry.get("number")
    value = _number(token)
    if value is None:
        return None, True
    quote = entry.get("quote") if isinstance(entry.get("quote"), str) else ""
    _norm = _squash
    in_haystack = _in_text(quote, haystack) or (bool(quote.strip()) and _norm(quote).replace(",", "") in _norm(haystack).replace(",", ""))
    raw = str(token if token is not None else entry.get("number", "")).strip().replace("$", "").replace("%", "").replace(",", "").strip()
    clean_quote = quote.replace(",", "")
    scaled = str(int(round(value * 1000))) if abs(value) < 1000 else ""
    quote_nums = [_number(m) for m in re.findall(r"\d+(?:\.\d+)?", clean_quote)]
    million_equiv = any(
        qn is not None and abs(value) < 1000 and qn >= 1000 and (
            abs(qn / 1000.0 - value) <= 0.01
            or round(qn / 1000.0, 2) == round(value, 2)
            or round(qn / 1000.0, 3) == round(value, 3)
        )
        for qn in quote_nums
    )
    matched = bool(
        in_haystack
        and (
            (raw and re.search(r"(?<!\d)" + re.escape(raw) + r"(?!\d)", clean_quote))
            or (scaled and re.search(r"(?<!\d)" + re.escape(scaled) + r"(?!\d)", clean_quote))
            or million_equiv
        )
    )
    return value, matched


def _grounded(entry, key: str, haystack: str) -> float | None:
    """The number ``entry[key]`` if the quote is in the text verbatim and the number is in the quote."""
    val, _ = _grounded_with_status(entry, key, haystack)
    return val


def _step(entry, key: str, value: float | None) -> float | None:
    """The written precision of the release's revenue in $ billions: the finest of how the token and every number in the quote equal to this
    revenue (in billions, or in millions) are written.  The quote is the release's own text (the model may have copied 「15.0」 as 「15」 or
    turned 「14,300」 million into 「14.3」 billion); the finest wins because an equal number elsewhere in it (「Q3」 before 「$3.0 billion」)
    is not the revenue and must not make it coarser.  None when unknown."""
    if value is None or not isinstance(entry, dict):
        return None
    billions = _billions(entry, value)
    steps = []
    token = entry.get(key) if entry.get(key) is not None else entry.get("number")
    if isinstance(token, str):
        cleaned = token.replace(",", "").replace("$", "").strip()
        decimals = len(cleaned.split(".", 1)[1]) if "." in cleaned else 0
        millions = str(entry.get("unit", "B")).upper() == "M" or abs(value) >= 1000
        steps.append(10.0 ** -decimals / (1000.0 if millions else 1.0))
    quote = entry.get("quote") if isinstance(entry.get("quote"), str) else ""
    for written in re.findall(r"\d[\d,]*(?:\.\d+)?", quote):
        number = float(written.replace(",", ""))
        decimals = len(written.split(".", 1)[1]) if "." in written else 0
        if number < 1000 and abs(number - billions) < 1e-9:
            steps.append(10.0 ** -decimals)
        elif number >= 1000 and abs(number / 1000.0 - billions) < 1e-9:
            steps.append(10.0 ** -decimals / 1000.0)
    return min(steps) if steps else None


def _billions(entry, value: float | None) -> float | None:
    if value is None:
        return None
    if (isinstance(entry, dict) and str(entry.get("unit", "B")).upper() == "M") or abs(value) >= 1000:
        return round(value / 1000.0, 6)
    return value


async def extract_release(text: str, model: dict) -> ReleaseFacts:
    haystack = _squash(text)
    facts = ReleaseFacts(source_text=text)
    raw = await _call_model(model, EXTRACT_PROMPT, text[:EXTRACT_SOURCE_CHARS])
    data = _json_object(raw)
    if not data:
        return facts
    entry = data.get("revenue")
    val, ok = _grounded_with_status(entry, "revenue_b", haystack)
    facts.revenue = _billions(entry, val)
    facts.revenue_step = _step(entry, "revenue_b", val)
    if entry and not ok:
        facts.unverified_fields.append("revenue")

    entry = data.get("gross_margin")
    val, ok = _grounded_with_status(entry, "number", haystack)
    facts.gross_margin = val
    if entry and not ok:
        facts.unverified_fields.append("gross_margin")

    entry = data.get("eps")
    val, ok = _grounded_with_status(entry, "number", haystack)
    facts.eps = val
    if entry and not ok:
        facts.unverified_fields.append("eps")

    entry = data.get("eps_gaap")
    val, ok = _grounded_with_status(entry, "number", haystack)
    facts.eps_gaap = val
    if entry and not ok:
        facts.unverified_fields.append("eps_gaap")

    entry = data.get("guidance_revenue")
    low, low_ok = _grounded_with_status(entry, "low", haystack)
    high, high_ok = _grounded_with_status(entry, "high", haystack)
    if low is not None and high is not None:
        facts.guidance.revenue_low, facts.guidance.revenue_high = _billions(entry, low), _billions(entry, high)
    if entry and (not low_ok or not high_ok):
        facts.unverified_fields.append("guidance_revenue")

    entry = data.get("guidance_gross_margin")
    val, ok = _grounded_with_status(entry, "number", haystack)
    facts.guidance.gross_margin = val
    if entry and not ok:
        facts.unverified_fields.append("guidance_gross_margin")

    entry = data.get("guidance_eps")
    val, ok = _grounded_with_status(entry, "number", haystack)
    facts.guidance.eps = val
    if entry and not ok:
        facts.unverified_fields.append("guidance_eps")

    for item in data.get("management") if isinstance(data.get("management"), list) else []:
        quote = str((item.get("quote") if isinstance(item, dict) else item) or "").strip()[:MANAGEMENT_QUOTE_CHARS]
        if quote and len(facts.management) < MANAGEMENT_MAX:
            facts.management.append({"quote": quote, "verified": _in_text(quote, haystack)})
    return facts


def management_text(facts: ReleaseFacts) -> str:
    """Management's own words as the judge reads them next to the release: one quote a paragraph."""
    return "\n\n".join(item["quote"] for item in facts.management)


# --- judge ------------------------------------------------------------------------------------------------

JUDGE_PROMPT = """你是读财报的人，要像一个懂这家公司的行业分析师那样，读完这份财报后判断：发布后第一个交易日，股价是涨、是跌，还是说不准。
只输出一个 JSON 对象，不要解释。格式：
{"direction":"up|down|unclear","confidence":"high|medium|low","reasons":[{"text":"一句话理由","quote":"原文里逐字照抄的一小段"}],"counter_argument":"最有力的反方理由"}

怎么读（不要把它简化成"超预期多少个百分点"的机械门槛）：
1. 本季实际对比上季指引，但要扣掉这家公司惯常超出的幅度（comparison 里的 *_excess_pct）。公司常把指引说低，超出指引本身不算新闻，只有超出的部分比惯常更多或更少才是信息。
2. 市场更看新指引：下一季营收、毛利率、每股收益的指引，对比本季实际和往年同期（new_*_vs_actual、new_*_vs_year_ago）。新指引明显低于本季实际，哪怕本季大幅超预期，也偏跌；新指引明显高于本季，哪怕本季平淡，也偏涨。
3. 管理层对后市的说法（commentary 与原文）：需求、供给、行业放缓持续多久、对下几个季度的措辞是更肯定还是更保留。
4. 超出部分的质量：一次性收益、税率、GAAP 与 non-GAAP 的差（eps_gaap_minus_nongaap）、毛利率是否靠一次性因素。
5. 财报前股价已经涨跌了多少（pre_release_return_*）：已经大涨说明好消息已被计入，门槛更高；已经大跌则坏消息部分已计入。
6. 如果给了 after_hours_return，它是盘后的真实反应，可作参考，但不能代替你对基本面的判断。

规则：
- 把握怎么给：新指引相对本季实际的变化越大、同向的项越多（营收、毛利率、每股收益一起变差或一起变好），再加上管理层措辞同向，把握越高。财报前股价已经涨跌的部分，只有在幅度与新指引的变化相当时才明显抵消它；指引大幅下调（或上调）的幅度远大于财报前已经反映的部分时，仍可给 high。
- confidence=high 只在多条独立证据指向同一个方向、且反方理由明显弱于它们时才给；证据互相打架、关键数字缺失、或你拿不准，就给 unclear 或 low/medium。说不准就说不准，不要硬判。
- direction 只表示"发布后第一个交易日是否会出现明显的涨或跌（约 3% 以上或超出平日波动两倍）"；预计没有大动，也给 unclear。
- 每条 reason 的 quote 必须是原文（财报全文或 commentary）里连续、逐字的片段，不要改写，不要翻译，不要拼接；找不到逐字的原文就不要写这条 reason。
- 不要使用你记忆里这家公司、这个季度之后的股价或新闻；只用给你的材料。"""


def _judge_payload(facts: ReleaseFacts, comparison: Comparison, commentary: str, after_hours_return) -> str:
    from dataclasses import asdict
    # revenue_step is the consensus line's, not the judge's; management goes in as commentary, once
    payload = {"facts": {k: v for k, v in asdict(facts).items() if k not in ("source_text", "revenue_step", "management")},
               "comparison": asdict(comparison), "commentary": commentary or "",
               "after_hours_return": after_hours_return,
               "release_text": facts.source_text[:JUDGE_SOURCE_CHARS]}
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


async def judge(facts: ReleaseFacts, comparison: Comparison, commentary: str, after_hours_return: float | None,
                model: dict) -> Judgment:
    raw = await _call_model(model, JUDGE_PROMPT, _judge_payload(facts, comparison, commentary, after_hours_return))
    result = Judgment(raw=raw)
    data = _json_object(raw)
    if not data:
        return result
    direction, confidence = data.get("direction"), data.get("confidence")
    if direction not in ("up", "down", "unclear") or confidence not in ("high", "medium", "low"):
        return result
    haystack = _squash((facts.source_text or "") + "\n" + (commentary or ""))
    reasons = []
    for item in data.get("reasons") if isinstance(data.get("reasons"), list) else []:
        if not isinstance(item, dict):
            continue
        reason_text = str(item.get("text") or "").strip()[:300]
        quote_text = str(item.get("quote") or "").strip()[:400]
        if not reason_text:
            continue
        if not quote_text or not _in_text(quote_text, haystack):
            if "引文待核对" not in reason_text:
                reason_text = f"{reason_text}（引文待核对）"
        reasons.append({"text": reason_text, "quote": quote_text})
        if len(reasons) == 3:
            break
    result.direction, result.confidence, result.reasons = direction, confidence, reasons
    counter = data.get("counter_argument")
    result.counter_argument = counter.strip() if isinstance(counter, str) else ""
    return result
