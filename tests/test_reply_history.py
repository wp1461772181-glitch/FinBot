"""Quotes sent with an earlier message reach the model on the next turn: as one labelled note before that message's question in the raw
history (layer 1), never in the question itself, the compressed layers or the summary input, and they are counted in the layer budget."""
from uuid import UUID

import app.agent_context as layers
from app import reply_quotes

QUOTE_TEXT = "第二个片段：公司披露了回购计划"


def quotes(*texts, role="assistant"):
    return reply_quotes.sidecar([reply_quotes.ReplyQuote(role=role, kind="selection", text=text) for text in texts])


def turn_rows(n, question, answer, *, protocol=None, start=None, user_id=None):
    seq = start or n * 2 - 1
    turn = str(UUID(int=n))
    return [
        {"id": user_id or str(UUID(int=1000 + n)), "role": "user", "content": question, "turn_id": turn, "sequence": seq,
         "status": "complete", "tool_calls": protocol, "tool_call_id": None},
        {"id": str(UUID(int=2000 + n)), "role": "assistant", "content": answer, "turn_id": turn, "sequence": seq + 1,
         "status": "complete", "tool_calls": None, "tool_call_id": None},
    ]


def contents(messages):
    return [(m["role"], m["content"]) for m in messages]


def context_of(rows, **kwargs):
    return layers.layer_rows(rows, [], **kwargs)


def test_inline_history_puts_the_quotes_note_before_the_question():
    rows = [*turn_rows(1, "这家公司怎么样？", "回答一", protocol=quotes(QUOTE_TEXT)), *turn_rows(2, "再问一个", "回答二")]
    messages = layers.inline_history_messages(context_of(rows, inline_catalogue=True))
    assert [m["role"] for m in messages] == ["user", "user", "assistant", "user", "assistant"]
    assert reply_quotes.is_note(messages[0]) and QUOTE_TEXT in messages[0]["content"]
    assert contents(messages[1:]) == [("user", "这家公司怎么样？"), ("assistant", "回答一"), ("user", "再问一个"), ("assistant", "回答二")]
    assert not any(reply_quotes.is_note(m) for m in messages[1:])


def test_plain_history_path_matches_the_inline_one():
    rows = turn_rows(1, "问题", "回答", protocol=quotes(QUOTE_TEXT))
    context = context_of(rows)
    groups = layers.complete_turns(context["l1_rows"])
    plain = [m for group in groups for m in layers.turn_history_messages(group)]
    assert plain == layers.inline_history_messages(context_of(rows, inline_catalogue=True))
    assert reply_quotes.is_note(plain[0]) and contents(plain[1:]) == [("user", "问题"), ("assistant", "回答")]


def test_turn_without_quotes_is_unchanged():
    rows = [*turn_rows(1, "问题一", "回答一"), *turn_rows(2, "问题二", "回答二", protocol={"other": 1})]
    context = context_of(rows)
    groups = layers.complete_turns(context["l1_rows"])
    assert layers.quote_notes(groups[0]) == [] and layers.quote_bytes(groups[1]) == 0
    expected = [m for group in groups for m in layers.project_turn_history(group)]
    assert [m for group in groups for m in layers.turn_history_messages(group)] == expected
    assert layers.inline_history_messages(context_of(rows, inline_catalogue=True)) == expected


def test_project_turn_history_stays_plain():
    group = turn_rows(1, "问题", "回答", protocol=quotes(QUOTE_TEXT))
    assert layers.project_turn_history(group) == [{"role": "user", "content": "问题"}, {"role": "assistant", "content": "回答"}]


def test_quotes_note_is_counted_in_the_layer_budget():
    plain = context_of(turn_rows(1, "问题", "回答"))
    quoted_rows = turn_rows(1, "问题", "回答", protocol=quotes(QUOTE_TEXT))
    quoted = context_of(quoted_rows)
    note_size = layers.json_bytes({"role": "user", "content": reply_quotes.note(reply_quotes.load(quotes(QUOTE_TEXT)))})
    assert quoted["l1_bytes"] - plain["l1_bytes"] == note_size
    messages = [m for g in layers.complete_turns(quoted["l1_rows"]) for m in layers.turn_history_messages(g)]
    assert quoted["l1_bytes"] == sum(layers.json_bytes(m) for m in messages)


def test_quoted_turn_that_no_longer_fits_layer_one_is_not_kept_for_its_quotes():
    rows = turn_rows(1, "问题一", "回答一") + turn_rows(2, "问题二", "回答二", protocol=quotes("x" * 5000))
    context = context_of(rows, l1_bytes=400)
    assert context["l1_rows"] == []
    assert all(reply_quotes.NOTE_HEAD not in m["content"] for m in layers.history_messages(context["half_turns"]))


def test_older_layers_carry_no_quotes():
    rows = turn_rows(1, "问题", "回答", protocol=quotes(QUOTE_TEXT))
    context = context_of(rows, l1_bytes=1)
    assert context["l1_rows"] == [] and context["half_turns"]
    messages = layers.inline_history_messages(context)
    assert QUOTE_TEXT not in str(messages) and not any(reply_quotes.is_note(m) for m in messages)
    assert QUOTE_TEXT not in str(context["half_turns"]) and QUOTE_TEXT not in str(context["overflow"])


def test_only_the_answered_messages_quotes_are_sent():
    first, second = str(UUID(int=11)), str(UUID(int=12))
    turn = str(UUID(int=1))
    rows = [
        {"id": first, "role": "user", "content": "甲", "turn_id": turn, "sequence": 1, "status": "complete", "tool_calls": quotes("甲的引用")},
        {"id": second, "role": "user", "content": "乙", "turn_id": turn, "sequence": 2, "status": "complete", "tool_calls": quotes("乙的引用")},
        {"id": str(UUID(int=21)), "role": "assistant", "content": "答", "turn_id": turn, "sequence": 3, "status": "complete",
         "tool_calls": {"reply_to": [second]}},
    ]
    messages = layers.turn_history_messages(rows)
    assert len(messages) == 3 and reply_quotes.is_note(messages[0])
    assert "乙的引用" in messages[0]["content"] and "甲的引用" not in messages[0]["content"]
    assert contents(messages[1:]) == [("user", "乙"), ("assistant", "答")]


def test_damaged_quotes_are_left_out():
    for protocol in ({"reply_quotes": "bad"}, {"reply_quotes": [{"role": "x"}]}, {"reply_quotes": []}, ["old"], None):
        group = turn_rows(1, "问题", "回答", protocol=protocol)
        assert layers.quote_notes(group) == []
        assert layers.turn_history_messages(group) == layers.project_turn_history(group)


def test_quotes_note_stays_out_of_the_conversation_the_kernel_types():
    messages = layers.turn_history_messages(turn_rows(1, "问题", "回答", protocol=quotes(QUOTE_TEXT)))
    typed = [m["content"] for m in messages if m["role"] == "user" and not reply_quotes.is_note(m)]
    assert typed == ["问题"]
