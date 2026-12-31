"""投研群组的编排引擎（5.1-5.4）：把一条用户消息变成一次有界的多成员研讨。

状态全部放在房间 dict 的 ``run`` 里，公开字段见接口约定，引擎私有字段以 ``_`` 开头（API 会递归剔除）：

* run: ``_gen`` 代次（停止/汇总/恢复崩溃时递增，过期的回包按它丢弃）、``_stage`` 当前阶段序号、
  ``_kind`` 阶段类型（plan/round/summary）、``_extra`` 是否插话阶段、``_inbox`` 待处理插话、
  ``_plan`` 主持人分派、``_names`` 成员名。
* job: ``_stage``、``_kind``（plan/speak/summary）、``_attempt``（每次领取 +1，防止超时后的迟到回包）。
* msg: ``_stage``、``_job_id``、``_round``、``_request_id``。

阶段规则：同一阶段的任务并发执行，彼此看不到对方的结果（按 ``_stage`` 过滤，重试/重启也一样）；
后一阶段能看到之前所有阶段。锁只在改状态时持有（store.edit），模型调用都在锁外。
``enqueue``/``control`` 只改传入的 room，由 API 在 store.edit 里调用，之后再调 ``kick``。

群聊（5.7）：前台成员自主判断，已认领的研究可以跨插话继续。
旧的阶段处理仅为历史运行和内部兼容保留，普通消息与定时消息都走群聊。
"""
from __future__ import annotations

import contextvars
import copy
import logging
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Any

from . import team_brain as brain
from . import team_dialogue as dialogue
from . import team_flow as flow
from . import team_recall as recall, team_memory
from . import team_store as store

log = logging.getLogger(__name__)

__all__ = ["enqueue", "control", "kick"]

MODES = ("chat", "host", "parallel", "debate", "review", "free")
ACTIONS = ("pause", "resume", "stop", "retry", "summarize", "cancel_task")
ACTIVE = ("queued", "running", "paused")
AGENT_KINDS = ("plan", "report", "challenge", "summary")

MAX_CALLS = 36          # 单次研讨最多发起的模型调用（含重试）
MAX_STAGES = 10         # 单次研讨最多阶段数
MAX_TEXT = 6000         # 用户消息长度
MAX_REPLY = 12000       # 单条成员回复长度
MAX_SOURCES = 8
MAX_FANOUT = 3          # 自由模式一次最多点名几位
MAX_INBOX = 6
MAX_VIEW = 200          # 交给大脑的历史消息条数
MAX_QUOTED = 10         # 另外带上的、超出窗口但被明确引用的旧消息条数
AUTO_CALL_GUARD = 192    # 异常消耗时暂停并提示，用户可继续
REPEAT_GUARD = 3
RESEARCH_CONCURRENCY = 3  # 同时查资料的任务数，排队的任务不丢弃
MAX_STEPS = 800         # 单个驱动线程的循环上限（聊天模式每个调用完成都算一步）
REQUEST_MEMORY = 100
JOB_TIMEOUT = 320.0     # 一批任务的等待上限（秒）
POLL = 1.0              # 等待期间检查是否被停止/取代的间隔（秒）
DRIVER_WORKERS = 4
CALL_WORKERS = 8

PLAN_ASSIGNMENT = "拆解问题，指定参与成员并分派任务"
REPORT_ASSIGNMENT = "围绕用户问题独立给出你的研判与依据"
CHALLENGE_ASSIGNMENT = "阅读上一轮其他成员的观点，指出分歧与风险，并修正你的结论"
FREE_ASSIGNMENT = "直接回应用户的提问"
FREE_FOLLOW_ASSIGNMENT = "回应上一位成员对你的提问，简短作答"
SUMMARY_ASSIGNMENT = "汇总共识、分歧与后续行动"
CHAT_DIRECT_ASSIGNMENT = "用户点名了你，直接回应"
CHAT_ASSIGNMENT = "像群聊一样自然回应；没有要补充的可以不发言"
RESEARCH_ASSIGNMENT = "检索补充资料，再把结论带回对话"
CONSIDER_ASSIGNMENT = "读完最新对话，自己决定要不要开口"
TIMELINE = ("user", "report", "challenge", "summary")   # 算作“新帖”的消息；系统提示和主持人分派不算
OPEN = ("queued", "running")
CONSIDER_TIMEOUT = 35.0  # 单个成员读消息的超时上限

_lock = threading.Lock()
_live: dict[tuple[str, str], dict[str, Any]] = {}
_pool_lock = threading.Lock()
_pools: dict[str, ThreadPoolExecutor] = {}


# ───────────────────────── 小工具 ─────────────────────────

