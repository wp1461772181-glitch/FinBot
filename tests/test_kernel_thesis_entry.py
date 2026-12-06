"""Thesis tracking WP2: ``record_thesis`` and ``update_assumptions``, the entry of a view with its assumptions through ``act``.

Disposable Postgres; no network, no model.  The card, the tiers, the code-written check lines, the research queue, carrying old assumptions
over to a new view, the change by number, and a pressed card as the web and Telegram send it.
"""
import asyncio
import json
import shutil
import subprocess
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import agent_bots as bots
from app import latest_known as lk
from app import owner_thesis, owner_views
from app import thesis_metrics as metrics
from app import thesis_text
from app.agent_chat_models import (AgentBot, AgentConversation, AgentMessage, AgentResearchQueue, OwnerView, PortfolioTransaction, ViewAssumption,
                                   ViewAssumptionCheck, ViewReview)
from app.agent_chat_store import owner_hash
from app.agent_tool_catalog import KERNEL_ONLY, OWNER_ONLY, definitions
from app.agent_workflow import consent
from app.agent_workflow.models import AgentConsent
from app.database import Base, SessionLocal, engine
from app.kernel import act, loop, press
from app.kernel.operation_registry import KERNEL_ONLY_OPERATIONS
from scripts import run_telegram_bridge as bridge
from test_kernel_loop import act_call, env, make_context, run as run_turn, script, step  # noqa: F401  (env is a fixture, used by name)

OWNER = "owner"
OWNER_HASH = owner_hash(OWNER)
CONVERSATION = "aaaaaaaa-1111-2222-3333-444444444444"
TURN = "bbbbbbbb-1111-2222-3333-444444444444"
SAY = "我看多英伟达，数据中心还在爆发，毛利率也撑得住"
SAY2 = "我改主意了，英伟达估值太高，但是毛利率应该还是撑得住"
MARGIN = {"text": "毛利率守在 70% 以上", "kind": "numeric", "metric": "gross_margin", "comparator": "gte", "threshold_low": 0.7}
GROWTH = {"text": "营收同比增速保持在 20% 以上", "kind": "numeric", "metric": "revenue_yoy", "comparator": "gte", "threshold_low": 0.2}
DATACENTER = {"text": "数据中心收入继续高增长", "kind": "textual", "falsifier": "数据中心收入环比转负"}
MARGIN_LINE = "【代码查】取公司已算好的毛利率，低于 70% 算不成立"
TEXTUAL_LINE = "【读财报，由模型判断，会附引文】证伪：数据中心收入环比转负"


def run(coro):
    return asyncio.run(coro)


def make_run(question=SAY, mode="default", read_results=0, unattended=False, outside=False, credential=OWNER, conversation_id=CONVERSATION):
    context = SimpleNamespace(identity_credential=credential, owner_hash=OWNER_HASH, conversation_id=conversation_id, bot_id=None, bot_name="",
                              tool_scope=None, default_company=None, watchlist=(), executor=None, unattended=unattended)
    return SimpleNamespace(context=context, user_text="", question=question, turn_id=TURN, web_rows={}, citations=[], proposals=[], question_card=None,
                           carried_sets=[], writes=[], audit={}, read_results=read_results, inbox=None, permission_mode=mode, outside_in_prompt=outside,
                           appendix=[])


def wipe():
    with SessionLocal() as db:
        for model in (ViewAssumptionCheck, ViewAssumption, ViewReview, OwnerView, AgentConsent, AgentMessage, AgentResearchQueue, PortfolioTransaction):
            db.query(model).delete()
        db.commit()


@pytest.fixture
def owner(monkeypatch, disposable_database):
    Base.metadata.create_all(engine, tables=[OwnerView.__table__, ViewReview.__table__, ViewAssumption.__table__, ViewAssumptionCheck.__table__,
                                             AgentConsent.__table__, AgentBot.__table__, AgentConversation.__table__, AgentMessage.__table__,
                                             AgentResearchQueue.__table__, PortfolioTransaction.__table__])
    wipe()
    import app.agent_chat_identity as identity
    import app.agent_chat_stream as stream
    from app.agent_workflow import tools
    for module in (consent, tools, identity, act, stream):
        monkeypatch.setattr(module, "owner_credential_matches", lambda c: c == OWNER, raising=False)
    yield
    wipe()


def thesis(question=SAY, symbol="英伟达", text="看多，数据中心还在高增长，毛利率稳", quote=None, assumptions=None, extra=None, **kwargs):
    run_ = make_run(question, **kwargs)
    arguments = {"symbol": symbol, "text": text, "quote": quote or question, "assumptions": assumptions if assumptions is not None else [MARGIN, DATACENTER],
                 **(extra or {})}
    return run(act.handle(run_, {"operation": "record_thesis", "arguments": arguments})), run_


def update(changes, symbol="NVDA", question="改一下依据", **kwargs):
    run_ = make_run(question, **kwargs)
    return run(act.handle(run_, {"operation": "update_assumptions", "arguments": {"symbol": symbol, "changes": changes}})), run_


def views(symbol="NVDA"):
    with SessionLocal() as db:
        return [(r.text, r.status) for r in db.query(OwnerView).filter_by(owner_hash=OWNER_HASH, symbol=symbol).order_by(OwnerView.created_at)]


def assumption_rows(symbol="NVDA"):
    with SessionLocal() as db:
        return [(r.text, r.status, r.view_id, r.replaced_by) for r in
                db.query(ViewAssumption).filter_by(owner_hash=OWNER_HASH, symbol=symbol).order_by(ViewAssumption.created_at, ViewAssumption.ordinal)]


def active_texts(symbol="NVDA"):
    return [a["text"] for a in owner_thesis.active_for_symbol(OWNER_HASH, symbol)]


def queue():
    with SessionLocal() as db:
        row = db.get(AgentResearchQueue, OWNER_HASH)
        return list(row.symbols) if row else []


