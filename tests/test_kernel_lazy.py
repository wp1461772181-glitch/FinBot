"""Tools: load when used (11-29, step 1).  The rarely used reads are one entry tool, ``more_tools``; the list is the same for the whole turn."""
import asyncio
import copy
import json

import pytest

import app.agent_chat_provider as provider
from app.agent_workflow import tools
from app.kernel import act, helper, lazy, loop, progress, toolrun
from tests.test_kernel_loop import Script, call, env, fake_consent, make_context, run, script, step  # noqa: F401  (fixtures by name)

QUESTION = {"keyword": "问答"}


def entry(schemas):
    return next(s for s in schemas if s["function"]["name"] == lazy.USE_TOOL)


def more(call_id, tool, arguments=None, **extra):
    args = {"tool": tool, **({"arguments": arguments} if arguments is not None else {}), **extra}
    return call(call_id, lazy.USE_TOOL, args)


def results(fake):
    return [json.loads(m["content"]) for m in fake.calls[-1]["messages"] if m["role"] == "tool"]


def test_the_lazy_reads_are_not_full_schemas_but_are_listed_by_the_entry_tool(env):
    schemas = loop._tool_schemas(make_context())
    names = [s["function"]["name"] for s in schemas]
    assert not set(lazy.LAZY_TOOLS) & set(names) - {"search_x"}
    description = entry(schemas)["function"]["description"]
    enum = entry(schemas)["function"]["parameters"]["properties"]["tool"]["enum"]
    for name in set(lazy.LAZY_TOOLS) - {"search_x"}:      # search_x only where a token is set (tests/test_x_search.py)
        assert name in enum and f"- {name}：" in description, name
    assert names.index("more_tools") < names.index("act")


def test_the_split_keeps_what_the_data_and_the_prompt_need_eager():
    assert set(lazy.LAZY_TOOLS) <= set(loop.READ_TOOLS) and set(lazy.LAZY_SUMMARIES) == set(lazy.LAZY_TOOLS)
    for name in ("calculate", "calculate_formula", "read_history_citation", "read_attachment", "make_file", "query_alerts", "web_research",
                 "query_financials", "query_sec_filings", "query_stock_prices", "query_market_quote", "search_knowledge",
                 "search_configured_news", "query_portfolio", "query_materials", "query_latest_forecast", "recall_conversations"):
        assert name not in lazy.LAZY_TOOLS, name


def test_a_call_with_only_the_tool_returns_its_argument_format_and_runs_nothing(env):
    fake = script(env, [step(calls=[more("c1", "query_research_faq")]), step(text="好")])
    result, _ = run()
    (row,) = results(fake)
    info = row["data"][0]
    assert row["ok"] and info["tool"] == "query_research_faq" and "keyword" in info["arguments"]["properties"] and info["summary"]
    assert env.invoked == [] and result["audit"]["tool_calls"] == 1 and result["citations"] == []


def test_a_call_with_arguments_runs_the_real_tool_as_a_direct_call_would(env):
    fake = script(env, [step(calls=[more("c1", "query_research_faq", QUESTION, say="翻问答库")]), step(text="答案 [1]")])
    result, events = run()
    assert env.invoked == [("query_research_faq", QUESTION)]          # the tool never sees the wrapper, say or item
    (row,) = results(fake)
    assert row["data"][0]["citation"] == "[1]" and len(result["citations"]) == 1       # numbered like any read
    timeline = [e for e in result["audit"]["timeline"] if e["kind"] == "tool"]
    assert [(e["name"], e.get("via")) for e in timeline] == [("query_research_faq", "more_tools")]
    assert next(e for e in events if e["event"] == "tool_start")["name"] == "query_research_faq"
    assert next(e for e in events if e["event"] == "tool_result")["name"] == "query_research_faq"
    assert result["audit"]["tool_calls"] == 1


