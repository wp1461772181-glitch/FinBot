"""Conversation brain of the investment-research group (投研群组 5.5, mode ``chat``).

Two synchronous entry points, called from the engine's background worker thread:

* ``attend(owner, room, run, bots)``        -> {"action", "bot_id", "reply_to"}: who talks next, or that the talk is over
* ``respond(owner, room, run, job, bots)``  -> {"text", "mentions", "sources", "reply_to", "pass", "research"}: one member's turn

Rules this module keeps (the model wrappers, persona card, usage tags, tool and citation helpers all come from
``team_brain``; nothing is copied or changed there):

* There is no visible leader.  ``attend`` runs on one neutral model (the engine already applied the group's model
  override to ``bots``; otherwise the room's host model) with a short decision prompt.  It reads the latest user message
  and the real shared timeline with message ids.  Every semantic choice (who speaks, whether to stop, whether the user
  asked for an explicit task mode) is the model's; no keyword detection here.  Code only validates the answer against
  structure: real member ids, real message ids, the allowed action set, members who may not speak right now.
* ``respond`` uses only the speaking bot's own model and persona.  The prompt holds the room's recall string
  (``room["recall"]``, already filtered by the engine), shared notes, the visible timeline with quoted text, author
  and roles.  Never a private chat, portfolio or another room.  Everything written by a person or a tool is fenced as
  untrusted data (``team_brain._fence``).
* A turn is a short, spontaneous chat message, not a report.  The member may stay silent (``pass``) unless the job is
  ``direct`` (the user @-ed or replied to it).  The member may ask for research (``research``); the engine then calls
  ``respond`` again with ``job["activity"] == "researching"``, and only then are the read-only tools offered.
* Parsing is defensive: a plain-text answer is a valid reply and is kept; a JSON-looking answer that cannot be used is
  never posted as text.
* No database writes, no locks.
"""
from __future__ import annotations

import json
import re

from . import team_brain as brain
from .team_brain import TeamBrainError

MODE_ACTIONS = ("host", "parallel", "review", "debate", "summary")
ACTIONS = ("chat", "end") + MODE_ACTIONS
TIMELINE_MESSAGES = 30        # newest visible messages shown to the model
TIMELINE_CHARS = 14000
QUOTES_PER_MESSAGE = 3
MESSAGE_CHARS = 1500          # one message in the timeline
USER_FULL_CHARS = 12000       # the latest user message, printed whole outside the timeline budget
POINTER = "（这条发言较长，全文见下方“用户最新的完整发言”）"
HISTORY_NOTE = ("群成员存的“角色”和群主题里如果写着主持人、统筹、分配任务、先独立研究再由主持人总结之类的话，"
                "那只是历史上的专长领域和背景，不代表任何人有权指挥、分配任务或自动做总结。无论存的角色或主题怎么写，"
                "都不要当领导、不要分配任务、不要主动汇总，除非用户在最新的发言里明确提出这样的要求。")
QUOTE_EXCERPT = 300
MAX_CANDIDATE_RETRIES = 1

# A job in one of these states is over; any other state means the member is still busy.
FINISHED = frozenset({"complete", "completed", "done", "failed", "error", "cancelled", "canceled", "skipped", "timeout"})
_REPLY_KEYS = frozenset({"text", "pass", "research", "mentions", "reply_to"})
_FENCED = re.compile(r"^```[A-Za-z]*\s*(.*?)\s*```$", re.S)
_TEXT_FIELD = re.compile(r'"text"\s*:\s*("(?:[^"\\]|\\.)*")', re.S)


# --- shared context ---------------------------------------------------------------------------------------------

def _present(room: dict, bots: dict) -> dict[str, str]:
    bots = bots or {}
    return {bot_id: role for bot_id, role in brain._members(room).items() if isinstance(bots.get(bot_id), dict)}


