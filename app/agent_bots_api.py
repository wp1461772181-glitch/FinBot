"""Owner-only API for bots and the server's model catalog (personal agent plan, second edition).

No response carries a model key or any part of one: entries say only configured / missing.  A rejected
request is answered with a short code and never echoes what was sent (see main.safe_agent_chat_validation)."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field, SecretStr

from . import agent_bots as bots
from . import agent_model_catalog as catalog
from . import agent_model_roles as roles
from .agent_chat_store import owner_hash
from .agent_chat_stream import _owner_only

router = APIRouter(prefix="/agent-chat", tags=["agent-bots"])


class FocusCompany(BaseModel):
    symbol: str = Field(min_length=1, max_length=10)
    name: str | None = Field(default=None, max_length=120)


class Focus(BaseModel):
    companies: list[FocusCompany] = Field(default_factory=list, max_length=bots.MAX_COMPANIES)
    theme: str | None = Field(default=None, max_length=200)


class BotBody(BaseModel):
    name: str | None = Field(default=None, max_length=40)
    title: str | None = Field(default=None, max_length=60)
    description: str | None = Field(default=None, max_length=bots.DESCRIPTION_MAX)
    focus: Focus | None = None
    # null: every tool; a list: only these (the always-on basics stay).
    tool_scope: list[str] | None = Field(default=None, max_length=80)
    # null: the catalog's default model.
    model: str | None = Field(default=None, max_length=40)
    # null: the environment default; else one of the provider's reasoning tiers (validated in agent_bots).
    reasoning_effort: str | None = Field(default=None, max_length=16)
    # null: the existing turn; "v2": the kernel (validated in agent_bots).
    engine: str | None = Field(default=None, max_length=16)
    avatar: str | None = Field(default=None, max_length=16)
    # Bloub look {shape, color} (an old `expression` key is accepted and ignored); null clears it. Validated against the catalog in agent_bots._look.
    look: dict | None = None
    group: str | None = Field(default=None, max_length=40)
    pinned: bool | None = None
    hidden: bool | None = None
    template: str | None = Field(default=None, max_length=20)
    daily_notify_cap: int | None = None
    # Usual skills (agent_skills ids); null clears them.
    skills: list[str] | None = Field(default=None, max_length=20)


class ModelEntryBody(BaseModel):
    name: str | None = Field(default=None, max_length=40)
    display_name: str | None = Field(default=None, max_length=80)
    provider: str | None = Field(default=None, max_length=32)
    model: str | None = Field(default=None, max_length=160)
    base_url: str | None = Field(default=None, max_length=2048)
    api_key: SecretStr | None = None
    key_env: str | None = Field(default=None, max_length=64)
    is_default: bool | None = None
    context_window: int | None = Field(default=None, ge=4_000, le=10_000_000)
    # USD per million tokens.  Sent as null, a price is cleared; left out, it stays (the entry's own check refuses a bad value).
    price_input: float | None = None
    price_output: float | None = None
    price_cache_read: float | None = None
    price_cache_write: float | None = None


class ModelProbeBody(BaseModel):
    """测试 / 服务商可用模型 on the settings page.  ``name`` borrows an existing entry's stored key."""
    name: str | None = Field(default=None, max_length=40)
    provider: str = Field(min_length=1, max_length=32)
    model: str | None = Field(default=None, max_length=160)
    base_url: str | None = Field(default=None, max_length=2048)
    api_key: SecretStr | None = None
    key_env: str | None = Field(default=None, max_length=64)


class DefaultModelBody(BaseModel):
    name: str = Field(min_length=1, max_length=40)


def _fields(body: BotBody) -> dict:
    fields = body.model_dump(exclude_unset=True)
    if "focus" in fields and fields["focus"] is not None:
        fields["focus"] = body.focus.model_dump()
    _usable_model(fields.get("model"))
    return fields


def _usable_model(name: str | None) -> None:
    """A bot's model must be a catalog entry whose key is configured (null: the catalog default).  Checked here,
    where the owner's request comes in (agent_bots.usable_model, which the ``create_bot`` card shares)."""
    try:
        bots.usable_model(name)
    except bots.BotError as exc:
        raise HTTPException(422, str(exc))


# --- bots -----------------------------------------------------------------------------------------------

