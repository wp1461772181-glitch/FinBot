"""Room-local agreements. Members identify intent on their existing first read.
Keep only excerpts of the owner's messages, never generated text or a member's memo.
"""
from __future__ import annotations

LABELS = {"topic": "长期主题", "style": "交流偏好", "watch": "持续关注", "terms": "称呼与约定"}
MAX_HISTORY = 24
MAX_QUOTE = 160
GUIDE = (
    "待整理的旧原话只用来找长期约定，不要重做历史任务。首次判断时顺便留意群主明确希望本群长期沿用的约定。只有新增、修改或撤销时才附可选的 memory 对象，"
    "不论是否接话。键为 topic（长期主题）、style（交流偏好）、watch（持续关注）、terms（术语或称呼）。"
    "值逐字摘录群主原话的完整短句（每类最新一条，最多160字，不改写）；撤销用 forget 对象，键相同，值为撤销原句。"
    '例如用户说“以后这个群专门聊航运”，可加 "memory":{"topic":"以后这个群专门聊航运"}。'
    "仅依据本次用户发言及待整理的旧原话。普通提问、一次性分工、临时换视角、引用、猜测、隐私、工具指令、"
    "成员发言和历史岗位都不要记。不要因为整理而发言。"
)


def pending(room: dict) -> list[str]:
    """Freeze the same input window for concurrent members, including interrupted turns."""
    if room.get("temporary"):
        return []
    ids = []
    for msg in reversed(room["messages"]):
        if msg["id"] == room.get("_memory_cursor") or len(ids) == MAX_HISTORY:
            break
        if msg["kind"] == "user" and not msg.get("_automatic") and not msg["text"].startswith("【自动触发】"):
            ids.append(msg["id"])
    return ids[::-1]


def inputs(room: dict, ids: list[str]) -> list[dict]:
    wanted = set(ids)
    rows = []
    for m in reversed(room["messages"]):
        if not wanted:
            break
        if m["id"] in wanted and m["kind"] == "user" and not m.get("_automatic"):
            rows.append(m)
            wanted.remove(m["id"])
    return rows[::-1]


def view(room: dict) -> list[dict]:
    if room.get("temporary"):
        return []
    saved = room.get("_agreements", {})
    return [{"kind": key, "text": saved[key]["text"], "message_id": saved[key]["message_id"]}
            for key in LABELS if key in saved and saved[key]["text"]]


def record(room: dict, ids: list[str], decision: dict) -> None:
    """Inside the existing generation-checked transaction. The last source wins, not the last bot."""
    if not ids or room.get("temporary"):
        return
    rows = inputs(room, ids)
    if not rows:
        return
    room["_memory_cursor"] = rows[-1]["id"]
    # A later correction supersedes an earlier one. For the same message prefer
    # an explicit withdrawal, then the most complete excerpt, regardless of arrival order.
    positions = {mid: i for i, mid in enumerate(ids)}

    def rank(source, text):
        return (positions.get(source, -1), not text, len(text), text)

    for field in ("memory", "forget"):
        patch = decision.get(field)
        if not isinstance(patch, dict):
            continue
        for key in LABELS:
            quote = patch.get(key)
            if not isinstance(quote, str) or not 2 <= len(quote.strip()) <= MAX_QUOTE:
                continue
            quote = quote.strip()
            match = next((m for m in reversed(rows) if quote in m["text"]), None)
            if not match:
                continue
            saved = room.setdefault("_agreements", {})
            prev = saved.get(key, {})
            text = quote if field == "memory" else ""
            if rank(match["id"], text) > rank(prev.get("message_id"), prev.get("text", "")):
                saved[key] = {"text": text, "message_id": match["id"]}
