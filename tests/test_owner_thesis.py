"""Thesis tracking WP1: the assumptions under a view and their checks (``app/owner_thesis.py``, ``app/thesis_metrics.py``).  Disposable
Postgres; no network, no model."""
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app import owner_thesis as thesis
from app import owner_views
from app import thesis_metrics as metrics
from app.agent_chat_models import OwnerView, ViewAssumption, ViewAssumptionCheck, ViewReview
from app.agent_chat_store import owner_hash
from app.database import Base, SessionLocal, engine

OWNER = owner_hash("owner")
OTHER = owner_hash("somebody-else")
T0 = datetime(2026, 11, 1, tzinfo=UTC)


@pytest.fixture
def db(disposable_database):
    Base.metadata.create_all(engine, tables=[OwnerView.__table__, ViewReview.__table__, ViewAssumption.__table__, ViewAssumptionCheck.__table__])

    def wipe():
        with SessionLocal() as s:
            for model in (ViewAssumptionCheck, ViewAssumption, ViewReview, OwnerView):
                s.query(model).delete()
            s.commit()
    wipe()
    yield
    wipe()


def view(text="毛利率撑得住", symbol="NVDA", owner=OWNER, quote="我觉得英伟达毛利率撑得住") -> str:
    return owner_views.record(owner, symbol, text, quote)["view"]["id"]


def num(**kw):
    return {"text": "毛利率守在 70% 以上", "kind": "numeric", "metric": "gross_margin", "comparator": "gte", "threshold_low": "0.70", **kw}


def txt(**kw):
    return {"text": "管理层继续押注云", "kind": "textual", "falsifier": "管理层削减云投入", **kw}


def code_of(call) -> str:
    with pytest.raises(thesis.ThesisError) as caught:
        call()
    return str(caught.value)


def rows(model=ViewAssumption):
    with SessionLocal() as s:
        return s.query(model).all()


# --- the catalog -------------------------------------------------------------------------------------------------------------------------

def test_catalog_has_the_nineteen_keys_with_their_units():
    assert len(metrics.METRICS) == 19
    assert {k for k, (u, _) in metrics.METRICS.items() if u == "pp"} == {"gross_margin_change_yoy_pp", "gross_margin_change_qoq_pp"}
    assert metrics.unit_of("gross_margin") == "ratio" and metrics.unit_of("revenue") == "usd" and metrics.unit_of("nope") is None
    assert all(label for _, label in metrics.METRICS.values())


def test_formatter_writes_each_unit_the_way_the_owner_reads_it():
    assert metrics.format_value("gross_margin", "0.70") == "70%"
    assert metrics.format_value("gross_margin", Decimal("0.682")) == "68.2%"
    assert metrics.format_value("revenue_yoy", "-0.05") == "-5%"
    assert metrics.format_value("gross_margin_change_yoy_pp", 5) == "5 个百分点"
    assert metrics.format_value("revenue", 1_230_000_000) == "$12.3 亿"
    assert metrics.format_value("revenue", 56_000) == "$5.6 万"
    assert metrics.format_value("revenue", 900) == "$900"


# --- record and validate -----------------------------------------------------------------------------------------------------------------

def test_record_stores_numeric_and_textual_with_default_falsifier(db):
    vid = view()
    out = thesis.record(OWNER, vid, [num(), txt()], at=T0)
    first, second = out["assumptions"]
    assert (first["ordinal"], second["ordinal"]) == (0, 1)
    assert first["falsifier"] == "毛利率低于 70%" and first["threshold_low"] == "0.7" and first["metric_label"] == "毛利率"
    assert first["period_basis"] == "quarter" and first["origin"] == "split_by_model" and first["status"] == "active"
    assert second["kind"] == "textual" and second["metric"] is None and second["falsifier"] == "管理层削减云投入"
    assert [a["id"] for a in thesis.for_view(OWNER, vid)] == [first["id"], second["id"]]


def test_default_falsifier_for_each_comparator():
    f = metrics.default_falsifier
    assert f("gross_margin", "gt", "0.7") == "毛利率不高于 70%"
    assert f("gross_margin", "lte", "0.6") == "毛利率高于 60%"
    assert f("revenue_yoy", "lt", "0.1") == "营收同比增速不低于 10%"
    assert f("gross_margin", "between", "0.6", "0.7") == "毛利率不在 60% 至 70% 之间"
    assert f("gross_margin_change_qoq_pp", "gte", "-2") == "毛利率环比变化低于 -2 个百分点"
    assert f("revenue", "gte", "12300000000") == "单季营收低于 $123 亿"


