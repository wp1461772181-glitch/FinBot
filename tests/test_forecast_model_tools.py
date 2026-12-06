"""Forecasting is frozen: by default the chat model is not offered its read or its three operations (``forecast_freeze``)."""
import json
import os
import subprocess
import sys

from app import forecast_freeze
from app.kernel import act, loop

FORECAST = ("forecast", "start_historical_replay", "revise_forecast")


def test_the_switch_is_off_unless_set(monkeypatch):
    monkeypatch.delenv("FORECAST_MODEL_TOOLS", raising=False)
    assert forecast_freeze.model_tools_offered() is False
    for value, expected in (("on", True), ("1", True), ("off", False), ("", False), ("maybe", False)):
        monkeypatch.setenv("FORECAST_MODEL_TOOLS", value)
        assert forecast_freeze.model_tools_offered() is expected


def test_what_is_offered_without_forecasting_is_everything_else_in_the_same_order():
    without = act.offered_operations(False)
    assert not set(FORECAST) & set(without) and act.offered_operations(True) == act.OPERATIONS
    assert without == tuple(n for n in act.OPERATIONS if n not in FORECAST) and "analyze" in without and "translate_content" in without
    reads = ("query_financials", "query_latest_forecast", "query_materials")
    assert loop.offered_reads(reads, False) == ("query_financials", "query_materials") and loop.offered_reads(reads, True) == reads


def test_every_operation_stays_known_for_cards_and_pages(monkeypatch):
    # A card already waiting and a job started from a page name the operation: those paths read OPERATIONS, never OFFERED.
    from app.kernel import press
    assert set(FORECAST) <= set(act.OPERATIONS)
    monkeypatch.setattr(act, "OFFERED", act.offered_operations(False))
    assert press._ours({"name": "forecast", "arguments": {"symbol": "AAPL"}}, False)
    assert press._ours({"name": "start_historical_replay", "arguments": {"symbol": "AAPL"}}, False)
    assert press._ours({"name": "revise_forecast", "arguments": {"root_id": "r"}, "candidates": []}, True)
    assert not press._ours({"name": "no_such_operation", "arguments": {}}, False)


def test_a_server_with_the_default_offers_the_model_no_forecasting():
    """The real default, in a fresh interpreter (the lists are built when the kernel is imported)."""
    code = (
        "import json\n"
        "from app.kernel import act, loop, prompt\n"
        "d = act.ACT_SCHEMA['function']\n"
        "print(json.dumps({'enum': d['parameters']['properties']['operation']['enum'], 'text': d['description'],\n"
        "                  'reads': list(loop.READ_TOOLS), 'wake': prompt.wake_system_text(), 'unattended': prompt.UNATTENDED_NOTE,\n"
        "                  'suggest': sorted(act.unattended_suggestions())}))\n")
    env = {k: v for k, v in os.environ.items() if k != "FORECAST_MODEL_TOOLS"}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120, check=True).stdout
    seen = json.loads(out.strip().splitlines()[-1])
    for name in FORECAST:
        assert name not in seen["enum"] and name not in seen["text"] and name not in seen["suggest"]
    assert "query_latest_forecast" not in seen["reads"] and "query_materials" in seen["reads"]
    assert "analyze" in seen["enum"] and "translate_content" in seen["text"]
    assert "已停用、这里没有的：生成新预测、修订预测、历史回放" in seen["text"]       # the model is told what is gone, beside the list
    assert "已保存的预测" not in seen["wake"] and "持仓、公告" in seen["wake"]
    assert "分析这类操作" in seen["unattended"] and "预测这类" not in seen["unattended"]


def test_a_call_of_a_frozen_operation_is_answered_as_one_that_does_not_exist(monkeypatch):
    import asyncio
    from types import SimpleNamespace as NS
    monkeypatch.setattr(act, "OFFERED", act.offered_operations(False))
    run = NS(context=NS(identity_credential=""), writes=[], audit={})
    for name in FORECAST:
        result, outcome = asyncio.run(act._handle(run, name, {"operation": name, "arguments": {"symbol": "AAPL"}}))
        assert result["ok"] is False and result["error_code"] == "unknown_operation" and outcome == "refused:unknown_operation"


def test_with_forecasting_offered_the_directory_says_nothing_about_a_retirement():
    assert act.OFFERED == act.OPERATIONS and "已停用" not in act.ACT_SCHEMA["function"]["description"]      # conftest turns the switch on
