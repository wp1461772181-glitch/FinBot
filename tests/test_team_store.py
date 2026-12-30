import copy
import threading
import uuid

import pytest

from app import team_store as store
from app.database import SessionLocal

_MISSING = object()


@pytest.fixture(autouse=True)
def table(disposable_database, monkeypatch):
    store.ensure_table()
    monkeypatch.setattr(store, "_bot_exists", lambda owner, bot_id: True)


@pytest.fixture
def owner():
    return "owner-" + uuid.uuid4().hex


def bot_ids(n=3):
    return [str(uuid.uuid4()) for _ in range(n)]


def config(**changes):
    ids = changes.pop("ids", None) or bot_ids()
    base = {"name": "半导体小组", "topic": "英伟达财报", "host_id": ids[0],
            "members": [{"bot_id": i, "role": f"角色{n}"} for n, i in enumerate(ids)],
            "mode": "host", "rounds": 2, "temporary": False,
            "schedule": {"kind": "off", "symbol": "", "threshold": None, "hour": 9, "weekday": 0, "instruction": ""}}
    base.update(changes)
    return base


def code_of(call, *args):
    with pytest.raises(store.TeamError) as caught:
        call(*args)
    return caught.value


def test_create_returns_the_full_room_and_get_reads_it_back(owner):
    cfg = config()
    room = store.create(owner, cfg)
    assert room["version"] == 1 and room["messages"] == [] and room["notes"] == []
    assert room["run"] is None and room["last_trigger_at"] is None
    assert room["created_at"].endswith("Z") and room["updated_at"] == room["created_at"]
    assert str(uuid.UUID(room["id"])) == room["id"]
    for key in ("name", "topic", "host_id", "members", "mode", "rounds", "temporary", "schedule"):
        assert room[key] == cfg[key]
    assert store.get(owner, room["id"]) == room
    assert owner not in repr(room) and "owner" not in room


def test_config_is_normalised_and_unknown_keys_are_dropped(owner):
    ids = bot_ids(2)
    cfg = config(ids=ids, name="  组  ", extra="x", id="ignored", version=9,
                 schedule={"kind": "price_above", "symbol": "nvda", "threshold": 120, "hour": 8, "weekday": 2,
                           "instruction": " 看一下 ", "junk": 1})
    cfg["members"][0]["bot_id"] = ids[0].upper()
    room = store.create(owner, cfg)
    assert room["name"] == "组" and "extra" not in room and room["version"] == 1 and room["id"] != "ignored"
    assert room["members"][0]["bot_id"] == ids[0]
    assert room["schedule"] == {"kind": "price_above", "symbol": "NVDA", "threshold": 120.0, "hour": 8, "weekday": 2,
                                "instruction": "看一下"}


def test_rounds_default_to_two_and_defaults_are_safe(owner):
    cfg = config()
    del cfg["rounds"], cfg["schedule"], cfg["temporary"]
    room = store.create(owner, cfg)
    assert room["rounds"] == 2 and room["temporary"] is False and room["schedule"]["kind"] == "off"
    assert (owner, room["id"]) not in store.owners_due()


def test_chat_mode_is_valid_and_the_default_when_mode_is_omitted(owner):
    assert store.MODES[0] == "chat" and set(store.MODES) >= {"host", "parallel", "debate", "review", "free"}
    explicit = store.create(owner, config(mode="chat"))
    assert explicit["mode"] == "chat"
    cfg = config()
    del cfg["mode"], cfg["rounds"]
    room = store.create(owner, cfg)
    assert room["mode"] == "chat" and room["rounds"] == store.DEFAULT_ROUNDS
    assert store.clean_config({k: v for k, v in config().items() if k != "mode"})["mode"] == "chat"


@pytest.mark.parametrize("mode", ["host", "parallel", "debate", "review", "free"])
def test_explicit_old_modes_are_kept_and_stored_rooms_are_not_rewritten(owner, mode):
    room = store.create(owner, config(mode=mode))
    assert room["mode"] == mode and store.get(owner, room["id"])["mode"] == mode
    saved = store.edit(owner, room["id"], lambda r: r.update(topic="换个话题"))
    assert saved["mode"] == mode and saved["topic"] == "换个话题"
    switched = store.edit(owner, room["id"], lambda r: r.update(mode="chat"))
    assert switched["mode"] == "chat"