def hold(symbol="NVDA"):
    with SessionLocal() as db:
        db.add(PortfolioTransaction(owner_hash=OWNER_HASH, symbol=symbol, kind="buy", quantity=10, price=100, occurred_on=date(2026, 11, 1)))
        db.commit()


def follow(*symbols):
    with SessionLocal() as db:
        db.add(AgentResearchQueue(owner_hash=OWNER_HASH, symbols=list(symbols)))
        db.commit()


def row_of(out):
    return out["data"][0]


# ---- the directory ----------------------------------------------------------------------------------------------------------------------

def test_both_are_tier_two_and_record_view_stays_tier_one_and_neither_is_a_forced_card():
    assert act.tier_of("record_thesis") == act.tier_of("update_assumptions") == 2
    assert {"record_thesis", "update_assumptions"} <= set(act.TIER2) and act.tier_of("record_view") == 1
    for name in ("record_thesis", "update_assumptions"):
        operation = {"name": name, "arguments": {}}
        assert not act._always_card(operation)                 # no special card in the full mode (ruling 1)
        assert definitions()[name].level == "reversible" and name in OWNER_ONLY and name in KERNEL_ONLY
        assert f"\n{name}：" in act.ACT_SCHEMA["function"]["description"]
        assert name in KERNEL_ONLY_OPERATIONS and name in bots.ALWAYS_ON


def test_the_lookup_gives_the_catalog_what_code_cannot_check_and_his_numbered_assumptions(owner):
    thesis(mode="full")
    for name in ("record_thesis", "update_assumptions"):
        out = run(act.handle(make_run(), {"operation": name}))
        info = row_of(out)
        keys = {c["key"] for c in info["metric_catalog"]}
        assert keys == set(metrics.METRICS) and info["tier"] == 2
        assert {c["threshold"] for c in info["metric_catalog"]} <= set(metrics.UNIT_HINTS.values())
        for word in ("分部收入", "EPS", "资本开支", "自由现金流", "股数", "订单"):
            assert word in info["code_cannot_check"]
        (current,) = info["current_assumptions"]
        assert current["symbol"] == "NVDA" and [a["number"] for a in current["assumptions"]] == [1, 2]
        assert MARGIN_LINE in current["assumptions"][0]["how_checked"]
    schema = json.dumps(act.describe("record_thesis")["arguments"], ensure_ascii=False)
    assert "gross_margin" in schema and "carry_from" in schema
    # the sentence that lets him carry old assumptions over sits with the operation, and the catalog is generated from the metric table
    assert "carry_from" in act.SUMMARIES["record_thesis"] and "旧依据" in act.SUMMARIES["record_thesis"]
    assert metrics.catalog_text() in definitions()["record_thesis"].description and "gross_margin" in metrics.catalog_text()


# ---- validation before anything is written ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("bad,code,words", [
    ({**MARGIN, "metric": "data_center_revenue"}, "metric_unknown", ["gross_margin", "文字类", "分部收入"]),
    ({**MARGIN, "threshold_low": 70}, "threshold_unit", ["0.70"]),
    ({**MARGIN, "comparator": "about"}, "comparator_invalid", ["gte"]),
    ({**MARGIN, "threshold_low": None}, "threshold_missing", ["阈值"]),
    ({**MARGIN, "threshold_low": "70%"}, "threshold_invalid", ["%"]),
    ({**MARGIN, "comparator": "between", "threshold_low": 0.7, "threshold_high": 0.6}, "threshold_range", ["between"]),
    ({**MARGIN, "threshold_high": 0.9}, "threshold_high_unexpected", ["between"]),
    ({"text": "管理层靠谱", "kind": "textual"}, "falsifier_required", ["falsifier"]),
    ({**DATACENTER, "metric": "revenue"}, "textual_has_numeric_fields", ["numeric"]),
    ({"text": "  ", "kind": "textual", "falsifier": "y"}, "invalid_assumption_text", ["120"]),
])
def test_a_call_that_cannot_run_is_turned_back_with_a_hint_and_nothing_is_written(owner, bad, code, words):
    out, run_ = thesis(assumptions=[MARGIN, bad])
    assert out["ok"] is False and out["error_code"] == code and out["hint"] == out["reason"]
    assert out["hint"].startswith("第 2 条依据：") and all(w in out["hint"] for w in words)
    assert run_.proposals == [] and views() == [] and assumption_rows() == [] and queue() == []


def test_a_view_that_is_not_a_company_and_a_guest_are_refused(owner):
    out, _ = thesis(symbol="那家公司")
    assert out["error_code"] == "company_not_recognized" and "用代码再说一次" in out["hint"]
    out, _ = thesis(credential="g" * 64)
    assert out["error_code"] == "owner_login_required" and views() == []


def test_the_quote_must_be_his_own_words_of_this_turn_exactly_as_record_view_checks_it(owner):
    for read in (0, 1):
        out, run_ = thesis("英伟达怎么样", quote="英伟达的数据中心还会翻倍，目标价 200", read_results=read)
        assert out["error_code"] == "view_quote_not_owners" and out["hint"] and run_.proposals == [] and views() == []
    out, _ = thesis(quote="英伟")
    assert out["error_code"] == "view_quote_too_short"
    assert out["hint"] == "引用要是用户原话里完整的一句或半句"
    run_ = make_run("英伟达怎么样")
    run_.user_text = SAY + "\n英伟达怎么样"                  # an earlier turn's words are not this turn's
    out = run(act.handle(run_, {"operation": "record_thesis", "arguments": {"symbol": "NVDA", "text": "翻倍", "quote": SAY, "assumptions": [MARGIN]}}))
    assert out["error_code"] == "view_quote_not_owners"
    out, _ = thesis(quote="数据中心还在爆发")                  # a piece of his message is enough
    assert out["data"][0]["status"] == "awaiting_confirmation"


