"""Files on Telegram (docs/finbot-files-plan-2026-11-29, step 3): every shape a Telegram message with a file comes in (a document with or
without a caption, a photo, an album, one too large, too many, on a bot's own channel, as a reply), uploaded as the web page uploads them;
and a file the bot made, sent back as a document."""
import asyncio
import json

import httpx

from scripts import run_telegram_bridge as bridge

TOKEN = "123456789:AAH" + "x" * 32
OWNER_ID = 4242


class _Response:
    def __init__(self, status=200, body=None, content=b""):
        self.status_code, self._body, self.content = status, body, content
        self.text = json.dumps(body) if body is not None else ""

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("bad", request=None, response=None)

    async def aiter_bytes(self):
        yield self.content

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Client:
    """Telegram (getFile, the file URL, sendDocument) and the API (upload, download) as the bridge calls them."""

    def __init__(self, upload=None, made=b"# note\n", send_document=200):
        self.uploads, self.documents, self.downloads = [], [], []
        self.upload = upload or (lambda name, content: _Response(201, {"id": f"att-{name}"}))
        self.made, self.send_document = made, send_document

    async def get(self, url, params=None, headers=None, timeout=None):
        if url.endswith("/getFile"):
            return _Response(200, {"ok": True, "result": {"file_path": f"documents/{params['file_id']}"}})
        if "/agent-chat/attachments/" in url:
            assert headers == {"X-Chat-Session": "cred"}
            return _Response(200 if self.made is not None else 404, content=self.made or b"")
        raise AssertionError(url)

    def stream(self, method, url, timeout=None):
        assert method == "GET" and "/file/bot" in url
        self.downloads.append(url.rsplit("/", 1)[1])
        return _Response(200, content=b"bytes of " + url.rsplit("/", 1)[1].encode())

    async def post(self, url, json=None, data=None, files=None, headers=None, timeout=None):
        if url.endswith("/agent-chat/attachments"):
            assert headers == {"X-Chat-Session": "cred"}
            name, content = files["file"]
            self.uploads.append((name, content))
            return self.upload(name, content)
        if url.endswith("/sendDocument"):
            self.documents.append((data["chat_id"], files["document"][0], files["document"][1]))
            return _Response(self.send_document, {"ok": True, "result": {"message_id": 777}})
        raise AssertionError(url)


class _Telegram:
    def __init__(self):
        self.replies = []

    def route(self, owner, text, reply_to):
        if reply_to == 1001:
            return {"bot_id": "b-news", "bot_name": "抓新闻", "text": text, "via": "reply"}
        return {"bot_id": "b-default", "bot_name": "助理", "text": text, "via": "default"}

    def record_reply(self, owner, bot_id, text, message_id, *row):
        self.replies.append((bot_id, text, message_id))


def _wire(monkeypatch, answer="看过了", made=()):
    sent, asked = [], []

    async def send_text(client, bot_token, chat_id, text, inline_keyboard=None, *, markdown=True):
        sent.append(text)
        return 1000 + len(sent)

    async def ask_agent(client, credential, bot_id, text, *, attachments=None, made=None, **kw):
        asked.append({"bot_id": bot_id, "text": text, "attachments": list(attachments or [])})
        if made is not None:
            made.extend(made_files)
        return answer, [], "c-1"

    made_files = list(made)
    monkeypatch.setattr(bridge, "_send_text", send_text)
    monkeypatch.setattr(bridge, "_bot_token_for_send", lambda owner, tg: TOKEN)
    monkeypatch.setattr(bridge, "_ask_agent", ask_agent)
    monkeypatch.setattr(bridge, "_RUNNER", None)
    monkeypatch.setattr(bridge, "_acknowledge", lambda *a, **k: asyncio.sleep(0))
    monkeypatch.setattr(bridge, "_ack_by_reply", lambda *a: asyncio.sleep(0, result=False))
    return sent, asked


def _message(**extra):
    return {"message_id": 55, "chat": {"id": OWNER_ID, "type": "private"}, "from": {"id": OWNER_ID}, **extra}


def _handle(client, message, tg=None):
    async def go():
        await bridge._handle_message(client, "cred", "owner", message, OWNER_ID, OWNER_ID, {}, tg or _Telegram())
        while bridge._ALBUM_TASKS:
            await asyncio.gather(*list(bridge._ALBUM_TASKS))
    asyncio.run(go())


def test_a_document_with_a_caption_is_uploaded_and_sent_with_the_message(monkeypatch):
    sent, asked = _wire(monkeypatch)
    client = _Client()
    _handle(client, _message(caption="帮我看下这份财报", document={"file_id": "F1", "file_name": "10-Q.pdf", "file_size": 2000}))
    assert client.uploads == [("10-Q.pdf", b"bytes of F1")]
    assert asked == [{"bot_id": "b-default", "text": "帮我看下这份财报", "attachments": ["att-10-Q.pdf"]}]