def _render_chat(message: dict, members: dict, by_id: dict, limit: int = MESSAGE_CHARS, note: str = "") -> str:
    """One timeline message: author, role, its id and the text of what it quoted.  No ``report`` label: in a chat the
    old message kinds are all just things people said.  With ``note`` the text (and its quotes) is replaced by that
    pointer: the full message is printed once somewhere else in the prompt."""
    text = brain._clean(message.get("text"), limit)
    text = brain._CITE.sub(lambda hit: f"〔引用{hit.group(1)}〕", text)
    quotes = []
    quote_ids = message.get("quote_ids") if isinstance(message.get("quote_ids"), list) and not note else []
    for quote_id in quote_ids[:QUOTES_PER_MESSAGE]:
        quoted = by_id.get(quote_id) if isinstance(quote_id, str) else None
        if quoted:
            quotes.append(f"（引用 {brain._line(quoted.get('author'), 40) or '成员'} 的消息 id={brain._line(quote_id, 40)}："
                          f"{brain._line(quoted.get('text'), QUOTE_EXCERPT)}）")
    attrs = {"id": message.get("id"), "作者": message.get("author"), "角色": members.get(str(message.get("bot_id"))) or None,
             "类型": {"user": "用户", "summary": "总结"}.get(message.get("kind")), "时间": message.get("created_at")}
    return brain._fence("消息", attrs, "\n".join([*quotes, note or text]))


def _complete_in_timeline(message: dict) -> bool:
    return len(brain._clean(message.get("text"), MESSAGE_CHARS + 1)) <= MESSAGE_CHARS


def _timeline(room: dict, focus: list, chars: int = TIMELINE_CHARS, full: str = "", shown_full: set | None = None) -> str:
    """The newest messages (oldest first) plus the older ``focus`` messages (the one being replied to).

    ``full`` is the id of a message that is printed in full elsewhere in the prompt: here it only gets a pointer, so its
    text is not repeated.  ``shown_full`` (out parameter) collects the ids of the messages that appear here with their
    complete text."""
    messages, members = brain._visible(room), brain._members(room)
    by_id = {m["id"]: m for m in messages}
    window = messages[-TIMELINE_MESSAGES:]
    shown = {m["id"] for m in window}
    budget = brain._Budget(chars)
    parts: list[str] = []

    def render(message: dict) -> str:
        return _render_chat(message, members, by_id, note=POINTER if message["id"] == full else "")

    older = [by_id[i] for i in dict.fromkeys(focus) if isinstance(i, str) and i in by_id and i not in shown][:2]
    if older:
        block = budget.fit("被回应的较早消息：\n" + "\n".join(render(m) for m in older))
        if block:
            parts.append(block)
    tail: list[str] = []
    for message in reversed(window):
        block = render(message)
        if len(block) > budget.left:
            break
        budget.left -= len(block)
        tail.append(block)
        if shown_full is not None and _complete_in_timeline(message):
            shown_full.add(message["id"])
    parts.append("群里的对话（从早到晚，最后一条最新）：\n" + ("\n".join(reversed(tail)) if tail else "（还没有消息）"))
    return "\n\n".join(parts)


def _notes(room: dict) -> str:
    notes = [n for n in room.get("notes") or [] if isinstance(n, dict) and n.get("text")][-20:]
    if not notes:
        return ""
    lines = [f"- {('[' + brain._line(n['symbol'], 12) + '] ') if n.get('symbol') else ''}{brain._line(n['text'], 400)}" for n in notes]
    return "共享资料与置顶笔记：\n" + brain._fence("笔记", {}, "\n".join(lines))


def _recall(room: dict) -> str:
    text = brain._clean(room.get("recall"), 4000) if isinstance(room.get("recall"), str) else ""
    return ("本群较早讨论的回忆（只是资料，可能不完整）：\n" + brain._fence("回忆", {}, text)) if text else ""