@router.get("/bots")
async def list_bots_endpoint(x_chat_session: str | None = Header(default=None)):
    credential = _owner_only(x_chat_session)
    items = await asyncio.to_thread(bots.list_bots, owner_hash(credential))
    return {"bots": items, "default_bot_id": next((b["id"] for b in items if b["is_default"]), None)}


@router.post("/bots/{bot_id}/read")
async def mark_bot_read_endpoint(bot_id: str, x_chat_session: str | None = Header(default=None)):
    """The owner opened this bot's line: its posted briefs are no longer unread."""
    from .agent_tasks import mark_bot_read
    credential = _owner_only(x_chat_session)
    if await asyncio.to_thread(bots.get_bot, owner_hash(credential), bot_id) is None:
        raise HTTPException(404, "bot_not_found")
    return {"read": await asyncio.to_thread(mark_bot_read, owner_hash(credential), bot_id)}


@router.get("/bot-templates")
async def bot_templates_endpoint(x_chat_session: str | None = Header(default=None)):
    _owner_only(x_chat_session)
    return {"templates": bots.templates(), "tools": bots.selectable_tools(), "always_on": sorted(bots.ALWAYS_ON)}


@router.post("/bots")
async def create_bot_endpoint(body: BotBody, x_chat_session: str | None = Header(default=None)):
    credential = _owner_only(x_chat_session)
    try:
        return {"bot": await asyncio.to_thread(bots.create_bot, owner_hash(credential), _fields(body))}
    except bots.BotError as exc:
        raise HTTPException(422, str(exc))


@router.get("/bots/{bot_id}")
async def get_bot_endpoint(bot_id: str, x_chat_session: str | None = Header(default=None)):
    credential = _owner_only(x_chat_session)
    bot = await asyncio.to_thread(bots.get_bot, owner_hash(credential), bot_id)
    if bot is None:
        raise HTTPException(404, "bot_not_found")
    return {"bot": bot}


@router.patch("/bots/{bot_id}")
async def update_bot_endpoint(bot_id: str, body: BotBody, x_chat_session: str | None = Header(default=None)):
    credential = _owner_only(x_chat_session)
    try:
        bot = await asyncio.to_thread(bots.update_bot, owner_hash(credential), bot_id, _fields(body))
    except bots.BotError as exc:
        raise HTTPException(422, str(exc))
    if bot is None:
        raise HTTPException(404, "bot_not_found")
    return {"bot": bot}


@router.delete("/bots/{bot_id}")
async def delete_bot_endpoint(bot_id: str, x_chat_session: str | None = Header(default=None)):
    from .memory_events import PAGE
    credential = _owner_only(x_chat_session)
    try:
        deleted = await asyncio.to_thread(bots.delete_bot, owner_hash(credential), bot_id, by=PAGE)
    except bots.BotError as exc:
        raise HTTPException(422, str(exc))
    if not deleted:
        raise HTTPException(404, "bot_not_found")
    return {"deleted": True}


# --- model catalog --------------------------------------------------------------------------------------

def _catalog_error(exc: catalog.CatalogError) -> HTTPException:
    return HTTPException(404 if str(exc) == "model_not_found" else 409 if str(exc) in {"model_in_use", "model_exists", "model_name_in_code"} else 422,
                         str(exc))


@router.get("/model-catalog")
async def model_catalog_endpoint(x_chat_session: str | None = Header(default=None)):
    """Every model the server can use, with configured / missing for its key.  Never the key."""
    _owner_only(x_chat_session)
    return await asyncio.to_thread(catalog.list_public)


def _save(name: str, body: ModelEntryBody, create: bool) -> dict:
    # On an edit, ``name`` in the body is the new name (a rename); absent or equal means no rename.
    return catalog.save_entry(name, display_name=body.display_name, provider=body.provider, model=body.model,
                              base_url=body.base_url, key_env=body.key_env, is_default=body.is_default,
                              context_window=body.context_window, api_key=body.api_key.get_secret_value() if body.api_key else None, create=create,
                              rename_to=None if create else body.name,
                              prices=body.model_dump(include=set(catalog.PRICE_KEYS), exclude_unset=True))


