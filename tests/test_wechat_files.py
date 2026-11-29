"""Files on WeChat (docs/finbot-files-plan-2026-11-29, step 5): every shape a WeChat message with a file comes in (a picture, a file, both,
with words, a voice message, too many, one too large or refused), downloaded, decrypted and uploaded as the web page uploads them; and a file
the bot made, uploaded encrypted and sent back under the message's context token."""
import asyncio
import base64

import pytest

from app import agent_wechat as wx
from scripts import run_wechat_bridge as bridge
from tests.test_wechat_bridge import OWNER_ID, FakeChannels, _message, _route, _state  # noqa: F401

KEY = bytes(range(16))


@pytest.fixture(autouse=True)
def fake_channels(monkeypatch):
    fake = FakeChannels()
    monkeypatch.setattr(bridge, "channels", fake)
    return fake


class Ilink:
    def __init__(self, media_answer=None):
        self.sent, self.media = [], []
        self.media_answer = media_answer or {"ret": 0}

    async def send_text(self, to_user, text, context_token=None):
        self.sent.append((to_user, text, context_token))
        return {"ret": 0}

    async def send_media(self, to_user, content, name, kind, context_token=None):
        self.media.append((to_user, name, kind, content, context_token))
        return self.media_answer


def _picture(size=1000):
    return {"type": 2, "image_item": {"aeskey": KEY.hex(), "mid_size": size, "media": {"full_url": "https://cdn/p", "aes_key": "x"}}}


def _file(name="报告.pdf", size=2000):
    return {"type": 4, "file_item": {"file_name": name, "len": str(size), "media": {"full_url": "https://cdn/f", "aes_key": base64.b64encode(KEY).decode()}}}


def _make(*, take=None, made=None, answer="看过了", events=(), ilink=None):
    asked = []

    async def ask(bot_id, text, on_event=None, **kw):
        asked.append({"bot": bot_id, "text": text, **kw})
        for kind, data in events:
            await on_event(kind, data)
        return answer, [], "c-1"

    async def default_take(media):
        return f"att-{media['kind']}-{media.get('name') or 'pic'}", None
    ilink = ilink or Ilink()
    b = bridge.Bridge(ilink, _state(), owner="owner-hash", route=_route, ask=ask, take=take or default_take, made_bytes=made)
    return b, ilink, asked


def _run(b, message):
    async def go():
        await b.handle(message)
        while b.tasks:
            await asyncio.gather(*list(b.tasks))
    asyncio.run(go())


def test_a_picture_alone_asks_in_the_web_pages_words_with_its_id():
    b, ilink, asked = _make()
    _run(b, _message(items=[_picture()]))
    assert asked == [{"bot": "bot-1", "text": "看一下我发的文件", "attachments": ["att-image-pic"]}] and ilink.sent[-1][1] == "看过了"


def test_a_file_with_words_goes_with_his_words():
    b, ilink, asked = _make()
    _run(b, _message(items=[{"type": 1, "text_item": {"text": "这份财报的营收是多少"}}, _file()]))
    assert asked == [{"bot": "bot-1", "text": "这份财报的营收是多少", "attachments": ["att-file-报告.pdf"]}]


def test_a_voice_message_is_told_what_can_be_sent():
    b, ilink, asked = _make()
    _run(b, _message(items=[{"type": 3, "voice_item": {"playtime": 3000}}]))
    assert asked == [] and ilink.sent[-1][1] == bridge.NON_TEXT_TEXT and "图片和文件" in bridge.NON_TEXT_TEXT


def test_a_file_refused_is_told_in_the_apis_words_and_a_file_only_message_stops_there():
    async def take(media):
        return None, f"{media['name']}：这种文件现在读不了。"
    b, ilink, asked = _make(take=take)
    _run(b, _message(items=[_file("a.exe")]))
    assert asked == [] and [s[1] for s in ilink.sent] == ["a.exe：这种文件现在读不了。"]


def test_more_than_five_are_cut_and_said():
    b, ilink, asked = _make()
    _run(b, _message(items=[_file(f"{i}.txt") for i in range(7)]))
    assert len(asked[0]["attachments"]) == 5 and "后面 2 个没有收" in ilink.sent[0][1]


def test_a_file_the_bot_made_goes_back_under_the_same_context_token():
    async def made(item):
        return b"PK xlsx"
    events = [("file", {"file": {"id": "m1", "filename": "三家对比.xlsx"}}), ("file", {"file": {"id": "m1", "filename": "三家对比.xlsx"}})]
    b, ilink, asked = _make(made=made, events=events, answer="做好了")
    _run(b, _message("把三家做成表格"))
    assert ilink.sent[-1][1] == "做好了" and ilink.media == [(OWNER_ID, "三家对比.xlsx", "file", b"PK xlsx", "ctx-1")]