def _clip(value: Any, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _members(room: dict) -> list[str]:
    return [m["bot_id"] for m in room.get("members") or []]


def _strip(obj: Any) -> Any:
    """递归去掉以 _ 开头的私有键。"""
    if isinstance(obj, dict):
        return {k: _strip(v) for k, v in obj.items() if not (isinstance(k, str) and k.startswith("_"))}
    if isinstance(obj, list):
        return [_strip(v) for v in obj]
    return obj


def _canonical_uuid(value: Any, code: str) -> str:
    try:
        parsed = str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        raise store.TeamError(code, 400) from None
    if parsed != str(value).lower():
        raise store.TeamError(code, 400)
    return parsed


def _name(run: dict, bot_id: str | None) -> str:
    return (run.get("_names") or {}).get(bot_id) or "成员"


_ERROR_TEXT = {
    "provider_insufficient_balance": "模型余额不足，请充值后重试",
    "provider_invalid_key": "模型密钥无效，请检查成员的模型设置",
    "provider_key_missing": "模型密钥未配置，请检查成员的模型设置",
    "provider_timeout": "模型响应超时，请重试",
    "timeout": "调用超时，请重试",
    "provider_rate_limited": "模型请求过于频繁，请稍后重试",
    "rate_limited": "模型请求过于频繁，请稍后重试",
    "unknown_model": "模型不存在或不可用，请检查成员的模型设置",
    "provider_unknown_model": "模型不存在或不可用，请检查成员的模型设置",
    "tool_limit": "工具调用次数超出上限",
    "plan_unparseable": "主持人的分派结果无法解析，请重试",
}


def _safe_error(exc: BaseException) -> str:
    """只给用户一句固定的话：已知的大脑错误码映射成简短分类，其余一律通用提示，不透出 str(exc)、供应商或内部细节。"""
    if isinstance(exc, TimeoutError):
        return "调用超时，请重试"
    if any(c.__name__ == "TeamBrainError" for c in type(exc).__mro__):
        code = getattr(exc, "code", None)
        if isinstance(code, str) and code in _ERROR_TEXT:
            return _ERROR_TEXT[code]
    return "调用失败，请稍后重试"


def _sys(room: dict, run: dict, text: str) -> None:
    msg = store.blank_message("system", text, run_id=run["id"])
    msg["_stage"] = run.get("_stage", 0)
    room["messages"].append(msg)


def _touch(run: dict) -> None:
    run["updated_at"] = store.now()


# ───────────────────────── 入口：enqueue ─────────────────────────

def enqueue(room: dict, text: str, mentions: list[str], quote_ids: list[str], mode: str, rounds: int,
            request_id: str, *, automatic: bool = False) -> None:
    """记录用户消息；没有进行中的研讨就开一个新的，有就作为插话在下一阶段处理。同一 request_id 只生效一次。"""
    rid = _canonical_uuid(request_id, "team_request_invalid")
    seen: list[str] = room.setdefault("_requests", [])
    if rid in seen:
        return
    text = _clip(text, MAX_TEXT + 1)
    if not text:
        raise store.TeamError("team_text_empty", 400)
    if len(text) > MAX_TEXT:
        raise store.TeamError("team_text_too_long", 400)
    if mode not in MODES:
        raise store.TeamError("team_mode_invalid", 400)
    if isinstance(rounds, bool) or not isinstance(rounds, int) or not 1 <= rounds <= 3:
        raise store.TeamError("team_rounds_invalid", 400)
    member_ids = _members(room)
    if not isinstance(mentions, list) or not isinstance(quote_ids, list):
        raise store.TeamError("team_input_invalid", 400)
    targets: list[str] = []
    for bot_id in mentions:
        if bot_id not in member_ids:
            raise store.TeamError("team_mention_invalid", 400)
        if bot_id not in targets:
            targets.append(bot_id)
    known = {m["id"] for m in room.get("messages") or []}
    quotes: list[str] = []
    for quote_id in quote_ids:
        if quote_id not in known:
            raise store.TeamError("team_quote_invalid", 400)
        if quote_id not in quotes:
            quotes.append(quote_id)

    run = room.get("run")
    active = bool(run) and run["status"] in ACTIVE
    chat_live = active and run["mode"] == "chat"
    if active and not chat_live and len(run.get("_inbox") or []) >= MAX_INBOX:
        raise store.TeamError("team_inbox_full", 429)
    new_run = None
    if not active:
        new_run = _new_chat_run(room, text, targets, rounds) if mode == "chat" \
            else _new_run(room, text, targets, mode, rounds)
    live = run if active else new_run
    msg = store.blank_message("user", text, run_id=live["id"], author="我", mentions=targets, quote_ids=quotes)
    msg["_request_id"] = rid
    if automatic:
        msg["_automatic"] = True
    msg["_stage"] = max(live.get("_stage", 0), 0)
    room["messages"].append(msg)
    if chat_live:
        _chat_turn(room, run, msg, mode, quotes, rounds)
    elif active:
        run.setdefault("_inbox", []).append({"message_id": msg["id"], "targets": targets, "text": _clip(text, 500)})
        _touch(run)
    else:
        room["run"] = new_run
        if mode == "chat":
            _chat_begin(room, new_run, msg, quotes)
    seen.append(rid)
    del seen[:-REQUEST_MEMORY]


def _chair(room: dict, run: dict) -> str:
    return run.get("coordinator_id") or room["host_id"]


def _first_items(room: dict, mode: str, targets: list[str]) -> tuple[str, int, list[tuple[str, str]]]:
    """显式模式的第一个阶段：(阶段类型, 轮次, [(成员, 任务)])。"""
    host = room["host_id"]
    members = _members(room)
    specialists = [m for m in members if m != host]
    if mode == "host" and not targets:
        return "plan", 0, [(host, PLAN_ASSIGNMENT)]
    if mode == "free":
        return "round", 1, [(b, FREE_ASSIGNMENT) for b in (targets or [host])]
    pool = {"host": specialists, "parallel": specialists, "review": specialists, "debate": members}[mode]
    return "round", 1, [(b, REPORT_ASSIGNMENT) for b in (targets or pool)]


def _new_run(room: dict, text: str, targets: list[str], mode: str, rounds: int) -> dict:
    t = store.now()
    run = {
        "id": store.uid(), "status": "queued", "mode": mode,
        "rounds": rounds if mode in ("debate", "review", "free") else 1,
        "round": 0, "question": text, "targets": targets, "tasks": [],
        "created_at": t, "updated_at": t, "error": "", "calls": 0,
        "_gen": 0, "_stage": -1, "_kind": "", "_extra": False, "_inbox": [], "_plan": {}, "_names": {},
    }
    _open(run, *_first_items(room, mode, targets))
    if not run["tasks"]:
        raise store.TeamError("team_no_participants", 400)
    return run


# ───────────────────────── 入口：control ─────────────────────────

def control(room: dict, action: str, run_id: str, task_id: str | None = None, bot_id: str | None = None) -> None:
    if action not in ACTIONS:
        raise store.TeamError("team_action_invalid", 400)
    run = room.get("run")
    if not run or run["id"] != run_id:
        raise store.TeamError("team_run_stale", 409)
    status = run["status"]
    if action == "cancel_task":
        job = _find(run, task_id)
        if not job:
            raise store.TeamError("team_task_missing", 404)
        _cancel(job)
    elif action == "pause":
        if status == "paused":
            return
        if status not in ("queued", "running"):
            raise store.TeamError("team_run_finished", 409)
        run["status"] = "paused"
    elif action == "resume":
        if status in ("queued", "running"):
            return
        if status != "paused":
            raise store.TeamError("team_run_finished", 409)
        if run.pop("pause_reason", None):
            _chat(run).update(calls=0, repeats=0)
            run["window_calls"] = 0
        run["status"] = "running"
    elif action == "stop":
        if status == "stopped":
            return
        if status not in ACTIVE:
            raise store.TeamError("team_run_finished", 409)
        _halt(run)
        run.pop("pause_reason", None)
        run["status"] = "stopped"
        run["_inbox"] = []
        _sys(room, run, "研讨已被用户停止")
    elif action == "summarize":
        # 兼容旧页面。群聊里只补一条正常请求，不打断已认领工作。
        if run["mode"] == "chat":
            if not any(m.get("bot_id") and m.get("kind") == "report" for m in room["messages"]):
                raise store.TeamError("team_nothing_to_summarize", 409)
            enqueue(room, "请总结刚才的讨论。", [], [], "chat", 1, store.uid())
        else:
            _force_summary(room, run)
    else:
        _retry(room, run, task_id, bot_id)
    _touch(run)


def _halt(run: dict) -> None:
    """让所有未完成任务作废：代次 +1，在途回包会被丢弃。"""
    run["_gen"] = run.get("_gen", 0) + 1
    for job in run["tasks"]:
        if job["status"] in ("queued", "running"):
            job["status"] = "stopped"
    if run.get("_chat"):
        run["_chat"].update(done=True)


def _force_summary(room: dict, run: dict) -> None:
    if not any(j["_kind"] == "speak" and j["status"] == "complete"
               and (run["mode"] != "chat" or j.get("_published")) for j in run["tasks"]):
        raise store.TeamError("team_nothing_to_summarize", 409)
    last = run["tasks"][-1]
    if last["_kind"] == "summary" and last["status"] in ("queued", "running", "complete"):
        return
    if run["status"] == "stopped":
        raise store.TeamError("team_run_finished", 409)
    _halt(run)
    run["_inbox"] = []
    _open(run, "summary", run["round"], [(_chair(room, run), SUMMARY_ASSIGNMENT)], force=True)
    run["status"] = "running"
    run["error"] = ""


def _retry(room: dict, run: dict, task_id: str | None, bot_id: str | None) -> None:
    if run["status"] == "stopped":
        raise store.TeamError("team_run_stopped", 409)
    if bot_id is not None:
        if not task_id:
            raise store.TeamError("team_task_required", 400)
        if bot_id not in _members(room):
            raise store.TeamError("team_bot_invalid", 400)
    if task_id is not None and not any(j["id"] == task_id for j in run["tasks"]):
        raise store.TeamError("team_task_missing", 404)
    failed = [j for j in run["tasks"] if j["status"] == "failed" and (task_id is None or j["id"] == task_id)]
    if run["mode"] == "chat":
        since = _chat(run)["since"]
        failed = [j for j in failed if j["_stage"] >= since or j.get("background")]
    if not failed:
        raise store.TeamError("team_nothing_to_retry", 409)
    for job in failed:
        job["status"] = "queued"
        job["error"] = ""
        job.pop("_basis", None)
        job.pop("_draft", None)
        if job["_kind"] == "consider":
            job["initial"] = job.get("direct", False)
        if "direct" in job:
            job["activity"] = "researching" if job.get("_research") else "listening"
        if bot_id:
            job["bot_id"] = bot_id
    if run["status"] in ("partial", "failed", "complete"):
        run["status"] = "running"
    run["error"] = ""
    # 汇总已经做过而被重试的是前面的成员：之后补一次新的汇总
    summary_open = any(j["_kind"] == "summary" and j["status"] in ("queued", "running") for j in run["tasks"])
    if run["mode"] != "chat" and run["_kind"] == "summary" and not summary_open \
            and any(j["_kind"] != "summary" for j in failed):
        _open(run, "summary", run["round"], [(_chair(room, run), SUMMARY_ASSIGNMENT)], force=True)


# ───────────────────────── 阶段与任务 ─────────────────────────

def _open(run: dict, kind: str, rnd: int, items: list[tuple[str, str]], extra: bool = False,
          force: bool = False) -> bool:
    """开一个新阶段并放入排队任务；超过阶段上限（强制汇总除外）或没有任务时返回 False。"""
    stage = run["_stage"] + 1
    if not items or (stage - run.get("_base", 0) >= MAX_STAGES and not force):
        return False
    run.update(_stage=stage, _kind=kind, _extra=extra, round=rnd)
    job_kind = {"plan": "plan", "round": "speak", "summary": "summary"}[kind]
    for bot_id, assignment in items:
        run["tasks"].append({
            "id": store.uid(), "bot_id": bot_id, "round": rnd, "assignment": _clip(assignment, 500),
            "status": "queued", "error": "", "_stage": stage, "_kind": job_kind, "_attempt": 0,
        })
    return True


def _done_speakers(run: dict) -> list[str]:
    seen: list[str] = []
    for job in run["tasks"]:
        if job["_kind"] == "speak" and job["round"] == run["round"] and job["status"] == "complete" \
                and job["bot_id"] not in seen:
            seen.append(job["bot_id"])
    return seen


def _natural(room: dict, run: dict) -> tuple | None:
    """不考虑插话时的下一阶段；None 表示该收尾了。"""
    kind, mode, host = run["_kind"], run["mode"], _chair(room, run)
    if kind == "plan":
        if not any(j["_kind"] == "plan" and j["status"] == "complete" for j in run["tasks"]):
            return None
        plan = run.get("_plan") or {}
        return ("round", 1, [(b, a) for b, a in plan.items()])
    if kind != "round":
        return None
    has_summary = any(j["_kind"] == "summary" and j["status"] == "complete" for j in run["tasks"])
    if run["_extra"] and has_summary:
        return None
    speakers = _done_speakers(run)
    if mode in ("debate", "review") and run["round"] < run["rounds"] and len(speakers) >= 2:
        return ("round", run["round"] + 1, [(b, CHALLENGE_ASSIGNMENT) for b in speakers])
    if mode == "free":
        if run["round"] >= run["rounds"]:
            return None
        asked: list[str] = []
        for msg in room["messages"]:
            if msg.get("run_id") == run["id"] and msg.get("_stage") == run["_stage"] and msg["kind"] == "report":
                asked += [b for b in msg["mentions"] if b not in asked]
        asked = asked[:MAX_FANOUT]
        return ("round", run["round"] + 1, [(b, FREE_FOLLOW_ASSIGNMENT) for b in asked]) if asked else None
    if not speakers or len(run["targets"]) == 1:
        return None
    return ("summary", run["round"], [(host, SUMMARY_ASSIGNMENT)])


def _advance(room: dict, run: dict) -> None:
    """当前阶段全部结束后：先处理插话，再走自然的下一阶段，否则收尾。"""
    inbox: list[dict] = []
    if run["_kind"] != "plan":
        inbox, run["_inbox"] = run.get("_inbox") or [], []
    members = _members(room)
    asks: list[tuple[str, str]] = []
    for entry in inbox:
        for bot_id in entry["targets"]:
            if bot_id in members and (bot_id, entry["text"]) not in asks:
                asks.append((bot_id, entry["text"]))
    if asks and _open(run, "round", run["round"], asks, extra=True):
        return
    nxt = _natural(room, run)
    loose = [e for e in inbox if not e["targets"]]
    if nxt is None and loose and _open(run, "round", run["round"], [(_chair(room, run), loose[-1]["text"])], extra=True):
        return
    if nxt and _open(run, *nxt):
        return
    _finish(run, "已达到阶段上限，结果可能不完整" if nxt else "")


def _finish(run: dict, error: str = "") -> None:
    jobs = run["tasks"]
    chat = run["mode"] == "chat"
    if chat:  # 聊天：被新消息取代/停止的任务不算失败，只看本轮；自然结束没人发言也是完成
        since = (run.get("_chat") or {}).get("since", 0)
        jobs = [j for j in jobs if j["_stage"] >= since or j.get("background")]
        bad = [j for j in jobs if j["status"] == "failed"]
        good = any(j.get("_published") for j in jobs)
        status = ("partial" if good else "failed") if bad or error else "complete"
    else:
        bad = [j for j in jobs if j["status"] in ("failed", "stopped")]
        good = any(j["_kind"] == "speak" and j["status"] == "complete" for j in jobs)
        if not good:
            status = "failed"
        elif bad or error:
            status = "partial"
        else:
            status = "complete"
    run["status"] = status
    run["error"] = "" if status == "complete" else (
        error or next((j["error"] for j in bad if j["error"]), "") or "没有成员给出有效回复")
    run["_inbox"] = []
    _touch(run)


# ───────────────────────── 领取 / 结果落盘 ─────────────────────────

@dataclass(frozen=True)
class _Work:
    job_id: str
    attempt: int
    gen: int
    run_id: str
    kind: str
    room: dict
    run: dict
    job: dict
    bots: dict
    history: tuple[dict, ...] = ()
    memo: str = ""


def _visible(msg: dict, run_id: str, stage: int) -> bool:
    """本研讨里同阶段及之后的成员发言不可见；用户输入、系统消息和其他研讨的历史都可见。"""
    if msg.get("run_id") != run_id or msg["kind"] not in AGENT_KINDS:
        return True
    return msg.get("_stage", 0) < stage


def _history(room: dict, job: dict) -> list[dict]:
    if job.get("independent") or job.get("background"):
        # 独立意见及认领后的研究都以原消息为界，不受之后的其他意见或话题影响。
        for i in range(len(room["messages"]) - 1, -1, -1):
            if room["messages"][i]["id"] == (job.get("_context_end") or job.get("origin_id")):
                return room["messages"][:i+1]
    return room["messages"]


def _view(room: dict, run: dict, job: dict) -> tuple[dict, dict, dict]:
    chat = run.get("mode") == "chat"
    if chat:
        visible = _history(room, job)
    else:
        visible = [m for m in room["messages"] if _visible(m, run["id"], job["_stage"])]
    msgs = visible[-MAX_VIEW:]
    if len(visible) > len(msgs):
        # 被明确引用、但已超出窗口的旧消息也要带上（最多 MAX_QUOTED 条），仍受同阶段隔离约束
        by_id = {m["id"]: m for m in visible}
        kept = {m["id"] for m in msgs}
        extra: list[str] = []
        for m in reversed(visible):
            if m["id"] not in kept and m.get("run_id") != run["id"]:
                continue
            for qid in m.get("quote_ids") or []:
                if qid in by_id and qid not in kept and qid not in extra and len(extra) < MAX_QUOTED:
                    extra.append(qid)
        if extra:
            pick = kept | set(extra)
            msgs = [m for m in visible if m["id"] in pick]
    snap = {k: copy.deepcopy(v) for k, v in room.items() if k not in ("messages", "run")}
    snap["messages"] = copy.deepcopy(msgs)
    view_run = copy.deepcopy(run)
    # 成员只能看到已发布内容。专业备忘仅通过本人的 recall 注入。
    for member in snap.get("members", []):
        member.pop("memo", None)
    if run.get("coordinator_id"):
        snap["host_id"] = run["coordinator_id"]
    if chat:
        view_run["tasks"] = []
        # Background work keeps the agreements that applied when it was claimed.
        snap["group_memory"] = copy.deepcopy(job["_group_memory"]) if "_group_memory" in job else team_memory.view(room)
        if job["_kind"] == "consider" and job.get("initial"):
            ids = _chat(run).get("memory_ids", [])
            if ids:
                snap["memory_review"] = [m["text"][:240] for m in team_memory.inputs(room, ids[:-1])]
        if job.get("background"):
            view_run["question"] = job.get("_question", job["assignment"])
            view_run["targets"] = [job["bot_id"]]
        elif not job.get("independent"):
            snap["work"] = _work_list(run)
            snap["repeat_warning"] = bool(_chat(run)["repeats"])
    snap["run"] = view_run
    snap = _strip(snap)
    return snap, snap["run"], _strip(copy.deepcopy(job))


def _recall(work: _Work) -> str:
    """在数据库行锁外检索，避免长群聊的一轮多成员检索阻塞用户插话。"""
    try:
        messages = list(work.history)
        own = {"bot_id": work.job["bot_id"], "memo": work.memo}
        source = {**work.room, "members": [own], "messages": messages}
        text = recall.hydrate(source, work.run.copy(), work.job.copy(), messages)
    except Exception as exc:  # noqa: BLE001
        log.warning("team recall failed: %s", type(exc).__name__)
        return ""
    return text if isinstance(text, str) else ""


def _fail(room: dict, run: dict, job: dict, error: str) -> None:
    job["status"], job["error"] = "failed", error
    job.pop("activity", None)
    job.pop("_draft", None)
    chat_mode = run.get("mode") == "chat"
    if job.get("background"):
        _sys(room, run, f"{_name(run, job['bot_id'])}的研究未完成（{job['assignment'][:60]}）：{error}")
    elif chat_mode:
        _sys(room, run, f"{_name(run, job['bot_id'])}这次没能接上话：{error}")
    else:
        _sys(room, run, f"{_name(run, job['bot_id'])}未能完成任务：{error}")
    _touch(run)


def _recover(run: dict) -> bool:
    """崩溃或重启后，持久化为 running 的任务其实没人在跑：改回排队，不重复已完成的。"""
    changed = False
    for job in run["tasks"]:
        if job["status"] == "running":
            job["status"] = "queued"
            if job.get("activity") == "typing":
                job["activity"] = "listening"
            changed = True
    if changed:
        run["_gen"] = run.get("_gen", 0) + 1
    return changed


def _claim(room: dict, bots: dict, recover: bool) -> tuple[list[_Work], bool]:
    run = room.get("run")
    if not run or run["status"] not in ACTIVE:
        return [], False
    changed = _recover(run) if recover else False
    if run["status"] == "paused":
        return [], changed
    for bot_id, bot in bots.items():
        run["_names"][bot_id] = _clip(bot.get("name"), 60) or "成员"
    if run["mode"] == "chat":
        return _claim_chat(room, run, bots, changed)
    jobs = run["tasks"]
    if not any(j["status"] in ("queued", "running") for j in jobs):
        _advance(room, run)
        changed = True
        if run["status"] not in ACTIVE:
            return [], True
    unfinished = [j for j in jobs if j["status"] in ("queued", "running")]
    if not unfinished:
        return [], changed
    low = min(j["_stage"] for j in unfinished)
    batch = [j for j in unfinished if j["status"] == "queued" and j["_stage"] == low]
    if not batch:
        return [], changed
    run["status"] = "running"
    work = [w for w in (_start(room, run, job, bots) for job in batch) if w]
    _touch(run)
    return work, True


def _start(room: dict, run: dict, job: dict, bots: dict) -> _Work | None:
    """把一个排队任务置为运行并生成调用快照；超出调用上限或成员不可用时直接失败，返回 None。"""
    bot = bots.get(job["bot_id"])
    if run["mode"] != "chat" and run["calls"] >= MAX_CALLS:
        _fail(room, run, job, "已达到本次研讨的调用上限")
        return None
    if bot is None:
        _fail(room, run, job, "该成员已不可用")
        return None
    run["calls"] += 1
    job["_attempt"] += 1
    job["status"], job["error"] = "running", ""
    if run["mode"] == "chat":
        state = _chat(run)
        state["calls"] += 1
        run["window_calls"] = state["calls"]
        job["_basis"] = _latest(room)
        job["activity"] = ("listening" if job["_kind"] == "consider" else
                           "researching" if job.get("_research") else "typing")
        if job["_kind"] == "consider":
            state["seen"][job["bot_id"]] = job["_basis"]
    view_room, view_run, view_job = _view(room, run, job)
    history, memo = (), ""
    if run["mode"] == "chat" and job["_kind"] in ("speak", "consider"):
        history = tuple(_history(room, job))
        memo = next((m.get("memo", "") for m in room["members"] if m["bot_id"] == job["bot_id"]), "")
    return _Work(job["id"], job["_attempt"], run["_gen"], run["id"], job["_kind"],
                 view_room, view_run, view_job, copy.deepcopy(bots), history, memo)


def _fresh(run: dict | None, job: dict | None, work: _Work) -> bool:
    return bool(run and job and run["id"] == work.run_id and (job.get("background") or run.get("_gen") == work.gen)
                and run["status"] in ACTIVE and job["status"] == "running" and job["_attempt"] == work.attempt)


def _work_fresh(run: dict | None, work: _Work) -> bool:
    return _fresh(run, _find(run, work.job_id), work)


def _find(run: dict | None, job_id: str) -> dict | None:
    return next((j for j in (run or {}).get("tasks", []) if j["id"] == job_id), None)


def _clean_sources(raw: Any) -> list[dict]:
    out: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        url = _clip(item.get("url"), 1000)
        title = _clip(item.get("title"), 200)
        excerpt = _clip(item.get("excerpt"), 600)
        if url:
            # Non-empty URLs must be web URLs; anything else is unsafe.
            if not url.startswith(("http://", "https://")):
                continue
            key = (url, "", excerpt)
        else:
            # Local stored data (empty URL) needs both a title and an excerpt.
            if not (title and excerpt):
                continue
            key = ("", title, excerpt)
        if key in seen:
            continue
        seen.add(key)
        out.append({"title": title or url, "url": url, "excerpt": excerpt})
        if len(out) >= MAX_SOURCES:
            break
    return out


def _clean_plan(room: dict, run: dict, raw: Any) -> dict[str, str]:
    plan: dict[str, str] = {}
    if isinstance(raw, dict):
        for bot_id in _members(room):
            assignment = _clip(raw.get(bot_id), 500)
            if assignment:
                plan[bot_id] = assignment
    if not plan:  # 主持人没有指定任何人：退回让全部成员（不含主持人）各自独立研判
        plan = {b: REPORT_ASSIGNMENT for b in _members(room) if b != _chair(room, run)}
    return plan


def _clean_mentions(room: dict, bot_id: str, raw: Any) -> list[str]:
    members = _members(room)
    out: list[str] = []
    for target in raw if isinstance(raw, list) else []:
        if isinstance(target, str) and target in members and target != bot_id and target not in out:
            out.append(target)
    return out[:MAX_FANOUT]


def _record(room: dict, run: dict, job: dict, out: Any) -> None:
    kind = job["_kind"]
    if run["mode"] == "chat" and kind in ("speak", "consider"):
        _record_chat(room, run, job, out)
        return
    raw = out if isinstance(out, dict) else {}
    text = _clip(raw.get("text"), MAX_REPLY) if kind != "plan" else ""
    if kind == "plan":
        run["_plan"] = _clean_plan(room, run, out)
        text = "主持人分派：\n" + "\n".join(f"- {_name(run, b)}：{a}" for b, a in run["_plan"].items())
        msg_kind, mentions, sources = "plan", list(run["_plan"]), []
    else:
        if not text:
            _fail(room, run, job, "成员没有给出有效内容")
            return
        mentions = _clean_mentions(room, job["bot_id"], raw.get("mentions"))
        sources = _clean_sources(raw.get("sources"))
        msg_kind = "summary" if kind == "summary" else (
            "challenge" if job["assignment"] == CHALLENGE_ASSIGNMENT else "report")
    msg = store.blank_message(msg_kind, text, run_id=run["id"], bot_id=job["bot_id"],
                              author=_name(run, job["bot_id"]), mentions=mentions, sources=sources)
    msg["_stage"], msg["_job_id"], msg["_round"] = job["_stage"], job["id"], job["round"]
    room["messages"].append(msg)
    job["status"], job["error"] = "complete", ""
    job.pop("activity", None)
    if run["mode"] == "chat" and kind == "summary":
        _chat(run)["done"] = True
        job["_published"] = True
        job.pop("activity", None)
    _touch(run)


def _commit(owner: str, team_id: str, work: _Work, ok: bool, payload: Any) -> None:
    def change(room: dict) -> None:
        run = room.get("run")
        if not _work_fresh(run, work):
            return  # 已被停止/取代/重试：丢弃迟到的结果
        job = _find(run, work.job_id)
        if ok:
            _record(room, run, job, payload)
        else:
            _fail(room, run, job, payload)

    try:
        store.edit(owner, team_id, change)
    except store.TeamError:
        pass


def _call(owner: str, work: _Work) -> tuple[bool, Any]:
    try:
        if work.kind == "plan":
            return True, brain.plan(owner, work.room, work.run, work.bots)
        if work.kind == "summary":
            return True, brain.summarize(owner, work.room, work.run, work.bots)
        if work.history:
            work.room["recall"] = _recall(work)
        if work.kind == "consider":
            return True, dialogue.consider(owner, work.room, work.run, work.job, work.bots)
        if work.run.get("mode") == "chat":
            return True, dialogue.respond(owner, work.room, work.run, work.job, work.bots)
        return True, brain.speak(owner, work.room, work.run, work.job, work.bots)
    except Exception as exc:  # noqa: BLE001 - 供应商异常不外露
        log.warning("team call failed: %s", type(exc).__name__)
        return False, _safe_error(exc)


def _work(owner: str, team_id: str, work: _Work) -> None:
    ok, payload = _call(owner, work)
    try:
        _commit(owner, team_id, work, ok, payload)
    except Exception as exc:  # noqa: BLE001
        log.warning("team commit failed: %s", type(exc).__name__)


# ───────────────────────── 驱动 ─────────────────────────

def _pool(name: str, workers: int) -> ThreadPoolExecutor:
    with _pool_lock:
        pool = _pools.get(name)
        if pool is None:
            pool = _pools[name] = ThreadPoolExecutor(max_workers=workers, thread_name_prefix=f"team-{name}")
        return pool


def _submit(name: str, workers: int, fn, *args) -> Future:
    """每次提交都用一个全新的空 contextvars 上下文，避免请求上下文泄漏进后台线程。"""
    return _pool(name, workers).submit(contextvars.Context().run, fn, *args)


def _load_bots(owner: str, ids: list[str]) -> dict[str, dict]:
    from . import agent_bots
    fields = ("id", "name", "title", "focus", "description", "model", "reasoning_effort", "tool_scope")
    out: dict[str, dict] = {}
    for bot_id in ids:
        try:
            bot = agent_bots.get_bot(owner, bot_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("team bot load failed: %s", type(exc).__name__)
            bot = None
        if bot:
            out[bot_id] = {k: bot[k] for k in fields if k in bot}
    return out


def kick(owner: str, team_id: str) -> None:
    """非阻塞：保证该房间有且只有一个后台驱动线程在推进；已有就只标记需要再看一遍。"""
    key = (owner, team_id)
    with _lock:
        state = _live.get(key)
        if state is not None:
            state["dirty"] = True
            state["wake"].set()   # 聊天模式的驱动线程可能正等在某个调用上：立刻叫醒它重新判断
            return
        _live[key] = {"dirty": False, "wake": threading.Event()}
    try:
        _submit("drive", DRIVER_WORKERS, _drive, owner, team_id)
    except Exception:  # noqa: BLE001 - 线程池已关闭等
        with _lock:
            _live.pop(key, None)
        log.warning("team kick failed")


def _drive(owner: str, team_id: str) -> None:
    key = (owner, team_id)
    released = False
    flight: dict[Future, tuple[_Work, float]] = {}   # 聊天模式下跨步骤在途的调用：future -> (任务, 截止时间)
    try:
        recover = True
        for _ in range(MAX_STEPS):
            try:
                progressed = _step(owner, team_id, recover, flight, key)
            except store.TeamError:
                progressed = False  # 房间已不存在
            except Exception as exc:  # noqa: BLE001
                log.warning("team step failed: %s", type(exc).__name__)
                _abort(owner, team_id)
                progressed = False
            recover = False
            if progressed:
                continue
            flight.clear()
            with _lock:
                state = _live.get(key)
                if state and state["dirty"]:
                    state["dirty"] = False
                    continue
                _live.pop(key, None)
                released = True
            return
    finally:
        if not released:  # 异常或步数用尽：释放登记，剩下的交给下一次 tick/kick
            with _lock:
                _live.pop(key, None)


def _step(owner: str, team_id: str, recover: bool, flight: dict[Future, tuple[_Work, float]],
          key: tuple[str, str]) -> bool:
    """推进一步：在锁内领取任务/切换阶段，锁外并发调用，等结果落盘。返回是否有进展。

    显式模式等整批任务结束；聊天模式只等到有调用完成/被取代/超时/被叫醒，让下一步马上重新判断。
    """
    room = store.get(owner, team_id)
    run = room.get("run")
    if not run or run["status"] not in ACTIVE:
        flight.clear()
        return False
    bots = _load_bots(owner, _members(room))
    if room.get("model"):
        bots = {k: {**v, "model": room["model"], "reasoning_effort": None} for k, v in bots.items()}
    claimed: list[tuple[list[_Work], bool]] = []

    def change(live: dict) -> None:
        claimed[:] = [_claim(live, bots, recover)]

    store.edit(owner, team_id, change)
    work, changed = claimed[0]
    if run["mode"] != "chat":
        flight.clear()   # 切到显式模式后，聊天时遗留的在途调用都已作废
        if work:
            pending = {_submit("call", CALL_WORKERS, _work, owner, team_id, w): w for w in work}
            _await(owner, team_id, pending)
        return bool(work) or changed
    if not (work or flight):
        return changed
    wake = (_live.get(key) or {}).get("wake") or threading.Event()
    deadline = time.monotonic() + JOB_TIMEOUT
    for w in work:
        if w.job.get("background"):
            fut = _submit("research", RESEARCH_CONCURRENCY, _work, owner, team_id, w)
        else:
            fut = _submit("call", CALL_WORKERS, _work, owner, team_id, w)
        fut.add_done_callback(lambda _f: wake.set())
        due = min(deadline, time.monotonic() + CONSIDER_TIMEOUT) if w.kind == "consider" else deadline
        flight[fut] = (w, due)
    if len(flight) > len(work):   # 新一代开始时，旧一代还没返回的调用立刻从等待名单里去掉
        _drop_stale(owner, team_id, flight)
    _drain(owner, team_id, flight, wake)
    return True


def _drain(owner: str, team_id: str, flight: dict[Future, tuple[_Work, float]], wake: threading.Event) -> None:
    """等到任一在途调用完成、被取代、超时，或 kick 叫醒，就返回；不等其余的（比如检索）。"""
    while flight:
        woken = wake.wait(POLL)
        wake.clear()
        done = [f for f in flight if f.done()]
        for fut in done:
            flight.pop(fut)
        now = time.monotonic()
        late = [f for f, (_, due) in flight.items() if due <= now]
        if late:
            _expire(owner, team_id, [flight[f][0] for f in late])
            for fut in late:
                fut.cancel()
                flight.pop(fut)
        if done or late or woken or _drop_stale(owner, team_id, flight):
            return


def _drop_stale(owner: str, team_id: str, flight: dict[Future, tuple[_Work, float]]) -> bool:
    """丢掉已被新消息/停止/重试取代的在途调用（线程里的调用算完也不会落盘）。返回是否丢了。"""
    try:
        run = store.get(owner, team_id).get("run")
    except store.TeamError:
        run = None
    stale = [f for f, (w, _) in flight.items() if not _work_fresh(run, w)]
    for fut in stale:
        fut.cancel()
        flight.pop(fut)
    return bool(stale)


def _await(owner: str, team_id: str, pending: dict[Future, _Work]) -> None:
    deadline = time.monotonic() + JOB_TIMEOUT
    while pending:
        done, _ = wait(list(pending), timeout=POLL, return_when=FIRST_COMPLETED)
        for fut in done:
            pending.pop(fut)
        if not pending:
            return
        if time.monotonic() >= deadline:
            _expire(owner, team_id, list(pending.values()))
            break
        if not done and _superseded(owner, team_id, list(pending.values())):
            break
    for fut in pending:
        fut.cancel()


def _superseded(owner: str, team_id: str, works: list[_Work]) -> bool:
    try:
        room = store.get(owner, team_id)
    except store.TeamError:
        return True
    run = room.get("run")
    return not any(_work_fresh(run, w) for w in works)


def _expire(owner: str, team_id: str, works: list[_Work]) -> None:
    def change(room: dict) -> None:
        run = room.get("run")
        for w in works:
            if not _work_fresh(run, w):
                continue
            _fail(room, run, _find(run, w.job_id), "调用超时，请重试")

    try:
        store.edit(owner, team_id, change)
    except store.TeamError:
        pass


def _abort(owner: str, team_id: str) -> None:
    """驱动出现意外时的兜底：把在途任务标为失败并收尾，避免永远卡在 running。"""
    def change(room: dict) -> None:
        run = room.get("run")
        if not run or run["status"] not in ("queued", "running"):
            return
        for job in run["tasks"]:
            if job["status"] in ("queued", "running"):
                _fail(room, run, job, "引擎异常，请重试")
        _finish(run, "引擎异常，请重试")

    try:
        store.edit(owner, team_id, change)
    except Exception as exc:  # noqa: BLE001
        log.warning("team abort failed: %s", type(exc).__name__)


# ───────────────────────── 群聊 ─────────────────────────

def _latest(room: dict) -> str:
    return next((m["id"] for m in reversed(room["messages"]) if m["kind"] in TIMELINE), "")


def _new_chat_state(run: dict) -> dict:
    return {"since": run["_stage"] + 1, "seen": {}, "calls": 0, "root": "", "repeats": 0}


def _chat(run: dict) -> dict:
    state = run.get("_chat") or {}
    if "root" not in state:
        # 升级时不重放已完成的发言。正在跑的旧检索保留到回包。
        old = state
        state = run["_chat"] = _new_chat_state(run)
        state.update(since=old.get("since", 0), seen=old.get("seen", {}))
    return state


def _new_chat_run(room: dict, text: str, targets: list[str], rounds: int) -> dict:
    if not _members(room):
        raise store.TeamError("team_no_participants", 400)
    t = store.now()
    run = {
        "id": store.uid(), "status": "queued", "mode": "chat", "rounds": 1, "round": 0,
        "question": text, "targets": targets, "tasks": [], "created_at": t, "updated_at": t,
        "error": "", "calls": 0, "_gen": 0, "_stage": -1, "_kind": "", "_names": {},
    }
    run["_chat"] = _new_chat_state(run)
    return run


def _job(run: dict, bot: str, target: str, *, direct=False, decide=False) -> dict:
    run["_stage"] += 1
    job = {"id": store.uid(), "bot_id": bot, "round": 0, "status": "queued", "error": "",
           "assignment": CONSIDER_ASSIGNMENT if decide else CHAT_DIRECT_ASSIGNMENT if direct else CHAT_ASSIGNMENT,
           "activity": "listening", "reply_to": target, "direct": direct, "origin_id": _chat(run)["root"],
           "_stage": run["_stage"], "_kind": "consider" if decide else "speak", "_attempt": 0}
    run["tasks"].append(job)
    return job


def _chat_begin(room: dict, run: dict, msg: dict, quotes: list[str]) -> None:
    state = _chat(run)
    state["root"] = msg["id"]
    if not msg.get("_automatic"):
        state["memory_ids"] = team_memory.pending(room)
    run["window_calls"] = 0
    targets = flow.direct_targets(_members(room), msg["mentions"], quotes, room["messages"])
    for bot in targets:
        _job(run, bot, msg["id"], direct=True, decide=True)


def _chat_turn(room: dict, run: dict, msg: dict, mode: str, quotes: list[str], rounds: int) -> None:
    """插话只替换前台草稿。已认领任务有独立的 id、尝试次数和原始消息。"""
    run["_gen"] += 1
    run["tasks"] = [j for j in run["tasks"] if j.get("background")]
    run.pop("coordinator_id", None)
    if run.pop("pause_reason", None):
        run["status"] = "queued"
    run.update(question=msg["text"], targets=list(msg["mentions"]), error="", _chat=_new_chat_state(run))
    _chat_begin(room, run, msg, quotes)
    _touch(run)


def _complete(job: dict) -> None:
    job["status"] = "complete"
    job.pop("activity", None)


def _work_list(run: dict) -> list[dict]:
    # 不共享其他人的备忘、判断、草稿和检索原始结果。
    return [dict({key: j.get(key) for key in ("id", "bot_id", "origin_id", "assignment", "slot", "status")},
                 author=_name(run, j["bot_id"]))
            for j in run["tasks"] if j.get("background") and
            (j["status"] in OPEN or j.get("origin_id") == _chat(run)["root"])]


def _cancel(job: dict) -> None:
    if not job.get("background") or job["status"] not in OPEN:
        raise store.TeamError("team_task_not_active", 409)
    job["status"] = "stopped"
    job.pop("activity", None)


def _claim_research(room: dict, run: dict, sender: dict, decision: dict) -> None:
    """以消息与事项编号原子认领。撞单时让原成员看过最新分工后再选。"""
    root, bot = sender["origin_id"], sender["bot_id"]
    slot = decision.get("slot", 0)
    assignment = decision.get("task") or _clip(run["question"], 500)
    for prior in _work_list(run):
        if prior["origin_id"] != root:
            continue
        same = (slot and slot == prior["slot"]) or (not slot and prior["bot_id"] == bot and prior["assignment"] == assignment)
        if not same:
            continue
        if slot and prior["bot_id"] != bot and not sender.get("reconsider"):
            retry = _job(run, bot, _latest(room), decide=True)
            retry["reconsider"] = True
        return
    task = _job(run, bot, root)
    task.update(background=True, slot=slot, assignment=assignment, activity="researching", _group_memory=team_memory.view(room),
                _research=True, _question=run["question"], _context_end=sender.get("_basis", root))
    _chat(run)["seen"][bot] = sender["_basis"]


def _offer(room: dict, run: dict, sender: dict, decision: dict) -> None:
    bot = sender["bot_id"]
    if decision["cancel_task"] and sender.get("initial"):
        other = _find(run, decision["cancel_task"])
        if other and other.get("background") and other["bot_id"] == bot and other["status"] in OPEN:
            _cancel(other)
            return
    if decision["action"] == "research":
        _claim_research(room, run, sender, decision)
        return
    if decision["action"] != "speak" and not sender["direct"]:
        return
    independent = decision["independent"] and sender.get("initial")
    if sender["_basis"] != _latest(room) and not (independent or sender["direct"]):
        return
    target = flow.reply_target(room["messages"], decision["reply_to"], sender["reply_to"], speaker=bot)
    job = _job(run, bot, target, direct=sender["direct"])
    job.update(_basis=sender["_basis"], independent=bool(independent))


def _attention_needed(run: dict, state: dict) -> bool:
    if state["calls"] >= AUTO_CALL_GUARD or state["repeats"] >= REPEAT_GUARD:
        run["status"] = "paused"
        run["pause_reason"] = "repetition" if state["repeats"] >= REPEAT_GUARD else "usage"
        _touch(run)
        return True
    return False


def _claim_chat(room: dict, run: dict, bots: dict, changed: bool) -> tuple[list[_Work], bool]:
    state = _chat(run)
    latest = _latest(room)
    if not state["root"]:
        state["root"] = next((m["id"] for m in reversed(room["messages"]) if m["kind"] == "user"), latest)
    pending = [j for j in run["tasks"] if j["status"] in OPEN]
    failed = {j["bot_id"] for j in run["tasks"] if j["status"] == "failed"
              and j["_stage"] >= state["since"] and not j.get("background")}
    direct = any(j.get("direct") and not j.get("background") for j in pending)
    work = []
    busy = set()
    active_research = sum(1 for j in pending if j.get("background") and j["status"] == "running")
    for job in pending:
        background = job.get("background")
        job.setdefault("origin_id", state["root"])
        if not background:
            busy.add(job["bot_id"])
        if job["status"] != "queued":
            continue
        if background and active_research >= RESEARCH_CONCURRENCY:
            continue
        if (not background and not job.get("direct") and not job.get("independent")
                and job.get("_basis", latest) != latest):
            _complete(job)
            busy.discard(job["bot_id"])
            changed = True
            continue
        if _attention_needed(run, state):
            break
        if job["_kind"] == "consider":
            job["initial"] = latest == state["root"]
        started = _start(room, run, job, bots)
        if started:
            work.append(started)
            active_research += int(bool(background))
        changed = True

    # 后台研究占用独立的并发位置，不占用该成员的群聊发言权。
    # 单独点名失败时只告知失败，不让其他成员冒名回答。
    directed = [j for j in run["tasks"] if j.get("direct") and j.get("origin_id") == state["root"]]
    unanswered = directed and any(j["status"] == "failed" for j in directed) and not any(
        j.get("_published") or j.get("background") for j in run["tasks"] if j.get("origin_id") == state["root"])
    if not direct and not unanswered and run["status"] != "paused" and not state.get("done"):
        for bot in flow.eligible(_members(room), room["messages"], busy, failed):
            if state["seen"].get(bot) == latest:
                continue
            if _attention_needed(run, state):
                break
            job = _job(run, bot, latest, decide=True)
            job["initial"] = latest == state["root"]
            state["seen"][bot] = latest
            started = _start(room, run, job, bots)
            if started:
                work.append(started)
            changed = True
    if work:
        if run["status"] != "paused":
            run["status"] = "running"
        _touch(run)
        return work, True
    if run["status"] != "paused" and not any(j["status"] in OPEN for j in run["tasks"]):
        _finish(run)
        return [], True
    return [], changed


def _record_chat(room: dict, run: dict, job: dict, out: Any) -> None:
    state = _chat(run)
    bot = job["bot_id"]
    raw = out if isinstance(out, dict) else {}
    latest = _latest(room)
    _complete(job)
    _touch(run)
    if job["_kind"] == "consider":
        if job.get("initial") and job.get("origin_id") == state["root"]:
            team_memory.record(room, state.get("memory_ids", []), raw)
        if job["_basis"] == latest or job.get("initial"):
            _offer(room, run, job, flow.normalize(raw, room["messages"]))
        return

    background = job.get("background")
    if not background and not job.get("independent") and not job.get("direct") and job["_basis"] != latest:
        return
    if not background and raw.get("research") is True:
        _claim_research(room, run, job, flow.normalize(raw, room["messages"]))
        return
    if raw.get("pass") and not (job.get("direct") or background):
        return
    text = _clip(raw.get("text"), MAX_REPLY)
    if not text:
        _fail(room, run, job, "成员没有给出有效内容")
        return
    if background or job.get("independent") or job.get("direct"):
        reply_to = job["origin_id"]
    else:
        reply_to = flow.reply_target(room["messages"], raw.get("reply_to"), job.get("reply_to"), speaker=bot)
    msg = store.blank_message("report", text, run_id=run["id"], bot_id=bot, author=_name(run, bot),
                              mentions=_clean_mentions(room, bot, raw.get("mentions")),
                              quote_ids=[reply_to] if reply_to else [], sources=_clean_sources(raw.get("sources")))
    msg.update(_stage=job["_stage"], _job_id=job["id"], _round=0)
    if background:
        msg["task_id"] = job["id"]
        msg["task_title"] = job["assignment"]
        job["result_id"] = msg["id"]
    # 仅检测原样反复发送，不裁决观点或不同措辞的语义相似度。
    if not background:
        recent = []
        for prior in reversed(room["messages"][-12:]):
            if prior["kind"] == "user":
                break
            if prior["kind"] == "report" and prior["bot_id"] == bot and not prior.get("task_id"):
                recent.append(prior["text"].strip())
        state["repeats"] = state["repeats"] + 1 if text in recent else 0
    room["messages"].append(msg)
    job.update(reply_to=reply_to, _published=True)