@router.post("/model-catalog")
async def add_model_endpoint(body: ModelEntryBody, x_chat_session: str | None = Header(default=None)):
    _owner_only(x_chat_session)
    try:
        return {"model": await asyncio.to_thread(_save, body.name or "", body, True)}
    except catalog.CatalogError as exc:
        raise _catalog_error(exc)


def _probe_key(body: ModelProbeBody) -> str | None:
    try:
        return catalog.probe_key(provider=body.provider, base_url=body.base_url, name=body.name, key_env=body.key_env,
                                 api_key=body.api_key.get_secret_value() if body.api_key else None)
    except catalog.CatalogError as exc:
        raise _catalog_error(exc)


@router.post("/model-catalog/test")
async def test_model_endpoint(body: ModelProbeBody, x_chat_session: str | None = Header(default=None)):
    """测试并保存, first half: one short request with this provider, endpoint, model and key (typed, an
    environment variable, or the entry's stored one).  Nothing is saved; the reply carries no key."""
    from pydantic import ValidationError
    from .agent_chat_api import ChatRequest, _limited_call
    _owner_only(x_chat_session)
    key = await asyncio.to_thread(_probe_key, body)
    if key is None:
        raise HTTPException(422, "key_required")
    try:
        request = ChatRequest(provider=body.provider, base_url=body.base_url or None, model=(body.model or "").strip(),
                              api_key=key, messages=[])
    except ValidationError:
        raise HTTPException(422, "invalid_model_request") from None
    # Ember can exhaust a 64-token probe before returning any visible text.
    reply = await _limited_call(request, [{"role": "user", "content": "hello. Reply briefly."}], 512)
    return {"ok": True, "model": reply.model}


class CompatibilityBody(ModelProbeBody):
    """兼容性测试: the same fields as the test, plus the reasoning tier to try (null: none) and whether to try a picture."""
    reasoning_effort: str | None = Field(default=None, max_length=16)
    image: bool = False


@router.post("/model-catalog/compatibility")
async def model_compatibility_endpoint(body: CompatibilityBody, x_chat_session: str | None = Header(default=None)):
    """兼容性测试, started by the owner on the model dialog: several real calls (tools, a tool result, streaming, optionally a
    reasoning tier and a picture) with this provider, endpoint, model and key (typed, an environment variable, or the entry's
    stored one, as the plain test).  Nothing is saved or run; the reply is per-stage statuses and short codes, never a key, a
    prompt or model text.  Costs real tokens, so only this explicit request makes it."""
    from pydantic import ValidationError
    from . import model_compatibility as compatibility
    from .agent_chat_api import ChatRequest
    from .agent_chat_provider import REASONING_EFFORTS
    credential = _owner_only(x_chat_session)
    key = await asyncio.to_thread(_probe_key, body)
    if key is None:
        raise HTTPException(422, "key_required")
    try:
        request = ChatRequest(provider=body.provider, base_url=body.base_url or None, model=(body.model or "").strip(),
                              api_key=key, messages=[])
    except ValidationError:
        raise HTTPException(422, "invalid_model_request") from None
    if body.reasoning_effort is not None and body.reasoning_effort not in REASONING_EFFORTS:
        raise HTTPException(422, "invalid_reasoning_effort")
    # The owner is verified above, so the schemas are the ones his own web turn is offered.
    schemas = await asyncio.to_thread(compatibility.owner_tool_schemas, credential)
    return await compatibility.run(request, schemas, owner=owner_hash(credential), effort=body.reasoning_effort, image=body.image)


@router.post("/model-catalog/models")
async def discover_catalog_models_endpoint(body: ModelProbeBody, x_chat_session: str | None = Header(default=None)):
    """服务商可用模型 for the catalog form, with the same keys as the test above."""
    from pydantic import ValidationError
    from .agent_chat_api import ModelDiscoveryRequest, discover_models
    _owner_only(x_chat_session)
    key = await asyncio.to_thread(_probe_key, body)
    try:
        request = ModelDiscoveryRequest(provider=body.provider, base_url=body.base_url or None, api_key=key)
    except ValidationError:
        raise HTTPException(422, "model_discovery_auth_required") from None
    return await discover_models(request)


class SidePriceBody(BaseModel):
    model: str = Field(min_length=1, max_length=160)
    price_input: float | None
    price_output: float | None


