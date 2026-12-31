"""Storage for 投研群组 (research teams): one owner's private room, kept as a plain snake_case dict.

A room is stored in one row of ``agent_teams``.  The owner lives only in the ``owner_hash`` column, never inside the room.  The
configuration, the run and the engine's private ``_`` keys are the row's ``head``; the (growing) messages and notes are its ``body``, so
listing rooms for a summary can leave the body unread.  ``version``, ``updated_at`` and ``needs_tick`` are columns the store keeps itself:
every ``edit`` takes the row with ``SELECT ... FOR UPDATE``, lets the caller change a private copy, checks the configuration again, and
writes a deep copy back with ``version + 1``, so two writers never overwrite each other and nothing the caller keeps a reference to
can change what is stored.  ``needs_tick`` marks the rooms the background tick has to look at (a schedule is on, or a run is queued or
running); it has a partial index, so the tick never scans the quiet rooms.

Every function is synchronous.  Another owner's room, a malformed id and a missing room all raise ``TeamError("team_not_found", 404)``.
"""
from __future__ import annotations

import copy
import math
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, DateTime, Index, Integer, String, Uuid, select, text as sql_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, defer, mapped_column

from .database import Base, SessionLocal, engine

MODES = ("chat", "host", "parallel", "debate", "review", "free")
DEFAULT_MODE = "chat"
JOB_ACTIVITIES = ("listening", "typing", "researching")
MESSAGE_KINDS = ("user", "plan", "report", "challenge", "summary", "system")
SCHEDULE_KINDS = ("off", "daily", "weekly", "filing", "price_above", "price_below")
ACTIVE_RUN_STATUSES = ("queued", "running")
MIN_MEMBERS, MAX_MEMBERS = 2, 6
MAX_NAME, MAX_TOPIC, MAX_ROLE, MAX_INSTRUCTION = 60, 1000, 240, 1000
MAX_MEMO = 1200
DEFAULT_ROUNDS = 2
DEFAULT_TEMPORARY_NAME = "临时讨论"
DUE_LIMIT = 500

_SYMBOL = re.compile(r"[A-Za-z0-9.\-^=]{1,20}")

_TEXTS = {
    "team_not_found": "找不到这个投研群组。",
    "owner_required": "只有所有者可以使用投研群组。",
    "invalid_config": "群组设置格式不正确。",
    "invalid_name": "请填写群组名称（最多 60 个字）。",
    "invalid_topic": "群组主题太长或格式不正确。",
    "invalid_members": "群组需要 2 到 6 位不重复的成员，并包含主持人。",
    "invalid_host": "主持人必须是群组成员。",
    "invalid_role": "成员角色太长或格式不正确。",
    "invalid_memo": "成员备注太长或格式不正确。",
    "invalid_mode": "讨论模式不正确。",
    "invalid_rounds": "讨论轮数需要在 1 到 3 之间。",
    "invalid_schedule": "定时设置不正确。",
    "bot_not_found": "只能选择你自己的机器人。",
    "cannot_make_temporary": "已保存的群组不能改回临时群组。",
    "invalid_message": "消息格式不正确。",
    "invalid_room": "群组数据无法保存。",
    "version_conflict": "群组已被修改，请刷新后重试。",
}


class TeamError(Exception):
    """A refusal the API reports: ``code`` is the stable name, ``status`` the HTTP status, ``message`` the Chinese text for the user."""

    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status
        self.message = _TEXTS.get(code, code)


class Team(Base):
    __tablename__ = "agent_teams"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    owner_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    needs_tick: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    head = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=False)
    body = mapped_column(JSON().with_variant(JSONB(), "postgresql"), nullable=False)

    __table_args__ = (
        Index("ix_agent_teams_owner_updated", "owner_hash", "updated_at"),
        Index("ix_agent_teams_needs_tick", "updated_at", postgresql_where=sql_text("needs_tick")),
    )


def ensure_table() -> None:
    """Create the table when the application's own start-up ``create_all`` has not (a test, a script)."""
    Team.__table__.create(bind=engine, checkfirst=True)


# ---------------------------------------------------------------- small helpers


def _clock() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def now() -> str:
    return _iso(_clock())