def test_public_keeps_job_activity_only_for_the_three_known_names(owner):
    room = store.create(owner, config())
    ids = [m["bot_id"] for m in room["members"]]

    def work(r):
        jobs = [{"id": f"j{n}", "bot_id": ids[0], "round": 1, "assignment": "", "status": "running", "error": "", "_lease": "z",
                 **({"activity": a} if a is not _MISSING else {})}
                for n, a in enumerate(("listening", "typing", "researching", "dancing", None, _MISSING))]
        jobs[1].update(reply_to="m1", direct=True)
        r["run"] = {"id": "run-1", "status": "running", "mode": "chat", "rounds": 2, "round": 1, "question": "q", "targets": [],
                    "tasks": jobs, "created_at": store.now(), "updated_at": store.now(), "error": "", "calls": 0}

    saved = store.edit(owner, room["id"], work)
    assert [j.get("activity", _MISSING) for j in saved["run"]["tasks"]] == ["listening", "typing", "researching", "dancing", None, _MISSING]
    shown = store.public(store.get(owner, room["id"]))["run"]["tasks"]
    assert [j.get("activity", _MISSING) for j in shown] == ["listening", "typing", "researching", _MISSING, _MISSING, _MISSING]
    assert shown[1]["reply_to"] == "m1" and shown[1]["direct"] is True and "_lease" not in shown[1]
    assert store.public(store.get(owner, room["id"]), summary=True)["run"]["tasks"][0]["activity"] == "listening"


def test_chat_style_reply_message_keeps_report_kind_and_quote_ids(owner):
    room = store.create(owner, config(mode="chat"))
    ids = [m["bot_id"] for m in room["members"]]
    first = store.blank_message("user", "大家怎么看？")
    reply = store.blank_message("report", "我不同意。", run_id="r1", bot_id=ids[1], author="乙", quote_ids=[first["id"]])
    store.edit(owner, room["id"], lambda r: r["messages"].extend([first, reply]))
    shown = store.public(store.get(owner, room["id"]))["messages"][1]
    assert shown["kind"] == "report" and shown["quote_ids"] == [first["id"]]


@pytest.mark.parametrize("mutate,code", [
    (lambda c: c.update(name="  "), "invalid_name"),
    (lambda c: c.update(name="长" * 61), "invalid_name"),
    (lambda c: c.update(topic=5), "invalid_topic"),
    (lambda c: c.update(members=c["members"][:1]), "invalid_members"),
    (lambda c: c.update(members=c["members"] * 3), "invalid_members"),
    (lambda c: c.update(host_id=str(uuid.uuid4())), "invalid_host"),
    (lambda c: c.update(host_id="not-a-uuid"), "invalid_host"),
    (lambda c: c["members"][1].update(bot_id="123"), "invalid_members"),
    (lambda c: c["members"][1].update(role="长" * 241), "invalid_role"),
    (lambda c: c.update(mode="chaos"), "invalid_mode"),
    (lambda c: c.update(rounds=0), "invalid_rounds"),
    (lambda c: c.update(rounds=4), "invalid_rounds"),
    (lambda c: c.update(rounds=True), "invalid_rounds"),
    (lambda c: c.update(rounds="2"), "invalid_rounds"),
    (lambda c: c.update(temporary="no"), "invalid_config"),
    (lambda c: c.update(schedule={"kind": "hourly"}), "invalid_schedule"),
    (lambda c: c.update(schedule={"kind": "daily", "hour": 24}), "invalid_schedule"),
    (lambda c: c.update(schedule={"kind": "weekly", "weekday": 7}), "invalid_schedule"),
    (lambda c: c.update(schedule={"kind": "filing"}), "invalid_schedule"),
    (lambda c: c.update(schedule={"kind": "price_below", "symbol": "AAPL"}), "invalid_schedule"),
    (lambda c: c.update(schedule={"kind": "price_below", "symbol": "AAPL", "threshold": -1}), "invalid_schedule"),
    (lambda c: c.update(schedule={"kind": "price_below", "symbol": "AAPL", "threshold": float("nan")}), "invalid_schedule"),
    (lambda c: c.update(schedule={"kind": "daily", "symbol": "a b"}), "invalid_schedule"),
])
def test_invalid_config_is_refused_and_nothing_is_stored(owner, mutate, code):
    cfg = config()
    mutate(cfg)
    assert code_of(store.create, owner, cfg).code == code
    assert store.rooms(owner) == []


