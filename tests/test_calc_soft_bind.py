"""11-29: a calculation whose input the system cannot find where the model pointed is computed, not refused (``soft``); the result says
which inputs were not verified.  12% of real calls were refused for a unit or a precision; the model then did the sum in its head."""
import json

import pytest

from app.agent_workflow.calculation import CalculationUnbound, calculate

SOURCES = [{"ordinal": 7, "quote": "Net cash provided by operating activities 258,440 (in thousands)"},
           {"ordinal": 9, "quote": "Capital expenditures 115,576"}]


def test_another_unit_than_the_source_writes_is_computed_and_marked():
    args = {"expression": "a-b", "decimals": 2, "inputs": [{"name": "a", "value": "258.44", "source_ordinal": 7},
                                                            {"name": "b", "value": "115576", "source_ordinal": 9}]}
    with pytest.raises(CalculationUnbound):                    # as it was (and still is for a replay)
        calculate(args, SOURCES, "")
    result = calculate({**args, "expression": "a*1000-b"}, SOURCES, "", soft=True)
    assert result["value"] == "142864.00" and result["unverified_inputs"] == ["a"] and result["parents"] == [9]
    assert result["inputs"] == [{"name": "a", "value": "258.44", "origin": "unverified", "declared": "source_ordinal:7"},
                                {"name": "b", "value": "115576", "source_ordinal": 9}]
    receipt, = result["input_receipts"]
    assert receipt["reason"] == "value_not_in_source" and "258440" in receipt["closest_in_source"] and "next_action" not in receipt


def test_everything_bound_is_as_before_with_nothing_added():
    args = {"expression": "a-b", "inputs": [{"name": "a", "value": "258440", "source_ordinal": 7}, {"name": "b", "value": "115576", "source_ordinal": 9}]}
    soft, strict = calculate(args, SOURCES, "", soft=True), calculate(args, SOURCES, "")
    assert soft == strict and "unverified_inputs" not in soft and soft["parents"] == [7, 9]


@pytest.mark.parametrize("item,reason,declared", [
    ({"name": "a", "value": "10.85"}, "no_origin", "none"),                                        # no numbered source (a system note's price)
    ({"name": "a", "value": "10.85", "user_stated": True}, "value_not_in_user_words", "user_stated"),
    ({"name": "a", "value": "10.85", "source_ordinal": 99}, "source_not_cited", "source_ordinal:99"),
])
def test_every_way_of_not_binding_is_computed_and_recorded_as_declared(item, reason, declared):
    result = calculate({"expression": "a*b", "inputs": [item, {"name": "b", "value": "115576", "source_ordinal": 9}]}, SOURCES, "市值多少", soft=True)
    assert result["unverified_inputs"] == ["a"] and result["input_receipts"][0]["reason"] == reason
    assert result["inputs"][0] == {"name": "a", "value": "10.85", "origin": "unverified", "declared": declared}


def test_what_is_not_a_formula_is_still_refused():
    for inputs in ([{"name": "a", "value": "1"}, {"name": "a", "value": "2"}],                    # one name twice
                   [{"name": "ab", "value": "1"}]):
        with pytest.raises(ValueError):
            calculate({"expression": "a*2", "inputs": inputs}, SOURCES, "", soft=True)
    with pytest.raises(ValueError, match="invalid_calculation"):                                  # a result that does not depend on its input
        calculate({"expression": "a*0+394", "inputs": [{"name": "a", "value": "5"}]}, SOURCES, "", soft=True)
    with pytest.raises(ValueError, match="invalid_calculation"):
        calculate({"expression": "a+b", "inputs": [{"name": "a", "value": "5"}]}, SOURCES, "", soft=True)


def test_a_stored_calculation_replays_strictly_and_its_unverified_input_as_recorded():
    made = calculate({"expression": "a*1000-b", "inputs": [{"name": "a", "value": "258.44", "source_ordinal": 7},
                                                         {"name": "b", "value": "115576", "source_ordinal": 9}]}, SOURCES, "", soft=True)
    stored = json.loads(json.dumps({k: v for k, v in made.items() if k not in ("input_receipts", "note")}))
    again = calculate({"expression": stored["expression"], "inputs": stored["inputs"], "decimals": 2}, SOURCES, None)
    assert again["value"] == made["value"] and again["parents"] == [9] and "unverified_inputs" not in again
    with pytest.raises(ValueError):                 # the source its bound input came from is gone: the calculation is no longer live
        calculate({"expression": stored["expression"], "inputs": stored["inputs"], "decimals": 2}, SOURCES[:1], None)


def test_the_model_cannot_declare_an_input_unverified_itself():
    from app.agent_tool_catalog import CalculateArgs
    with pytest.raises(Exception):
        CalculateArgs.model_validate({"expression": "a", "inputs": [{"name": "a", "value": "5", "origin": "unverified"}]})


def _cite(ordinal, made):
    kept = {k: v for k, v in made.items() if k not in ("input_receipts", "note")}
    return {"ordinal": ordinal, "source_type": "calculation", "derived": True, "quote": json.dumps(kept, ensure_ascii=False), "calculation": kept}


