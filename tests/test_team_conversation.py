"""投研群组聊天模式（5.5）：用假的 store / brain / dialogue / recall 验证事件驱动调度。

覆盖：点名与回复的直接作答、attend 选人与自然结束、不发言不可见、同人/条数/调用上限、新消息立即取代旧一代、
暂停不被打破、检索并发且只回来一次、转入显式模式、调度失败与重试、recall 只进视图。
"""
import copy
import importlib
import sys
import threading
import time
import types
import uuid

import pytest

import app as _app

for _name in ("team_store", "team_brain", "team_dialogue", "team_recall"):  # 其他模块尚未合入时用占位
    try:
        importlib.import_module(f"app.{_name}")
    except ImportError:
        _stub = types.ModuleType(f"app.{_name}")
        sys.modules[f"app.{_name}"] = _stub
        setattr(_app, _name, _stub)

from app import team_engine as engine  # noqa: E402
from app import team_flow as flow  # noqa: E402

OWNER = "o" * 40
TID = str(uuid.uuid4())
H, B, C, D = (str(uuid.uuid4()) for _ in range(4))
NAMES = {H: "主持", B: "甲", C: "乙", D: "丙"}
END = {"action": "end", "bot_id": "", "reply_to": ""}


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
    """聊天用：attend 按剧本依次返回（用完默认 end）；respond 默认说一句话，可按成员挂钩子。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.events = []          # 按调用开始的顺序：("attend",) / ("respond", bot, activity)
        self.attend_calls = []
        self.respond_calls = []
        self.attend_plan = []     # dict 或 callable(call)->dict
        self.hooks = {}           # bot_id -> callable(call)->dict|None，可阻塞/抛错
        self.attend_error = None

    @staticmethod
    def _call(room, run, **extra):
        return {"room": room, "run": run, "texts": [(m["kind"], m["text"]) for m in room["messages"]], **extra}

    def attend(self, owner, room, run, bots):
        call = self._call(room, run, bots=bots)
        with self.lock:
            self.attend_calls.append(call)
            self.events.append(("attend",))
            step = self.attend_plan.pop(0) if self.attend_plan else END
        if self.attend_error:
            raise self.attend_error
        return step(call) if callable(step) else step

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


def pick(bot, reply_to=None):
    def step(call):
        last = call["room"]["messages"][-1]["id"]
        return {"action": "chat", "bot_id": bot, "reply_to": last if reply_to is None else reply_to}
    return step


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


def test_flow_decision_normalizes_anything_unknown_to_end():
    assert flow.decision({"action": "chat", "bot_id": B, "reply_to": "m"}) == {"action": "chat", "bot_id": B,
                                                                              "reply_to": "m"}
    assert flow.decision({"action": "weird"})["action"] == "end"
    assert flow.decision("chat")["action"] == "end"
    assert flow.decision({"action": "summary", "bot_id": 3})["bot_id"] == ""
    assert all(flow.decision({"action": a})["action"] == a for a in flow.ATTEND_ACTIONS)


def test_flow_can_speak_rules():
    msgs = [{"id": "u1", "kind": "user", "bot_id": None}, {"id": "r1", "kind": "report", "bot_id": B}]
    turn = {"said": {C: 2}, "declined": [D]}
    members = [H, B, C, D]
    assert not flow.can_speak(B, members, msgs, turn, set())          # 刚发过言
    assert not flow.can_speak(C, members, msgs, turn, set())          # 一轮两次已满
    assert not flow.can_speak(D, members, msgs, turn, set())          # 不发言后没有新消息
    assert not flow.can_speak(H, members, msgs, turn, {H})            # 正在检索
    assert not flow.can_speak("ghost", members, msgs, turn, set())
    assert flow.can_speak(H, members, msgs, turn, set())
    assert not flow.turn_open({"utts": flow.MAX_UTTERANCES})
    assert flow.turn_open({"utts": 1, "calls": 2, "declines": 0})


# ───────────────────────── 点名与回复 ─────────────────────────

def test_unaddressed_message_attend_picks_one_speaker_then_ends_naturally(env):
    env.dlg.attend_plan = [pick(B)]
    env.dlg.hooks[B] = lambda call: {"mentions": [B, "ghost", C]}
    env.send()
    run = env.done()
    assert run["mode"] == "chat" and run["status"] == "complete" and run["error"] == ""
    msgs = env.msgs()
    assert [m["kind"] for m in msgs] == ["user", "report"]          # 没有 plan / summary / 汇报
    assert msgs[1]["bot_id"] == B and msgs[1]["author"] == "甲" and msgs[1]["quote_ids"] == [msgs[0]["id"]]
    assert msgs[1]["mentions"] == [C]                               # 自己和非成员被清掉
    assert env.kinds_of_events() == ["attend", "respond", "attend"]
    seen = env.dlg.respond_calls[0]["job"]
    assert seen["activity"] == "typing" and seen["direct"] is False and seen["reply_to"] == msgs[0]["id"]
    job = run["tasks"][0]
    assert "activity" not in job and job["status"] == "complete" and job["reply_to"] == msgs[0]["id"]


def test_attend_end_on_fresh_message_is_complete_not_failed(env):
    env.send("谢谢大家")
    run = env.done()
    assert run["status"] == "complete" and run["error"] == "" and run["tasks"] == []
    assert env.kinds_of_events() == ["attend"] and [m["kind"] for m in env.msgs()] == ["user"]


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
    assert env.kinds_of_events() == ["respond"] * 3 + ["attend"]   # 全部答完才轮到 attend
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
    assert env.dlg.events[0] == ("respond", C, "typing")                # 没有 attend 先行：默认回复被引用的成员
    assert env.dlg.respond_calls[0]["job"]["direct"] is True
    assert env.msgs("report")[-1]["quote_ids"] == [env.msgs("user")[0]["id"]]


def test_after_direct_answers_attend_may_add_natural_follow_up(env):
    env.dlg.attend_plan = [pick(C)]
    env.send(mentions=[B])
    env.done()
    assert env.says() == [B, C]
    jobs = env.run()["tasks"]
    assert [(j["bot_id"], j["direct"]) for j in jobs] == [(B, True), (C, False)]
    assert env.kinds_of_events() == ["respond", "attend", "respond", "attend"]


def test_attend_picking_a_non_member_or_unknown_action_ends(env):
    env.dlg.attend_plan = [{"action": "chat", "bot_id": "ghost", "reply_to": ""}]
    env.send()
    assert env.done()["status"] == "complete" and not env.dlg.respond_calls
    env.dlg.attend_plan = [{"action": "nonsense"}]
    env.send("再来")
    assert env.done()["status"] == "complete" and not env.dlg.respond_calls


# ───────────────────────── 不发言 / 上限 ─────────────────────────

def test_declining_is_invisible_and_not_asked_again(env):
    env.dlg.attend_plan = [pick(B), pick(B)]
    env.dlg.hooks[B] = lambda call: {"pass": True, "text": ""}
    env.send()
    run = env.done()
    assert run["status"] == "complete" and run["error"] == ""
    assert [m["kind"] for m in env.msgs()] == ["user"]               # 没有任何可见痕迹
    assert env.kinds_of_events() == ["attend", "respond", "attend"]  # 第二次点到同一个人被拒绝，直接收尾
    assert run["tasks"][0]["status"] == "complete" and "activity" not in run["tasks"][0]


def test_same_speaker_is_not_chosen_back_to_back(env):
    env.dlg.attend_plan = [pick(B), pick(B), pick(B)]
    env.send()
    env.done()
    assert env.says() == [B] and env.kinds_of_events() == ["attend", "respond", "attend"]


def test_one_turn_is_bounded_to_eight_utterances(env):
    order = [B, C, D, H] * 3
    env.dlg.attend_plan = [pick(bot) for bot in order]
    env.send()
    run = env.done()
    assert run["status"] == "complete" and len(env.msgs("report")) == flow.MAX_UTTERANCES
    assert env.kinds_of_events().count("attend") == flow.MAX_UTTERANCES      # 第 8 条之后不再调度
    assert all(env.says().count(b) == 2 for b in (B, C, D, H))


def test_call_budget_ends_quietly(env, monkeypatch):
    monkeypatch.setattr(engine, "MAX_CALLS", 4)
    env.dlg.attend_plan = [pick(B), pick(C), pick(D)]
    env.send()
    run = env.done()
    assert run["calls"] == 4 and run["status"] == "complete" and len(env.msgs("report")) == 2


def test_reply_to_falls_back_to_latest_valid_message(env):
    env.dlg.attend_plan = [pick(B, reply_to="bogus")]
    env.dlg.hooks[B] = lambda call: {"reply_to": "also-bogus"}
    env.send()
    env.done()
    user, report = env.msgs()
    assert report["quote_ids"] == [user["id"]]


# ───────────────────────── 新消息取代旧一代 ─────────────────────────

def test_new_message_preempts_in_flight_speaker_and_keeps_history(env):
    started, release = env.gate(), env.gate()
    env.dlg.attend_plan = [pick(B), pick(C)]
    env.dlg.hooks[B] = lambda call: (started.set(), release.wait(8)) and {"text": "迟到的回答"}
    env.send("第一个问题")
    assert started.wait(5)
    first_run = env.run()["id"]
    t0 = time.monotonic()
    env.send("第二个问题")
    wait_for(lambda: C in env.says(), 4)
    assert time.monotonic() - t0 < 4                       # 没有等被取代的 B
    release.set()
    run = env.done()
    assert run["id"] == first_run and run["status"] == "complete"
    assert env.texts("user") == ["第一个问题", "第二个问题"] and env.texts() == ["乙说"]
    assert [j["bot_id"] for j in run["tasks"]] == [C]       # 被取代的任务直接丢弃，不留“失败”
    c_view = [c for c in env.dlg.respond_calls if c["job"]["bot_id"] == C][0]
    assert [t for k, t in c_view["texts"] if k == "user"] == ["第一个问题", "第二个问题"]


def test_new_message_preempts_in_flight_attend(env):
    started, release = env.gate(), env.gate()
    env.dlg.attend_plan = [gated(started, release, pick(D)), pick(B)]
    env.send("第一个问题")
    assert started.wait(5)
    env.send("第二个问题")
    wait_for(lambda: B in env.says(), 4)
    release.set()
    run = env.done()
    assert env.says() == [B] and run["status"] == "complete"      # 迟到的 attend 决定（选 D）被丢弃


def test_new_message_replaces_pending_everyone_queue(env):
    started, release = env.gate(), env.gate()
    env.dlg.hooks[B] = lambda call: (started.set(), release.wait(8)) and {"text": "迟到"}
    env.send("全体", mentions=[B, C, D])
    assert started.wait(5)
    env.send("只问丙", mentions=[D])
    wait_for(lambda: D in env.says(), 4)
    release.set()
    run = env.done()
    assert env.says() == [D] and [j["bot_id"] for j in run["tasks"]] == [D]


def test_new_message_while_paused_keeps_paused_until_resume(env):
    started, release = env.gate(), env.gate()
    env.dlg.attend_plan = [gated(started, release, pick(D)), pick(B)]
    env.send("第一个问题")
    assert started.wait(5)
    env.ctl("pause")
    env.send("第二个问题")
    release.set()
    wait_for(lambda: not engine._live, 5)
    assert env.run()["status"] == "paused" and not env.dlg.respond_calls
    assert env.texts("user") == ["第一个问题", "第二个问题"]
    env.ctl("resume")
    run = env.done()
    assert run["status"] == "complete" and env.says() == [B]


def test_stop_drops_late_chat_results(env):
    started, release = env.gate(), env.gate()
    env.dlg.attend_plan = [pick(B)]
    env.dlg.hooks[B] = lambda call: (started.set(), release.wait(8)) and {"text": "停止后才回来"}
    env.send()
    assert started.wait(5)
    env.ctl("stop")
    release.set()
    wait_for(lambda: not engine._live, 5)
    time.sleep(0.2)
    assert env.run()["status"] == "stopped" and env.says() == []


# ───────────────────────── 检索 ─────────────────────────

def test_research_runs_concurrently_and_returns_once_to_trigger_reactions(env):
    started, release = env.gate(), env.gate()
    env.dlg.attend_plan = [pick(B), pick(C)]          # 之后默认结束

    def b_hook(call):
        if call["job"]["activity"] == "researching":
            started.set()
            assert release.wait(8)
            return {"text": "查到了", "sources": [{"title": "财报", "url": "https://example.com/r", "excerpt": "x"}]}
        return {"research": True, "text": "这句话不该发出"}

    env.dlg.hooks[B] = b_hook
    env.send()
    wait_for(lambda: C in env.says(), 5)                 # 检索还卡着，别人已经接着聊了
    assert started.is_set() and env.run()["status"] == "running"
    jobs = env.run()["tasks"]
    assert [(j["bot_id"], j["status"], j.get("activity")) for j in jobs] == [
        (B, "complete", None), (B, "running", "researching"), (C, "complete", None)]
    assert "查到了" not in env.texts() and "这句话不该发出" not in env.texts()
    release.set()
    run = env.done()
    assert run["status"] == "complete" and env.texts() == ["乙说", "查到了"]
    found = env.msgs("report")[-1]
    assert found["bot_id"] == B and found["sources"][0]["url"] == "https://example.com/r"
    assert found["quote_ids"] == [env.msgs("user")[0]["id"]]
    researching = [e for e in env.dlg.events if e == ("respond", B, "researching")]
    assert len(researching) == 1                         # 检索结果只回来一次
    assert env.kinds_of_events().count("attend") == 4    # 发言请求后、乙说完后、检索回来后都重新判断
    assert env.kinds_of_events()[-1] == "attend"         # 检索结果落地后触发了反应判断
    for call in env.dlg.respond_calls:
        assert call["run"]["tasks"] == []                # 内部任务不进提示词
    allowed_keys = {"bot_id", "status", "activity", "declined"}
    for call in env.dlg.attend_calls:
        for task in call["run"]["tasks"]:
            assert set(task) <= allowed_keys             # attend 只拿到脱敏后的字段
    assert any(task.get("activity") == "researching"
               for call in env.dlg.attend_calls
               for task in call["run"]["tasks"])         # 有发言者看到了检索中的状态


def test_research_never_blocks_other_speakers_even_if_it_hangs_then_times_out(env, monkeypatch):
    monkeypatch.setattr(engine, "JOB_TIMEOUT", 0.6)
    hang = env.gate()
    env.dlg.attend_plan = [pick(B), pick(C)]

    def b_hook(call):
        if call["job"]["activity"] == "researching":
            hang.wait(8)
            return {"text": "超时后才回来"}
        return {"research": True}

    env.dlg.hooks[B] = b_hook
    env.send()
    run = env.done(8)
    assert env.says() == [C]
    assert run["status"] == "partial" and run["error"] == "调用超时，请重试"
    research = [j for j in run["tasks"] if j.get("_research")][0]
    assert research["status"] == "failed" and "activity" not in research
    assert any("调用超时" in t for t in env.texts("system"))
    assert not any("未能完成" in t for t in env.texts("system"))
    hang.set()
    time.sleep(0.2)
    assert "超时后才回来" not in env.texts()


def test_research_request_over_budget_falls_back_to_text(env):
    env.dlg.attend_plan = [pick(B), pick(C), pick(D)]

    def hook(call):
        if call["job"]["activity"] == "researching":
            return {"text": "查完了"}
        return {"research": True, "text": "先直接说"}

    env.dlg.hooks[B] = env.dlg.hooks[C] = env.dlg.hooks[D] = hook
    env.send()
    run = env.done(8)
    researching = [e for e in env.dlg.events if e[0] == "respond" and e[2] == "researching"]
    assert len(researching) == flow.MAX_RESEARCH                      # 第三次检索请求超出上限，不递归检索
    assert sorted(env.texts()) == sorted(["先直接说", "查完了", "查完了"]) and run["status"] == "complete"
    assert [m["bot_id"] for m in env.msgs("report") if m["text"] == "先直接说"] == [D]


# ───────────────────────── 显式模式 ─────────────────────────

def test_attend_can_switch_to_explicit_pipeline_with_old_semantics(env):
    env.dlg.attend_plan = [pick(B), {"action": "review", "bot_id": "", "reply_to": ""}]
    env.send()
    run = env.done()
    assert run["mode"] == "review" and run["status"] == "complete"
    assert [c["kind"] for c in env.brain.calls] == ["speak"] * 6 + ["summary"]
    kinds = [m["kind"] for m in env.msgs()]
    assert kinds.count("challenge") == 3 and kinds[-1] == "summary" and env.says()[0] == B
    assert len(env.dlg.respond_calls) == 1                           # 切换后不再走聊天通道


def test_attend_host_switch_runs_plan_speak_summary(env):
    env.dlg.attend_plan = [{"action": "host", "bot_id": "", "reply_to": ""}]
    env.send("请出一份研报")
    run = env.done()
    assert run["mode"] == "host" and run["status"] == "complete"
    assert [m["kind"] for m in env.msgs()] == ["user", "plan", "report", "report", "report", "summary"]
    assert not env.dlg.respond_calls and len(env.dlg.attend_calls) == 1
    assert all(c["run"]["mode"] == "host" and "recall" not in c["room"] for c in env.brain.calls)


def test_attend_explicit_summary_works_for_a_fresh_request(env):
    env.dlg.attend_plan = [{"action": "summary", "bot_id": "", "reply_to": ""}]
    env.send("帮我总结一下")
    run = env.done()
    assert run["mode"] == "chat" and run["status"] == "complete" and run["error"] == ""
    assert [m["kind"] for m in env.msgs()] == ["user", "summary"] and env.msgs("summary")[0]["bot_id"] == H
    assert [c["kind"] for c in env.brain.calls] == ["summary"] and env.kinds_of_events() == ["attend"]


def test_explicit_mode_one_off_on_idle_room_keeps_old_pipeline(env):
    env.send("研究一下", mode="host")
    run = env.done()
    assert run["mode"] == "host" and run["status"] == "complete"
    assert [c["kind"] for c in env.brain.calls] == ["plan", "speak", "speak", "speak", "summary"]
    assert not env.dlg.attend_calls and not env.dlg.respond_calls


def test_explicit_mode_during_active_chat_takes_over(env):
    started, release = env.gate(), env.gate()
    env.dlg.attend_plan = [gated(started, release, pick(B))]
    env.send("先聊聊")
    assert started.wait(5)
    env.send("正式分析", mode="parallel")
    run = env.done()
    release.set()
    assert run["mode"] == "parallel" and run["status"] == "complete"
    assert sorted(c["bot"] for c in env.brain.calls if c["kind"] == "speak") == sorted([B, C, D])
    assert env.texts("user") == ["先聊聊", "正式分析"] and not env.dlg.respond_calls


# ───────────────────────── 失败与重试 ─────────────────────────

def test_attend_failure_is_safe_and_retry_asks_again(env):
    env.dlg.attend_error = RuntimeError("boom secret")
    env.send()
    run = env.done()
    assert run["status"] == "failed" and run["error"] == "调用失败，请稍后重试"
    assert any("对话调度未能完成" in t and "boom" not in t for t in env.texts("system"))
    env.dlg.attend_error = None
    env.dlg.attend_plan = [pick(B)]
    env.ctl("retry")
    run = env.done()
    assert run["status"] == "complete" and run["error"] == "" and env.says() == [B]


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
    job = run["tasks"][0]
    assert job["status"] == "failed" and "activity" not in job
    boom["on"] = False
    env.ctl("retry")
    run = env.done()
    assert run["status"] == "complete" and env.says() == [B] and run["tasks"][0]["status"] == "complete"


def test_direct_target_must_answer_so_an_empty_pass_fails_it(env):
    env.dlg.hooks[B] = lambda call: {"pass": True, "text": ""}
    env.send(mentions=[B])
    run = env.done()
    assert run["status"] == "failed" and env.says() == []


# ───────────────────────── 视图与 recall ─────────────────────────

def test_recall_goes_only_into_the_speaker_view_and_is_never_persisted(env):
    env.rec.mutate = True
    env.dlg.attend_plan = [pick(B)]
    env.send()
    run = env.done()
    assert run["status"] == "complete" and len(env.rec.calls) == 1
    speak, attend = env.dlg.respond_calls[0], env.dlg.attend_calls[0]
    assert speak["room"]["recall"] == "回忆文本" and "recall" not in attend["room"]
    assert speak["run"]["tasks"] == [] and "_chat" not in speak["run"]
    call = env.rec.calls[0]
    assert call["job"]["id"] == run["tasks"][0]["id"] and call["room"]["host_id"] == H
    assert call["run"]["tasks"] and [m["kind"] for m in call["visible"]] == ["user"]
    room = env.room()
    assert "recall" not in room and not any("recall" in m for m in room["messages"])
    assert room["name"] == "测试群" and room["messages"] and run["status"] == "complete"   # hydrate 改不动真实房间


def test_recall_failure_only_costs_the_recall(env):
    env.rec.error = RuntimeError("db down")
    env.dlg.attend_plan = [pick(B)]
    env.send()
    assert env.done()["status"] == "complete"
    assert env.dlg.respond_calls[0]["room"]["recall"] == "" and env.says() == [B]


def test_pipeline_modes_never_get_recall_or_dialogue(env):
    env.send(mode="parallel")
    env.done()
    assert not env.rec.calls and all("recall" not in c["room"] for c in env.brain.calls)


def test_group_model_override_reaches_attend_and_respond(env):
    def seed(room):
        room["model"] = "group-model"
    env.store.edit(OWNER, TID, seed)
    env.dlg.attend_plan = [pick(B)]
    env.send()
    env.done()
    for call in env.dlg.attend_calls + env.dlg.respond_calls:
        assert {b["model"] for b in call["bots"].values()} == {"group-model"}
        assert {b["reasoning_effort"] for b in call["bots"].values()} == {None}


def test_chat_mode_is_accepted_and_request_id_is_idempotent(env):
    rid = env.send("你好")
    env.send("你好", rid=rid)
    env.done()
    assert env.texts("user") == ["你好"] and env.run()["mode"] == "chat"
    with pytest.raises(FakeError):
        env.store.edit(OWNER, TID, lambda r: engine.enqueue(r, "x", [], [], "bogus", 2, str(uuid.uuid4())))