def test_non_dict_config_and_bad_owner(owner):
    assert code_of(store.create, owner, None).code == "invalid_config"
    assert code_of(store.create, "", config()).status == 403
    assert code_of(store.get, None, str(uuid.uuid4())).status == 403


def test_a_temporary_room_never_schedules_and_can_be_promoted_but_not_demoted(owner):
    room = store.create(owner, config(temporary=True, name="", schedule={"kind": "daily", "hour": 8}))
    assert room["name"] == "临时讨论" and room["schedule"]["kind"] == "off"
    assert (owner, room["id"]) not in store.owners_due()

    def promote(r):
        r["temporary"] = False
        r["name"] = "固定组"
        r["schedule"] = {"kind": "daily", "hour": 8}

    promoted = store.edit(owner, room["id"], promote)
    assert promoted["temporary"] is False and promoted["schedule"]["kind"] == "daily" and promoted["version"] == 2
    assert (owner, room["id"]) in store.owners_due()
    err = code_of(store.edit, owner, room["id"], lambda r: r.update(temporary=True))
    assert (err.code, err.status) == ("cannot_make_temporary", 409)
    assert store.get(owner, room["id"])["temporary"] is False


def test_a_room_edited_into_temporary_scratch_state_never_triggers(owner):
    room = store.create(owner, config(temporary=True))
    store.edit(owner, room["id"], lambda r: r.update(schedule={"kind": "weekly", "hour": 1, "weekday": 1}))
    assert store.get(owner, room["id"])["schedule"]["kind"] == "off"


def test_only_the_owner_sees_a_room_and_bad_ids_are_404(owner):
    room = store.create(owner, config())
    other = "owner-" + uuid.uuid4().hex
    for bad in (room["id"], "", "nope", None, 5, room["id"].replace("-", ""), "{" + room["id"] + "}", str(uuid.uuid4())):
        target = other if bad == room["id"] else owner
        err = code_of(store.get, target, bad)
        assert (err.code, err.status) == ("team_not_found", 404)
    assert code_of(store.edit, other, room["id"], lambda r: r.update(topic="x")).status == 404
    assert code_of(store.edit, owner, "x", lambda r: None).status == 404
    assert store.rooms(other) == []
    assert store.get(owner, room["id"].upper())["id"] == room["id"]
    assert store.get(owner, room["id"])["topic"] == "英伟达财报"


def test_edit_saves_a_new_version_even_for_a_no_op_and_the_store_owns_the_bookkeeping(owner):
    room = store.create(owner, config())
    same = store.edit(owner, room["id"], lambda r: None)
    assert same["version"] == 2 and same["updated_at"] >= room["updated_at"] and same["created_at"] == room["created_at"]

    def tamper(r):
        r.update(id=str(uuid.uuid4()), version=99, created_at="2000-01-01T00:00:00Z", updated_at="x")

    again = store.edit(owner, room["id"], tamper)
    assert again["id"] == room["id"] and again["version"] == 3 and again["created_at"] == room["created_at"]
    assert store.get(owner, room["id"]) == again


def test_a_failing_change_or_invalid_result_saves_nothing(owner):
    room = store.create(owner, config())

    def broken(r):
        r["topic"] = "改了"
        r["messages"].append(store.blank_message("user", "hi"))
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        store.edit(owner, room["id"], broken)
    assert code_of(store.edit, owner, room["id"], lambda r: r.update(members=r["members"][:1])).code == "invalid_members"
    assert code_of(store.edit, owner, room["id"], lambda r: r.update(unsafe={1, 2})).code == "invalid_room"
    assert store.get(owner, room["id"]) == room


def test_the_saved_room_is_a_deep_copy_the_caller_cannot_change_later(owner):
    room = store.create(owner, config())
    kept = {}

    def add(r):
        r["messages"].append(store.blank_message("user", "你好", sources=[{"title": "t", "url": "u", "excerpt": "e"}]))
        kept["room"] = r

    store.edit(owner, room["id"], add)
    kept["room"]["messages"][0]["text"] = "被篡改"
    kept["room"]["messages"].clear()
    stored = store.get(owner, room["id"])
    assert [m["text"] for m in stored["messages"]] == ["你好"]
    stored["messages"][0]["text"] = "again"
    assert store.get(owner, room["id"])["messages"][0]["text"] == "你好"


