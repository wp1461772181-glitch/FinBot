"""聊天模式（5.6）的纯策略函数：不碰 store、不加锁、不调模型，方便单独审阅和测试。

5.6 起群聊没有隐藏的主持人/中央调度：每位成员各自用自己的模型、角色和独立的房间记忆决定
沉默等待、发言、质疑、追问、补充还是检索。引擎（team_engine）负责状态与并发；这里只回答：

- 谁是用户直接点名的对象、回复该引用哪条消息；
- 成员 ``consider`` 的返回是否合法（``normalize``）；
- 用户明确要求的工作流是否被多数成员认同、是否有临时召集人（``agreement``）；
- 此刻哪些成员可以被问“你想说话吗”（``eligible``）。

这里不做任何关键词识别、随机挑人、固定轮转或加权：语义判断全部来自各成员自己的模型。
成员之间不能互相指定发言人：``normalize`` 只认自己这一票里的 action，回复目标只能是已有消息，
召集人只可能是用户明确点名的成员，并且必须获得全体成员的严格多数。
"""
from __future__ import annotations

from typing import Any

MAX_UTTERANCES = 8      # 一轮（一条用户消息之后）最多公开发言条数，含用户点名的回复
MAX_TURN_CALLS = 64     # 一轮最多发起的“考虑/发言/检索”调用（每位成员各自一次，所以比 5.5 大）
MAX_SAME_SPEAKER = 3    # 同一成员一轮最多发言次数
MAX_RESEARCH = 2        # 一轮最多检索任务数（也是同时在途的上限）

PIPELINE_MODES = ("host", "parallel", "review", "debate")
ACTIONS = ("speak", "pass", "wait", "research")
EXPLICIT_INTENTS = PIPELINE_MODES + ("summary",)    # 只有用户明确要求才可能出现
INTENTS = ("chat",) + EXPLICIT_INTENTS
CONVERSATION = ("user", "report", "challenge", "summary")   # 真正的对话内容，不含系统提示和主持人分派
ACTIVITIES = ("listening", "typing", "researching")
FALLBACK_ACTION = "pass"    # 任何无法识别的返回都等同于“这次不说话”


def direct_targets(members: list[str], mentions: list[str], quote_ids: list[str], messages: list[dict]) -> list[str]:
    """用户明确指定的回应者，按顺序依次发言。

    有点名就按点名顺序（全员点名同样依次进行）；没有点名时，默认第一条被引用消息的成员作者；
    都没有则为空，由各成员自己决定要不要发言。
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


def _word(value: Any, allowed: tuple[str, ...], default: str) -> str:
    if isinstance(value, str):
        word = value.strip().lower()
        if word in allowed:
            return word
    return default


def normalize(raw: Any, members: list[str], messages: list[dict] | None = None) -> dict[str, str]:
    """把一位成员 ``consider`` 的返回规整成 {action, reply_to, intent, coordinator_id}。

    - action 不认识就是 ``pass``（不说话），不会因为别的字段而变成发言；
    - intent 不认识就是 ``chat``；
    - coordinator_id 只有在 intent 为明确的非聊天流程且确实是成员时才保留；
    - reply_to 给了 ``messages`` 时必须是已有的对话消息（经 ``reply_target`` 验证），否则为空，
      由引擎在发言时再取最近一条；没给 ``messages`` 时只保留字符串，交给引擎在发言时用 ``reply_target`` 校验。
    """
    raw = raw if isinstance(raw, dict) else {}
    action = _word(raw.get("action"), ACTIONS, FALLBACK_ACTION)
    intent = _word(raw.get("intent"), INTENTS, "chat")
    chair = raw.get("coordinator_id")
    if intent == "chat" or not isinstance(chair, str) or chair not in members:
        chair = ""
    reply_to = raw.get("reply_to")
    if not isinstance(reply_to, str) or not reply_to:
        reply_to = ""
    elif messages is not None and reply_target(messages, reply_to) != reply_to:
        reply_to = ""
    return {"action": action, "reply_to": reply_to, "intent": intent, "coordinator_id": chair}


def agreement(votes: dict[str, dict], members: list[str]) -> tuple[str, str]:
    """各成员对“用户明确要求的工作流”的投票是否形成严格多数：返回 (intent, coordinator_id)。

    一票对应一位成员，不是成员的投票者忽略，缺席的成员视为没有投票。
    某个非聊天 intent 必须得到全体成员的严格多数（超过一半）才生效，否则是 ``chat``。
    临时召集人只在已生效的 intent 内部、同样得到全体成员严格多数时才存在，否则为空字符串；
    没有常设主持人，也不会因为平票、未知 id 或无人点名而指定任何人。
    """
    room = list(dict.fromkeys(m for m in members if isinstance(m, str)))
    if not room or not isinstance(votes, dict):
        return "chat", ""
    ballots = [normalize(votes[bot_id], room) for bot_id in room if bot_id in votes]
    for intent in EXPLICIT_INTENTS:
        agreeing = [b for b in ballots if b["intent"] == intent]
        if len(agreeing) * 2 <= len(room):
            continue
        for chair in dict.fromkeys(b["coordinator_id"] for b in agreeing):
            if chair and sum(1 for b in agreeing if b["coordinator_id"] == chair) * 2 > len(room):
                return intent, chair
        return intent, ""
    return "chat", ""


def eligible(members: list[str], messages: list[dict], said: dict[str, int], busy: set[str], failed: set[str]) -> list[str]:
    """此刻可以被问“你想说话吗”的成员：除最近一条对话的作者、正在发言/检索（busy）、
    本轮失败（failed）、本轮已发言达上限的人之外的所有成员。

    结果只是按房间顺序列出全集，没有排序权重；谁先谁后不代表任何优先级，所有人并发各自决定。
    """
    last = last_author(messages)
    said = said if isinstance(said, dict) else {}
    out: list[str] = []
    for bot_id in members:
        if not isinstance(bot_id, str) or bot_id in out:
            continue
        if bot_id == last or bot_id in busy or bot_id in failed:
            continue
        count = said.get(bot_id, 0)
        if isinstance(count, bool) or not isinstance(count, int):
            count = 0
        if count >= MAX_SAME_SPEAKER:
            continue
        out.append(bot_id)
    return out
