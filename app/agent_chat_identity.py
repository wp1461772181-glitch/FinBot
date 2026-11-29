"""Personal chat login and owner-scoped conversation listing."""
import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import threading
import time
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .agent_chat_store import list_conversations, set_conversation_title, set_conversation_archived

router = APIRouter(prefix="/agent-chat", tags=["agent-chat-identity"])
_attempts: dict[str, list[float]] = {}
_attempts_lock = threading.Lock()
_WINDOW, _MAX_ATTEMPTS = 900, 8
_PRUNE_ABOVE = 2048  # distinct keys; past this, drop keys whose attempts are all outside the window

def _limiter_key(request: Request) -> str:
    """Who the login limiter counts: ``request.client.host`` as uvicorn gives it.  Behind Tailscale Funnel (which proxies to
    http://127.0.0.1:8000) uvicorn's ProxyHeadersMiddleware, on by default and trusting 127.0.0.1/::1, has already put the real source
    there (11-29 on the box: uvicorn 0.54.0, no FORWARDED_ALLOW_IPS, its access log shows public addresses for Funnel requests and
    127.0.0.1 only for the local bridges), so X-Forwarded-For is not read here.  A test pins that default.
    An IPv6 source is keyed by its /64: one end user usually holds a whole /64, so rotating addresses inside it gets no fresh attempts.
    IPv4, and anything that does not parse, is used as is."""
    host = request.client.host if request.client else "unknown"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return host

class LoginBody(BaseModel):
    code: str = Field(min_length=1, max_length=256)

def _decode(value: str) -> bytes:
    return base64.b64decode(value, validate=True)

def _allowed(ip: str) -> bool:
    now = time.monotonic()
    with _attempts_lock:
        if len(_attempts) > _PRUNE_ABOVE:
            for key in [k for k, v in _attempts.items() if not any(now - at < _WINDOW for at in v)]:
                del _attempts[key]
        times = [at for at in _attempts.get(ip, []) if now - at < _WINDOW]
        if len(times) >= _MAX_ATTEMPTS:
            _attempts[ip] = times
            return False
        times.append(now)
        _attempts[ip] = times
        return True

def _load_config():
    path = Path(os.environ.get("PERSONAL_CHAT_LOGIN_PATH", Path(__file__).resolve().parent.parent / "data" / "personal-chat-login.json"))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        salt, expected = _decode(data["salt"]), _decode(data["hash"])
        iterations = data["iterations"]
        credential = data["chat_credential"]
        if not isinstance(iterations, int) or iterations < 100_000 or len(expected) != 32 or not isinstance(credential, str) or len(credential) < 64:
            raise ValueError("invalid config")
        return salt, expected, iterations, credential
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None

def owner_credential_matches(value: str | None) -> bool:
    """Return whether a session header is the configured site-owner credential."""
    config = _load_config()
    if config is None or not isinstance(value, str) or not 64 <= len(value) <= 256:
        return False
    try:
        return hmac.compare_digest(value.encode("ascii"), config[3].encode("ascii"))
    except UnicodeEncodeError:
        return False

@router.get("/session-status")
async def session_status(x_chat_session: str | None = Header(default=None)):
    return {"owner": owner_credential_matches(x_chat_session)}

@router.post("/personal-login")
async def personal_login(body: LoginBody, request: Request):
    if not _allowed(_limiter_key(request)):
        return JSONResponse(status_code=429, content={"detail": "login_unavailable"}, headers={"Cache-Control": "no-store"})
    config = _load_config()
    if config is None:
        return JSONResponse(status_code=503, content={"detail": "login_unavailable"}, headers={"Cache-Control": "no-store"})
    salt, expected, iterations, credential = config
    # >= 100k iterations: off the event loop, or every other request waits for it.
    actual = await asyncio.to_thread(hashlib.pbkdf2_hmac, "sha256", body.code.encode("utf-8"), salt, iterations, dklen=32)
    if not hmac.compare_digest(actual, expected):
        return JSONResponse(status_code=401, content={"detail": "login_unavailable"}, headers={"Cache-Control": "no-store"})
    return JSONResponse({"credential": credential}, headers={"Cache-Control": "no-store"})

@router.get("/conversations")
async def conversations(x_chat_session: str | None = Header(default=None), limit: int = Query(default=20, ge=1, le=50), offset: int = Query(default=0, ge=0, le=10000)):
    if not x_chat_session or not 32 <= len(x_chat_session) <= 256:
        raise HTTPException(401, "chat_session_required", headers={"Cache-Control": "no-store"})
    rows = await list_conversations(x_chat_session, limit + 1, offset)
    return {"conversations": rows[:limit], "has_more": len(rows) > limit}


class RenameBody(BaseModel):
    """A name and/or the archived flag.  Archiving is a logical delete: the conversation is kept but
    stops being listed."""
    title: str | None = Field(default=None, max_length=400)
    archived: bool | None = None

@router.patch("/conversations/{conversation_id}")
async def rename_conversation(conversation_id: str, body: RenameBody, x_chat_session: str | None = Header(default=None)):
    """Give one of this owner's conversations a name (an empty name restores the default), or archive
    and restore it."""
    if not x_chat_session or not 32 <= len(x_chat_session) <= 256:
        raise HTTPException(401, "chat_session_required", headers={"Cache-Control": "no-store"})
    if body.title is None and body.archived is None:
        raise HTTPException(422, "invalid_conversation_update", headers={"Cache-Control": "no-store"})
    title: str | None = None
    if body.title is not None:
        if any(ord(char) < 32 or ord(char) == 127 for char in body.title):
            raise HTTPException(422, "invalid_conversation_title", headers={"Cache-Control": "no-store"})
        title = " ".join(body.title.split())
        if len(title) > 80:
            raise HTTPException(422, "conversation_title_too_long", headers={"Cache-Control": "no-store"})
        if not await set_conversation_title(x_chat_session, conversation_id, title or None):
            raise HTTPException(404, "conversation_not_found", headers={"Cache-Control": "no-store"})
    if body.archived is not None:
        if not await set_conversation_archived(x_chat_session, conversation_id, body.archived):
            raise HTTPException(404, "conversation_not_found", headers={"Cache-Control": "no-store"})
    return JSONResponse({"id": conversation_id, "title": title or None, "archived": body.archived},
                        headers={"Cache-Control": "no-store"})
