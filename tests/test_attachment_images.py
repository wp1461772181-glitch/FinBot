"""Pictures (docs/finbot-files-plan-2026-11-29, step 4): kept without being decoded (the size from the header), shown to the model with the
message they came with and cited as 「来自图片，未逐字核对」, shown again through read_attachment, never sent to a model that cannot take
them (it is told, and told which can), and turned into image blocks on the native Anthropic channel."""
import asyncio
import base64
import json
import struct
import uuid
import zlib

import pytest

from app import attachments
from app.agent_workflow import tools as workflow_tools
from app.database import Base, SessionLocal, engine
from tests.test_kernel_loop import call, env, make_context, script, step  # noqa: F401  (fixtures)

REAL_INVOKE = workflow_tools.invoke          # the env fixture replaces it; read_attachment must run for real here
OWNER = "b" * 64


def png(width=320, height=200) -> bytes:
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00" * 16)) + chunk(b"IEND", b""))


def jpeg(width=640, height=480) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


def gif(width=50, height=40) -> bytes:
    return b"GIF89a" + struct.pack("<HH", width, height) + b"\x00\x00\x00;"


def webp_vp8x(width=1000, height=700) -> bytes:
    body = b"VP8X" + struct.pack("<I", 10) + b"\x00\x00\x00\x00" + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    return b"RIFF" + struct.pack("<I", len(body) + 4) + b"WEBP" + body


def webp_vp8l(width=300, height=150) -> bytes:
    bits = (width - 1) | ((height - 1) << 14)
    body = b"VP8L" + struct.pack("<I", 5) + b"\x2f" + struct.pack("<I", bits)
    return b"RIFF" + struct.pack("<I", len(body) + 4) + b"WEBP" + body


def webp_vp8(width=800, height=600) -> bytes:
    body = b"VP8 " + struct.pack("<I", 10) + b"\x00\x00\x00" + b"\x9d\x01\x2a" + struct.pack("<HH", width, height)
    return b"RIFF" + struct.pack("<I", len(body) + 4) + b"WEBP" + body


@pytest.fixture
def store(disposable_database, tmp_path, monkeypatch):
    monkeypatch.setenv("FINBOT_ATTACHMENTS_DIR", str(tmp_path / "files"))
    Base.metadata.create_all(engine, tables=[attachments.Attachment.__table__])
    with SessionLocal() as db:
        db.query(attachments.Attachment).delete()
        db.commit()
    yield tmp_path / "files"
    with SessionLocal() as db:
        db.query(attachments.Attachment).delete()
        db.commit()


def test_the_size_is_read_from_the_header_of_each_kind():
    cases = [(png(320, 200), "png"), (jpeg(640, 480), "jpeg"), (gif(50, 40), "gif"), (webp_vp8x(1000, 700), "webp"),
             (webp_vp8l(300, 150), "webp"), (webp_vp8(800, 600), "webp")]
    sizes = [(attachments.sniff(content, "x"), attachments.image_size(content, attachments.sniff(content, "x"))) for content, _ in cases]
    assert sizes == [("png", (320, 200)), ("jpeg", (640, 480)), ("gif", (50, 40)), ("webp", (1000, 700)), ("webp", (300, 150)), ("webp", (800, 600))]
    with pytest.raises(attachments.AttachmentError, match="unreadable"):
        attachments.image_size(b"\xff\xd8\xff\xe0" + b"\x00" * 30, "jpeg")


def test_a_picture_is_kept_as_it_is_with_its_size_and_no_text(store):
    made = attachments.store(OWNER, "截图 1.png", png(1280, 853))
    assert made["kind"] == "png" and made["kind_label"] == "图片" and made["media_type"] == "image/png" and made["image"] == {"width": 1280, "height": 853}
    row = attachments.get(OWNER, made["id"])
    assert row.text == "" and attachments.content_of(row) == png(1280, 853)
    assert "（图片，" in attachments._describe(made) and "1280×853" in attachments._describe(made)
    part = attachments.image_part(row)
    assert part["type"] == "image_url" and part["image_url"]["url"] == "data:image/png;base64," + base64.b64encode(png(1280, 853)).decode()
    read = attachments.page(row, offset=100)
    assert read["image"] is True and "来自图片，未逐字核对" in read["title"] and read["evidence_incomplete"] is True
    assert attachments.holds(OWNER, made["id"], 0, None) is True and attachments.holds("c" * 64, made["id"], 0, None) is False