def uid() -> str:
    return str(uuid.uuid4())


def _canonical(value) -> str | None:
    """The canonical lower-case UUID string of ``value``, or None when it is not exactly one."""
    if not isinstance(value, str):
        return None
    try:
        identity = uuid.UUID(value)
    except ValueError:
        return None
    return str(identity) if str(identity) == value.lower() else None


def _owner(owner) -> str:
    if not isinstance(owner, str) or not owner.strip():
        raise TeamError("owner_required", 403)
    return owner


def _key(team_id) -> uuid.UUID:
    canonical = _canonical(team_id)
    if canonical is None:
        raise TeamError("team_not_found", 404)
    return uuid.UUID(canonical)


def _plain(value):
    """A deep copy made only of JSON values (NUL characters, which jsonb refuses, removed); anything else is refused."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TeamError("invalid_room", 500)
        return value
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TeamError("invalid_room", 500)
            out[key.replace("\x00", "")] = _plain(item)
        return out
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    raise TeamError("invalid_room", 500)


def _strip_private(value):
    """A deep copy without any ``_`` key, at any depth."""
    if isinstance(value, dict):
        return {k: _strip_private(v) for k, v in value.items() if not (isinstance(k, str) and k.startswith("_"))}
    if isinstance(value, (list, tuple)):
        return [_strip_private(item) for item in value]
    return copy.deepcopy(value)


# ---------------------------------------------------------------- configuration


def default_schedule() -> dict:
    return {"kind": "off", "symbol": "", "threshold": None, "hour": 9, "weekday": 0, "instruction": ""}


def _text(value, limit: int, code: str, *, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise TeamError(code)
    value = value.strip()
    if (required and not value) or len(value) > limit:
        raise TeamError(code)
    return value


def _integer(value, low: int, high: int, code: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TeamError(code)
    if isinstance(value, float) and not (math.isfinite(value) and value == int(value)):
        raise TeamError(code)
    if not low <= value <= high:
        raise TeamError(code)
    return int(value)


def _clean_schedule(source, temporary: bool) -> dict:
    if source is None:
        source = {}
    if not isinstance(source, dict):
        raise TeamError("invalid_schedule")
    kind = source.get("kind", "off")
    if kind not in SCHEDULE_KINDS:
        raise TeamError("invalid_schedule")
    schedule = default_schedule()
    if kind == "off" or temporary:  # a scratch room never fires on its own
        return schedule
    symbol = _text(source.get("symbol", ""), 20, "invalid_schedule")
    if symbol and not _SYMBOL.fullmatch(symbol):
        raise TeamError("invalid_schedule")
    threshold = source.get("threshold")
    if kind in ("filing", "price_above", "price_below") and not symbol:
        raise TeamError("invalid_schedule")
    if kind in ("price_above", "price_below"):
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not math.isfinite(threshold) or threshold <= 0:
            raise TeamError("invalid_schedule")
        threshold = float(threshold)
    else:
        threshold = None
    schedule.update(kind=kind, symbol=symbol.upper(), threshold=threshold,
                    hour=_integer(source.get("hour", 9), 0, 23, "invalid_schedule"),
                    weekday=_integer(source.get("weekday", 0), 0, 6, "invalid_schedule"),
                    instruction=_text(source.get("instruction", ""), MAX_INSTRUCTION, "invalid_schedule"))
    return schedule


def clean_config(source) -> dict:
    """The validated, normalised Config of ``source`` (a Config or a Room); every other key is dropped.  Raises ``TeamError``."""
    if not isinstance(source, dict):
        raise TeamError("invalid_config")
    temporary = source.get("temporary", False)
    if not isinstance(temporary, bool):
        raise TeamError("invalid_config")
    name = _text(source.get("name"), MAX_NAME, "invalid_name", required=not temporary)
    if not name:
        name = DEFAULT_TEMPORARY_NAME
    topic = _text(source.get("topic"), MAX_TOPIC, "invalid_topic")
    members, seen = [], set()
    raw_members = source.get("members")
    if not isinstance(raw_members, list) or not MIN_MEMBERS <= len(raw_members) <= MAX_MEMBERS:
        raise TeamError("invalid_members")
    for item in raw_members:
        if not isinstance(item, dict):
            raise TeamError("invalid_members")
        bot_id = _canonical(item.get("bot_id"))
        if bot_id is None or bot_id in seen:
            raise TeamError("invalid_members")
        seen.add(bot_id)
        member = {"bot_id": bot_id, "role": _text(item.get("role", ""), MAX_ROLE, "invalid_role")}
        memo = _text(item.get("memo"), MAX_MEMO, "invalid_memo")   # the owner's notes for this member in this room; empty is not stored
        if memo:
            member["memo"] = memo
        members.append(member)
    if source.get("host_id") is None:        # omitted: the first member (only legacy host workflows look at it)
        host_id = members[0]["bot_id"]
    else:
        host_id = _canonical(source.get("host_id"))
    if host_id is None or host_id not in seen:
        raise TeamError("invalid_host")
    mode = source.get("mode", DEFAULT_MODE)
    if mode not in MODES:
        raise TeamError("invalid_mode")
    rounds = _integer(source.get("rounds", DEFAULT_ROUNDS), 1, 3, "invalid_rounds")
    result = {"name": name, "topic": topic, "host_id": host_id, "members": members, "mode": mode, "rounds": rounds,
              "temporary": temporary, "schedule": _clean_schedule(source.get("schedule"), temporary)}
    if "model" in source:
        model = source["model"]
        result["model"] = None if model is None else (_text(model, 40, "invalid_config") or None)
    return result


def apply_config(room: dict, config: dict) -> None:
    """For a PATCH: check ``config["version"]`` against the room (409 when stale), then replace the room's configuration."""
    if not isinstance(config, dict) or config.get("version") != room.get("version") or isinstance(config.get("version"), bool):
        raise TeamError("version_conflict", 409)
    room.update(clean_config(carry_memos(room.get("members"), config)))


