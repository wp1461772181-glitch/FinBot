"""The WeChat media probe (files plan step 5): AES as the plugin does it, the upload and send request shapes, an inbound item described
without secrets and downloaded and decrypted."""
import asyncio
import base64
import json

from scripts import wechat_media_probe as probe

KEY = bytes(range(16))
STATE = {"bot_token": "t" * 20, "baseurl": "https://ilink.example", "owner_user_id": "owner@im.wechat",
         "context_tokens": {"owner@im.wechat": "ctx"}}


class _Response:
    def __init__(self, status=200, body=None, content=b"", headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.content = content if content else (json.dumps(body).encode() if body is not None else b"")

    def json(self):
        return self._body

    def raise_for_status(self):
        return None


class _Http:
    def __init__(self, cdn_bytes=b""):
        self.posts, self.cdn_bytes = [], cdn_bytes

    async def post(self, url, json=None, content=None, headers=None, timeout=None):
        self.posts.append((url, json, content))
        if url.endswith("/getuploadurl"):
            return _Response(body={"ret": 0, "upload_param": "UP"})
        if "/upload?" in url:
            return _Response(headers={"x-encrypted-param": "DOWN"})
        return _Response(body={"ret": 0})

    async def get(self, url, timeout=None):
        self.got = url
        return _Response(content=self.cdn_bytes)


def test_aes_round_trips_with_pkcs7_as_the_plugin_does():
    for size in (0, 15, 16, 17, 1000):
        data = bytes(i % 251 for i in range(size))
        sealed = probe.encrypt(data, KEY)
        assert len(sealed) == probe.padded_size(size) and probe.decrypt(sealed, KEY) == data


def test_the_three_key_forms_of_an_inbound_item():
    assert probe.parse_key(None, KEY.hex()) == KEY
    assert probe.parse_key(base64.b64encode(KEY).decode()) == KEY
    assert probe.parse_key(base64.b64encode(KEY.hex().encode()).decode()) == KEY


def test_a_file_is_uploaded_encrypted_and_sent_as_a_file_item(tmp_path):
    path = tmp_path / "笔记.md"
    path.write_bytes("# 测试\n".encode())
    http = _Http()
    report = asyncio.run(probe.send(http, dict(STATE), path, "file", caption="测试文件"))
    assert report["getuploadurl"] == "ok" and report["upload"] == "http 200" and report["sendmessage"] == "ok" and report["caption"] == "ok"
    asked = http.posts[0][1]
    assert asked["media_type"] == 3 and asked["rawsize"] == len(path.read_bytes()) and asked["filesize"] == 16 and asked["to_user_id"] == "owner@im.wechat"
    upload_url, _, sealed = http.posts[1]
    assert upload_url.startswith(probe.CDN_BASE + "/upload?encrypted_query_param=UP&filekey=") and probe.decrypt(sealed, bytes.fromhex(asked["aeskey"])) == path.read_bytes()
    sent = http.posts[3][1]["msg"]
    item = sent["item_list"][0]
    assert base64.b64decode(item["file_item"]["media"]["aes_key"]) == asked["aeskey"].encode()      # the plugin's form: base64 of the hex text
    assert sent["context_token"] == "ctx" and item["type"] == 4 and item["file_item"]["file_name"] == "笔记.md" and item["file_item"]["media"]["encrypt_query_param"] == "DOWN"


def test_an_inbound_picture_is_described_without_secrets_and_decrypted():
    picture = b"\x89PNG\r\n\x1a\n" + b"0" * 40
    item = {"type": 2, "image_item": {"aeskey": KEY.hex(), "mid_size": 64, "media": {"encrypt_query_param": "Q", "aes_key": "x", "full_url": "https://cdn/secret"}}}
    line = probe.describe(item)
    assert line["kind"] == "image" and "secret" not in json.dumps(line) and "Q" not in json.dumps(line)
    http = _Http(cdn_bytes=probe.encrypt(picture, KEY))
    assert asyncio.run(probe.download(http, item)) == picture and http.got == "https://cdn/secret" and probe.magic(picture) == "png"


def test_listening_downloads_his_picture_and_file_and_replies_under_his_fresh_context_token(tmp_path):
    picture, document = b"\x89PNG\r\n\x1a\n" + b"1" * 30, b"%PDF-1.4 test"
    items = [{"type": 2, "image_item": {"aeskey": KEY.hex(), "media": {"full_url": "https://cdn/p"}}},
             {"type": 4, "file_item": {"file_name": "a.pdf", "len": str(len(document)), "media": {"full_url": "https://cdn/f", "aes_key": base64.b64encode(KEY).decode()}}}]

    class Http(_Http):
        async def post(self, url, json=None, content=None, headers=None, timeout=None):
            if url.endswith("/getupdates"):
                return _Response(body={"ret": 0, "get_updates_buf": "next", "msgs": [
                    {"message_type": 1, "from_user_id": "owner@im.wechat", "context_token": "fresh", "item_list": items},
                    {"message_type": 1, "from_user_id": "stranger", "item_list": items}]})
            return await super().post(url, json, content, headers, timeout)

        async def get(self, url, timeout=None):
            return _Response(content=probe.encrypt(picture if url.endswith("/p") else document, KEY))

    reply = tmp_path / "back.md"
    reply.write_text("回")
    http = Http()
    state = dict(STATE)
    found = asyncio.run(probe.listen(http, state, 30, tmp_path / "in", reply))
    assert [f["looks_like"] for f in found[:2]] == ["png", "pdf"] and found[2]["reply_file"]["sendmessage"] == "ok"
    sends = [body["msg"] for url, body, _ in http.posts if url.endswith("/sendmessage")]
    assert sends and all(m["context_token"] == "fresh" for m in sends)
    assert "get_updates_buf" not in state and state["context_tokens"]["owner@im.wechat"] == "ctx"     # the bridge's state is untouched