def test_a_picture_too_large_for_the_model_apis_is_refused_in_words(store, monkeypatch):
    with pytest.raises(attachments.AttachmentError, match="image_too_large") as caught:
        attachments.store(OWNER, "wide.png", png(9000, 100))
    assert "8000" in caught.value.message
    monkeypatch.setattr(attachments, "IMAGE_MAX_BYTES", 50)
    with pytest.raises(attachments.AttachmentError, match="image_too_large"):
        attachments.store(OWNER, "big.png", png())
    assert not any((store).iterdir()) if store.exists() else True


def _picture_turn(env, store, steps, *, sees=None, monkeypatch, question="这张图里营收多少？", earlier=False):
    from app import agent_model_catalog
    from app.kernel import loop, toolrun
    monkeypatch.setattr(agent_model_catalog, "sees_images", lambda provider, model: sees)
    monkeypatch.setattr(agent_model_catalog, "seeing_models", lambda: ["Haiku 5.5"])
    monkeypatch.setattr(toolrun, "owner_credential_matches", lambda value: bool(value))
    monkeypatch.setattr(workflow_tools, "owner_credential_matches", lambda value: bool(value))

    async def invoke(name, args, context, **kw):
        if name == "read_attachment":
            return await REAL_INVOKE(name, args, context, **kw)
        return {"ok": True, "data": []}
    monkeypatch.setattr(workflow_tools, "invoke", invoke)
    conversation, turn = str(uuid.uuid4()), str(uuid.uuid4())
    made = attachments.store(OWNER, "财报截图.png", png(800, 600))
    attachments.bind(OWNER, [made["id"]], conversation, str(uuid.uuid4()) if earlier else turn)
    fake = script(env, steps)
    events = []

    async def emit(event):
        events.append(event)
    result = asyncio.run(loop.run_turn(question, make_context(owner_hash=OWNER, conversation_id=conversation), emit,
                                       [{"role": "system", "content": "endpoint"}, {"role": "user", "content": question}], {"turn_id": turn}))
    return fake, result, made, events


def test_the_picture_goes_to_the_model_with_his_message_and_is_cited_as_unchecked(env, store, monkeypatch):
    fake, result, made, _ = _picture_turn(env, store, [step(text="截图里营收是 4.96 亿美元 [1]。")], sees=True, monkeypatch=monkeypatch)
    sent = fake.calls[0]["messages"]
    asked = max(i for i, m in enumerate(sent) if m.get("role") == "user" and m.get("content") == "这张图里营收多少？")
    picture = sent[asked + 1]
    assert picture["role"] == "user" and picture["content"][0]["type"] == "text" and "[1] 财报截图.png" in picture["content"][0]["text"]
    assert picture["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "来自图片，未逐字核对" in result["citations"][0]["title"] and result["citations"][0]["source_type"] == "attachment"
    assert result["audit"]["images"] == 1


def test_a_model_that_cannot_see_is_never_sent_the_picture_and_is_told_which_can(env, store, monkeypatch):
    fake, result, made, _ = _picture_turn(env, store, [step(text="这个模型看不了图，换成 Haiku 5.5 可以。")], sees=False, monkeypatch=monkeypatch)
    sent = fake.calls[0]["messages"]
    assert not any(isinstance(m.get("content"), list) for m in sent)
    told = [m["content"] for m in sent if m.get("role") == "system" and "看不了图" in str(m.get("content"))]
    assert told and "财报截图.png" in told[0] and "Haiku 5.5" in told[0] and result["audit"]["images_unseen"] == 1


def test_read_attachment_shows_a_picture_again_after_the_steps_results(env, store, monkeypatch):
    steps = [step(calls=[call("c1", "read_attachment", {"attachment": "财报截图.png"})]), step(text="再看了一次 [2]")]
    fake, result, made, _ = _picture_turn(env, store, steps, sees=None, monkeypatch=monkeypatch, question="再看一下那张图", earlier=True)
    assert not any(isinstance(m.get("content"), list) for m in fake.calls[0]["messages"])      # sent in an earlier turn: not carried
    second = fake.calls[1]["messages"]
    tool_at = max(i for i, m in enumerate(second) if m.get("role") == "tool")
    again = second[tool_at + 1]
    assert again["role"] == "user" and "不是他的新消息" in again["content"][0]["text"] and again["content"][1]["type"] == "image_url"
    told = json.loads(second[tool_at]["content"])
    assert told["data"][0]["image"] is True and "未逐字核对" in told["data"][0]["title"]
    assert result["audit"]["images"] == 1


def test_a_picture_already_attached_this_turn_is_not_sent_twice(env, store, monkeypatch):
    steps = [step(calls=[call("c1", "read_attachment", {"attachment": "财报截图.png"})]), step(text="好 [1]")]
    fake, result, made, _ = _picture_turn(env, store, steps, sees=True, monkeypatch=monkeypatch)
    from app.kernel import images
    second = fake.calls[1]["messages"]
    assert images.count(second) == 1 and result["audit"]["images"] == 1
    tool = next(m for m in second if m.get("role") == "tool")
    assert "已经附在前面" in json.loads(tool["content"])["data"][0]["note"]


def test_a_backup_that_cannot_see_gets_the_messages_without_the_pictures():
    from app.kernel import images
    messages = [{"role": "user", "content": "问"}, {"role": "user", "content": [{"type": "text", "text": images.LEAD + "\n[1] a.png"},
                                                                               {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}]
    assert images.count(messages) == 1
    stripped = images.strip(messages)
    assert images.count(stripped) == 0 and stripped[0] == messages[0] and images.STRIPPED in stripped[1]["content"] and "[1] a.png" in stripped[1]["content"]
    from app.kernel import act
    assert stripped[1]["content"].startswith(act.SYSTEM_NOTE_PREFIX)        # never read as his words


def test_the_native_anthropic_channel_turns_a_picture_into_an_image_block():
    from app import anthropic_native
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "这张图？"},
                {"role": "user", "content": [{"type": "text", "text": "图片：[1] a.png"},
                                             {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}},
                                             {"type": "image_url", "image_url": {"url": "https://example.com/x.png"}}]}]
    _, converted = anthropic_native.convert_messages(messages)
    blocks = [b for m in converted if m["role"] == "user" for b in m["content"]]
    assert {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}} in blocks
    assert not any(b.get("type") == "image" and "example.com" in json.dumps(b) for b in blocks)     # only a data URL is sent