def test_a_second_calculation_on_an_unverified_one_carries_the_mark_on():
    """Review 11-29, finding 1: a*1 on a number with no source, then that result bound as a source, must not come out 「可复核计算」."""
    first = calculate({"expression": "a*1", "inputs": [{"name": "a", "value": "394"}]}, SOURCES, "", soft=True)
    cites = SOURCES + [_cite(10, first)]
    second = calculate({"expression": "a/b", "decimals": 4, "inputs": [{"name": "a", "value": "394.00", "source_ordinal": 10},
                                                                   {"name": "b", "value": "115576", "source_ordinal": 9}]}, cites, "", soft=True)
    assert second["unverified_inputs"] == ["a"] and second["parents"] == [9, 10]
    assert second["input_receipts"][0]["reason"] == "source_unverified" and "[10]" in second["input_receipts"][0]["next_action"]
    third = calculate({"expression": "a*100", "decimals": 2, "inputs": [{"name": "a", "value": second["value"], "source_ordinal": 11}]},
                      cites + [_cite(11, second)], "", soft=True)
    assert third["unverified_inputs"] == ["a"]                     # and on down the chain
    # with only the quote at hand (a citation restored from history), the same
    restored = [{k: v for k, v in c.items() if k != "calculation"} for c in cites]
    again = calculate({"expression": "a/b", "decimals": 4, "inputs": [{"name": "a", "value": "394.00", "source_ordinal": 10},
                                                                  {"name": "b", "value": "115576", "source_ordinal": 9}]}, restored, "", soft=True)
    assert again["unverified_inputs"] == ["a"]


def test_an_unverified_input_s_value_cannot_be_bound_from_the_calculation_that_used_it():
    first = calculate({"expression": "a*2", "inputs": [{"name": "a", "value": "777.77"}]}, SOURCES, "", soft=True)
    cites = SOURCES + [_cite(10, first)]
    second = calculate({"expression": "a+b", "inputs": [{"name": "a", "value": "777.77", "source_ordinal": 10},
                                                        {"name": "b", "value": "115576", "source_ordinal": 9}]}, cites, "", soft=True)
    assert second["unverified_inputs"] == ["a"] and second["parents"] == [9] and second["input_receipts"][0]["reason"] == "value_not_in_source"
    with pytest.raises(CalculationUnbound):          # and strictly it does not bind at all
        calculate({"expression": "a*1", "inputs": [{"name": "a", "value": "777.77", "source_ordinal": 10}]}, cites, "")


def test_no_checker_reads_an_unverified_number_or_its_result_as_a_source_s_figure():
    """Review 11-29, finding 2: the after-answer reconciliation pooled the whole calculation JSON, so a number given with no source
    (and the identity of it) passed as held by a source."""
    from app.agent_workflow import evidence
    from app.kernel import reconcile
    made = calculate({"expression": "a*b", "inputs": [{"name": "a", "value": "39412"}, {"name": "b", "value": "115576", "source_ordinal": 9}]},
                     SOURCES, "", soft=True)
    tainted = _cite(10, made)
    assert evidence.citation_check_text(tainted) == "115576"                       # only what bound
    assert evidence.citation_check_text({k: v for k, v in tainted.items() if k != "calculation"}) == "115576"
    clean = _cite(11, calculate({"expression": "a*2", "inputs": [{"name": "a", "value": "115576", "source_ordinal": 9}]}, SOURCES, ""))
    assert "231152" in evidence.citation_check_text(clean)                          # a calculation that bound is read as before
    answer = "净利润是 39,412 万美元。"
    assert reconcile.reconcile(answer, SOURCES, question="", user_text="")["flagged"]
    assert reconcile.reconcile(answer, SOURCES + [tainted], question="", user_text="")["flagged"]     # the unverified input vouches for nothing


def test_a_calculation_with_an_unverified_input_has_no_authority_to_pass_on():
    from app import source_authority
    official = {"ordinal": 9, "source_type": "official_filing", "quote": "Capital expenditures 115,576"}
    made = calculate({"expression": "a*b", "inputs": [{"name": "a", "value": "2"}, {"name": "b", "value": "115576", "source_ordinal": 9}]},
                     [official], "", soft=True)
    assert source_authority.tier_of(_cite(10, made), [official]) is None
    bound = calculate({"expression": "a*2", "inputs": [{"name": "a", "value": "115576", "source_ordinal": 9}]}, [official], "")
    assert source_authority.tier_of(_cite(10, bound), [official]) == 1


def test_the_tool_s_own_call_cannot_pass_an_input_off_as_a_recorded_one():
    """Review finding 4: ``origin: unverified`` on the way in is a replay's record; the soft call never takes it as one."""
    result = calculate({"expression": "a*2", "inputs": [{"name": "a", "value": "5", "origin": "unverified"}]}, SOURCES, "", soft=True)
    assert result["unverified_inputs"] == ["a"]


def test_a_stored_unverified_calculation_replays_as_the_restore_does_it():
    """What ``agent_chat_stream._restore_citations`` does for a calculation: strict, at 8 decimals, compared at the recorded precision."""
    from app.agent_workflow.calculation import agrees_at_recorded_precision
    sources = [{"ordinal": 1, "quote": "x 258,440"}, {"ordinal": 2, "quote": "Capital expenditures 115,576"}]
    made = calculate({"expression": "a*1000-b", "inputs": [{"name": "a", "value": "258.44", "source_ordinal": 5},
                                                         {"name": "b", "value": "115576", "source_ordinal": 2}]}, sources, "", soft=True)
    payload = json.loads(_cite(3, made)["quote"])
    recomputed = calculate({"expression": payload["expression"], "inputs": payload["inputs"], "decimals": 8}, sources, None)
    assert agrees_at_recorded_precision(recomputed["value"], payload["value"])
    with pytest.raises(ValueError):                  # its bound parent no longer verifies: not live
        calculate({"expression": payload["expression"], "inputs": payload["inputs"], "decimals": 8}, sources[:1], None)
    moved = [{"ordinal": 1, "quote": "x"}, {"ordinal": 2, "quote": "Capital expenditures 999"}]
    with pytest.raises(ValueError):                  # a bound input does not quietly become unverified on a replay
        calculate({"expression": payload["expression"], "inputs": payload["inputs"], "decimals": 8}, moved, None)
