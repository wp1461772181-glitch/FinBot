"""Owner-only search over the owner's own chat history, and the read of one earlier turn for a quote follow-up.

What is searched: the owner's stored questions, the visible final answers (an assistant row that is complete, has text and is not a
tool-calling step) and the names of files sent or made in a turn.  Tool results, tool-calling steps and reasoning are never read or
returned.  A conversation is the owner's only when ``owner_hash`` matches; an archived one (the logical delete) is left out.
The database does the matching, ordering and paging; the text of tool rows and non-visible rows is never read, ``tool_calls`` is read only
for the assistant candidates of one batch, and the text only for the returned page."""
from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, date, datetime, time, timedelta

from fastapi import APIRouter, Header, HTTPException, Query
from sqlalchemy import Text, and_, case, cast, false, func, literal, or_, select, union_all

from . import agent_context as layers
from .agent_chat_models import AgentConversation, AgentConversationTitle, AgentMessage
from .agent_chat_store import owner_hash
from .agent_chat_stream import _owner_only
from .attachments import Attachment
from .database import SessionLocal

router = APIRouter(prefix="/agent-chat/history", tags=["agent-history"])

MAX_QUERY = 200            # characters of ``q``
MAX_TERMS = 8
MAX_TERM = 80
MAX_LIMIT = 50
MAX_OFFSET = 10_000
MIN_BATCH = 20             # candidate rows read per round trip: at least this many, at most MAX_BATCH
MAX_BATCH = 200
SNIPPET_BEFORE = 40
SNIPPET_LENGTH = 140
TITLE_LENGTH = 120
QUESTION_MAX = 4_000       # a turn's question, per message
# One char above the 40k frontend limit, so the frontend refuses answers over 40k
# instead of quoting a truncated one as whole. The server still bounds the answer.
ANSWER_MAX = 40_001
SOURCE_MAX = 10
SOURCE_TITLE_MAX = 200
SOURCE_QUOTE_MAX = 500
SOURCE_URL_MAX = 500


# --- the search ---------------------------------------------------------------------------------------------------------

def _terms(q: str) -> list[str]:
    seen: list[str] = []
    for word in q.split():
        word = word[:MAX_TERM]
        if word.lower() not in (t.lower() for t in seen):
            seen.append(word)
    return seen[:MAX_TERMS]