def test_whether_a_model_takes_pictures_comes_from_openrouters_listing(monkeypatch):
    from app import agent_model_catalog as catalog
    index = catalog._index_of({"data": [{"id": "anthropic/claude-haiku-5.5", "architecture": {"input_modalities": ["text", "image"]}},
                                        {"id": "deepseek/text-only", "architecture": {"input_modalities": ["text"]}},
                                        {"id": "old/no-architecture"}]})
    monkeypatch.setattr(catalog, "reasoning_index", lambda: index)
    assert catalog.sees_images("openrouter", "anthropic/claude-haiku-5.5") is True
    assert catalog.sees_images("openrouter", "deepseek/text-only") is False
    assert catalog.sees_images("openrouter", "old/no-architecture") is None and catalog.sees_images("openrouter", "missing") is None
    assert catalog.sees_images("anthropic", "claude-x") is True and catalog.sees_images("siliconflow", "x") is None


def test_a_model_nothing_said_could_see_that_refuses_the_pictures_answers_without_them(env, store, monkeypatch):
    from app.agent_chat_provider import ProviderFailure
    refusal = ProviderFailure("provider_model_unavailable_or_invalid_request", stage="decision", provider_status=400)
    fake, result, made, _ = _picture_turn(env, store, [refusal, step(text="这个模型看不了图。")], sees=None, monkeypatch=monkeypatch)
    assert len(fake.calls) == 2 and any(isinstance(m.get("content"), list) for m in fake.calls[0]["messages"])
    again = fake.calls[1]["messages"]
    assert not any(isinstance(m.get("content"), list) for m in again)
    assert any(m.get("role") == "system" and "拒收" in m["content"] and "Haiku 5.5" in m["content"] for m in again)
    assert result["answer"] == "这个模型看不了图。" and result["audit"]["images_refused"] is True


def test_a_refusal_with_no_picture_in_the_messages_is_an_ordinary_failure(env, store, monkeypatch):
    from app.agent_chat_provider import ProviderFailure
    from app.kernel import images
    from types import SimpleNamespace
    run = SimpleNamespace(messages=[{"role": "user", "content": "问"}], model=SimpleNamespace(provider="x", model="y", label="x/y"), audit={})
    failure = ProviderFailure("provider_model_unavailable_or_invalid_request", stage="decision", provider_status=400)
    assert asyncio.run(images.refused(run, failure)) is False


