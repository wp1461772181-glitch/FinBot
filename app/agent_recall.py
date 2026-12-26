"""Past conversations: an owner-only index the agent reads when the owner says 上次/之前/我们聊过.

The index holds, per conversation, the owner's own questions (row 0) and the summary segments that
``agent_context_summary`` appended (rows 1..), each with the conversation's name.  It is fed by the
chat store as rows are written and can be rebuilt from those tables with ``backfill``.

What it returns is memory, not evidence: the tool result is labelled 往事，不是证据, is never numbered
and never becomes a citation, so a figure the answer takes from it still needs this turn's read.

Retrieval is lexical (CJK bigrams and Latin words, scored in Python over the owner's rows).  The
knowledge store's hybrid retrieval is bound to knowledge documents and their index generations, and a
single owner's conversations are few, so a separate vector collection is not worth its upkeep yet.

Scope (second edition): a row belongs to the bot whose line its conversation is (``agent_conversations.
bot_id``), so it follows the conversation without a copy.  A bot searches its own line; the default bot
searches every bot's.  A deleted bot's line is archived and no longer searched.
"""
from __future__ import annotations

import logging
import re
import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from .agent_chat_models import (AgentBot, AgentConversation, AgentConversationRecall, AgentConversationSummary,
                                AgentConversationTitle, AgentMessage)
from .database import SessionLocal
from .agent_workflow.fp_flags import flag

log = logging.getLogger(__name__)

LABEL = "往事，不是证据"
# SW2 K4 (FINBOT_SW2_MEMORY_PRELOAD): the receipt note says what a memory may carry; the SW1 text is the switch-off text.
NOTE_SW1 = ("这些是以前对话的摘要和用户当时的提问，只用来知道聊过什么、在哪个对话。它们不是证据，不编号，不能引用；"
        "回答里的数字和事实仍要在本轮重新读取并引用本轮的 [n]。")
NOTE_SW2 = "这些是以前对话的摘要和用户当时的提问，只用来知道聊过什么、在哪个对话。它们不是证据，不编号，不能引用；转述当时说过的话可以，注明是哪天的说法、不标 [n]；要把数字当作现在的事实写出，仍要在本轮重新读取并引用本轮的 [n]。"
def note():
    return NOTE_SW2 if flag("FINBOT_SW2_MEMORY_PRELOAD", True) else NOTE_SW1
MAX_LIMIT = 5
READ_MAX_MESSAGES = 10
READ_MESSAGE_CHARS = 12000
QUESTIONS_MAX_CHARS = 1200
SUMMARY_SHOWN_CHARS = 400
SCAN_ROWS = 600            # the owner's newest index rows that one search scores
TITLE_MAX_CHARS = 120

# Words that only say "remember when"; they would match every conversation.
_STOP_WORDS = ("上次", "上回", "之前", "以前", "前面", "前几天", "我们", "咱们", "聊过", "聊了", "说过", "说了", "问过", "问了",
               "讨论", "提到", "记得", "什么", "哪些", "怎么", "一下", "那个", "这个", "时候", "关于", "多少")
_STOP_CHARS = "的了是吗呢吧啊和与及在把被说过对"
_SPLIT = re.compile("|".join(map(re.escape, _STOP_WORDS)) + "|[" + _STOP_CHARS + "]")
_CJK = re.compile(r"[㐀-鿿]+")
_LATIN = re.compile(r"[a-z0-9][a-z0-9.\-]*[a-z0-9]|[a-z]", re.I)
_LATIN_STOP = {"the", "we", "what", "about", "did", "last", "time", "talk", "talked", "said", "earlier", "before"}


def terms(query: str) -> list[str]:
    """Search terms of a recall question: CJK bigrams (a lone character is too common) and Latin words."""
    text = str(query or "").casefold()
    found: list[str] = []
    for run in _CJK.findall(text):
        for piece in _SPLIT.split(run):
            found.extend(piece[i:i + 2] for i in range(len(piece) - 1))
    found.extend(w for w in _LATIN.findall(_CJK.sub(" ", text)) if len(w) >= 2 and w not in _LATIN_STOP)
    return list(dict.fromkeys(found))


# The row a routine task's post opens with in a bot's line (agent_tasks.POST_HEAD): not the owner's question.
TASK_POST_HEAD = "【例行任务结果】"
WORK_END_HEAD = "【任务结果】"      # the row a finished card job's end message opens with (app.work): not the owner's question either


