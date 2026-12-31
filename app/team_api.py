"""Research teams (投研群组): a private room where several of the owner's own bots work on one topic.

``/agent-chat/teams`` is the owner's HTTP face of ``team_store`` (rooms) and ``team_engine`` (runs).  Every route needs the owner session, answers
``Cache-Control: no-store`` and runs its blocking work on the thread pool.  A cross-owner or unknown room id gets the same ``team_not_found``.

Only bots the owner owns may be members, and they are checked again before anything is queued.  Config edits are refused while a run is queued,
running or paused, and a stale ``version`` is refused.  Changing the schedule clears the trigger state the background worker keeps (``_trigger``,
``last_trigger_at``).  Keys starting with ``_`` are engine-private and never leave the server.  Validation errors never echo the request
(see ``safe_validation_response`` in ``main``): user text is sensitive.
"""
from __future__ import annotations

import asyncio
import copy
import logging
import uuid
from typing import Any, Callable, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator, model_validator

from . import agent_bots
from . import team_engine as engine
from . import team_store as store
from .symbols import normalize_market_symbol

logger = logging.getLogger(__name__)

NO_STORE = {"Cache-Control": "no-store"}
ACTIVE_STATUSES = frozenset({"queued", "running", "paused"})
MAX_NOTES = 200
CONFIG_KEYS = ("name", "topic", "host_id", "members", "mode", "rounds", "temporary", "schedule", "model")

Mode = Literal["chat", "host", "parallel", "debate", "review", "free"]
ScheduleKind = Literal["off", "daily", "weekly", "filing", "price_above", "price_below"]


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/agent-chat/teams", tags=["teams"], dependencies=[Depends(_no_store)])


def _owner(x_chat_session: str | None = Header(default=None)) -> str:
    from .agent_chat_identity import owner_credential_matches
    from .agent_chat_store import owner_hash
    if not x_chat_session or not owner_credential_matches(x_chat_session):
        raise HTTPException(403, "owner_only", headers=NO_STORE)
    return owner_hash(x_chat_session)


def _uuid(value: Any) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        raise ValueError("invalid_id") from None


# --- request bodies -------------------------------------------------------------------------------------------------------------------

class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class MemberIn(_Body):
    bot_id: str
    role: str = Field("", max_length=240)
    memo: str | None = Field(None, max_length=store.MAX_MEMO)   # owner notes for this member in this room; missing keeps, "" clears

    @field_validator("bot_id")
    @classmethod
    def _canonical(cls, value: str) -> str:
        return _uuid(value)


class ScheduleIn(_Body):
    kind: ScheduleKind = "off"
    symbol: str = Field("", max_length=20)
    threshold: float | None = Field(None, gt=0, lt=1e9, allow_inf_nan=False)
    hour: StrictInt = Field(9, ge=0, le=23)
    weekday: StrictInt = Field(0, ge=0, le=6)
    instruction: str = Field("", max_length=1000)

    @model_validator(mode="after")
    def _shape(self):
        if self.kind == "off":
            self.symbol, self.threshold = "", None
            return self
        if not self.instruction:
            raise ValueError("schedule_needs_instruction")
        if self.kind in ("daily", "weekly"):
            self.symbol, self.threshold = "", None
            return self
        self.symbol = normalize_market_symbol(self.symbol)        # a US ticker, or the request is refused
        if self.kind == "filing":
            self.threshold = None
        elif self.threshold is None:
            raise ValueError("price_threshold_required")
        return self


class TeamConfig(_Body):
    model: str | None = Field(None, min_length=1, max_length=40)

    @field_validator("model")
    @classmethod
    def _model_must_be_in_catalog(cls, value):
        if value is not None:
            from . import agent_model_catalog as catalog

            if not catalog.exists(value):
                raise ValueError("unknown model")
        return value
    name: str = Field(min_length=1, max_length=60)
    topic: str = Field("", max_length=1000)
    host_id: str | None = None      # omitted: the first member (legacy host workflows only); a given one must be a member
    members: list[MemberIn] = Field(min_length=2, max_length=6)
    mode: Mode = "chat"
    rounds: StrictInt = Field(store.DEFAULT_ROUNDS, ge=1, le=3)
    temporary: StrictBool = False
    schedule: ScheduleIn = Field(default_factory=ScheduleIn)

    @field_validator("host_id")
    @classmethod
    def _canonical_host(cls, value: str | None) -> str | None:
        return None if value is None else _uuid(value)

    @model_validator(mode="after")
    def _consistent(self):
        ids = [member.bot_id for member in self.members]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate_member")
        if self.host_id is not None and self.host_id not in ids:
            raise ValueError("host_not_member")
        if self.temporary and self.schedule.kind != "off":
            raise ValueError("temporary_team_cannot_schedule")
        return self

    def config(self) -> dict:
        config = self.model_dump(mode="json", exclude={"members"})
        config["members"] = []
        for member in self.members:
            item = {"bot_id": member.bot_id, "role": member.role}
            if member.memo is not None:        # a missing memo stays missing so a PATCH can tell "keep" from "clear"
                item["memo"] = member.memo
            config["members"].append(item)
        return config