def carry_memos(old_members, config: dict) -> dict:
    """``config`` with each member lacking a ``memo`` key given the memo that same ``bot_id`` had in ``old_members``.

    An explicit memo (even ``""``, which clears) is kept as sent; a memo never moves to another bot_id.  Anything malformed is left for
    ``clean_config`` to refuse.
    """
    members = config.get("members") if isinstance(config, dict) else None
    if not isinstance(members, list):
        return config
    previous = {m.get("bot_id"): m.get("memo") for m in old_members or [] if isinstance(m, dict) and isinstance(m.get("memo"), str)}
    merged = []
    for item in members:
        if isinstance(item, dict) and item.get("memo") is None and item.get("bot_id") in previous:
            item = {**item, "memo": previous[item["bot_id"]]}
        merged.append(item)
    return {**config, "members": merged}


def _member_ids(room: dict) -> set[str]:
    return {m.get("bot_id") for m in room.get("members") or [] if isinstance(m, dict)}


def _bot_exists(owner: str, bot_id: str) -> bool:
    from . import agent_bots
    return agent_bots.get_bot(owner, bot_id) is not None


def _require_own_bots(owner: str, bot_ids) -> None:
    for bot_id in sorted(bot_ids):
        if not _bot_exists(owner, bot_id):
            raise TeamError("bot_not_found", 400)


def _needs_tick(room: dict) -> bool:
    run = room.get("run")
    if isinstance(run, dict) and run.get("status") in ACTIVE_RUN_STATUSES:
        return True
    schedule = room.get("schedule") or {}
    return not room.get("temporary") and schedule.get("kind", "off") != "off"


# ---------------------------------------------------------------- messages


def _clean_sources(sources) -> list[dict]:
    out = []
    for item in sources or []:
        if isinstance(item, dict):
            out.append({"title": str(item.get("title") or ""), "url": str(item.get("url") or ""),
                        "excerpt": str(item.get("excerpt") or "")})
    return out


def blank_message(kind: str, text: str, *, run_id=None, bot_id=None, author: str = "", mentions=None, quote_ids=None,
                  sources=None) -> dict:
    if kind not in MESSAGE_KINDS or not isinstance(text, str):
        raise TeamError("invalid_message")
    return {"id": uid(), "run_id": run_id, "kind": kind, "bot_id": bot_id, "author": author or "", "text": text,
            "created_at": now(), "mentions": [str(x) for x in mentions or []], "quote_ids": [str(x) for x in quote_ids or []],
            "sources": _clean_sources(sources)}