def owner_message_clause():
    """SQL condition on ``AgentMessage``: the row is the owner's own words.  System-posted head rows (task briefs, work-end messages, the monthly
    memory message) are stored with role ``user`` too, but carry a head and ``agent_tasks.POST_NOTE``; none of them is his."""
    from sqlalchemy import and_
    from .agent_tasks import POST_NOTE
    return and_(AgentMessage.role == "user", ~AgentMessage.content.contains(POST_NOTE, autoescape=True),
                ~AgentMessage.content.startswith(TASK_POST_HEAD), ~AgentMessage.content.startswith(WORK_END_HEAD))


def _title(db, cid: uuid.UUID) -> str:
    custom = db.get(AgentConversationTitle, cid)
    if custom is not None and custom.title:
        return custom.title[:TITLE_MAX_CHARS]
    first = db.scalar(select(AgentMessage.content).where(AgentMessage.conversation_id == cid, AgentMessage.role == "user",
                                                         ~AgentMessage.content.startswith(TASK_POST_HEAD), ~AgentMessage.content.startswith(WORK_END_HEAD))
                      .order_by(AgentMessage.sequence.asc()).limit(1))
    return " ".join(str(first or "新建对话").split())[:TITLE_MAX_CHARS]


def _upsert(db, cid: uuid.UUID, owner: str, seq: int, title: str, text: str) -> None:
    statement = insert(AgentConversationRecall).values(conversation_id=cid, seq=seq, owner_hash=owner, title=title, text=text)
    db.execute(statement.on_conflict_do_update(
        index_elements=[AgentConversationRecall.conversation_id, AgentConversationRecall.seq],
        set_={"title": title, "text": text, "updated_at": func.now()}))


def _owner(db, cid: uuid.UUID) -> str | None:
    return db.scalar(select(AgentConversation.owner_hash).where(AgentConversation.id == cid))


def _join_questions(existing: str, question: str) -> str:
    question = " ".join(str(question or "").split())
    if len(question) < 2 or question in existing.split(" / "):
        return existing
    joined = f"{existing} / {question}" if existing else question
    return joined if len(joined) <= QUESTIONS_MAX_CHARS else existing


def index_question(conversation_id: str, question: str) -> None:
    """The owner asked something in this conversation: row 0 keeps their questions, in order."""
    cid = uuid.UUID(str(conversation_id))
    with SessionLocal() as db:
        owner = _owner(db, cid)
        if owner is None:
            return
        row = db.get(AgentConversationRecall, (cid, 0))
        text = _join_questions(row.text if row else "", question)
        if row is not None and text == row.text:
            return
        _upsert(db, cid, owner, 0, _title(db, cid), text)
        db.commit()


def _readable(content) -> str:
    """A summary row as searchable text: a rolling version is rendered, a legacy segment is as it is."""
    from .agent_context import parse_rolling, render_rolling
    rolling = parse_rolling(content)
    return " ".join((render_rolling(rolling) if rolling is not None else str(content or "")).split())


def index_summary(conversation_id: str, seq: int, content: str) -> None:
    """A summary segment was appended: mirror it."""
    cid = uuid.UUID(str(conversation_id))
    with SessionLocal() as db:
        owner = _owner(db, cid)
        if owner is None:
            return
        _upsert(db, cid, owner, int(seq), _title(db, cid), _readable(content))
        db.commit()


def index_title(conversation_id: str) -> None:
    """The conversation was named (or un-named): every row carries the name in use."""
    cid = uuid.UUID(str(conversation_id))
    with SessionLocal() as db:
        title = _title(db, cid)
        for row in db.scalars(select(AgentConversationRecall).where(AgentConversationRecall.conversation_id == cid)):
            row.title = title
        db.commit()


def backfill() -> int:
    """Index what was stored before the index existed (or after a failed hook).  Idempotent; returns
    the number of rows written."""
    written = 0
    with SessionLocal() as db:
        have = {(r.conversation_id, r.seq): r.text for r in db.execute(
            select(AgentConversationRecall.conversation_id, AgentConversationRecall.seq, AgentConversationRecall.text))}
        conversations = db.execute(select(AgentConversation.id, AgentConversation.owner_hash)).all()
        for cid, owner in conversations:
            title = None
            if (cid, 0) not in have:
                text = ""
                for question in db.scalars(select(AgentMessage.content).where(
                        AgentMessage.conversation_id == cid, AgentMessage.role == "user",
                        ~AgentMessage.content.startswith(TASK_POST_HEAD), ~AgentMessage.content.startswith(WORK_END_HEAD)).order_by(AgentMessage.sequence.asc())):
                    text = _join_questions(text, question)
                if text:
                    title = _title(db, cid)
                    _upsert(db, cid, owner, 0, title, text)
                    written += 1
            for seq, content in db.execute(select(AgentConversationSummary.seq, AgentConversationSummary.content)
                                           .where(AgentConversationSummary.conversation_id == cid)):
                if (cid, seq) not in have:
                    title = title or _title(db, cid)
                    _upsert(db, cid, owner, seq, title, _readable(content))
                    written += 1
        db.commit()
    return written


