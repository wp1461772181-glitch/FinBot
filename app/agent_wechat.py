"""WeChat channel (ClawBot, the iLink bot API) for the personal agent: protocol client, state file, text helpers.

The protocol is read from Tencent's MIT-licensed @tencent-weixin/openclaw-weixin 2.4.10 and was checked against the
real service on the box (2026-11-22): one long-polled ``getupdates``, one ``sendmessage`` per text, and a
``context_token`` that arrives with every inbound message and is echoed back in the reply.  Whether a message sent
long after the user's last one still arrives is not settled; nothing here relies on it.

The state file (bot token, polling cursor, the owner's WeChat id, context tokens) is a credential: it is written
0600 under data/ and never printed or logged.  Only messages from the one WeChat id that scanned the login are
answered; anyone else is ignored.
"""
from __future__ import annotations

import base64
import json
import os
import random
import re
import time
import uuid
from pathlib import Path
from urllib.parse import quote

ILINK_BASE = "https://ilinkai.weixin.qq.com"
CHANNEL_VERSION = "2.4.10"
CLIENT_VERSION = "132106"  # 0x00MMNNPP of the plugin version above, as the official plugin computes it
BASE_INFO = {"channel_version": CHANNEL_VERSION, "bot_agent": "FinBot/1.0"}
STALE_ERRCODE = -14  # the session is no longer valid: the official plugin pauses an hour, then asks for a new scan
USER, BOT = 1, 2  # message_type
TEXT_ITEM = 1
MESSAGE_CHARS = 1800  # one WeChat text; the service documents no limit, so stay well under what a phone shows at once

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def state_path() -> Path:
    return Path(os.environ.get("WECHAT_STATE_PATH") or _PROJECT_ROOT / "data" / "wechat-bridge.json")


