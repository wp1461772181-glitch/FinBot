"""Compatibility probe: the tier test on direct Astra, foreign Anthropic endpoints, calculate checks, streaming evidence."""
import asyncio
import json
from types import SimpleNamespace

from app import model_compatibility as mc

SCHEMAS = [{"type": "function", "function": {"name": "calculate", "parameters": {"type": "object"}}}]


def _probe(provider="openai", model="gpt-6.3-astra", base_url=None):
    request = SimpleNamespace(provider=provider, model=model, base_url=base_url,
                              api_key=SimpleNamespace(get_secret_value=lambda: "k"))
    return mc._Probe(request, SCHEMAS)


def _record(monkeypatch, replies):
    calls = []

    async def fake(provider_name, model, key, messages, schemas, **kwargs):
        calls.append({"schemas": schemas, "effort": kwargs.get("reasoning_effort"), "base_url": kwargs.get("base_url")})
        reply = replies.pop(0)
        if kwargs.get("on_text") is not None:
            for piece in reply.get("_pieces", []):
                await kwargs["on_text"](piece)
        return {}, {k: v for k, v in reply.items() if k != "_pieces"}

    monkeypatch.setattr(mc.provider, "stream_decision", fake)
    return calls


def test_astra_tier_is_tested_with_the_full_schemas(monkeypatch):
    calls = _record(monkeypatch, [{"content": "好"}])
    probe = _probe()
    assert asyncio.run(mc._reasoning(probe, "high", "high")) is True
    assert calls[0]["schemas"] == SCHEMAS and calls[0]["effort"] == "high"


def test_astra_tier_accepts_a_tool_request_as_an_answer(monkeypatch):
    _record(monkeypatch, [{"content": "", "tool_calls": [{"id": "c", "function": {"name": "calculate", "arguments": "{}"}}]}])
    assert asyncio.run(mc._reasoning(_probe(), "high", "high")) is True


def test_other_providers_keep_the_plain_call(monkeypatch):
    calls = _record(monkeypatch, [{"content": "好"}])
    assert asyncio.run(mc._reasoning(_probe("deepseek", "deepseek-v4-pro"), "high", "high")) is True
    assert calls[0]["schemas"] == []


def test_custom_endpoint_astra_keeps_the_plain_call(monkeypatch):
    calls = _record(monkeypatch, [{"content": "好"}])
    asyncio.run(mc._reasoning(_probe(base_url="https://example.invalid/v1"), "high", "high"))
    assert calls[0]["schemas"] == []


def test_foreign_endpoint_is_refused_for_native_anthropic(monkeypatch):
    monkeypatch.setattr(mc.anthropic_native, "use_native", lambda name: name == "anthropic")
    calls = _record(monkeypatch, [{"content": "好"}])
    probe = _probe("anthropic", "claude-x", "https://proxy.example.invalid/v1")
    assert asyncio.run(mc._connection(probe)) is False
    assert calls == []
    assert probe.stages[0]["code"] == "custom_endpoint_not_supported"


def test_standard_anthropic_endpoint_is_allowed(monkeypatch):
    monkeypatch.setattr(mc.anthropic_native, "use_native", lambda name: name == "anthropic")
    assert not mc.foreign_native_endpoint("anthropic", None)
    assert not mc.foreign_native_endpoint("anthropic", "https://api.anthropic.com/")
    assert mc.foreign_native_endpoint("anthropic", "https://api.anthropic.com.evil.invalid")
    assert not mc.foreign_native_endpoint("openai", "https://example.invalid/v1")


# Arguments the real kernel accepts for ``calculate`` (progress fields included).
VALID = {"expression": "a+b", "say": "I will check", "item": 1,
         "inputs": [{"name": "a", "value": "17", "user_stated": True}, {"name": "b", "value": "25", "user_stated": True}]}


def _call(name="calculate", arguments=None, ident="c1"):
    return {"id": ident, "function": {"name": name, "arguments": json.dumps(VALID) if arguments is None else arguments}}


def _tool_stages(monkeypatch, calls):
    _record(monkeypatch, [{"content": "", "tool_calls": calls}])
    probe = _probe("deepseek", "m")
    asyncio.run(mc._tools(probe, None))
    return probe.stages


def test_calculate_arguments_pass_the_real_kernel_check():
    from app.kernel import progress
    say, item, rest = progress.take_progress(dict(VALID))
    assert (say, item) == ("I will check", 1) and "say" not in rest and "item" not in rest
    assert mc._kernel_accepts(dict(VALID)) is True
    assert mc._kernel_accepts({}) is False


def test_valid_calculate_request_passes_the_tool_stage(monkeypatch):
    assert _tool_stages(monkeypatch, [_call()])[0]["status"] == "ok"


def test_kernel_rejected_arguments_fail(monkeypatch):
    assert _tool_stages(monkeypatch, [_call(arguments="{}")])[0]["code"] == "tool_arguments_invalid"


def test_malformed_calls_fail(monkeypatch):
    assert _tool_stages(monkeypatch, [_call(ident="")])[0]["code"] == "tool_arguments_invalid"
    assert _tool_stages(monkeypatch, [_call(arguments="{oops")])[0]["code"] == "tool_arguments_invalid"
    assert _tool_stages(monkeypatch, [_call(), _call(ident="c2")])[0]["code"] == "tool_call_too_many"
    assert _tool_stages(monkeypatch, [_call("other")])[0]["code"] == "tool_call_wrong_tool"


def test_no_pieces_reported_is_no_text(monkeypatch):
    code_holder = {}

    async def run():
        probe = _probe("deepseek", "m")
        replies = [{"content": "", "tool_calls": [_call()]}]

        async def fake(provider_name, model, key, messages, schemas, **kwargs):
            if replies:
                return {}, replies.pop()
            tool = next(m for m in messages if m.get("role") == "tool")
            code_holder["code"] = tool["content"].split('"verification_code": "')[1].split('"')[0]
            return {}, {"content": f"结果 {code_holder['code']}"}      # text, but nothing through on_text

        monkeypatch.setattr(mc.provider, "stream_decision", fake)
        await mc._tools(probe, None)
        return probe.stages

    stages = asyncio.run(run())
    streaming = next(row for row in stages if row["id"] == "streaming")
    assert streaming["status"] == "failed" and streaming["code"] == "no_text"