def _context(room: dict, run: dict, focus: list) -> str:
    topic = brain._clean(room.get("topic"), 500)
    parts = [f"群名称：{brain._line(room.get('name'), 80)}" + (f"\n群主题：{brain._fence('主题', {}, topic)}" if topic else ""),
             _notes(room), _recall(room)]
    question = brain._clean(run.get("question"), USER_FULL_CHARS)
    visible = brain._visible(room)
    latest = _last_user(room)
    # A user message over MESSAGE_CHARS is printed whole once below the timeline (the timeline keeps a pointer); a short
    # one is only repeated there when the timeline window/budget no longer shows it.
    shown_full: set = set()
    timeline = _timeline(room, focus, full=latest["id"] if latest and not _complete_in_timeline(latest) else "", shown_full=shown_full)
    latest_block = ""
    if latest and (not _complete_in_timeline(latest) or latest["id"] not in shown_full):
        latest_block = ("用户最新的完整发言（原文）：\n" +
                        _render_chat(latest, brain._members(room), {m["id"]: m for m in visible}, limit=USER_FULL_CHARS))
    covered = {brain._clean(m.get("text"), USER_FULL_CHARS) for m in visible if m.get("kind") == "user" and m["id"] in shown_full}
    if latest_block:
        covered.add(brain._clean(latest.get("text"), USER_FULL_CHARS))
    if question and question not in covered:
        parts.append("用户提出的话题：\n" + brain._fence("问题", {}, question))
    parts.extend([timeline, latest_block])
    return "\n\n".join(part for part in parts if part)


def _last_user(room: dict) -> dict | None:
    return next((m for m in reversed(brain._visible(room)) if m.get("kind") == "user"), None)


# --- attend -----------------------------------------------------------------------------------------------------

def _is_attention(job: object) -> bool:
    """True for the neutral-attention job the engine seeds on the first decision: a dict with activity=listening and
    status=running. It is not a speaker. Anything else (including non-dict legacy jobs) is not attention."""
    return isinstance(job, dict) and job.get("activity") == "listening" and job.get("status") == "running"


def _is_first(room: dict, run: dict) -> bool:
    """True before anybody answered in this run: only then may the model switch to an explicit task mode."""
    tasks = run.get("tasks") or []
    if not isinstance(tasks, (list, tuple)) or any(not _is_attention(job) for job in tasks):
        return False
    messages = list(brain._visible(room))
    run_id = run.get("id")
    start = 0
    if not tasks:
        # No current-turn tasks: a newer user message in this run interrupts the ongoing chat,
        # so only agent replies posted after the latest user message count.
        for i, m in enumerate(messages):
            if m.get("run_id") == run_id and m.get("kind") == "user":
                start = i + 1
    return not any(m.get("run_id") == run_id and m.get("kind") != "user" for m in messages[start:])


def _blocked(room: dict, run: dict, present: dict) -> set[str]:
    """Members who must not be picked now: busy (typing / researching / queued), declined since the last message, or the
    author of the newest message (no back-to-back monologue)."""
    visible = brain._visible(room)
    last_id = visible[-1]["id"] if visible else None
    out: set[str] = set()
    for job in run.get("tasks") or []:
        if not isinstance(job, dict) or job.get("bot_id") not in present:
            continue
        if _is_attention(job):
            continue                         # neutral attention job, not a speaker
        status = job.get("status")
        if status in ("failed", "stopped"):
            out.add(job["bot_id"])           # failed/stopped speaker (e.g. sick provider): never a next candidate
            continue
        if (status not in FINISHED) if isinstance(status, str) and status else job.get("activity") == "researching":
            out.add(job["bot_id"])           # still queued / typing / researching: never picked a second time
        if job.get("declined") is True:
            after = job.get("declined_after")      # the message the member had seen when it declined, if the engine says so
            if not (isinstance(after, str) and after and after != last_id):
                out.add(job["bot_id"])
    if visible and visible[-1].get("kind") != "user" and visible[-1].get("bot_id") in present:
        out.add(visible[-1]["bot_id"])
    return out