def test_the_schema_limits_are_the_cards_limits():
    out = run(act.prepare(make_run(), "record_thesis", {"symbol": "NVDA", "text": "x", "quote": SAY, "assumptions": []}))
    assert out["error_code"] == "invalid_arguments"
    out = run(act.prepare(make_run(), "record_thesis", {"symbol": "NVDA", "text": "x", "quote": SAY, "assumptions": [MARGIN] * 8}))
    assert out["error_code"] == "invalid_arguments"                  # the card shows at most 8 rows: the view and 7 assumptions
    out = run(act.prepare(make_run(), "update_assumptions", {"symbol": "NVDA", "changes": [{"op": "withdraw", "number": 1}] * 9}))
    assert out["error_code"] == "invalid_arguments"


# ---- the card ---------------------------------------------------------------------------------------------------------------------------

def test_the_card_has_the_view_then_one_row_per_assumption_with_the_line_code_wrote(owner):
    out, run_ = thesis(assumptions=[MARGIN, GROWTH, DATACENTER])
    item = row_of(out)
    assert item["status"] == "awaiting_confirmation" and views() == [] and assumption_rows() == [] and queue() == []     # nothing written before the press
    (prepared,) = run_.proposals
    display = prepared.display
    assert prepared.tier == 2 and display["title"] == "记下你对 英伟达（NVDA）的看法，并盯 3 条依据"
    titles = [t["title"] for t in display["targets"]]
    assert titles == ["看法：看多，数据中心还在高增长，毛利率稳", f"1. 毛利率守在 70% 以上 ——{MARGIN_LINE}",
                      "2. 营收同比增速保持在 20% 以上 ——【代码查】取公司已算好的营收同比增速，低于 20% 算不成立", f"3. 数据中心收入继续高增长 ——{TEXTUAL_LINE}"]
    assert all(t["symbol"] == "NVDA" for t in display["targets"]) and display["targets"][0]["quote"] == SAY
    assert all("\n" not in t for t in titles) and len(display["title"]) <= 600 and len(display["alternative"]) <= 600
    assert "没有宽限" in display["alternative"] and "不是证据" in display["alternative"] and "撤回我对 英伟达 的看法" in display["alternative"]
    assert set(prepared.operation) == {"name", "arguments", "source_message_id", "conversation_id", "turn_id", "thesis"}
    assert prepared.operation["arguments"]["symbol"] == "NVDA" and prepared.operation["arguments"]["quote"] == SAY


def test_the_tool_result_of_a_raised_card_carries_the_lines_so_the_model_can_show_them_where_no_card_is_drawn(owner):
    out, run_ = thesis(assumptions=[MARGIN, DATACENTER])
    item = row_of(out)
    assert item["lines"][:2] == [f"1. 毛利率守在 70% 以上 ——{MARGIN_LINE}", f"2. 数据中心收入继续高增长 ——{TEXTUAL_LINE}"]
    assert thesis_text.QUEUE_ADD_LINE in item["lines"]
    assert "逐行原样列给他" in item["note"] and "不要说已经记下了" in item["note"]
    assert run_.appendix == []                    # a card is not a write: nothing is appended


def test_every_numeric_comparator_is_said_in_its_own_words(owner):
    cases = [({"comparator": "gt"}, "不高于 70%"), ({"comparator": "lt"}, "不低于 70%"), ({"comparator": "lte"}, "高于 70%"),
             ({"comparator": "between", "threshold_low": 0.6, "threshold_high": 0.8}, "不在 60% 至 80% 之间")]
    for extra, words in cases:
        out, run_ = thesis(assumptions=[{**MARGIN, **extra}])
        assert words + " 算不成立" in run_.proposals[0].display["targets"][1]["title"], out
    out, run_ = thesis(assumptions=[{"text": "营收过百亿", "kind": "numeric", "metric": "revenue", "comparator": "gte", "threshold_low": 10000000000}])
    assert "低于 $100 亿 算不成立" in run_.proposals[0].display["targets"][1]["title"]
    out, run_ = thesis(assumptions=[{"text": "毛利率不要掉", "kind": "numeric", "metric": "gross_margin_change_yoy_pp", "comparator": "gte", "threshold_low": -2}])
    assert "低于 -2 个百分点 算不成立" in run_.proposals[0].display["targets"][1]["title"]


def test_the_models_own_falsifier_is_not_what_the_numeric_line_says(owner):
    out, run_ = thesis(assumptions=[{**MARGIN, "falsifier": "毛利率一跌我就慌"}])
    line = run_.proposals[0].display["targets"][1]["title"]
    assert MARGIN_LINE in line and "我就慌" not in line


def test_seven_assumptions_fit_the_card_and_the_note_stays_within_its_room(owner):
    seven = [{"text": f"第{i}条依据" + "很长" * 20, "kind": "textual", "falsifier": "证伪" * 20} for i in range(7)]
    out, run_ = thesis(assumptions=seven)
    display = run_.proposals[0].display
    assert len(display["targets"]) == 8 and all(len(t["title"]) <= 600 for t in display["targets"])
    assert len(display["alternative"]) <= 600 and thesis_text.QUEUE_ADD_LINE in display["alternative"]


# ---- the research queue -----------------------------------------------------------------------------------------------------------------

def test_a_company_nobody_watches_joins_the_research_queue_with_the_view_and_both_the_card_and_the_answer_say_so(owner):
    out, run_ = thesis(mode="full")
    item = row_of(out)
    assert item["status"] == "done" and queue() == ["NVDA"]
    assert thesis_text.QUEUE_ADD_LINE in item["lines"] and "同时加入研究队列" in thesis_text.QUEUE_ADD_LINE
    assert "新公告和大幅异动也会提醒你" in thesis_text.QUEUE_ADD_LINE and "\n" not in thesis_text.QUEUE_ADD_LINE      # honest, and one line
    wipe()
    card, run_card = thesis()                                                # the card says it before anything is written
    assert thesis_text.QUEUE_ADD_LINE in card["data"][0]["lines"] and thesis_text.QUEUE_ADD_LINE in run_card.proposals[0].display["alternative"]


