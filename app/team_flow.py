"""聊天模式（5.5）的纯策略函数：不碰 store、不加锁、不调模型，方便单独审阅和测试。

引擎（team_engine）负责状态与并发；这里只回答几个问题：
谁是用户直接点名的对象、回复该引用哪条消息、``attend`` 的返回是否合法、某位成员此刻能不能再发言。
语义判断（该不该说话、说什么、要不要换成显式模式）全部来自模型，这里不做任何关键词识别。
"""
from __future__ import annotations

from typing import Any

MAX_UTTERANCES = 8      # 一轮（一条用户消息之后）最多公开发言条数，含用户点名的回复
MAX_TURN_CALLS = 16     # 一轮最多发起的调度/发言/检索调用
MAX_SAME_SPEAKER = 2    # 同一成员一轮最多发言次数
MAX_RESEARCH = 2        # 一轮最多检索任务数（也是同时在途的上限）
MAX_DECLINES = 3        # 一轮最多接受几次“不发言”，之后直接收尾

PIPELINE_MODES = ("host", "parallel", "review", "debate")
ATTEND_ACTIONS = ("chat", "end", "summary") + PIPELINE_MODES
CONVERSATION = ("user", "report", "challenge", "summary")   # 真正的对话内容，不含系统提示和主持人分派
ACTIVITIES = ("listening", "typing", "researching")


def direct_targets(members: list[str], mentions: list[str], quote_ids: list[str], messages: list[dict]) -> list[str]:
    """用户明确指定的回应者，按顺序依次发言。

    有点名就按点名顺序（全员点名同样依次进行）；没有点名时，默认第一条被引用消息的成员作者；都没有则为空，交给 attend。
    """
    ordered: list[str] = []
    for bot_id in mentions:
        if bot_id in members and bot_id not in ordered:
            ordered.append(bot_id)
    if ordered:
        return ordered[:MAX_UTTERANCES]
    by_id = {m["id"]: m for m in messages}
    for quote_id in quote_ids:
        author = (by_id.get(quote_id) or {}).get("bot_id")
        if isinstance(author, str) and author in members:
            return [author]
    return []


def last_author(messages: list[dict]) -> str | None:
    """最近一条对话消息的成员作者；用户发的或没有消息时为 None。"""
    for msg in reversed(messages):
        if msg.get("kind") in CONVERSATION:
            return msg.get("bot_id") or None
    return None


def reply_target(messages: list[dict], *candidates: Any, speaker: str | None = None) -> str:
    """回复要引用的消息 id：依次采用合法的候选，都不合法时退回最近一条对话消息（尽量不是自己写的）。"""
    valid = {m["id"]: m for m in messages if m.get("kind") in CONVERSATION}
    for cand in candidates:
        if isinstance(cand, str) and cand in valid:
            return cand
    latest = [m for m in messages if m.get("kind") in CONVERSATION]
    for msg in reversed(latest):
        if msg.get("bot_id") != speaker or speaker is None:
            return msg["id"]
    return latest[-1]["id"] if latest else ""


def decision(raw: Any) -> dict[str, str]:
    """把 attend 的返回规整成 {action, bot_id, reply_to}；任何不认识的动作都当作自然结束。"""
    raw = raw if isinstance(raw, dict) else {}
    action = raw.get("action")
    return {
        "action": action if isinstance(action, str) and action in ATTEND_ACTIONS else "end",
        "bot_id": raw.get("bot_id") if isinstance(raw.get("bot_id"), str) else "",
        "reply_to": raw.get("reply_to") if isinstance(raw.get("reply_to"), str) else "",
    }


def can_speak(bot_id: str, members: list[str], messages: list[dict], turn: dict, researching: set[str]) -> bool:
    """attend 选中的成员此刻能否发言。

    不能：不是成员；刚刚发过言（不自己接自己）；上一次被请发言时选择了不说话、之后没有新消息；
    本轮已发言达上限；正在检索中。
    """
    if bot_id not in members or bot_id in researching:
        return False
    if bot_id == last_author(messages) or bot_id in turn.get("declined", []):
        return False
    return int(turn.get("said", {}).get(bot_id, 0)) < MAX_SAME_SPEAKER


def turn_open(turn: dict) -> bool:
    """本轮还有没有预算继续自动安排发言。"""
    return (int(turn.get("utts", 0)) < MAX_UTTERANCES and int(turn.get("calls", 0)) < MAX_TURN_CALLS
            and int(turn.get("declines", 0)) < MAX_DECLINES)