def test_messages_notes_run_and_private_keys_round_trip_but_never_reach_public(owner):
    room = store.create(owner, config())
    ids = [m["bot_id"] for m in room["members"]]

    def work(r):
        message = store.blank_message("report", "报告", run_id="run-1", bot_id=ids[0], author="甲", mentions=[ids[1]])
        message["_draft"] = {"_hidden": 1}
        r["messages"].append(message)
        r["notes"].append({"id": store.uid(), "text": "记一下", "symbol": "NVDA", "message_id": message["id"],
                           "created_at": store.now(), "_x": 1})
        r["run"] = {"id": "run-1", "status": "running", "mode": "host", "rounds": 2, "round": 1, "question": "q", "targets": [],
                    "tasks": [{"id": "j1", "bot_id": ids[0], "round": 1, "assignment": "a", "status": "queued", "error": "",
                               "_lease": "z"}], "created_at": store.now(), "updated_at": store.now(), "error": "", "calls": 0,
                    "_cursor": 3}
        r["_engine"] = {"n": 1}
        r["last_trigger_at"] = store.now()

    saved = store.edit(owner, room["id"], work)
    loaded = store.get(owner, room["id"])
    assert loaded == saved and loaded["_engine"] == {"n": 1} and loaded["run"]["_cursor"] == 3
    shown = store.public(loaded)

    def keys(value):
        if isinstance(value, dict):
            for k, v in value.items():
                yield k
                yield from keys(v)
        elif isinstance(value, list):
            for v in value:
                yield from keys(v)

    assert not [k for k in keys(shown) if k.startswith("_")]
    assert "_engine" in loaded and shown["messages"][0]["text"] == "报告"
    assert shown["run"]["tasks"][0]["id"] == "j1" and shown["last_trigger_at"] == saved["last_trigger_at"]
    assert store.public(loaded, summary=True)["messages"] == [] and store.public(loaded, summary=True)["notes"] == []
    assert store.public(loaded, summary=True)["run"]["id"] == "run-1"
    assert "_engine" in loaded  # public never changes what it was given


def test_public_returns_every_required_field_even_for_sparse_rooms():
    shown = store.public({"id": "x", "messages": [{"text": "a", "sources": [{"url": "u"}]}], "notes": [{}],
                          "run": {"status": "running", "tasks": [{}]}})
    assert set(shown) >= {"id", "version", "created_at", "updated_at", "name", "topic", "host_id", "members", "mode", "rounds",
                          "temporary", "schedule", "messages", "notes", "run", "last_trigger_at"}
    assert set(shown["messages"][0]) == {"id", "run_id", "kind", "bot_id", "author", "text", "created_at", "mentions", "quote_ids",
                                         "sources"}
    assert shown["messages"][0]["sources"] == [{"title": "", "url": "u", "excerpt": ""}]
    assert set(shown["notes"][0]) == {"id", "text", "symbol", "message_id", "created_at"}
    assert set(shown["run"]) >= {"id", "status", "mode", "rounds", "round", "question", "targets", "tasks", "created_at", "updated_at",
                                 "error", "calls"}
    assert set(shown["run"]["tasks"][0]) == {"id", "bot_id", "round", "assignment", "status", "error"}
    assert set(shown["schedule"]) == {"kind", "symbol", "threshold", "hour", "weekday", "instruction"}
    original = {"messages": [], "_a": 1}
    snapshot = copy.deepcopy(original)
    store.public(original)
    assert original == snapshot


def test_blank_message_shape_and_kind_check():
    message = store.blank_message("plan", "计划", run_id="r", bot_id="b", author="甲", mentions=["m"], quote_ids=["q"],
                                  sources=[{"title": "T", "url": "U", "excerpt": "E", "extra": 1}, "junk"])
    assert set(message) == {"id", "run_id", "kind", "bot_id", "author", "text", "created_at", "mentions", "quote_ids", "sources"}
    assert message["sources"] == [{"title": "T", "url": "U", "excerpt": "E"}] and message["kind"] == "plan"
    plain = store.blank_message("user", "x")
    assert plain["run_id"] is None and plain["bot_id"] is None and plain["author"] == "" and plain["mentions"] == []
    assert plain["id"] != store.blank_message("user", "x")["id"]
    assert code_of(store.blank_message, "shout", "x").code == "invalid_message"
    assert store.now().endswith("Z")
    identity = store.uid()
    assert str(uuid.UUID(identity)) == identity


