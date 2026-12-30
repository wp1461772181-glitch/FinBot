"""投研群组编排引擎：用假的 store / brain 验证状态机、并发、隔离、暂停停止、重试和幂等。"""
import contextvars
import copy
import importlib
import sys
import threading
import time
import types
import uuid

import pytest

import app as _app

for _name in ("team_store", "team_brain"):  # 其他模块尚未合入时用占位，引擎只通过 monkeypatch 的替身工作
    try:
        importlib.import_module(f"app.{_name}")
    except ImportError:
        _stub = types.ModuleType(f"app.{_name}")
        sys.modules[f"app.{_name}"] = _stub
        setattr(_app, _name, _stub)

from app import team_engine as engine  # noqa: E402

OWNER = "o" * 40
TID = str(uuid.uuid4())
H, B, C, D = (str(uuid.uuid4()) for _ in range(4))
NAMES = {H: "主持", B: "甲", C: "乙", D: "丙"}


class FakeError(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status


class FakeStore:
    TeamError = FakeError

    def __init__(self):
        self.rooms = {}
        self.lock = threading.RLock()

    now = staticmethod(lambda: "2026-01-01T00:00:00+00:00")
    uid = staticmethod(lambda: str(uuid.uuid4()))

    @staticmethod
    def blank_message(kind, text, *, run_id=None, bot_id=None, author="", mentions=None, quote_ids=None,
                      sources=None):
        return {"id": str(uuid.uuid4()), "run_id": run_id, "kind": kind, "bot_id": bot_id, "author": author,
                "text": text, "created_at": "2026-01-01T00:00:00+00:00", "mentions": list(mentions or []),
                "quote_ids": list(quote_ids or []), "sources": list(sources or [])}

    def get(self, owner, team_id):
        with self.lock:
            if (owner, team_id) not in self.rooms:
                raise FakeError("team_not_found", 404)
            return copy.deepcopy(self.rooms[(owner, team_id)])

    def edit(self, owner, team_id, change):
        with self.lock:
            room = self.get(owner, team_id)
            change(room)
            self.rooms[(owner, team_id)] = room
            return copy.deepcopy(room)


class FakeBrain:
    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()
        self.hooks = {}          # bot_id -> callable(call) 在调用内执行，可阻塞/抛错
        self.mentions = {}       # bot_id -> 回复里点名的成员
        self.plan_result = None
        self.plan_error = False
        self.ctx_seen = []

    def _record(self, kind, room, run, job):
        call = {"kind": kind, "bot": job["bot_id"] if job else room["host_id"],
                "round": job["round"] if job else run["round"], "assignment": job["assignment"] if job else "",
                "msgs": [(m["kind"], m["text"]) for m in room["messages"]], "room": room, "run": run}
        with self.lock:
            self.calls.append(call)
        self.ctx_seen.append(VAR.get())
        return call

    def plan(self, owner, room, run, bots):
        self._record("plan", room, run, run["tasks"][0])
        if self.plan_error:
            raise RuntimeError("boom")
        if self.plan_result is not None:
            return self.plan_result
        return {m["bot_id"]: "分派任务" for m in room["members"] if m["bot_id"] != room["host_id"]}

    def speak(self, owner, room, run, job, bots):
        call = self._record("speak", room, run, job)
        hook = self.hooks.get(job["bot_id"])
        if hook:
            hook(call)
        return {"text": f"{NAMES[job['bot_id']]}-r{job['round']}",
                "sources": [{"title": "来源", "url": "https://example.com/a", "excerpt": "摘录"}],
                "mentions": self.mentions.get(job["bot_id"], [])}

    def summarize(self, owner, room, run, bots):
        job = [j for j in run["tasks"] if j["status"] == "running" and j["assignment"] == engine.SUMMARY_ASSIGNMENT]
        self._record("summary", room, run, job[0] if job else None)
        return {"text": "共识/分歧/行动", "sources": [], "mentions": []}


VAR = contextvars.ContextVar("leak", default="clean")


class Env:
    def __init__(self, st, br):
        self.store, self.brain = st, br

    def room(self):
        return self.store.get(OWNER, TID)

    def run(self):
        return self.room()["run"]

    def send(self, text="请研究一下", mentions=(), mode="parallel", rounds=2, rid=None):
        rid = rid or str(uuid.uuid4())
        self.store.edit(OWNER, TID, lambda r: engine.enqueue(r, text, list(mentions), [], mode, rounds, rid))
        engine.kick(OWNER, TID)
        return rid

    def ctl(self, action, **kw):
        run_id = kw.pop("run_id", None) or self.run()["id"]
        self.store.edit(OWNER, TID, lambda r: engine.control(r, action, run_id, **kw))
        engine.kick(OWNER, TID)

    def calls(self, kind=None, bot=None):
        return [c for c in self.brain.calls if (kind is None or c["kind"] == kind) and (bot is None or c["bot"] == bot)]

    def kinds(self):
        return [m["kind"] for m in self.room()["messages"]]

    def idle(self, timeout=6):
        wait_for(lambda: not engine._live, timeout)

    def done(self, timeout=6):
        wait_for(lambda: self.run()["status"] not in ("queued", "running") and not engine._live, timeout)
        return self.run()


def wait_for(cond, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("等待条件超时")


def make_room(members=(H, B, C), temporary=False):
    return {"id": TID, "version": 1, "name": "测试群", "topic": "话题", "host_id": H,
            "members": [{"bot_id": m, "role": "分析"} for m in members], "mode": "parallel", "rounds": 2,
            "temporary": temporary, "schedule": {"kind": "off", "symbol": "", "threshold": None, "hour": 9,
                                                 "weekday": 0, "instruction": ""},
            "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00",
            "messages": [], "notes": [], "run": None, "last_trigger_at": None}


@pytest.fixture
def env(monkeypatch):
    st, br = FakeStore(), FakeBrain()
    st.rooms[(OWNER, TID)] = make_room((H, B, C, D))
    monkeypatch.setattr(engine, "store", st)
    monkeypatch.setattr(engine, "brain", br)
    monkeypatch.setattr(engine, "_load_bots", lambda owner, ids: {i: {"id": i, "name": NAMES[i]} for i in ids})
    monkeypatch.setattr(engine, "POLL", 0.05)
    monkeypatch.setattr(engine, "JOB_TIMEOUT", 8.0)
    yield Env(st, br)
    wait_for(lambda: not engine._live, 10)


def gate_hook(started, release):
    def hook(call):
        started.set()
        assert release.wait(8)
    return hook


# ───────────────────────── 模式与流程 ─────────────────────────

def test_host_mode_plan_assigns_subset_then_host_summarizes(env):
    env.brain.plan_result = {B: "看估值", H: "", "not-a-member": "x"}
    env.send(mode="host")
    run = env.done()
    assert run["status"] == "complete" and run["error"] == ""
    assert [c["kind"] for c in env.brain.calls] == ["plan", "speak", "summary"]
    assert env.calls("speak")[0]["bot"] == B and not env.calls(bot=C)
    msgs = env.room()["messages"]
    assert [m["kind"] for m in msgs] == ["user", "plan", "report", "summary"]
    report = msgs[2]
    assert report["bot_id"] == B and report["author"] == "甲" and report["sources"][0]["url"] == "https://example.com/a"
    assert msgs[3]["bot_id"] == H and "甲" in msgs[1]["text"]
    assert [j["status"] for j in run["tasks"]] == ["complete"] * 3 and run["calls"] == 3


def test_host_plan_empty_falls_back_to_all_specialists(env):
    env.brain.plan_result = {}
    env.send(mode="host")
    assert env.done()["status"] == "complete"
    assert {c["bot"] for c in env.calls("speak")} == {B, C, D}


def test_host_plan_failure_fails_run_and_retry_continues(env):
    env.brain.plan_error = True
    env.send(mode="host")
    run = env.done()
    assert run["status"] == "failed" and run["error"] and "boom" not in run["error"]
    assert not env.calls("speak")
    env.brain.plan_error = False
    env.ctl("retry")
    run = env.done()
    assert run["status"] == "complete"
    assert len(env.calls("plan")) == 2 and {c["bot"] for c in env.calls("speak")} == {B, C, D}


def test_parallel_specialists_run_concurrently(env):
    barrier = threading.Barrier(3, timeout=5)
    for bot in (B, C, D):
        env.brain.hooks[bot] = lambda call: barrier.wait()
    env.send(mode="parallel")
    run = env.done()
    assert run["status"] == "complete" and len(env.calls("speak")) == 3


def test_debate_rounds_isolate_same_round_and_show_prior_rounds(env):
    env.send(mode="debate", rounds=2)
    run = env.done()
    assert run["status"] == "complete" and run["round"] == 2
    first = [c for c in env.calls("speak") if c["round"] == 1]
    second = [c for c in env.calls("speak") if c["round"] == 2]
    assert len(first) == 4 and len(second) == 4 and {c["bot"] for c in first} == {H, B, C, D}
    for call in first:
        assert not [t for k, t in call["msgs"] if k in ("report", "challenge")]
    for call in second:
        texts = [t for k, t in call["msgs"] if k in ("report", "challenge")]
        assert sorted(texts) == sorted(f"{NAMES[b]}-r1" for b in (H, B, C, D))
    kinds = env.kinds()
    assert kinds.count("report") == 4 and kinds.count("challenge") == 4 and kinds[-1] == "summary"
    assert len(env.calls("summary")[0]["msgs"]) == 9  # 用户消息 + 两轮共 8 条发言


def test_review_excludes_host_from_rounds(env):
    env.send(mode="review", rounds=2)
    env.done()
    assert H not in {c["bot"] for c in env.calls("speak")}
    assert len(env.calls("speak")) == 6


def test_explicit_single_target_gets_no_other_speakers(env):
    env.send(mentions=[C], mode="host")
    run = env.done()
    assert run["status"] == "complete" and [c["bot"] for c in env.brain.calls] == [C]
    assert env.kinds() == ["user", "report"]
    env.send(mentions=[H], mode="debate")
    env.done()
    assert [c["bot"] for c in env.brain.calls] == [C, H]


def test_explicit_targets_limit_participants_and_host_summarizes(env):
    env.send(mentions=[B, D], mode="debate", rounds=1)
    run = env.done()
    assert run["status"] == "complete"
    assert {c["bot"] for c in env.calls("speak")} == {B, D} and len(env.calls("summary")) == 1


def test_free_mode_defaults_to_host_and_follows_mentions_within_rounds(env):
    env.brain.mentions = {H: [B, H, "nobody"], B: [C]}
    env.send(mode="free", rounds=2)
    run = env.done()
    assert run["status"] == "complete" and [c["bot"] for c in env.calls("speak")] == [H, B]
    assert not env.calls("summary") and run["round"] == 2
    host_msg = [m for m in env.room()["messages"] if m["bot_id"] == H][0]
    assert host_msg["mentions"] == [B]


def test_free_mode_at_member_only_that_member(env):
    env.send(mentions=[C], mode="free", rounds=3)
    env.done()
    assert [c["bot"] for c in env.brain.calls] == [C]


# ───────────────────────── 幂等与校验 ─────────────────────────

def test_request_id_is_idempotent(env):
    rid = str(uuid.uuid4())
    env.send(rid=rid)
    first = env.done()["id"]
    env.send(rid=rid)
    env.idle()
    room = env.room()
    assert room["run"]["id"] == first and [m["kind"] for m in room["messages"]].count("user") == 1
    assert len(env.calls("speak")) == 3


def test_validation_errors_leave_room_untouched(env):
    cases = [
        ("  ", [], "parallel", 2, str(uuid.uuid4()), "team_text_empty"),
        ("x" * 6001, [], "parallel", 2, str(uuid.uuid4()), "team_text_too_long"),
        ("ok", [], "chaos", 2, str(uuid.uuid4()), "team_mode_invalid"),
        ("ok", [], "parallel", 0, str(uuid.uuid4()), "team_rounds_invalid"),
        ("ok", [], "parallel", 4, str(uuid.uuid4()), "team_rounds_invalid"),
        ("ok", [str(uuid.uuid4())], "parallel", 2, str(uuid.uuid4()), "team_mention_invalid"),
        ("ok", [], "parallel", 2, "nope", "team_request_invalid"),
    ]
    for text, mentions, mode, rounds, rid, code in cases:
        room = env.room()
        with pytest.raises(FakeError) as err:
            engine.enqueue(room, text, mentions, [], mode, rounds, rid)
        assert err.value.code == code and err.value.status == 400
        assert room["messages"] == [] and room["run"] is None
    room = env.room()
    with pytest.raises(FakeError) as err:
        engine.enqueue(room, "ok", [], ["missing"], "parallel", 2, str(uuid.uuid4()))
    assert err.value.code == "team_quote_invalid"


def test_control_validation(env):
    env.send()
    run = env.done()
    room = env.room()
    for args, code in [(("explode", run["id"]), "team_action_invalid"), (("pause", "other"), "team_run_stale"),
                       (("pause", run["id"]), "team_run_finished"), (("retry", run["id"]), "team_nothing_to_retry"),
                       (("retry", run["id"], str(uuid.uuid4())), "team_task_missing"),
                       (("retry", run["id"], None, B), "team_task_required")]:
        with pytest.raises(FakeError) as err:
            engine.control(room, *args)
        assert err.value.code == code


# ───────────────────────── 失败、重试 ─────────────────────────

def test_failure_is_preserved_and_retry_with_alternate_bot_skips_successes(env):
    def boom(call):
        raise RuntimeError("provider key sk-secret internal")
    env.brain.hooks[B] = boom
    env.send(mode="parallel")
    run = env.done()
    failed = [j for j in run["tasks"] if j["status"] == "failed"]
    assert run["status"] == "partial" and len(failed) == 1 and failed[0]["bot_id"] == B
    assert "secret" not in failed[0]["error"] and "secret" not in run["error"] and failed[0]["error"]
    room = env.room()
    assert any(m["kind"] == "system" and "甲" in m["text"] for m in room["messages"])
    assert len(env.calls("summary")) == 1
    before = len(env.brain.calls)
    assert [m["bot_id"] for m in env.room()["messages"] if m["kind"] == "report"].count(D) == 1
    env.ctl("retry", task_id=failed[0]["id"], bot_id=D)
    run = env.done()
    assert run["status"] == "complete" and run["error"] == ""
    new = env.brain.calls[before:]
    assert [c["kind"] for c in new] == ["speak", "summary"] and new[0]["bot"] == D
    assert len(env.calls(bot=C)) == 1 and len(env.calls("speak", bot=B)) == 1
    # D already delivered its own report, and is then picked to replace B, so it delivers the replacement report too.
    assert [m["bot_id"] for m in env.room()["messages"] if m["kind"] == "report"].count(D) == 2


def test_retry_visibility_does_not_peek_same_round(env):
    flaky = {"n": 0}

    def fail_once(call):
        flaky["n"] += 1
        if flaky["n"] == 1:
            raise RuntimeError("x")
    env.brain.hooks[B] = fail_once
    env.send(mode="parallel")
    env.done()
    env.ctl("retry")
    env.done()
    retried = env.calls("speak", bot=B)[-1]
    assert not [t for k, t in retried["msgs"] if k == "report"]


def test_empty_reply_counts_as_failure(env):
    env.brain.speak = lambda *a: {"text": "  ", "sources": [], "mentions": []}
    env.send(mentions=[B])
    run = env.done()
    assert run["status"] == "failed" and run["tasks"][0]["status"] == "failed"


def test_call_cap_stops_runaway(env, monkeypatch):
    monkeypatch.setattr(engine, "MAX_CALLS", 2)
    env.send(mode="parallel")
    run = env.done()
    assert run["calls"] == 2 and len(env.brain.calls) == 2 and run["status"] == "partial"
    assert any("上限" in j["error"] for j in run["tasks"])


def test_timeout_fails_job_and_drops_late_result(env, monkeypatch):
    monkeypatch.setattr(engine, "JOB_TIMEOUT", 0.4)
    started, release = threading.Event(), threading.Event()
    env.brain.hooks[B] = gate_hook(started, release)
    env.send(mentions=[B])
    run = env.done()
    assert run["status"] == "failed" and "超时" in run["tasks"][0]["error"]
    release.set()
    time.sleep(0.3)
    assert [m["kind"] for m in env.room()["messages"]] == ["user", "system"]


def test_unavailable_bot_fails_without_calling_brain(env, monkeypatch):
    monkeypatch.setattr(engine, "_load_bots", lambda owner, ids: {i: {"id": i, "name": NAMES[i]} for i in ids if i != B})
    env.send(mentions=[B])
    run = env.done()
    assert run["status"] == "failed" and not env.brain.calls


# ───────────────────────── 暂停 / 停止 / 汇总 / 插话 ─────────────────────────

def test_stop_discards_in_flight_result(env):
    started, release = threading.Event(), threading.Event()
    env.brain.hooks[B] = gate_hook(started, release)
    env.send(mode="parallel")
    assert started.wait(5)
    env.ctl("stop")
    release.set()
    env.idle()
    run = env.run()
    assert run["status"] == "stopped" and not env.calls("summary")
    assert all(j["status"] in ("stopped", "complete") for j in run["tasks"])
    assert B not in [m["bot_id"] for m in env.room()["messages"] if m["kind"] == "report"]
    with pytest.raises(FakeError) as err:
        engine.control(env.room(), "retry", run["id"])
    assert err.value.code == "team_run_stopped"


def test_pause_keeps_finished_work_then_resume_completes(env):
    started, release = threading.Event(), threading.Event()
    env.brain.hooks[B] = gate_hook(started, release)
    env.send(mode="parallel")
    assert started.wait(5)
    env.ctl("pause")
    release.set()
    env.idle()
    run = env.run()
    assert run["status"] == "paused" and not env.calls("summary")
    assert sorted(j["status"] for j in run["tasks"]) == ["complete"] * 3
    env.ctl("pause")  # 重复暂停无副作用
    env.ctl("resume")
    run = env.done()
    assert run["status"] == "complete" and len(env.calls("speak")) == 3 and len(env.calls("summary")) == 1


def test_force_summarize_while_running_ignores_late_results(env):
    started, release = threading.Event(), threading.Event()
    env.brain.hooks[D] = gate_hook(started, release)
    env.send(mode="parallel")
    assert started.wait(5)
    wait_for(lambda: len([m for m in env.room()["messages"] if m["kind"] == "report"]) == 2)
    env.ctl("summarize")
    wait_for(lambda: "summary" in env.kinds())
    release.set()
    run = env.done()
    assert run["status"] == "partial"
    assert len(env.calls("summary")) == 1
    assert [m["bot_id"] for m in env.room()["messages"] if m["kind"] == "report"].count(D) == 0
    assert {c[1] for c in env.calls("summary")[0]["msgs"] if c[0] == "report"} == {"甲-r1", "乙-r1"}
    assert [j["status"] for j in run["tasks"] if j["bot_id"] == D] == ["stopped"]


def test_summarize_after_auto_summary_does_not_double_bill(env):
    env.send(mode="parallel")
    env.done()
    env.ctl("summarize")
    env.done()
    assert len(env.calls("summary")) == 1 and env.kinds().count("summary") == 1


def test_summarize_requires_a_finished_report(env):
    env.send(mentions=[B])
    env.done()
    room = env.room()
    room["run"]["tasks"][0]["status"] = "failed"
    with pytest.raises(FakeError) as err:
        engine.control(room, "summarize", room["run"]["id"])
    assert err.value.code == "team_nothing_to_summarize"


def test_interjection_with_target_runs_in_next_stage(env):
    started, release = threading.Event(), threading.Event()
    env.brain.hooks[B] = gate_hook(started, release)
    env.send(mode="parallel")
    assert started.wait(5)
    run_id = env.run()["id"]
    try:
        env.send("请重点看现金流", mentions=[C], mode="debate", rounds=3)
        room = env.room()
        # C/D 可能已在用户发送后完成，尾部未必是用户消息：按 kind/text/run_id 找到真正插入的那条
        users = [m for m in room["messages"] if m["kind"] == "user" and m["text"] == "请重点看现金流"
                 and m["run_id"] == run_id]
        assert room["run"]["id"] == run_id and len(users) == 1 and users[0]["mentions"] == [C]
    finally:
        release.set()
    run = env.done()
    assert run["status"] == "complete" and run["mode"] == "parallel"
    extra = env.calls("speak", bot=C)
    assert len(extra) == 2 and extra[1]["assignment"] == "请重点看现金流"
    assert len(env.calls("summary")) == 1
    assert ("user", "请重点看现金流") in env.calls("summary")[0]["msgs"]


def test_untargeted_interjection_after_final_stage_gets_host_reply(env):
    started, release = threading.Event(), threading.Event()
    env.brain.hooks[H] = lambda c: None
    orig = env.brain.summarize

    def slow_summary(owner, room, run, bots):
        started.set()
        assert release.wait(8)
        return orig(owner, room, run, bots)
    env.brain.summarize = slow_summary
    env.send(mode="parallel")
    assert started.wait(5)
    env.send("再补充一句")
    release.set()
    run = env.done()
    assert run["status"] == "complete"
    assert [c["bot"] for c in env.calls("speak")][-1] == H
    assert len(env.calls("summary")) == 1


# ───────────────────────── kick / 恢复 / 隔离 ─────────────────────────

def test_kick_is_deduplicated_and_nonblocking(env):
    started, release = threading.Event(), threading.Event()
    env.brain.hooks[B] = gate_hook(started, release)
    env.send(mode="parallel")
    assert started.wait(5)
    t0 = time.monotonic()
    threads = [threading.Thread(target=engine.kick, args=(OWNER, TID)) for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert time.monotonic() - t0 < 2 and len(engine._live) == 1
    release.set()
    env.done()
    assert len(env.calls("speak")) == 3 and len(env.calls("summary")) == 1


def test_background_work_does_not_inherit_request_context(env):
    token = VAR.set("request-scoped")
    try:
        env.send(mode="parallel")
        env.done()
    finally:
        VAR.reset(token)
    assert env.brain.ctx_seen and set(env.brain.ctx_seen) == {"clean"}


def test_recovers_persisted_running_run_without_redoing_finished_jobs(env):
    env.send(mode="parallel")
    env.done()
    # 另起一个房间状态：B 已完成并有发言，C 处于崩溃前的 running，D 排队，没有汇总
    def crash(room):
        room["messages"] = [m for m in room["messages"] if m["kind"] == "user"]
        run = room["run"]
        run["tasks"] = [j for j in run["tasks"] if j["_kind"] == "speak"]
        by_bot = {j["bot_id"]: j for j in run["tasks"]}
        by_bot[B]["status"] = "complete"
        by_bot[C]["status"] = "running"
        by_bot[D]["status"] = "queued"
        run["status"] = "running"
        run["_kind"], run["_stage"] = "round", by_bot[B]["_stage"]
        msg = FakeStore.blank_message("report", "甲-r1", run_id=run["id"], bot_id=B, author="甲")
        msg["_stage"] = by_bot[B]["_stage"]
        room["messages"].append(msg)
    env.store.edit(OWNER, TID, crash)
    env.brain.calls.clear()
    engine.kick(OWNER, TID)
    run = env.done()
    assert run["status"] == "complete"
    assert sorted(c["bot"] for c in env.calls("speak")) == sorted([C, D])
    assert len(env.calls("summary")) == 1
    assert all(("report", "甲-r1") not in c["msgs"] for c in env.calls("speak"))


def test_views_are_stripped_of_private_keys(env):
    env.send(mode="parallel")
    env.done()

    def has_private(obj):
        if isinstance(obj, dict):
            return any(str(k).startswith("_") or has_private(v) for k, v in obj.items())
        if isinstance(obj, list):
            return any(has_private(v) for v in obj)
        return False
    assert not any(has_private(c["room"]) or has_private(c["run"]) for c in env.brain.calls)


def test_new_message_after_finish_starts_new_run(env):
    env.send(mentions=[B])
    first = env.done()["id"]
    env.send("下一个问题", mentions=[C])
    wait_for(lambda: env.run()["id"] != first)
    run = env.done()
    assert run["question"] == "下一个问题" and run["targets"] == [C]
    assert [m["run_id"] for m in env.room()["messages"]].count(first) == 2


# ───────────────────────── 错误分类 / 视图 / 上限 ─────────────────────────

class TeamBrainError(Exception):
    def __init__(self, code, detail=""):
        super().__init__(f"{code} sk-secret {detail}")
        self.code = code


def test_safe_error_maps_known_brain_codes_without_leaking():
    expected = {
        "provider_insufficient_balance": "模型余额不足",
        "provider_invalid_key": "密钥无效",
        "provider_timeout": "超时",
        "provider_rate_limited": "频繁",
        "unknown_model": "模型",
        "tool_limit": "工具",
        "plan_unparseable": "分派",
    }
    for code, word in expected.items():
        text = engine._safe_error(TeamBrainError(code, "https://api.vendor.example/v1"))
        assert word in text and "secret" not in text and "vendor" not in text and code not in text
    generic = engine._safe_error(TeamBrainError("something_new"))
    assert generic == engine._safe_error(RuntimeError("sk-secret")) == "调用失败，请稍后重试"
    assert engine._safe_error(TimeoutError("sk-secret")) == "调用超时，请重试"
    plain = RuntimeError("provider_insufficient_balance")
    plain.code = "provider_insufficient_balance"  # 非 TeamBrainError 的 code 不采信
    assert engine._safe_error(plain) == "调用失败，请稍后重试"


def test_brain_error_code_reaches_failed_job_and_system_message(env):
    def broke(call):
        raise TeamBrainError("provider_insufficient_balance")
    env.brain.hooks[B] = broke
    env.send(mode="parallel")
    run = env.done()
    failed = [j for j in run["tasks"] if j["status"] == "failed"]
    assert len(failed) == 1 and "模型余额不足" in failed[0]["error"] and "secret" not in failed[0]["error"]
    sys_texts = [m["text"] for m in env.room()["messages"] if m["kind"] == "system"]
    assert any("模型余额不足" in t and "secret" not in t for t in sys_texts)


def _view_room(n_old, quoted_old, tail=5):
    msgs = []
    for i in range(n_old):
        msgs.append({"id": f"old{i}", "kind": "user", "run_id": None, "text": f"旧{i}", "quote_ids": []})
    for i in range(tail):
        msgs.append({"id": f"new{i}", "kind": "user", "run_id": None, "text": f"新{i}", "quote_ids": []})
    msgs[-1]["quote_ids"] = quoted_old
    return {"messages": msgs, "host_id": H, "members": []}


def test_view_keeps_explicitly_quoted_old_messages_up_to_ten(env, monkeypatch):
    monkeypatch.setattr(engine, "MAX_VIEW", 5)
    room = _view_room(30, [f"old{i}" for i in range(12)])
    run, job = {"id": "r1", "tasks": []}, {"id": "j1", "bot_id": B, "_stage": 3}
    snap, _, _ = engine._view(room, run, job)
    ids = [m["id"] for m in snap["messages"]]
    old = [i for i in ids if i.startswith("old")]
    assert len(old) == engine.MAX_QUOTED == 10 and old == [f"old{i}" for i in range(10)]
    assert ids[-5:] == [f"new{i}" for i in range(5)] and len(ids) == 15
    # 没有引用时仍只保留窗口内的消息
    snap, _, _ = engine._view(_view_room(30, []), run, job)
    assert len(snap["messages"]) == 5


def test_view_quoted_old_agent_message_obeys_stage_isolation(env, monkeypatch):
    monkeypatch.setattr(engine, "MAX_VIEW", 5)
    room = _view_room(10, ["same_stage", "earlier_stage"])
    same = {"id": "same_stage", "kind": "report", "run_id": "r1", "text": "同阶段", "_stage": 2, "quote_ids": []}
    earlier = {"id": "earlier_stage", "kind": "report", "run_id": "r1", "text": "前阶段", "_stage": 1,
               "quote_ids": []}
    room["messages"][:0] = [same, earlier]
    snap, _, _ = engine._view(room, {"id": "r1", "tasks": []}, {"id": "j1", "bot_id": B, "_stage": 2})
    ids = [m["id"] for m in snap["messages"]]
    assert "earlier_stage" in ids and "same_stage" not in ids
    assert not any(k.startswith("_") for m in snap["messages"] for k in m)


def test_limits_cover_brain_timeout_and_user_text():
    assert engine.MAX_TEXT == 6000
    assert engine.JOB_TIMEOUT >= 300