def _pending_named(room: dict, run: dict, present: dict, blocked: set) -> list[str]:
    """Members the latest user message @-ed or replied to who have not answered it yet (in roster order)."""
    visible = brain._visible(room)
    latest = _last_user(room)
    if not latest:
        return []
    by_id = {m["id"]: m for m in visible}
    named = {b for b in latest.get("mentions") or [] if isinstance(b, str)}
    named |= {str(by_id[q].get("bot_id")) for q in latest.get("quote_ids") or [] if isinstance(q, str) and q in by_id}
    first_user = next((m for m in visible if m.get("kind") == "user" and m.get("run_id") == run.get("id")), None)
    if not named and first_user is latest:
        named = {b for b in run.get("targets") or [] if isinstance(b, str)}
    answered = {m.get("bot_id") for m in visible[visible.index(latest) + 1:] if m.get("kind") != "user"}
    return [b for b in present if b in named and b not in answered and b not in blocked]


def _pick(token, candidates: dict, bots: dict) -> str | None:
    token = str(token or "").strip()
    if token in candidates:
        return token
    names: dict[str, list] = {}
    for bot_id in candidates:
        names.setdefault(str(bots[bot_id].get("name") or "").strip().lower(), []).append(bot_id)
    hit = names.get(token.lstrip("@").strip().lower()) or []
    return hit[0] if len(hit) == 1 else None


def _decision_obj(content) -> dict | None:
    obj = brain._json_object(content)
    if obj is not None:
        return obj
    word = brain._strip_think(content).strip().strip("`\"' ").lower()
    return {"action": word} if word in ACTIONS else None


