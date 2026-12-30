"""群聊的结构校验。成员只能决定自己的发言和认领的工作。"""
from __future__ import annotations

from typing import Any

ACTIONS = ("speak", "pass", "wait", "research")
CONVERSATION = ("user", "report", "challenge", "summary")


def direct_targets(members: list[str], mentions: list[str], quote_ids: list[str], messages: list[dict]) -> list[str]:
    """用户明确指定的回应者，按用户提供的顺序保留。

    有点名就按点名顺序（全员点名同样依次进行）；没有点名时，默认第一条被引用消息的成员作者；
    都没有则为空，由各成员自己决定要不要发言。
    """
    ordered: list[str] = []
    for bot_id in mentions:
        if bot_id in members and bot_id not in ordered:
            ordered.append(bot_id)
    if ordered:
        return ordered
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


def normalize(raw: Any, messages: list[dict]) -> dict:
    """任务序号对应原请求中的事项，文本是成员自己认领的具体工作。"""
    raw = raw if isinstance(raw, dict) else {}
    action = _word(raw.get("action"), ACTIONS, "pass")
    target = raw.get("reply_to")
    if not isinstance(target, str) or not any(m["id"] == target and m["kind"] in CONVERSATION for m in messages):
        target = ""
    slot = raw.get("slot")
    task = raw.get("task")
    cancel = raw.get("cancel_task")
    return {"action": action, "reply_to": target,
            "task": task.strip()[:500] if isinstance(task, str) else "",
            "slot": slot if type(slot) is int and 0 < slot <= 999 else 0,
            "independent": raw.get("independent") is True,
            "cancel_task": cancel if isinstance(cancel, str) else ""}


def eligible(members: list[str], messages: list[dict], busy: set[str], failed: set[str]) -> list[str]:
    last = last_author(messages)
    return [b for b in dict.fromkeys(members) if b != last and b not in busy and b not in failed]