def test_a_document_alone_asks_in_the_web_pages_words(monkeypatch):
    sent, asked = _wire(monkeypatch)
    _handle(_Client(), _message(document={"file_id": "F1", "file_name": "持仓.xlsx", "file_size": 2000}))
    assert asked[0]["text"] == bridge.FILE_ONLY_TEXT == "看一下我发的文件" and asked[0]["attachments"] == ["att-持仓.xlsx"]


def test_a_photo_takes_its_largest_size_and_a_refusal_is_told_in_the_apis_words(monkeypatch):
    from app.attachments import MESSAGES
    sent, asked = _wire(monkeypatch)
    client = _Client(upload=lambda name, content: _Response(413, {"detail": {"code": "image_too_large", "message": MESSAGES["image_too_large"]}}))
    photo = [{"file_id": "small", "width": 90, "height": 60, "file_size": 1000},
             {"file_id": "big", "width": 1280, "height": 853, "file_size": 90_000}]
    _handle(client, _message(photo=photo))
    assert client.downloads == ["big"] and client.uploads[0][0] == "photo-55.jpg"
    assert sent == [f"photo-55.jpg：{MESSAGES['image_too_large']}"] and asked == []          # only a photo, refused: nothing to ask
    sent.clear()
    _handle(client, _message(photo=photo, caption="这张图里是什么"))
    assert asked == [{"bot_id": "b-default", "text": "这张图里是什么", "attachments": []}]          # his words still go


def test_an_album_is_one_message_with_all_its_files_and_its_caption(monkeypatch):
    sent, asked = _wire(monkeypatch)
    monkeypatch.setattr(bridge, "ALBUM_WAIT", 0.01)
    client = _Client()

    async def go():
        tg = _Telegram()
        for i, caption in ((1, None), (2, "对比这两份")):
            piece = _message(message_id=60 + i, media_group_id="G1", document={"file_id": f"F{i}", "file_name": f"{i}.pdf", "file_size": 10})
            if caption:
                piece["caption"] = caption
            await bridge._handle_message(client, "cred", "owner", piece, OWNER_ID, OWNER_ID, {}, tg)
        assert asked == []                    # held until the album is whole
        await asyncio.gather(*list(bridge._ALBUM_TASKS))
    asyncio.run(go())
    assert asked == [{"bot_id": "b-default", "text": "对比这两份", "attachments": ["att-1.pdf", "att-2.pdf"]}]
    assert not bridge._ALBUMS


def test_a_file_too_large_is_never_downloaded_and_more_than_five_are_cut(monkeypatch):
    from app.attachments import MAX_BYTES, MESSAGES
    sent, asked = _wire(monkeypatch)
    client = _Client()
    _handle(client, _message(caption="看看", document={"file_id": "HUGE", "file_name": "big.pdf", "file_size": MAX_BYTES + 1}))
    assert client.downloads == [] and sent[0] == f"big.pdf：{MESSAGES['too_large']}" and asked[0]["attachments"] == []
    files = [{"file_id": f"F{i}", "name": f"{i}.txt", "size": 5} for i in range(7)]
    ids, notes = asyncio.run(bridge._upload_files(client, "cred", TOKEN, files))
    assert len(ids) == 5 and notes == [MESSAGES["too_many"] + "后面 2 个没有收。"]


def test_a_reply_with_a_file_goes_to_the_bot_replied_to(monkeypatch):
    sent, asked = _wire(monkeypatch)
    _handle(_Client(), _message(reply_to_message={"message_id": 1001}, document={"file_id": "F1", "file_name": "a.md", "file_size": 3}))
    assert asked[0]["bot_id"] == "b-news" and asked[0]["attachments"] == ["att-a.md"]


def test_a_bots_own_channel_takes_files_too(monkeypatch):
    sent, asked = _wire(monkeypatch)
    channel = {"token": TOKEN, "chat_id": OWNER_ID, "user_id": OWNER_ID, "bot_id": "b-own", "bot_name": "研究员", "row_id": "r1"}
    asyncio.run(bridge._handle_own_message(_Client(), "cred", "owner", _message(document={"file_id": "F9", "file_name": "x.csv", "file_size": 3}),
                                           channel, {}, _Telegram()))
    assert asked == [{"bot_id": "b-own", "text": bridge.FILE_ONLY_TEXT, "attachments": ["att-x.csv"]}]


