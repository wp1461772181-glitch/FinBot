import hashlib
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import team_api, team_store as store
from app.database import Base, engine as db_engine

BASE = "/agent-chat/teams"


def _person():
    credential = f"owner-{uuid.uuid4().hex}"
    return {"hash": hashlib.sha256(credential.encode()).hexdigest(), "headers": {"X-Chat-Session": credential}, "bots": []}


def _bots(person, count=3):
    ids = [str(uuid.uuid4()) for _ in range(count)]
    person["bots"].extend(ids)
    return ids


class Spy:
    """Stands in for the engine: records the calls and does the smallest honest mutation, so the API is tested on its own."""

    def __init__(self):
        self.kicks, self.enqueued, self.controlled = [], [], []
        self.fail_enqueue = None
        self.fail_kick = False

    def kick(self, owner, team_id):
        self.kicks.append((owner, team_id))
        if self.fail_kick:
            raise RuntimeError("worker down")

    def enqueue(self, room, text, mentions, quote_ids, mode, rounds, request_id):
        if self.fail_enqueue:
            room["messages"].append(store.blank_message("user", "half-written"))     # must be rolled back with the error
            raise self.fail_enqueue
        self.enqueued.append((text, mentions, quote_ids, mode, rounds, request_id))
        message = store.blank_message("user", text, mentions=mentions, quote_ids=quote_ids)
        room["messages"].append(message)
        stamp = store.now()
        room["run"] = {"id": store.uid(), "status": "queued", "mode": mode, "rounds": rounds, "round": 0, "question": text, "targets": [],
                       "tasks": [{"id": store.uid(), "bot_id": mentions[0] if mentions else room["host_id"], "round": 1, "assignment": "",
                                  "status": "failed", "error": "x"}],
                       "created_at": stamp, "updated_at": stamp, "error": "", "calls": 0, "_secret": "engine-only"}

    def control(self, room, action, run_id, task_id=None, bot_id=None):
        self.controlled.append((action, run_id, task_id, bot_id))
        room["run"]["status"] = {"pause": "paused", "resume": "running", "stop": "stopped"}.get(action, "queued")


@pytest.fixture()
def spy(monkeypatch):
    spy = Spy()
    monkeypatch.setattr(team_api.engine, "kick", spy.kick)
    monkeypatch.setattr(team_api.engine, "enqueue", spy.enqueue)
    monkeypatch.setattr(team_api.engine, "control", spy.control)
    return spy


@pytest.fixture()
def people():
    return []


@pytest.fixture()
def api(monkeypatch, spy, people):
    Base.metadata.create_all(bind=db_engine)
    monkeypatch.setattr("app.agent_chat_identity.owner_credential_matches", lambda value: str(value).startswith("owner-"))
    monkeypatch.setattr(team_api.agent_bots, "get_bot",
                        lambda owner, bot_id: {"id": str(bot_id)} if any(p["hash"] == owner and str(bot_id) in p["bots"] for p in people) else None)
    app = FastAPI()
    app.include_router(team_api.router)
    return TestClient(app)


@pytest.fixture()
def owner(people):
    person = _person()
    people.append(person)
    return person


@pytest.fixture()
def other(people):
    person = _person()
    people.append(person)
    return person


def _config(bot_ids, **change):
    config = {"name": "半导体投研群", "topic": "英伟达与台积电", "host_id": bot_ids[0],
              "members": [{"bot_id": b, "role": f"角色{n}"} for n, b in enumerate(bot_ids)], "mode": "host", "rounds": 2, "temporary": False,
              "schedule": {"kind": "off", "symbol": "", "threshold": None, "hour": 9, "weekday": 0, "instruction": ""}}
    config.update(change)
    return config


def _make(api, person, **change):
    bot_ids = person["bots"][:3] or _bots(person)
    got = api.post(BASE, json=_config(bot_ids, **change), headers=person["headers"])
    assert got.status_code == 200, got.text
    return got.json()


def _ask(api, person, room, text="NVDA 怎么看？", **change):
    body = {"text": text, "mentions": [], "quote_ids": [], "mode": "host", "rounds": 2, "request_id": str(uuid.uuid4())}
    body.update(change)
    return api.post(f"{BASE}/{room['id']}/messages", json=body, headers=person["headers"])


def _private_keys(value):
    if isinstance(value, dict):
        return [k for k in value if k.startswith("_")] + [x for v in value.values() for x in _private_keys(v)]
    if isinstance(value, list):
        return [x for v in value for x in _private_keys(v)]
    return []


def test_owner_only_and_no_store(api, owner):
    team = str(uuid.uuid4())
    calls = [("get", BASE, None), ("post", BASE, {}), ("get", f"{BASE}/{team}", None), ("patch", f"{BASE}/{team}", {}),
             ("post", f"{BASE}/{team}/messages", {}), ("post", f"{BASE}/{team}/control", {}), ("post", f"{BASE}/{team}/notes", {}),
             ("delete", f"{BASE}/{team}/notes/{uuid.uuid4()}", None)]
    for method, url, body in calls:
        for headers in ({}, {"X-Chat-Session": "guest-1"}):
            got = api.request(method, url, json=body, headers=headers)
            assert got.status_code == 403, (method, url)
            assert got.headers["cache-control"] == "no-store"
    room = _make(api, owner)
    assert api.get(BASE, headers=owner["headers"]).headers["cache-control"] == "no-store"
    assert api.get(f"{BASE}/{room['id']}", headers=owner["headers"]).headers["cache-control"] == "no-store"
    missing = api.get(f"{BASE}/{team}", headers=owner["headers"])
    assert missing.status_code == 404 and missing.headers["cache-control"] == "no-store"