def _attend_prompt(room: dict, run: dict, present: dict, bots: dict, candidates: dict, blocked: set, pending: list, first: bool):
    latest = _last_user(room)
    actions = ("chat（让一位成员接话）、end（这轮对话到此为止）" +
               ("、host / parallel / review / debate / summary（仅当用户明确要求这种任务方式时，见下）" if first else ""))
    system = (
        f"你在一个投研群聊里，只负责在每条消息之后快速判断接下来谁说话，或者对话是否该结束。你不是主持人，群里没有领导，"
        f"不做计划，不分配任务，也不发言。{brain._RULES}\n{HISTORY_NOTE}\n"
        "只输出一个 JSON 对象：{\"action\": \"...\", \"bot_id\": \"成员id\", \"reply_to\": \"消息id\"}。"
        f"action 可选：{actions}。\n"
        "判断依据是用户最新的发言和下面带 id 的真实群聊时间线，凭对语义的理解决定，不要按关键词机械判断。\n"
        "- chat：bot_id 必须取自候选名单，reply_to 填这位成员要回应的那条消息的 id（必须是时间线里真实存在的 id）。"
        "如果这位成员是在回应另一位成员的观点（比如接话、反驳、补充），reply_to 优先填那位成员那条具体发言的 id，而不是用户的消息或随手选最后一条。"
        "选能带来新信息、不同视角、有分量的反驳、对他人观点的反应、或者退一步重新审视问题的成员；"
        "不要让同一位成员连续自说自话，不要选只会重复已有观点的人。"
        "如果用户 @ 了某些成员或回复了某位成员的消息，被点名且还没回应的成员先说；用户 @ 所有人时按顺序一位接一位。\n"
        "- 区分两种情形：用户直接 @ 某位成员或回复某位成员、问的是明确具体的问题或简单追问时，被问的成员答完通常就该 end，"
        "不要再拉别人来补充，除非答案引出了真实的分歧或用户明显想听更多人的看法；开放的共享话题才让多位成员接着聊。\n"
        "- 用户在群里讨论一个共享话题（比如问大家怎么看）时，即使没有 @ 任何人，也没有要求辩论，"
        "这个话题也值得多位有不同看法的成员各自表态并互相回应；不必凑轮数，有新东西可说就继续，没有就结束。\n"
        "- end：用户表示不用再聊/停下来（包括一开始就这样说）、话题已经自然说完、再说只会重复、或者已经没有合适的人选时。\n"
        + ("- 切换任务模式（只有这一次决定可以）：用户明确要求某种工作方式时才切换，host=主持人调度并总结，parallel=成员分头独立研究，"
           "review=互相评审，或用户要求大家各自独立评审同一份材料（即使最后还要汇总，只要要求各自独立评审这份材料，就选 review，不选 parallel），"
           "debate=正式辩论，summary=整理总结。普通的“大家讨论一下/怎么看”仍然是 chat。\n" if first
           else "- 这不是第一次决定，只能选 chat 或 end。\n")
        + "- 已经表示不接话的、正在查资料的、刚发过言的成员不在候选名单里，不要选他们。")
    roster = "\n".join(f"- id={b} {brain._card(bots[b], role)}" for b, role in candidates.items()) or "（目前没有可选成员）"
    skipped = "、".join(brain._line(bots[b].get("name"), 40) for b in present if b in blocked) or "无"
    named = "、".join(f"{brain._line(bots[b].get('name'), 40)}(id={b})" for b in pending) or "无"
    latest_line = (f"用户最新的发言 id={latest['id']}（见时间线）" if latest else "用户还没有发言，只有上面的话题")
    user = (f"这是本次对话的第一次决定：{'是' if first else '否'}\n候选成员：\n{roster}\n暂时不能选的成员：{skipped}\n"
            f"用户点名、还没回应的成员：{named}\n{latest_line}\n\n{_context(room, run, [])}")
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def attend(owner: str, room: dict, run: dict, bots: dict) -> dict:
    present = _present(room, bots)
    if not present:
        raise TeamBrainError("bot_missing", "群里没有可用的成员")
    neutral_id = room.get("host_id") if room.get("host_id") in present else next(iter(present))
    model = brain._resolve_model(bots[neutral_id].get("model"))
    first = _is_first(room, run)
    blocked = _blocked(room, run, present)
    candidates = {b: r for b, r in present.items() if b not in blocked}
    pending = _pending_named(room, run, present, blocked)
    visible = brain._visible(room)
    latest = _last_user(room)
    ids = {m["id"] for m in visible}
    if not candidates and not first:
        return {"action": "end", "bot_id": "", "reply_to": ""}      # nobody is left who could speak: no model call needed
    messages = _attend_prompt(room, run, present, bots, candidates, blocked, pending, first)
    stats = {"calls": 0}

    def judge(obj) -> tuple[dict | None, str]:
        """(result, complaint).  The model's answer checked against the room's real members and message ids."""
        action = str((obj or {}).get("action") or "").strip().lower()
        if action not in ACTIONS or (action in MODE_ACTIONS and not first):
            return None, "action 只能是：" + ("、".join(ACTIONS) if first else "chat 或 end")
        if action != "chat" or not candidates:
            return {"action": "end" if action == "chat" else action, "bot_id": "", "reply_to": ""}, ""
        bot_id = _pick(obj.get("bot_id"), candidates, bots)
        if bot_id is None:
            return None, "bot_id 必须取自候选名单"
        reply_to = obj.get("reply_to") if isinstance(obj.get("reply_to"), str) and obj.get("reply_to") in ids else ""
        if pending and bot_id != pending[0]:           # the user's @ / reply target answers first, @everyone one by one
            bot_id, reply_to = pending[0], latest["id"] if latest else reply_to
        return {"action": "chat", "bot_id": bot_id, "reply_to": reply_to or (visible[-1]["id"] if visible else "")}, ""

    async def go():
        complaint = "无法解析"
        for attempt in range(MAX_CANDIDATE_RETRIES + 1):
            reply = await brain._complete(model, messages, [], None, stats)
            result, complaint = judge(_decision_obj(reply.get("content")))
            if result:
                return result
            messages.append({"role": "assistant", "content": brain._clean(reply.get("content"), 1000)})
            messages.append({"role": "user", "content": f"上面的输出不可用（{complaint}）。请只输出符合要求的 JSON 对象。"})
        raise TeamBrainError("attend_unparseable", "没有得到可用的接话判断")

    return brain._run(go, owner, neutral_id, "attend")


# --- respond ----------------------------------------------------------------------------------------------------

def _flag(value) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() in ("true", "yes", "是"))


