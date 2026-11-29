import asyncio


def test_history_marks_user_messages_with_their_turn_id(monkeypatch):
    """The browser merges externally written turns (Telegram, reminders) by turn id, so the user side needs one too."""
    import app.agent_chat_stream as stream

    async def rows(*_a, **_k):
        return {"messages": [
            {"role": "user", "content": "hi", "status": "complete", "turn_id": "t1", "tool_calls": None},
            {"role": "assistant", "content": "hello", "status": "complete", "turn_id": "t1", "tool_calls": None},
        ], "has_more": False, "next_before": None}

    monkeypatch.setattr(stream, "owned_message_page", rows)
    messages = asyncio.run(stream.get_messages("conversation", before=None, limit=20, x_chat_session="owner"))["messages"]
    assert [(m["role"], m["turn_id"]) for m in messages] == [("user", "t1"), ("assistant", "t1")]


def test_history_keeps_the_files_he_sent_and_the_files_it_made(monkeypatch):
    """11-29: the page rebuilds each message; a file it made (on the turn's final answer) and the files he sent (on his message) must survive
    that, or a reloaded page, or a turn from Telegram or WeChat, shows the answer without its file."""
    import app.agent_chat_stream as stream
    sent = [{"id": "a1", "filename": "持仓.csv", "origin": "upload"}]
    made = [{"id": "m1", "filename": "持仓.xlsx", "origin": "output"}]

    async def rows(*_a, **_k):
        return {"messages": [
            {"id": "u1", "role": "user", "content": "做成表", "status": "complete", "turn_id": "t1", "tool_calls": None, "attachments": sent},
            {"role": "assistant", "content": "", "status": "complete", "turn_id": "t1",
             "tool_calls": {"calls": [{"id": "c1", "function": {"name": "make_file", "arguments": "{}"}}]}},
            {"role": "tool", "content": "{\"ok\": true, \"data\": []}", "status": "complete", "turn_id": "t1", "tool_call_id": "c1", "tool_calls": None},
            {"role": "assistant", "content": "做好了", "status": "complete", "turn_id": "t1", "tool_calls": {"narration": []}, "files": made},
        ], "has_more": False, "next_before": None}

    monkeypatch.setattr(stream, "owned_message_page", rows)
    messages = asyncio.run(stream.get_messages("conversation", before=None, limit=20, x_chat_session="owner"))["messages"]
    user = next(m for m in messages if m["role"] == "user")
    answer = next(m for m in messages if m["role"] == "assistant" and m["content"] == "做好了")
    assert user["attachments"] == sent and answer["files"] == made
