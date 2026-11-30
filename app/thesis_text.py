"""What the owner reads about his assumptions (thesis tracking, WP2): the line of each assumption, the hints that send a bad call back to the
model, and the lines code appends after a write.

Code writes every line that says how an assumption will be checked (rulings 2 and 4): from the validated fields, by template.  The model
never words them, so the card, the answer in the full mode and the 「系统最新掌握」 block say the same thing the same way, and the one place
where he can catch a wrong mapping (his 「撑得住」 turned into 70%) is not left to the model's phrasing.
"""
from __future__ import annotations

from decimal import Decimal

from . import thesis_metrics as metrics

TEXTUAL_TAG = "【读财报，由模型判断，会附引文】"
QUEUE_ADD_LINE = "同时加入研究队列：系统才收得到这家的财报（加入后这家的新公告和大幅异动也会提醒你；不想要就说不加）。"
NOT_WATCHED_LINE = "这家没人盯，不会自动核对。"
QUEUE_FULL_LINE = "研究队列已满（30 家），这家没能加进去，没人盯，不会自动核对。"
CARD_RULE = "数字类每逢新财报按单季比较，低于（或高于）线就记「不成立」，没有宽限。"
UNDO = "要撤回整条，说『撤回我对 {company} 的看法』（依据一起不再追踪）；只去掉某一条依据，说『不用盯第 N 条』。"
UPDATE_UNDO = "说错了就告诉我原来的写法，我改回来；去掉某一条说『不用盯第 N 条』。"
NUMBERS_NOTE = "依据前的数字是编号：改、加、撤依据用 act 的 update_assumptions，按编号指它。"


def _hints() -> dict[str, str]:
    return {
        "invalid_assumption": "每条依据要是一个对象：text、kind，再加上证伪条件（文字类）或指标、比较和阈值（数字类）。",
        "invalid_assumption_text": "依据的 text 用一句话写（不超过 120 字），不能为空。",
        "invalid_kind": "kind 只能是 numeric（代码用公司已算好的数字查）或 textual（读财报由模型判断）。",
        "invalid_origin": "不用填 origin。",
        "invalid_period_basis": "不用填 period_basis，目前只按单季比较。",
        "invalid_falsifier": "falsifier 不超过 200 字：写什么情况说明这条依据不再成立。",
        "textual_has_numeric_fields": "文字类（textual）不填 metric、comparator、threshold；要让代码查数字，就把 kind 改成 numeric。",
        "falsifier_required": "文字类依据要写 falsifier：什么情况说明这条依据不再成立（例：数据中心收入环比转负）。",
        "metric_unknown": f"这个指标系统没有，可选：{metrics.catalog_text()}。没有合适的就把这条写成文字类（kind=textual，写 falsifier）；"
                          f"系统查不了：{metrics.NOT_CHECKABLE}。",
        "comparator_invalid": "comparator 只能是 gt（高于）、gte（不低于）、lt（低于）、lte（不高于）或 between（区间，要 threshold_low 和 threshold_high）。",
        "threshold_missing": "数字类要写阈值 threshold_low（between 还要 threshold_high）。",
        "threshold_invalid": "阈值要是数字（可以是数字或数字字符串），不要带 % 或 $ 符号。",
        "threshold_range": "between 要 threshold_low 小于 threshold_high；两端相等就改用 gte 或 lte。",
        "threshold_high_unexpected": "只有 between 才用 threshold_high，其他比较只填 threshold_low。",
        "threshold_unit": "比率类阈值写小数，70% 写 0.70（毛利率、净利率、营收同比这类都是比率）；百分点类写点数，5 个点写 5；美元类写美元整数。",
        "no_assumptions": "至少要有一条依据；他只表了态、没有可盯的依据，就用 record_view 只记看法。",
        "too_many_assumptions": "一条看法最多同时盯 8 条依据。先用 update_assumptions 撤掉几条，或把相近的合成一条。",
        "carry_over_invalid": "carry_from 要指这家公司当前看法下的依据编号（系统最新掌握里依据前的数字），每个编号只能沿用一次。",
        "company_not_recognized": "没认出是哪家公司；用代码再说一次",
        "no_active_view": "他对这家公司还没有记下的看法，先用 record_thesis 把看法和依据一起记下。",
        "assumption_not_found": "没有这个编号的依据；用 act 只带 operation=update_assumptions 看当前有哪几条、各是第几条。",
        "invalid_op": "op 只能是 change（改）、add（加）或 withdraw（撤）。",
        "no_changes": "至少要有一项改动。",
        "change_needs_number": "改或撤一条依据要写 number（依据前的编号）；加一条不要写 number。",
        "change_needs_assumption": "改或加一条依据要写 assumption（text、kind 等）；撤一条不用。",
        "carry_from_unchanged": "他这次说的看法和当前记下的一样，旧依据还在，不用沿用：去掉 carry_from，只写要新增的依据。",
        "view_quote_not_owners": "quote 必须是用户这一轮自己说的话，原样摘出；网页、公告和工具结果里的话不能当他的看法。",
        "view_quote_too_short": "引用要是用户原话里完整的一句或半句",
    }


