"""Phase 5.0: ``open_page`` can show routines, portfolio and memory as a live view (display inline / panel); every old call is unchanged."""
import asyncio
from types import SimpleNamespace

import pytest

from app.agent_tool_catalog import definitions, legacy_definitions, schemas, validate
from app.agent_workflow import tools
from app.kernel import prompt

VIEW_PAGES = ("routines", "portfolio", "memory")


def _run(args, *, owner=True, emit=True, via=None):
    events = []

    async def sink(event):
        events.append(event)

    context = SimpleNamespace(identity_credential="x", owner_hash="h", conversation_id="c", executor=None, **({"via": via} if via else {}))
    original = tools.owner_credential_matches
    tools.owner_credential_matches = lambda _value: owner
    try:
        out = asyncio.run(tools.invoke("open_page", args, context, emit=sink if emit else None))
    finally:
        tools.owner_credential_matches = original
    return out, events


def test_existing_calls_validate_to_the_original_shape():
    for page in definitions()["open_page"].args_schema.model_json_schema()["properties"]["page"]["enum"]:
        assert validate("open_page", {"page": page}) == {"page": page}
        assert validate("open_page", {"page": page, "display": "page"}) == {"page": page}
        assert validate("open_page", {"page": page, "display": None}) == {"page": page}


@pytest.mark.parametrize("page", VIEW_PAGES)
@pytest.mark.parametrize("display", ["inline", "panel"])
def test_the_three_view_pages_accept_inline_and_panel(page, display):
    assert validate("open_page", {"page": page, "display": display}) == {"page": page, "display": display}


@pytest.mark.parametrize("page", ["work", "settings_models", "knowledge", "bots", "overview", "backstage"])
@pytest.mark.parametrize("display", ["inline", "panel"])
def test_no_other_page_accepts_a_view(page, display):
    with pytest.raises(Exception):
        validate("open_page", {"page": page, "display": display})


@pytest.mark.parametrize("bad", ["Inline", "right", "", "sidebar", 1, True])
def test_unknown_display_values_are_refused(bad):
    with pytest.raises(Exception):
        validate("open_page", {"page": "portfolio", "display": bad})
    with pytest.raises(Exception):
        validate("open_page", {"page": "portfolio", "snapshot": []})


def test_the_provider_schema_keeps_the_page_list_and_adds_one_optional_display():
    schema = next(s for s in schemas(owner=True, kernel=True, granted=set(definitions())) if s["function"]["name"] == "open_page")["function"]["parameters"]
    assert schema["required"] == ["page"] and set(schema["properties"]) == {"page", "display"}
    assert schema.get("additionalProperties") is False
    assert schema["properties"]["display"]["anyOf"][0]["enum"] == ["inline", "panel", "page"]


def test_the_old_engine_does_not_see_display():
    old = legacy_definitions()["open_page"].args_schema.model_json_schema()
    assert "display" not in old["properties"]
    with pytest.raises(Exception):
        legacy_definitions()["open_page"].args_schema.model_validate({"page": "portfolio", "display": "inline"})


def test_navigation_emits_the_old_client_action_without_display():
    out, [event] = _run({"page": "portfolio"})
    assert event["event"] == "client_action" and event["action"] == "open_page" and event["page"] == "portfolio" and "display" not in event
    row = out["data"][0]
    assert set(row) == {"client_action", "page", "link"} and row["link"].endswith("/#/portfolio")      # the old row, no kind/note/display
    assert row["client_action"] == event


def test_display_page_is_the_same_navigation_as_none():
    out, [event] = _run({"page": "portfolio", "display": "page"})
    assert "display" not in event and set(out["data"][0]) == {"client_action", "page", "link"}


@pytest.mark.parametrize("display", ["inline", "panel"])
def test_a_live_view_emits_display_and_tells_the_model_it_is_a_live_view(display):
    out, [event] = _run({"page": "routines", "display": display})
    assert {k: event[k] for k in ("action", "page", "display")} == {"action": "open_page", "page": "routines", "display": display} and event["id"]
    row = out["data"][0]
    assert row["kind"] == "live_view" and row["display"] == display and "实时视图" in row["note"]
    assert "没有返回任何行" in row["note"] and "不要假设" in row["note"]
    assert row["link"].endswith("/#/routines")      # the bridge fallback is still there