def test_nul_characters_are_stored_without_breaking_jsonb(owner):
    room = store.create(owner, config())
    saved = store.edit(owner, room["id"], lambda r: r["messages"].append(store.blank_message("user", "a\x00b")))
    assert saved["messages"][0]["text"] == "ab" and store.get(owner, room["id"])["messages"][0]["text"] == "ab"


def test_new_members_must_be_the_owners_bots_but_existing_ones_stay(owner, monkeypatch):
    ids = bot_ids(3)
    stranger = str(uuid.uuid4())
    owned = set(ids)
    monkeypatch.setattr(store, "_bot_exists", lambda who, bot_id: who == owner and bot_id in owned)
    assert code_of(store.create, owner, config(ids=[ids[0], ids[1], stranger])).code == "bot_not_found"
    assert store.rooms(owner) == []
    room = store.create(owner, config(ids=ids))
    owned.discard(ids[2])  # a bot deleted later does not break the room
    assert store.edit(owner, room["id"], lambda r: r.update(topic="新主题"))["topic"] == "新主题"

    def add_stranger(r):
        r["members"].append({"bot_id": stranger, "role": "外人"})

    assert code_of(store.edit, owner, room["id"], add_stranger).code == "bot_not_found"
    assert len(store.get(owner, room["id"])["members"]) == 3


def test_apply_config_checks_the_version_for_patch(owner):
    room = store.create(owner, config())
    patch = config(ids=[m["bot_id"] for m in room["members"]], name="新名字")
    stale = code_of(store.edit, owner, room["id"], lambda r: store.apply_config(r, {**patch, "version": 7}))
    assert (stale.code, stale.status) == ("version_conflict", 409)
    saved = store.edit(owner, room["id"], lambda r: store.apply_config(r, {**patch, "version": 1}))
    assert saved["name"] == "新名字" and saved["version"] == 2
    assert code_of(store.edit, owner, room["id"], lambda r: store.apply_config(r, {**patch, "version": 1})).status == 409


def test_rooms_list_newest_change_first_and_summary_skips_the_body(owner):
    first = store.create(owner, config(name="一"))
    second = store.create(owner, config(name="二"))
    assert first["id"] != second["id"]
    assert [r["name"] for r in store.rooms(owner)] == ["二", "一"]
    store.edit(owner, first["id"], lambda r: r["messages"].append(store.blank_message("user", "hi")))
    listed = store.rooms(owner)
    assert [r["name"] for r in listed] == ["一", "二"] and len(listed[0]["messages"]) == 1
    summaries = store.rooms(owner, summary=True)
    assert [r["name"] for r in summaries] == ["一", "二"]
    assert all(r["messages"] == [] and r["notes"] == [] for r in summaries)
    assert [r["version"] for r in summaries] == [2, 1]


def test_owners_due_follows_schedule_and_active_runs(owner):
    quiet = store.create(owner, config())
    scheduled = store.create(owner, config(schedule={"kind": "daily", "hour": 7}))
    busy = store.create(owner, config())

    def due():
        return {pair for pair in store.owners_due() if pair[0] == owner}

    assert due() == {(owner, scheduled["id"])}

    def run(status):
        return lambda r: r.update(run={"id": "r", "status": status, "mode": "host", "rounds": 1, "round": 0, "question": "",
                                       "targets": [], "tasks": [], "created_at": store.now(), "updated_at": store.now(),
                                       "error": "", "calls": 0})

    for status, expected in (("queued", True), ("running", True), ("paused", False), ("stopped", False), ("complete", False)):
        store.edit(owner, busy["id"], run(status))
        assert ((owner, busy["id"]) in due()) is expected, status
    store.edit(owner, scheduled["id"], lambda r: r.update(schedule={"kind": "off"}))
    assert (owner, scheduled["id"]) not in due() and (owner, quiet["id"]) not in due()
    store.edit(owner, quiet["id"], run("running"))
    assert (owner, quiet["id"]) in due()


