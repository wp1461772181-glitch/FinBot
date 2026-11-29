"""Probe whether the WeChat channel (ClawBot, iLink bot API) can carry files and pictures (docs/finbot-files-plan-2026-11-29, step 5).

The protocol is read from Tencent's MIT-licensed @tencent-weixin/openclaw-weixin 2.4.10 (src/api/types.ts, src/cdn/*, src/media/
media-download.ts, src/messaging/send.ts): a picture or file travels through WeChat's CDN, AES-128-ECB encrypted (PKCS7) with a key that
rides in the message; ``getuploadurl`` gives the place to upload one to, ``sendmessage`` then carries an image_item or file_item.

    python scripts/wechat_media_probe.py send FILE [--as image|file] [--caption TEXT]   # send FILE to the owner's WeChat
    python scripts/wechat_media_probe.py listen [--seconds 300] [--out DIR]                # what he sends meanwhile, downloaded

``send`` works beside the running bridge (only one process may poll; sending is not polling).  ``listen`` polls, so it refuses while the
bridge service runs: stop ``finbot-wechat`` first and start it again after.  It does not move the bridge's cursor: the bridge, started
again, sees the same messages (a text he sent meanwhile is then answered; a picture gets its usual reply).

Nothing secret is printed: not the bot token, not a context token, not a download URL or key.  AES is done by the ``openssl`` command
(the box has no Python AES library).
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import mimetypes
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import quote

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app import agent_wechat as wx  # noqa: E402

CDN_BASE = "https://novac2c.cdn.weixin.qq.com/c2c"
ITEM = {1: "text", 2: "image", 3: "voice", 4: "file", 5: "video"}
UPLOAD_KIND = {"image": 1, "video": 2, "file": 3}
MAX_DOWNLOAD = 30_000_000


# --- AES-128-ECB with PKCS7, as the plugin does (crypto.createCipheriv("aes-128-ecb", key, null)) -----------------------------------

def _openssl(data: bytes, key: bytes, *, decrypt: bool) -> bytes:
    command = ["openssl", "enc", "-aes-128-ecb", "-K", key.hex(), "-nosalt"] + (["-d"] if decrypt else [])
    done = subprocess.run(command, input=data, capture_output=True, check=False, timeout=60)
    if done.returncode != 0:
        raise ValueError("aes_failed")
    return done.stdout


def encrypt(data: bytes, key: bytes) -> bytes:
    return _openssl(data, key, decrypt=False)


def decrypt(data: bytes, key: bytes) -> bytes:
    return _openssl(data, key, decrypt=True)


def padded_size(n: int) -> int:
    return (n // 16 + 1) * 16


def parse_key(aes_key: str | None, hex_key: str | None = None) -> bytes:
    """The 16-byte key of an inbound item: an image's hex ``aeskey``, else ``media.aes_key`` (base64 of 16 bytes, or of a 32-char hex string)."""
    if hex_key:
        return bytes.fromhex(hex_key)
    raw = base64.b64decode(aes_key or "")
    if len(raw) == 16:
        return raw
    if len(raw) == 32:
        return bytes.fromhex(raw.decode("ascii"))
    raise ValueError("bad_key")


def magic(data: bytes) -> str:
    for head, name in ((b"\x89PNG", "png"), (b"\xff\xd8\xff", "jpeg"), (b"GIF8", "gif"), (b"%PDF", "pdf"), (b"PK\x03\x04", "zip/docx/xlsx")):
        if data.startswith(head):
            return name
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return "other"


# --- the calls --------------------------------------------------------------------------------------------------------------

def _owner(state: dict) -> tuple[str, str | None]:
    owner = state.get("owner_user_id")
    if not owner:
        raise SystemExit("no owner in the WeChat state: the bridge was never logged in")
    return owner, (state.get("context_tokens") or {}).get(owner)


