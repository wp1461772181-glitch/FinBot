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
    assert len(flow.direct_targets(many, many, [], [])) == flow.MAX_UTTERANCES


def test_flow_reply_target_fallbacks_to_latest_valid_message():
    msgs = [{"id": "u1", "kind": "user", "bot_id": None}, {"id": "r1", "kind": "report", "bot_id": B},
            {"id": "p1", "kind": "plan", "bot_id": H}, {"id": "s1", "kind": "system", "bot_id": None}]
    assert flow.reply_target(msgs, "u1") == "u1"
    assert flow.reply_target(msgs, "nope", "r1") == "r1"
    assert flow.reply_target(msgs, "p1", "s1") == "r1"                # 分派和系统提示不是对话
    assert flow.reply_target(msgs, None, speaker=B) == "u1"           # 尽量不回复自己
    assert flow.reply_target([], "x") == ""


def test_everyone_mention_answers_sequentially_each_seeing_the_previous(env):
    started, release = env.gate(), env.gate()
    env.dlg.hooks[B] = lambda call: (started.set(), release.wait(8)) and None
    env.send(mentions=[B, C, D])
    assert started.wait(5)
    jobs = env.run()["tasks"]
    assert [(j["bot_id"], j["activity"], j["direct"]) for j in jobs] == [
        (B, "typing", True), (C, "listening", True), (D, "listening", True)]
    assert env.dlg.events == [("respond", B, "typing")]            # 只有一个在说，其余在听
    release.set()
    run = env.done()
    assert run["status"] == "complete" and env.says() == [B, C, D]
    assert env.kinds_of_events() == ["respond"] * 3 + ["consider"] * 3
    c_view, d_view = env.dlg.respond_calls[1], env.dlg.respond_calls[2]
    assert c_view["texts"][-1] == ("report", "甲说")
    assert d_view["texts"][-2:] == [("report", "甲说"), ("report", "乙说")]
    user_id = env.msgs("user")[0]["id"]
    assert all(m["quote_ids"] == [user_id] for m in env.msgs("report"))


def test_reply_to_a_bot_message_defaults_to_that_bot(env):
    def seed(room):
        room["messages"].append(FakeStore.blank_message("report", "我的看法", bot_id=C, author="乙"))
    env.store.edit(OWNER, TID, seed)
    quoted = env.msgs()[0]["id"]
    env.send("为什么？", quotes=[quoted])
    run = env.done()
    assert run["status"] == "complete" and env.says() == [C, C]       # 种子消息 + 这次的回答
    assert env.dlg.events[0] == ("respond", C, "typing")                # 没有选人过程：默认回复被引用的成员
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


def test_stop_at_budget_without_forced_summary(env):
    env.dlg.volunteer(*([H, B, C, D] * 6))
    env.send()
    run = env.done()
    assert run["status"] == "complete" and run["calls"] <= flow.MAX_TURN_CALLS
    assert len(env.says()) == flow.MAX_UTTERANCES and not env.msgs("summary")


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
    env.send("旧问题", mentions=[B, D] if stop_at == "direct" else [])
    assert started.wait(4)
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


def test_research_returns_to_author_only_for_revision(env):
    release = env.gate()
    evidence = [{"title": "价格", "url": "", "excerpt": "73"}]

    def choose(bot, call):
        if call["job"]["initial"]:
            return {B: "research", C: "speak"}.get(bot, "pass")
        return "pass"

    def report(call):
        if call["job"]["activity"] == "researching":
            release.wait(5)
            return {"text": "旧稿 [1]", "sources": evidence}
        assert call["job"]["draft"]["sources"] == evidence
        assert ("report", "乙说") in call["texts"]
        return {"text": "更新 [1]", "sources": evidence}

    env.dlg.choose, env.dlg.hooks[B] = choose, report
    env.send()
    wait_for(lambda: env.says() == [C], 3)
    release.set()
    assert env.done()["status"] == "complete"
    assert env.texts() == ["乙说", "更新 [1]"] and env.msgs("report")[-1]["sources"] == evidence
    assert sum(e[-1] == "researching" for e in env.dlg.events) == 1
    assert all("旧稿" not in str(c["room"]) for c in env.dlg.decisions + env.dlg.respond_calls)


def test_research_is_bounded_and_does_not_recurse(env):
    env.dlg.choose = lambda bot, call: "research" if call["job"]["initial"] else "pass"
    env.send()
    run = env.done()
    assert run["status"] == "complete"
    assert sum(e[-1] == "researching" for e in env.dlg.events) == flow.MAX_RESEARCH


@pytest.mark.parametrize("mode", ["host", "parallel", "review", "debate", "summary"])
def test_explicit_workflow_with_temporary_chair(env, mode):
    env.dlg.choose = lambda bot, call: {"action": "wait", "intent": mode, "coordinator_id": B}
    env.send("这次请甲组织")
    run = env.done()
    assert run["status"] == "complete" and env.room()["host_id"] == H
    assert env.msgs("summary")[-1]["bot_id"] == B
    if mode == "host":
        assert env.msgs("plan")[0]["bot_id"] == B and set(env.says()) == {H, C, D}
    assert all(c["room"]["host_id"] == B and "recall" not in c["room"] for c in env.brain.calls)
    env.dlg.choose = lambda bot, call: "pass"
    env.send()
    assert env.done()["mode"] == "chat" and env.room()["host_id"] == H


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


def test_addressed_member_gets_only_a_temporary_delegation(env):
    env.dlg.choose = lambda bot, call: {"intent": "host", "coordinator_id": bot, "action": "speak"}
    env.send("请你临时主持这次调研并分工", mentions=[C])
    run = env.done()
    assert run["status"] == "complete" and run["coordinator_id"] == C
    assert [c["job"]["bot_id"] for c in env.dlg.decisions] == [C]
    assert env.msgs("plan")[0]["bot_id"] == C and env.msgs("summary")[0]["bot_id"] == C
    assert set(env.says()) == {B, D, H} and env.room()["host_id"] == H
    env.dlg.choose = lambda bot, call: "pass"
    env.send()
    assert "coordinator_id" not in env.done()


def test_no_spurious_summarize_after_all_pass(env):
    env.send()
    env.done()
    with pytest.raises(FakeError) as err:
        env.ctl("summarize")
    assert err.value.code == "team_nothing_to_summarize"