def test_the_queue_is_added_once_and_not_for_a_company_already_held_or_followed(owner):
    thesis(mode="full")
    thesis(SAY2, text="估值太高，毛利率稳", mode="full")                  # a second view of the same company: no second entry
    assert queue() == ["NVDA"]
    out, run_ = thesis(symbol="AMD", question="我看好AMD，毛利率会提高", quote="我看好AMD", assumptions=[MARGIN], mode="full")
    assert queue() == ["NVDA", "AMD"]
    wipe()
    follow("NVDA")
    out, _ = thesis(mode="full")
    assert queue() == ["NVDA"] and thesis_text.QUEUE_ADD_LINE not in row_of(out)["lines"] and thesis_text.NOT_WATCHED_LINE not in row_of(out)["lines"]
    wipe()
    hold("NVDA")
    out, run_ = thesis()
    assert thesis_text.QUEUE_ADD_LINE not in run_.proposals[0].display["alternative"] and thesis_text.NOT_WATCHED_LINE not in run_.proposals[0].display["alternative"]
    out, _ = thesis(mode="full")
    assert queue() == [] and views() == [("看多，数据中心还在高增长，毛利率稳", "active")]


def test_when_he_said_not_to_add_it_only_the_thesis_is_recorded_and_the_answer_says_nobody_watches(owner):
    out, run_ = thesis(extra={"skip_research_queue": True})
    assert thesis_text.NOT_WATCHED_LINE == "这家没人盯，不会自动核对。"
    assert thesis_text.NOT_WATCHED_LINE in row_of(out)["lines"] and thesis_text.NOT_WATCHED_LINE in run_.proposals[0].display["alternative"]
    assert thesis_text.QUEUE_ADD_LINE not in row_of(out)["lines"]
    out, _ = thesis(extra={"skip_research_queue": True}, mode="full")
    assert queue() == [] and thesis_text.NOT_WATCHED_LINE in row_of(out)["lines"] and active_texts() == ["毛利率守在 70% 以上", "数据中心收入继续高增长"]
    wipe()
    follow("NVDA")                                                           # he said not to add it, but it is already followed: it is watched
    out, _ = thesis(extra={"skip_research_queue": True}, mode="full")
    assert thesis_text.NOT_WATCHED_LINE not in row_of(out)["lines"]


def test_a_full_queue_is_said_plainly(owner):
    follow(*[f"S{i}" for i in range(30)])
    out, _ = thesis(mode="full")
    assert row_of(out)["status"] == "done" and "NVDA" not in queue() and thesis_text.QUEUE_FULL_LINE in row_of(out)["lines"]


# ---- the three modes --------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["ask", "default"])
def test_in_ask_and_default_mode_the_thesis_waits_on_a_card(owner, mode):
    out, run_ = thesis(mode=mode)
    assert row_of(out)["status"] == "awaiting_confirmation" and len(run_.proposals) == 1
    assert views() == [] and run_.writes == [{"operation": "record_thesis", "tier": 2, "outcome": "proposed"}]


def test_in_the_full_mode_it_runs_at_once_and_the_lines_and_the_undo_are_in_the_result_and_after_the_answer(owner):
    out, run_ = thesis(mode="full")
    item = row_of(out)
    assert item["status"] == "done" and run_.proposals == [] and run_.writes == [{"operation": "record_thesis", "tier": 2, "outcome": "done"}]
    assert views() == [("看多，数据中心还在高增长，毛利率稳", "active")] and active_texts() == ["毛利率守在 70% 以上", "数据中心收入继续高增长"]
    assert item["lines"] == [f"1. 毛利率守在 70% 以上 ——{MARGIN_LINE}", f"2. 数据中心收入继续高增长 ——{TEXTUAL_LINE}", thesis_text.QUEUE_ADD_LINE]
    assert item["undo"] == "要撤回整条，说『撤回我对 英伟达 的看法』（依据一起不再追踪）；只去掉某一条依据，说『不用盯第 N 条』。"
    assert item["recorded"] == "看多，数据中心还在高增长，毛利率稳" and "不要再逐条抄一遍" in item["note"]
    (tail,) = run_.appendix                       # code appends these after the model's answer (loop._finish)
    assert tail == "\n".join([*item["lines"], item["undo"]])
    again, _ = thesis(mode="full")
    assert row_of(again)["status"] == "done"


def test_in_the_full_mode_a_read_or_outside_text_in_the_turn_sends_it_back_to_a_card(owner):
    out, run_ = thesis(mode="full", read_results=1)
    assert row_of(out)["status"] == "awaiting_confirmation" and views() == [] and run_.appendix == []
    out, run_ = thesis(mode="full", outside=True)
    assert row_of(out)["status"] == "awaiting_confirmation" and views() == []


def test_the_same_call_twice_in_a_turn_writes_once_and_appends_once(owner):
    run_ = make_run(mode="full")
    call = {"operation": "record_thesis", "arguments": {"symbol": "NVDA", "text": "毛利率稳", "quote": SAY, "assumptions": [MARGIN]}}
    first, second = run(act.handle(run_, call)), run(act.handle(run_, call))
    assert row_of(first)["status"] == "done" and second["note"] == act.DONE_AGAIN
    assert len(run_.appendix) == 1 and len(active_texts()) == 1


def test_a_scheduled_run_cannot_propose_either(owner):
    assert not {"record_thesis", "update_assumptions"} & act.unattended_suggestions()
    for operation, arguments in (("record_thesis", {"symbol": "NVDA", "text": "x", "quote": SAY, "assumptions": [MARGIN]}),
                                 ("update_assumptions", {"symbol": "NVDA", "changes": [{"op": "withdraw", "number": 1}]})):
        run_ = make_run(unattended=True, mode="full")
        out = run(act.handle(run_, {"operation": operation, "arguments": arguments}))
        assert out["error_code"] == "unattended_own_words_only" and run_.proposals == [] and views() == []