def load_state(path: Path | None = None) -> dict:
    try:
        state = json.loads((path or state_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def save_state(state: dict, path: Path | None = None) -> None:
    """Atomic, owner-only: the file holds the bot token."""
    path = path or state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False)
    os.replace(tmp, path)


def new_state(*, bot_token: str, baseurl: str, bot_id: str, owner_user_id: str, cursor: str = "", context_tokens=None) -> dict:
    return {"bot_token": bot_token, "baseurl": baseurl or ILINK_BASE, "ilink_bot_id": bot_id,
            "owner_user_id": owner_user_id, "get_updates_buf": cursor, "context_tokens": dict(context_tokens or {})}


def ilink_headers(token: str | None = None, *, post: bool = True) -> dict:
    headers = {"iLink-App-Id": "bot", "iLink-App-ClientVersion": CLIENT_VERSION}
    if post:
        headers.update({"Content-Type": "application/json", "AuthorizationType": "ilink_bot_token",
                        "X-WECHAT-UIN": base64.b64encode(str(random.getrandbits(32)).encode()).decode()})
        if token:
            headers["Authorization"] = f"Bearer {token}"
    return headers


def poll_status(response: dict) -> str:
    """'stale' (the login no longer works), 'rejected' (the service refused this poll) or 'ok'."""
    codes = (response.get("errcode"), response.get("ret"))
    if STALE_ERRCODE in codes:
        return "stale"
    return "rejected" if any(code not in (None, 0) for code in codes) else "ok"


def send_result(response: dict) -> str | None:
    """None when the service accepted the message, else the short reason it gave."""
    if poll_status(response) == "ok":
        return None
    return str(response.get("errmsg") or response.get("errcode") or response.get("ret") or "rejected")[:120]


def inbound_text(message: dict) -> str:
    items = message.get("item_list") or []
    return "\n".join(str((item.get("text_item") or {}).get("text") or "") for item in items
                     if isinstance(item, dict) and item.get("type") == TEXT_ITEM).strip()


def from_owner(message: dict, state: dict) -> bool:
    owner = state.get("owner_user_id")
    return bool(owner) and message.get("message_type") == USER and message.get("from_user_id") == owner


_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+", re.M)
_BOLD = re.compile(r"(\*\*|__)(.+?)\1", re.S)


def plain_text(text: str) -> str:
    """WeChat shows text as typed: drop the markdown marks that would show as stray symbols."""
    text = _HEADING.sub("", text)
    text = _BOLD.sub(r"\2", text)
    return text.replace("`", "").strip()


def split_text(text: str, limit: int = MESSAGE_CHARS) -> list[str]:
    from .agent_telegram import split_for_telegram
    return split_for_telegram(text, limit)


# --- pictures and files (docs/finbot-files-plan-2026-11-29, step 5; probed 11-29 with scripts/wechat_media_probe.py) -------------------
# A picture or a file travels through WeChat's CDN, AES-128-ECB encrypted with PKCS7 padding (the protocol's choice, not ours); the key rides
# in the message.  Read from the plugin's src/cdn/*, src/media/media-download.ts and src/messaging/send.ts.  The box has no Python AES
# library, so the ``openssl`` command does it (in a thread: it is a subprocess).

CDN_BASE = "https://novac2c.cdn.weixin.qq.com/c2c"
IMAGE_ITEM, VOICE_ITEM, FILE_ITEM, VIDEO_ITEM = 2, 3, 4, 5
UPLOAD_KIND = {"image": 1, "video": 2, "file": 3}
MEDIA_MAX_BYTES = 10_000_000          # what the API keeps of one file (``attachments.MAX_BYTES``): a larger one is not fetched


class MediaError(ValueError):
    pass


def _aes(data: bytes, key: bytes, *, decrypt: bool) -> bytes:
    import subprocess
    command = ["openssl", "enc", "-aes-128-ecb", "-K", key.hex(), "-nosalt"] + (["-d"] if decrypt else [])
    try:
        done = subprocess.run(command, input=data, capture_output=True, check=False, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise MediaError("aes_unavailable") from exc
    if done.returncode != 0:
        raise MediaError("aes_failed")
    return done.stdout


def encrypt(data: bytes, key: bytes) -> bytes:
    return _aes(data, key, decrypt=False)


def decrypt(data: bytes, key: bytes) -> bytes:
    return _aes(data, key, decrypt=True)


def outbound_key(key: bytes) -> str:
    """``media.aes_key`` of a picture or file we send: base64 of the key's 32-character hex text, as the plugin writes it
    (``Buffer.from(uploaded.aeskey).toString("base64")`` where ``aeskey`` is the hex string; its doc comment says otherwise).  Base64 of the
    16 raw bytes decrypts to garbage on his phone and computer: the file shows 下载失败 (11-29, the first live file)."""
    return base64.b64encode(key.hex().encode("ascii")).decode("ascii")


def padded_size(n: int) -> int:
    return (n // 16 + 1) * 16


def _key(aes_key: str | None, hex_key: str | None = None) -> bytes:
    """An inbound item's 16-byte key: a picture's hex ``aeskey``, else ``media.aes_key`` (base64 of 16 bytes, or of a 32-char hex string)."""
    try:
        if hex_key:
            key = bytes.fromhex(hex_key)
        else:
            raw = base64.b64decode(aes_key or "")
            key = raw if len(raw) == 16 else bytes.fromhex(raw.decode("ascii")) if len(raw) == 32 else b""
    except (ValueError, UnicodeDecodeError) as exc:
        raise MediaError("bad_key") from exc
    if len(key) != 16:
        raise MediaError("bad_key")
    return key


def inbound_media(message: dict) -> list[dict]:
    """The pictures and files of a message, each ``{"kind", "name", "size", "item"}`` (``item`` is the raw item, for ``download``)."""
    out = []
    for item in message.get("item_list") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == IMAGE_ITEM and isinstance(item.get("image_item"), dict):
            body = item["image_item"]
            size = body.get("hd_size") or body.get("mid_size")
            out.append({"kind": "image", "name": "", "size": int(size) if str(size or "").isdigit() else None, "item": item})
        elif item.get("type") == FILE_ITEM and isinstance(item.get("file_item"), dict):
            body = item["file_item"]
            size = body.get("len")
            out.append({"kind": "file", "name": str(body.get("file_name") or "文件"), "size": int(size) if str(size or "").isdigit() else None,
                        "item": item})
    return out


def other_media(message: dict) -> bool:
    """Whether the message carries something this bridge does not take (a voice message, a video)."""
    return any(isinstance(item, dict) and item.get("type") in (VOICE_ITEM, VIDEO_ITEM) for item in message.get("item_list") or [])


async def download(http, item: dict, limit: int = MEDIA_MAX_BYTES) -> bytes:
    """The decrypted bytes of an inbound picture or file.  Raises MediaError (a short code; never a URL or a key)."""
    import asyncio
    kind = "image" if item.get("type") == IMAGE_ITEM else "file"
    body = item.get(f"{kind}_item") or {}
    media = body.get("media") if isinstance(body.get("media"), dict) else {}
    url = media.get("full_url") or (f"{CDN_BASE}/download?encrypted_query_param={quote(str(media['encrypt_query_param']), safe='')}"
                                    if media.get("encrypt_query_param") else None)
    if not url:
        raise MediaError("no_url")
    cap = padded_size(limit)
    try:
        async with http.stream("GET", url, timeout=60) as response:
            if response.status_code != 200:
                raise MediaError(f"download_http_{response.status_code}")
            chunks, length = [], 0
            async for chunk in response.aiter_bytes():          # counted as it comes: a huge answer is never held whole
                length += len(chunk)
                if length > cap:
                    raise MediaError("too_large")
                chunks.append(chunk)
            data = b"".join(chunks)
    except MediaError:
        raise
    except Exception as exc:  # noqa: BLE001 - the URL is never part of what is reported
        raise MediaError("download_failed") from exc
    hex_key = body.get("aeskey") if kind == "image" else None
    if hex_key or media.get("aes_key"):
        data = await asyncio.to_thread(decrypt, data, _key(media.get("aes_key"), hex_key))
    # else no key: the bytes are plain (the plugin's downloadPlainCdnBuffer)
    if len(data) > limit:
        raise MediaError("too_large")
    return data


def picture_name(data: bytes) -> str:
    """A name for a picture he sent (WeChat gives none), its extension from its first bytes."""
    ext = "png" if data.startswith(b"\x89PNG") else "gif" if data[:4] == b"GIF8" else "webp" if data[8:12] == b"WEBP" else "jpg"
    return f"微信图片-{time.strftime('%m%d-%H%M%S')}.{ext}"


class Ilink:
    """The three calls the bridge needs, over an httpx-style async client."""

    def __init__(self, http, state: dict):
        self.http, self.state = http, state

    async def _post(self, path: str, body: dict, timeout: float) -> dict:
        url = f"{str(self.state.get('baseurl') or ILINK_BASE).rstrip('/')}/ilink/bot/{path}"
        response = await self.http.post(url, json={**body, "base_info": BASE_INFO},
                                        headers=ilink_headers(self.state.get("bot_token")), timeout=timeout)
        response.raise_for_status()
        return response.json() if response.content.strip() else {}

    async def get_updates(self) -> dict:
        return await self._post("getupdates", {"get_updates_buf": self.state.get("get_updates_buf", "")}, 45)

    async def send_media(self, to_user: str, content: bytes, name: str, kind: str, context_token: str | None = None) -> dict:
        """Upload ``content`` encrypted to the CDN and send it as a picture or a file.  Returns the ``sendmessage`` answer; raises MediaError
        when the upload itself fails."""
        import asyncio
        import hashlib
        key, filekey = os.urandom(16), os.urandom(16).hex()
        asked = await self._post("getuploadurl", {"filekey": filekey, "media_type": UPLOAD_KIND[kind], "to_user_id": to_user,
                                                  "rawsize": len(content), "rawfilemd5": hashlib.md5(content).hexdigest(),
                                                  "filesize": padded_size(len(content)), "no_need_thumb": True, "aeskey": key.hex()}, 15)
        if send_result(asked):
            raise MediaError("upload_url_refused")
        target = asked.get("upload_full_url") or (
            f"{CDN_BASE}/upload?encrypted_query_param={quote(str(asked['upload_param']), safe='')}&filekey={filekey}" if asked.get("upload_param") else None)
        if not target:
            raise MediaError("no_upload_url")
        sealed = await asyncio.to_thread(encrypt, content, key)
        uploaded = await self.http.post(target, content=sealed, headers={"Content-Type": "application/octet-stream"}, timeout=120)
        param = uploaded.headers.get("x-encrypted-param")
        if uploaded.status_code != 200 or not param:
            raise MediaError(f"upload_http_{uploaded.status_code}")
        media = {"encrypt_query_param": param, "aes_key": outbound_key(key), "encrypt_type": 1}
        item = ({"type": IMAGE_ITEM, "image_item": {"media": media, "mid_size": len(sealed)}} if kind == "image" else
                {"type": FILE_ITEM, "file_item": {"media": media, "file_name": name, "len": str(len(content))}})
        message = {"from_user_id": "", "to_user_id": to_user, "client_id": uuid.uuid4().hex, "message_type": BOT,
                   "message_state": 2, "item_list": [item]}
        if context_token:
            message["context_token"] = context_token
        return await self._post("sendmessage", {"msg": message}, 15)

    async def send_text(self, to_user: str, text: str, context_token: str | None = None) -> dict:
        message = {"from_user_id": "", "to_user_id": to_user, "client_id": uuid.uuid4().hex, "message_type": BOT,
                   "message_state": 2, "item_list": [{"type": TEXT_ITEM, "text_item": {"text": text}}]}
        if context_token:
            message["context_token"] = context_token
        return await self._post("sendmessage", {"msg": message}, 15)


async def login(http, on_qr, *, timeout: float = 480, sleep=None) -> dict | None:
    """Ask for a QR code, hand its link to ``on_qr``, wait for the scan.  Returns the new state, or None when the
    code expired three times or was never scanned.  The scanning WeChat id becomes the owner."""
    import asyncio
    sleep = sleep or asyncio.sleep

    async def new_code():
        response = await http.post(f"{ILINK_BASE}/ilink/bot/get_bot_qrcode", params={"bot_type": 3},
                                   json={"local_token_list": []}, headers=ilink_headers(), timeout=15)
        response.raise_for_status()
        data = response.json()
        on_qr(str(data.get("qrcode_img_content") or ""))
        return str(data.get("qrcode") or "")

    code, host, refreshes, deadline = await new_code(), ILINK_BASE, 0, time.time() + timeout
    while time.time() < deadline:
        try:
            response = await http.get(f"{host}/ilink/bot/get_qrcode_status", params={"qrcode": code},
                                      headers=ilink_headers(post=False), timeout=40)
            data = response.json()
        except Exception:  # noqa: BLE001 - a dropped poll is retried until the deadline
            await sleep(2)
            continue
        status = data.get("status")
        if status == "confirmed" and data.get("bot_token"):
            return new_state(bot_token=data["bot_token"], baseurl=data.get("baseurl") or host,
                             bot_id=str(data.get("ilink_bot_id") or ""), owner_user_id=str(data.get("ilink_user_id") or ""))
        if status == "scaned_but_redirect" and data.get("redirect_host"):
            host = "https://" + str(data["redirect_host"])
        elif status in ("expired", "verify_code_blocked"):
            refreshes += 1
            if refreshes > 3:
                return None
            code, host = await new_code(), ILINK_BASE
        elif status == "binded_redirect":
            return None
        await sleep(1)
    return None
