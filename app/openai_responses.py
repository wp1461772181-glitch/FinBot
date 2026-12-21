"""OpenAI Responses adapter for Astra tool turns. Keep the kernel's Chat-shaped messages."""

from __future__ import annotations

import httpx
from fastapi import HTTPException

from . import agent_chat_provider as chat, model_usage
from .agent_chat_provider import ResponseCheckFailed
from .agent_progress import mark_progress, progress_watchdog


def _user_parts(content: str | list) -> str | list:
    if isinstance(content, str):
        return content
    parts = []
    for p in content or []:
        t = p.get("type") if isinstance(p, dict) else None
        if t == "text":
            parts.append({"type": "input_text", "text": p.get("text", "")})
        elif t == "image_url":
            img = p.get("image_url")
            url, detail = (img, "auto") if isinstance(img, str) else (img.get("url"), img.get("detail") or "auto")
            parts.append({"type": "input_image", "image_url": url, "detail": detail})
    return parts


def input_items(messages: list[dict]) -> list[dict]:
    items: list[dict] = []
    for m in messages:
        role = m.get("role")
        if role == "tool":
            items.append({"type": "function_call_output", "call_id": m["tool_call_id"], "output": m["content"]})
        elif role == "assistant" and m.get("_openai_output"):
            items.extend(m["_openai_output"])
        elif role == "assistant":
            if text := m.get("content"):
                items.append({"role": "assistant", "content": text})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                items.append({"type": "function_call", "call_id": tc["id"],
                              "name": fn["name"], "arguments": fn.get("arguments") or "{}"})
        elif role == "user":
            items.append({"role": "user", "content": _user_parts(m.get("content"))})
        else:
            items.append({"role": role, "content": m.get("content") or ""})
    return items


def decode(response: dict) -> tuple[dict, dict]:
    output = response.get("output")
    if not isinstance(output, list):
        raise ResponseCheckFailed("provider_incompatible_response", "responses_output")
    texts, calls, seen = [], [], set()
    for item in output:
        if not isinstance(item, dict):
            raise ResponseCheckFailed("provider_incompatible_response", "responses_item")
        if item.get("type") == "message":
            for part in item.get("content") or []:
                if not isinstance(part, dict):
                    raise ResponseCheckFailed("provider_incompatible_response", "responses_content")
                text = part.get("refusal") if part.get("type") == "refusal" else part.get("text")
                if isinstance(text, str):
                    texts.append(text)
        elif item.get("type") == "function_call":
            cid, name, args = item.get("call_id"), item.get("name"), item.get("arguments")
            if (not all(isinstance(s, str) and s for s in (cid, name, args)) or cid in seen
                    or item.get("status") not in (None, "completed")):
                raise ResponseCheckFailed("provider_incompatible_response", "responses_call")
            if len(calls) >= chat.TOOL_CALL_STREAM_GUARD:
                raise ResponseCheckFailed("tool_call_batch_too_large", "responses_calls")
            seen.add(cid)
            calls.append({"id": cid, "type": "function", "function": {"name": name, "arguments": args}})
    message = {"role": "assistant", "content": "".join(texts)}
    if calls:
        # Replay in order, including encrypted reasoning and message phase, only inside this turn.
        message["tool_calls"] = calls
        message["_openai_output"] = output
    u = response.get("usage") or {}
    usage = {"prompt_tokens": u.get("input_tokens", 0), "completion_tokens": u.get("output_tokens", 0),
             "total_tokens": u.get("total_tokens", 0),
             "cache_read_input_tokens": (u.get("input_tokens_details") or {}).get("cached_tokens", 0)}
    choice = {"message": message, "finish_reason": "tool_calls" if calls else "stop"}
    return {"choices": [choice], "usage": usage}, message


async def _read(response, on_text):
    streamed = False
    async for event in chat._events(response, responses=True):
        kind = event.get("type")
        if kind in ("response.failed", "error"):
            raise HTTPException(502, "provider_error")
        if kind == "response.incomplete":
            raise HTTPException(502, "provider_incomplete_response")
        if kind in ("response.output_text.delta", "response.refusal.delta", "response.function_call_arguments.delta"):
            delta = event.get("delta")
            if isinstance(delta, str) and delta:
                mark_progress()
                if on_text and kind != "response.function_call_arguments.delta":
                    streamed = True
                    await on_text(delta)
        if kind == "response.completed":
            result = event.get("response")
            if not isinstance(result, dict) or result.get("status") != "completed":
                raise HTTPException(502, "provider_incomplete_response")
            data, message = decode(result)
            if on_text and message["content"] and not streamed:
                await on_text(message["content"])
            mark_progress()
            return data, message
    raise HTTPException(502, "provider_incomplete_stream")


async def request(model, api_key, messages, schemas, base_url, effort, catalog_name, on_text=None):
    body = {
        "model": model, "stream": True, "store": False, "include": ["reasoning.encrypted_content"],
        "max_output_tokens": chat.MAX_OUTPUT_TOKENS, "input": input_items(messages),
        # Optional parameters and open dictionaries (act, more_tools) must stay optional.
        "tools": [{"type": "function", **tool["function"], "strict": False} for tool in schemas],
        "tool_choice": "auto",
    }
    level = chat.sent_effort(effort)
    if level:
        body["reasoning"] = {"effort": {"none": "low", "minimal": "low", "max": "xhigh"}.get(level, level)}
    headers = {"Authorization": f"Bearer {api_key}"}
    with model_usage.measure("openai", model, catalog_name=catalog_name, streamed=True) as call:
        try:
            async with progress_watchdog(chat.PROVIDER_REQUEST_SECONDS), chat._decision_client(base_url) as client:
                async with client.stream("POST", "https://api.openai.com/v1/responses", headers=headers, json=body) as r:
                    if 300 <= r.status_code < 400:
                        raise HTTPException(502, "provider_redirect_rejected")
                    if r.status_code >= 400:
                        raise await chat._provider_error(r, "tool_decision")
                    data, message = await _read(r, on_text)
                    call.usage = data["usage"]
                    return data, message
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise HTTPException(504, "provider_timeout") from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, "provider_network_error") from exc