class TeamPatch(TeamConfig):
    version: StrictInt = Field(ge=0, le=2**31)


class MessageIn(_Body):
    text: str = Field(min_length=1, max_length=6000)
    mentions: list[uuid.UUID] = Field(default_factory=list, max_length=6)
    quote_ids: list[uuid.UUID] = Field(default_factory=list, max_length=10)
    mode: Mode = "chat"
    rounds: StrictInt = Field(store.DEFAULT_ROUNDS, ge=1, le=3)
    request_id: uuid.UUID


class ControlIn(_Body):
    action: Literal["pause", "resume", "stop", "retry", "summarize", "cancel_task"]
    run_id: uuid.UUID
    task_id: uuid.UUID | None = None
    bot_id: uuid.UUID | None = None


class NoteIn(_Body):
    text: str = Field(min_length=1, max_length=3000)
    symbol: str = Field("", max_length=20)
    message_id: uuid.UUID | None = None

    @field_validator("symbol")
    @classmethod
    def _ticker(cls, value: str) -> str:
        return normalize_market_symbol(value) if value else ""


# --- helpers --------------------------------------------------------------------------------------------------------------------------

def _clean(value: Any) -> Any:
    """Drop every engine-private (``_``-prefixed) key, at any depth."""
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items() if not (isinstance(key, str) and key.startswith("_"))}
    if isinstance(value, list):
        return [_clean(item) for item in value]
    return value


def _public(room: dict, summary: bool = False) -> dict:
    return _clean(store.public(room, summary=summary))


def _member_ids(room: dict) -> list[str]:
    return [member["bot_id"] for member in room.get("members", [])]


def _is_active(room: dict) -> bool:
    run = room.get("run")
    return bool(run) and run.get("status") in ACTIVE_STATUSES


def _require_bots(owner: str, bot_ids: list[str], status: int) -> None:
    """Every member must still be one of the owner's own bots (the same answer for a bot that is gone and one that is someone else's)."""
    for bot_id in dict.fromkeys(bot_ids):
        if agent_bots.get_bot(owner, bot_id) is None:
            raise store.TeamError("member_bot_unavailable", status)


def _kick(owner: str, team_id: str) -> None:
    """Wake the background worker after the change is committed.  A failure here must not undo or hide it: the periodic tick picks it up."""
    try:
        engine.kick(owner, team_id)
    except Exception:
        logger.exception("team_kick_failed team=%s", team_id)


def _unique(values: list[uuid.UUID]) -> list[str]:
    return list(dict.fromkeys(str(value) for value in values))


# --- work (sync, run on the thread pool) ----------------------------------------------------------------------------------------------

def _list(owner: str) -> dict:
    return {"teams": [_public(room, summary=True) for room in store.rooms(owner, summary=True)]}


def _create(owner: str, body: TeamConfig) -> dict:
    config = body.config()
    _require_bots(owner, [member["bot_id"] for member in config["members"]], 422)
    return _public(store.create(owner, config))


def _get(owner: str, team_id: str) -> dict:
    return _public(store.get(owner, team_id))


def _patch(owner: str, team_id: str, body: TeamPatch) -> dict:
    config = body.config()
    version = config.pop("version")
    _require_bots(owner, [member["bot_id"] for member in config["members"]], 422)

    def change(room: dict) -> None:
        if room.get("version") != version:
            raise store.TeamError("stale_version", 409)
        if _is_active(room):
            raise store.TeamError("team_busy", 409)
        if room.get("topic") != config["topic"]:
            room.get("_agreements", {}).pop("topic", None)
        schedule_changed = room.get("schedule") != config["schedule"]
        members = store.carry_memos(room.get("members"), config)["members"]     # a member sent without memo keeps its own, by bot_id
        ids = [member["bot_id"] for member in members]
        host_id = config["host_id"] or (room.get("host_id") if room.get("host_id") in ids else ids[0])
        for key in CONFIG_KEYS:
            room[key] = copy.deepcopy(config[key])
        room["members"], room["host_id"] = members, host_id
        if schedule_changed:
            room["_trigger"] = {}
            room["last_trigger_at"] = None

    return _public(store.edit(owner, team_id, change))


