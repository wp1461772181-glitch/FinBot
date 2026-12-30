"""Conversation brain of the investment-research group (投研群组 5.6, mode ``chat``).

Two synchronous entry points, called from the engine's background worker threads:

* ``consider(owner, room, run, job, bots)`` -> {"action", "reply_to", "intent", "coordinator_id"}: ONE member decides for
  itself whether to speak now (``speak`` / ``pass`` / ``wait`` / ``research``)
* ``respond(owner, room, run, job, bots)``  -> {"text", "mentions", "sources", "reply_to", "pass", "research"}: one member's turn

Rules this module keeps (the model wrappers, persona card, usage tags, tool and citation helpers all come from
``team_brain``; nothing is copied or changed there):

* There is no leader and no central "who speaks next" model.  ``consider`` runs on the deciding member's OWN model with
  its own persona card, its own (already filtered) room recall and the real shared timeline.  The member only decides
  about itself: the prompt never asks it to pick, rank or compare anybody else.  Every semantic choice (is there
  anything new to add, did the user ask somebody else, did the user ask for an explicit workflow) is the model's; there
  is no keyword detection here.  Code only validates the answer against structure: the allowed action and intent sets,
  real message ids, real member ids.
* ``intent`` is the member's reading of what the USER explicitly asked for, never of its own wishes.  It can only be
  non-``chat`` when ``job["initial"]`` is true (the first decision after a new user message).  ``coordinator_id`` is
  only kept when the user named (@-ed, or wrote the name of) that member.  The engine counts the votes.
* A decision that cannot be parsed after one retry falls back to something that depends on this member alone: ``speak``
  when the job is initial or direct (``respond`` may still stay silent), otherwise ``pass``.  A provider error is raised.
* ``respond`` uses only the speaking bot's own model and persona.  The prompt holds the room's recall string
  (``room["recall"]``, already filtered by the engine), shared notes, the visible timeline with quoted text, author
  and roles.  Never a private chat, portfolio or another room.  Everything written by a person or a tool is fenced as
  untrusted data (``team_brain._fence``).  The engine hands ``respond`` a fresh snapshot, so a draft is never kept: if the
  timeline changed the member re-reads it, and may revise or drop what it wanted to say.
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

ACTIONS = ("speak", "pass", "wait", "research")
INTENTS = ("chat", "host", "parallel", "debate", "review", "summary")
TIMELINE_MESSAGES = 30        # newest visible messages shown to the model
TIMELINE_CHARS = 14000
QUOTES_PER_MESSAGE = 3
MESSAGE_CHARS = 1500          # one message in the timeline
USER_FULL_CHARS = 12000       # the latest user message, printed whole outside the timeline budget
RECALL_CHARS = 7600           # room recall in a speaking prompt
DECIDE_RECALL_CHARS = 1500    # light recall in a decision prompt
POINTER = "（这条发言较长，全文见下方“用户最新的完整发言”）"
HISTORY_NOTE = ("群成员存的“角色”和群主题里如果写着主持人、统筹、分配任务、先独立研究再由主持人总结之类的话，"
                "那只是历史上的专长领域和背景，不代表任何人有权指挥、分配任务或自动做总结。无论存的角色或主题怎么写，"
                "都不要当领导、不要分配任务、不要主动汇总，除非用户在最新的发言里明确提出这样的要求。")
QUOTE_EXCERPT = 300
MAX_DECISION_RETRIES = 1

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


def _recall(room: dict, limit: int = RECALL_CHARS) -> str:
    text = brain._clean(room.get("recall"), limit) if isinstance(room.get("recall"), str) else ""
    return ("本群较早讨论的回忆（只是资料，可能不完整）：\n" + brain._fence("回忆", {}, text)) if text else ""


def _context(room: dict, run: dict, focus: list, recall_chars: int = RECALL_CHARS) -> str:
    topic = brain._clean(room.get("topic"), 500)
    light = recall_chars == DECIDE_RECALL_CHARS
    notes = {**room, "notes": (room.get("notes") or [])[-3:]} if light else room
    parts = [f"群名称：{brain._line(room.get('name'), 80)}" + (f"\n群主题：{brain._fence('主题', {}, topic)}" if topic else ""),
             _notes(notes), _recall(room, recall_chars)]
    question = brain._clean(run.get("question"), USER_FULL_CHARS)
    visible = brain._visible(room)
    latest = _last_user(room)
    # A user message over MESSAGE_CHARS is printed whole once below the timeline (the timeline keeps a pointer); a short
    # one is only repeated there when the timeline window/budget no longer shows it.
    shown_full: set = set()
    timeline = _timeline(room, focus, chars=5600 if light else TIMELINE_CHARS, full=latest["id"] if latest and not _complete_in_timeline(latest) else "", shown_full=shown_full)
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


# --- consider ---------------------------------------------------------------------------------------------------

def _named_by_user(room: dict, run: dict, present: dict) -> set[str]:
    """Members the latest user message @-ed or replied to.  Structure only (mention ids, quoted authors, the run's
    targets for the opening message), never words."""
    latest = _last_user(room)
    if not latest:
        return set()
    by_id = {m["id"]: m for m in brain._visible(room)}
    named = {b for b in latest.get("mentions") or [] if isinstance(b, str)}
    named |= {str(by_id[q].get("bot_id")) for q in latest.get("quote_ids") or []
              if isinstance(q, str) and q in by_id and by_id[q].get("kind") != "user"}
    first_user = next((m for m in brain._visible(room) if m.get("kind") == "user" and m.get("run_id") == run.get("id")), None)
    if not named and first_user is latest:
        named = {b for b in run.get("targets") or [] if isinstance(b, str)}
    return {b for b in named if b in present}


def _member_id(token, present: dict, bots: dict) -> str:
    """A real member id from an id or a unique member name (with or without ``@``); empty when it is neither."""
    token = str(token or "").strip()
    if token in present:
        return token
    wanted = token.lstrip("@").strip().casefold()
    hits = [b for b in present if wanted and str(bots[b].get("name") or "").strip().casefold() == wanted]
    return hits[0] if len(hits) == 1 else ""


def _chair(token, intent: str, room: dict, run: dict, present: dict, bots: dict) -> str:
    """The temporary coordinator the model named: only for an explicit workflow, and only when the USER named that
    member (an @ mention, or the member's name written in the user's message)."""
    bot_id = _member_id(token, present, bots) if intent != "chat" else ""
    if not bot_id:
        return ""
    if bot_id in _named_by_user(room, run, present):
        return bot_id
    latest = _last_user(room)
    said = brain._clean((latest or {}).get("text") if latest else run.get("question"), USER_FULL_CHARS).casefold()
    name = str(bots[bot_id].get("name") or "").strip().casefold()
    return bot_id if name and name in said else ""


def _decision_obj(content) -> dict | None:
    obj = brain._json_object(content)
    if obj is not None:
        return obj
    word = brain._strip_think(content).strip().strip("`\"' ").lower()
    return {"action": word} if word in ACTIONS else None


def _consider_system(bot: dict, role: str, initial: bool, can_research: bool) -> str:
    research = ("- research：要负责任地回答，必须先查已保存的价格、财务或 SEC 资料，而你现在没有这些数据。\n"
                if can_research else "")
    intent = (
        "- 这是用户新发言之后的第一次判断，所以要同时填 intent：只看用户在最新发言里是否明确要求了某种工作方式，"
        "不是你自己想怎么聊。host=用户要求由一位成员主持调度并总结，parallel=用户要求成员分头独立研究，"
        "review=用户要求互相评审（或各自独立评审同一份材料），debate=用户要求正式辩论，summary=用户要求整理总结。"
        "普通提问、“大家怎么看”、讨论都填 chat；拿不准就填 chat。只有用户明确点名了某位成员来主持或统筹时，"
        "coordinator_id 才填那位成员的 id（必须来自成员名单），否则留空。\n" if initial else
        "- intent 一律填 \"chat\"，coordinator_id 留空。\n")
    return (
        f"你是投研群组里的成员。你的设定：{brain._card(bot, role)}。{brain._RULES}\n{HISTORY_NOTE}\n"
        "群里没有领导，也没有人替你决定该谁说话。现在只由你自己判断：读完最新的群聊，你此刻要不要说话。"
        "你只为自己做决定，不要替别人选择，不要比较或排序其他成员；其他成员此刻也各自独立判断。"
        "这只是快速判断，不要写发言内容，不要调用工具。\n"
        "只输出一个 JSON 对象：{\"action\": \"speak\", \"reply_to\": \"消息id\", \"intent\": \"chat\", \"coordinator_id\": \"\"}。\n"
        "action 的含义：\n"
        "- speak：从你自己的角色、关注点和记忆出发，你有值得现在说的话：别人还没提到的新角度、有依据的反驳或质疑、"
        "对别人观点的回应（包括别人对你的批评、提问或点名）、需要 @ 某位成员追问、对自己或别人说法的补充或修正。"
        "reply_to 填你要回应的那条消息的 id（必须是对话里真实存在的 id）；回应的是某位成员的观点时，填那位成员那条具体发言的 id。\n"
        "- pass：你没有新东西，别人已经说到位，话题与你无关，或者再说只是客套、感谢、附和、重复。沉默是正常的，不必凑数。"
        "用户表示不用再聊、停下来时选 pass；用户明确只让另一位成员回答、没有叫你时也选 pass；"
        "别人刚说的只是礼貌或收尾时，不要为了接话而接话。\n"
        "- wait：你可能有话要说，但想先看到别人（比如被问到的成员）说完再说；之后群里有新消息时你会再判断一次。\n"
        + research + intent +
        "判断依据是用户最新的发言、群里最新的一条发言，以及下面带 id 的真实对话和你自己的回忆，凭对语义的理解，不要按关键词机械判断。")


def _consider_user(room: dict, run: dict, bot_id: str, present: dict, bots: dict, initial: bool, direct: bool,
                   can_research: bool) -> str:
    visible = brain._visible(room)
    latest = _last_user(room)
    others = "\n".join(f"- id={b} 名字：{brain._line(bots[b].get('name'), 60)}；角色：{brain._line(r, 60) or '成员'}"
                       for b, r in present.items() if b != bot_id) or "（没有其他成员）"
    named = _named_by_user(room, run, present)
    if named:
        names = "、".join(brain._line(bots[b].get("name"), 40) + ("（就是你）" if b == bot_id else "") for b in present if b in named)
        named_line = f"用户在最新发言里点名（@ 或回复）了：{names}"
    else:
        named_line = "用户在最新发言里没有点名任何成员"
    last = visible[-1] if visible else None
    if last is None:
        last_line = "群里还没有发言"
    else:
        who = "你自己" if str(last.get("bot_id")) == bot_id and last.get("kind") != "user" else (
            "用户" if last.get("kind") == "user" else brain._line(last.get("author"), 40) or "某位成员")
        last_line = f"群里最新的一条发言 id={brain._line(last['id'], 40)}，来自{who}"
    after = visible[visible.index(latest) + 1:] if latest in visible else visible
    mine = [m for m in after if m.get("kind") != "user" and str(m.get("bot_id")) == bot_id]
    mine_line = f"你在用户最新发言之后已经说过：是（最近一条 id={brain._line(mine[-1]['id'], 40)}）" if mine else "你在用户最新发言之后还没有说过话"
    latest_line = f"用户最新的发言 id={brain._line(latest['id'], 40)}（见对话）" if latest else "用户还没有发言，只有上面的话题"
    flags = [f"这是用户新发言之后的第一次判断：{'是' if initial else '否（别人刚发了言，或你之前选择了等待，请重新判断）'}"]
    if direct:
        flags.append("用户直接叫了你，你需要回答，所以选 speak。")
    flags.append(f"你{'可以' if can_research else '不能'}先查资料。")
    return (f"你自己：id={bot_id} 名字：{brain._line(bots[bot_id].get('name'), 60)}\n其他成员：\n{others}\n"
            f"{named_line}\n{latest_line}\n{last_line}\n{mine_line}\n" + "\n".join(flags) +
            f"\n\n{_context(room, run, [], recall_chars=DECIDE_RECALL_CHARS)}")


def consider(owner: str, room: dict, run: dict, job: dict, bots: dict) -> dict:
    """One member's own decision: {"action": speak|pass|wait|research, "reply_to", "intent", "coordinator_id"}."""
    job = job if isinstance(job, dict) else {}
    bot_id = job.get("bot_id")
    bot = brain._bot(bots, bot_id)
    present = _present(room, bots)
    if bot_id not in present:
        raise TeamBrainError("bot_missing", "成员已不在群里")
    model = brain._resolve_model(bot.get("model"))
    initial, direct = job.get("initial") is True, job.get("direct") is True
    can_research = job.get("can_research") is not False and bool(brain._allowed_tools(bot))
    visible = brain._visible(room)
    ids = {m["id"] for m in visible}
    last_id = visible[-1]["id"] if visible else ""
    messages = [{"role": "system", "content": _consider_system(bot, present[bot_id], initial, can_research)},
                {"role": "user", "content": _consider_user(room, run, bot_id, present, bots, initial, direct, can_research)}]
    stats = {"calls": 0}

    def judge(obj) -> tuple[dict | None, str]:
        action = str((obj or {}).get("action") or "").strip().lower()
        if action not in ACTIONS:
            return None, "action 只能是：" + "、".join(ACTIONS)
        if action == "research" and not can_research:
            action = "speak"                           # nothing to research with: say what you can
        if direct and action in ("pass", "wait"):
            action = "speak"                           # the user asked this member by name
        reply_to = obj.get("reply_to") if isinstance(obj.get("reply_to"), str) and obj.get("reply_to") in ids else ""
        reply_to = (reply_to or last_id) if action in ("speak", "research") else ""
        intent = str(obj.get("intent") or "chat").strip().lower()
        intent = intent if initial and intent in INTENTS else "chat"
        coordinator = _chair(obj.get("coordinator_id"), intent, room, run, present, bots)
        return {"action": action, "reply_to": reply_to, "intent": intent, "coordinator_id": coordinator}, ""

    async def go():
        for _attempt in range(MAX_DECISION_RETRIES + 1):
            reply = await brain._complete(model, messages, [], None, stats)
            result, complaint = judge(_decision_obj(reply.get("content")))
            if result:
                return result
            messages.append({"role": "assistant", "content": brain._clean(reply.get("content"), 1000)})
            messages.append({"role": "user", "content": f"上面的输出不可用（{complaint}）。请只输出符合要求的 JSON 对象。"})
        # Unusable twice: this member's own fallback.  respond() may still decide to stay silent.
        return {"action": "speak" if initial or direct else "pass", "reply_to": last_id if initial or direct else "",
                "intent": "chat", "coordinator_id": ""}

    return brain._run(go, owner, bot_id, "consider")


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
        "不要写成报告，不要小标题、编号清单、“综上所述”，不要自我介绍，不要复述别人刚说的话，"
        "不要客套、重复感谢或为了礼貌多说一句。"
        "你可以同意、不同意、补充证据、质疑、改变看法、接别人的话、退一步重新看问题，或者收个尾；"
        "有不同看法就直说，别人在批评或反驳你时认真回应；需要某位成员的专业意见时，在话里用 @ 点名他。"
        "观点出自你自己的角色和立场，不为了凑数而发言。看清是谁在对谁说话，被引用的消息也要读。"
        "如果你是在回应另一位成员的观点，reply_to 填那位成员那条具体发言的 id，不要笼统地回给用户的消息。"
        "下面的群聊是此刻最新的：如果在你思考的这段时间里别人已经说了你想说的，或者新消息改变了局面，"
        "就按现在的局面重新想，需要时修改你原本的想法，不再需要说就保持沉默；不要说已经过时的话。"
        "事实和数字只能来自群里的消息、笔记、回忆或本次工具返回的资料，不要编造；需要时标明哪些是推断。\n")
    if direct:
        gate = ("这条消息是在直接叫你（用户 @ 了你或回复了你），你必须回答，pass 必须为 false。"
                "如果问的是明确具体的问题或简单追问，答完就停，mentions 留空，不必再点别人接话；"
                "只有话题本身是开放讨论、或你确实需要某位成员的专业意见时才点名。\n")
    else:
        gate = ("如果你没有新东西可说、别人已经说到位、或者这事与你无关，就保持沉默：pass 设为 true，text 留空。沉默是正常的。"
                "如果用户明确只让另一位成员回答，也保持沉默。\n")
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
    draft = job.get("draft") or {}
    if draft:
        user += "\n查资料期间群里有新发言。请结合最新讨论，自行修订草稿或保持沉默。保留仍适用的来源编号。\n"
        user += brain._fence("此前未发布的草稿与证据", {}, json.dumps(draft, ensure_ascii=False))
    messages = [{"role": "system", "content": _chat_system(bot, role, activity, direct, allowed)},
                {"role": "user", "content": user}]
    schemas = [brain._SCHEMAS[name] for name in allowed] if researching else []
    stats, evidence = {"calls": 0}, list(draft.get("sources") or [])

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