def test_the_loop_puts_the_appended_lines_after_the_models_answer_and_into_what_the_client_streamed(env, owner):
    """A whole turn in the full mode: the model records the thesis and writes its one sentence; the answer ends with the lines and the undo."""
    from app import permission_mode
    env.monkeypatch.setattr(permission_mode, "get", lambda o: "full")
    arguments = {"symbol": "NVDA", "text": "毛利率稳", "quote": SAY, "assumptions": [MARGIN, DATACENTER]}
    fake = script(env, [step(calls=[act_call("c1", "record_thesis", arguments)]), step(text="记下了你的看法和两条依据。")])
    context = make_context(conversation_id=CONVERSATION, identity_credential=OWNER, owner_hash=OWNER_HASH, executor=None, bot_id=None)
    result, events = run_turn(SAY, context=context)
    assert views() == [("毛利率稳", "active")] and queue() == ["NVDA"]
    lines = [f"1. 毛利率守在 70% 以上 ——{MARGIN_LINE}", f"2. 数据中心收入继续高增长 ——{TEXTUAL_LINE}", thesis_text.QUEUE_ADD_LINE]
    undo = "要撤回整条，说『撤回我对 英伟达 的看法』（依据一起不再追踪）；只去掉某一条依据，说『不用盯第 N 条』。"
    assert result["answer"] == "记下了你的看法和两条依据。\n\n" + "\n".join([*lines, undo])
    streamed = "".join(e["text"] for e in events if e["event"] == "delta")
    assert streamed.endswith("\n".join([*lines, undo]))                        # what the client holds is the same text
    (row,) = [json.loads(m["content"]) for m in fake.calls[-1]["messages"] if m["role"] == "tool"]
    assert row["data"][0]["lines"] == lines and row["data"][0]["undo"] == undo


# ---- an unchanged view, a replaced one, and the old assumptions ------------------------------------------------------------------------

def test_the_same_words_as_the_current_view_attach_the_assumptions_to_the_existing_version(owner):
    thesis(text="毛利率稳", assumptions=[MARGIN], mode="full")
    (before,) = owner_views.history(OWNER_HASH, "NVDA")
    out, _ = thesis(text="毛利率稳", assumptions=[DATACENTER], mode="full")
    item = row_of(out)
    (after,) = owner_views.history(OWNER_HASH, "NVDA")
    assert after["id"] == before["id"] and views() == [("毛利率稳", "active")]                   # no new version
    assert active_texts() == ["毛利率守在 70% 以上", "数据中心收入继续高增长"]
    assert item["lines"][0].startswith("2. 数据中心收入继续高增长")                                   # numbered after the one already there
    assert not any("不再追踪" in line for line in item["lines"])
    out, run_ = thesis(text="毛利率稳", assumptions=[{**GROWTH, "carry_from": 1}], mode="full")
    assert out["error_code"] == "carry_from_unchanged" and "旧依据还在" in out["hint"]


def test_the_total_of_active_assumptions_is_capped_at_eight_on_an_unchanged_view(owner):
    many = lambda n, tag: [{"text": f"{tag}{i}", "kind": "textual", "falsifier": "证伪"} for i in range(n)]
    thesis(text="稳", assumptions=many(7, "甲"), mode="full")
    out, _ = thesis(text="稳", assumptions=many(2, "乙"), mode="full")
    assert out["error_code"] == "too_many_assumptions" and "当前有：第 1 条" in out["hint"] and len(active_texts()) == 7


def test_a_replaced_view_carries_only_what_the_model_rewrote_and_the_old_row_points_at_the_new_one(owner):
    thesis(mode="full")
    old_ids = {a["text"]: a["id"] for a in owner_thesis.active_for_symbol(OWNER_HASH, "NVDA")}
    out, _ = thesis(SAY2, text="估值太高，但毛利率稳", assumptions=[{**MARGIN, "carry_from": 1}, {"text": "估值回落到 30 倍以内", "kind": "textual", "falsifier": "市盈率高于 40 倍"}],
                    mode="full")
    item = row_of(out)
    assert views() == [("看多，数据中心还在高增长，毛利率稳", "superseded"), ("估值太高，但毛利率稳", "active")]
    new = {a["text"]: a for a in owner_thesis.active_for_symbol(OWNER_HASH, "NVDA")}
    assert list(new) == ["毛利率守在 70% 以上", "估值回落到 30 倍以内"] and new["毛利率守在 70% 以上"]["id"] != old_ids["毛利率守在 70% 以上"]
    with SessionLocal() as db:
        old_row = db.get(ViewAssumption, __import__("uuid").UUID(old_ids["毛利率守在 70% 以上"]))
        assert old_row.status == "replaced" and str(old_row.replaced_by) == new["毛利率守在 70% 以上"]["id"] and old_row.ended_at is not None
        stopped = db.get(ViewAssumption, __import__("uuid").UUID(old_ids["数据中心收入继续高增长"]))
        assert stopped.status == "active"                      # left on the old version, which nothing checks
    lines = item["lines"]
    assert "沿用了你原来的 1 条依据：「毛利率守在 70% 以上」。" in lines and "你原来的 1 条依据不再追踪：「数据中心收入继续高增长」。" in lines
    assert lines[0].startswith("1. 毛利率守在 70% 以上") and lines[1].startswith("2. 估值回落到 30 倍以内")


def test_a_replaced_view_with_nothing_carried_says_the_old_ones_are_no_longer_tracked_on_the_card_and_in_the_answer(owner):
    thesis(mode="full")
    out, run_ = thesis(SAY2, text="估值太高", assumptions=[{"text": "估值回落", "kind": "textual", "falsifier": "估值再涨"}])
    assert "你原来的 2 条依据不再追踪：「毛利率守在 70% 以上」、「数据中心收入继续高增长」。" in row_of(out)["lines"]
    assert "你原来的 2 条依据不再追踪" in run_.proposals[0].display["alternative"] and "取代你之前的看法" in run_.proposals[0].display["alternative"]
    out, _ = thesis(SAY2, text="估值太高", assumptions=[{"text": "估值回落", "kind": "textual", "falsifier": "估值再涨"}], mode="full")
    assert "你原来的 2 条依据不再追踪：「毛利率守在 70% 以上」、「数据中心收入继续高增长」。" in row_of(out)["lines"]
    assert active_texts() == ["估值回落"]


