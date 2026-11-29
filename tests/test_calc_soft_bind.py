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
    ({"name": "a", "value": "10.85"}, "origin_invalid", "invalid"),                                # no numbered source (a system note's price)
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