def test_a_given_falsifier_is_kept_for_numeric(db):
    vid = view()
    out = thesis.record(OWNER, vid, [num(falsifier="任一季毛利率跌破 70%")])
    assert out["assumptions"][0]["falsifier"] == "任一季毛利率跌破 70%"


@pytest.mark.parametrize("spec, code", [
    ({"text": "", "kind": "textual", "falsifier": "x"}, "invalid_assumption_text"),
    ({"text": "字" * 121, "kind": "textual", "falsifier": "x"}, "invalid_assumption_text"),
    ({"text": "x", "kind": "guess", "falsifier": "x"}, "invalid_kind"),
    ({"text": "x", "kind": "textual"}, "falsifier_required"),
    ({"text": "x", "kind": "textual", "falsifier": "字" * 201}, "invalid_falsifier"),
    ({"text": "x", "kind": "textual", "falsifier": "y", "metric": "gross_margin"}, "textual_has_numeric_fields"),
    ({"text": "x", "kind": "textual", "falsifier": "y", "threshold_low": 1}, "textual_has_numeric_fields"),
    ({"text": "x", "kind": "textual", "falsifier": "y", "comparator": "gt"}, "textual_has_numeric_fields"),
    ({"text": "x", "kind": "textual", "falsifier": "y", "origin": "robot"}, "invalid_origin"),
    ({"text": "x", "kind": "textual", "falsifier": "y", "period_basis": "annual"}, "invalid_period_basis"),
])
def test_validation_codes_for_text_and_kind(db, spec, code):
    vid = view()
    assert code_of(lambda: thesis.record(OWNER, vid, [spec])) == code
    assert rows() == []


@pytest.mark.parametrize("change, code", [
    ({"metric": "free_cash_flow"}, "metric_unknown"),
    ({"metric": None}, "metric_unknown"),
    ({"comparator": "approx"}, "comparator_invalid"),
    ({"threshold_low": None}, "threshold_missing"),
    ({"threshold_low": "abc"}, "threshold_invalid"),
    ({"threshold_low": True}, "threshold_invalid"),
    ({"threshold_low": "NaN"}, "threshold_invalid"),
    ({"threshold_low": "1e30", "metric": "revenue"}, "threshold_invalid"),
    ({"threshold_high": "0.8"}, "threshold_high_unexpected"),
    ({"comparator": "between"}, "threshold_missing"),
    ({"comparator": "between", "threshold_high": "0.6"}, "threshold_range"),
    ({"comparator": "between", "threshold_high": "0.7"}, "threshold_range"),
    ({"threshold_low": "70"}, "threshold_unit"),
    ({"comparator": "between", "threshold_low": "0.6", "threshold_high": "80"}, "threshold_unit"),
    ({"metric": "revenue_yoy", "threshold_low": "-20"}, "threshold_unit"),
])
def test_validation_codes_for_numeric(db, change, code):
    vid = view()
    assert code_of(lambda: thesis.record(OWNER, vid, [num(**change)])) == code
    assert rows() == []


def test_unit_hint_applies_to_ratio_only(db):
    vid = view()
    out = thesis.record(OWNER, vid, [num(metric="gross_margin_change_yoy_pp", threshold_low="5", text="毛利率同比升 5 个点"),
                                     num(metric="revenue", comparator="gte", threshold_low="12300000000", text="营收破 123 亿"),
                                     num(metric="revenue_yoy", threshold_low="2.5", text="营收翻倍多")])
    assert [a["threshold_low"] for a in out["assumptions"]] == ["5", "12300000000", "2.5"]


def test_between_keeps_both_ends(db):
    vid = view()
    a = thesis.record(OWNER, vid, [num(comparator="between", threshold_low="0.6", threshold_high="0.7")])["assumptions"][0]
    assert (a["threshold_low"], a["threshold_high"]) == ("0.6", "0.7")


def test_record_needs_an_active_view_of_this_owner(db):
    first = view()
    view(text="估值太高", quote="我改主意了，估值太高")          # supersedes the first
    assert code_of(lambda: thesis.record(OWNER, first, [txt()])) == "view_not_active"
    mine = owner_views.current(OWNER, ["NVDA"])["NVDA"]["id"]
    assert code_of(lambda: thesis.record(OTHER, mine, [txt()])) == "view_not_found"
    assert code_of(lambda: thesis.record(OWNER, "not-an-id", [txt()])) == "view_not_found"
    assert code_of(lambda: thesis.record(OWNER, mine, [])) == "no_assumptions"
    assert rows() == []