def test_a_replaced_view_when_the_old_one_had_no_assumptions_has_nothing_to_say_about_them(owner):
    owner_views.record(OWNER_HASH, "NVDA", "先观望", "我想先观望英伟达")
    out, _ = thesis(mode="full")
    assert not any("不再追踪" in line or "沿用" in line for line in row_of(out)["lines"])


def test_carrying_from_a_number_that_is_not_there_or_twice_is_turned_back_with_the_numbers_that_are(owner):
    thesis(mode="full")
    for carry in (3, [1, 1]):
        specs = [{**MARGIN, "carry_from": 3}] if carry == 3 else [{**MARGIN, "carry_from": 1}, {**GROWTH, "carry_from": 1}]
        out, run_ = thesis(SAY2, text="估值太高", assumptions=specs)
        assert out["error_code"] == "carry_over_invalid" and "第 1 条「毛利率守在 70% 以上」" in out["hint"] and "第 2 条「数据中心收入继续高增长」" in out["hint"]
        assert run_.proposals == [] and views()[-1][1] == "active" and len(views()) == 1


def test_a_carry_is_frozen_to_the_rows_the_card_named(owner):
    thesis(mode="full")
    out, run_ = thesis(SAY2, text="估值太高", assumptions=[{**MARGIN, "carry_from": 1}])
    prepared = run_.proposals[0]
    old = owner_thesis.active_for_symbol(OWNER_HASH, "NVDA")
    assert prepared.operation["thesis"]["carry"] == {"0": old[0]["id"]}
    assert "（沿用原第 1 条）" in prepared.display["targets"][1]["title"]


# ---- update_assumptions ---------------------------------------------------------------------------------------------------------------------

def test_change_add_and_withdraw_by_the_number_he_was_shown(owner):
    thesis(assumptions=[MARGIN, GROWTH, DATACENTER], mode="full")
    out, run_ = update([{"op": "change", "number": 1, "assumption": {**MARGIN, "threshold_low": 0.65}},
                        {"op": "add", "assumption": {"text": "回购继续", "kind": "textual", "falsifier": "回购暂停"}},
                        {"op": "withdraw", "number": 2}], mode="full")
    item = row_of(out)
    assert item["status"] == "done" and run_.writes == [{"operation": "update_assumptions", "tier": 2, "outcome": "done"}]
    assert active_texts() == ["毛利率守在 70% 以上", "数据中心收入继续高增长", "回购继续"]
    with SessionLocal() as db:
        by_status = {s: [r.text for r in db.query(ViewAssumption).filter_by(owner_hash=OWNER_HASH, status=s)] for s in ("replaced", "withdrawn")}
    assert by_status == {"replaced": ["毛利率守在 70% 以上"], "withdrawn": ["营收同比增速保持在 20% 以上"]}
    first = owner_thesis.active_for_symbol(OWNER_HASH, "NVDA")[0]
    assert first["threshold_low"] == "0.65"
    assert item["lines"] == ["改了「毛利率守在 70% 以上」：1. 毛利率守在 70% 以上 ——【代码查】取公司已算好的毛利率，低于 65% 算不成立",
                             f"新增：3. 回购继续 ——【读财报，由模型判断，会附引文】证伪：回购暂停", "不再追踪「营收同比增速保持在 20% 以上」。"]
    assert run_.appendix == ["\n".join([*item["lines"], thesis_text.UPDATE_UNDO])]


def test_update_waits_on_a_card_in_default_mode_and_the_card_names_each_change(owner):
    thesis(assumptions=[MARGIN, GROWTH], mode="full")
    out, run_ = update([{"op": "withdraw", "number": 2}, {"op": "add", "assumption": DATACENTER}])
    assert row_of(out)["status"] == "awaiting_confirmation" and active_texts() == ["毛利率守在 70% 以上", "营收同比增速保持在 20% 以上"]
    display = run_.proposals[0].display
    assert [t["title"] for t in display["targets"]] == ["不再追踪第 2 条：「营收同比增速保持在 20% 以上」", f"新增：3. 数据中心收入继续高增长 ——{TEXTUAL_LINE}".replace("3. ", "")]
    assert row_of(out)["lines"][0] == "不再追踪第 2 条：「营收同比增速保持在 20% 以上」" and display["title"] == "改你对 英伟达（NVDA）的看法下的依据"


def test_update_hints_and_nothing_written(owner):
    out, _ = update([{"op": "withdraw", "number": 1}])
    assert out["error_code"] == "no_active_view" and "record_thesis" in out["hint"]
    thesis(assumptions=[MARGIN, DATACENTER], mode="full")
    cases = [([{"op": "withdraw", "number": 3}], "assumption_not_found", ["第 1 条「毛利率守在 70% 以上」"]),
             ([{"op": "withdraw", "number": 1}, {"op": "withdraw", "number": 1}], "assumption_not_found", ["第 2 项改动"]),
             ([{"op": "change", "assumption": MARGIN}], "change_needs_number", ["number"]),
             ([{"op": "add", "number": 1, "assumption": MARGIN}], "change_needs_number", ["不要写 number"]),
             ([{"op": "change", "number": 1}], "change_needs_assumption", ["assumption"]),
             ([{"op": "add", "assumption": {**MARGIN, "threshold_low": 70}}], "threshold_unit", ["0.70"]),
             ([{"op": "add", "assumption": {**MARGIN, "metric": "eps"}}], "metric_unknown", ["gross_margin"])]
    for changes, code, words in cases:
        out, run_ = update(changes, mode="full")
        assert out["error_code"] == code and all(w in out["hint"] for w in words), (code, out)
        assert run_.proposals == [] and active_texts() == ["毛利率守在 70% 以上", "数据中心收入继续高增长"]
    many = [{"op": "add", "assumption": {"text": f"新{i}", "kind": "textual", "falsifier": "x"}} for i in range(7)]
    out, _ = update(many, mode="full")
    assert out["error_code"] == "too_many_assumptions" and len(active_texts()) == 2
    out, _ = update([{"op": "withdraw", "number": 1}], symbol="那家公司")
    assert out["error_code"] == "company_not_recognized"