async def send(http, state: dict, path: Path, kind: str, caption: str | None = None) -> dict:
    """Upload ``path`` encrypted and send it to the owner.  Returns what each step answered (codes only)."""
    owner, token = _owner(state)
    ilink = wx.Ilink(http, state)
    content = path.read_bytes()
    key, filekey = os.urandom(16), os.urandom(16).hex()
    asked = await ilink._post("getuploadurl", {"filekey": filekey, "media_type": UPLOAD_KIND[kind], "to_user_id": owner,
                                              "rawsize": len(content), "rawfilemd5": hashlib.md5(content).hexdigest(),
                                              "filesize": padded_size(len(content)), "no_need_thumb": True, "aeskey": key.hex()}, 15)
    report = {"getuploadurl": wx.send_result(asked) or "ok", "upload_fields": sorted(k for k in asked if k not in ("base_info",))}
    target = asked.get("upload_full_url") or (f"{CDN_BASE}/upload?encrypted_query_param={quote(asked['upload_param'])}&filekey={filekey}"
                                               if asked.get("upload_param") else None)
    if not target:
        report["upload"] = "no_upload_url"
        return report
    uploaded = await http.post(target, content=encrypt(content, key), headers={"Content-Type": "application/octet-stream"}, timeout=60)
    param = uploaded.headers.get("x-encrypted-param")
    report["upload"] = f"http {uploaded.status_code}" + ("" if param else ", no x-encrypted-param")
    if uploaded.status_code != 200 or not param:
        return report
    media = {"encrypt_query_param": param, "aes_key": base64.b64encode(key).decode(), "encrypt_type": 1}
    cipher_size = padded_size(len(content))
    item = ({"type": 2, "image_item": {"media": media, "mid_size": cipher_size}} if kind == "image" else
            {"type": 4, "file_item": {"media": media, "file_name": path.name, "len": str(len(content))}})
    if caption:
        report["caption"] = wx.send_result(await ilink.send_text(owner, caption, token)) or "ok"
    message = {"from_user_id": "", "to_user_id": owner, "client_id": uuid.uuid4().hex, "message_type": wx.BOT, "message_state": 2,
               "item_list": [item], **({"context_token": token} if token else {})}
    report["sendmessage"] = wx.send_result(await ilink._post("sendmessage", {"msg": message}, 15)) or "ok"
    return report


def describe(item: dict) -> dict:
    """An inbound item's shape, without anything secret (no URL, no key, no query parameter)."""
    kind = ITEM.get(item.get("type"), f"type {item.get('type')}")
    body = item.get(f"{kind}_item") if isinstance(item.get(f"{kind}_item"), dict) else {}
    media = body.get("media") if isinstance(body.get("media"), dict) else {}
    out = {"kind": kind, "fields": sorted(body), "media_fields": sorted(media), "encrypt_type": media.get("encrypt_type")}
    for name in ("file_name", "len", "mid_size", "hd_size", "video_size", "playtime", "encode_type"):
        if name in body:
            out[name] = body[name]
    if kind == "voice" and body.get("text"):
        out["voice_text_chars"] = len(str(body["text"]))
    return out


async def download(http, item: dict) -> bytes:
    kind = ITEM.get(item.get("type"))
    body = item.get(f"{kind}_item") or {}
    media = body.get("media") or {}
    url = media.get("full_url") or (f"{CDN_BASE}/download?encrypted_query_param={quote(media['encrypt_query_param'])}"
                                    if media.get("encrypt_query_param") else None)
    if not url:
        raise ValueError("no_url")
    got = await http.get(url, timeout=60)
    if got.status_code != 200:
        raise ValueError(f"http {got.status_code}")
    data = got.content[:MAX_DOWNLOAD]
    hex_key = body.get("aeskey") if kind == "image" else None
    if not hex_key and not media.get("aes_key"):
        return data          # the plugin's downloadPlainCdnBuffer: no key, plain bytes
    return decrypt(data, parse_key(media.get("aes_key"), hex_key))