def test_an_own_state_read_through_the_entry_is_still_an_own_state_read(env, fake_consent):
    """list_models is the owner's own state: it must not put a later tier-1 write onto a card (``_OWN_STATE_READS``), through the entry as directly."""
    env.monkeypatch.setattr(tools, "invoke", lambda *a, **k: _own_state())
    run_ = _step_run(env)
    asyncio.run(toolrun.run_step_tools(run_, [more("c1", "list_models", {})]))
    assert run_.read_results == 0 and run_.audit["tool_calls"] == 1


async def _own_state():
    return {"ok": True, "data": [{"name": "m"}]}


def _step_run(env, context=None):
    schemas = loop._tool_schemas(context or make_context())

    async def emit(event):
        pass

    return loop._Run(context=context or make_context(), emit=emit, messages=[], user_text="", schemas=schemas,
                     tool_names=frozenset(s["function"]["name"] for s in schemas), model=loop.ModelUse("anthropic", "m", "k"))


def test_a_bad_argument_gets_the_same_error_through_the_entry_as_a_direct_call(env):
    env.monkeypatch.undo()          # the real tools.invoke: its own validation
    env.monkeypatch.setattr(loop, "owner_credential_matches", lambda value: bool(value))
    context = make_context(conversation_id="conv")
    direct = asyncio.run(tools.invoke("query_research_faq", {"wrong": 1}, context))
    fake = Script([step(calls=[more("c1", "query_research_faq", {"wrong": 1})]), step(text="好")])
    from unittest.mock import patch
    with patch.object(provider, "stream_decision", fake):
        run(context=context)
    (row,) = results(fake)
    assert not direct["ok"] and row == json.loads(json.dumps(direct))


def test_a_lazy_tool_outside_the_bots_scope_is_neither_listed_nor_runnable(env):
    scope = frozenset({"query_financials", "list_models"})
    context = make_context(tool_scope=scope)
    schemas = loop._tool_schemas(context)
    assert lazy.names_in(schemas) == {"list_models"} and "list_routines" not in entry(schemas)["function"]["description"]
    fake = script(env, [step(calls=[more("c1", "list_routines", {})]), step(calls=[call("c2", "list_routines", {})]), step(text="好")])
    run(context=context)
    assert env.invoked == []
    refused = [r["error_code"] for c in fake.calls[2:] for r in results_of(c)]
    assert refused.count("tool_not_in_bot_scope") >= 2
    empty = loop._tool_schemas(make_context(tool_scope=frozenset({"query_financials"})))
    assert lazy.USE_TOOL not in [s["function"]["name"] for s in empty]          # nothing behind it: no entry tool


def results_of(call_):
    return [json.loads(m["content"]) for m in call_["messages"] if m["role"] == "tool"]


def test_a_scheduled_run_and_a_guest_are_not_offered_what_a_direct_call_was_not(env, monkeypatch):
    monkeypatch.setattr(loop.x_search, "configured", lambda: True)
    live = loop._tool_schemas(make_context(conversation_id="c"))
    assert "search_x" in lazy.names_in(live)
    unattended = loop._tool_schemas(make_context(conversation_id="c", unattended=True, action_sink=[], bot_id=None))
    assert "search_x" not in lazy.names_in(unattended)
    monkeypatch.setattr(loop, "owner_credential_matches", lambda value: False)
    guest = loop._tool_schemas(make_context(identity_credential=""))
    assert not {"list_models", "list_routines", "list_work", "list_watch_rules", "search_x"} & lazy.names_in(guest)


def test_a_tool_that_is_not_lazy_cannot_be_reached_through_the_entry(env):
    fake = script(env, [step(calls=[more("c1", "act", {"operation": "remember"}), more("c2", "more_tools", {}),
                                   call("c3", lazy.USE_TOOL, {"tool": "list_models", "arguments": "no"}), call("c4", lazy.USE_TOOL, {})]),
                        step(text="好")])
    run()
    assert [r["error_code"] for r in results(fake)] == ["tool_not_in_bot_scope", "tool_not_in_bot_scope", "invalid_arguments", "invalid_arguments"]
    assert env.invoked == []