def test_max_eight_active_per_view(db):
    vid = view()
    thesis.record(OWNER, vid, [txt(text=f"依据 {i}") for i in range(6)])
    assert code_of(lambda: thesis.record(OWNER, vid, [txt(), txt(), txt()])) == "too_many_assumptions"
    assert len(rows()) == 6
    thesis.record(OWNER, vid, [txt(), txt()])
    assert code_of(lambda: thesis.record(OWNER, vid, [txt()])) == "too_many_assumptions"
    # a withdrawn one frees a slot
    first = thesis.for_view(OWNER, vid)[0]["id"]
    thesis.update(OWNER, "NVDA", [{"op": "withdraw", "assumption_id": first}])
    thesis.record(OWNER, vid, [txt()])
    assert len(thesis.for_view(OWNER, vid)) == 8


# --- carry-over --------------------------------------------------------------------------------------------------------------------------

def test_carry_over_makes_new_rows_and_replaces_the_old_ones(db):
    v1 = view()
    old_keep, old_drop = [a["id"] for a in thesis.record(OWNER, v1, [num(), txt()], at=T0)["assumptions"]]
    v2 = view(text="还是看多，但估值高", quote="还是看多，但估值有点高了")
    later = T0 + timedelta(days=30)
    out = thesis.record(OWNER, v2, [num(), txt(text="估值不再扩张", falsifier="市盈率继续上升")], carry_over={0: old_keep}, at=later)
    new_keep = out["assumptions"][0]
    assert out["replaced"][0]["id"] == old_keep and out["replaced"][0]["status"] == "replaced"
    assert out["replaced"][0]["replaced_by"] == new_keep["id"] and out["replaced"][0]["ended_at"] == later.isoformat()
    assert new_keep["view_id"] == v2 and new_keep["created_at"] == later.isoformat()
    by_id = {a["id"]: a for a in thesis.for_view(OWNER, v1, include_inactive=True)}
    assert by_id[old_keep]["status"] == "replaced"
    assert by_id[old_drop]["status"] == "active" and by_id[old_drop]["replaced_by"] is None     # left as it was; nothing copied
    assert len(thesis.for_view(OWNER, v2)) == 2


def test_carry_over_rejects_foreign_or_unfit_sources(db):
    v1 = view()
    old = thesis.record(OWNER, v1, [num()])["assumptions"][0]["id"]
    other_company = view(symbol="AMD", text="AMD 看多", quote="我觉得 AMD 会涨一些")
    mine_here = thesis.record(OWNER, other_company, [num()])["assumptions"][0]["id"]
    v2 = view(text="新的看法", quote="我改看法了，换一个说法")
    assert code_of(lambda: thesis.record(OWNER, v2, [num()], carry_over={0: mine_here})) == "carry_over_invalid"    # other company
    assert code_of(lambda: thesis.record(OTHER, v2, [num()], carry_over={0: old})) == "view_not_found"
    assert code_of(lambda: thesis.record(OWNER, v2, [num()], carry_over={1: old})) == "carry_over_invalid"         # index out of range
    assert code_of(lambda: thesis.record(OWNER, v2, [num()], carry_over={0: "nope"})) == "assumption_not_found"
    assert code_of(lambda: thesis.record(OWNER, v2, [num(), num()], carry_over={0: old, 1: old})) == "carry_over_invalid"
    assert [a["status"] for a in thesis.for_view(OWNER, v1, include_inactive=True)] == ["active"]
    assert thesis.for_view(OWNER, v2) == []


# --- update ------------------------------------------------------------------------------------------------------------------------------

def test_update_change_add_and_withdraw(db):
    vid = view()
    a, b = [x["id"] for x in thesis.record(OWNER, vid, [num(), txt()], at=T0)["assumptions"]]
    at = T0 + timedelta(days=3)
    out = thesis.update(OWNER, "英伟达", [
        {"op": "change", "assumption_id": a, "assumption": num(threshold_low="0.65", text="毛利率守在 65% 以上")},
        {"op": "withdraw", "assumption_id": b},
        {"op": "add", "assumption": txt(text="新依据", falsifier="新证伪")},
    ], at=at)
    change, withdraw, add = out["applied"]
    assert change["old"]["status"] == "replaced" and change["old"]["replaced_by"] == change["new"]["id"] and change["new"]["ordinal"] == change["old"]["ordinal"]
    assert change["new"]["falsifier"] == "毛利率低于 65%" and change["old"]["ended_at"] == at.isoformat()
    assert withdraw["old"]["status"] == "withdrawn" and withdraw["new"] is None and withdraw["old"]["ended_at"] == at.isoformat()
    assert add["old"] is None and add["new"]["ordinal"] == 2
    assert [x["text"] for x in thesis.active_for_symbol(OWNER, "NVDA")] == ["毛利率守在 65% 以上", "新依据"]


