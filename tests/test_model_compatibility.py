"""兼容性测试 endpoint: POST /agent-chat/model-catalog/compatibility, with only the external model call replaced."""
import json

import pytest
from fastapi import HTTPException

from app import model_compatibility as mc
from tests.test_agent_bots import GUEST, H, KEY_A, _keys_absent, owner  # noqa: F401  (fixture)

URL = "/agent-chat/model-catalog/compatibility"
BODY = {"provider": "openai", "model": "gpt-6.3-astra", "api_key": KEY_A}
CALCULATE = {"expression": "a+b", "say": "I will check", "item": 1,
             "inputs": [{"name": "a", "value": "17", "user_stated": True}, {"name": "b", "value": "25", "user_stated": True}]}


def _request(*calls):
    return {"content": "", "tool_calls": [{"id": f"c{i}", "function": {"name": name, "arguments": json.dumps(args)}}
                                          for i, (name, args) in enumerate(calls, 1)]}


@pytest.fixture
def model(monkeypatch, owner):
    """Replace ``stream_decision``: ``script["request"]`` is the model's tool request (None: a plain answer), ``script["fail"]`` an error to raise."""
    monkeypatch.setattr(mc, "owner_credential_matches", lambda c: c == owner)
    script = {"request": _request(("calculate", CALCULATE)), "fail": None, "codes": [], "calls": []}

    async def fake(provider_name, model_name, key, messages, schemas, **kwargs):
        script["calls"].append(messages)
        if script["fail"]:
            raise script["fail"]
        if not schemas:
            return {}, {"content": "好"}
        tools = [m for m in messages if m.get("role") == "tool"]
        if not tools:
            return {}, script["request"] or {"content": "我不会调用工具"}
        code = json.loads(next(m["content"] for m in tools if "verification_code" in m["content"]))["verification_code"]
        script["codes"].append(code)
        for piece in ("结果是 42，", f"验证码 {code}"):
            await kwargs["on_text"](piece)
        return {}, {"content": f"结果是 42，验证码 {code}"}

    monkeypatch.setattr(mc.provider, "stream_decision", fake)
    return script


def _stages(response):
    return {row["id"]: row for row in response.json()["stages"]}


def test_round_trip_streams_and_leaks_nothing(owner, client, model):
    response = client.post(URL, headers=H, json=BODY)
    assert response.status_code == 200 and response.json()["ok"] is True
    stages = _stages(response)
    assert {k: v["status"] for k, v in stages.items()} == {"connection": "ok", "tool_call": "ok", "round_trip": "ok", "streaming": "ok"}
    assert stages["streaming"]["pieces"] == 2 and "image" not in stages      # the picture was not asked for
    _keys_absent(response.text)
    assert model["codes"][0] not in response.text and "验证码" not in response.text


def test_model_without_a_tool_call_is_incompatible(owner, client, model):
    model["request"] = None
    response = client.post(URL, headers=H, json=BODY)
    stages = _stages(response)
    assert response.json()["ok"] is False and stages["tool_call"]["code"] == "tool_call_not_made"
    assert stages["round_trip"]["status"] == stages["streaming"]["status"] == "skipped"
    _keys_absent(response.text)


def test_bad_key_is_reported_by_code_only(owner, client, model):
    model["fail"] = HTTPException(401, "provider_invalid_key")
    response = client.post(URL, headers=H, json=BODY)
    stages = _stages(response)
    assert response.json()["ok"] is False and stages["connection"]["code"] == "provider_invalid_key"
    assert stages["tool_call"]["status"] == "skipped" and len(model["calls"]) == 1
    _keys_absent(response.text)


def test_only_the_owner_may_run_it(owner, client, model):
    assert client.post(URL, headers={"X-Chat-Session": GUEST}, json=BODY).status_code == 403
    assert model["calls"] == []


def test_a_wrong_tool_is_never_run_and_gets_a_made_up_result(owner, client, model, monkeypatch):
    ran = []
    from app.kernel import toolrun
    monkeypatch.setattr(toolrun, "_valid_arguments", lambda name, arguments, _real=toolrun._valid_arguments: ran.append(name) or _real(name, arguments))
    model["request"] = _request(("calculate", CALCULATE), ("write_file", {"path": "x"}))
    response = client.post(URL, headers=H, json=BODY)
    assert response.json()["ok"] is True
    answered = {m["tool_call_id"]: json.loads(m["content"]) for m in model["calls"][-1] if m.get("role") == "tool"}
    assert answered["c2"]["error"] == "not_run" and "verification_code" in answered["c1"]
    assert set(ran) == {"calculate"}      # only the argument check of calculate; no tool code was reached

    model["request"] = _request(("write_file", {"path": "x"}))
    stages = _stages(client.post(URL, headers=H, json=BODY))
    assert stages["tool_call"]["code"] == "tool_call_wrong_tool" and stages["round_trip"]["status"] == "skipped"
