"""Owner-only routes for the files of a conversation (``app.attachments``): upload one before sending it with a message, take back one not
sent yet, and download one."""
from __future__ import annotations

import asyncio
from urllib.parse import quote

from fastapi import APIRouter, File, Header, HTTPException, UploadFile
from fastapi.responses import Response

from . import attachments
from .agent_chat_store import owner_hash
from .agent_chat_stream import _owner_only

router = APIRouter(prefix="/agent-chat", tags=["attachments"])


def _refused(exc: attachments.AttachmentError) -> HTTPException:
    status = 413 if str(exc) == "too_large" else 404 if str(exc) == "not_found" else 413 if str(exc) == "image_too_large" else 415 if str(exc) == "unsupported" else 422
    return HTTPException(status, {"code": str(exc), "message": exc.message})


@router.post("/attachments", status_code=201)
async def upload_endpoint(file: UploadFile = File(...), x_chat_session: str | None = Header(default=None)):
    """One file, kept until it is sent with a message (``StreamRequest.attachments``).  Its text is taken out now."""
    owner = owner_hash(_owner_only(x_chat_session))
    content = await file.read(attachments.MAX_BYTES + 1)
    try:
        return await asyncio.to_thread(attachments.store, owner, file.filename or "", content)
    except attachments.AttachmentError as exc:
        raise _refused(exc) from None


@router.delete("/attachments/{attachment_id}")
async def withdraw_endpoint(attachment_id: str, x_chat_session: str | None = Header(default=None)):
    owner = owner_hash(_owner_only(x_chat_session))
    if not await asyncio.to_thread(attachments.withdraw, owner, attachment_id):
        raise HTTPException(404, "attachment_not_found")
    return {"withdrawn": True}


@router.get("/attachments/{attachment_id}")
async def download_endpoint(attachment_id: str, x_chat_session: str | None = Header(default=None)):
    """The file itself, to save (never shown inline: a page cannot be served from here)."""
    owner = owner_hash(_owner_only(x_chat_session))
    row = await asyncio.to_thread(attachments.get, owner, attachment_id)
    content = await asyncio.to_thread(attachments.content_of, row) if row is not None else None
    if content is None:
        raise HTTPException(404, "attachment_not_found")
    ascii_name = "".join(c if c.isascii() and c.isprintable() and c not in {'"', chr(92), ";"} else "_" for c in row.filename)
    disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(row.filename)}"
    return Response(content, media_type=row.media_type, headers={"Content-Disposition": disposition, "X-Content-Type-Options": "nosniff",
                                                                 "Cache-Control": "no-store", "Content-Security-Policy": "sandbox"})