# ---------------------------------------------------------------- rows <-> rooms

_HEAD_EXCLUDED = ("id", "version", "created_at", "updated_at", "messages", "notes")


def _room(row: Team, *, with_body: bool = True) -> dict:
    room = copy.deepcopy(row.head)
    room.update(id=str(row.id), version=row.version, created_at=_iso(row.created_at), updated_at=_iso(row.updated_at))
    body = row.body if with_body else {}
    room["messages"] = copy.deepcopy(body.get("messages", []))
    room["notes"] = copy.deepcopy(body.get("notes", []))
    return room


def _split(room: dict) -> tuple[dict, dict]:
    stored = _plain(room)
    body = {"messages": stored.get("messages") or [], "notes": stored.get("notes") or []}
    if not all(isinstance(m, dict) for m in body["messages"]) or not all(isinstance(n, dict) for n in body["notes"]):
        raise TeamError("invalid_room", 500)
    head = {k: v for k, v in stored.items() if k not in _HEAD_EXCLUDED}
    if head.get("run") is not None and not isinstance(head["run"], dict):
        raise TeamError("invalid_room", 500)
    return head, body


def _new_room(config: dict) -> dict:
    room = clean_config(config)
    room.update(messages=[], notes=[], run=None, last_trigger_at=None)
    return room


def create(owner: str, config: dict) -> dict:
    owner = _owner(owner)
    room = _new_room(config)
    _require_own_bots(owner, _member_ids(room))
    moment = _clock()
    head, body = _split(room)
    row = Team(id=uuid.uuid4(), owner_hash=owner, version=1, created_at=moment, updated_at=moment,
               needs_tick=_needs_tick(room), head=head, body=body)
    with SessionLocal() as db:
        db.add(row)
        db.commit()
        return _room(row)


def get(owner: str, team_id: str) -> dict:
    owner = _owner(owner)
    key = _key(team_id)
    with SessionLocal() as db:
        row = db.scalar(select(Team).where(Team.id == key, Team.owner_hash == owner))
        if row is None:
            raise TeamError("team_not_found", 404)
        return _room(row)


def rooms(owner: str, *, summary: bool = False) -> list[dict]:
    """The owner's rooms, most recently changed first.  ``summary=True`` leaves the messages and notes unread (empty lists)."""
    owner = _owner(owner)
    query = select(Team).where(Team.owner_hash == owner).order_by(Team.updated_at.desc(), Team.id)
    if summary:
        query = query.options(defer(Team.body))
    with SessionLocal() as db:
        return [_room(row, with_body=not summary) for row in db.scalars(query)]


def edit(owner: str, team_id: str, change: Callable[[dict], None]) -> dict:
    """Run ``change`` on a private copy of the room while its row is locked, then save the copy and return it.

    ``change`` may raise (nothing is saved).  Its result is ignored; ``id``, ``version`` and the two timestamps are the store's.
    The configuration is checked again after the change, and a newly chosen member must be one of the owner's own bots.
    """
    owner = _owner(owner)
    key = _key(team_id)
    with SessionLocal() as db:
        row = db.scalar(select(Team).where(Team.id == key, Team.owner_hash == owner).with_for_update()
                        .execution_options(populate_existing=True))
        if row is None:
            raise TeamError("team_not_found", 404)
        room = _room(row)
        before = _member_ids(room)
        was_temporary = bool(room.get("temporary"))
        change(room)
        config = clean_config(room)
        if was_temporary is False and config["temporary"]:
            raise TeamError("cannot_make_temporary", 409)
        room.update(config)
        added = _member_ids(room) - before
        if added:
            _require_own_bots(owner, added)
        moment = _clock()
        room.update(id=str(row.id), version=row.version + 1, created_at=_iso(row.created_at), updated_at=_iso(moment))
        room = _plain(room)  # what is returned is exactly what is stored
        head, body = _split(room)
        row.head = head
        if body != row.body:
            row.body = body
        row.version += 1
        row.updated_at = moment
        row.needs_tick = _needs_tick(room)
        db.commit()
        return room


