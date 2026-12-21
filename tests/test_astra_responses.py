"""Astra rejects Chat Completions with tools even when reasoning_effort is omitted."""
import asyncio
import json

import httpx
import pytest
from fastapi import HTTPException

from app import agent_chat_provider as provider
from app import model_usage

MODEL = "gpt-6.3-astra"
TOOLS = [{"type": "function", "function": {"name": "lookup", "description": "Read", "parameters": {
    "type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]}}}]
CALL = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "lookup", "arguments": '{"symbol":"AAPL"}', "status": "completed"}
THOUGHT = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "opaque"}
ANSWER = {"type": "message", "role": "assistant", "phase": "final_answer", "content": [{"type": "output_text", "text": "42"}]}


def sse(*events):
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content="".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events))


def completed(*items):
    return {"type": "response.completed", "response": {"status": "completed", "output": items,
            "usage": {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 20}, "output_tokens": 7, "total_tokens": 107}}}


def wire(monkeypatch, reply):
    original = httpx.AsyncClient
    monkeypatch.setattr(provider.httpx, "AsyncClient", lambda **kw: original(**{**kw, "transport": httpx.MockTransport(reply)}))


def test_astra_tool_and_followup(monkeypatch):
    requests = []
    pieces = []

    def reply(request):
        assert str(request.url) == "https://api.openai.com/v1/responses"
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return sse(completed(THOUGHT, CALL))
        return sse({"type": "response.output_text.delta", "delta": "4"},
                   {"type": "response.output_text.delta", "delta": "2"}, completed(ANSWER))

    wire(monkeypatch, reply)

    async def on_text(text):
        pieces.append(text)

    async def run():
        messages = [{"role": "system", "content": "Research", "cache_point": True}, {"role": "user", "content": "lookup"}]
        data, message = await provider.stream_decision("openai", MODEL, "synthetic", messages, TOOLS,
                                                       on_text=on_text, reasoning_effort="medium")
        assert message["tool_calls"] == [{"id": "call_1", "type": "function", "function": {"name": "lookup", "arguments": CALL["arguments"]}}]
        assert data["usage"]["total_tokens"] == 107
        assert data["usage"]["cache_read_input_tokens"] == 20
        assert model_usage.parse_usage(data["usage"])["input_tokens"] == 80
        messages.extend([message, {"role": "tool", "tool_call_id": "call_1", "content": "42"}])
        _, final = await provider.stream_decision("openai", MODEL, "synthetic", messages, TOOLS,
                                                  on_text=on_text, reasoning_effort="max")
        assert final["content"] == "42"

    asyncio.run(run())
    first, second = requests
    assert first["store"] is False and "reasoning.encrypted_content" in first["include"]
    assert first["stream"] and first["max_output_tokens"] > 0
    assert first["reasoning"]["effort"] == "medium" and second["reasoning"]["effort"] == "xhigh"
    assert first["tools"] == [{"type": "function", **TOOLS[0]["function"], "strict": False}]
    assert first["input"][0] == {"role": "system", "content": "Research"}
    assert second["input"][2:] == [THOUGHT, CALL, {"type": "function_call_output", "call_id": "call_1", "output": "42"}]
    assert pieces == ["4", "2"]


@pytest.mark.parametrize("event,code", [
    ({"type": "response.output_text.delta", "delta": "cut"}, "provider_incomplete_stream"),
    ({"type": "response.incomplete", "response": {"output": [CALL]}}, "provider_incomplete_response"),
    ({"type": "response.failed", "response": {"error": {"message": "private"}}}, "provider_error"),
    (completed({**CALL, "call_id": ""}), "provider_incompatible_response"),
])
def test_no_partial_tool_execution(monkeypatch, event, code):
    wire(monkeypatch, lambda req: sse(event))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(provider.decision_request("openai", MODEL, "synthetic", [], TOOLS))
    assert exc.value.detail == code


def test_other_models_and_proxies_keep_chat_protocol(monkeypatch):
    seen = []

    def reply(request):
        seen.append((str(request.url), json.loads(request.content)))
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}]})

    wire(monkeypatch, reply)
    monkeypatch.setattr(provider, "model_transport", lambda url: httpx.MockTransport(reply))
    for service, model, base, tools in (("openai", "gpt-4o-mini", None, TOOLS), ("openai", MODEL, None, []),
                                        ("custom", MODEL, "https://example.org/v1", TOOLS),
                                        ("openai", MODEL, "https://proxy.example.org/v1", TOOLS)):
        asyncio.run(provider.decision_request(service, model, "synthetic", [], tools, base_url=base))
        url, body = seen[-1]
        assert url == (base or "https://api.openai.com/v1") + "/chat/completions"
        assert body.get("tools", []) == tools and "input" not in body


def test_astra_can_continue_with_images_and_calls_from_another_model(monkeypatch):
    seen = []

    def reply(request):
        seen.extend(json.loads(request.content)["input"])
        return sse(completed(ANSWER))

    wire(monkeypatch, reply)
    image = "data:image/png;base64,AAAA"
    messages = [{"role": "user", "content": [{"type": "text", "text": "read"}, {"type": "image_url", "image_url": {"url": image}}]},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "xyz", "type": "function", "function": {
                    "name": "lookup", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "xyz", "content": "42"}]
    _, answer = asyncio.run(provider.decision_request("openai", MODEL, "synthetic", messages, TOOLS))
    assert answer["content"] == "42"
    assert seen[0]["content"][0] == {"type": "input_text", "text": "read"}
    assert seen[0]["content"][1]["type"] == "input_image" and seen[0]["content"][1]["image_url"] == image
    assert seen[1] == {"type": "function_call", "call_id": "xyz", "name": "lookup", "arguments": "{}"}
    assert seen[2] == {"type": "function_call_output", "call_id": "xyz", "output": "42"}


def test_only_direct_astra_advertises_responses_efforts():
    from app.agent_model_catalog import _reasoning_fields
    direct = {"provider": "openai", "model": MODEL}
    assert _reasoning_fields(direct) == {"reasoning_supported": True, "supported_efforts": ["low", "medium", "high", "xhigh"]}
    assert _reasoning_fields({**direct, "model": "gpt-4o-mini"}) == {"reasoning_supported": False}
    assert _reasoning_fields({**direct, "base_url": "https://example.org/v1"}) == {"reasoning_supported": False}


def test_astra_http_errors_keep_status_but_not_response_text(monkeypatch):
    wire(monkeypatch, lambda req: httpx.Response(400, json={"error": {"message": "private"}}))
    with pytest.raises(provider.ProviderFailure) as exc:
        asyncio.run(provider.decision_request("openai", MODEL, "synthetic", [], TOOLS))
    assert exc.value.provider_status == 400 and not exc.value.retryable
    assert "private" not in str(exc.value)