def _rows(db, owner: str, exclude: str | None, bot_ids=None):
    statement = (select(AgentConversationRecall, AgentConversation.updated_at, AgentConversation.bot_id, AgentBot.name)
                 .join(AgentConversation, AgentConversation.id == AgentConversationRecall.conversation_id)
                 .outerjoin(AgentBot, (AgentBot.id == AgentConversation.bot_id) & (AgentBot.owner_hash == owner))
                 .where(AgentConversationRecall.owner_hash == owner, AgentConversation.owner_hash == owner,
                        AgentConversation.archived_at.is_(None)))
    if bot_ids is not None:
        wanted = []
        for value in bot_ids:
            try:
                wanted.append(uuid.UUID(str(value)))
            except ValueError:
                pass
        statement = statement.where(AgentConversation.bot_id.in_(wanted))
    if exclude:
        try:
            statement = statement.where(AgentConversationRecall.conversation_id != uuid.UUID(str(exclude)))
        except ValueError:
            pass
    return db.execute(statement.order_by(AgentConversation.updated_at.desc(), AgentConversationRecall.seq.desc())
                      .limit(SCAN_ROWS)).all()


def _item(row: AgentConversationRecall, updated_at, bot_id=None, bot_name=None) -> dict:
    cid = str(row.conversation_id)
    return {"conversation_id": cid, "title": row.title, "date": updated_at.date().isoformat() if updated_at else None,
            "summary": row.text[:SUMMARY_SHOWN_CHARS],
            "kind": "summary" if row.seq else "questions", "link": f"#agent/{cid}",
            "bot_id": str(bot_id) if bot_id else None, "bot_name": bot_name}


def _score(row: AgentConversationRecall, wanted: list[str]) -> tuple[int, int]:
    body, title = row.text.casefold(), row.title.casefold()
    matched = [t for t in wanted if t in body or t in title]
    hits = sum(min(3, body.count(t)) + 2 * min(1, title.count(t)) for t in matched)
    return len(matched), hits


_FILLER = re.compile("|".join(map(re.escape, sorted(_STOP_WORDS, key=len, reverse=True))))


def meaning_query(query: str) -> str:
    """The question as it is embedded: without the words that only say "remember when" (上次、之前、聊过…).  With them a
    conversation that is only a greeting came out closest to 「上次聊电动车那次」 (measured on the box, 2026-12-06)."""
    cleaned = " ".join(_FILLER.sub(" ", str(query or "")).split())
    return cleaned or str(query or "").strip()


RRF_K = 60       # reciprocal-rank fusion: a conversation's place in each list counts, not the two scores' different scales
BY_WORDS, BY_MEANING = "字面", "意思"