def test_create_get_list_and_public_shape(api, owner):
    room = _make(api, owner)
    assert (room["name"], room["topic"], room["mode"], room["rounds"], room["temporary"]) == ("半导体投研群", "英伟达与台积电", "host", 2, False)
    assert room["schedule"]["kind"] == "off" and room["messages"] == [] and room["notes"] == [] and room["run"] is None
    assert room["host_id"] == owner["bots"][0] and [m["bot_id"] for m in room["members"]] == owner["bots"]
    assert uuid.UUID(room["id"]) and room["last_trigger_at"] is None and "owner" not in room and "owner_hash" not in room
    assert _private_keys(room) == []
    assert api.get(f"{BASE}/{room['id']}", headers=owner["headers"]).json()["id"] == room["id"]

    listed = api.get(BASE, headers=owner["headers"]).json()
    assert [t["id"] for t in listed["teams"]] == [room["id"]]
    assert listed["teams"][0]["messages"] == [] and listed["teams"][0]["notes"] == []


def test_defaults_when_optional_fields_are_left_out(api, owner):
    ids = _bots(owner, 2)
    body = {"name": "最小群", "host_id": ids[0], "members": [{"bot_id": ids[0], "role": "主持"}, {"bot_id": ids[1]}]}
    got = api.post(BASE, json=body, headers=owner["headers"])
    assert got.status_code == 200
    room = got.json()
    assert (room["topic"], room["mode"], room["rounds"], room["temporary"], room["schedule"]["kind"]) == ("", "chat", 2, False, "off")
    assert room["members"][1]["role"] == ""


def test_other_owner_cannot_reach_a_team_and_gets_the_same_answer_as_a_missing_one(api, owner, other, spy):
    room = _make(api, owner)
    _bots(other)
    for method, suffix, body in (("get", "", None), ("patch", "", {**_config(other["bots"]), "version": room["version"]}),
                                 ("post", "/messages", {"text": "x", "mentions": [], "quote_ids": [], "mode": "host", "rounds": 1,
                                                        "request_id": str(uuid.uuid4())}),
                                 ("post", "/control", {"action": "stop", "run_id": str(uuid.uuid4())}),
                                 ("post", "/notes", {"text": "x", "symbol": "", "message_id": None}),
                                 ("delete", f"/notes/{uuid.uuid4()}", None)):
        theirs = api.request(method, f"{BASE}/{room['id']}{suffix}", json=body, headers=other["headers"])
        nothing = api.request(method, f"{BASE}/{uuid.uuid4()}{suffix}", json=body, headers=other["headers"])
        assert theirs.status_code == nothing.status_code == 404, (method, suffix)
        assert theirs.json() == nothing.json()
    assert api.get(BASE, headers=other["headers"]).json() == {"teams": []}
    assert spy.kicks == [] and spy.enqueued == []


@pytest.mark.parametrize("change", [
    {"name": ""}, {"name": "  "}, {"name": "x" * 61}, {"topic": "x" * 1001}, {"mode": "chaos"}, {"rounds": 0}, {"rounds": 4}, {"rounds": True},
    {"temporary": "yes"}, {"extra": 1}, {"schedule": {"kind": "weekly", "instruction": ""}}, {"schedule": {"kind": "monthly"}},
    {"schedule": {"kind": "daily", "instruction": "看盘", "hour": 24}}, {"schedule": {"kind": "weekly", "instruction": "看盘", "weekday": 7}},
    {"schedule": {"kind": "filing", "symbol": "不是代码", "instruction": "看披露"}}, {"schedule": {"kind": "filing", "instruction": "看披露"}},
    {"schedule": {"kind": "price_above", "symbol": "NVDA", "threshold": 0, "instruction": "看价"}},
    {"schedule": {"kind": "price_below", "symbol": "NVDA", "threshold": -3, "instruction": "看价"}},
    {"schedule": {"kind": "price_below", "symbol": "NVDA", "instruction": "看价"}},
    {"schedule": {"kind": "daily", "instruction": "看盘", "extra": 1}},
    {"temporary": True, "schedule": {"kind": "daily", "instruction": "看盘"}},
])
def test_invalid_config_is_refused(api, owner, change):
    ids = _bots(owner)
    got = api.post(BASE, json=_config(ids, **change), headers=owner["headers"])
    assert got.status_code == 422
    assert api.get(BASE, headers=owner["headers"]).json() == {"teams": []}