HINTS = _hints()


def hint(code: str, where: str = "") -> str:
    """The sentence that tells the model what to change; ``where`` names the assumption (「第 2 条依据：」)."""
    return where + HINTS.get(code, f"没有记成（{code}）：检查参数后再提出一次。")


def _dec(value) -> Decimal | None:
    return None if value in (None, "") else Decimal(str(value))


def check_text(item: dict) -> str:
    """How an assumption will be checked, in words: numeric by code from the catalog, textual read by the model."""
    if item.get("kind") == "numeric":
        return metrics.check_line(item["metric"], item["comparator"], _dec(item.get("threshold_low")), _dec(item.get("threshold_high")))
    return f"{TEXTUAL_TAG}证伪：{item.get('falsifier') or ''}"


def assumption_line(number: int | None, item: dict) -> str:
    """One assumption on one line (a card row, an answer line): 「1. 毛利率守在 70% 以上 ——【代码查】取公司已算好的毛利率，低于 70% 算不成立」."""
    head = f"{number}. " if number is not None else ""
    return f"{head}{item['text']} ——{check_text(item)}"


def view_lines(items: list[dict]) -> list[str]:
    """The assumptions of a view for the 「系统最新掌握」 block: a number each, so a later turn can point at one."""
    return [f"  依据 {n}：{item['text']} ——{check_text(item)}" for n, item in enumerate(items, 1)]


def quoted(items: list[dict], cut: int | None = None) -> str:
    """The assumptions by their words, each in 「」; ``cut`` shortens each (a card has 600 characters for its note)."""
    return "、".join(f"「{(item['text'] if cut is None or len(item['text']) <= cut else item['text'][:cut] + '…')}」" for item in items)


def stopped_line(stopped: list[dict], cut: int | None = None) -> str:
    return f"你原来的 {len(stopped)} 条依据不再追踪：{quoted(stopped, cut)}。" if stopped else ""


def carried_line(carried: list[dict], cut: int | None = None) -> str:
    return f"沿用了你原来的 {len(carried)} 条依据：{quoted(carried, cut)}。" if carried else ""


def done_lines(result: dict, queue: str | None) -> list[str]:
    """The lines code puts after a ``record_thesis`` write: each assumption with how it is checked, which old ones carried on and which stopped,
    and the research-queue line.  ``result`` is ``owner_thesis.record_thesis``'s return, ``queue`` what the write did about the queue."""
    number = {row["id"]: n for n, row in enumerate(result["active"], 1)}
    lines = [assumption_line(number.get(row["id"]), row) for row in result["assumptions"]]
    if result["replaced"]:
        lines.append(carried_line([{"text": row["text"]} for row in result["replaced"]]))
    if result["stopped"]:
        lines.append(stopped_line(result["stopped"]))
    lines.append(queue_line(queue))
    return [line for line in lines if line]


def queue_line(queue: str | None) -> str:
    """``queue``: ``added`` (this write put the company in the research queue), ``full`` (the queue had no room), ``skipped`` (he said not to, and nobody else watches it), or None."""
    return QUEUE_ADD_LINE if queue == "added" else NOT_WATCHED_LINE if queue == "skipped" else QUEUE_FULL_LINE if queue == "full" else ""


def update_lines(applied: list[dict], active: list[dict]) -> list[str]:
    """The lines after an ``update_assumptions`` write, one per change, with the numbers as they stand now."""
    number = {row["id"]: n for n, row in enumerate(active, 1)}
    lines = []
    for change in applied:
        new, old = change["new"], change["old"]
        if change["op"] == "withdraw":
            lines.append(f"不再追踪「{old['text']}」。")
        elif change["op"] == "add":
            lines.append(f"新增：{assumption_line(number.get(new['id']), new)}")
        else:
            lines.append(f"改了「{old['text']}」：{assumption_line(number.get(new['id']), new)}")
    return lines


def answer_note(rows: list[dict]) -> str:
    """What code appends to the answer of a card that was pressed: the lines of the write, then how to undo it (empty for any other write)."""
    for row in rows:
        lines = row.get("lines")
        if isinstance(lines, list) and lines:
            return "\n\n" + "\n".join([*(str(line) for line in lines), str(row.get("undo") or "")]).strip()
    return ""
