"""投研群组 (research groups): the minute tick that restarts interrupted runs and fires the schedules the owner opted into.

* A room whose run is ``queued``/``running`` (left over from a restart) is handed to ``engine.kick``; a ``paused`` run is left alone and
  blocks any new trigger.  A room with no schedule (``kind`` "off", the default) and every temporary room never starts a run by itself.
* ``daily``/``weekly``: once per Beijing slot (day / ISO week), at or after the chosen hour (weekly: from the chosen weekday and hour on).
* ``filing``: a filing of the symbol that appears in the local ``sec_filing_inventory`` after the baseline.
* ``price_above``/``price_below``: the latest locally stored close crosses the threshold between two observations after the baseline.
  Only local tables are read (no network, no notification of any kind).
* The baseline is taken the first time a room is looked at with its current schedule; enabling a schedule never fires by itself.
* The dedup state lives in ``room["_trigger"]`` (the API resets it to ``{}`` when the configuration changes) and is written under the
  store's row lock together with the run; ``engine.kick`` runs only after that commit.  A tick that has nothing new writes nothing.
* A cooldown (``COOLDOWN_SECONDS`` since ``last_trigger_at``) rate-limits triggers; a trigger held back by it, by an active run or by
  a changed membership is not marked as seen, so it fires on a later tick.
"""
from __future__ import annotations

import logging
import math
from datetime import UTC, datetime, timedelta, timezone

log = logging.getLogger(__name__)

TICK_SECONDS = 60
COOLDOWN_SECONDS = 600
SEEN_CAP = 200          # filings remembered per room
FILING_LOOKUP = 50      # newest filings read per tick
INSTRUCTION_MAX = 2000
BEIJING = timezone(timedelta(hours=8))
ACTIVE = ("queued", "running")
BLOCKING = ("queued", "running", "paused")
KINDS = ("daily", "weekly", "filing", "price_above", "price_below")
DEFAULT_INSTRUCTION = "请复盘该标的，并更新各自的观点。"

store = None     # app.team_store / app.team_engine, bound on first use (tests replace them)
engine = None


def _bind() -> None:
    global store, engine
    if store is None:
        from . import team_store as _store
        store = _store
    if engine is None:
        from . import team_engine as _engine
        engine = _engine


# ---------------------------------------------------------------- local data (replaceable in tests)

def latest_close(symbol: str) -> tuple[float, str] | None:
    """The newest stored daily close of ``symbol`` and its trading date, from the local table only."""
    from sqlalchemy import select

    from .database import SessionLocal
    from .models import MarketPrice

    with SessionLocal() as db:
        row = db.execute(select(MarketPrice.close, MarketPrice.trading_date).where(MarketPrice.symbol == symbol)
                         .order_by(MarketPrice.trading_date.desc(), MarketPrice.fetched_at.desc()).limit(1)).first()
    return (float(row[0]), row[1].isoformat()) if row else None


def recent_filings(symbol: str) -> list[dict]:
    """The newest filings of ``symbol`` already stored locally (newest observed first)."""
    from sqlalchemy import select

    from .database import SessionLocal
    from .models import SecFilingInventory as F

    with SessionLocal() as db:
        rows = db.execute(select(F.accession_number, F.form, F.filed_at).where(F.symbol == symbol)
                          .order_by(F.observed_at.desc(), F.filed_at.desc()).limit(FILING_LOOKUP)).all()
    return [{"accession": r[0], "form": r[1], "filed_at": r[2].isoformat()} for r in rows]


# ---------------------------------------------------------------- pure decisions