def test_member_rules(api, owner, other):
    ids = _bots(owner, 7)
    foreign = _bots(other, 1)[0]
    cases = {
        "one member": _config(ids[:1]),
        "seven members": _config(ids[:7]),
        "duplicate": _config(ids[:2], members=[{"bot_id": ids[0], "role": "a"}, {"bot_id": ids[0].upper(), "role": "b"}]),
        "host outside": _config(ids[:2], host_id=ids[2]),
        "bad host": _config(ids[:2], host_id="nope"),
        "bad id": _config(ids[:2], members=[{"bot_id": ids[0], "role": ""}, {"bot_id": "nope", "role": ""}]),
        "long role": _config(ids[:2], members=[{"bot_id": ids[0], "role": "x" * 241}, {"bot_id": ids[1], "role": ""}]),
        "extra member key": _config(ids[:2], members=[{"bot_id": ids[0], "role": "", "x": 1}, {"bot_id": ids[1], "role": ""}]),
    }
    for label, config in cases.items():
        assert api.post(BASE, json=config, headers=owner["headers"]).status_code == 422, label
    mixed = api.post(BASE, json=_config([ids[0], foreign]), headers=owner["headers"])
    gone = api.post(BASE, json=_config([ids[0], str(uuid.uuid4())]), headers=owner["headers"])
    assert mixed.status_code == gone.status_code == 422 and mixed.json() == gone.json()      # someone else's bot looks like a missing one
    six = api.post(BASE, json=_config(ids[:6]), headers=owner["headers"])
    assert six.status_code == 200 and len(six.json()["members"]) == 6
    upper = api.post(BASE, json=_config(ids[:2], host_id=ids[0].upper(), members=[{"bot_id": b.upper(), "role": ""} for b in ids[:2]]),
                     headers=owner["headers"])
    assert upper.status_code == 200 and upper.json()["host_id"] == ids[0]                  # ids are stored canonical


def test_schedule_normalised_and_event_symbol_validated(api, owner):
    room = _make(api, owner, schedule={"kind": "price_below", "symbol": " brk-b ", "threshold": 400.5, "hour": 22, "weekday": 3,
                                       "instruction": " 跌破就复盘 "})
    assert room["schedule"] == {"kind": "price_below", "symbol": "BRK.B", "threshold": 400.5, "hour": 22, "weekday": 3, "instruction": "跌破就复盘"}
    daily = _make(api, owner, schedule={"kind": "daily", "symbol": "junk", "threshold": 5, "instruction": "每日复盘"})
    assert daily["schedule"]["symbol"] == "" and daily["schedule"]["threshold"] is None
    off = _make(api, owner, schedule={"kind": "off", "symbol": "junk", "threshold": 5, "instruction": ""})
    assert off["schedule"]["symbol"] == "" and off["schedule"]["threshold"] is None


def test_patch_updates_bumps_version_and_guards_stale(api, owner):
    room = _make(api, owner)
    body = {**_config(owner["bots"], name="改名后", mode="debate", rounds=3), "version": room["version"]}
    got = api.patch(f"{BASE}/{room['id']}", json=body, headers=owner["headers"])
    assert got.status_code == 200
    changed = got.json()
    assert (changed["name"], changed["mode"], changed["rounds"]) == ("改名后", "debate", 3) and changed["version"] > room["version"]
    assert changed["id"] == room["id"] and changed["created_at"] == room["created_at"]
    stale = api.patch(f"{BASE}/{room['id']}", json=body, headers=owner["headers"])
    assert stale.status_code == 409 and stale.json()["detail"] == "stale_version"
    assert api.get(f"{BASE}/{room['id']}", headers=owner["headers"]).json()["name"] == "改名后"
    for bad in ({k: v for k, v in body.items() if k != "version"}, {**body, "version": -1}, {**body, "version": "1"}, {**body, "id": room["id"]}):
        assert api.patch(f"{BASE}/{room['id']}", json=bad, headers=owner["headers"]).status_code == 422
    foreign = _bots(_person(), 2)
    swapped = {**_config(foreign), "version": changed["version"]}
    assert api.patch(f"{BASE}/{room['id']}", json=swapped, headers=owner["headers"]).status_code == 422


def test_patch_members_and_promoting_a_temporary_room(api, owner):
    ids = _bots(owner, 4)
    room = _make(api, owner, temporary=True)
    assert room["temporary"] is True
    body = {**_config(ids[1:4], temporary=False, schedule={"kind": "weekly", "weekday": 4, "hour": 8, "instruction": "周报"}),
            "version": room["version"]}
    got = api.patch(f"{BASE}/{room['id']}", json=body, headers=owner["headers"]).json()
    assert got["temporary"] is False and got["host_id"] == ids[1] and [m["bot_id"] for m in got["members"]] == ids[1:4]
    assert got["schedule"]["kind"] == "weekly"


def test_schedule_change_clears_trigger_state_but_other_edits_keep_it(api, owner):
    schedule = {"kind": "daily", "symbol": "", "threshold": None, "hour": 9, "weekday": 0, "instruction": "每日复盘"}
    room = _make(api, owner, schedule=schedule)

    def seed(room_state):
        room_state["_trigger"] = {"day": "2026-12-29"}
        room_state["last_trigger_at"] = store.now()

    store.edit(owner["hash"], room["id"], seed)
    current = api.get(f"{BASE}/{room['id']}", headers=owner["headers"]).json()
    assert current["last_trigger_at"] and _private_keys(current) == []

    renamed = api.patch(f"{BASE}/{room['id']}", json={**_config(owner["bots"], name="只改名", schedule=schedule), "version": current["version"]},
                        headers=owner["headers"]).json()
    assert renamed["last_trigger_at"] == current["last_trigger_at"]
    assert store.get(owner["hash"], room["id"])["_trigger"] == {"day": "2026-12-29"}

    moved = {**schedule, "hour": 10}
    after = api.patch(f"{BASE}/{room['id']}", json={**_config(owner["bots"], schedule=moved), "version": renamed["version"]},
                      headers=owner["headers"]).json()
    assert after["schedule"]["hour"] == 10 and after["last_trigger_at"] is None
    assert store.get(owner["hash"], room["id"])["_trigger"] == {}


