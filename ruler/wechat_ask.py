"""``python -m ruler.run ask --via wechat``: one message through the WeChat bridge's own code (``scripts/run_wechat_bridge.Bridge``), with
WeChat replaced by a stand-in on this machine.  Nothing reaches WeChat: the files given with ``--attach`` are encrypted as WeChat's CDN keeps
them and served from a stand-in CDN, so the bridge downloads and decrypts them as it would his; what it would send (its messages, the files
the bot made) is printed and saved to ``--out``.  The API is the real one at ``--base``.
"""
from __future__ import annotations

import asyncio
import mimetypes
import os
from pathlib import Path

CDN = "https://stand-in.cdn.invalid/"


class _Got:
    def __init__(self, content: bytes):
        self.status_code, self.content, self.headers = 200, content, {}

    async def aiter_bytes(self):
        yield self.content

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class StandInHttp:
    """An httpx client whose stand-in CDN downloads are answered here; every other call goes to the real client."""

    def __init__(self, real, served: dict[str, bytes]):
        self.real, self.served = real, served

    async def get(self, url, **kwargs):
        if url in self.served:
            return _Got(self.served[url])
        return await self.real.get(url, **kwargs)

    def stream(self, method, url, **kwargs):
        if url in self.served:
            return _Got(self.served[url])
        return self.real.stream(method, url, **kwargs)

    async def post(self, url, **kwargs):
        return await self.real.post(url, **kwargs)


class StandInIlink:
    """What the bridge sends to WeChat, kept instead of sent."""

    def __init__(self, out: Path):
        self.out, self.sent = out, []

    async def send_text(self, to_user, text, context_token=None):
        self.sent.append(("message", text))
        return {"ret": 0}

    async def send_media(self, to_user, content, name, kind, context_token=None):
        self.out.mkdir(parents=True, exist_ok=True)
        target = self.out / Path(name).name
        target.write_bytes(content)
        self.sent.append(("file", f"{name}（{len(content)} 字节，存到 {target}）"))
        return {"ret": 0}


def ask(base: str, credential: str, bot_id: str, text: str, attach: list[str], out: Path) -> list[tuple[str, str]]:
    import httpx

    from app import agent_wechat as wx
    from scripts import run_wechat_bridge as bridge
    bridge.LOCAL_API = base.rstrip("/")
    served, items = {}, ([{"type": wx.TEXT_ITEM, "text_item": {"text": text}}] if text else [])
    for index, name in enumerate(attach):
        path = Path(name)
        content, key = path.read_bytes(), os.urandom(16)
        url = f"{CDN}{index}"
        served[url] = wx.encrypt(content, key)
        if (mimetypes.guess_type(path.name)[0] or "").startswith("image/"):
            items.append({"type": wx.IMAGE_ITEM, "image_item": {"aeskey": key.hex(), "mid_size": len(content), "media": {"full_url": url}}})
        else:
            items.append({"type": wx.FILE_ITEM, "file_item": {"file_name": path.name, "len": str(len(content)),
                                                              "media": {"full_url": url, "aes_key": __import__("base64").b64encode(key).decode()}}})
    state = wx.new_state(bot_token="stand-in", baseurl="https://stand-in.invalid", bot_id="stand-in", owner_user_id="stand-in-owner")
    message = {"message_type": wx.USER, "from_user_id": "stand-in-owner", "context_token": "stand-in", "item_list": items}

    def route(owner, said, reply_to=None):
        return {"bot_id": bot_id, "bot_name": "测试", "text": said, "via": "default"}

    async def go():
        async with httpx.AsyncClient(timeout=httpx.Timeout(360), trust_env=False) as real:
            http = StandInHttp(real, served)
            ilink = StandInIlink(out)

            async def ask_fn(bot, said, on_event=None, attachments=None):
                return await bridge.ask_agent(real, credential, bot, said, on_event, attachments)

            async def take(media):
                return await bridge.take_media(http, credential, media)

            async def made_bytes(item):
                return await bridge.fetch_made(real, credential, item)
            b = bridge.Bridge(ilink, state, owner="", route=route, ask=ask_fn, take=take, made_bytes=made_bytes)
            b._acknowledge = lambda message=None: asyncio.sleep(0)       # the outbox is not the stand-in's to touch
            await b.handle(message)
            while b.tasks:
                await asyncio.gather(*list(b.tasks))
            return ilink.sent
    return asyncio.run(go())