@router.get("/model-catalog/side-prices")
async def side_prices_endpoint(x_chat_session: str | None = Header(default=None)):
    """其他调用的价格: the models called outside any catalog entry lately (the test before saving one, the knowledge index's embedding), with
    the price he gave each.  A price counts from when it is saved."""
    from . import model_side_prices
    credential = _owner_only(x_chat_session)
    return {"items": await asyncio.to_thread(model_side_prices.listing, owner_hash(credential))}


@router.put("/model-catalog/side-prices")
async def save_side_price_endpoint(body: SidePriceBody, x_chat_session: str | None = Header(default=None)):
    """One model's price (USD per million tokens), both null to clear it."""
    from . import model_side_prices
    _owner_only(x_chat_session)
    try:
        return await asyncio.to_thread(model_side_prices.save, body.model, body.price_input, body.price_output)
    except model_side_prices.SidePriceError as exc:
        raise HTTPException(422, str(exc)) from None


@router.patch("/model-catalog/{name}")
async def update_model_endpoint(name: str, body: ModelEntryBody, x_chat_session: str | None = Header(default=None)):
    _owner_only(x_chat_session)
    try:
        return {"model": await asyncio.to_thread(_save, name, body, False)}
    except catalog.CatalogError as exc:
        raise _catalog_error(exc)


@router.delete("/model-catalog/{name}")
async def delete_model_endpoint(name: str, x_chat_session: str | None = Header(default=None)):
    _owner_only(x_chat_session)
    try:
        await asyncio.to_thread(catalog.delete_entry, name)
    except catalog.CatalogError as exc:
        raise _catalog_error(exc)
    return {"deleted": True}


@router.put("/model-catalog/default")
async def default_model_endpoint(body: DefaultModelBody, x_chat_session: str | None = Header(default=None)):
    _owner_only(x_chat_session)
    try:
        return {"model": await asyncio.to_thread(catalog.set_default, body.name)}
    except catalog.CatalogError as exc:
        raise _catalog_error(exc)


# --- which catalog model does which job (财报判断模型 etc.) -----------------------------------------------

class ModelRoleBody(BaseModel):
    # null: the server's default model.
    model: str | None = Field(default=None, max_length=40)


@router.get("/model-roles")
async def model_roles_endpoint(x_chat_session: str | None = Header(default=None)):
    credential = _owner_only(x_chat_session)
    return {"roles": await asyncio.to_thread(roles.all_roles, owner_hash(credential))}


@router.put("/model-roles/{role}")
async def set_model_role_endpoint(role: str, body: ModelRoleBody, x_chat_session: str | None = Header(default=None)):
    credential = _owner_only(x_chat_session)
    try:
        model = await asyncio.to_thread(roles.set_role, owner_hash(credential), role, body.model)
    except roles.RoleError as exc:
        raise HTTPException(422, str(exc))
    return {"role": role, "model": model}


# --- a bot's own Telegram bot (UX batch 2, P4); owner only.  The default bot's is the shared one
# (/agent-chat/telegram/*, the settings page).  No response carries the token, only @username and its last four.

class BotTelegramTokenBody(BaseModel):
    bot_token: SecretStr = Field(min_length=8, max_length=256)


def _telegram_error(exc) -> HTTPException:
    code = str(exc)
    return HTTPException(404 if code == "unknown_bot" else 409 if code == "token_in_use" else 422, code)


async def _bot_telegram(call, x_chat_session, *args):
    from .agent_telegram import TelegramError
    credential = _owner_only(x_chat_session)
    try:
        return await asyncio.to_thread(call, owner_hash(credential), *args)
    except TelegramError as exc:
        raise _telegram_error(exc)


@router.get("/bots/{bot_id}/telegram")
async def bot_telegram_status(bot_id: str, x_chat_session: str | None = Header(default=None)):
    from . import agent_telegram_bots as own
    return await _bot_telegram(own.status, x_chat_session, bot_id)


@router.post("/bots/{bot_id}/telegram/token")
async def bot_telegram_token(bot_id: str, body: BotTelegramTokenBody, x_chat_session: str | None = Header(default=None)):
    from . import agent_telegram_bots as own
    return await _bot_telegram(own.save_token, x_chat_session, bot_id, body.bot_token.get_secret_value())