def test_concurrent_edits_do_not_lose_updates(owner):
    room = store.create(owner, config())
    workers, each = 4, 5
    barrier = threading.Barrier(workers)
    errors = []

    def work(n):
        try:
            barrier.wait(timeout=10)
            for k in range(each):
                def add(r, n=n, k=k):
                    r["notes"].append({"id": store.uid(), "text": f"{n}-{k}", "symbol": "", "message_id": None,
                                       "created_at": store.now()})
                    r["messages"].append(store.blank_message("system", f"{n}-{k}"))
                    r["_count"] = r.get("_count", 0) + 1
                store.edit(owner, room["id"], add)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not errors
    final = store.get(owner, room["id"])
    total = workers * each
    assert final["version"] == 1 + total and final["_count"] == total
    assert len(final["notes"]) == len(final["messages"]) == total
    assert len({n["id"] for n in final["notes"]}) == total
    assert sorted(n["text"] for n in final["notes"]) == sorted(f"{n}-{k}" for n in range(workers) for k in range(each))


def test_edits_wait_for_the_row_lock_instead_of_overwriting(owner):
    room = store.create(owner, config())
    inside, release, finished = threading.Event(), threading.Event(), threading.Event()
    seen = []

    def slow(r):
        inside.set()
        assert release.wait(timeout=10)
        r["topic"] = "慢写入"

    def fast(r):
        seen.append(r["topic"])  # must already see the slow writer's result
        r["name"] = "快写入"

    slow_thread = threading.Thread(target=lambda: store.edit(owner, room["id"], slow))
    slow_thread.start()
    assert inside.wait(timeout=10)

    def run_fast():
        store.edit(owner, room["id"], fast)
        finished.set()

    fast_thread = threading.Thread(target=run_fast)
    fast_thread.start()
    assert not finished.wait(timeout=0.5)
    release.set()
    slow_thread.join(timeout=10)
    fast_thread.join(timeout=10)
    final = store.get(owner, room["id"])
    assert seen == ["慢写入"] and final["topic"] == "慢写入" and final["name"] == "快写入" and final["version"] == 3