def test_the_schema_list_is_the_same_on_every_step_of_a_turn(env):
    seen = []

    class Recording(Script):
        async def __call__(self, provider_name, model, api_key, messages, schemas, **kwargs):
            seen.append(copy.deepcopy(schemas))
            return await super().__call__(provider_name, model, api_key, messages, schemas, **kwargs)

    fake = Recording([step(calls=[more("c1", "list_models")]), step(calls=[more("c2", "query_research_faq", QUESTION)]),
                      step(calls=[call("c3", "query_financials", {"symbol": "AAPL"})]), step(text="好")])
    env.monkeypatch.setattr(provider, "stream_decision", fake)
    run()
    assert len(seen) == 4 and all(s == seen[0] for s in seen) and lazy.USE_TOOL in [s["function"]["name"] for s in seen[0]]


def test_a_step_made_only_of_lazy_lookups_is_legwork(env):
    assert lazy.USE_TOOL in loop.LOOKUP_CALLS
    wrapped = {"name": lazy.USE_TOOL, "arguments": json.dumps({"tool": "list_models", "arguments": {}})}
    assert lazy.effective_name(wrapped) == "list_models" and lazy.effective_name(wrapped) in loop.LOOKUP_CALLS
    assert lazy.effective_name({"name": lazy.USE_TOOL, "arguments": json.dumps({"tool": "query_research_faq"})}) == lazy.USE_TOOL
    assert lazy.effective_name({"name": "act", "arguments": "{}"}) == "act"
    assert lazy.effective_name({"name": lazy.USE_TOOL, "arguments": "{oops"}) == lazy.USE_TOOL
    sentence, _, system = progress.step_narration([more("c1", "list_models", {})], None)
    assert sentence == "正在看可用模型。" and system


def test_a_wake_turn_gets_the_same_split_without_search_x(env):
    schemas = loop._wake_schemas(make_context())
    names = [s["function"]["name"] for s in schemas]
    assert lazy.USE_TOOL in names and "list_models" not in names and "search_x" not in lazy.names_in(schemas)
    assert names.index(lazy.USE_TOOL) < names.index("decide")


def test_a_helper_reaches_the_lazy_reads_and_a_narrowed_helper_only_those_named(env):
    parent = _step_run(env)
    brief, offered = helper.check(parent, {"brief": "查一下"})
    assert lazy.USE_TOOL in [s["function"]["name"] for s in offered] and lazy.names_in(offered) == lazy.names_in(parent.schemas)
    brief, narrowed = helper.check(parent, {"brief": "查一下", "tools": ["query_financials", "list_models"]})
    assert [s["function"]["name"] for s in narrowed] == ["query_financials", lazy.USE_TOOL] and lazy.names_in(narrowed) == {"list_models"}
    brief, plain = helper.check(parent, {"brief": "查一下", "tools": ["query_financials"]})
    assert lazy.USE_TOOL not in [s["function"]["name"] for s in plain]
    assert helper.check(parent, {"brief": "x", "tools": ["act"]})["error_code"] == "tool_not_in_bot_scope"
    child = loop._Run(context=parent.context, emit=parent.emit, messages=[], user_text="", schemas=narrowed,
                      tool_names=frozenset(s["function"]["name"] for s in narrowed), model=parent.model, is_helper=True)
    out = asyncio.run(toolrun.run_step_tools(child, [more("h1", "list_routines", {}), more("h2", "list_models", {})]))
    assert json.loads(out[0]["content"])["error_code"] == "tool_not_in_bot_scope" and json.loads(out[1]["content"])["ok"] is True