async def listen(http, state: dict, seconds: int, out: Path, reply: Path | None = None) -> list[dict]:
    """Poll for ``seconds`` on a copy of the state (the bridge's cursor is not moved); the owner's non-text items are downloaded.  With
    ``reply``: once he has sent a picture and a file, ``reply`` is sent back as a file and his picture as an image, under the context token
    of his message (a send long after his last message is refused: "prepare failed"), and the listening ends."""
    owner, _ = _owner(state)
    copy = dict(state)
    got: dict[str, Path] = {}
    ilink = wx.Ilink(http, copy)
    found, deadline = [], time.monotonic() + seconds
    out.mkdir(parents=True, exist_ok=True)
    while time.monotonic() < deadline:
        response = await ilink.get_updates()
        status = wx.poll_status(response)
        if status != "ok":
            found.append({"poll": status})
            break
        if response.get("get_updates_buf"):
            copy["get_updates_buf"] = response["get_updates_buf"]
        for message in response.get("msgs") or []:
            if message.get("message_type") != wx.USER or message.get("from_user_id") != owner:
                continue
            if message.get("context_token"):
                copy["context_tokens"] = {**(copy.get("context_tokens") or {}), owner: message["context_token"]}
            for index, item in enumerate(message.get("item_list") or []):
                line = describe(item)
                if line["kind"] in ("image", "file", "video", "voice"):
                    try:
                        data = await download(http, item)
                        name = f"{int(time.time())}-{index}-{line['kind']}"
                        (out / name).write_bytes(data)
                        line.update(downloaded=len(data), looks_like=magic(data), saved=str(out / name))
                        got.setdefault(line["kind"], out / name)
                    except Exception as exc:  # noqa: BLE001 - a probe reports, it does not stop
                        line["download_failed"] = str(exc)[:80] if isinstance(exc, ValueError) else type(exc).__name__
                found.append(line)
                print(json.dumps(line, ensure_ascii=False), flush=True)
        if reply is not None and "image" in got and "file" in got:
            back = {"reply_file": await send(http, copy, reply, "file", "（FinBot 测试：收到你的图片和文件了，下面发回一个测试文件和你那张图）"),
                    "reply_image": await send(http, copy, got["image"], "image")}
            print(json.dumps(back, ensure_ascii=False), flush=True)
            found.append(back)
            break
    return found


def _bridge_running() -> bool:
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", "finbot-wechat"], check=False).returncode == 0
    except OSError:
        return False


async def main(argv: list[str]) -> int:
    import httpx
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    sending = commands.add_parser("send")
    sending.add_argument("file")
    sending.add_argument("--as", dest="kind", choices=["image", "file"], default=None)
    sending.add_argument("--caption", default=None)
    listening = commands.add_parser("listen")
    listening.add_argument("--seconds", type=int, default=300)
    listening.add_argument("--out", default=str(PROJECT_ROOT / "data" / "wechat-probe-in"))
    listening.add_argument("--reply", default=None, help="once he sent a picture and a file: send this file back, and his picture")
    args = parser.parse_args(argv)
    state = wx.load_state()
    if not state.get("bot_token"):
        print("no WeChat login saved", file=sys.stderr)
        return 2
    async with httpx.AsyncClient(trust_env=False) as http:
        if args.command == "send":
            path = Path(args.file)
            kind = args.kind or ("image" if (mimetypes.guess_type(path.name)[0] or "").startswith("image/") else "file")
            print(json.dumps(await send(http, state, path, kind, args.caption), ensure_ascii=False))
            return 0
        if _bridge_running():
            print("the bridge (finbot-wechat) is polling: stop it first, start it again after", file=sys.stderr)
            return 2
        found = await listen(http, state, args.seconds, Path(args.out), Path(args.reply) if args.reply else None)
        print(json.dumps({"items": len(found)}, ensure_ascii=False))
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
