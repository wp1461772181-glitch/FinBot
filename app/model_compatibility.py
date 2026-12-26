"""兼容性测试 of the model dialog: does this provider, endpoint and model work with the kernel's tool loop?

The owner presses it (``POST /agent-chat/model-catalog/compatibility``); nothing here runs on opening a page.  It makes a
handful of real model calls through the kernel's own transport (``agent_chat_provider.stream_decision``) with the tool
schemas an owner's web turn is offered, and reports one status per stage:

* ``connection``  a plain short call (no tools) answers with text;
* ``reasoning``   (only when a tier was chosen) that tier, mapped the way production sends it, is accepted;
* ``tool_call``   offered the tools and asked for ``calculate``, the model calls it with JSON arguments;
* ``round_trip``  given a simulated result holding a short random code, the model answers with that code and asks for no
                  further tool; its own reasoning goes back with the result, as the kernel does between steps;
* ``streaming``   the answer text of that last call arrived piece by piece (``ok``) or in one piece (``buffered``);
* ``image``       (only when chosen) a tiny generated picture is recognised.

No tool is ever run: the model's tool request is answered with a made-up result, so no tool code, no data and no
write is reached (the owner's schemas are only *offered*).  Nothing the model wrote, its reasoning, the prompts and the
key never leave this module; the reply carries stage ids, statuses, short codes and counts.  Nothing is saved.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import secrets
import struct
import time
import zlib
from types import SimpleNamespace

from . import agent_chat_provider as provider
from . import agent_model_catalog as catalog
from . import anthropic_native
from . import model_usage
from .agent_chat_identity import owner_credential_matches

logger = logging.getLogger(__name__)

STAGE_SECONDS = 90.0         # one model call
TOTAL_SECONDS = 240.0        # the whole test; a stage that would start after this is skipped
MAX_RUNS = 2                 # tests at once on this server
SLOT_WAIT_SECONDS = 2.0
MAX_TOOL_CALLS = 8           # a model asking for more at once in this test is not following the request
_SLOTS = asyncio.Semaphore(MAX_RUNS)

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"      # no 0/O, 1/I/L
SYSTEM = "这是一次模型兼容性自检，不是真实任务。只做用户要求的事，不要调用用户没有要求的工具。"
PLAIN_QUESTION = "兼容性自检：请只回复“好”。"
TOOL_QUESTION = ("兼容性自检：请调用 calculate 工具计算 17+25（两个数字都是我写的，user_stated 为 true），只调用这一个工具，不要调用别的。"
                 "拿到工具结果后，用一句话回复，并原样写出结果里的 verification_code。")
IMAGE_QUESTION = "这张图片是什么颜色？只用一个词回答（中文或英文都可以）。"
OTHER_TOOL_RESULT = {"error": "not_run", "note": "兼容性自检里只模拟 calculate，这个工具没有运行。"}

# The stage codes are matched against this before they leave: a provider's own code (``provider_invalid_key``) passes,
# anything else is the generic one.
_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
_REJECTED = frozenset({"provider_model_unavailable_or_invalid_request"})


class _OutOfTime(Exception):
    """The test's time budget ended before this call could start."""


class _Failed(Exception):
    """A stage did not pass; ``code`` is safe to show."""
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# --- the owner's tools --------------------------------------------------------------------------------------

def owner_tool_schemas(credential: str) -> list[dict]:
    """The tool schemas of an owner's web turn, exactly as the kernel builds them (``loop._tool_schemas``).

    Only for a credential the caller has verified as the owner's: the check is made again here, and the identity is the real
    one, taken from the request.  The schemas are offered to the model and nothing more."""
    if not owner_credential_matches(credential):
        raise PermissionError("owner_only")
    from .kernel import loop
    context = SimpleNamespace(identity_credential=credential, via="web", unattended=False, tool_scope=None, inbox=object(), skill_block=None)
    return loop._tool_schemas(context)


# --- helpers ------------------------------------------------------------------------------------------------

def _code_of(failure: BaseException, default: str = "provider_error") -> str:
    if isinstance(failure, (TimeoutError, asyncio.TimeoutError)):
        return "stage_timeout"
    if isinstance(failure, _OutOfTime):
        return "time_budget_exhausted"
    if isinstance(failure, _Failed):
        return failure.code
    detail = getattr(failure, "detail", None)
    return detail if isinstance(detail, str) and _SAFE_CODE.fullmatch(detail) else default