def test_message_enqueues_commits_then_kicks_and_hides_private_state(api, owner, spy):
    room = _make(api, owner)
    request_id = str(uuid.uuid4())
    got = _ask(api, owner, room, "  NVDA 怎么看？  ", mentions=[owner["bots"][1].upper()], mode="parallel", rounds=3, request_id=request_id)
    assert got.status_code == 200
    body = got.json()
    assert spy.enqueued == [("NVDA 怎么看？", [owner["bots"][1]], [], "chat", 1, request_id)]
    assert spy.kicks == [(owner["hash"], room["id"])]
    assert body["run"]["status"] == "queued" and body["messages"][0]["text"] == "NVDA 怎么看？" and _private_keys(body) == []
    assert store.get(owner["hash"], room["id"])["run"]["_secret"] == "engine-only"       # kept on the server, never sent
    assert api.get(f"{BASE}/{room['id']}", headers=owner["headers"]).json()["messages"][0]["mentions"] == [owner["bots"][1]]
    assert [t["run"]["status"] for t in api.get(BASE, headers=owner["headers"]).json()["teams"]] == ["queued"]


def test_message_quotes_must_be_in_this_room(api, owner, spy):
    room, second = _make(api, owner), _make(api, owner)
    first = _ask(api, owner, room, "第一问").json()
    quote = first["messages"][0]["id"]
    spy.kicks.clear()
    other_room_quote = _ask(api, owner, second, "引用别处", quote_ids=[quote])
    assert other_room_quote.status_code == 404 and other_room_quote.json()["detail"] == "quote_not_found"
    assert spy.kicks == [] and api.get(f"{BASE}/{second['id']}", headers=owner["headers"]).json()["messages"] == []
    ok = _ask(api, owner, room, "引用本群", quote_ids=[quote, quote])
    assert ok.status_code == 200 and spy.enqueued[-1][2] == [quote]


@pytest.mark.parametrize("change", [
    {"text": ""}, {"text": "   "}, {"text": "x" * 6001}, {"mode": "chaos"}, {"rounds": 0}, {"rounds": 4}, {"rounds": 1.5},
    {"request_id": "not-a-uuid"}, {"mentions": ["not-a-uuid"]}, {"quote_ids": ["not-a-uuid"]}, {"quote_ids": [str(uuid.uuid4()) for _ in range(11)]},
    {"mentions": [str(uuid.uuid4()) for _ in range(7)]}, {"extra": 1},
])
def test_invalid_message_is_refused(api, owner, spy, change):
    room = _make(api, owner)
    assert _ask(api, owner, room, **change).status_code == 422
    assert spy.enqueued == [] and spy.kicks == []


def test_message_longest_text_and_missing_fields(api, owner, spy):
    room = _make(api, owner)
    assert _ask(api, owner, room, "字" * 6000).status_code == 200
    body = {"text": "hi", "mentions": [], "quote_ids": [], "mode": "host", "rounds": 1, "request_id": str(uuid.uuid4())}
    for key in ("text", "request_id"):
        partial = {k: v for k, v in body.items() if k != key}
        assert api.post(f"{BASE}/{room['id']}/messages", json=partial, headers=owner["headers"]).status_code == 422
    for key in ("mode", "rounds"):                           # optional: a plain message is a chat with the default rounds
        partial = {k: v for k, v in body.items() if k != key}
        assert api.post(f"{BASE}/{room['id']}/messages", json=partial, headers=owner["headers"]).status_code == 200


def test_mentions_must_be_members(api, owner, spy):
    ids = _bots(owner, 4)
    room = _make(api, owner)
    got = _ask(api, owner, room, mentions=[ids[3]])
    assert got.status_code == 422 and got.json()["detail"] == "mention_not_member"
    members = owner["bots"][:3]
    assert _ask(api, owner, room, mentions=members).status_code == 200
    assert spy.enqueued[-1][1] == members and len(spy.kicks) == 1


def test_membership_is_revalidated_before_enqueue(api, owner, spy):
    room = _make(api, owner)
    owner["bots"].remove(owner["bots"][2])                    # the bot was deleted after the room was made
    got = _ask(api, owner, room)
    assert got.status_code == 409 and got.json()["detail"] == "member_bot_unavailable"
    assert spy.enqueued == [] and spy.kicks == []


def test_engine_error_rolls_back_and_does_not_kick(api, owner, spy):
    room = _make(api, owner)
    spy.fail_enqueue = store.TeamError("run_active_limit", 409)
    got = _ask(api, owner, room)
    assert got.status_code == 409 and got.json()["detail"] == "run_active_limit"
    assert spy.kicks == []
    assert api.get(f"{BASE}/{room['id']}", headers=owner["headers"]).json()["messages"] == []


def test_a_failed_kick_does_not_fail_the_committed_request(api, owner, spy):
    room = _make(api, owner)
    spy.fail_kick = True
    got = _ask(api, owner, room)
    assert got.status_code == 200 and got.json()["run"]["status"] == "queued"
    assert len(spy.kicks) == 1