def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _int_in(value, low: int, high: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        return None
    return value


def _symbol(schedule: dict) -> str:
    return str(schedule.get("symbol") or "").strip().upper()


def _signature(schedule: dict) -> str:
    threshold = _number(schedule.get("threshold"))
    return f"{schedule.get('kind')}|{_symbol(schedule)}|{threshold if threshold is not None else ''}"


def eligible(room: dict) -> bool:
    """Whether the room's own configuration lets a schedule act at all."""
    schedule = room.get("schedule") or {}
    return not room.get("temporary") and schedule.get("kind") in KINDS


def _blocked(room: dict, now: datetime) -> bool:
    run = room.get("run")
    if run and run.get("status") in BLOCKING:
        return True
    last = _parse(room.get("last_trigger_at"))
    return bool(last and (now - last).total_seconds() < COOLDOWN_SECONDS)


def observe(room: dict) -> dict | None:
    """What the local data says now, for the kinds that need it (None: nothing to look at, or no data yet)."""
    schedule = room.get("schedule") or {}
    kind, symbol = schedule.get("kind"), _symbol(schedule)
    if kind in ("price_above", "price_below"):
        if not symbol or _number(schedule.get("threshold")) is None:
            return None
        found = latest_close(symbol)
        return {"price": found[0], "date": found[1]} if found else None
    if kind == "filing":
        if not symbol:
            return None
        return {"filings": recent_filings(symbol)}
    return None


def decide(room: dict, observed: dict | None, now: datetime) -> tuple[dict, str | None]:
    """The room's next ``_trigger`` state and, when a run is due, a short event line.  Pure: nothing is written here."""
    schedule = room.get("schedule") or {}
    kind = schedule.get("kind")
    current = room.get("_trigger") if isinstance(room.get("_trigger"), dict) else {}
    sig = _signature(schedule)
    state = current if current.get("sig") == sig else None
    held = _blocked(room, now)
    symbol = _symbol(schedule)

    if kind in ("daily", "weekly"):
        bj = now.astimezone(BEIJING)
        hour = _int_in(schedule.get("hour"), 0, 23)
        weekday = _int_in(schedule.get("weekday"), 0, 6) if kind == "weekly" else 0
        if hour is None or weekday is None:
            return current, None
        if kind == "daily":
            key, due = f"d:{bj.date().isoformat()}", bj.hour >= hour
            label = f"每日定时（北京时间 {bj.date().isoformat()}）"
        else:
            iso = bj.isocalendar()
            key, due = f"w:{iso[0]}-{iso[1]:02d}", (bj.weekday(), bj.hour) >= (weekday, hour)
            label = f"每周定时（北京时间 {bj.date().isoformat()}）"
        if state is None:
            return {"sig": sig, "slot": key if due else ""}, None     # enabling mid-slot never fires the slot already under way
        if due and state.get("slot") != key:
            if held:
                return current, None
            return {"sig": sig, "slot": key}, label
        return current, None

    if kind in ("price_above", "price_below"):
        threshold = _number(schedule.get("threshold"))
        price = _number((observed or {}).get("price"))
        if threshold is None or price is None:
            return current, None
        fresh = {"sig": sig, "price": price, "date": (observed or {}).get("date", "")}
        if state is None:
            return fresh, None
        prev = _number(state.get("price"))
        if prev is None:
            return fresh, None
        up = kind == "price_above"
        crossed = prev <= threshold < price if up else prev >= threshold > price
        if crossed:
            if held:
                return current, None       # kept unseen: the crossing is reported once the room is free
            word = "上穿" if up else "下穿"
            return fresh, f"{symbol} 最新收盘价 {price:g} {word} {threshold:g}（前值 {prev:g}）"
        return (current if (prev == price and state.get("date") == fresh["date"]) else fresh), None

    if kind == "filing":
        if observed is None:
            return current, None
        rows = [r for r in observed.get("filings") or [] if r.get("accession")]
        if state is None:
            return {"sig": sig, "seen": [r["accession"] for r in rows][:SEEN_CAP]}, None
        seen = [a for a in state.get("seen") or [] if isinstance(a, str)]
        known = set(seen)
        new = [r for r in rows if r["accession"] not in known]
        if not new:
            return current, None
        if held:
            return current, None
        merged = ([r["accession"] for r in new] + seen)[:SEEN_CAP]
        listing = "、".join(f"{r.get('form', '')}（{r.get('filed_at', '')}）" for r in new[:3])
        more = f" 等 {len(new)} 份" if len(new) > 3 else ""
        return {"sig": sig, "seen": merged}, f"{symbol} 有新披露的 SEC 文件：{listing}{more}"

    return current, None


def instruction_text(room: dict, event: str) -> str:
    schedule = room.get("schedule") or {}
    asked = str(schedule.get("instruction") or "").strip()[:INSTRUCTION_MAX] or DEFAULT_INSTRUCTION
    return f"【自动触发】{event}。\n{asked}\n请聚焦相对上次讨论的变化，并回顾各位此前已表达的观点。"


def members_valid(owner: str, room: dict) -> bool:
    """Every member must still be one of the owner's bots, the host among them, 2..6 in all; nothing else may take part."""
    from . import agent_bots

    members = room.get("members") or []
    ids = [m.get("bot_id") for m in members if isinstance(m, dict)]
    if not 2 <= len(ids) <= 6 or len(set(ids)) != len(ids) or room.get("host_id") not in ids:
        return False
    return all(agent_bots.get_bot(owner, bot_id) for bot_id in ids)


# ---------------------------------------------------------------- the tick

def _one(owner: str, team_id: str, now: datetime, done: dict) -> None:
    try:
        room = store.get(owner, team_id)
    except Exception as exc:  # noqa: BLE001 - a room deleted or unreadable since owners_due
        if hasattr(exc, "code") and hasattr(exc, "status"):     # a TeamError
            return
        raise
    done["checked"] += 1
    status = (room.get("run") or {}).get("status")
    if status in ACTIVE:
        engine.kick(owner, team_id)          # unfinished work from before a restart; the engine drops a duplicate
        done["recovered"] += 1
        return
    if status == "paused" or not eligible(room):
        return
    observed = observe(room)
    state, event = decide(room, observed, now)
    if event is None and state == (room.get("_trigger") or {}):
        return                                # idle: nothing to remember, nothing to write
    if event is not None and not members_valid(owner, room):
        log.info("team %s: schedule held back, a member is no longer available", team_id)
        return
    fired: list[str] = []
    wrote: list[bool] = []
    def change(locked: dict) -> None:
        if not eligible(locked) or (locked.get("run") or {}).get("status") in BLOCKING:
            return
        new_state, new_event = decide(locked, observed, now)
        if new_event is None and new_state == (locked.get("_trigger") or {}):
            return
        if new_event is not None:
            engine.enqueue(locked, instruction_text(locked, new_event), [], [], locked["mode"], locked["rounds"], store.uid())
            locked["last_trigger_at"] = _iso(now)
            fired.append(new_event)
        locked["_trigger"] = new_state
        wrote.append(True)

    store.edit(owner, team_id, change)
    if fired:
        done["triggered"] += 1
        log.info("team %s: auto run started (%s)", team_id, fired[0])
        engine.kick(owner, team_id)           # only after the commit above
    elif wrote:
        done["baselined"] += 1


def tick(now: datetime | None = None) -> dict:
    """One pass over the rooms that need attention; a failing room never stops the others."""
    _bind()
    moment = now or datetime.now(UTC)
    done = {"checked": 0, "recovered": 0, "triggered": 0, "baselined": 0, "errors": 0}
    for owner, team_id in store.owners_due():
        try:
            _one(owner, team_id, moment, done)
        except Exception:  # noqa: BLE001
            done["errors"] += 1
            log.exception("team auto tick failed for room %s", team_id)
    return done
