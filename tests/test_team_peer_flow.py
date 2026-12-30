"""Independent decisions and safe references in a continuous conversation."""
import copy

import pytest

from app import team_flow as flow

A, B, C, D, E = "a", "b", "c", "d", "e"
ROOM = [A, B, C, D, E]


def msg(mid, kind="report", bot_id=None):
    return {"id": mid, "kind": kind, "bot_id": bot_id}


def test_central_selection_helpers_are_gone():
    for name in ("decision", "can_speak", "turn_open", "ATTEND_ACTIONS", "MAX_DECLINES", "agreement", "MAX_UTTERANCES", "MAX_SAME_SPEAKER"):
        assert not hasattr(flow, name)


# ---- direct_targets / reply_target / last_author ----

def test_direct_targets_mentions_in_order_deduped_and_members_only():
    assert flow.direct_targets(ROOM, [C, "x", A, C], [], []) == [C, A]


def test_direct_targets_falls_back_to_first_quoted_member_author():
    messages = [msg("m1", "user"), msg("m2", bot_id=D), msg("m3", bot_id="gone")]
    assert flow.direct_targets(ROOM, [], ["m3", "m1", "m2"], messages) == [D]
    assert flow.direct_targets(ROOM, [], ["m1", "nope"], messages) == []
    assert flow.direct_targets(ROOM, [], [], messages) == []


def test_direct_targets_not_limited_by_turn_length():
    members = [f"m{i}" for i in range(20)]
    assert flow.direct_targets(members, members, [], []) == members


def test_last_author_ignores_system_and_user():
    assert flow.last_author([]) is None
    assert flow.last_author([msg("1", bot_id=B), msg("2", "system"), msg("3", "dispatch", bot_id=C)]) == B
    assert flow.last_author([msg("1", bot_id=B), msg("2", "user")]) is None


def test_reply_target_prefers_valid_candidate_then_latest_not_self():
    messages = [msg("1", "user"), msg("2", bot_id=B), msg("3", bot_id=A), msg("4", "system")]
    assert flow.reply_target(messages, "2", "3", speaker=A) == "2"
    assert flow.reply_target(messages, "4", 7, None, "zzz", speaker=A) == "2"
    assert flow.reply_target(messages, speaker=B) == "3"
    assert flow.reply_target([], "1") == ""


# ---- normalize ----


@pytest.mark.parametrize("value", [None, {}, [], 3, {"action": ["x"]}, {"action": "host"}])
def test_malformed_choices_are_silent(value):
    assert flow.normalize(value, [])["action"] == "pass"


@pytest.mark.parametrize("action", ["speak", "pass", "wait", "research"])
def test_normalize_cannot_choose_a_speaker_or_trigger_a_mode(action):
    data = dict(action=action, intent="host", bot_id=B, coordinator_id=B, task=" 看回款 ", slot=3,
                reply_to="m", independent=True)
    before = copy.deepcopy(data)
    assert flow.normalize(data, [msg("m")]) == dict(action=action, task="看回款", slot=3, reply_to="m",
                                                    independent=True, cancel_task="")
    assert before == data


@pytest.mark.parametrize("slot", [-1, 0, 1000, True, None, "2", {}])
def test_invalid_slot_and_reply_are_not_used(slot):
    result = flow.normalize(dict(slot=slot, reply_to="fake", task="a"*600), [])
    assert result["slot"] == 0 and not result["reply_to"] and len(result["task"]) == 500


def test_every_free_member_except_last_speaker_receives_the_post():
    assert flow.eligible(ROOM, [msg("m", bot_id=C)], {D}, {B}) == [A, E]
    assert flow.eligible(ROOM, [msg("u","user")], set(), set()) == ROOM
