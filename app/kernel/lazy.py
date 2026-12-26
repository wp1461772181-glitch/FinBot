"""Read tools that are not offered as full schemas every turn: they are reached through one fixed entry tool, ``more_tools``.

Why (owner's plan 11-29, step 1): ~30 read tools were offered as full definitions on every step of every turn, and nearly all of the
calls went to six of them.  Tool definitions sit at the very front of the cached prefix, so a definition added in the middle of a turn
would break the cache for every later call of the turn.  The list therefore stays the same for the whole turn, and the rarely used
reads sit behind ``more_tools``, the way ``act`` holds its operations: the description lists each with one line; a call with only
``tool`` returns that tool's argument format; a call with ``tool`` and ``arguments`` runs it through the same path as a direct call
(``toolrun.run_step_tools`` unwraps it: numbering, citations, audit and timeline see the real tool name).

Which tools are lazy is decided by data, not taste.  New kernel, last 14 days (it has run since 11-24, so 5 days, 111 turns; production
read-only query 11-29 over ``agent_messages.tool_calls->audit->timeline``), calls per tool: web_research 56, calculate 49, query_financials
36, query_market_quote 22, query_sec_filings 15, query_stock_prices 14, search_configured_news 12, query_portfolio 8, make_file 6,
query_materials 6, search_knowledge 5, calculate_formula 4, query_latest_forecast 4, read_attachment 3, query_holdings_overview 2,
query_research_queue 2, query_alerts 1; everything else 0.  Over the 14 days including the old engine (owner's figures): calculate 660,
query_financials 307, web_research 87, query_stock_prices 46, search_knowledge 38, read_history_citation 30, query_market_quote 28,
query_sec_filings 26, search_configured_news 20, query_portfolio 18, query_materials 13, calculate_formula 9, recall_conversations 5,
query_latest_forecast 5, the other tools 0-3 each.

Eager (stays a full schema): every tool with a call in either count, plus the ones whose absence would hurt:
``read_history_citation`` (the prompt's citation catalogue tells the model to call it), ``read_attachment`` (a file he sent can be read
only with it; whether a conversation holds one is not known when the list is built, and the list must not change mid-turn),
``query_alerts`` (``act``'s report_missed tells the model to look there), ``make_file`` (offered only where a file can reach him).
Lazy: the other twelve.  A tool a bot's scope or a scheduled run does not allow is neither listed nor runnable, as when it was direct.
"""
from __future__ import annotations

import copy

from ..agent_chat_identity import owner_credential_matches
from ..agent_tool_catalog import definitions, schemas

USE_TOOL = "more_tools"

# One line each, written for the model that must decide whether this is the tool it wants.  The keys are the lazy set.
LAZY_SUMMARIES: dict[str, str] = {
    "read_past_conversation": "读 recall_conversations 找到的某一段以前对话的原文（只限当前机器人读得到的对话；是记忆不是证据，不能引用）",
    "read_turn": "读较早某一轮的原话和回答：本对话的，或 recall_conversations 找到的其他对话的（要同时给 conversation_id 和 turn_id）；有原话就别只看摘要，需要时核对时间；旧的说法不是现在的事实，记忆不是证据",
    "query_research_faq": "按自然语言提问，从已审核的研究问答库里取答案",
    "query_material_analysis": "读某份已存材料最近一次的 AI 分析（AI 摘要，不是原文；有多个版本时带上一版）",
    "search_material_analysis": "在已存的 AI 分析里搜（派生资料，要核对原始来源）",
    "query_system_status": "看系统里的任务、监控、评测、回放、预测修订、索引的状态；只看，不会启动任何事",
    "list_routines": "列出例行任务（id、名称、频率、是否暂停、下次运行）；改或删例行任务前先调用它拿 id",
    "list_models": "列出模型目录、默认对话模型和各后台角色用的模型；analyze 指定模型前、或他问有哪些模型时调用",
    "list_work": "列出他手上正在跑的和最近的事：进行中的轮次、等时间的例行任务、从卡片启动的任务及状态、最近失败或停掉的",
    "list_watch_rules": "列出系统替他盯着的：他自己设的规则（id、白话）和系统默认规则；他问你在盯什么、或改删规则前调用",
    "read_workspace": "读已存的预测版本时间线、分析历史与原文、知识块和候选、可导入目录、修订候选",
    "search_x": "在 X 上搜最近 7 天的帖子（官方接口，按帖计费）；帖子是未经核实的说法，要说明出自 X，重要的要用官方来源核对",
}
LAZY_TOOLS: tuple[str, ...] = tuple(LAZY_SUMMARIES)
INVALID = {"ok": False, "error_code": "invalid_arguments",
           "hint": "more_tools 要两个字段：tool（上面列的名字之一）；带 arguments 才是真的调用，不带就返回参数格式。"}
