"""5.6 群聊纯策略（app/team_flow）：direct_targets / reply_target / last_author / normalize / agreement / eligible。

只测纯函数，不涉及 store、模型或线程。
"""
import copy

import pytest

from app import team_flow as flow

A, B, C, D, E = "a", "b", "c", "d", "e"
ROOM = [A, B, C, D, E]


def msg(mid, kind="report", bot_id=None):
    return {"id": mid, "kind": kind, "bot_id": bot_id}


def vote(intent="chat", chair="", action="pass", reply_to=""):
    return {"action": action, "reply_to": reply_to, "intent": intent, "coordinator_id": chair}


# ---- constants ----

def test_constants_match_contract():
    assert (flow.MAX_UTTERANCES, flow.MAX_TURN_CALLS, flow.MAX_SAME_SPEAKER, flow.MAX_RESEARCH) == (8, 64, 3, 2)
    assert flow.PIPELINE_MODES == ("host", "parallel", "review", "debate")


def test_central_selection_helpers_are_gone():
    for name in ("decision", "can_speak", "turn_open", "ATTEND_ACTIONS", "MAX_DECLINES"):
        assert not hasattr(flow, name)


# ---- direct_targets / reply_target / last_author ----

def test_direct_targets_mentions_in_order_deduped_and_members_only():
    assert flow.direct_targets(ROOM, [C, "x", A, C], [], []) == [C, A]


def test_direct_targets_falls_back_to_first_quoted_member_author():
    messages = [msg("m1", "user"), msg("m2", bot_id=D), msg("m3", bot_id="gone")]
    assert flow.direct_targets(ROOM, [], ["m3", "m1", "m2"], messages) == [D]
    assert flow.direct_targets(ROOM, [], ["m1", "nope"], messages) == []
    assert flow.direct_targets(ROOM, [], [], messages) == []


def test_direct_targets_caps_at_max_utterances():
    members = [f"m{i}" for i in range(20)]
    assert flow.direct_targets(members, members, [], []) == members[:flow.MAX_UTTERANCES]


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

def test_normalize_accepts_valid_decision():
    raw = {"action": "speak", "reply_to": "m2", "intent": "debate", "coordinator_id": B}
    assert flow.normalize(raw, ROOM) == raw


@pytest.mark.parametrize("raw", [None, "speak", 7, [], {}, {"action": None}, {"action": ["speak"]},
                                 {"action": "end"}, {"action": "attend"}, {"action": ""}, {"bot_id": B}])
def test_normalize_invalid_input_never_speaks(raw):
    assert flow.normalize(raw, ROOM) == {"action": "pass", "reply_to": "", "intent": "chat", "coordinator_id": ""}


def test_normalize_has_exactly_the_four_keys_and_drops_peer_selection():
    out = flow.normalize({"action": "speak", "bot_id": B, "next": C, "speaker": D, "extra": 1}, ROOM)
    assert set(out) == {"action", "reply_to", "intent", "coordinator_id"}
    assert out["action"] == "speak" and out["coordinator_id"] == ""


@pytest.mark.parametrize("action", ["speak", "pass", "wait", "research"])
def test_normalize_actions_are_independent_of_intent_and_coordinator(action):
    out = flow.normalize({"action": action, "intent": "review", "coordinator_id": B}, ROOM)
    assert out["action"] == action and out["intent"] == "review" and out["coordinator_id"] == B


def test_normalize_unknown_intent_is_chat_and_drops_coordinator():
    for intent in ("end", "attend", "Chat!", None, 3, ["host"], ""):
        out = flow.normalize({"action": "speak", "intent": intent, "coordinator_id": B}, ROOM)
        assert out["intent"] == "chat" and out["coordinator_id"] == ""


def test_normalize_chat_intent_cannot_name_a_coordinator():
    assert flow.normalize({"intent": "chat", "coordinator_id": B}, ROOM)["coordinator_id"] == ""


def test_normalize_unknown_or_malformed_coordinator_is_empty():
    for chair in ("stranger", None, 5, ["a"], "", {"id": A}):
        assert flow.normalize({"intent": "host", "coordinator_id": chair}, ROOM)["coordinator_id"] == ""


def test_normalize_is_case_and_space_tolerant_for_words_but_not_ids():
    out = flow.normalize({"action": " Speak ", "intent": "HOST", "coordinator_id": "A"}, ROOM)
    assert out["action"] == "speak" and out["intent"] == "host" and out["coordinator_id"] == ""