@router.post("/bots/{bot_id}/telegram/bind")
async def bot_telegram_bind(bot_id: str, x_chat_session: str | None = Header(default=None)):
    from . import agent_telegram_bots as own
    return await _bot_telegram(own.start_bind, x_chat_session, bot_id)


@router.post("/bots/{bot_id}/telegram/unbind")
async def bot_telegram_unbind(bot_id: str, x_chat_session: str | None = Header(default=None)):
    from . import agent_telegram_bots as own
    return await _bot_telegram(own.unbind, x_chat_session, bot_id)


@router.delete("/bots/{bot_id}/telegram")
async def bot_telegram_delete(bot_id: str, x_chat_session: str | None = Header(default=None)):
    from . import agent_telegram_bots as own
    return await _bot_telegram(own.delete_token, x_chat_session, bot_id)


# --- earnings judgments (read path over earnings_events.detail); owner only, since GETs are otherwise public.

@router.get("/earnings-judgments")
async def earnings_judgments_endpoint(symbol: str | None = None, limit: int = 50, x_chat_session: str | None = Header(default=None)):
    """Follow-up judgments, sent or skipped, with their own model and the outcome once the first post-release session closed."""
    from . import earnings_monitor as monitor
    credential = _owner_only(x_chat_session)
    return {"judgments": await asyncio.to_thread(monitor.list_judgments, owner_hash(credential), symbol, limit)}


@router.get("/earnings-judgments/{judgment_id}")
async def earnings_judgment_endpoint(judgment_id: str, x_chat_session: str | None = Header(default=None)):
    from . import earnings_monitor as monitor
    credential = _owner_only(x_chat_session)
    found = await asyncio.to_thread(monitor.get_judgment, owner_hash(credential), judgment_id)
    if found is None:
        raise HTTPException(404, "judgment_not_found")
    return {"judgment": found}


# --- role templates (stage 4f): a starting memory and starting settings, written through the same services as his own pages ---------

class TemplateBody(BaseModel):
    model_config = {"extra": "forbid"}
    bot_id: str | None = Field(default=None, max_length=64)
    leave_out: list[str] = Field(default_factory=list, max_length=60)


class UndoBody(BaseModel):
    model_config = {"extra": "forbid"}
    leave_out: list[str] = Field(default_factory=list, max_length=80)


_TEMPLATE_ERRORS = {"unknown_template": 404, "application_not_found": 404, "already_undone": 409, "unknown_bot": 422, "unknown_leave_out": 422}


def _template_error(exc) -> HTTPException:
    return HTTPException(_TEMPLATE_ERRORS.get(exc.code, 422), exc.code)


@router.get("/role-templates")
async def role_templates_endpoint(x_chat_session: str | None = Header(default=None)):
    from . import role_templates as templates
    from .kernel import wake
    credential = _owner_only(x_chat_session)
    mode = wake.mode()
    return {"templates": templates.templates(mode), "applications": await asyncio.to_thread(templates.list_applications, owner_hash(credential)),
            "duty_mode": mode}


@router.post("/role-templates/{template}/preview")
async def preview_role_template_endpoint(template: str, body: TemplateBody, x_chat_session: str | None = Header(default=None)):
    from . import role_templates as templates
    credential = _owner_only(x_chat_session)
    try:
        return await asyncio.to_thread(templates.preview, owner_hash(credential), template, body.bot_id, body.leave_out)
    except templates.RoleTemplateError as exc:
        raise _template_error(exc)


@router.post("/role-templates/{template}/apply")
async def apply_role_template_endpoint(template: str, body: TemplateBody, x_chat_session: str | None = Header(default=None)):
    from . import role_templates as templates
    credential = _owner_only(x_chat_session)
    try:
        return await asyncio.to_thread(templates.apply, owner_hash(credential), template, body.bot_id, body.leave_out)
    except templates.RoleTemplateError as exc:
        raise _template_error(exc)


@router.post("/role-templates/applications/{application_id}/undo")
async def undo_role_template_endpoint(application_id: str, body: UndoBody, x_chat_session: str | None = Header(default=None)):
    from . import role_templates as templates
    credential = _owner_only(x_chat_session)
    try:
        return await asyncio.to_thread(templates.undo, owner_hash(credential), application_id, body.leave_out)
    except templates.RoleTemplateError as exc:
        raise _template_error(exc)
