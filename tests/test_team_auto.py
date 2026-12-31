import copy
from datetime import UTC, datetime, timedelta

import pytest

from app import background, team_auto

OWNER = "owner-1"
ROOM_ID = "11111111-1111-4111-8111-111111111111"
A, B = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


class TeamError(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status


class FakeStore:
    def __init__(self):
        self.rooms = {}
        self.edits = 0
        self.n = 0

    def owners_due(self):
        return [(OWNER, rid) for rid, r in self.rooms.items()
                if (r["schedule"]["kind"] != "off" and not r["temporary"]) or (r["run"] or {}).get("status") in ("queued", "running")]

    def get(self, owner, team_id):
        if team_id not in self.rooms:
            raise TeamError("not_found", 404)
        return copy.deepcopy(self.rooms[team_id])

    def edit(self, owner, team_id, change):
        room = self.get(owner, team_id)
        change(room)                      # an exception leaves the stored room as it was
        self.rooms[team_id] = room
        self.edits += 1
        return copy.deepcopy(room)

    def uid(self):
        self.n += 1
        return f"00000000-0000-4000-8000-{self.n:012d}"


class FakeEngine:
    def __init__(self, store):
        self.store, self.enqueued, self.kicked = store, [], []

    def enqueue(self, room, text, mentions, quote_ids, mode, rounds, request_id, *, automatic=False):
        assert automatic
        self.enqueued.append({"text": text, "mentions": mentions, "quote_ids": quote_ids, "mode": mode, "rounds": rounds, "request_id": request_id})
        room["run"] = {"id": request_id, "status": "queued"}

    def kick(self, owner, team_id):
        # the room must already be committed when the worker is started
        self.kicked.append((owner, team_id, copy.deepcopy(self.store.rooms[team_id]["run"])))


def make_room(**schedule):
    return {"id": ROOM_ID, "name": "组", "topic": "t", "host_id": A, "members": [{"bot_id": A, "role": "主持"}, {"bot_id": B, "role": "风控"}],
            "mode": "debate", "rounds": 2, "temporary": False, "version": 1, "messages": [], "notes": [], "run": None, "last_trigger_at": None,
            "schedule": {"kind": "off", "symbol": "", "threshold": None, "hour": 9, "weekday": 0, "instruction": "", **schedule}}


@pytest.fixture()
def env(monkeypatch):
    store = FakeStore()
    eng = FakeEngine(store)
    monkeypatch.setattr(team_auto, "store", store)
    monkeypatch.setattr(team_auto, "engine", eng)
    monkeypatch.setattr(team_auto, "members_valid", lambda owner, room: True)
    monkeypatch.setattr(team_auto, "latest_close", lambda symbol: None)
    monkeypatch.setattr(team_auto, "recent_filings", lambda symbol: [])
    return store, eng


def bj(day, hour, minute=0):
    """A Beijing wall-clock time as an aware UTC moment."""
    return datetime(2026, 12, day, hour, minute, tzinfo=team_auto.BEIJING).astimezone(UTC)


# ---------------------------------------------------------------- off / temporary / recovery

def test_no_schedule_never_runs_and_writes_nothing(env):
    store, eng = env
    store.rooms[ROOM_ID] = make_room()
    assert team_auto.tick(bj(30, 12))["checked"] == 0
    assert eng.enqueued == [] and eng.kicked == [] and store.edits == 0


def test_temporary_room_never_triggers(env):
    store, eng = env
    room = make_room(kind="daily", hour=1)
    room["temporary"] = True
    store.rooms[ROOM_ID] = room
    team_auto.tick(bj(30, 12))
    team_auto.tick(bj(31, 12))
    assert eng.enqueued == [] and store.edits == 0


def test_queued_and_running_runs_are_kicked_again_and_paused_is_left(env):
    store, eng = env
    for status, kicked in (("queued", 1), ("running", 2), ("paused", 2), ("stopped", 2)):
        room = make_room()
        room["run"] = {"id": "r", "status": status}
        store.rooms[ROOM_ID] = room
        done = team_auto.tick(bj(30, 12))
        assert len(eng.kicked) == kicked
    assert done["errors"] == 0 and store.edits == 0 and eng.enqueued == []


def test_paused_room_with_a_due_schedule_does_not_trigger(env):
    store, eng = env
    room = make_room(kind="daily", hour=9)
    room["_trigger"] = {"sig": "daily||", "slot": "d:2026-12-29"}
    room["run"] = {"id": "r", "status": "paused"}
    store.rooms[ROOM_ID] = room
    team_auto.tick(bj(30, 12))
    assert eng.enqueued == [] and eng.kicked == []


def test_one_broken_room_does_not_stop_the_others(env, monkeypatch):
    store, eng = env
    store.rooms[ROOM_ID] = make_room()
    store.rooms[ROOM_ID]["run"] = {"id": "r", "status": "running"}
    other = "22222222-2222-4222-8222-222222222222"
    store.rooms[other] = copy.deepcopy(store.rooms[ROOM_ID])
    original = eng.kick
    monkeypatch.setattr(eng, "kick", lambda o, t: (_ for _ in ()).throw(RuntimeError("x")) if t == ROOM_ID else original(o, t))
    done = team_auto.tick(bj(30, 12))
    assert done["errors"] == 1 and [k[1] for k in eng.kicked] == [other]


# ---------------------------------------------------------------- daily / weekly

def test_daily_baseline_then_fires_once_per_slot(env):
    store, eng = env
    store.rooms[ROOM_ID] = make_room(kind="daily", hour=9, instruction="关注新增风险")
    team_auto.tick(bj(30, 8))                       # before the hour: only the baseline is stored
    assert eng.enqueued == [] and store.rooms[ROOM_ID]["_trigger"]["slot"] == ""
    edits = store.edits
    team_auto.tick(bj(30, 8, 30))
    assert store.edits == edits                     # idle tick: no write
    team_auto.tick(bj(30, 9, 1))
    assert len(eng.enqueued) == 1
    sent = eng.enqueued[0]
    assert "关注新增风险" in sent["text"] and "每日定时" in sent["text"] and "回顾" in sent["text"]
    assert (sent["mentions"], sent["quote_ids"], sent["mode"], sent["rounds"]) == ([], [], "chat", 1)
    assert len(sent["request_id"]) == 36
    room = store.rooms[ROOM_ID]
    assert room["last_trigger_at"].startswith("2026-12-30T01:01") and room["_trigger"]["slot"] == "d:2026-12-30"
    assert eng.kicked and eng.kicked[0][2]["status"] == "queued"          # kicked after the commit
    room["run"] = {"id": "r", "status": "complete"}
    edits = store.edits
    team_auto.tick(bj(30, 20))
    assert len(eng.enqueued) == 1 and store.edits == edits                # same slot: never twice
    team_auto.tick(bj(31, 9, 30))
    assert len(eng.enqueued) == 2                                         # the next day's slot (cooldown long over)


def test_enabling_after_the_hour_waits_for_the_next_slot(env):
    store, eng = env
    store.rooms[ROOM_ID] = make_room(kind="daily", hour=9)
    team_auto.tick(bj(30, 15))
    assert eng.enqueued == [] and store.rooms[ROOM_ID]["_trigger"]["slot"] == "d:2026-12-30"
    team_auto.tick(bj(31, 9, 5))
    assert len(eng.enqueued) == 1


def test_weekly_fires_from_chosen_weekday_and_hour_once_a_week(env):
    store, eng = env
    # 2026-12-30 is a Wednesday (weekday 2); the room wants Friday (4) 10:00
    store.rooms[ROOM_ID] = make_room(kind="weekly", weekday=4, hour=10)
    team_auto.tick(bj(30, 12))                      # Wed: not due, baseline
    team_auto.tick(bj(31, 12))                      # Thu: not due
    assert eng.enqueued == []
    team_auto.tick(datetime(2027, 1, 1, 1, 0, tzinfo=team_auto.BEIJING).astimezone(UTC))     # Fri 01:00, before the hour
    assert eng.enqueued == []
    friday_11 = datetime(2027, 1, 1, 11, 0, tzinfo=team_auto.BEIJING).astimezone(UTC)
    team_auto.tick(friday_11)
    assert len(eng.enqueued) == 1 and "每周定时" in eng.enqueued[0]["text"]
    store.rooms[ROOM_ID]["run"] = None
    team_auto.tick(friday_11 + timedelta(days=1))   # Sat: same week
    assert len(eng.enqueued) == 1
    team_auto.tick(friday_11 + timedelta(days=7))   # next Friday
    assert len(eng.enqueued) == 2


def test_cooldown_holds_a_slot_back_without_losing_it(env):
    store, eng = env
    room = make_room(kind="daily", hour=9)
    room["_trigger"] = {"sig": "daily||", "slot": "d:2026-12-29"}
    room["last_trigger_at"] = team_auto._iso(bj(30, 9, 0) - timedelta(minutes=2))
    store.rooms[ROOM_ID] = room
    team_auto.tick(bj(30, 9, 0))
    assert eng.enqueued == []
    team_auto.tick(bj(30, 9, 0) + timedelta(seconds=team_auto.COOLDOWN_SECONDS))
    assert len(eng.enqueued) == 1


def test_a_changed_member_list_holds_the_trigger_back(env, monkeypatch):
    store, eng = env
    room = make_room(kind="daily", hour=9)
    room["_trigger"] = {"sig": "daily||", "slot": "d:2026-12-29"}
    store.rooms[ROOM_ID] = room
    monkeypatch.setattr(team_auto, "members_valid", lambda owner, r: False)
    team_auto.tick(bj(30, 10))
    assert eng.enqueued == [] and store.rooms[ROOM_ID]["_trigger"]["slot"] == "d:2026-12-29"
    monkeypatch.setattr(team_auto, "members_valid", lambda owner, r: True)
    team_auto.tick(bj(30, 10, 1))
    assert len(eng.enqueued) == 1


def test_members_valid_checks_the_owners_bots(monkeypatch):
    from app import agent_bots
    present = {A, B}
    monkeypatch.setattr(agent_bots, "get_bot", lambda owner, bot_id: {"id": bot_id} if bot_id in present else None)
    room = make_room()
    assert team_auto.members_valid(OWNER, room)
    present.discard(B)
    assert not team_auto.members_valid(OWNER, room)
    present.add(B)
    room["host_id"] = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    assert not team_auto.members_valid(OWNER, room)
    room["host_id"], room["members"] = A, room["members"][:1]
    assert not team_auto.members_valid(OWNER, room)


# ---------------------------------------------------------------- price

def test_price_crossing_needs_a_baseline_and_fires_once(env, monkeypatch):
    store, eng = env
    prices = {"v": (95.0, "2026-12-29")}
    monkeypatch.setattr(team_auto, "latest_close", lambda symbol: prices["v"])
    store.rooms[ROOM_ID] = make_room(kind="price_above", symbol="aapl", threshold=100, instruction="看估值")
    team_auto.tick(bj(30, 10))                      # baseline below the line
    assert eng.enqueued == [] and store.rooms[ROOM_ID]["_trigger"]["price"] == 95.0
    edits = store.edits
    team_auto.tick(bj(30, 10, 1))
    assert store.edits == edits                     # same bar: no write
    prices["v"] = (101.0, "2026-12-30")
    team_auto.tick(bj(30, 10, 2))
    assert len(eng.enqueued) == 1 and "AAPL" in eng.enqueued[0]["text"] and "上穿" in eng.enqueued[0]["text"] and "看估值" in eng.enqueued[0]["text"]
    store.rooms[ROOM_ID]["run"] = None
    prices["v"] = (103.0, "2026-12-31")
    team_auto.tick(bj(30, 12))
    assert len(eng.enqueued) == 1                   # still above: no new crossing
    prices["v"] = (99.0, "2027-01-04")
    team_auto.tick(bj(30, 13))
    prices["v"] = (100.5, "2027-01-05")
    team_auto.tick(bj(30, 14))
    assert len(eng.enqueued) == 2                   # fell back, crossed again


def test_price_already_beyond_the_line_when_enabled_does_not_fire(env, monkeypatch):
    store, eng = env
    monkeypatch.setattr(team_auto, "latest_close", lambda symbol: (120.0, "2026-12-29"))
    store.rooms[ROOM_ID] = make_room(kind="price_above", symbol="AAPL", threshold=100)
    team_auto.tick(bj(30, 10))
    team_auto.tick(bj(30, 11))
    assert eng.enqueued == []


def test_price_below_and_missing_data(env, monkeypatch):
    store, eng = env
    prices = {"v": None}
    monkeypatch.setattr(team_auto, "latest_close", lambda symbol: prices["v"])
    store.rooms[ROOM_ID] = make_room(kind="price_below", symbol="MSFT", threshold=300)
    team_auto.tick(bj(30, 10))
    assert store.rooms[ROOM_ID].get("_trigger") in (None, {}) and store.edits == 0     # no local data: nothing to baseline
    prices["v"] = (305.0, "2026-12-29")
    team_auto.tick(bj(30, 10, 1))
    prices["v"] = (299.0, "2026-12-30")
    team_auto.tick(bj(30, 10, 2))
    assert len(eng.enqueued) == 1 and "下穿" in eng.enqueued[0]["text"]


def test_a_crossing_during_a_run_is_reported_when_the_room_is_free(env, monkeypatch):
    store, eng = env
    prices = {"v": (95.0, "2026-12-29")}
    monkeypatch.setattr(team_auto, "latest_close", lambda symbol: prices["v"])
    store.rooms[ROOM_ID] = make_room(kind="price_above", symbol="AAPL", threshold=100)
    team_auto.tick(bj(30, 10))
    prices["v"] = (101.0, "2026-12-30")
    store.rooms[ROOM_ID]["run"] = {"id": "r", "status": "paused"}
    team_auto.tick(bj(30, 11))
    assert eng.enqueued == []
    store.rooms[ROOM_ID]["run"] = {"id": "r", "status": "complete"}
    team_auto.tick(bj(30, 12))
    assert len(eng.enqueued) == 1


def test_invalid_threshold_never_fires(env, monkeypatch):
    store, eng = env
    monkeypatch.setattr(team_auto, "latest_close", lambda symbol: (101.0, "2026-12-30"))
    store.rooms[ROOM_ID] = make_room(kind="price_above", symbol="AAPL", threshold=None)
    team_auto.tick(bj(30, 10))
    assert eng.enqueued == [] and store.edits == 0


# ---------------------------------------------------------------- filings

def filing(accession, form="8-K", filed="2026-12-29"):
    return {"accession": accession, "form": form, "filed_at": filed}


def test_filing_trigger_uses_a_baseline_and_dedupes(env, monkeypatch):
    store, eng = env
    rows = {"v": [filing("old-1"), filing("old-2", "10-Q")]}
    monkeypatch.setattr(team_auto, "recent_filings", lambda symbol: rows["v"])
    store.rooms[ROOM_ID] = make_room(kind="filing", symbol="aapl")
    team_auto.tick(bj(30, 10))
    assert eng.enqueued == [] and store.rooms[ROOM_ID]["_trigger"]["seen"] == ["old-1", "old-2"]
    edits = store.edits
    team_auto.tick(bj(30, 10, 1))
    assert store.edits == edits
    rows["v"] = [filing("new-1", "10-K", "2026-12-30")] + rows["v"]
    team_auto.tick(bj(30, 10, 2))
    assert len(eng.enqueued) == 1 and "AAPL" in eng.enqueued[0]["text"] and "10-K" in eng.enqueued[0]["text"]
    assert store.rooms[ROOM_ID]["_trigger"]["seen"][0] == "new-1"
    store.rooms[ROOM_ID]["run"] = None
    team_auto.tick(bj(30, 12))
    assert len(eng.enqueued) == 1                   # the same filing never fires twice


def test_filing_during_cooldown_is_kept_unseen(env, monkeypatch):
    store, eng = env
    rows = {"v": [filing("old-1")]}
    monkeypatch.setattr(team_auto, "recent_filings", lambda symbol: rows["v"])
    store.rooms[ROOM_ID] = make_room(kind="filing", symbol="AAPL")
    store.rooms[ROOM_ID]["last_trigger_at"] = team_auto._iso(bj(30, 10))
    team_auto.tick(bj(30, 10, 1))
    rows["v"] = [filing("new-1")] + rows["v"]
    team_auto.tick(bj(30, 10, 2))
    assert eng.enqueued == []
    team_auto.tick(bj(30, 10, 30))
    assert len(eng.enqueued) == 1


def test_changing_the_schedule_rebaselines(env, monkeypatch):
    store, eng = env
    rows = {"v": [filing("a")]}
    monkeypatch.setattr(team_auto, "recent_filings", lambda symbol: rows["v"])
    store.rooms[ROOM_ID] = make_room(kind="filing", symbol="AAPL")
    team_auto.tick(bj(30, 10))
    store.rooms[ROOM_ID]["schedule"]["symbol"] = "MSFT"        # a stale state from another symbol is not trusted
    rows["v"] = [filing("m-1"), filing("m-2")]
    team_auto.tick(bj(30, 10, 1))
    assert eng.enqueued == [] and store.rooms[ROOM_ID]["_trigger"]["seen"] == ["m-1", "m-2"]


def test_the_edit_decides_again_under_the_lock(env, monkeypatch):
    store, eng = env
    room = make_room(kind="daily", hour=9)
    room["_trigger"] = {"sig": "daily||", "slot": "d:2026-12-29"}
    store.rooms[ROOM_ID] = room
    real_edit = store.edit

    def racing_edit(owner, team_id, change):
        store.rooms[team_id]["run"] = {"id": "x", "status": "running"}     # a user message started a run in between
        return real_edit(owner, team_id, change)

    monkeypatch.setattr(store, "edit", racing_edit)
    team_auto.tick(bj(30, 10))
    assert eng.enqueued == [] and eng.kicked == []


# ---------------------------------------------------------------- background wiring

def test_the_loop_is_registered_and_calls_the_tick(monkeypatch):
    assert ("team-auto", 60, background.run_team_auto) in background.LOOPS
    calls = []
    monkeypatch.setattr(team_auto, "tick", lambda: calls.append(1) or {"triggered": 0, "recovered": 0, "errors": 0})
    background.run_team_auto()
    assert calls == [1]
