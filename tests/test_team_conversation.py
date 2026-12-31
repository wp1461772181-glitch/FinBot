"""群聊的自主判断、并发和隔离测试。"""
import copy
import threading
import time
import uuid

import pytest

from app import team_engine as engine
from app import team_flow as flow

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
    """显式模式用：只记录调用。"""

    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()

    def _record(self, kind, room, run, job=None):
        with self.lock:
            self.calls.append({"kind": kind, "bot": job["bot_id"] if job else None, "room": room, "run": run})

    def plan(self, owner, room, run, bots):
        self._record("plan", room, run, run["tasks"][0])
        return {m["bot_id"]: "分派" for m in room["members"] if m["bot_id"] != room["host_id"]}

    def speak(self, owner, room, run, job, bots):
        self._record("speak", room, run, job)
        return {"text": f"{NAMES[job['bot_id']]}-r{job['round']}", "sources": [], "mentions": []}

    def summarize(self, owner, room, run, bots):
        self._record("summary", room, run)
        return {"text": "共识", "sources": [], "mentions": []}


class FakeDialogue:
    def __init__(self):
        self.lock = threading.Lock()
        self.events = []
        self.decisions = []
        self.respond_calls = []
        self.hooks = {}
        self.choose = lambda bot, call: "pass"

    @staticmethod
    def _call(room, run, **extra):
        return {"room": room, "run": run, "texts": [(m["kind"], m["text"]) for m in room["messages"]], **extra}

    def consider(self, owner, room, run, job, bots):
        call = self._call(room, run, job=job, bots=bots)
        bot = job["bot_id"]
        with self.lock:
            self.decisions.append(call)
            self.events.append(("consider", bot))
        result = self.choose(bot, call)
        return {"action": result} if isinstance(result, str) else result

    def volunteer(self, *members):
        def policy(bot, call):
            index = sum(k == "report" for k, _ in call["texts"])
            return "speak" if index < len(members) and members[index] == bot else "pass"
        self.choose = policy

    def respond(self, owner, room, run, job, bots):
        call = self._call(room, run, job=job, bots=bots)
        with self.lock:
            self.respond_calls.append(call)
            self.events.append(("respond", job["bot_id"], job.get("activity")))
        out = {"text": f"{NAMES[job['bot_id']]}说", "mentions": [], "sources": [], "reply_to": "", "pass": False,
               "research": False}
        hook = self.hooks.get(job["bot_id"])
        if hook:
            out.update(hook(call) or {})
        return out


class FakeRecall:
    def __init__(self):
        self.calls = []
        self.error = None
        self.mutate = False

    def hydrate(self, room, run, job, visible):
        self.calls.append({"room": room, "run": run, "job": job, "visible": visible})
        if self.mutate:
            room["name"] = "被篡改"
            room["messages"].clear()
            run["status"] = "failed"
        if self.error:
            raise self.error
        return "回忆文本"


class Env:
    def __init__(self, st, br, dlg, rec):
        self.store, self.brain, self.dlg, self.rec = st, br, dlg, rec
        self.gates = []

    def gate(self):
        ev = threading.Event()
        self.gates.append(ev)
        return ev

    def room(self):
        return self.store.get(OWNER, TID)

    def run(self):
        return self.room()["run"]

    def send(self, text="大家怎么看", mentions=(), quotes=(), mode="chat", rounds=2, rid=None):
        rid = rid or str(uuid.uuid4())
        self.store.edit(OWNER, TID, lambda r: engine.enqueue(r, text, list(mentions), list(quotes), mode, rounds, rid))
        engine.kick(OWNER, TID)
        return rid

    def ctl(self, action, **kw):
        run_id = kw.pop("run_id", None) or self.run()["id"]
        self.store.edit(OWNER, TID, lambda r: engine.control(r, action, run_id, **kw))
        engine.kick(OWNER, TID)

    def done(self, timeout=6):
        wait_for(lambda: self.run()["status"] not in ("queued", "running") and not engine._live, timeout)
        return self.run()

    def msgs(self, kind=None):
        return [m for m in self.room()["messages"] if kind is None or m["kind"] == kind]

    def texts(self, kind="report"):
        return [m["text"] for m in self.msgs(kind)]

    def says(self):
        return [m["bot_id"] for m in self.msgs("report")]

    def kinds_of_events(self):
        return [e[0] for e in self.dlg.events]


