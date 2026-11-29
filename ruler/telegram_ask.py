"""``python -m ruler.run ask --via telegram``: one turn through the Telegram bridge's own code (``scripts/run_telegram_bridge._bot_turn``),
with Telegram replaced by a stand-in on this machine.  Nothing reaches Telegram: the files given with ``--attach`` are served as the
documents he sent, and what the bridge would send (its messages, the documents the bot made) is printed and saved to ``--out``.  The API
is the real one at ``--base``, so the upload, the turn with ``via: telegram`` and the download of a made file are what the bridge does.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

STAND_IN_TOKEN = "000000000:" + "stand-in-token-not-a-real-bot-token-000"


class _Local:
    """A Telegram answer, shaped as the bridge reads httpx responses."""

    def __init__(self, body=None, content: bytes = b""):
        self.status_code, self._body, self.content = 200, body, content
        self.text = json.dumps(body, ensure_ascii=False) if body is not None else ""

    def json(self):
        return self._body

    def raise_for_status(self):
        return None

    async def aiter_bytes(self):
        yield self.content

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class StandIn:
    """An httpx client whose Telegram calls are answered here; every other call goes to the real client."""

    def __init__(self, real, telegram_api: str, files: dict[str, Path], out: Path):
        self.real, self.telegram, self.files, self.out = real, telegram_api, files, out
        self.sent: list[tuple[str, str]] = []

    def _is_telegram(self, url: str) -> bool:
        return url.startswith(self.telegram)

    async def get(self, url, **kwargs):
        if self._is_telegram(url) and url.endswith("/getFile"):
            return _Local({"ok": True, "result": {"file_path": kwargs["params"]["file_id"]}})
        return await self.real.get(url, **kwargs)

    def stream(self, method, url, **kwargs):
        if self._is_telegram(url):
            return _Local(content=self.files[url.rsplit("/", 1)[1]].read_bytes())
        return self.real.stream(method, url, **kwargs)

    async def post(self, url, **kwargs):
        if not self._is_telegram(url):
            return await self.real.post(url, **kwargs)
        method = url.rsplit("/", 1)[1]
        if method == "sendDocument":
            name, content, _media = kwargs["files"]["document"]
            self.out.mkdir(parents=True, exist_ok=True)
            target = self.out / Path(name).name
            target.write_bytes(content)
            self.sent.append(("document", f"{name}（{len(content)} 字节，存到 {target}）"))
        elif method in ("sendMessage", "editMessageText"):
            self.sent.append(("message", str((kwargs.get("json") or {}).get("text", ""))))
        return _Local({"ok": True, "result": {"message_id": 9000 + len(self.sent)}})


class _Lines:
    """The bridge's record of its replies (which bot a reply goes back to): not kept by this tool."""

    def record_reply(self, *args):
        return None


def ask(base: str, credential: str, bot_id: str, text: str, attach: list[str], out: Path) -> list[tuple[str, str]]:
    import httpx

    from scripts import run_telegram_bridge as bridge
    bridge.LOCAL_API = base.rstrip("/")
    files = {f"standin-{i}": Path(p) for i, p in enumerate(attach)}
    sent_files = [{"file_id": key, "name": path.name, "size": path.stat().st_size} for key, path in files.items()]
    channel = {"token": STAND_IN_TOKEN, "chat_id": 1, "user_id": 1, "bot_id": bot_id, "bot_name": "测试", "row_id": None}

    async def go():
        async with httpx.AsyncClient(timeout=httpx.Timeout(360), trust_env=False) as real:
            client = StandIn(real, bridge.TELEGRAM_API, files, out)
            await bridge._bot_turn(client, credential, "", 1, {}, _Lines(), bot_id, "测试",
                                   text if text else bridge.FILE_ONLY_TEXT, channel, files=sent_files or None)
            return client.sent
    return asyncio.run(go())
