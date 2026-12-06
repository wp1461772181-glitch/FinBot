"""Past conversations are found by meaning as well as by words; without the embedding the search goes on by words and says so."""
import uuid

import pytest

from app import agent_recall as recall, recall_vectors as rv
from app.agent_chat_models import AgentConversation, AgentConversationRecall, AgentConversationRecallVector
from app.database import Base, SessionLocal, engine

OWNER, OTHER = "o" * 64, "x" * 64
TOPICS = (("电动车", "tsla", "特斯拉", "续航"), ("芯片", "nvda", "英伟达", "gpu"), ("做饭", "菜谱"))


def fake_embed(texts, **_kwargs):
    """A unit vector on the axis of the first topic a text mentions (none: an axis of its own), so meaning is the topic."""
    fake_embed.calls.append(list(texts))
    out = []
    for text in texts:
        axis = next((i for i, words in enumerate(TOPICS) if any(w in text.casefold() for w in words)), 9)
        out.append([1.0 if i == axis else 0.0 for i in range(1024)])
    return out


@pytest.fixture(autouse=True)
def world(monkeypatch, disposable_database):
    import app.main  # noqa: F401  (every table's model)
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        for model in (AgentConversationRecallVector, AgentConversationRecall, AgentConversation):
            db.query(model).delete()
        db.commit()
    fake_embed.calls = []
    monkeypatch.setattr(rv, "_down_until", 0.0)
    monkeypatch.setattr(rv, "_key", lambda *a, **k: "k")
    monkeypatch.setattr(rv, "embed", fake_embed)


def _talk(title, text, owner=OWNER):
    cid = uuid.uuid4()
    with SessionLocal() as db:
        db.add(AgentConversation(id=cid, owner_hash=owner))
        db.flush()
        db.add(AgentConversationRecall(conversation_id=cid, seq=0, owner_hash=owner, title=title, text=text))
        db.commit()
    return str(cid)


def test_a_question_in_other_words_finds_the_conversation_and_each_item_says_how_it_was_found():
    tsla = _talk("TSLA 交付量", "TSLA 三季度交付量怎么看")
    chips = _talk("英伟达", "NVDA 的 GPU 供给")
    info = {}
    found = recall.search(OWNER, "上次聊电动车那次", info=info)
    assert [item["conversation_id"] for item in found] == [tsla] and found[0]["matched_by"] == "意思"      # no shared word with it
    assert info == {"by_meaning": "used"} and "按意思" in recall.retrieval_note(info)
    both = recall.search(OWNER, "NVDA 芯片")
    assert both[0]["conversation_id"] == chips and both[0]["matched_by"] == "字面＋意思" and tsla not in [i["conversation_id"] for i in both]
    assert recall.search(OWNER, "做饭的菜谱") == []                                                        # nothing about it: nothing shown


def test_rows_are_embedded_once_with_the_question_and_again_only_when_their_text_changes():
    cid = _talk("TSLA 交付量", "TSLA 三季度交付量怎么看")
    recall.search(OWNER, "电动车")
    assert len(fake_embed.calls) == 1 and len(fake_embed.calls[0]) == 2          # the question and the one row, in one request
    recall.search(OWNER, "电动车")
    assert len(fake_embed.calls[1]) == 1                                          # the row's vector is kept
    with SessionLocal() as db:
        row = db.get(AgentConversationRecall, (uuid.UUID(cid), 0))
        row.title, row.text = "英伟达", "改聊英伟达的芯片了"
        db.commit()
    assert recall.search(OWNER, "电动车") == [] and len(fake_embed.calls[2]) == 2    # embedded again, and no longer about cars
    assert rv.status(OWNER) == {"rows": 1, "current": 1, "to_embed": 0}


def test_another_owners_conversations_are_neither_embedded_nor_found():
    _talk("TSLA", "TSLA 交付", owner=OTHER)
    assert recall.search(OWNER, "电动车") == []
    assert all("TSLA" not in text for call in fake_embed.calls for text in call)