def test_update_is_all_or_none_and_guarded(db):
    vid = view()
    a = thesis.record(OWNER, vid, [num()])["assumptions"][0]["id"]
    bad = [{"op": "withdraw", "assumption_id": a}, {"op": "change", "assumption_id": a, "assumption": num()}]       # same row twice
    assert code_of(lambda: thesis.update(OWNER, "NVDA", bad)) == "assumption_not_found"
    assert thesis.for_view(OWNER, vid)[0]["status"] == "active"
    assert code_of(lambda: thesis.update(OWNER, "NVDA", [{"op": "add", "assumption": num(metric="x")}])) == "metric_unknown"
    assert code_of(lambda: thesis.update(OWNER, "NVDA", [{"op": "fly"}])) == "invalid_op"
    assert code_of(lambda: thesis.update(OWNER, "NVDA", [])) == "no_changes"
    assert code_of(lambda: thesis.update(OWNER, "???", [{"op": "add", "assumption": num()}])) == "company_not_recognized"
    assert code_of(lambda: thesis.update(OWNER, "AMD", [{"op": "add", "assumption": num()}])) == "no_active_view"
    assert code_of(lambda: thesis.update(OTHER, "NVDA", [{"op": "withdraw", "assumption_id": a}])) == "no_active_view"
    with SessionLocal() as s:
        assert s.query(ViewAssumption).count() == 1


def test_update_cannot_touch_an_old_versions_assumption(db):
    v1 = view()
    old = thesis.record(OWNER, v1, [num()])["assumptions"][0]["id"]
    view(text="新的看法", quote="我改看法了，换一个说法")
    assert code_of(lambda: thesis.update(OWNER, "NVDA", [{"op": "withdraw", "assumption_id": old}])) == "assumption_not_found"


def test_update_respects_the_cap_counting_replacements_once(db):
    vid = view()
    ids = [x["id"] for x in thesis.record(OWNER, vid, [txt(text=f"依据 {i}") for i in range(8)])["assumptions"]]
    thesis.update(OWNER, "NVDA", [{"op": "change", "assumption_id": ids[0], "assumption": txt(text="改过的")}])      # 8 stays 8
    assert code_of(lambda: thesis.update(OWNER, "NVDA", [{"op": "add", "assumption": txt()}])) == "too_many_assumptions"
    assert len(thesis.for_view(OWNER, vid)) == 8


# --- checks ------------------------------------------------------------------------------------------------------------------------------

def test_record_check_is_idempotent_per_assumption_and_filing(db):
    vid = view()
    a = thesis.record(OWNER, vid, [num()])["assumptions"][0]["id"]
    first = thesis.record_check(OWNER, a, accession_number="0001045810-26-000123", verdict="broken", judged_by="code", form="10-Q",
                                period_end=date(2026, 10, 26), evidence={"value": "0.682"}, reason="不成立：本季毛利率 68.2%", flags=["basis_unaudited"], at=T0)
    again = thesis.record_check(OWNER, a, accession_number="0001045810-26-000123", verdict="holds", judged_by="code")
    assert first["status"] == "recorded" and again["status"] == "exists"
    assert again["check"]["id"] == first["check"]["id"] and again["check"]["verdict"] == "broken"
    assert len(rows(ViewAssumptionCheck)) == 1
    c = first["check"]
    assert (c["view_id"], c["symbol"], c["period_end"], c["flags"], c["evidence"]) == (vid, "NVDA", "2026-10-26", ["basis_unaudited"], {"value": "0.682"})
    other = thesis.record_check(OWNER, a, accession_number="0001045810-26-000999", verdict="holds", judged_by="code", at=T0 + timedelta(days=1))
    assert other["status"] == "recorded" and len(rows(ViewAssumptionCheck)) == 2