def _parse_reply(content) -> dict | None:
    """The member's answer as a dict (``text`` and friends), or ``None`` when it looks like JSON but cannot be used.

    A JSON object with reply keys is the contract.  Anything that is not JSON-looking is a plain reply and is kept as the
    text.  A JSON-looking answer that cannot be parsed is salvaged only through its ``"text"`` field; raw JSON is never
    returned as the text."""
    raw = brain._strip_think(content)
    fenced = _FENCED.match(raw)
    inner = fenced.group(1) if fenced else raw
    obj = brain._json_object(inner)
    if isinstance(obj, dict) and set(obj) & _REPLY_KEYS:
        return obj
    head = inner.lstrip()
    looks_json = head.startswith("{")
    if head.startswith("["):
        try:
            looks_json = isinstance(json.loads(head), (list, dict))
        except ValueError:
            pass
    if not looks_json:
        return {"text": raw}
    hit = _TEXT_FIELD.search(head)
    if hit:
        try:
            return {"text": json.loads(hit.group(1))}
        except ValueError:
            pass
    return None


def _chat_system(bot: dict, role: str, activity: str, direct: bool, allowed: list) -> str:
    persona = f"你是投研群组里的成员。你的设定：{brain._card(bot, role)}。{brain._RULES}\n{HISTORY_NOTE}\n"
    style = (
        "你正在群里和用户、其他成员自然聊天。像真人在群里说话：短（通常一到四句），口语化，直接说想法，"
        "不要写成报告，不要小标题、编号清单、“综上所述”，不要自我介绍，不要复述别人刚说的话。"
        "你可以同意、不同意、补充证据、质疑、改变看法、接别人的话、退一步重新看问题，或者收个尾；"
        "观点出自你自己的角色和立场，不为了凑数而发言。看清是谁在对谁说话，被引用的消息也要读。"
        "如果你是在回应另一位成员的观点，reply_to 填那位成员那条具体发言的 id，不要笼统地回给用户的消息。"
        "事实和数字只能来自群里的消息、笔记、回忆或本次工具返回的资料，不要编造；需要时标明哪些是推断。\n")
    if direct:
        gate = ("这条消息是在直接叫你（用户 @ 了你或回复了你），你必须回答，pass 必须为 false。"
                "如果问的是明确具体的问题或简单追问，答完就停，mentions 留空，不必再点别人接话；"
                "只有话题本身是开放讨论、或你确实需要某位成员的专业意见时才点名。\n")
    else:
        gate = "如果你没有新东西可说、别人已经说到位、或者这事与你无关，就保持沉默：pass 设为 true，text 留空。沉默是正常的。\n"
    if activity == "researching":
        research = ("你刚才决定先查资料。现在可以调用只读工具查询已保存的价格、财务数据和 SEC 申报"
                    if allowed else "你刚才决定先查资料，但现在没有可用的工具，只能依据群里已有的内容作答")
        research += "，然后用一两句自然的话把发现说给大家，需要时用 [n] 引用工具结果的编号。research 填 false。\n"
    elif allowed:
        research = ("如果必须先查已保存的价格、财务或 SEC 资料才能负责任地回答，把 research 设为 true、text 留空，"
                    "系统会让你查完再说；能直接聊的不要查。\n")
    else:
        research = "你没有研究工具，research 填 false。\n"
    out = ("只输出一个 JSON 对象：{\"text\": \"你说的话（中文，可留空）\", \"mentions\": [\"想点名接话的成员名\"], "
           "\"reply_to\": \"你在回应的消息 id\", \"pass\": false, \"research\": false}。mentions 只能填本群其他成员，不需要时给空数组。")
    return persona + style + gate + research + out