def test_the_act_directory_writes_the_common_operations_in_full_and_every_other_name_with_its_tier():
    text = act.ACT_SCHEMA["function"]["description"]
    assert len(act.COMMON) == 21 and set(act.COMMON) <= set(act.OPERATIONS)       # 12-06: + record_thesis, update_assumptions
    assert {"remember", "forget", "follow_up", "record_trade", "set_available_funds", "fetch_sec", "initialize_prices"} <= set(act.COMMON)
    for name in act.COMMON:
        assert f"\n{name}：{act.SUMMARIES[name]}" in text, name
    for name in act.OPERATIONS:
        assert name in text, name
    sections = {}
    for block in text.split("\n\n")[1:]:
        heading, *lines = block.split("\n")
        sections[heading] = "\n".join(lines)
    for (heading, tier), names in zip((("直接生效（可撤销）", 1), ("需要用户点确认卡", 2), ("需要用户点确认卡，并且花钱或不可撤销", 3)),
                                      (act.TIER1, act.TIER2, act.TIER3)):
        for name in names:
            assert name in sections[heading + "："], (name, tier)
            assert act.tier_of(name) == tier
    assert "只带 operation 调用会返回它的参数格式" in text
    assert len(text) < 3700      # 12-06: 3500 before record_thesis and update_assumptions joined the full list (+112)
    # what the prompt or another tool's text names stays in full, and the choice guidance of the rest stays visible
    assert {"add_to_research_queue", "remove_from_research_queue", "scan_official", "ingest_web_source", "save_material_evidence"} <= set(act.COMMON)
    assert "网页用 ingest_web_source" in text and "不是盯防规则" in text and "用 remember 记成长期指令" in text


def test_the_prompt_names_the_entry_tool_and_what_stays_reachable():
    from app.kernel import prompt
    assert "more_tools" in prompt.system_text()


def test_a_helper_told_to_use_the_entry_tool_keeps_every_lazy_read_the_parent_has(env):
    parent = _step_run(env)
    for wanted, eager in ((["more_tools"], []), (["web_research", "more_tools"], ["web_research"])):
        _, offered = helper.check(parent, {"brief": "查一下", "tools": wanted})
        assert [s["function"]["name"] for s in offered] == [*eager, lazy.USE_TOOL]
        assert lazy.names_in(offered) == lazy.names_in(parent.schemas)


def test_an_eager_tool_named_through_the_entry_just_runs(env):
    fake = script(env, [step(calls=[more("c1", "web_research", {"query": "x"})]), step(text="好")])
    result, _ = run()
    assert env.invoked == [("web_research", {"query": "x"})]
    assert [(e["name"], e.get("via")) for e in result["audit"]["timeline"] if e["kind"] == "tool"] == [("web_research", "more_tools")]


def test_a_lazy_tool_without_required_arguments_runs_on_tool_alone_and_one_with_them_describes(env):
    from app.agent_tool_catalog import definitions
    assert not definitions()["list_models"].args_schema.model_json_schema().get("required")
    assert definitions()["query_research_faq"].args_schema.model_json_schema().get("required")
    assert "只带 tool 就直接执行" in entry(loop._tool_schemas(make_context()))["function"]["description"]
    fake = script(env, [step(calls=[more("c1", "list_models"), more("c2", "query_research_faq")]), step(text="好")])
    run()
    assert env.invoked == [("list_models", {})]
    first, second = results(fake)
    assert second["data"][0]["tool"] == "query_research_faq" and "arguments" in second["data"][0]
    wrapped = {"name": lazy.USE_TOOL, "arguments": json.dumps({"tool": "list_models"})}
    assert lazy.effective_name(wrapped) == "list_models"
    assert lazy.effective_name({"name": lazy.USE_TOOL, "arguments": json.dumps({"tool": "query_research_faq"})}) == lazy.USE_TOOL


def test_stored_traces_name_the_real_tool_and_hide_a_description_lookup():
    from app.agent_chat_stream import KERNEL_OWN_TOOLS
    assert lazy.USE_TOOL in KERNEL_OWN_TOOLS
    call_ = {"name": lazy.USE_TOOL, "arguments": json.dumps({"tool": "list_routines", "arguments": {}})}
    assert lazy.effective_name(call_) == "list_routines" not in KERNEL_OWN_TOOLS
    assert lazy.effective_name({"name": lazy.USE_TOOL, "arguments": json.dumps({"tool": "query_research_faq"})}) in KERNEL_OWN_TOOLS