def png(rgb: tuple[int, int, int], size: int = 64) -> bytes:
    """A solid-colour PNG, generated here: no file is read."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    rows = (b"\x00" + bytes(rgb) * size) * size
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b"")


COLORS = {"red": ((220, 30, 30), ("red", "红")), "green": ((30, 160, 60), ("green", "绿")),
          "blue": ((30, 60, 220), ("blue", "蓝")), "yellow": ((240, 210, 20), ("yellow", "黄"))}


def _names_only(text: str, color: str) -> bool:
    """The answer names the picture's colour and no other."""
    lowered = (text or "").lower()
    named = {name for name, (_, words) in COLORS.items() if any(word in lowered for word in words)}
    return named == {color}


def _echoes(text: str, code: str) -> bool:
    return code.lower() in re.sub(r"[\s\-_`*“”\"'「」]", "", text or "").lower()


class _Text:
    """Counts the answer pieces a call reports through ``on_text`` (a buffered provider reports the whole text once)."""
    LIMIT = 20_000

    def __init__(self):
        self.pieces = 0
        self.text = ""

    async def __call__(self, piece) -> None:
        if isinstance(piece, str) and piece:
            self.pieces += 1
            if len(self.text) < self.LIMIT:
                self.text += piece[:self.LIMIT]


def foreign_native_endpoint(provider_name: str, base_url: str | None) -> bool:
    """True when the call would go to Anthropic's native API (which ignores ``base_url``) although a different endpoint was
    named: the key and the prompts would then reach Anthropic instead of the endpoint the owner typed.  Only the standard
    Anthropic endpoint, or none, is sent there."""
    if not anthropic_native.use_native(provider_name) or not isinstance(base_url, str) or not base_url.strip():
        return False
    root = anthropic_native.NATIVE_BASE_URL.rstrip("/")
    return base_url.strip().rstrip("/") not in {root, root + "/v1", root + "/v1/chat/completions"}


def _kernel_accepts(arguments: dict) -> bool:
    """The arguments of a ``calculate`` request pass the kernel's own check (progress fields removed first, as the loop does)."""
    from .kernel import progress, toolrun
    cleaned = dict(arguments)
    _say, _item, rest = progress.take_progress(cleaned)
    return not isinstance(toolrun._valid_arguments("calculate", rest), Exception)


def protocol_streams(provider_name: str, model: str, base_url: str | None) -> bool:
    """Whether the kernel's call to this model reports answer text as it is written (the same test the loop makes)."""
    return anthropic_native.use_native(provider_name) or provider.uses_responses(provider_name, model, base_url)


def _describe(options: dict) -> str:
    if options.get("reasoning_effort"):
        return str(options["reasoning_effort"])
    if isinstance(options.get("reasoning"), dict) and options["reasoning"].get("effort"):
        return str(options["reasoning"]["effort"])
    if "thinking_budget" in options:
        return f"budget {options['thinking_budget']}"
    if options.get("enable_thinking") is False or (isinstance(options.get("thinking"), dict) and options["thinking"].get("type") == "disabled"):
        return "off"
    return "on"


def tier_sent(provider_name: str, model: str, base_url: str | None, effort: str) -> str | None:
    """What production sends for ``effort`` to this model (the value, as the provider names it), or None when it sends nothing
    or the catalog says the model takes no effort.  The mapping is the providers' own (``reasoning_options``,
    ``anthropic_native.request_effort``, the Responses route in ``openai_responses.request``)."""
    fields = catalog._reasoning_fields({"provider": provider_name, "model": model, "base_url": base_url})
    if fields.get("reasoning_supported") is False:
        return None
    if provider.uses_responses(provider_name, model, base_url):
        level = provider.sent_effort(effort)      # as openai_responses.request maps it
        return None if level is None else {"none": "low", "minimal": "low", "max": "xhigh"}.get(level, level)
    if anthropic_native.use_native(provider_name):
        return anthropic_native.request_effort(effort)
    if provider_name == "openrouter":
        declared = fields.get("supported_efforts")
        if isinstance(declared, list) and effort not in declared:
            return None
    options = provider.reasoning_options(provider_name, effort, model)
    return _describe(options) if options else None


# --- the test -----------------------------------------------------------------------------------------------