def test_without_the_embedding_the_search_goes_by_words_and_says_so(monkeypatch):
    tsla = _talk("TSLA 交付量", "TSLA 三季度交付量怎么看")

    def down(texts, **_kwargs):
        raise RuntimeError("embedding_ConnectTimeout")
    monkeypatch.setattr(rv, "embed", down)
    info = {}
    assert [i["conversation_id"] for i in recall.search(OWNER, "TSLA 交付", info=info)] == [tsla]
    assert info["by_meaning"] == "unavailable: embedding_ConnectTimeout" and "只按字面" in recall.retrieval_note(info)
    assert recall.search(OWNER, "电动车") == []
    # the service just failed: the next searches do not wait for it again
    calls = []
    monkeypatch.setattr(rv, "embed", lambda texts, **_k: calls.append(texts) or fake_embed(texts))
    recall.search(OWNER, "TSLA", info=info)
    assert calls == [] and info["by_meaning"] == "unavailable: embedding_recently_failed"
    monkeypatch.setattr(rv, "_down_until", 0.0)
    assert recall.search(OWNER, "电动车", info=info) and info["by_meaning"] == "used" and len(calls) == 1
    monkeypatch.setattr(rv, "_key", lambda *a, **k: None)
    recall.search(OWNER, "TSLA", info=info)
    assert info["by_meaning"] == "unavailable: no_embedding_key"


def test_backfill_embeds_what_is_missing_and_reports_a_failed_batch():
    for i in range(3):
        _talk(f"第{i}次", "TSLA 交付")
    assert rv.status()["to_embed"] == 3
    assert rv.backfill(embedder=fake_embed) == {"embedded": 3, "failed": 0} and rv.status()["to_embed"] == 0
    assert rv.backfill(embedder=fake_embed) == {"embedded": 0, "failed": 0}
    _talk("新的一次", "NVDA 的 GPU 供给")

    def down(_texts):
        raise RuntimeError("embedding_status_429")
    assert rv.backfill(embedder=down) == {"embedded": 0, "failed": 1}


def test_the_probe_shows_the_closest_rows_with_their_cosines_and_embeds_only_the_question():
    _talk("TSLA 交付量", "TSLA 三季度交付量怎么看")
    _talk("英伟达", "NVDA 的 GPU 供给")
    rv.backfill(embedder=fake_embed)
    fake_embed.calls.clear()
    _talk("还没有向量的", "TSLA 续航")
    shown = rv.probe("电动车")
    assert [(row["title"], row["cosine"], row["shown"]) for row in shown] == [("TSLA 交付量", 1.0, True), ("英伟达", 0.0, False)]
    assert fake_embed.calls == [["电动车"]] and rv.status()["to_embed"] == 1


def test_a_missing_vector_table_or_a_failed_write_leaves_the_search_working_by_words(monkeypatch):
    tsla = _talk("TSLA 交付量", "TSLA 三季度交付量怎么看")
    AgentConversationRecallVector.__table__.drop(engine)
    try:
        info = {}
        assert [i["conversation_id"] for i in recall.search(OWNER, "TSLA 交付", info=info)] == [tsla]
        assert info["by_meaning"].startswith("unavailable: vectors_unavailable_")
    finally:
        Base.metadata.create_all(engine)

    def broken(*_args, **_kwargs):
        raise RuntimeError("disk full")
    monkeypatch.setattr(rv, "_store", broken)
    found = recall.search(OWNER, "电动车", info=info)          # the vectors of this search are still used
    assert [i["conversation_id"] for i in found] == [tsla] and info["by_meaning"] == "used"


def test_a_question_with_nothing_to_look_for_gets_the_newest_conversations_and_no_embedding_request():
    tsla = _talk("TSLA 交付量", "TSLA 三季度交付量怎么看")
    for question in ("我们上次聊过什么", "之前说过的", ""):
        info = {}
        assert [i["conversation_id"] for i in recall.search(OWNER, question, info=info)] == [tsla]
        assert info == {"by_meaning": "not_asked"} and "最近" in recall.retrieval_note(info)
    assert fake_embed.calls == []


def test_the_question_is_embedded_without_the_words_that_only_say_remember_when():
    _talk("TSLA 交付量", "TSLA 三季度交付量怎么看")
    assert recall.meaning_query("上次我们聊过电动车的那个") == "电动车的" and recall.meaning_query("上次之前") == "上次之前"
    recall.search(OWNER, "上次我们聊过电动车的那个")
    assert fake_embed.calls[0][0] == "电动车的"


def test_a_row_of_a_few_characters_is_not_compared_by_meaning_but_is_still_found_by_its_words(monkeypatch):
    hello = _talk("你好", "你好")
    monkeypatch.setattr(rv, "embed", lambda texts, **_k: fake_embed.calls.append(list(texts)) or [[1.0] + [0.0] * 1023 for _ in texts])   # everything "alike"
    assert recall.search(OWNER, "电动车") == [] and fake_embed.calls[-1] == ["电动车"]
    assert [i["conversation_id"] for i in recall.search(OWNER, "你好")] == [hello]
    assert rv.status(OWNER) == {"rows": 0, "current": 0, "to_embed": 0}