def test_config_cannot_change_while_a_run_is_active_or_paused(api, owner, spy):
    room = _make(api, owner)
    active = _ask(api, owner, room).json()
    run_id = active["run"]["id"]

    def patch(version):
        return api.patch(f"{BASE}/{room['id']}", json={**_config(owner["bots"], name="换个名字"), "version": version},
                         headers=owner["headers"])

    refused = patch(active["version"])
    assert refused.status_code == 409 and refused.json()["detail"] == "team_busy"
    paused = api.post(f"{BASE}/{room['id']}/control", json={"action": "pause", "run_id": run_id}, headers=owner["headers"]).json()
    assert paused["run"]["status"] == "paused" and patch(paused["version"]).json()["detail"] == "team_busy"
    stopped = api.post(f"{BASE}/{room['id']}/control", json={"action": "stop", "run_id": run_id}, headers=owner["headers"]).json()
    done = patch(stopped["version"])
    assert done.status_code == 200 and done.json()["name"] == "换个名字"


def test_control_checks_run_task_and_bot_then_kicks(api, owner, spy):
    room = _make(api, owner)
    active = _ask(api, owner, room).json()
    run = active["run"]
    url = f"{BASE}/{room['id']}/control"
    spy.kicks.clear()

    wrong_run = api.post(url, json={"action": "stop", "run_id": str(uuid.uuid4())}, headers=owner["headers"])
    assert wrong_run.status_code == 404 and wrong_run.json()["detail"] == "run_not_found"
    no_task = api.post(url, json={"action": "retry", "run_id": run["id"], "task_id": str(uuid.uuid4())}, headers=owner["headers"])
    assert no_task.status_code == 404 and no_task.json()["detail"] == "task_not_found"
    stranger = api.post(url, json={"action": "retry", "run_id": run["id"], "task_id": run["tasks"][0]["id"], "bot_id": str(uuid.uuid4())},
                        headers=owner["headers"])
    assert stranger.status_code == 422 and stranger.json()["detail"] == "bot_not_member"
    for bad in ({"action": "delete", "run_id": run["id"]}, {"action": "stop"}, {"action": "stop", "run_id": "nope"},
                {"action": "stop", "run_id": run["id"], "extra": 1}):
        assert api.post(url, json=bad, headers=owner["headers"]).status_code == 422
    assert spy.controlled == [] and spy.kicks == []

    got = api.post(url, json={"action": "retry", "run_id": run["id"], "task_id": run["tasks"][0]["id"], "bot_id": owner["bots"][2].upper()},
                   headers=owner["headers"])
    assert got.status_code == 200 and _private_keys(got.json()) == []
    assert spy.controlled == [("retry", run["id"], run["tasks"][0]["id"], owner["bots"][2])]
    assert spy.kicks == [(owner["hash"], room["id"])]
    assert api.post(url, json={"action": "summarize", "run_id": run["id"]}, headers=owner["headers"]).status_code == 200
    assert spy.controlled[-1] == ("summarize", run["id"], None, None)


def test_control_that_calls_models_checks_the_bots_still_exist(api, owner, spy):
    room = _make(api, owner)
    run = _ask(api, owner, room).json()["run"]
    spy.kicks.clear()
    owner["bots"].remove(owner["bots"][1])
    for action in ("resume", "retry", "summarize"):
        got = api.post(f"{BASE}/{room['id']}/control", json={"action": action, "run_id": run["id"]}, headers=owner["headers"])
        assert got.status_code == 409, action
    assert api.post(f"{BASE}/{room['id']}/control", json={"action": "stop", "run_id": run["id"]}, headers=owner["headers"]).status_code == 200
    assert [c[0] for c in spy.controlled] == ["stop"]


def test_notes_add_and_delete(api, owner):
    room = _make(api, owner)
    asked = _ask(api, owner, room, "记一下").json()
    message_id = asked["messages"][0]["id"]
    url = f"{BASE}/{room['id']}/notes"

    first = api.post(url, json={"text": " 先看估值 ", "symbol": "brk-b", "message_id": message_id}, headers=owner["headers"])
    assert first.status_code == 200
    note = first.json()["notes"][0]
    assert (note["text"], note["symbol"], note["message_id"]) == ("先看估值", "BRK.B", message_id)
    assert uuid.UUID(note["id"]) and note["created_at"].endswith(("Z", "+00:00"))
    second = api.post(url, json={"text": "无标的", "symbol": "", "message_id": None}, headers=owner["headers"]).json()
    assert [n["text"] for n in second["notes"]] == ["先看估值", "无标的"] and second["notes"][1]["symbol"] == ""
    bare = api.post(url, json={"text": "只有文字"}, headers=owner["headers"]).json()
    assert bare["notes"][2]["message_id"] is None

    gone = api.delete(f"{url}/{note['id']}", headers=owner["headers"]).json()
    assert [n["text"] for n in gone["notes"]] == ["无标的", "只有文字"]
    again = api.delete(f"{url}/{note['id']}", headers=owner["headers"])
    assert again.status_code == 200 and len(again.json()["notes"]) == 2
    assert api.delete(f"{url}/not-a-uuid", headers=owner["headers"]).status_code == 422
    assert len(api.get(f"{BASE}/{room['id']}", headers=owner["headers"]).json()["messages"]) == 1       # notes never touch the discussion


@pytest.mark.parametrize("change", [{"text": ""}, {"text": "  "}, {"text": "x" * 3001}, {"symbol": "不是代码"}, {"symbol": "TOOLONGSYMBOL"},
                                    {"symbol": "A" * 21}, {"message_id": "nope"}, {"extra": 1}])