def _like(column, term: str):
    """Case-insensitive literal contains: ``%``, ``_`` and the escape character in the term mean themselves."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return column.ilike(f"%{escaped}%", escape="\\")


def _day_bounds(value: str | None, *, end: bool) -> datetime | None:
    """An ISO date (the whole day, UTC) or datetime as the exclusive lower/upper bound; None when not given.  ValueError when invalid."""
    if not value:
        return None
    value = value.strip()
    if len(value) <= 10:
        day = date.fromisoformat(value)
        return datetime.combine(day + timedelta(days=1 if end else 0), time.min, tzinfo=UTC)
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    moment = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    return moment + timedelta(microseconds=1) if end else moment


def _no_tool_calls():
    """The assistant row is a final answer, not a step that called tools (``tool_calls.calls`` is missing or empty)."""
    calls = cast(AgentMessage.tool_calls["calls"], Text)
    return or_(AgentMessage.tool_calls.is_(None), calls.is_(None), calls.in_(("[]", "null")))


def _owned(owner: str, bot_id):
    conditions = [AgentConversation.owner_hash == owner, AgentConversation.archived_at.is_(None),
                  or_(AgentConversation.origin.is_(None), AgentConversation.origin != "ruler")]
    if isinstance(bot_id, (list, tuple, set, frozenset)):    # a set of bots; an empty one is none
        conditions.append(AgentConversation.bot_id.in_(list(bot_id)))
    elif bot_id is not None:
        conditions.append(AgentConversation.bot_id == bot_id)
    return conditions


def _term_condition(column, terms, need):
    """Every term is in the column, or at least ``need`` of them (``need`` None: every one)."""
    likes = [_like(column, t) for t in terms]
    if need is None or need >= len(likes):
        return and_(*likes)
    return sum((case((like, 1), else_=0) for like in likes), literal(0)) >= need


def _search_statement(owner, terms, kind, bot_id, lower, upper, need=None):
    """The matching rows without their text, as (conversation, bot, turn, message, role, time, source id).  ``source_id`` is the message
    or attachment row itself and breaks ties.  An assistant hit is a candidate: whether it called tools is checked later, for the page only.
    ``kind`` "messages" is questions and answers without file names; ``bot_id`` may be a list of bots; ``need``: see ``_term_condition``."""
    parts = []
    if kind in ("all", "user", "assistant", "messages"):
        roles = []
        if kind in ("all", "user", "messages"):
            roles.append(AgentMessage.role == "user")
        if kind in ("all", "assistant", "messages"):
            roles.append(and_(AgentMessage.role == "assistant", AgentMessage.status == "complete"))
        # CASE evaluates in order: the content of a tool row, a failed answer or another owner's row is never read by ILIKE.
        matches = case((and_(*_owned(owner, bot_id), or_(*roles)), _term_condition(AgentMessage.content, terms, need)), else_=false())
        conditions = [*_owned(owner, bot_id), matches]
        if lower is not None:
            conditions.append(AgentMessage.created_at >= lower)
        if upper is not None:
            conditions.append(AgentMessage.created_at < upper)
        parts.append(select(AgentMessage.conversation_id.label("conversation_id"), AgentConversation.bot_id.label("bot_id"),
                            AgentMessage.turn_id.label("turn_id"), AgentMessage.id.label("message_id"), AgentMessage.role.label("role"),
                            AgentMessage.created_at.label("created_at"), AgentMessage.id.label("source_id"))
                     .join(AgentConversation, AgentConversation.id == AgentMessage.conversation_id).where(*conditions))
    if kind in ("all", "file"):
        asker = (select(AgentMessage.id).where(AgentMessage.conversation_id == Attachment.conversation_id, AgentMessage.turn_id == Attachment.turn_id,
                                                AgentMessage.role == "user").order_by(AgentMessage.sequence).limit(1).scalar_subquery())
        conditions = [*_owned(owner, bot_id), Attachment.owner_hash == owner, Attachment.turn_id.is_not(None),
                      *[_like(Attachment.filename, t) for t in terms]]
        if lower is not None:
            conditions.append(Attachment.created_at >= lower)
        if upper is not None:
            conditions.append(Attachment.created_at < upper)
        parts.append(select(Attachment.conversation_id.label("conversation_id"), AgentConversation.bot_id.label("bot_id"),
                            Attachment.turn_id.label("turn_id"), func.coalesce(asker, Attachment.id).label("message_id"),
                            literal("file").label("role"), Attachment.created_at.label("created_at"), Attachment.id.label("source_id"))
                     .join(AgentConversation, AgentConversation.id == Attachment.conversation_id).where(*conditions))
    return parts[0] if len(parts) == 1 else union_all(*parts)


def _snippet(body: str, terms: list[str]) -> str:
    """A short single-line excerpt around the earliest matching term."""
    flat = " ".join((body or "").split())
    lowered = flat.lower()
    hits = [i for i in (lowered.find(t.lower()) for t in terms) if i >= 0]
    start = max(0, min(hits) - SNIPPET_BEFORE) if hits else 0
    piece = flat[start:start + SNIPPET_LENGTH]
    return ("…" if start else "") + piece + ("…" if start + SNIPPET_LENGTH < len(flat) else "")


def _titles(db, conversation_ids) -> dict:
    first_question = (select(AgentMessage.content).where(AgentMessage.conversation_id == AgentConversation.id, AgentMessage.role == "user")
                      .order_by(AgentMessage.sequence).limit(1).scalar_subquery())
    rows = db.execute(select(AgentConversation.id, AgentConversationTitle.title, func.substr(first_question, 1, TITLE_LENGTH))
                      .outerjoin(AgentConversationTitle, AgentConversationTitle.conversation_id == AgentConversation.id)
                      .where(AgentConversation.id.in_(list(conversation_ids)))).all()
    return {cid: (custom or question or "新建对话")[:TITLE_LENGTH] for cid, custom, question in rows}


def _hidden(db, batch) -> set:
    """Source ids of the batch's assistant rows that are tool-calling steps.  Only these rows' ``tool_calls`` are read."""
    ids = [r.source_id for r in batch if r.role == "assistant"]
    if not ids:
        return set()
    visible = set(db.scalars(select(AgentMessage.id).where(AgentMessage.id.in_(ids), _no_tool_calls())))
    return set(ids) - visible


def _bodies(db, page) -> dict:
    """The text of the page's rows only: message content, or the file name for a file hit."""
    messages = [r.source_id for r in page if r.role != "file"]
    files = [r.source_id for r in page if r.role == "file"]
    found = {}
    if messages:
        found.update(db.execute(select(AgentMessage.id, AgentMessage.content).where(AgentMessage.id.in_(messages))).all())
    if files:
        found.update(db.execute(select(Attachment.id, Attachment.filename).where(Attachment.id.in_(files))).all())
    return found


def search(owner: str, *, terms: list[str], kind: str, bot_id, lower, upper, offset: int, limit: int) -> dict:
    """Newest first.  Candidates are read in ordered batches; hidden tool-calling answers are dropped from each batch, and ``offset``
    counts only the rows that remain, so a page never comes up short because hidden rows sat at its boundary."""
    combined = _search_statement(owner, terms, kind, bot_id, lower, upper).subquery("hits")
    ordered = select(combined).order_by(combined.c.created_at.desc(), combined.c.message_id.desc(), combined.c.source_id.desc())
    page, skip, read = [], offset, 0
    with SessionLocal() as db:
        while len(page) <= limit:
            size = min(max(skip + limit + 1 - len(page), MIN_BATCH), MAX_BATCH)
            batch = db.execute(ordered.offset(read).limit(size)).all()
            read += len(batch)
            hidden = _hidden(db, batch)
            for row in batch:
                if row.source_id in hidden:
                    continue
                if skip:
                    skip -= 1
                else:
                    page.append(row)
            if len(batch) < size:
                break
        has_more = len(page) > limit
        page = page[:limit]
        titles = _titles(db, {r.conversation_id for r in page}) if page else {}
        bodies = _bodies(db, page) if page else {}
    items = [{"conversation_id": str(r.conversation_id), "bot_id": str(r.bot_id) if r.bot_id else None, "turn_id": str(r.turn_id),
              "message_id": str(r.message_id), "role": r.role, "created_at": r.created_at.isoformat(),
              "title": titles.get(r.conversation_id, "新建对话"), "snippet": _snippet(bodies.get(r.source_id, ""), terms),
              # A file hit shares its turn's first user message id, so the file id is what tells two files of one turn apart.
              **({"file_id": str(r.source_id)} if r.role == "file" else {})} for r in page]
    return {"items": items, "has_more": has_more}