# ---------------------------------------------------------------- API shape

_MSG_DEFAULTS = {"id": lambda: "", "run_id": lambda: None, "kind": lambda: "system", "bot_id": lambda: None, "author": lambda: "",
                 "text": lambda: "", "created_at": lambda: "", "mentions": list, "quote_ids": list, "sources": list}
_NOTE_DEFAULTS = {"id": lambda: "", "text": lambda: "", "symbol": lambda: "", "message_id": lambda: None, "created_at": lambda: ""}
_RUN_DEFAULTS = {"id": lambda: "", "status": lambda: "queued", "mode": lambda: "host", "rounds": lambda: DEFAULT_ROUNDS,
                 "round": lambda: 0, "question": lambda: "", "targets": list, "tasks": list, "created_at": lambda: "",
                 "updated_at": lambda: "", "error": lambda: "", "calls": lambda: 0}
_JOB_DEFAULTS = {"id": lambda: "", "bot_id": lambda: "", "round": lambda: 0, "assignment": lambda: "", "status": lambda: "queued",
                 "error": lambda: ""}
_SOURCE_DEFAULTS = {"title": lambda: "", "url": lambda: "", "excerpt": lambda: ""}
_ROOM_DEFAULTS = {"id": lambda: "", "version": lambda: 1, "created_at": lambda: "", "updated_at": lambda: "", "name": lambda: "",
                  "topic": lambda: "", "host_id": lambda: "", "members": list, "mode": lambda: "host", "rounds": lambda: DEFAULT_ROUNDS,
                  "temporary": lambda: False, "schedule": default_schedule, "messages": list, "notes": list, "run": lambda: None,
                  "last_trigger_at": lambda: None}


def _fill(item, defaults):
    if not isinstance(item, dict):
        item = {}
    for name, factory in defaults.items():
        if name not in item or (item[name] is None and factory() is not None):
            item[name] = factory()
    return item


def public(room: dict, summary: bool = False) -> dict:
    """The room as the API sends it: a deep copy with every required field, no ``_`` key at any depth and no owner."""
    from . import team_memory
    out = _fill(_strip_private(room), _ROOM_DEFAULTS)
    if not summary and (memory := team_memory.view(room)):
        out["group_memory"] = memory
    out["schedule"] = _fill(out["schedule"], default_schedule_defaults())
    out["members"] = [_fill(m, {"bot_id": lambda: "", "role": lambda: ""}) for m in out["members"]]
    for member in out["members"]:                            # the memo is the owner's note: whole room only, never in a list, never empty
        if summary or not isinstance(member.get("memo"), str) or not member["memo"].strip():
            member.pop("memo", None)
    if summary:
        out["messages"], out["notes"] = [], []
    else:
        out["messages"] = [_fill(m, _MSG_DEFAULTS) for m in out["messages"]]
        for message in out["messages"]:
            message["sources"] = [_fill(s, _SOURCE_DEFAULTS) for s in message["sources"]]
        out["notes"] = [_fill(n, _NOTE_DEFAULTS) for n in out["notes"]]
    if out["run"] is not None:
        out["run"] = _fill(out["run"], _RUN_DEFAULTS)
        out["run"]["tasks"] = [_fill(j, _JOB_DEFAULTS) for j in out["run"]["tasks"]]
        for job in out["run"]["tasks"]:                      # Job.activity is optional and only ever one of the three names
            if "activity" in job and job["activity"] not in JOB_ACTIVITIES:
                del job["activity"]
    return out


def default_schedule_defaults() -> dict:
    return {name: (lambda value=value: value) for name, value in default_schedule().items()}


def owners_due() -> list[tuple[str, str]]:
    """``(owner, team_id)`` of the rooms the tick must look at: a schedule is on, or a run is queued or running (oldest change first)."""
    with SessionLocal() as db:
        rows = db.execute(select(Team.owner_hash, Team.id).where(Team.needs_tick.is_(True))
                          .order_by(Team.updated_at, Team.id).limit(DUE_LIMIT)).all()
    return [(owner, str(team_id)) for owner, team_id in rows]