class _Probe:
    def __init__(self, request, schemas: list[dict]):
        self.provider = request.provider
        self.model = request.model
        self.key = request.api_key.get_secret_value()
        self.base_url = request.base_url
        self.schemas = schemas
        self.deadline = time.monotonic() + TOTAL_SECONDS
        self.stages: list[dict] = []

    async def call(self, messages: list[dict], schemas: list[dict], effort: str | None, recorder: _Text | None = None):
        remaining = self.deadline - time.monotonic()
        if remaining < 2:
            raise _OutOfTime()
        if foreign_native_endpoint(self.provider, self.base_url):
            raise _Failed("custom_endpoint_not_supported")      # refused before any request: neither key nor prompt is sent
        async with asyncio.timeout(min(STAGE_SECONDS, remaining)):
            # The kernel's own call (``loop._call_model``): keep_thinking, the owner's tool schemas, the model's routing as configured.
            # Not cached: this is a one-off, and a cache write costs more than it saves.
            _, message = await provider.stream_decision(
                self.provider, self.model, self.key, messages, schemas, base_url=self.base_url, reasoning_effort=effort,
                on_text=recorder, keep_thinking=True, cache=False)
        if not isinstance(message, dict):
            raise _Failed("provider_incompatible_response")
        return message

    def add(self, stage: str, status: str, began: float | None = None, code: str | None = None, **extra) -> dict:
        row = {"id": stage, "status": status, "code": code,
               "ms": None if began is None else round((time.monotonic() - began) * 1000), **extra}
        self.stages.append(row)
        if status == "failed":
            logger.info("model compatibility: stage=%s code=%s", stage, code)      # never the text, the prompt or the key
        return row

    def skip(self, *stages: str) -> None:
        for stage in stages:
            self.add(stage, "skipped")

    async def stage(self, name: str, work, rejected_as: str | None = None, **extra):
        """Run ``work``; record ``ok`` or a failure with a safe code.  Returns its result, or None when it failed."""
        began = time.monotonic()
        try:
            result = await work()
        except asyncio.CancelledError:
            raise
        except Exception as failure:
            code = _code_of(failure)
            if rejected_as and code in _REJECTED:
                code = rejected_as
            elif not isinstance(failure, (_Failed, _OutOfTime, TimeoutError)) and not getattr(failure, "detail", None):
                logger.warning("model compatibility: stage %s raised %s", name, type(failure).__name__)
            self.add(name, "failed", began, code, **extra)
            return None
        self.add(name, "ok", began, **extra)
        return result if result is not None else True


async def _connection(probe: _Probe) -> bool:
    async def work():
        message = await probe.call([{"role": "system", "content": SYSTEM}, {"role": "user", "content": PLAIN_QUESTION}], [], None)
        if not str(message.get("content") or "").strip():
            raise _Failed("provider_empty_or_invalid_answer")
    return await probe.stage("connection", work) is not None


async def _reasoning(probe: _Probe, effort: str, sent: str | None) -> bool:
    """The chosen tier, as production would send it, in a plain question.  True when the tool stages may run at it.

    Direct Astra takes the effort only on its Responses route, which ``stream_decision`` uses only when tools are offered; so
    there the question goes with the full tool schemas, and a tool request instead of text is an accepted tier too."""
    if sent is None:
        probe.add("reasoning", "unsupported", tier=None, sent=None)
        return False
    with_tools = provider.uses_responses(probe.provider, probe.model, probe.base_url) and bool(probe.schemas)

    async def work():
        message = await probe.call([{"role": "system", "content": SYSTEM}, {"role": "user", "content": PLAIN_QUESTION}],
                                   probe.schemas if with_tools else [], effort)
        if with_tools and isinstance(message.get("tool_calls"), list) and message["tool_calls"]:
            return
        if not str(message.get("content") or "").strip():
            raise _Failed("provider_empty_or_invalid_answer")
    return await probe.stage("reasoning", work, rejected_as="reasoning_tier_not_accepted", tier=effort, sent=sent) is not None