def test_normalize_reply_to_validated_against_messages_when_given():
    messages = [msg("1", "user"), msg("2", bot_id=B), msg("3", "system")]
    assert flow.normalize({"reply_to": "2"}, ROOM, messages)["reply_to"] == "2"
    assert flow.normalize({"reply_to": "3"}, ROOM, messages)["reply_to"] == ""
    assert flow.normalize({"reply_to": "ghost"}, ROOM, messages)["reply_to"] == ""
    assert flow.normalize({"reply_to": 9}, ROOM, messages)["reply_to"] == ""
    assert flow.normalize({"reply_to": "2"}, ROOM, [])["reply_to"] == ""


def test_normalize_reply_to_without_messages_keeps_only_strings():
    assert flow.normalize({"reply_to": "2"}, ROOM)["reply_to"] == "2"
    assert flow.normalize({"reply_to": 2}, ROOM)["reply_to"] == ""
    assert flow.normalize({"reply_to": None}, ROOM)["reply_to"] == ""


def test_normalize_does_not_mutate_input():
    raw = {"action": "speak", "intent": "host", "coordinator_id": B}
    before = copy.deepcopy(raw)
    flow.normalize(raw, ROOM)
    assert raw == before


# ---- agreement ----

def test_agreement_no_votes_or_bad_input_is_chat():
    assert flow.agreement({}, ROOM) == ("chat", "")
    assert flow.agreement({A: vote("host")}, []) == ("chat", "")
    assert flow.agreement(None, ROOM) == ("chat", "")
    assert flow.agreement({A: "host", B: 3, C: None}, ROOM) == ("chat", "")


def test_agreement_requires_strict_majority_of_total_room():
    two = {A: vote("parallel"), B: vote("parallel")}
    assert flow.agreement(two, ROOM) == ("chat", "")                       # 2/5
    three = {**two, C: vote("parallel")}
    assert flow.agreement(three, ROOM) == ("parallel", "")                 # 3/5


def test_agreement_half_is_not_a_majority():
    assert flow.agreement({A: vote("debate"), B: vote("debate")}, [A, B, C, D]) == ("chat", "")
    assert flow.agreement({A: vote("debate"), B: vote("debate"), C: vote("debate")}, [A, B, C, D]) == ("debate", "")


def test_agreement_missing_votes_count_against():
    # 5 成员只有 2 票回来，哪怕全部一致也不够。
    assert flow.agreement({A: vote("review"), B: vote("review")}, ROOM) == ("chat", "")


def test_agreement_split_intents_do_not_combine():
    votes = {A: vote("host"), B: vote("host"), C: vote("debate"), D: vote("debate"), E: vote("review")}
    assert flow.agreement(votes, ROOM) == ("chat", "")


def test_agreement_chat_votes_are_not_a_workflow():
    votes = {m: vote("chat") for m in ROOM}
    assert flow.agreement(votes, ROOM) == ("chat", "")


def test_agreement_unknown_intents_are_chat_votes():
    votes = {m: vote("end") for m in ROOM}
    votes[A] = vote("host")
    assert flow.agreement(votes, ROOM) == ("chat", "")


def test_agreement_ignores_votes_from_non_members():
    votes = {"x": vote("host"), "y": vote("host"), "z": vote("host"), A: vote("host")}
    assert flow.agreement(votes, ROOM) == ("chat", "")


def test_agreement_temporary_chair_needs_its_own_strict_majority():
    votes = {A: vote("host", B), B: vote("host", B), C: vote("host", B), D: vote("chat"), E: vote("chat")}
    assert flow.agreement(votes, ROOM) == ("host", B)
    split = {A: vote("host", B), B: vote("host", B), C: vote("host", C), D: vote("chat"), E: vote("chat")}
    assert flow.agreement(split, ROOM) == ("host", "")                     # 意图过半，但召集人只有 2/5
    none_named = {A: vote("host"), B: vote("host"), C: vote("host")}
    assert flow.agreement(none_named, ROOM) == ("host", "")


def test_agreement_chair_votes_from_other_intents_do_not_count():
    votes = {A: vote("host", B), B: vote("host"), C: vote("host"),
             D: vote("debate", B), E: vote("debate", B)}
    assert flow.agreement(votes, ROOM) == ("host", "")


def test_agreement_unknown_chair_gives_no_leader():
    votes = {m: vote("review", "stranger") for m in ROOM}
    assert flow.agreement(votes, ROOM) == ("review", "")


def test_agreement_reads_only_own_vote_per_member_and_ignores_extra_selection_keys():
    votes = {m: {"action": "speak", "intent": "chat", "bot_id": B, "next": B} for m in ROOM}
    assert flow.agreement(votes, ROOM) == ("chat", "")


def test_agreement_chair_not_in_room_is_no_chair_even_with_majority():
    votes = {A: vote("host", "x"), B: vote("host", "x"), C: vote("host", "x")}
    assert flow.agreement(votes, ROOM) == ("host", "")