NOT_LISTED = {"ok": False, "error_code": "tool_not_in_bot_scope", "hint": "这个工具这一轮不可用；只能用 more_tools 说明里列出的。"}


def available(names, scope=None) -> list[str]:
    """The lazy tools out of ``names`` (the reads this turn may have: the caller has already applied the unattended / channel rules)
    that a bot's scope also allows, in the fixed order of ``LAZY_TOOLS``."""
    return [n for n in LAZY_TOOLS if n in names and (scope is None or n in scope)]


def schema(names) -> dict:
    """The entry tool for these lazy tools: its description lists each with its line; ``tool`` is limited to them."""
    listing = "\n".join(f"- {n}：{LAZY_SUMMARIES[n]}" for n in names)
    return {"type": "function", "function": {
        "name": USE_TOOL,
        "description": ("少用的查询工具放在这里，要用才调用。只带 tool 调用，返回那个工具的参数格式；带上 tool 和 arguments 才是真的查询，"
                        "结果、编号和引用都和直接调用那个工具一样；没有必填参数的工具只带 tool 就直接执行。可用的：\n" + listing),
        "parameters": {"type": "object",
                       "properties": {"tool": {"type": "string", "enum": list(names)}, "arguments": {"type": "object"}},
                       "required": ["tool"], "additionalProperties": False}}}


def names_in(schemas_: list[dict]) -> frozenset[str]:
    """The lazy tools a tool list offers (what its entry tool lists): the list itself is the one place that says so."""
    for entry in schemas_ or ():
        function = entry.get("function") or {}
        if function.get("name") == USE_TOOL:
            return frozenset((function.get("parameters") or {}).get("properties", {}).get("tool", {}).get("enum") or ())
    return frozenset()


def offered_names(schemas_: list[dict]) -> list[str]:
    """Every tool a tool list lets the model use: its own names, and the lazy reads its entry tool lists."""
    return [*(s["function"]["name"] for s in schemas_), *sorted(names_in(schemas_))]


def narrow(schemas_: list[dict], wanted) -> list[dict]:
    """A tool list with its entry tool limited to the lazy tools in ``wanted`` (None: as it is); dropped when none is left."""
    offered = [n for n in names_in(schemas_) if wanted is None or n in wanted]
    kept = [s for s in schemas_ if s["function"]["name"] != USE_TOOL]
    return [*kept, schema([n for n in LAZY_TOOLS if n in offered])] if offered else kept


def unwrap(args: dict) -> tuple[str, dict | None, bool] | dict:
    """What a ``more_tools`` call's arguments ask for: ``(tool, arguments, describe_only)``, or the error result to give back."""
    tool = args.get("tool")
    if set(args) - {"tool", "arguments"} or not isinstance(tool, str) or not tool:
        return INVALID
    if "arguments" not in args:
        return tool, None, True
    if not isinstance(args["arguments"], dict):
        return INVALID
    return tool, args["arguments"], False


def effective_name(function: dict) -> str:
    """The tool a model call really is: a ``more_tools`` call with arguments is its ``tool``; anything else keeps its own name (a
    description lookup stays ``more_tools``: it reads nothing)."""
    name = (function or {}).get("name") or ""
    if name != USE_TOOL:
        return name
    import json
    try:
        args = json.loads(function.get("arguments") or "{}")
    except ValueError:
        return name
    if not isinstance(args, dict) or not isinstance(args.get("tool"), str):
        return name
    if isinstance(args.get("arguments"), dict):
        return args["tool"]
    return args["tool"] if "arguments" not in args and args["tool"] in LAZY_TOOLS and _no_required(args["tool"]) else name      # it ran: nothing to describe


def _no_required(tool: str) -> bool:
    policy = definitions().get(tool)
    return policy is not None and not policy.args_schema.model_json_schema().get("required")


def takes_no_arguments(run, tool: str) -> bool:
    """True when the lazy tool this run lists has no required argument: a call with only ``tool`` then runs it (with ``{}``) rather than
    describing it, as a direct call would."""
    return tool in names_in(getattr(run, "schemas", None)) and _no_required(tool)


def describe(run, tool: str) -> dict:
    """The result of a description lookup: the tool's summary and argument format, the shape ``act`` gives for an operation."""
    if tool not in names_in(getattr(run, "schemas", None)):
        return NOT_LISTED
    context = run.context
    owner = owner_credential_matches(getattr(context, "identity_credential", ""))
    found = schemas(owner=owner, kernel=True, names=[tool])
    if not found or tool not in definitions():
        return NOT_LISTED
    return {"ok": True, "data": [{"tool": tool, "summary": LAZY_SUMMARIES[tool], "description": found[0]["function"]["description"],
                                  "arguments": copy.deepcopy(found[0]["function"]["parameters"])}]}