async def _tools(probe: _Probe, effort: str | None) -> None:
    """tool_call, round_trip and streaming: one model request for ``calculate``, a made-up answer, one final answer."""
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
    base = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": TOOL_QUESTION}]

    async def ask():
        message = await probe.call(base, probe.schemas, effort)
        calls = message.get("tool_calls")
        if not isinstance(calls, list) or not calls:
            raise _Failed("tool_call_not_made")
        if len(calls) > MAX_TOOL_CALLS:
            raise _Failed("tool_call_too_many")
        calculate, answered = 0, []
        for call in calls:
            function = call.get("function") if isinstance(call, dict) else None
            if not isinstance(function, dict) or not isinstance(call.get("id"), str) or not call["id"]:
                raise _Failed("tool_arguments_invalid")
            if function.get("name") == "calculate":
                arguments = function.get("arguments")
                try:
                    parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
                except ValueError:
                    parsed = None
                if not isinstance(parsed, dict) or not _kernel_accepts(parsed):
                    raise _Failed("tool_arguments_invalid")
                calculate += 1
                if calculate > 1:
                    raise _Failed("tool_call_too_many")
                answered.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(
                    {"result": "42.00", "verification_code": code, "note": "兼容性自检的模拟结果，没有真实计算。"}, ensure_ascii=False)})
            else:
                answered.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(OTHER_TOOL_RESULT, ensure_ascii=False)})
        if not calculate:
            raise _Failed("tool_call_wrong_tool")
        return message, answered

    asked = await probe.stage("tool_call", ask, rejected_as="tools_not_accepted")
    if asked is None:
        probe.skip("round_trip", "streaming")
        return
    message, answered = asked
    heard = _Text()
    final: dict = {}

    async def answer():
        # The model's own step goes back whole, reasoning and provider state included, as the loop appends it; it is never shown.
        reply = await probe.call([*base, dict(message), *answered], probe.schemas, effort, heard)
        final.update(reply)
        if reply.get("tool_calls"):
            raise _Failed("further_tool_request")
        text = str(reply.get("content") or "")
        if not text.strip():
            raise _Failed("answer_empty")
        if not _echoes(text, code):
            raise _Failed("code_not_echoed")

    await probe.stage("round_trip", answer, rejected_as="tool_result_not_accepted")
    if not final:
        probe.skip("streaming")
        return
    text = str(final.get("content") or heard.text)
    if not text.strip():
        probe.add("streaming", "failed", code="no_text", pieces=heard.pieces)
    elif heard.pieces == 0:
        # The callback never received a piece: nothing was reported as text, whatever the final message holds.
        probe.add("streaming", "failed", code="no_text", pieces=0)
    elif heard.pieces >= 2 and protocol_streams(probe.provider, probe.model, probe.base_url):
        probe.add("streaming", "ok", pieces=heard.pieces)
    else:
        # The text arrived, in one piece (or by a protocol the kernel reads whole): not shown as written, and not called a success.
        probe.add("streaming", "buffered", code="text_received_not_incremental", pieces=heard.pieces)


async def _image(probe: _Probe) -> None:
    seen = await asyncio.to_thread(catalog.sees_images, probe.provider, probe.model)
    if seen is False:
        probe.add("image", "unsupported", code="no_image_input")
        return
    color = secrets.choice(sorted(COLORS))
    url = "data:image/png;base64," + base64.b64encode(png(COLORS[color][0])).decode("ascii")

    async def work():
        message = await probe.call([{"role": "system", "content": SYSTEM}, {"role": "user", "content": [
            {"type": "text", "text": IMAGE_QUESTION}, {"type": "image_url", "image_url": {"url": url}}]}], [], None)
        if not _names_only(str(message.get("content") or ""), color):
            raise _Failed("image_not_recognised")
    await probe.stage("image", work, rejected_as="image_not_accepted")


async def run(request, schemas: list[dict], *, owner: str | None = None, effort: str | None = None, image: bool = False) -> dict:
    """The test of one model.  ``request`` is a validated ``ChatRequest``; ``schemas`` the owner's tool schemas.

    Raises HTTPException 503 ``compatibility_capacity_reached`` when two tests are already running."""
    from fastapi import HTTPException
    try:
        await asyncio.wait_for(_SLOTS.acquire(), timeout=SLOT_WAIT_SECONDS)
    except TimeoutError:
        raise HTTPException(503, "compatibility_capacity_reached") from None
    try:
        probe = _Probe(request, schemas)
        sent = None
        if effort is not None:
            sent = await asyncio.to_thread(tier_sent, request.provider, request.model, request.base_url, effort)
        with model_usage.purpose("other", **({"owner_hash": owner} if owner else {})):
            tail = ["reasoning"] if effort is not None else []
            if not await _connection(probe):
                probe.skip(*tail, "tool_call", "round_trip", "streaming", *(["image"] if image else []))
            else:
                tier_ok = await _reasoning(probe, effort, sent) if effort is not None else False
                await _tools(probe, effort if tier_ok else None)
                if image:
                    await _image(probe)
        required = {row["id"]: row["status"] for row in probe.stages}
        return {"ok": all(required.get(stage) == "ok" for stage in ("connection", "tool_call", "round_trip")),
                "model": request.model, "stages": probe.stages}
    finally:
        _SLOTS.release()