def respond(owner: str, room: dict, run: dict, job: dict, bots: dict) -> dict:
    bot_id = job.get("bot_id")
    bot = brain._bot(bots, bot_id)
    role = brain._members(room).get(bot_id, "")
    model = brain._resolve_model(bot.get("model"))
    activity = job.get("activity") if job.get("activity") in ("listening", "typing", "researching") else "typing"
    researching, direct = activity == "researching", job.get("direct") is True
    allowed = brain._allowed_tools(bot)
    if job.get("can_research") is False and not researching:
        allowed = []
    job_reply = job.get("reply_to") if isinstance(job.get("reply_to"), str) else ""
    visible_ids = {m["id"] for m in brain._visible(room)}
    roster = "\n".join(f"- {brain._line(bots[b].get('name'), 60)}（{brain._line(r, 60) or '成员'}）"
                       for b, r in brain._members(room).items() if isinstance(bots.get(b), dict) and b != bot_id)
    target = f"你要回应的消息 id={brain._line(job_reply, 60)}（见对话里同 id 的那条）。\n" if job_reply else ""
    user = f"本群其他成员：\n{roster or '（无）'}\n{target}\n{_context(room, run, [job_reply])}"
    messages = [{"role": "system", "content": _chat_system(bot, role, activity, direct, allowed)},
                {"role": "user", "content": user}]
    schemas = [brain._SCHEMAS[name] for name in allowed] if researching else []
    stats, evidence = {"calls": 0}, []

    async def answer():
        tool_calls = 0
        for turn in range(brain.MAX_TOOL_ROUNDS + 1):
            last = turn == brain.MAX_TOOL_ROUNDS
            reply = await brain._complete(model, messages, schemas, bot.get("reasoning_effort"), stats)
            calls = [c for c in reply.get("tool_calls") or [] if isinstance(c, dict)] if schemas else []
            if not calls:
                return reply.get("content")
            if last:
                raise TeamBrainError("tool_limit", "成员反复调用工具，未能给出发言")
            messages.append(brain._assistant_turn(reply))
            for call in calls:
                if tool_calls >= brain.MAX_TOOL_CALLS:
                    result = "已达到工具调用上限，未执行。"
                else:
                    tool_calls += 1
                    result = await brain._use_tool(bot, call, evidence)
                messages.append({"role": "tool", "tool_call_id": str(call.get("id") or ""), "content": result})
            if turn == brain.MAX_TOOL_ROUNDS - 1:
                messages.append({"role": "user", "content": "工具次数已用完，请不要再调用工具，直接给出你要说的话（JSON 格式）。"})
        raise TeamBrainError("tool_limit", "成员反复调用工具，未能给出发言")  # pragma: no cover

    async def go():
        content = await answer()
        parsed = _parse_reply(content)
        if parsed is None:
            messages.append({"role": "assistant", "content": brain._clean(content, 1000)})
            messages.append({"role": "user", "content": "上面的输出无法解析。请只输出符合要求的 JSON 对象。"})
            retry = await brain._complete(model, messages, [], bot.get("reasoning_effort"), stats)
            parsed = _parse_reply(retry.get("content"))
        return parsed

    obj = brain._run(go, owner, bot_id, "research" if researching else "respond")
    if obj is None:
        raise TeamBrainError("reply_unparseable", "成员的发言无法解析")
    reply_to = obj.get("reply_to") if isinstance(obj.get("reply_to"), str) and obj.get("reply_to") in visible_ids else ""
    reply_to = job_reply if direct and job_reply else (reply_to or job_reply)
    silent = {"text": "", "mentions": [], "sources": [], "reply_to": reply_to, "pass": True, "research": False}

    if _flag(obj.get("research")) and not researching and allowed:
        return {**silent, "pass": False, "research": True}
    text = brain._clean(obj["text"], brain.MAX_REPLY_CHARS) if isinstance(obj.get("text"), str) else ""
    if direct and not text:
        raise TeamBrainError("empty_reply", "成员没有给出发言")
    if not direct and (_flag(obj.get("pass")) or not text):
        return silent
    text, sources = brain._cite_sources(text, evidence)
    if not text.strip():
        if direct:
            raise TeamBrainError("empty_reply", "成员没有给出发言")
        return silent
    return {"text": text, "mentions": brain._mentions(obj.get("mentions"), text, room, bots, bot_id), "sources": sources,
            "reply_to": reply_to, "pass": False, "research": False}