def test_record_check_validation_and_owner(db):
    a = thesis.record(OWNER, view(), [num()])["assumptions"][0]["id"]
    ok = {"accession_number": "0001-26-1", "verdict": "holds", "judged_by": "code"}
    assert code_of(lambda: thesis.record_check(OWNER, a, **{**ok, "verdict": "maybe"})) == "invalid_verdict"
    assert code_of(lambda: thesis.record_check(OWNER, a, **{**ok, "judged_by": "me"})) == "invalid_judge"
    assert code_of(lambda: thesis.record_check(OWNER, a, **{**ok, "accession_number": ""})) == "invalid_accession"
    assert code_of(lambda: thesis.record_check(OTHER, a, **ok)) == "assumption_not_found"
    long = thesis.record_check(OWNER, a, **{**ok, "reason": "字" * 300})["check"]["reason"]
    assert len(long) == 240
    assert len(rows(ViewAssumptionCheck)) == 1


def test_latest_check_and_history_order(db):
    v1 = view()
    a, b = [x["id"] for x in thesis.record(OWNER, v1, [num(), txt()])["assumptions"]]
    for i, verdict in enumerate(["holds", "unknown", "broken"]):
        thesis.record_check(OWNER, a, accession_number=f"acc-{i}", verdict=verdict, judged_by="code", at=T0 + timedelta(days=i))
    assert thesis.latest_check(OWNER, a)["accession_number"] == "acc-2" and thesis.latest_check(OWNER, b) is None
    assert thesis.latest_check(OTHER, a) is None and thesis.latest_check(OWNER, "nope") is None
    v2 = view(text="新的看法", quote="我改看法了，换一个说法")
    c = thesis.record(OWNER, v2, [txt(text="第三条")])["assumptions"][0]["id"]
    history = thesis.history_for_views(OWNER, [v1, v2, "bad-id"])
    assert set(history) == {v1, v2}
    assert [x["id"] for x in history[v1]] == [a, b] and [x["id"] for x in history[v2]] == [c]
    assert [k["accession_number"] for k in history[v1][0]["checks"]] == ["acc-2", "acc-1", "acc-0"]
    assert history[v1][0]["latest_check"]["verdict"] == "broken" and history[v1][1]["checks"] == [] and history[v1][1]["latest_check"] is None
    assert thesis.history_for_views(OTHER, [v1]) == {} and thesis.history_for_views(OWNER, []) == {}


def test_active_for_symbol_follows_the_active_view_only(db):
    v1 = view()
    thesis.record(OWNER, v1, [num()])
    assert len(thesis.active_for_symbol(OWNER, "NVDA")) == 1 and thesis.active_for_symbol(OTHER, "NVDA") == []
    view(text="新的看法", quote="我改看法了，换一个说法")
    assert thesis.active_for_symbol(OWNER, "NVDA") == []          # the old version's assumptions stop being checked
    assert thesis.active_for_symbol(OWNER, "???") == []


# --- delete_version cascade and owner isolation -------------------------------------------------------------------------------------------

def test_delete_version_takes_its_assumptions_and_checks_and_only_its_own(db):
    v1 = view()
    a = thesis.record(OWNER, v1, [num(), txt()])["assumptions"]
    thesis.record_check(OWNER, a[0]["id"], accession_number="acc-1", verdict="holds", judged_by="code")
    v2 = view(text="新的看法", quote="我改看法了，换一个说法")
    b = thesis.record(OWNER, v2, [num()])["assumptions"][0]["id"]
    thesis.record_check(OWNER, b, accession_number="acc-1", verdict="holds", judged_by="code")
    amd = view(symbol="AMD", text="AMD 看多", quote="我觉得 AMD 会涨一些")
    thesis.record(OWNER, amd, [txt()])
    assert owner_views.delete_version(OTHER, v1) is False
    assert len(rows()) == 4 and len(rows(ViewAssumptionCheck)) == 2
    assert owner_views.delete_version(OWNER, v1) is True
    left = rows()
    assert {str(r.view_id) for r in left} == {v2, amd} and len(left) == 2
    assert [str(r.assumption_id) for r in rows(ViewAssumptionCheck)] == [b]


def test_other_owners_assumptions_stay_invisible(db):
    mine, theirs = view(), view(owner=OTHER, text="他的看法", quote="他说他看好英伟达的利润")
    a = thesis.record(OWNER, mine, [num()])["assumptions"][0]["id"]
    thesis.record(OTHER, theirs, [txt()])
    assert [x["id"] for x in thesis.for_view(OWNER, mine)] == [a]
    assert thesis.for_view(OTHER, mine) == [] and thesis.active_for_symbol(OTHER, "NVDA")[0]["view_id"] == theirs
    assert code_of(lambda: thesis.update(OTHER, "NVDA", [{"op": "withdraw", "assumption_id": a}])) == "assumption_not_found"
    assert thesis.for_view(OWNER, mine)[0]["status"] == "active"