def test_invalid_note_is_refused(api, owner, change):
    room = _make(api, owner)
    body = {"text": "笔记", "symbol": "", "message_id": None, **change}
    assert api.post(f"{BASE}/{room['id']}/notes", json=body, headers=owner["headers"]).status_code == 422
    assert api.get(f"{BASE}/{room['id']}", headers=owner["headers"]).json()["notes"] == []


def test_note_must_point_at_a_message_in_the_same_room(api, owner):
    room, second = _make(api, owner), _make(api, owner)
    message_id = _ask(api, owner, second).json()["messages"][0]["id"]
    got = api.post(f"{BASE}/{room['id']}/notes", json={"text": "别处的消息", "symbol": "", "message_id": message_id}, headers=owner["headers"])
    assert got.status_code == 404 and got.json()["detail"] == "message_not_found"
    assert api.post(f"{BASE}/{room['id']}/notes", json={"text": "最长", "symbol": "", "message_id": None}, headers=owner["headers"]).status_code == 200
    assert api.post(f"{BASE}/{room['id']}/notes", json={"text": "字" * 3000, "symbol": "", "message_id": None},
                    headers=owner["headers"]).status_code == 200


def test_note_count_is_bounded(api, owner, monkeypatch):
    monkeypatch.setattr(team_api, "MAX_NOTES", 2)
    room = _make(api, owner)
    url = f"{BASE}/{room['id']}/notes"
    for _ in range(2):
        assert api.post(url, json={"text": "笔记"}, headers=owner["headers"]).status_code == 200
    full = api.post(url, json={"text": "笔记"}, headers=owner["headers"])
    assert full.status_code == 409 and full.json()["detail"] == "notes_full"


def test_responses_are_stripped_even_if_the_store_leaks_private_keys(api, owner, monkeypatch):
    room = _make(api, owner)
    monkeypatch.setattr(team_api.store, "public", lambda state, summary=False: {"id": state["id"], "_a": 1, "run": {"_b": 2, "x": [{"_c": 3, "y": 1}]}})
    got = api.get(f"{BASE}/{room['id']}", headers=owner["headers"])
    assert got.json() == {"id": room["id"], "run": {"x": [{"y": 1}]}}


def test_validation_errors_do_not_echo_input_on_the_real_app(api, owner):
    from app.main import app
    secret = "这是用户的私密提问" * 700
    got = TestClient(app).post(f"{BASE}/{uuid.uuid4()}/messages", json={"text": secret, "mode": "host", "rounds": 2,
                                                                         "request_id": str(uuid.uuid4())}, headers=owner["headers"])
    assert got.status_code == 422 and got.json() == {"detail": "invalid_agent_chat_request"}