def _message(owner: str, team_id: str, body: MessageIn) -> dict:
    ids = _member_ids(store.get(owner, team_id))
    _require_bots(owner, ids, 409)                                   # membership is re-checked before anything is queued
    mentions, quote_ids = _unique(body.mentions), _unique(body.quote_ids)

    def change(room: dict) -> None:
        if _member_ids(room) != ids:
            raise store.TeamError("team_changed", 409)
        if any(bot_id not in ids for bot_id in mentions):
            raise store.TeamError("mention_not_member", 422)
        known = {message["id"] for message in room.get("messages", [])}
        if any(message_id not in known for message_id in quote_ids):
            raise store.TeamError("quote_not_found", 404)
        engine.enqueue(room, body.text, mentions, quote_ids, "chat", 1, str(body.request_id))

    room = store.edit(owner, team_id, change)
    _kick(owner, team_id)
    return _public(room)


def _control(owner: str, team_id: str, body: ControlIn) -> dict:
    if body.action in ("resume", "retry", "summarize"):               # these call the members' models again
        _require_bots(owner, _member_ids(store.get(owner, team_id)), 409)
    run_id = str(body.run_id)
    task_id = str(body.task_id) if body.task_id else None
    bot_id = str(body.bot_id) if body.bot_id else None

    def change(room: dict) -> None:
        run = room.get("run")
        if not run or run.get("id") != run_id:
            raise store.TeamError("run_not_found", 404)
        if task_id and task_id not in {task["id"] for task in run.get("tasks", [])}:
            raise store.TeamError("task_not_found", 404)
        if bot_id and bot_id not in _member_ids(room):
            raise store.TeamError("bot_not_member", 422)
        engine.control(room, body.action, run_id, task_id, bot_id)

    room = store.edit(owner, team_id, change)
    _kick(owner, team_id)
    return _public(room)


def _add_note(owner: str, team_id: str, body: NoteIn) -> dict:
    message_id = str(body.message_id) if body.message_id else None

    def change(room: dict) -> None:
        if len(room["notes"]) >= MAX_NOTES:
            raise store.TeamError("notes_full", 409)
        if message_id and message_id not in {message["id"] for message in room["messages"]}:
            raise store.TeamError("message_not_found", 404)
        room["notes"].append({"id": store.uid(), "text": body.text, "symbol": body.symbol, "message_id": message_id,
                              "created_at": store.now()})

    return _public(store.edit(owner, team_id, change))


def _remove_note(owner: str, team_id: str, note_id: str) -> dict:
    def change(room: dict) -> None:
        room["notes"] = [note for note in room["notes"] if note["id"] != note_id]      # already gone is fine

    return _public(store.edit(owner, team_id, change))


async def _run(work: Callable[..., dict], *args: Any) -> dict:
    try:
        return await asyncio.to_thread(work, *args)
    except store.TeamError as exc:
        raise HTTPException(exc.status, exc.code, headers=NO_STORE) from None


# --- routes ---------------------------------------------------------------------------------------------------------------------------

@router.get("")
async def list_teams(owner: str = Depends(_owner)):
    return await _run(_list, owner)


@router.post("")
async def create_team(body: TeamConfig, owner: str = Depends(_owner)):
    return await _run(_create, owner, body)


@router.get("/{team_id}")
async def get_team(team_id: uuid.UUID, owner: str = Depends(_owner)):
    return await _run(_get, owner, str(team_id))


@router.patch("/{team_id}")
async def update_team(team_id: uuid.UUID, body: TeamPatch, owner: str = Depends(_owner)):
    return await _run(_patch, owner, str(team_id), body)


@router.post("/{team_id}/messages")
async def post_message(team_id: uuid.UUID, body: MessageIn, owner: str = Depends(_owner)):
    return await _run(_message, owner, str(team_id), body)


@router.post("/{team_id}/control")
async def control_run(team_id: uuid.UUID, body: ControlIn, owner: str = Depends(_owner)):
    return await _run(_control, owner, str(team_id), body)


@router.post("/{team_id}/notes")
async def add_note(team_id: uuid.UUID, body: NoteIn, owner: str = Depends(_owner)):
    return await _run(_add_note, owner, str(team_id), body)


@router.delete("/{team_id}/notes/{note_id}")
async def remove_note(team_id: uuid.UUID, note_id: uuid.UUID, owner: str = Depends(_owner)):
    return await _run(_remove_note, owner, str(team_id), str(note_id))