@router.get("/search")
async def search_history_endpoint(q: str = Query(min_length=1, max_length=MAX_QUERY), kind: str = Query("all", max_length=12),
                                  bot_id: str | None = Query(None, max_length=40), after: str | None = Query(None, max_length=40),
                                  before: str | None = Query(None, max_length=40), offset: int = Query(0, ge=0, le=MAX_OFFSET),
                                  limit: int = Query(20, ge=1, le=MAX_LIMIT), x_chat_session: str | None = Header(default=None)):
    credential = _owner_only(x_chat_session)
    terms = _terms(q)
    if not terms or kind not in ("all", "user", "assistant", "file"):
        raise HTTPException(422, "invalid_query")
    try:
        bot = uuid.UUID(bot_id) if bot_id else None
        lower, upper = _day_bounds(after, end=False), _day_bounds(before, end=True)
    except (ValueError, OverflowError):
        raise HTTPException(422, "invalid_filter")
    result = await asyncio.to_thread(search, owner_hash(credential), terms=terms, kind=kind, bot_id=bot, lower=lower, upper=upper,
                                     offset=offset, limit=limit)
    return result


# --- one earlier turn, for a quote follow-up ----------------------------------------------------------------------------

def _safe_url(value) -> str | None:
    if isinstance(value, str) and value.lower().startswith(("http://", "https://")) and len(value) <= SOURCE_URL_MAX and not any(c.isspace() for c in value):
        return value
    return None


def _sources(tool_calls) -> list[dict]:
    """The citations of a stored answer as the page may show them: title, a short quote and an http(s) link.  Nothing else is passed on."""
    manifest = tool_calls.get("citations") if isinstance(tool_calls, dict) else None
    out = []
    for item in manifest if isinstance(manifest, list) else []:
        if not isinstance(item, dict) or item.get("unavailable") or not isinstance(item.get("title"), str) or not item["title"].strip():
            continue
        quote = item.get("quote")
        source = {"title": item["title"].strip()[:SOURCE_TITLE_MAX], "quote": quote.strip()[:SOURCE_QUOTE_MAX] if isinstance(quote, str) else ""}
        url = _safe_url(item.get("source_url") or item.get("url"))
        if url:
            source["url"] = url
        out.append(source)
        if len(out) >= SOURCE_MAX:
            break
    return out


def read_turn(owner: str, conversation_id: str, turn_id: str) -> dict | None:
    """The question, the visible final answer, its time and its sources of one turn; None unless the conversation is this owner's, live,
    and has an answered turn with this id."""
    try:
        cid, tid = uuid.UUID(conversation_id), uuid.UUID(turn_id)
    except ValueError:
        return None
    with SessionLocal() as db:
        owned = db.scalar(select(AgentConversation.id).where(AgentConversation.id == cid, AgentConversation.owner_hash == owner,
                                                             AgentConversation.archived_at.is_(None)))
        if owned is None:
            return None
        rows = db.scalars(select(AgentMessage).where(AgentMessage.conversation_id == cid, AgentMessage.turn_id == tid,
                                                     AgentMessage.role.in_(("user", "assistant"))).order_by(AgentMessage.sequence)).all()
    final = next((m for m in reversed(rows) if m.role == "assistant" and m.status == "complete" and (m.content or "").strip()
                  and not (isinstance(m.tool_calls, dict) and m.tool_calls.get("calls"))), None)
    users = [m for m in rows if m.role == "user"]
    if final is None or not users:
        return None
    named = layers.reply_to_of({"tool_calls": final.tool_calls})
    users = [m for m in users if str(m.id) in named] or users   # the answer names the messages it answered
    return {"question": "\n\n".join(m.content[:QUESTION_MAX] for m in users), "answer": final.content[:ANSWER_MAX],
            "created_at": final.created_at.isoformat(), "sources": _sources(final.tool_calls)}


@router.get("/turns/{turn_id}")
async def read_turn_endpoint(turn_id: str, conversation_id: str = Query(max_length=40), x_chat_session: str | None = Header(default=None)):
    credential = _owner_only(x_chat_session)
    turn = await asyncio.to_thread(read_turn, owner_hash(credential), conversation_id, turn_id)
    if turn is None:
        raise HTTPException(404, "turn_not_found")
    return turn