def test_a_pressed_update_changes_the_rows_the_card_named_even_if_the_numbers_moved_meanwhile(owner):
    thesis(assumptions=[MARGIN, GROWTH, DATACENTER], mode="full")
    out, run_ = update([{"op": "withdraw", "number": 3}])
    prepared = run_.proposals[0]
    update([{"op": "withdraw", "number": 1}], mode="full")                   # the numbers shift: 数据中心 is now number 2
    press_card(prepared, run_)
    assert active_texts() == ["营收同比增速保持在 20% 以上"]


# ---- 「系统最新掌握」 ----------------------------------------------------------------------------------------------------------------------

@pytest.fixture
def block(monkeypatch):
    from app import archive_subjects as archive
    from datetime import UTC, datetime
    now = datetime(2026, 11, 25, 14, 43, tzinfo=UTC)
    monkeypatch.setattr(archive, "warm_ticker_list", lambda: None)
    monkeypatch.setattr(archive, "note_asked", lambda symbol: "ok")
    monkeypatch.setattr(lk, "_known_symbols", lambda: {"NVDA", "AMD"})
    monkeypatch.setattr(lk, "_owned_symbols", lambda owner: set())
    held = {"NVDA": {"symbol": "NVDA", "name": "英伟达", "filings": [{"form": "8-K", "accepted_at": now, "observed_at": now, "kind": None, "head": "业绩"}],
                     "news": [], "price": None}}
    monkeypatch.setattr(lk, "gather", lambda symbols, **k: [held[s] for s in symbols if s in held])
    return lambda text, owner_hash_: lk._build(text, None, None, owner_hash_, now)


def test_the_block_shows_each_active_assumption_under_the_view_with_a_number_and_how_it_is_checked(owner, block):
    thesis(assumptions=[MARGIN, DATACENTER], mode="full")
    text, _ = block("英伟达怎么样", OWNER_HASH)
    lines = text.splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith("  你的看法"))
    assert lines[at + 1] == f"  依据 1：毛利率守在 70% 以上 ——{MARGIN_LINE}"
    assert lines[at + 2] == f"  依据 2：数据中心收入继续高增长 ——{TEXTUAL_LINE}"
    assert lk.ASSUMPTIONS_NOTE in lines and "update_assumptions" in lk.ASSUMPTIONS_NOTE and "carry_from" in lk.ASSUMPTIONS_NOTE
    assert len(text) <= lk.BLOCK_LIMIT
    update([{"op": "withdraw", "number": 1}], mode="full")
    text, _ = block("英伟达怎么样", OWNER_HASH)
    assert "依据 1：数据中心收入继续高增长" in text and "毛利率守在" not in text                 # numbers are the active ones, in order
    guest, _ = block("英伟达怎么样", "")
    assert "依据" not in guest