def test_a_file_the_bot_made_is_sent_as_a_document_after_the_answer(monkeypatch):
    made = [{"id": "m1", "filename": "三家对比.xlsx", "media_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}]
    sent, asked = _wire(monkeypatch, answer="做好了，表里是三家的营收", made=made)
    client, tg = _Client(made=b"PK xlsx"), _Telegram()
    _handle(client, _message(text="把三家营收做成表格"), tg)
    assert client.documents == [(str(OWNER_ID), "三家对比.xlsx", b"PK xlsx")]
    assert sent[-1].endswith("做好了，表里是三家的营收") and ("b-default", "[文件] 三家对比.xlsx", 777) in tg.replies


def test_a_made_file_that_cannot_be_sent_says_where_it_is(monkeypatch):
    made = [{"id": "m1", "filename": "笔记.md", "media_type": "text/markdown"}]
    sent, asked = _wire(monkeypatch, made=made)
    _handle(_Client(send_document=400), _message(text="存成文件"))
    assert sent[-1] == bridge.FILE_SEND_FAILED.format(name="笔记.md")


def test_the_stream_request_carries_the_ids_and_the_made_files_are_read_from_it(monkeypatch):
    seen = {}
    stream = ("event: conversation\ndata: {\"conversation_id\": \"c-9\"}\n\n"
              "event: delta\ndata: {\"text\": \"好了\"}\n\n"
              "event: file\ndata: {\"file\": {\"id\": \"m1\", \"filename\": \"a.md\"}}\n\n"
              "event: file\ndata: {\"file\": {\"id\": \"m1\", \"filename\": \"a.md\"}}\n\n")

    class Stream:
        def stream(self, method, url, json=None, headers=None, timeout=None):
            seen["body"] = json
            return _Response(200, content=stream.encode())

    made = []
    answer, cards, cid = asyncio.run(bridge._ask_agent(Stream(), "cred", "b1", "看看", attachments=["att-1"], made=made))
    assert seen["body"]["attachments"] == ["att-1"] and answer == "好了" and cid == "c-9"
    assert made == [{"id": "m1", "filename": "a.md"}]
    asyncio.run(bridge._ask_agent(Stream(), "cred", "b1", "看看"))
    assert "attachments" not in seen["body"]


def test_a_message_put_in_line_after_a_busy_answer_does_not_upload_its_files_twice(monkeypatch):
    client = _Client()
    files = [{"file_id": "F1", "name": "a.pdf", "size": 3}, {"file_id": "BIG", "name": "b.pdf", "size": 10**9}]
    first = asyncio.run(bridge._upload_files(client, "cred", TOKEN, files))
    second = asyncio.run(bridge._upload_files(client, "cred", TOKEN, files))
    assert first[0] == second[0] == ["att-a.pdf"] and len(client.uploads) == 1 and len(first[1]) == 1 and second[1] == []


def test_a_voice_message_or_a_sticker_is_still_ignored(monkeypatch):
    sent, asked = _wire(monkeypatch)
    _handle(_Client(), _message(voice={"file_id": "V1"}))
    _handle(_Client(), _message(sticker={"file_id": "S1"}))
    assert sent == [] and asked == []


def test_the_ruler_asks_through_the_bridge_with_telegram_stood_in(monkeypatch, tmp_path):
    """``ruler.run ask --via telegram``: the bridge's code against the API, nothing sent to Telegram, the made file saved."""
    from ruler import telegram_ask
    upload = tmp_path / "持仓.csv"
    upload.write_text("代码,股数\nGPRE,100\n", encoding="utf-8")
    calls = []
    stream = ("event: conversation\ndata: {\"conversation_id\": \"c-1\"}\n\n"
              "event: delta\ndata: {\"text\": \"做好了\"}\n\n"
              "event: file\ndata: {\"file\": {\"id\": \"m1\", \"filename\": \"持仓.xlsx\", \"media_type\": \"x\"}}\n\n")

    class Api:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, files=None, headers=None, timeout=None, **kw):
            calls.append(("upload", url, files["file"][0], files["file"][1]))
            return _Response(201, {"id": "att-1"})

        def stream(self, method, url, json=None, headers=None, timeout=None):
            calls.append(("stream", url, json))
            return _Response(200, content=stream.encode())

        async def get(self, url, headers=None, timeout=None, **kw):
            calls.append(("download", url))
            return _Response(200, content=b"PK made")

    monkeypatch.setattr(httpx, "AsyncClient", Api)
    monkeypatch.setattr(bridge, "LOCAL_API", bridge.LOCAL_API)          # the tool points the bridge at its --base; put it back after
    sent = telegram_ask.ask("http://127.0.0.1:9031", "cred", "b-test", "", [str(upload)], tmp_path / "out")
    assert calls[0] == ("upload", "http://127.0.0.1:9031/agent-chat/attachments", "持仓.csv", upload.read_bytes())
    assert calls[1][2]["attachments"] == ["att-1"] and calls[1][2]["via"] == "telegram" and calls[1][2]["message"] == bridge.FILE_ONLY_TEXT
    assert calls[2] == ("download", "http://127.0.0.1:9031/agent-chat/attachments/m1")
    assert sent[0] == ("message", "做好了") and sent[1][0] == "document" and (tmp_path / "out" / "持仓.xlsx").read_bytes() == b"PK made"


def test_a_photo_the_api_takes_goes_with_the_message(monkeypatch):
    sent, asked = _wire(monkeypatch)
    photo = [{"file_id": "small", "width": 90, "height": 60, "file_size": 1000}, {"file_id": "big", "width": 1280, "height": 853, "file_size": 90_000}]
    _handle(_Client(), _message(photo=photo, caption="这张截图里营收多少"))
    assert asked == [{"bot_id": "b-default", "text": "这张截图里营收多少", "attachments": ["att-photo-55.jpg"]}] and sent[-1].endswith("看过了")