def test_a_jpeg_with_fill_bytes_before_a_marker_is_still_read():
    content = jpeg(640, 480)
    padded = content[:2] + b"\xff\xff\xff" + content[2:]
    assert attachments.image_size(padded, "jpeg") == (640, 480)


def test_a_helper_that_reads_a_picture_again_keeps_its_sources():
    from app.kernel import helper
    results = [{"role": "tool", "content": json.dumps({"ok": True, "data": [{"citation": "[3]"}]})},
               {"role": "user", "content": [{"type": "text", "text": "x"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}]}]
    assert helper._sources(results) == [3]


def test_the_pictures_of_a_turn_stop_at_the_byte_limit(env, store, monkeypatch):
    from app.kernel import images
    monkeypatch.setattr(images, "BYTES_PER_TURN", 10)       # the one picture of the turn is over it
    fake, result, made, _ = _picture_turn(env, store, [step(text="好")], sees=True, monkeypatch=monkeypatch)
    assert not any(isinstance(m.get("content"), list) for m in fake.calls[0]["messages"]) and "images" not in result["audit"]


def test_a_model_that_sees_but_whose_api_refuses_the_pictures_is_told_the_pictures_did_not_reach_it(env, store, monkeypatch):
    from app.agent_chat_provider import ProviderFailure
    from app.kernel import images
    too_big = ProviderFailure("provider_error", stage="decision", provider_status=413)
    # A 413 would be retried as a plain provider error; with pictures in the request it is not sent again as it was.
    fake, result, made, _ = _picture_turn(env, store, [too_big, step(text="图片没能看到。")], sees=True, monkeypatch=monkeypatch)
    assert len(fake.calls) == 2
    again = fake.calls[1]["messages"]
    assert not any(isinstance(m.get("content"), list) for m in again)
    assert any(m.get("role") == "system" and m["content"] == images.REJECTED for m in again) and result["answer"] == "图片没能看到。"


def test_a_picture_citation_is_marked_as_a_picture(env, store, monkeypatch):
    fake, result, made, _ = _picture_turn(env, store, [step(text="营收 1,234,567 [1]")], sees=True, monkeypatch=monkeypatch)
    assert result["citations"][0]["image"] is True


def test_the_scene_lists_a_picture_sent_now_without_claiming_it_is_attached(store):
    conversation, turn = uuid.uuid4(), uuid.uuid4()
    made = attachments.store(OWNER, "a.png", png())
    text = attachments.store(OWNER, "b.txt", "营收 1".encode())
    attachments.bind(OWNER, [made["id"], text["id"]], conversation, turn)
    lines = attachments.scene_lines(OWNER, conversation, turn)
    assert "a.png（图片，" in lines and "不用再读" not in lines          # only where the picture really is (LEAD) is it said to be attached
    from app.kernel import images
    assert "直接看，不用再用 read_attachment 读" in images.LEAD



def test_a_refusal_after_the_model_already_took_pictures_this_turn_is_not_about_the_pictures():
    from types import SimpleNamespace
    from app.agent_chat_provider import ProviderFailure
    from app.kernel import images
    picture = {"role": "user", "content": [{"type": "text", "text": "x"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}]}
    run = SimpleNamespace(messages=[picture], model=SimpleNamespace(provider="openrouter", model="m", label="m"), audit={})
    images.took(run)
    too_long = ProviderFailure("provider_model_unavailable_or_invalid_request", stage="decision", provider_status=400)
    assert images.refusal_of_pictures(run, too_long) is False
    fresh = SimpleNamespace(messages=[picture], model=SimpleNamespace(provider="openrouter", model="m", label="m"), audit={})
    protocol = ProviderFailure("provider_protocol_incompatible", stage="decision", provider_status=400)
    assert images.refusal_of_pictures(fresh, protocol) is False and images.refusal_of_pictures(fresh, too_long) is True


def test_when_the_step_fails_without_the_pictures_too_they_are_put_back(monkeypatch):
    from types import SimpleNamespace
    from app.agent_chat_provider import ProviderFailure
    from app.kernel import images
    picture = {"role": "user", "content": [{"type": "text", "text": "x"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}]}
    run = SimpleNamespace(messages=[{"role": "user", "content": "问"}, picture], model=SimpleNamespace(provider="x", model="y", label="x/y"), audit={})
    monkeypatch.setattr("app.agent_model_catalog.seeing_models", lambda: [])
    refusal = ProviderFailure("provider_model_unavailable_or_invalid_request", stage="decision", provider_status=400)
    assert asyncio.run(images.refused(run, refusal)) is True and images.count(run.messages) == 0 and run._sees[1] is False
    assert images.restore(run) is True and images.count(run.messages) == 1 and run._sees[1] is None and run.images_off is False
    assert images.restore(run) is False