def search(owner: str, query: str, limit: int = MAX_LIMIT, *, exclude: str | None = None, bot_ids=None, info: dict | None = None) -> list[dict]:
    """The owner's conversations that best match the query, one line each (best-matching row).  ``bot_ids``
    None: every line; otherwise only those bots' lines.

    Two ways of looking, merged: the words of the question in the row (``_score``), and the row's meaning against the question's
    (``recall_vectors``), so a conversation is found when the question uses other words for it.  Each item says which way found
    it (``matched_by``).  ``info``, when given, is filled with ``by_meaning``: "used", or why meaning could not be used and the
    search went by words alone."""
    from collections import namedtuple

    from . import recall_vectors
    wanted = terms(query)
    if not wanted:      # 「我们上次聊过什么」: nothing to look for, so the newest conversations
        if info is not None:
            info["by_meaning"] = "not_asked"
        return recent(owner, limit=limit, exclude=exclude, bot_ids=bot_ids)
    limit = max(1, min(MAX_LIMIT, int(limit)))
    Plain = namedtuple("Plain", "conversation_id seq owner_hash title text")
    lexical: dict[str, tuple] = {}
    scanned = []        # plain values: the session is closed before the embedding service is asked
    with SessionLocal() as db:
        for order, (row, updated_at, bot_id, bot_name) in enumerate(_rows(db, owner, exclude, bot_ids)):
            item = _item(row, updated_at, bot_id, bot_name)
            scanned.append((Plain(row.conversation_id, row.seq, row.owner_hash, row.title, row.text), item))
            matched, hits = _score(row, wanted)
            if not matched:
                continue
            key = (matched, hits, -order)
            cid = str(row.conversation_id)
            if cid not in lexical or key > lexical[cid][0]:
                lexical[cid] = (key, item)
    cosines, why = recall_vectors.rank(owner, meaning_query(query), [plain for plain, _item_ in scanned])
    if info is not None:
        info["by_meaning"] = "used" if why is None else f"unavailable: {why}"
    meaning: dict[str, tuple] = {}
    for order, (row, item) in enumerate(scanned):
        cosine = cosines.get((row.conversation_id, row.seq))
        if cosine is None or cosine < recall_vectors.FLOOR:
            continue
        cid = str(row.conversation_id)
        if cid not in meaning or (cosine, -order) > meaning[cid][0]:
            meaning[cid] = ((cosine, -order), item)
    fused: dict[str, list] = {}
    for label, found in ((BY_WORDS, lexical), (BY_MEANING, meaning)):
        for place, (cid, (_key, item)) in enumerate(sorted(found.items(), key=lambda kv: kv[1][0], reverse=True)):
            entry = fused.setdefault(cid, [0.0, item, []])
            entry[0] += 1.0 / (RRF_K + place + 1)
            entry[2].append(label)
            if label == BY_WORDS:
                entry[1] = item          # the row whose words matched is the line shown
    ranked = sorted(fused.values(), key=lambda entry: entry[0], reverse=True)[:limit]
    return [{**item, "matched_by": "＋".join(labels)} for _score_, item, labels in ranked]


def retrieval_note(info: dict) -> str:
    """What the reading model is told about how the search was done."""
    if info.get("by_meaning") == "literal_turns":
        return "按原文查找了指定范围内的历史对话，每条匹配都标明了对应轮次。"
    if info.get("by_meaning") == "not_asked":
        return "这次的问法里没有可以查的词，给的是最近的几段对话。"
    if info.get("by_meaning") == "used":
        return "按字面和按意思两种方式查的；每条的 matched_by 写着是哪种方式找到的。"
    return "这次只按字面查（按意思检索暂时不可用）；没找到时可以换个说法或换成当时可能用的词再查一次。"


MESSAGE_SNIPPET_CHARS = 320
MESSAGE_SCAN_ROWS = 400
MESSAGE_TERM_LIMIT = 12