def test_concurrent_creates_get_unique_ids_and_the_owner_stays_out_of_the_stored_room(owner):
    results = []
    lock = threading.Lock()

    def make():
        room = store.create(owner, config())
        with lock:
            results.append(room["id"])

    threads = [threading.Thread(target=make) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert len(set(results)) == 4 and len(store.rooms(owner)) == 4
    with SessionLocal() as db:
        row = db.get(store.Team, uuid.UUID(results[0]))
        assert row.owner_hash == owner and owner not in str(row.head) and owner not in str(row.body)


# ---------------------------------------------------------------- member memo and default host


def _with_memos(ids, **memos):
    cfg = config(ids=ids)
    for member in cfg["members"]:
        if member["bot_id"] in memos:
            member["memo"] = memos[member["bot_id"]]
    return cfg


def test_memo_is_trimmed_stored_and_round_trips_in_the_full_room(owner):
    ids = bot_ids()
    room = store.create(owner, _with_memos(ids, **{ids[0]: "  偏好自由现金流估值  "}))
    assert room["members"][0]["memo"] == "偏好自由现金流估值"
    assert store.get(owner, room["id"])["members"][0]["memo"] == "偏好自由现金流估值"
    assert store.public(store.get(owner, room["id"]))["members"][0]["memo"] == "偏好自由现金流估值"


def test_empty_memo_is_omitted_to_keep_the_legacy_shape(owner):
    ids = bot_ids()
    room = store.create(owner, _with_memos(ids, **{ids[0]: "   ", ids[1]: ""}))
    assert all("memo" not in m for m in room["members"])
    assert room["members"] == [{"bot_id": i, "role": f"角色{n}"} for n, i in enumerate(ids)]
    assert all("memo" not in m for m in store.public(room)["members"])


def test_memo_is_not_in_the_summary_shape(owner):
    ids = bot_ids()
    room = store.create(owner, _with_memos(ids, **{ids[0]: "私人笔记"}))
    assert all("memo" not in m for m in store.public(room, summary=True)["members"])
    assert all("memo" not in m for m in store.public(store.rooms(owner, summary=True)[0], summary=True)["members"])
    assert store.public(room)["members"][0]["memo"] == "私人笔记"


def test_memo_limit_is_1200_characters_after_trimming(owner):
    ids = bot_ids()
    assert store.MAX_MEMO == 1200
    ok = store.create(owner, _with_memos(ids, **{ids[0]: "  " + "备" * 1200 + "  "}))
    assert len(ok["members"][0]["memo"]) == 1200
    assert code_of(store.create, owner, _with_memos(ids, **{ids[0]: "备" * 1201})).code == "invalid_memo"
    assert code_of(store.create, owner, _with_memos(ids, **{ids[0]: 5})).code == "invalid_memo"
    assert len(store.rooms(owner)) == 1


def test_memo_survives_edit_and_is_checked_again_there(owner):
    ids = bot_ids()
    room = store.create(owner, _with_memos(ids, **{ids[1]: "关注供应链"}))
    renamed = store.edit(owner, room["id"], lambda r: r.update(name="改名"))
    assert renamed["members"][1]["memo"] == "关注供应链"
    too_long = lambda r: r["members"][0].update(memo="x" * 1201)
    assert code_of(store.edit, owner, room["id"], too_long).code == "invalid_memo"
    assert store.get(owner, room["id"])["members"][1]["memo"] == "关注供应链"


def test_apply_config_keeps_a_missing_memo_by_bot_id_and_clears_an_explicit_empty_one(owner):
    ids = bot_ids()
    room = store.create(owner, _with_memos(ids, **{ids[0]: "甲", ids[1]: "乙"}))
    patch = config(ids=ids, name="新名字")                       # no memo keys at all
    saved = store.edit(owner, room["id"], lambda r: store.apply_config(r, {**patch, "version": 1}))
    assert [m.get("memo") for m in saved["members"]] == ["甲", "乙", None]
    patch["members"][0]["memo"] = ""                             # explicit empty clears; the other stays
    saved = store.edit(owner, room["id"], lambda r: store.apply_config(r, {**patch, "version": 2}))
    assert [m.get("memo") for m in saved["members"]] == [None, "乙", None]
    assert "memo" not in saved["members"][0]


def test_memo_does_not_move_to_another_bot(owner):
    ids = bot_ids(3)
    room = store.create(owner, _with_memos(ids, **{ids[0]: "甲"}))
    swapped = [ids[2], ids[1], ids[0]]
    patch = config(ids=swapped)
    saved = store.edit(owner, room["id"], lambda r: store.apply_config(r, {**patch, "version": 1}))
    assert [(m["bot_id"], m.get("memo")) for m in saved["members"]] == [(ids[2], None), (ids[1], None), (ids[0], "甲")]
    other = bot_ids(1)[0]
    replaced = config(ids=[other, ids[1], ids[2]])
    saved = store.edit(owner, room["id"], lambda r: store.apply_config(r, {**replaced, "version": 2}))
    assert all("memo" not in m for m in saved["members"])


def test_carry_memos_does_not_mutate_its_input_and_ignores_malformed_members():
    old = [{"bot_id": "a", "role": "", "memo": "keep"}]
    new = {"members": [{"bot_id": "a"}, "junk", {"bot_id": "b"}]}
    merged = store.carry_memos(old, new)
    assert merged["members"][0]["memo"] == "keep" and merged["members"][1] == "junk" and "memo" not in merged["members"][2]
    assert new["members"][0] == {"bot_id": "a"}
    assert store.carry_memos(old, {"members": None}) == {"members": None}


def test_memo_works_in_a_temporary_room(owner):
    ids = bot_ids()
    room = store.create(owner, {**_with_memos(ids, **{ids[0]: "临时备注"}), "temporary": True})
    assert room["temporary"] is True and store.get(owner, room["id"])["members"][0]["memo"] == "临时备注"


def test_memo_is_per_owner_room(owner):
    ids = bot_ids()
    room = store.create(owner, _with_memos(ids, **{ids[0]: "只给我"}))
    assert code_of(store.get, "owner-someone-else", room["id"]).status == 404


def test_omitted_host_defaults_to_the_first_member(owner):
    ids = bot_ids()
    for omitted in ("missing", None):
        cfg = config(ids=ids)
        del cfg["host_id"]
        if omitted is None:
            cfg["host_id"] = None
        assert store.create(owner, cfg)["host_id"] == ids[0]


def test_explicitly_wrong_host_is_still_refused(owner):
    ids = bot_ids()
    for bad in (str(uuid.uuid4()), "not-a-uuid", "", 5):
        assert code_of(store.create, owner, config(ids=ids, host_id=bad)).code == "invalid_host"
    assert store.rooms(owner) == []