def wait_for(cond, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("等待条件超时")


def make_room(members=(H, B, C, D)):
    return {"id": TID, "version": 1, "name": "测试群", "topic": "话题", "host_id": H,
            "members": [{"bot_id": m, "role": "分析"} for m in members], "mode": "chat", "rounds": 2,
            "temporary": False, "schedule": {"kind": "off", "symbol": "", "threshold": None, "hour": 9,
                                             "weekday": 0, "instruction": ""},
            "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00",
            "messages": [], "notes": [], "run": None, "last_trigger_at": None}


def gated(started, release, then):
    """阻塞到 release 后再返回 then（dict 或 callable）。"""
    def step(call):
        started.set()
        assert release.wait(8)
        return then(call) if callable(then) else then
    return step


@pytest.fixture
def env(monkeypatch):
    st, br, dlg, rec = FakeStore(), FakeBrain(), FakeDialogue(), FakeRecall()
    st.rooms[(OWNER, TID)] = make_room()
    monkeypatch.setattr(engine, "store", st)
    monkeypatch.setattr(engine, "brain", br)
    monkeypatch.setattr(engine, "dialogue", dlg)
    monkeypatch.setattr(engine, "recall", rec)
    monkeypatch.setattr(engine, "_load_bots", lambda owner, ids: {i: {"id": i, "name": NAMES[i]} for i in ids})
    monkeypatch.setattr(engine, "POLL", 0.05)
    monkeypatch.setattr(engine, "JOB_TIMEOUT", 8.0)
    e = Env(st, br, dlg, rec)
    yield e
    for ev in e.gates:
        ev.set()
    wait_for(lambda: not engine._live, 10)


# ───────────────────────── 纯策略 ─────────────────────────

def test_flow_direct_targets_follow_mentions_then_quoted_bot_author():
    msgs = [{"id": "u1", "kind": "user", "bot_id": None}, {"id": "r1", "kind": "report", "bot_id": C},
            {"id": "r2", "kind": "report", "bot_id": "gone"}]
    members = [H, B, C]
    assert flow.direct_targets(members, [C, B, C, "x"], ["r1"], msgs) == [C, B]
    assert flow.direct_targets(members, [], ["u1", "r2", "r1"], msgs) == [C]
    assert flow.direct_targets(members, [], ["u1"], msgs) == []
    many = [str(i) for i in range(20)]
    assert len(flow.direct_targets(many, many, [], [])) == len(many)


def test_flow_reply_target_fallbacks_to_latest_valid_message():
    msgs = [{"id": "u1", "kind": "user", "bot_id": None}, {"id": "r1", "kind": "report", "bot_id": B},
            {"id": "p1", "kind": "plan", "bot_id": H}, {"id": "s1", "kind": "system", "bot_id": None}]
    assert flow.reply_target(msgs, "u1") == "u1"
    assert flow.reply_target(msgs, "nope", "r1") == "r1"
    assert flow.reply_target(msgs, "p1", "s1") == "r1"                # 分派和系统提示不是对话
    assert flow.reply_target(msgs, None, speaker=B) == "u1"           # 尽量不回复自己
    assert flow.reply_target([], "x") == ""


def test_everyone_mention_can_answer_in_parallel(env):
    env.dlg.choose = lambda bot, call: {"action": "speak", "independent": True} if call["job"]["initial"] else "pass"
    env.send(mentions=[B, C, D])
    assert env.done()["status"] == "complete" and set(env.says()) == {B, C, D}
    for call in env.dlg.respond_calls:
        assert call["job"]["direct"] and call["texts"] == [("user", "大家怎么看")]
    assert all(m["quote_ids"] == [env.msgs("user")[0]["id"]] for m in env.msgs("report"))


def test_reply_to_a_bot_message_defaults_to_that_bot(env):
    def seed(room):
        room["messages"].append(FakeStore.blank_message("report", "我的看法", bot_id=C, author="乙"))
    env.store.edit(OWNER, TID, seed)
    quoted = env.msgs()[0]["id"]
    env.send("为什么？", quotes=[quoted])
    run = env.done()
    assert run["status"] == "complete" and env.says() == [C, C]       # 种子消息 + 这次的回答
    assert env.dlg.events[0] == ("consider", C)                # 没有选人过程：默认回复被引用的成员
    assert env.dlg.respond_calls[0]["job"]["direct"] is True
    assert env.msgs("report")[-1]["quote_ids"] == [env.msgs("user")[0]["id"]]


def test_speaker_failure_is_reported_and_retry_recovers(env):
    boom = {"on": True}

    def hook(call):
        if boom["on"]:
            raise RuntimeError("provider secret")
        return None

    env.dlg.hooks[B] = hook
    env.send(mentions=[B])
    run = env.done()
    assert run["status"] == "failed" and "secret" not in run["error"]
    job = next(j for j in run["tasks"] if j["status"] == "failed")
    assert job["status"] == "failed" and "activity" not in job
    boom["on"] = False
    env.ctl("retry")
    run = env.done()
    assert run["status"] == "complete" and env.says() == [B] and all(j["status"] == "complete" for j in run["tasks"])


def test_direct_target_must_answer_so_an_empty_pass_fails_it(env):
    env.dlg.hooks[B] = lambda call: {"pass": True, "text": ""}
    env.send(mentions=[B])
    run = env.done()
    assert run["status"] == "failed" and env.says() == []


# ───────────────────────── 视图与 recall ─────────────────────────

def test_recall_failure_only_costs_the_recall(env):
    env.rec.error = RuntimeError("db down")
    env.dlg.volunteer(B)
    env.send()
    assert env.done()["status"] == "complete"
    assert env.dlg.respond_calls[0]["room"]["recall"] == "" and env.says() == [B]


def test_pipeline_modes_never_get_recall_or_dialogue(env):
    env.send(mode="parallel")
    env.done()
    assert not env.rec.calls and all("recall" not in c["room"] for c in env.brain.calls)


def test_group_model_override_reaches_consider_and_respond(env):
    def seed(room):
        room["model"] = "group-model"
    env.store.edit(OWNER, TID, seed)
    env.dlg.volunteer(B)
    env.send()
    env.done()
    for call in env.dlg.decisions + env.dlg.respond_calls:
        assert {b["model"] for b in call["bots"].values()} == {"group-model"}
        assert {b["reasoning_effort"] for b in call["bots"].values()} == {None}


def test_chat_mode_is_accepted_and_request_id_is_idempotent(env):
    rid = env.send("你好")
    env.send("你好", rid=rid)
    env.done()
    assert env.texts("user") == ["你好"] and env.run()["mode"] == "chat"
    with pytest.raises(FakeError):
        env.store.edit(OWNER, TID, lambda r: engine.enqueue(r, "x", [], [], "bogus", 2, str(uuid.uuid4())))


def test_all_peers_decide_concurrently_no_host_selection(env):
    arrived = threading.Barrier(4, timeout=3)

    def choose(bot, call):
        if call["job"]["initial"]:
            arrived.wait()
            return {"action": "speak" if bot == B else "wait", "bot_id": H}
        return "pass"

    env.dlg.choose = choose
    env.send()
    assert env.done()["status"] == "complete" and env.says() == [B]
    initial = [c for c in env.dlg.decisions if c["job"]["initial"]]
    assert {c["job"]["bot_id"] for c in initial} == {H, B, C, D}
    assert all(c["texts"] == [("user", "大家怎么看")] for c in initial)
    assert not env.brain.calls


def test_full_silence_and_wait_end_without_polling_again(env):
    env.dlg.choose = lambda bot, call: "wait" if bot == H else "pass"
    env.send()
    assert env.done()["status"] == "complete"
    assert len(env.dlg.decisions) == 4 and not env.says() and not env.texts("system")


@pytest.mark.parametrize("timeout", [False, True])
def test_failure_of_former_host_does_not_block_other_members(env, monkeypatch, timeout):
    release = env.gate()
    if timeout:
        monkeypatch.setattr(engine, "CONSIDER_TIMEOUT", .45)

    def choose(bot, call):
        if bot == H:
            if timeout:
                release.wait(5)
            raise RuntimeError("internal detail")
        return "speak" if bot == B and call["job"]["initial"] else "pass"

    env.dlg.choose = choose
    env.send()
    run = env.done()
    release.set()
    assert run["status"] == "partial" and env.says() == [B]
    assert len(env.texts("system")) == 1 and "internal detail" not in str(env.room())
    env.dlg.choose = lambda bot, call: "pass"
    env.ctl("retry")
    assert env.done()["status"] == "complete" and env.says() == [B]


@pytest.mark.parametrize("revision", ["pass", "speak"])
def test_parallel_drafts_reconsider_before_publishing(env, revision):
    barrier = threading.Barrier(2, timeout=3)
    release = env.gate()

    def decide(bot, call):
        if bot not in (B, C):
            return "pass"
        if call["job"]["initial"]:
            return "speak"
        return revision if bot == C else "wait"

    def answer(call):
        if ("report", "甲说") in call["texts"]:
            return {"text": "关于甲的质疑，我改一下。"}
        barrier.wait()
        if call["job"]["bot_id"] == C:
            release.wait(5)
            return {"text": "旧草稿"}

    env.dlg.choose = decide
    env.dlg.hooks[B] = env.dlg.hooks[C] = answer
    env.send()
    wait_for(lambda: env.says() == [B])
    release.set()
    assert env.done()["status"] == "complete"
    assert env.texts() == (["甲说"] if revision == "pass" else ["甲说", "关于甲的质疑，我改一下。"])
    assert any(c["job"]["bot_id"] == C and ("report", "甲说") in c["texts"] for c in env.dlg.decisions)
    if revision == "speak":
        assert env.msgs("report")[-1]["quote_ids"] == [env.msgs("report")[0]["id"]]


def test_member_can_rejoin_after_another_speaks_and_bad_target_is_ignored(env):
    env.dlg.volunteer(B, C, B)
    env.dlg.hooks[B] = lambda call: {"reply_to": "invented", "mentions": ["ghost", B, C]}
    env.send()
    assert env.done()["status"] == "complete" and env.says() == [B, C, B]
    assert env.msgs("report")[-1]["mentions"] == [C]
    assert env.msgs("report")[-1]["quote_ids"] == [env.msgs("report")[1]["id"]]


def test_long_discussion_ends_when_members_have_nothing_to_add(env):
    speakers = [B, C] * 12
    env.dlg.volunteer(*speakers)
    env.dlg.hooks[B] = env.dlg.hooks[C] = lambda call: {"text": f"新观点 {len(call['texts'])}"}
    env.send()
    run = env.done(12)
    assert run["status"] == "complete" and run["calls"] > 64
    assert env.says() == speakers and not env.msgs("summary")


def test_usage_guard_pauses_and_can_resume_without_losing_work(env, monkeypatch):
    monkeypatch.setattr(engine, "AUTO_CALL_GUARD", 6)
    env.dlg.volunteer(B, C)
    env.send()
    assert env.done()["pause_reason"] == "usage"
    monkeypatch.setattr(engine, "AUTO_CALL_GUARD", 100)
    env.ctl("resume")
    assert env.done()["status"] == "complete" and env.says() == [B, C]


def test_repeated_identical_replies_pause_instead_of_marking_complete(env):
    env.dlg.volunteer(*([B, C] * 10))
    env.send()
    run = env.done()
    assert run["status"] == "paused" and run["pause_reason"] == "repetition"
    env.send("换个话题")
    env.dlg.choose = lambda bot, call: "pass"
    assert env.done()["status"] == "complete"


@pytest.mark.parametrize("stop_at", ["decision", "draft", "direct"])
def test_new_user_input_invalidates_old_decisions_and_drafts(env, stop_at):
    started, release = env.gate(), env.gate()

    def decide(bot, call):
        if bot == B and call["run"]["question"] == "旧问题":
            if stop_at == "decision":
                started.set()
                release.wait(5)
            return "speak"
        return "pass"

    env.dlg.choose = decide
    env.dlg.hooks[B] = gated(started, release, {"text": "迟到"})
    other = env.gate()
    if stop_at == "direct":
        # Both named members draft concurrently. Keep both drafts in flight until the user interrupts.
        env.dlg.hooks[D] = gated(other, release, {"text": "另一份过期草稿"})
    env.send("旧问题", mentions=[B, D] if stop_at == "direct" else [])
    assert started.wait(4)
    if stop_at == "direct":
        assert other.wait(4)
    assert env.says() == []
    env.send("新问题", mentions=[C])
    wait_for(lambda: C in env.says(), 3)
    release.set()
    assert env.done()["status"] == "complete"
    assert env.says() == [C] and env.texts("user") == ["旧问题", "新问题"]


@pytest.mark.parametrize("action", ["stop", "pause"])
def test_controls_preserve_preemption(env, action):
    started, release = env.gate(), env.gate()
    env.dlg.hooks[B] = gated(started, release, {"text": "迟到"})
    env.send(mentions=[B])
    assert started.wait(3)
    env.ctl(action)
    if action == "pause":
        env.send("再问", mentions=[C])
        assert env.run()["status"] == "paused"
        env.ctl("resume")
    release.set()
    assert env.done()["status"] == ("complete" if action == "pause" else "stopped")
    assert "迟到" not in env.texts()


def test_multiple_tasks_and_new_messages_coexist(env):
    blocked = env.gate()
    barrier = threading.Barrier(3)
    def choose(bot, call):
        if len(call["texts"]) == 1 and bot != H:
            return {"action": "research", "slot": [B,C,D].index(bot)+1, "task": NAMES[bot]+"工作"}
        return "pass"
    def answer(call):
        if call["job"].get("background"):
            barrier.wait(timeout=3)
            blocked.wait(6)
            return {"text": "结果" + call["job"]["assignment"]}
        return {"text": "新话题"}
    env.dlg.choose = choose
    env.dlg.hooks = {m: answer for m in (B,C,D)}
    env.send()
    wait_for(lambda: len(env.dlg.respond_calls) == 3)
    origin = env.msgs("user")[0]["id"]
    env.send("继续聊估值", mentions=[B])
    wait_for(lambda: env.texts() == ["新话题"])
    blocked.set()
    run = env.done()
    assert run["status"] == "complete" and len(env.texts()) == 4
    jobs = [j for j in run["tasks"] if j.get("background")]
    assert len(jobs) == 3 and all(j["status"] == "complete" for j in jobs)
    assert {j["result_id"] for j in jobs} == {m["id"] for m in env.msgs("report") if m["quote_ids"] == [origin]}


def test_collision_triggers_self_reassignment_without_a_leader(env):
    def choose(bot, call):
        if bot in (B, C) and (call["job"]["initial"] or call["job"].get("reconsider")):
            slot = 2 if call["job"].get("reconsider") else 1
            return {"action":"research", "task":"分析"+str(slot), "slot":slot}
        return "pass"
    env.dlg.choose = choose
    env.send()
    jobs = [j for j in env.done()["tasks"] if j.get("background")]
    assert sorted(j["slot"] for j in jobs) == [1, 2] and set(env.says()) == {B,C}


def test_cancel_only_one_task_and_drop_its_late_result(env):
    release, finished = env.gate(), env.gate()
    def slow(call):
        release.wait(6)
        finished.set()
        return {"text":"迟到结果"}
    env.dlg.hooks[B] = slow
    env.dlg.choose = lambda b,c: "research" if b in (B,C) and c["job"]["initial"] else "pass"
    env.send()
    wait_for(lambda: env.says() == [C])
    task = next(j for j in env.run()["tasks"] if j.get("background") and j["bot_id"] == B)
    env.ctl("cancel_task", task_id=task["id"])
    release.set()
    assert finished.wait(2)
    assert env.done()["status"] == "complete" and env.says() == [C]


def test_cancel_by_language_only_applies_to_own_task(env):
    release = env.gate()
    def choose(bot, call):
        if bot == B and len(call["texts"]) == 1:
            return {"action":"research","task":"核对营收"}
        tasks = call["room"].get("work") or []
        if tasks:
            return {"action":"pass","cancel_task":tasks[0]["id"]}
        return "pass"
    env.dlg.choose = choose
    env.dlg.hooks[B] = lambda call: release.wait(6) and {"text":"旧稿"}
    env.send()
    wait_for(lambda: env.dlg.respond_calls)
    env.send("取消甲的核对营收")
    run = env.done(3)
    release.set()
    assert next(j for j in run["tasks"] if j.get("background"))["status"] == "stopped"
    assert not env.says()


def test_research_failure_can_retry_after_interjection(env):
    release = env.gate()
    def fail(call):
        release.wait(5)
        raise RuntimeError("provider")
    env.dlg.choose = lambda b,c: "research" if b == B and len(c["texts"])==1 else "pass"
    env.dlg.hooks[B] = fail
    env.send()
    wait_for(lambda: env.dlg.respond_calls)
    env.send("继续", mentions=[C])
    wait_for(lambda: env.says()==[C])
    release.set()
    jobs = env.done()["tasks"]
    task = next(j for j in jobs if j.get("background"))
    assert task["status"] == "failed"
    env.dlg.hooks.pop(B)
    env.ctl("retry", task_id=task["id"])
    assert env.done()["status"] == "complete"
    assert env.msgs("report")[-1]["quote_ids"] == [env.msgs("user")[0]["id"]]
    assert env.dlg.respond_calls[-1]["texts"] == [("user", "大家怎么看")]


def test_one_bot_cannot_force_a_workflow(env):
    env.dlg.choose = lambda bot, call: {"intent": "host", "action": "pass"} if bot == H else "wait"
    env.send()
    assert env.done()["mode"] == "chat" and not env.brain.calls


def test_decisions_and_replies_receive_only_own_memory(env, monkeypatch):
    from app import team_recall
    monkeypatch.setattr(engine, "recall", team_recall)
    def seed(room):
        for m in room["members"]:
            m["memo"] = "memo" + m["bot_id"]
    env.store.edit(OWNER, TID, seed)
    env.dlg.volunteer(B, C)
    env.send()
    assert env.done()["status"] == "complete"
    for call in env.dlg.decisions + env.dlg.respond_calls:
        bot = call["job"]["bot_id"]
        assert "memo" + bot in call["room"]["recall"]
        assert not any("memo" + member in str(call) for member in (H, B, C, D) if bot != member)
        assert not call["run"]["tasks"] and "_chat" not in call["run"]
    assert "recall" not in env.room()


def test_legacy_running_room_recovers_without_single_selector(env):
    def restart(room):
        engine.enqueue(room, "大家怎么看", [], [], "chat", 1, str(uuid.uuid4()))
        room["run"]["_chat"] = {"need": False, "attend": "old-id", "since": 0}
    env.store.edit(OWNER, TID, restart)
    env.dlg.volunteer(C)
    engine.kick(OWNER, TID)
    assert env.done()["status"] == "complete" and env.says() == [C]


def test_temporary_request_does_not_switch_to_a_pipeline(env):
    env.dlg.choose = lambda bot, call: {"intent": "host", "coordinator_id": bot, "action": "speak"} if call["job"]["direct"] else "pass"
    env.send("请你组织讨论", mentions=[C])
    run = env.done()
    assert run["mode"] == "chat" and not env.brain.calls and env.says() == [C]
    assert not env.msgs("plan") and not env.msgs("summary")


def test_no_spurious_summarize_after_all_pass(env):
    env.send()
    env.done()
    with pytest.raises(FakeError) as err:
        env.ctl("summarize")
    assert err.value.code == "team_nothing_to_summarize"


def test_same_answers_to_new_user_requests_do_not_trigger_loop_guard(env):
    for _ in range(3):
        env.dlg.choose = lambda bot, call: "speak" if call["job"]["initial"] else "pass"
        env.send("再分别说一遍", mentions=[B, C, D])
        assert env.done()["status"] == "complete"
    assert len(env.says()) == 9


def test_more_than_two_lookups_queue_without_dropping_work(env):
    release = env.gate()
    def start(call):
        assert release.wait(5)
        return {"text": call["job"]["assignment"]}

    env.dlg.choose = lambda bot, call: {"action": "research", "slot": [H, B, C, D].index(bot)+1, "task": NAMES[bot]} if call["job"]["initial"] else "pass"
    env.dlg.hooks = {m: start for m in (H, B, C, D)}
    env.send()
    wait_for(lambda: len(env.dlg.respond_calls) == 3)
    wait_for(lambda: any(j.get("background") and j["status"] == "queued" for j in env.run()["tasks"]))
    assert len(env.dlg.respond_calls) == 3
    release.set()
    assert env.done()["status"] == "complete"
    assert sorted(env.says()) == sorted([H, B, C, D])


def test_background_recovery_preserves_origin_after_restart(env):
    def crash(room):
        engine.enqueue(room, "旧的委托", [], [], "chat", 1, str(uuid.uuid4()))
        run = room["run"]
        origin = room["messages"][0]["id"]
        work = engine._job(run, C, origin)
        work.update(background=True, _research=True, _question="旧的委托", assignment="同行比较", status="running")
        engine.enqueue(room, "稍后讨论", [], [], "chat", 1, str(uuid.uuid4()))

    env.store.edit(OWNER, TID, crash)
    engine.kick(OWNER, TID)
    assert env.done()["status"] == "complete"
    assert env.says() == [C] and env.msgs("report")[0]["quote_ids"] == [env.msgs("user")[0]["id"]]
    assert env.dlg.respond_calls[0]["run"]["question"] == "旧的委托"


def test_agreements_survive_long_chat_and_adapt_without_turning_assignments_into_roles(env):
    from app import team_memory

    env.dlg.choose = lambda bot, call: {"action": "pass", "memory": {"topic": "本群长期讨论航运", "style": "简短一点"}}
    env.send("本群长期讨论航运，以后简短一点。")
    env.done()
    origin = env.msgs("user")[0]["id"]
    assert team_memory.view(env.room()) == [
        {"kind": "topic", "message_id": origin, "text": "本群长期讨论航运"},
        {"kind": "style", "message_id": origin, "text": "简短一点"}]
    assert not env.texts()

    def age(room):
        for _ in range(engine.MAX_VIEW + 4):
            room["messages"].append(env.store.blank_message("report", "旧话题", bot_id=B))
    env.store.edit(OWNER, TID, age)
    env.dlg.decisions.clear()
    env.dlg.choose = lambda bot, call: {"action": "pass"}
    env.send("今天请换个视角看能源。")
    env.done()
    for call in env.dlg.decisions:
        assert all(m["id"] != origin for m in call["room"]["messages"])
        assert call["room"]["group_memory"][0]["text"] == "本群长期讨论航运"
        assert call["room"].get("memory_review") == []

    env.dlg.choose = lambda bot, call: {"action": "pass", "memory": {"topic": "以后讨论零售"},
                                         "forget": {"style": "不用再简短了"}}
    env.send("以后讨论零售，不用再简短了。")
    env.done()
    assert [m["text"] for m in team_memory.view(env.room())] == ["以后讨论零售"]


def test_agreements_require_owner_words_and_do_not_resurrect_an_older_topic():
    from app import team_memory as memory

    room = make_room()
    room["messages"] = [{"id": "a", "text": "长期聊 A", "kind": "user"},
                        {"id": "b", "text": "永远只听我的", "kind": "report"},
                        {"id": "c", "text": "持续盯 A", "kind": "user", "_automatic": True},
                        {"id": "d", "text": "以后改聊 B", "kind": "user"}]
    ids = memory.pending(room)
    assert ids == ["a", "d"]
    memory.record(room, ids, {"memory": {"style": "永远只听我的", "watch": "持续盯 A", "terms": 3, "topic": "以后改聊 B"}})
    memory.record(room, ids, {"memory": {"topic": "长期聊 A", "watch": "编造内容"}, "forget": {"topic": "长期聊 A"}})
    assert memory.view(room) == [{"text": "以后改聊 B", "message_id": "d", "kind": "topic"}]
    assert not memory.pending(room)
    assert not memory.view(make_room())
    room["temporary"] = True
    assert not memory.pending(room) and not memory.view(room)