def test_a_view_without_assumptions_has_no_extra_lines_and_a_failure_costs_only_the_lines(owner, block, monkeypatch):
    owner_views.record(OWNER_HASH, "NVDA", "先观望", "我想先观望英伟达")
    text, _ = block("英伟达怎么样", OWNER_HASH)
    assert "依据" not in text and lk.ASSUMPTIONS_NOTE not in text
    thesis(text="毛利率稳", assumptions=[MARGIN], mode="full")
    monkeypatch.setattr(owner_thesis, "for_view", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    text, _ = block("英伟达怎么样", OWNER_HASH)
    assert "你的看法" in text and "依据" not in text


def test_a_tight_block_drops_the_assumption_lines_before_it_cuts_the_view():
    from datetime import UTC, datetime
    now = datetime(2026, 11, 25, 14, 43, tzinfo=UTC)
    item = {"symbol": "NVDA", "name": "", "view": {"text": "看法" * 100, "created_at": now.isoformat()},
            "assumptions": [f"  依据 {i}：{'很长' * 60}" for i in range(1, 9)]}
    text = lk.render([item, {**item, "symbol": "AMD"}, {**item, "symbol": "AAPL"}], now=now)
    assert len(text) <= lk.BLOCK_LIMIT and text.count("  你的看法") == 3 and text.count("  依据 1：") < 3          # the last companies' go first


def test_the_evening_preparation_hands_the_model_his_assumptions(owner):
    from app.kernel import prep
    thesis(assumptions=[MARGIN], mode="full")
    view = owner_views.current(OWNER_HASH, ["NVDA"])["NVDA"]
    assert prep._assumptions(OWNER_HASH, view) == [f"毛利率守在 70% 以上 ——{MARGIN_LINE}"]
    item = {"symbol": "NVDA", "company": "英伟达", "out": "明早", "calendar": "c", "his_view": "看多", "his_assumptions": ["x"]}
    assert "    依据：x" in prep.fallback_text([item])


# ---- a pressed card: the request formats the web and Telegram send ----------------------------------------------------------------------

def mint(prepared_list, run_):
    """The card of this turn as the loop mints it (``_mint_card``): the real consent layer, the merged display."""
    conversation = CONVERSATION
    card = consent.propose(OWNER, conversation, [p.operation for p in prepared_list], loop._card_display(prepared_list), question=run_.question)
    return card, conversation


def settle(card, conversation, value, pending_id=None):
    """A press as ``loop`` hands it to ``press.settle``: the value of the button and the id of the card it belongs to."""
    events = []

    async def emit(event):
        events.append(event)

    run_ = SimpleNamespace(context=SimpleNamespace(identity_credential=OWNER, owner_hash=OWNER_HASH, conversation_id=conversation, bot_id=None, executor=None),
                           emit=emit, audit={})
    state = {"requested_pending_id": pending_id or card["id"], "pending_request": card}
    pressed = press.read(value, state)
    return run(press.settle(run_, pressed, state)), events


def press_card(prepared, run_):
    card, conversation = mint([prepared], run_)
    return settle(card, conversation, next(c["value"] for c in card["choices"] if c["label"] == "同意"))


def test_pressing_the_card_on_the_web_writes_the_view_the_assumptions_and_the_queue_and_the_answer_gets_the_lines_by_code(owner):
    out, run_ = thesis(assumptions=[MARGIN, DATACENTER])
    card, conversation = mint(run_.proposals, run_)
    assert views() == [] and queue() == []
    # the web page sends the button's own value as the message, with the card's id (chat-clarification.mjs selectedClarification)
    value = next(c["value"] for c in card["choices"] if c["label"] == "同意")
    assert value.startswith("confirm:")
    settled, events = settle(card, conversation, value)
    assert settled.outcome == "executed" and settled.fact and "confirm:" not in settled.fact
    assert views() == [("看多，数据中心还在高增长，毛利率稳", "active")] and active_texts() == ["毛利率守在 70% 以上", "数据中心收入继续高增长"] and queue() == ["NVDA"]
    assert settled.note.startswith("\n\n") and f"1. 毛利率守在 70% 以上 ——{MARGIN_LINE}" in settled.note and f"2. 数据中心收入继续高增长 ——{TEXTUAL_LINE}" in settled.note
    assert thesis_text.QUEUE_ADD_LINE in settled.note and "撤回我对 英伟达 的看法" in settled.note
    assert any(e.get("action") == "queue_sync" and e["symbols"] == ["NVDA"] for e in events)       # the page's queue refreshes
    settle(card, conversation, value)                                     # a second press runs nothing again (consent hands back the stored result)
    assert len(active_texts()) == 2 and queue() == ["NVDA"] and len(views()) == 1 and len(assumption_rows()) == 2


def test_pressing_the_same_card_from_telegram_does_the_same_through_its_button_table(owner):
    out, run_ = thesis(assumptions=[MARGIN, DATACENTER])
    card, conversation = mint(run_.proposals, run_)
    pending = {}
    keyboard = bridge._make_keyboard([card], pending, conversation, OWNER, "bot-1", "助理")
    labels = [button["text"] for row in keyboard for button in row]
    assert labels == ["同意", "换个操作", "取消"] or labels[0] == "同意" and "取消" in labels
    entry = next(e for e in pending.values() if e["label"] == "同意")
    assert entry["value"].startswith("confirm:") and entry["card_id"] == card["id"] and entry["conversation_id"] == conversation
    # Telegram posts the entry's value as the message with the card's id as pending_request_id, the same turn the web page starts
    settled, _ = settle(card, conversation, entry["value"], pending_id=entry["card_id"])
    assert settled.outcome == "executed" and active_texts() == ["毛利率守在 70% 以上", "数据中心收入继续高增长"] and queue() == ["NVDA"]
    assert f"1. 毛利率守在 70% 以上 ——{MARGIN_LINE}" in settled.note      # Telegram renders only the answer: the lines are in it
    # the report sentence the loop falls back to when the model cannot report
    assert settled.report == "已执行：记下你对 英伟达（NVDA）的看法，并盯 2 条依据。"


@pytest.mark.parametrize("button", ["cancel", "change"])
def test_cancelling_or_changing_writes_nothing_from_either_channel(owner, button):
    out, run_ = thesis()
    card, conversation = mint(run_.proposals, run_)
    value = next(c["value"] for c in card["choices"] if c["value"].startswith(button + ":"))
    settled, _ = settle(card, conversation, value)
    assert settled.outcome == "cancelled" and views() == [] and assumption_rows() == [] and queue() == []


def test_typing_agreement_while_the_card_waits_runs_nothing(owner):
    out, run_ = thesis()
    card, conversation = mint(run_.proposals, run_)
    state = {"requested_pending_id": None, "pending_request": card}
    assert press.read("同意", state) is None                                  # an ordinary typed message
    note = press.typed_note({"pending_request": card})
    assert note and "还在等用户点按钮" in note and views() == []
    assert "毛利率守在 70% 以上" in note                                       # the card's rows ride in the note, capped


def test_a_wechat_card_is_pressed_by_its_short_code(owner):
    """12-06: written when WeChat could not press a card; the short-code confirm (#103, tested in the bridge's own tests) has landed, and it
    presses any card by its ``pending_request_id``, a thesis card included."""
    text = Path("scripts/run_wechat_bridge.py").read_text(encoding="utf-8")
    assert "回复「确认 {code}」执行" in text and "pending_request_id" in text


def test_a_multi_proposal_card_keeps_each_assumption_row_its_own_sentence(owner):
    out, run_ = thesis(assumptions=[MARGIN, DATACENTER])
    other = run(act.prepare(run_, "set_position_plan", {"symbol": "NVDA", "plan_text": "回调加仓"}))
    display = loop._card_display([run_.proposals[0], other])
    titles = [t["title"] for t in display["targets"]]
    assert f"1. 毛利率守在 70% 以上 ——{MARGIN_LINE}" in titles and titles[0] == "看法：看多，数据中心还在高增长，毛利率稳"


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_web_card_keeps_every_row_the_page_whitelist_lets_through(owner, tmp_path):
    """The page's own normalizer (frontend/src/chat-clarification.mjs) applied to this card: the rows survive (the view's quote is dropped there)."""
    out, run_ = thesis(assumptions=[MARGIN, GROWTH, DATACENTER])
    card, _ = mint(run_.proposals, run_)
    script = ("import {normalizeClarification as n} from '" + str(Path("frontend/src/chat-clarification.mjs").resolve()) + "';"
              "const card=JSON.parse(process.argv[1]);console.log(JSON.stringify(n({...card,request_id:card.id})));")
    done = subprocess.run(["node", "--input-type=module", "-e", script, json.dumps(card)], capture_output=True, text=True, cwd=tmp_path, timeout=30)
    assert done.returncode == 0, done.stderr
    shown = json.loads(done.stdout)["display"]
    assert [t["title"] for t in shown["targets"]] == [t["title"] for t in card["display"]["targets"]]
    assert "quote" not in shown["targets"][0] and shown["alternative"] == card["display"]["alternative"]