def test_a_made_file_that_cannot_be_sent_says_where_it_is():
    async def made(item):
        return b"# x"
    b, ilink, asked = _make(made=made, events=[("file", {"file": {"id": "m1", "filename": "笔记.md"}})], ilink=Ilink({"ret": -1, "errmsg": "prepare failed"}))
    _run(b, _message("存成文件"))
    assert ilink.sent[-1][1] == bridge.FILE_SEND_FAILED.format(name="笔记.md")


def test_a_bridge_without_file_handling_keeps_the_old_reply():
    asked = []

    async def ask(bot_id, text, on_event=None):
        asked.append(text)
        return "x", [], "c"
    ilink = Ilink()
    b = bridge.Bridge(ilink, _state(), owner="owner-hash", route=_route, ask=ask)
    _run(b, _message(items=[_picture()]))
    assert asked == [] and ilink.sent[-1][1] == bridge.TEXT_ONLY_TEXT


# --- the protocol pieces -----------------------------------------------------------------------------------------------------

class _Response:
    def __init__(self, status=200, body=None, content=b"", headers=None):
        import json
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.content = content or (json.dumps(body).encode() if body is not None else b"")

    def json(self):
        return self._body

    def raise_for_status(self):
        return None

    async def aiter_bytes(self):
        for start in range(0, len(self.content), 7):
            yield self.content[start:start + 7]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Cdn:
    """Serves ``get`` answers as streams too (``wx.download`` streams)."""

    def stream(self, method, url, timeout=None):
        return self._answer(url)


def test_an_inbound_picture_and_file_are_downloaded_and_decrypted():
    picture, document = b"\x89PNG\r\n\x1a\n" + b"1" * 30, b"%PDF-1.4 x"

    class Http(_Cdn):
        def _answer(self, url):
            return _Response(content=wx.encrypt(picture if url.endswith("/p") else document, KEY))
    media = wx.inbound_media({"item_list": [_picture(), _file(), {"type": 1, "text_item": {"text": "x"}}]})
    assert [(m["kind"], m["name"], m["size"]) for m in media] == [("image", "", 1000), ("file", "报告.pdf", 2000)]
    assert asyncio.run(wx.download(Http(), media[0]["item"])) == picture and asyncio.run(wx.download(Http(), media[1]["item"])) == document
    assert wx.picture_name(picture).endswith(".png") and wx.picture_name(b"\xff\xd8\xff").endswith(".jpg")
    with pytest.raises(wx.MediaError, match="too_large"):
        asyncio.run(wx.download(Http(), media[1]["item"], limit=4))


def test_a_file_is_uploaded_encrypted_and_sent_as_a_file_item():
    posts = []

    class Http:
        async def post(self, url, json=None, content=None, headers=None, timeout=None):
            posts.append((url, json, content))
            if url.endswith("/getuploadurl"):
                return _Response(body={"ret": 0, "upload_full_url": "https://cdn/upload?x=1"})
            if url.startswith("https://cdn/upload"):
                return _Response(headers={"x-encrypted-param": "DOWN"})
            return _Response(body={"ret": 0})
    state = _state()
    answer = asyncio.run(wx.Ilink(Http(), state).send_media(OWNER_ID, "表".encode(), "三家.xlsx", "file", "ctx-9"))
    assert answer == {"ret": 0}
    asked = posts[0][1]
    assert asked["media_type"] == 3 and asked["to_user_id"] == OWNER_ID and wx.decrypt(posts[1][2], bytes.fromhex(asked["aeskey"])) == "表".encode()
    message = posts[2][1]["msg"]
    assert message["context_token"] == "ctx-9" and message["item_list"][0]["file_item"]["file_name"] == "三家.xlsx"
    assert message["item_list"][0]["file_item"]["media"]["encrypt_query_param"] == "DOWN"
    # The key as WeChat reads it back: base64 of the 32-character hex text (the plugin's form), which opens what was uploaded.
    sent_key = message["item_list"][0]["file_item"]["media"]["aes_key"]
    key = bytes.fromhex(asked["aeskey"])
    assert base64.b64decode(sent_key) == key.hex().encode() and wx._key(sent_key) == key and wx.decrypt(posts[1][2], wx._key(sent_key)) == "表".encode()