def test_a_picture_sent_while_the_turn_works_reaches_the_model_after_his_words(store, monkeypatch):
    from types import SimpleNamespace
    from app.kernel import images
    monkeypatch.setattr("app.agent_model_catalog.sees_images", lambda provider, model: True)
    conversation, turn = uuid.uuid4(), str(uuid.uuid4())
    picture = attachments.store(OWNER, "后来发的.png", png())
    note = attachments.store(OWNER, "说明.txt", "补充".encode())
    attachments.bind(OWNER, [picture["id"], note["id"]], conversation, turn)
    run = SimpleNamespace(context=SimpleNamespace(owner_hash=OWNER, conversation_id=str(conversation)), turn_id=str(uuid.uuid4()),
                          model=SimpleNamespace(provider="openrouter", model="m", label="m"), messages=[{"role": "user", "content": "还有这张"}],
                          citations=[], audit={})
    asyncio.run(images.attach_interjected(run, turn))
    assert run.messages[1]["role"] == "system" and "说明.txt" in run.messages[1]["content"]
    assert images.count(run.messages) == 1 and "[1] 后来发的.png" in run.messages[2]["content"][0]["text"]
    assert run.outside_in_prompt is True and run.read_results == 1


def _picture_run(*, pictures=1):
    from types import SimpleNamespace
    part = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}
    message = {"role": "user", "content": [{"type": "text", "text": "x"}, *([part] * pictures)]}
    return SimpleNamespace(messages=[{"role": "user", "content": "问"}, message], model=SimpleNamespace(provider="x", model="y", label="x/y"), audit={})


def test_once_the_step_without_the_pictures_worked_a_later_failure_does_not_rewind_the_turn(monkeypatch):
    from app.agent_chat_provider import ProviderFailure
    from app.kernel import images
    monkeypatch.setattr("app.agent_model_catalog.seeing_models", lambda: [])
    run = _picture_run()
    refusal = ProviderFailure("provider_model_unavailable_or_invalid_request", stage="decision", provider_status=400)
    assert asyncio.run(images.refused(run, refusal)) is True
    images.took(run)                                   # the step without the pictures answered; the turn goes on
    run.messages.append({"role": "tool", "content": "{}"})
    assert images.restore(run) is False and run.messages[-1]["role"] == "tool"


def test_a_picture_added_after_the_model_took_some_may_still_be_what_is_refused():
    from app.agent_chat_provider import ProviderFailure
    from app.kernel import images
    run = _picture_run(pictures=1)
    images.took(run)
    refusal = ProviderFailure("provider_error", stage="decision", provider_status=413)
    assert images.refusal_of_pictures(run, refusal) is False
    run.messages.append(_picture_run(pictures=1).messages[1])          # one more picture, read again
    assert images.refusal_of_pictures(run, refusal) is True


def test_a_picture_the_model_never_saw_does_not_count_as_material_read(store, monkeypatch):
    from types import SimpleNamespace
    from app.kernel import images
    monkeypatch.setattr("app.agent_model_catalog.sees_images", lambda provider, model: False)
    monkeypatch.setattr("app.agent_model_catalog.seeing_models", lambda: ["Haiku 5.5"])
    conversation, turn = uuid.uuid4(), str(uuid.uuid4())
    attachments.bind(OWNER, [attachments.store(OWNER, "a.png", png())["id"]], conversation, turn)
    run = SimpleNamespace(context=SimpleNamespace(owner_hash=OWNER, conversation_id=str(conversation)), turn_id=turn,
                          model=SimpleNamespace(provider="x", model="y", label="x/y"), messages=[{"role": "user", "content": "看图"}],
                          citations=[], audit={}, read_results=0, outside_in_prompt=False)
    asyncio.run(images.attach_turn_images(run, "看图"))
    assert run.read_results == 0 and run.outside_in_prompt is False and "看不了图" in run.messages[1]["content"]


def test_a_stripped_picture_message_no_longer_says_the_pictures_are_below():
    from app.kernel import images
    message = {"role": "user", "content": [{"type": "text", "text": images.LEAD + "\n[1] a.png"},
                                           {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}]}
    text = images.strip([message])[0]["content"]
    assert "已附在下面" not in text and images.STRIPPED_LEAD in text and "[1] a.png" in text