def test_routes_are_mounted_and_registered_as_web_only():
    from app.kernel.operation_registry import OPERATION_REGISTRY
    from app.main import app
    paths = {
        (m.upper(), p)
        for p, item in app.openapi()["paths"].items()
        if p.startswith(BASE)
        for m in item
        if m.lower() in {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
    }
    mutating = {("POST", BASE), ("PATCH", BASE + "/{team_id}"), ("POST", BASE + "/{team_id}/messages"), ("POST", BASE + "/{team_id}/control"),
                ("POST", BASE + "/{team_id}/notes"), ("DELETE", BASE + "/{team_id}/notes/{note_id}")}
    assert mutating | {("GET", BASE), ("GET", BASE + "/{team_id}")} <= paths
    for key in mutating:
        assert "exempt" in OPERATION_REGISTRY[key], key
    assert not any(m == "DELETE" and p == BASE + "/{team_id}" for m, p in paths)           # rooms are never deleted


def test_new_teams_default_to_chat_and_explicit_modes_are_kept(api, owner):
    ids = _bots(owner)
    body = _config(ids)
    del body["mode"], body["rounds"]
    got = api.post(BASE, json=body, headers=owner["headers"])
    assert got.status_code == 200, got.text
    assert (got.json()["mode"], got.json()["rounds"]) == ("chat", 2)
    for mode in ("host", "parallel", "debate", "review", "free", "chat"):
        assert _make(api, owner, mode=mode)["mode"] == mode
    assert api.post(BASE, json=_config(ids, mode="chaos"), headers=owner["headers"]).status_code == 422


def test_patch_accepts_chat_and_keeps_an_explicit_old_mode(api, owner):
    room = _make(api, owner, mode="debate")
    kept = api.patch(f"{BASE}/{room['id']}", json={**_config(owner["bots"], mode="debate"), "version": room["version"]},
                     headers=owner["headers"])
    assert kept.status_code == 200 and kept.json()["mode"] == "debate"
    chat = api.patch(f"{BASE}/{room['id']}", json={**_config(owner["bots"], mode="chat"), "version": kept.json()["version"]},
                     headers=owner["headers"])
    assert chat.status_code == 200 and chat.json()["mode"] == "chat"


def test_message_without_mode_or_rounds_is_a_chat_with_default_rounds(api, owner, spy):
    room = _make(api, owner, mode="host")                    # an existing host-mode room still chats unless the composer asks otherwise
    request_id = str(uuid.uuid4())
    got = api.post(f"{BASE}/{room['id']}/messages", json={"text": "早上好", "request_id": request_id}, headers=owner["headers"])
    assert got.status_code == 200, got.text
    assert spy.enqueued == [("早上好", [], [], "chat", 1, request_id)]
    assert got.json()["run"]["mode"] == "chat"


@pytest.mark.parametrize("mode", ["chat", "host", "parallel", "debate", "review", "free"])
def test_message_accepts_legacy_modes_but_always_chats(api, owner, spy, mode):
    room = _make(api, owner)
    assert _ask(api, owner, room, mode=mode, rounds=1).status_code == 200
    assert spy.enqueued[0][3:5] == ("chat", 1)
    assert _ask(api, owner, room, mode="chaos").status_code == 422


def test_public_run_keeps_job_activity_and_still_strips_private_keys(api, owner):
    room = _make(api, owner, mode="chat")

    def work(r):
        r["run"] = {"id": store.uid(), "status": "running", "mode": "chat", "rounds": 2, "round": 1, "question": "q", "targets": [],
                    "tasks": [{"id": store.uid(), "bot_id": owner["bots"][1], "round": 1, "assignment": "", "status": "running", "error": "",
                               "activity": "typing", "reply_to": "m1", "direct": True, "_lease": "x"}],
                    "created_at": store.now(), "updated_at": store.now(), "error": "", "calls": 0, "_cursor": 1}

    store.edit(owner["hash"], room["id"], work)
    for got in (api.get(f"{BASE}/{room['id']}", headers=owner["headers"]).json(),
                api.get(BASE, headers=owner["headers"]).json()["teams"][0]):
        job = got["run"]["tasks"][0]
        assert job["activity"] == "typing" and job["reply_to"] == "m1" and job["direct"] is True
        assert _private_keys(got) == []


# ---------------------------------------------------------------- member memo and optional host_id


def _memo_config(ids, memos=None, **change):
    config = _config(ids, **change)
    for member in config["members"]:
        if member["bot_id"] in (memos or {}):
            member["memo"] = memos[member["bot_id"]]
    return config


def _put(api, person, room, config):
    return api.patch(f"{BASE}/{room['id']}", json={**config, "version": room["version"]}, headers=person["headers"])


def test_memo_round_trips_on_create_and_get_and_is_trimmed(api, owner):
    ids = _bots(owner)
    got = api.post(BASE, json=_memo_config(ids, {ids[0]: "  偏好自由现金流估值  ", ids[2]: "关注供应链"}), headers=owner["headers"])
    assert got.status_code == 200, got.text
    room = got.json()
    assert [m.get("memo") for m in room["members"]] == ["偏好自由现金流估值", None, "关注供应链"]
    assert "memo" not in room["members"][1]
    fetched = api.get(f"{BASE}/{room['id']}", headers=owner["headers"]).json()
    assert fetched["members"] == room["members"]


def test_empty_memo_is_left_out_and_legacy_members_keep_their_shape(api, owner):
    ids = _bots(owner)
    room = api.post(BASE, json=_memo_config(ids, {ids[0]: "   ", ids[1]: ""}), headers=owner["headers"]).json()
    assert room["members"] == [{"bot_id": b, "role": f"角色{n}"} for n, b in enumerate(ids)]
    plain = _make(api, owner)
    assert all(set(m) == {"bot_id", "role"} for m in plain["members"])


def test_memo_is_not_in_the_list(api, owner):
    ids = _bots(owner)
    room = api.post(BASE, json=_memo_config(ids, {ids[0]: "只在群内可见"}), headers=owner["headers"]).json()
    listed = api.get(BASE, headers=owner["headers"]).json()["teams"]
    assert [t["id"] for t in listed] == [room["id"]]
    assert all("memo" not in m for m in listed[0]["members"])
    assert "只在群内可见" not in str(listed)
    assert api.get(f"{BASE}/{room['id']}", headers=owner["headers"]).json()["members"][0]["memo"] == "只在群内可见"


def test_memo_limit_and_type_are_validated(api, owner):
    ids = _bots(owner)
    ok = api.post(BASE, json=_memo_config(ids, {ids[0]: " " + "备" * 1200 + " "}), headers=owner["headers"])
    assert ok.status_code == 200 and len(ok.json()["members"][0]["memo"]) == 1200
    before = len(api.get(BASE, headers=owner["headers"]).json()["teams"])
    for bad in ("备" * 1201, 5, ["x"], {"a": 1}):
        got = api.post(BASE, json=_memo_config(ids, {ids[0]: bad}), headers=owner["headers"])
        assert got.status_code == 422, bad
    assert len(api.get(BASE, headers=owner["headers"]).json()["teams"]) == before


def test_patch_without_memo_keeps_the_previous_one_by_bot_id(api, owner):
    ids = _bots(owner)
    room = api.post(BASE, json=_memo_config(ids, {ids[0]: "甲", ids[1]: "乙"}), headers=owner["headers"]).json()
    got = _put(api, owner, room, _config(ids, name="改名"))             # no memo keys at all
    assert got.status_code == 200, got.text
    kept = got.json()
    assert kept["name"] == "改名" and [m.get("memo") for m in kept["members"]] == ["甲", "乙", None]
    assert api.get(f"{BASE}/{room['id']}", headers=owner["headers"]).json()["members"] == kept["members"]


def test_patch_with_null_memo_keeps_and_empty_memo_clears(api, owner):
    ids = _bots(owner)
    room = api.post(BASE, json=_memo_config(ids, {ids[0]: "甲", ids[1]: "乙"}), headers=owner["headers"]).json()
    kept = _put(api, owner, room, _memo_config(ids, {ids[0]: None, ids[1]: "新乙"})).json()
    assert [m.get("memo") for m in kept["members"]] == ["甲", "新乙", None]
    cleared = _put(api, owner, kept, _memo_config(ids, {ids[0]: ""})).json()
    assert [m.get("memo") for m in cleared["members"]] == [None, "新乙", None]
    assert "memo" not in cleared["members"][0]
    again = _put(api, owner, cleared, _config(ids)).json()
    assert [m.get("memo") for m in again["members"]] == [None, "新乙", None]


def test_patch_memo_does_not_transfer_to_other_ids(api, owner):
    ids = _bots(owner, 4)
    room = api.post(BASE, json=_memo_config(ids[:3], {ids[0]: "甲"}), headers=owner["headers"]).json()
    reordered = _put(api, owner, room, _config([ids[2], ids[1], ids[0]])).json()
    assert [(m["bot_id"], m.get("memo")) for m in reordered["members"]] == [(ids[2], None), (ids[1], None), (ids[0], "甲")]
    replaced = _put(api, owner, reordered, _config([ids[3], ids[1], ids[2]])).json()
    assert all("memo" not in m for m in replaced["members"])
    back = _put(api, owner, replaced, _config([ids[0], ids[1], ids[2]])).json()
    assert all("memo" not in m for m in back["members"])        # a removed member's memo is gone, not parked


def test_patch_still_checks_version_busy_and_owner_with_memos(api, owner, other, spy):
    ids = _bots(owner)
    room = api.post(BASE, json=_memo_config(ids, {ids[0]: "甲"}), headers=owner["headers"]).json()
    stale = api.patch(f"{BASE}/{room['id']}", json={**_config(ids), "version": room["version"] + 5}, headers=owner["headers"])
    assert stale.status_code == 409 and stale.json()["detail"] == "stale_version"
    _bots(other)
    theirs = _put(api, other, room, _memo_config(other["bots"], {other["bots"][0]: "偷看"}))
    assert theirs.status_code == 404
    assert api.get(f"{BASE}/{room['id']}", headers=owner["headers"]).json()["members"][0]["memo"] == "甲"
    asked = _ask(api, owner, room)
    assert asked.status_code == 200
    busy = _put(api, owner, asked.json(), _config(ids))
    assert busy.status_code == 409 and busy.json()["detail"] == "team_busy"


def test_memo_in_a_temporary_room(api, owner):
    ids = _bots(owner)
    got = api.post(BASE, json=_memo_config(ids, {ids[1]: "临时"}, temporary=True), headers=owner["headers"])
    assert got.status_code == 200, got.text
    named = got
    assert named.json()["temporary"] is True and named.json()["members"][1]["memo"] == "临时"
    patched = _put(api, owner, named.json(), _config(ids, temporary=True, topic="新主题"))
    assert patched.status_code == 200 and patched.json()["members"][1]["memo"] == "临时"


def test_host_id_can_be_omitted_and_defaults_to_the_first_member(api, owner):
    ids = _bots(owner)
    for omitted in ("missing", None):
        body = _config(ids, mode="chat")
        del body["host_id"]
        if omitted is None:
            body["host_id"] = None
        got = api.post(BASE, json=body, headers=owner["headers"])
        assert got.status_code == 200, got.text
        assert got.json()["host_id"] == ids[0] and got.json()["mode"] == "chat"


def test_explicit_bad_host_is_still_refused(api, owner):
    ids = _bots(owner, 4)
    for bad in (ids[3], str(uuid.uuid4()), "nope", "", 7):
        got = api.post(BASE, json=_config(ids[:3], host_id=bad), headers=owner["headers"])
        assert got.status_code == 422, bad
    assert api.get(BASE, headers=owner["headers"]).json() == {"teams": []}


def test_patch_without_host_id_keeps_the_current_host_while_it_is_a_member(api, owner):
    ids = _bots(owner)
    room = api.post(BASE, json=_config(ids, host_id=ids[1]), headers=owner["headers"]).json()
    assert room["host_id"] == ids[1]
    body = _config(ids, name="改名")
    del body["host_id"]
    kept = _put(api, owner, room, body).json()
    assert kept["host_id"] == ids[1]
    body = _config([ids[2], ids[0]], name="改名二")
    del body["host_id"]
    moved = _put(api, owner, kept, body).json()
    assert moved["host_id"] == ids[2]


def test_learned_context_round_trips_in_owner_detail_only_and_respects_manual_edits(api, owner, other):
    from app import team_memory
    room = _make(api, owner)
    def add(live):
        live["messages"].append(store.blank_message("user", "以后关注能源，简明一些"))
        team_memory.record(live, team_memory.pending(live), {"memory": {"topic": "以后关注能源", "style": "简明一些"}})
    stored = store.edit(owner["hash"], room["id"], add)
    path = f"{BASE}/{room['id']}"
    detail = api.get(path, headers=owner["headers"]).json()
    assert detail["group_memory"] == team_memory.view(stored)
    assert all(m["message_id"] == detail["messages"][0]["id"] for m in detail["group_memory"])
    assert "_agreements" not in detail and "_memory_cursor" not in detail
    assert "group_memory" not in api.get(BASE, headers=owner["headers"]).json()["teams"][0]
    assert api.get(path, headers=other["headers"]).status_code == 404
    body = {**_config(owner["bots"], topic="生物科技"), "version": detail["version"]}
    assert api.patch(path, json={**body, "group_memory": []}, headers=owner["headers"]).status_code == 422
    changed = api.patch(path, json=body, headers=owner["headers"]).json()
    assert changed["group_memory"] == [detail["group_memory"][1]]