def test_take_media_downloads_decrypts_and_uploads_as_the_web_page_does():
    picture = b"\xff\xd8\xff\xe0" + b"2" * 40
    uploads = []

    class Http(_Cdn):
        def __init__(self, status=201, body=None):
            self.status, self.body = status, body

        def _answer(self, url):
            return _Response(content=wx.encrypt(picture, KEY))

        async def post(self, url, files=None, headers=None, timeout=None):
            uploads.append((url, files["file"][0], files["file"][1], headers))
            return _Response(self.status, self.body if self.body is not None else {"id": "att-9"})
    media = wx.inbound_media({"item_list": [_picture()]})[0]
    taken = asyncio.run(bridge.take_media(Http(), "cred", media))
    url, name, content, headers = uploads[0]
    assert taken == ("att-9", None) and url.endswith("/agent-chat/attachments") and name.endswith(".jpg") and content == picture
    assert headers == {"X-Chat-Session": "cred"}
    refused = asyncio.run(bridge.take_media(Http(413, {"detail": {"code": "image_too_large", "message": "图片太大了"}}), "cred", media))
    assert refused[0] is None and refused[1].endswith("图片太大了")
    huge = dict(media, size=10**9)
    assert asyncio.run(bridge.take_media(Http(), "cred", huge))[1].endswith("单个最多 10 MB。")


def test_the_ruler_asks_through_the_wechat_bridge_with_wechat_stood_in(monkeypatch, tmp_path):
    """``ruler.run ask --via wechat``: the bridge's code against the API, the file served encrypted from a stand-in CDN, nothing sent."""
    import httpx
    from ruler import wechat_ask
    upload = tmp_path / "持仓.csv"
    upload.write_text("代码,股数\nGPRE,100\n", encoding="utf-8")
    calls = []
    stream = ("event: conversation\ndata: {\"conversation_id\": \"c-1\"}\n\n" "event: delta\ndata: {\"text\": \"做好了\"}\n\n"
              "event: file\ndata: {\"file\": {\"id\": \"m1\", \"filename\": \"持仓.xlsx\"}}\n\n")

    class Streamed(_Response):
        async def aiter_bytes(self):
            yield self.content

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class Api:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, files=None, headers=None, timeout=None, **kw):
            calls.append(("upload", files["file"][0], files["file"][1]))
            return _Response(201, {"id": "att-1"})

        def stream(self, method, url, json=None, headers=None, timeout=None):
            calls.append(("stream", json))
            return Streamed(200, content=stream.encode())

        async def get(self, url, headers=None, timeout=None, **kw):
            calls.append(("download", url))
            return _Response(200, content=b"PK made")

    monkeypatch.setattr(httpx, "AsyncClient", Api)
    monkeypatch.setattr(bridge, "LOCAL_API", bridge.LOCAL_API)
    sent = wechat_ask.ask("http://127.0.0.1:9031", "cred", "b-test", "", [str(upload)], tmp_path / "out")
    assert calls[0] == ("upload", "持仓.csv", upload.read_bytes())          # decrypted from the stand-in CDN
    assert calls[1][1]["attachments"] == ["att-1"] and calls[1][1]["via"] == "wechat" and calls[1][1]["message"] == bridge.FILE_ONLY_TEXT
    assert sent[0] == ("message", "做好了") and sent[1][0] == "file" and (tmp_path / "out" / "持仓.xlsx").read_bytes() == b"PK made"



def test_a_question_typed_right_after_a_file_waits_for_the_file():
    """Review 11-29: the file is fetched first, then the question goes; the model never gets the question without the file."""
    order = []
    release = asyncio.Event()

    async def take(media):
        order.append("take started")
        await release.wait()
        order.append("take done")
        return "att-1", None

    async def ask(bot_id, text, on_event=None, **kw):
        order.append(("ask", text, kw.get("attachments")))
        return "好", [], "c-1"
    b = bridge.Bridge(Ilink(), _state(), owner="owner-hash", route=_route, ask=ask, take=take)

    async def go():
        await b.handle(_message(items=[_file()]))
        await b.handle(_message("分析一下这份"))
        await asyncio.sleep(0.01)
        assert not any(isinstance(o, tuple) for o in order)          # nothing reached the API while the file was being fetched
        release.set()
        while b.tasks:
            await asyncio.gather(*list(b.tasks))
    asyncio.run(go())
    asks = [o for o in order if isinstance(o, tuple)]
    assert asks[0] == ("ask", bridge.FILE_ONLY_TEXT, ["att-1"]) and asks[1][1] == "分析一下这份"


def test_a_huge_cdn_answer_is_stopped_as_it_streams():
    class Http(_Cdn):
        def _answer(self, url):
            return _Response(content=b"x" * 200)
    media = wx.inbound_media({"item_list": [_file()]})[0]
    with pytest.raises(wx.MediaError, match="too_large"):
        asyncio.run(wx.download(Http(), media["item"], limit=40))