def _snippet(text: str, wanted: list[str]) -> str:
    flat = " ".join(str(text or "").split())
    at = min((i for i in (flat.casefold().find(t) for t in wanted) if i >= 0), default=0)
    start = max(0, at - MESSAGE_SNIPPET_CHARS // 4)
    piece = flat[start:start + MESSAGE_SNIPPET_CHARS]
    return ("…" if start else "") + piece + ("…" if start + MESSAGE_SNIPPET_CHARS < len(flat) else "")


def search_messages(owner: str, query: str, limit: int = MAX_LIMIT, *, bot_ids=None) -> list[dict]:
    """The original messages of one bot's lines that match the query: what a rolling summary no longer
    holds in detail.  ``bot_ids`` are the bots whose conversations are searched, archived ones included
    (a bot has one live line, but clearing it archives the old one).  Each hit names its turn and the
    numbers of the sources saved with it (``saved_sources``), which ``read_history_citation(turn_id, ordinal)`` can fetch; like every
    recall result it is memory, not evidence."""
    wanted = terms(query)[:MESSAGE_TERM_LIMIT]
    if not wanted or not bot_ids:
        return []
    ids = []
    for value in bot_ids:
        try:
            ids.append(uuid.UUID(str(value)))
        except ValueError:
            pass
    if not ids:
        return []
    like = [AgentMessage.content.ilike("%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%", escape="\\")
            for t in wanted]
    from sqlalchemy import or_
    with SessionLocal() as db:
        rows = db.execute(
            select(AgentMessage, AgentConversation.updated_at)
            .join(AgentConversation, AgentConversation.id == AgentMessage.conversation_id)
            .where(AgentConversation.owner_hash == owner, AgentConversation.bot_id.in_(ids),
                   AgentMessage.role.in_(("user", "assistant")), AgentMessage.status == "complete",
                   AgentMessage.content != "", or_(*like))
            .order_by(AgentMessage.created_at.desc()).limit(MESSAGE_SCAN_ROWS)).all()
    scored = []
    for order, (message, _updated) in enumerate(rows):
        body = message.content.casefold()
        matched = [t for t in wanted if t in body]
        hits = sum(min(3, body.count(t)) for t in matched)
        scored.append(((len(matched), hits, -order), message))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    out = []
    for _key, message in scored[:max(1, min(MAX_LIMIT, int(limit)))]:
        manifest = message.tool_calls.get("citations", []) if isinstance(message.tool_calls, dict) else []
        ordinals = sorted({c["ordinal"] for c in manifest if isinstance(c, dict) and isinstance(c.get("ordinal"), int)
                           and not isinstance(c.get("ordinal"), bool)}) if message.role == "assistant" else []
        out.append({"kind": "message", "conversation_id": str(message.conversation_id), "turn_id": str(message.turn_id),
                    "sequence": message.sequence, "role": message.role,
                    "date": message.created_at.date().isoformat() if message.created_at else None,
                    "snippet": _snippet(message.content, wanted), "saved_sources": ordinals,
                    "link": f"#agent/{message.conversation_id}"})
    return out


def attach_matches(rows: list[dict], hits: list[dict]) -> list[dict]:
    """Message hits ride on the conversation row they belong to (one row per conversation, as before); a
    conversation only the messages found (an archived older line) gets a row of its own."""
    by_conversation: dict[str, list[dict]] = {}
    for hit in hits:
        by_conversation.setdefault(hit["conversation_id"], []).append(
            {key: hit[key] for key in ("turn_id", "sequence", "role", "date", "snippet", "saved_sources")})
    merged = [{**row, "matches": by_conversation.pop(row["conversation_id"])} if row["conversation_id"] in by_conversation
              else row for row in rows]
    for conversation_id, matches in by_conversation.items():
        merged.append({"kind": "messages", "conversation_id": conversation_id, "title": "", "date": matches[0]["date"],
                       "summary": "", "link": f"#agent/{conversation_id}", "bot_id": None, "bot_name": None,
                       "matches": matches})
    return merged


def recent(owner: str, limit: int = 20, *, exclude: str | None = None, bot_ids=None) -> list[dict]:
    """The owner's newest conversations, one line each: the newest summary segment, else the questions."""
    limit = max(1, min(50, int(limit)))
    seen: dict[str, dict] = {}
    with SessionLocal() as db:
        for row, updated_at, bot_id, bot_name in _rows(db, owner, exclude, bot_ids):
            cid = str(row.conversation_id)
            if cid not in seen:  # rows of a conversation come newest segment first, questions (seq 0) last
                if len(seen) >= limit:
                    break
                seen[cid] = _item(row, updated_at, bot_id, bot_name)
    return list(seen.values())


def read(owner: str, conversation_id: str, *, limit: int = 3, include_user: bool = False) -> dict | None:
    """The newest ``limit`` messages of one of the owner's conversations, oldest first (any bot's line, as
    found by ``search``).  Assistant replies only unless ``include_user``.  None: not this owner's."""
    try:
        cid = uuid.UUID(str(conversation_id))
    except ValueError:
        return None
    roles = ("user", "assistant") if include_user else ("assistant",)
    with SessionLocal() as db:
        conversation = db.get(AgentConversation, cid)
        if conversation is None or conversation.owner_hash != owner:
            return None
        rows = db.scalars(select(AgentMessage).where(AgentMessage.conversation_id == cid, AgentMessage.role.in_(roles),
                                                     AgentMessage.content != "")
                          .order_by(AgentMessage.sequence.desc()).limit(max(1, min(READ_MAX_MESSAGES, int(limit))))).all()
        title = _title(db, cid)
    messages = [{"role": m.role, "date": m.created_at.date().isoformat() if m.created_at else None,
                 "content": m.content[:READ_MESSAGE_CHARS], "truncated": len(m.content) > READ_MESSAGE_CHARS}
                for m in reversed(rows)]
    return {"conversation_id": str(cid), "title": title, "link": f"#agent/{cid}", "messages": messages}


def safe_hook(fn, *args) -> None:
    """Index hooks never fail the write they follow; ``backfill`` repairs a missed row."""
    try:
        fn(*args)
    except Exception:  # noqa: BLE001 - the index is derived data
        log.warning("recall index update failed", exc_info=True)