def test_agreement_vote_ordering_does_not_matter():
    base = [(A, vote("host", C)), (B, vote("host", C)), (C, vote("host", C)), (D, vote("chat")), (E, vote("review"))]
    for order in (base, list(reversed(base)), base[2:] + base[:2]):
        assert flow.agreement(dict(order), ROOM) == ("host", C)


def test_agreement_does_not_mutate_inputs():
    votes = {A: vote("host", B), B: vote("host", B), C: vote("host", B)}
    members = list(ROOM)
    before = copy.deepcopy(votes)
    flow.agreement(votes, members)
    assert votes == before and members == ROOM


def test_agreement_duplicate_members_do_not_inflate_the_room():
    assert flow.agreement({A: vote("host")}, [A, A, A]) == ("host", "")   # 1/1 房间
    assert flow.agreement({A: vote("host")}, [A, A, B]) == ("chat", "")   # 1/2 不是多数


def test_agreement_single_member_room():
    assert flow.agreement({A: vote("summary", A)}, [A]) == ("summary", A)


# ---- eligible ----

def test_eligible_lists_everyone_except_last_speaker_in_room_order():
    messages = [msg("1", "user"), msg("2", bot_id=C)]
    assert flow.eligible(ROOM, messages, {}, set(), set()) == [A, B, D, E]


def test_eligible_after_user_message_is_the_whole_room():
    assert flow.eligible(ROOM, [msg("1", "user")], {}, set(), set()) == ROOM
    assert flow.eligible(ROOM, [], {}, set(), set()) == ROOM


def test_eligible_excludes_busy_failed_and_capped():
    said = {A: flow.MAX_SAME_SPEAKER, B: flow.MAX_SAME_SPEAKER - 1, E: 99}
    assert flow.eligible(ROOM, [msg("1", "user")], said, {C}, {D}) == [B]


def test_eligible_ignores_system_messages_when_finding_last_author():
    messages = [msg("1", bot_id=B), msg("2", "system"), msg("3", "dispatch", bot_id=D)]
    assert flow.eligible(ROOM, messages, {}, set(), set()) == [A, C, D, E]   # 只有 B 是最近的对话作者


def test_eligible_has_no_weighting_by_room_position_or_said_counts():
    said = {A: 2, B: 0, C: 1}
    out = flow.eligible(ROOM, [msg("1", "user")], said, set(), set())
    assert out == ROOM
    assert flow.eligible(list(reversed(ROOM)), [msg("1", "user")], said, set(), set()) == list(reversed(ROOM))


def test_eligible_tolerates_odd_inputs_and_does_not_mutate():
    said = {A: "many", B: None, C: True, D: 1.5}
    busy, failed = {"ghost"}, set()
    members = [A, A, B, 3, C, D]
    assert flow.eligible(members, [], said, busy, failed) == [A, B, C, D]
    assert said == {A: "many", B: None, C: True, D: 1.5} and busy == {"ghost"} and members == [A, A, B, 3, C, D]
    assert flow.eligible(ROOM, [], None, set(), set()) == ROOM


def test_eligible_empty_room_and_everyone_done():
    assert flow.eligible([], [], {}, set(), set()) == []
    assert flow.eligible([A, B], [], {}, {A}, {B}) == []


def test_eligible_stop_condition_all_capped_or_busy_is_empty():
    said = {m: flow.MAX_SAME_SPEAKER for m in ROOM}
    assert flow.eligible(ROOM, [msg("1", "user")], said, set(), set()) == []


# ---- bot-specific isolation ----

def test_isolation_one_members_decision_does_not_change_anothers_normalization():
    mine = {"action": "wait", "intent": "chat"}
    peer = {"action": "speak", "bot_id": B, "reply_to": "m1", "intent": "host", "coordinator_id": A}
    before = flow.normalize(mine, ROOM)
    flow.normalize(peer, ROOM)
    assert flow.normalize(mine, ROOM) == before == {"action": "wait", "reply_to": "", "intent": "chat", "coordinator_id": ""}


def test_isolation_a_peer_cannot_select_a_speaker_via_its_vote():
    votes = {A: {"action": "speak", "bot_id": B, "speaker": B, "coordinator_id": B},
             B: vote("chat"), C: vote("chat"), D: vote("chat"), E: vote("chat")}
    assert flow.agreement(votes, ROOM) == ("chat", "")
    assert flow.normalize(votes[A], ROOM)["action"] == "speak"
    assert flow.eligible(ROOM, [msg("1", "user")], {}, set(), set()) == ROOM   # 选择权不变：人人各自决定


def test_isolation_each_member_counted_once_with_own_vote_only():
    # 一张票里写另一位成员的名字不会为那位成员投票。
    votes = {A: {"intent": "host", "coordinator_id": A, "votes": {B: "host", C: "host"}}}
    assert flow.agreement(votes, ROOM) == ("chat", "")