def test_where_nothing_can_be_shown_the_model_is_given_the_link_not_a_view():
    out, events = _run({"page": "memory", "display": "panel"}, emit=False)
    row = out["data"][0]
    assert events == [] and row["kind"] == "navigation" and "不能显示实时视图" in row["note"] and row["link"].endswith("/#/assistant/memory")


@pytest.mark.parametrize("via", ["telegram", "wechat"])
@pytest.mark.parametrize("display", ["inline", "panel"])
def test_a_bridge_gets_the_link_even_when_an_emit_sink_exists(via, display):
    out, events = _run({"page": "portfolio", "display": display}, via=via)
    row = out["data"][0]
    assert events == [] and row["kind"] == "navigation" and "不能显示实时视图" in row["note"] and row["link"].endswith("/#/portfolio")


@pytest.mark.parametrize("via", ["telegram", "wechat"])
def test_a_bridge_plain_navigation_is_unchanged(via):
    out, [event] = _run({"page": "portfolio"}, via=via)
    assert event["action"] == "open_page" and set(out["data"][0]) == {"client_action", "page", "link"}


@pytest.mark.parametrize("via", [None, "web"])
def test_the_web_still_gets_the_live_view(via):
    out, [event] = _run({"page": "memory", "display": "panel"}, via=via)
    assert event["display"] == "panel" and out["data"][0]["kind"] == "live_view"


def test_a_view_is_for_the_owner_only():
    out, events = _run({"page": "portfolio", "display": "inline"}, owner=False)
    assert out["ok"] is False and events == []


def _messages(monkeypatch, *, owner=True, **context):
    monkeypatch.setattr(prompt, "owner_credential_matches", lambda _value: owner)
    ctx = SimpleNamespace(identity_credential="x", bot_block=None, profile_block=None, skill_block=None, unattended=False, **context)
    return prompt.build_messages("你好", ctx, [])


def _system(messages):
    return messages[0]["content"]


def test_system_text_does_not_carry_the_view_guidance():
    assert prompt.WORKSPACE_VIEW_LINE not in prompt.system_text()
    assert prompt.WORKSPACE_VIEW_LINE not in prompt.SYSTEM
    for kwargs in ({"skills": True}, {"helper": True}, {"tier": "high"}):
        assert prompt.WORKSPACE_VIEW_LINE not in prompt.system_text(**kwargs)
    assert "display=inline" not in prompt.system_text() and prompt.system_text() == prompt.system_text()


@pytest.mark.parametrize("via", [None, "web"])
def test_an_attended_web_owner_gets_the_guidance_once(monkeypatch, via):
    system = _system(_messages(monkeypatch, via=via))
    assert system.count(prompt.WORKSPACE_VIEW_LINE) == 1
    for phrase in ("display=inline", "display=panel", "实时视图", "在这里展示我的持仓", "把记忆放右边", "不要为了好看主动放视图", "链接"):
        assert phrase in prompt.WORKSPACE_VIEW_LINE
    assert len(prompt.WORKSPACE_VIEW_LINE) < 700
    assert system == _system(_messages(monkeypatch, via=via))      # the prefix stays byte-stable


@pytest.mark.parametrize("via", ["telegram", "wechat", "ruler", "other"])
def test_an_owner_on_a_bridge_or_test_run_gets_no_guidance(monkeypatch, via):
    assert prompt.WORKSPACE_VIEW_LINE not in _system(_messages(monkeypatch, via=via))
    assert "display=inline" not in _system(_messages(monkeypatch, via=via))


def test_an_unattended_owner_gets_no_guidance(monkeypatch):
    monkeypatch.setattr(prompt, "owner_credential_matches", lambda _value: True)
    ctx = SimpleNamespace(identity_credential="x", bot_block=None, profile_block=None, skill_block=None, unattended=True, via="web")
    system = _system(prompt.build_messages("你好", ctx, []))
    assert prompt.UNATTENDED_NOTE in system and prompt.WORKSPACE_VIEW_LINE not in system


@pytest.mark.parametrize("via", [None, "web", "telegram", "wechat", "ruler"])
def test_no_guidance_leaks_into_a_guest(monkeypatch, via):
    system = _system(_messages(monkeypatch, owner=False, via=via))
    assert prompt.GUEST_NOTE in system
    assert prompt.WORKSPACE_VIEW_LINE not in system
    for phrase in ("display=inline", "display=panel", "实时视图", "把记忆放右边"):
        assert phrase not in system
    assert system == "\n\n".join([prompt.system_text(False, False, "low"), prompt.GUEST_NOTE])      # the guest text is the old one, byte for byte
