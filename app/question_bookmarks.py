"""Question bookmarks that follow the owner across devices.

``GET /agent-chat/bookmarks`` lists the bookmarked questions, newest bookmark first.  A bookmark is only a reference to a turn
(``QuestionBookmark``: owner, conversation, turn): the question is read from the live turn on every request, so a turn whose conversation is
archived, a test-harness (``ruler``) one, not the owner's, or gone shows nothing.  Nothing is written on GET.  ``PUT`` and ``DELETE`` on
``/agent-chat/bookmarks/{conversation_id}/{turn_id}`` ensure the bookmark is there or gone (both idempotent) and never touch the chat itself.

The question is the first message of the turn that is the owner's own words (``owner_message_clause``); tool rows and attachments are never read.
"""
from __future__ import annotations

import asyncio
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from sqlalchemy import Text, cast, delete, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import aliased

from .agent_chat_models import AgentConversation, AgentConversationTitle, AgentMessage, QuestionBookmark
from .agent_recall import owner_message_clause
from .chat_history_search import _like
from .database import SessionLocal

MAX_LIMIT = 100
MAX_OFFSET = 10_000
MAX_QUERY_CHARS = 100
QUESTION_CHARS = 500


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/agent-chat/bookmarks", tags=["bookmarks"], dependencies=[Depends(_no_store)])


def _owner(x_chat_session: str | None = Header(default=None)) -> str:
    from .agent_chat_identity import owner_credential_matches
    from .agent_chat_store import owner_hash
    if not x_chat_session or not owner_credential_matches(x_chat_session):
        raise HTTPException(403, "owner_only")
    return owner_hash(x_chat_session)


def _visible_conversation(owner: str):
    """The conditions under which a conversation may show its questions."""
    return (AgentConversation.owner_hash == owner, AgentConversation.archived_at.is_(None),
            or_(AgentConversation.origin.is_(None), AgentConversation.origin != "ruler"))


def _cut(value: str, limit: int) -> str:
    text = (value or "").strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _listing(db, owner: str, limit: int, offset: int, q: str | None, conversation_id: uuid.UUID | None) -> dict:
    """One query: the bookmark, its live conversation, the turn's first owner message and the custom title.  ``limit + 1`` rows tell ``has_more``."""
    first = aliased(AgentMessage)
    answer = aliased(AgentMessage)
    first_sequence = (select(func.min(AgentMessage.sequence))
                      .where(AgentMessage.conversation_id == first.conversation_id, AgentMessage.turn_id == first.turn_id, owner_message_clause())
                      .scalar_subquery())
    statement = (select(QuestionBookmark.id, QuestionBookmark.created_at, first.conversation_id, first.turn_id, first.created_at.label("asked_at"),
                        func.left(first.content, QUESTION_CHARS + 1).label("question"), AgentConversation.bot_id)
                 .select_from(QuestionBookmark)
                 .join(AgentConversation, AgentConversation.id == QuestionBookmark.conversation_id)
                 .join(first, (first.conversation_id == QuestionBookmark.conversation_id) & (first.turn_id == QuestionBookmark.turn_id)
                       & (first.sequence == first_sequence))
                 .outerjoin(AgentConversationTitle, AgentConversationTitle.conversation_id == AgentConversation.id)
                 .where(QuestionBookmark.owner_hash == owner, *_visible_conversation(owner)))
    if conversation_id is not None:
        statement = statement.where(QuestionBookmark.conversation_id == conversation_id)
    if q:
        calls = cast(answer.tool_calls["calls"], Text)
        statement = statement.where(or_(
            _like(first.content, q), _like(AgentConversationTitle.title, q),
            exists().where(answer.conversation_id == first.conversation_id, answer.turn_id == first.turn_id, answer.role == "assistant",
                           answer.status == "complete", or_(answer.tool_calls.is_(None), calls.is_(None), calls.in_(("[]", "null"))),
                           _like(answer.content, q))))
    rows = db.execute(statement.order_by(QuestionBookmark.created_at.desc(), QuestionBookmark.id.desc()).limit(limit + 1).offset(offset)).all()
    return {"items": [{"conversation_id": str(r.conversation_id), "turn_id": str(r.turn_id), "bot_id": str(r.bot_id) if r.bot_id else None,
                       "question": _cut(r.question, QUESTION_CHARS), "created_at": r.asked_at.isoformat(), "saved_at": r.created_at.isoformat()}
                      for r in rows[:limit]],
            "has_more": len(rows) > limit}


def _save(owner: str, conversation_id: uuid.UUID, turn_id: uuid.UUID) -> dict:
    with SessionLocal() as db:
        asked = db.scalar(select(AgentMessage.id).join(AgentConversation, AgentConversation.id == AgentMessage.conversation_id)
                          .where(AgentMessage.conversation_id == conversation_id, AgentMessage.turn_id == turn_id, owner_message_clause(),
                                 *_visible_conversation(owner)).limit(1))
        if asked is None:
            raise HTTPException(404, "turn_not_found")
        db.execute(pg_insert(QuestionBookmark).values(owner_hash=owner, conversation_id=conversation_id, turn_id=turn_id).on_conflict_do_nothing())
        db.commit()
    return {"saved": True}


def _remove(owner: str, conversation_id: uuid.UUID, turn_id: uuid.UUID) -> dict:
    with SessionLocal() as db:
        db.execute(delete(QuestionBookmark).where(QuestionBookmark.owner_hash == owner, QuestionBookmark.conversation_id == conversation_id,
                                                  QuestionBookmark.turn_id == turn_id))
        db.commit()
    return {"saved": False}


def _list(owner: str, limit: int, offset: int, q: str | None, conversation_id: uuid.UUID | None) -> dict:
    with SessionLocal() as db:
        return _listing(db, owner, limit, offset, q, conversation_id)


@router.get("")
async def list_bookmarks(limit: int = Query(50, ge=1, le=MAX_LIMIT), offset: int = Query(0, ge=0, le=MAX_OFFSET),
                         q: str | None = Query(None, max_length=MAX_QUERY_CHARS), conversation_id: uuid.UUID | None = None,
                         owner: str = Depends(_owner)):
    return await asyncio.to_thread(_list, owner, limit, offset, (q or "").strip() or None, conversation_id)


@router.put("/{conversation_id}/{turn_id}")
async def save_bookmark(conversation_id: uuid.UUID, turn_id: uuid.UUID, owner: str = Depends(_owner)):
    return await asyncio.to_thread(_save, owner, conversation_id, turn_id)


@router.delete("/{conversation_id}/{turn_id}")
async def remove_bookmark(conversation_id: uuid.UUID, turn_id: uuid.UUID, owner: str = Depends(_owner)):
    return await asyncio.to_thread(_remove, owner, conversation_id, turn_id)
