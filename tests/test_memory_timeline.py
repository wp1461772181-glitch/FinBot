"""``memory_timeline.annotate``: dated hints for recalled hits, from real links only.  Disposable Postgres; no network, no model."""
import uuid
from datetime import UTC, datetime

import pytest

from app import memory_events, memory_timeline, owner_views
from app.agent_chat_models import AgentConversation, AgentMessage, AgentProfileItem, MemoryEvent, OwnerView
from app.agent_chat_store import owner_hash
from app.database import Base, SessionLocal, engine
from app.memory_timeline import TIMELINE_MAX_CHARS, annotate

OWNER = owner_hash("timeline-owner")
OTHER = owner_hash("timeline-other")
DAY1 = datetime(2026, 11, 3, 9, 0, tzinfo=UTC)
DAY2 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
BOT_A, BOT_B = uuid.uuid4(), uuid.uuid4()
OLD_WORDS, NEW_WORDS = "旧的看好理由", "新的谨慎理由"
QUOTE = "我觉得这家公司值得长期拿着"


def new_id() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def world(disposable_database):
    Base.metadata.create_all(engine, tables=[AgentConversation.__table__, AgentMessage.__table__, OwnerView.__table__, AgentProfileItem.__table__,
                                             MemoryEvent.__table__])
    wipe()
    yield
    wipe()


def wipe():
    with SessionLocal() as db:
        for model in (MemoryEvent, AgentProfileItem, OwnerView, AgentMessage, AgentConversation):
            db.query(model).delete()
        db.commit()


def conversation(owner=OWNER, bot_id=None, **kwargs) -> str:
    cid = uuid.uuid4()
    with SessionLocal() as db:
        db.add(AgentConversation(id=cid, owner_hash=owner, bot_id=bot_id, **kwargs))
        db.commit()
    return str(cid)


def message(cid: str, turn: str | None = None, role="user", sequence=1) -> tuple[str, str]:
    """One message; returns (message id, turn id)."""
    mid, turn = uuid.uuid4(), turn or new_id()
    with SessionLocal() as db:
        db.add(AgentMessage(id=mid, conversation_id=uuid.UUID(cid), turn_id=uuid.UUID(turn), sequence=sequence, role=role, content="x"))
        db.commit()
    return str(mid), turn


def view(cid, mid, turn, symbol, at, text=OLD_WORDS) -> dict:
    return owner_views.record(OWNER, symbol, text, QUOTE, source_message_id=mid, conversation_id=cid, turn_id=turn, at=at)["view"]


def item(text, mid=None, *, status="active", origin="explicit", at=DAY1, archived_at=None, bot_id=None) -> str:
    row = AgentProfileItem(owner_hash=OWNER, kind="preference", text=text, origin=origin, quote=text, source_message_id=uuid.UUID(mid) if mid else None,
                           status=status, created_at=at, archived_at=archived_at, bot_id=bot_id)
    with SessionLocal() as db:
        db.add(row)
        db.commit()
        return str(row.id)


def replaced_by(old: str, new: str, at=DAY2) -> None:
    with SessionLocal() as db:
        memory_events.log(db, OWNER, target="profile", item_id=old, action="archived", by=None, at=at, reason=memory_events.REPLACED,
                          basis={"by_item": uuid.UUID(new)})
        db.commit()


def hit(cid, turn, date="2026-11-03", role="user") -> dict:
    return {"conversation_id": cid, "turn_id": turn, "bot_id": "", "bot_name": "", "role": role, "sequence": 1, "date": date,
            "snippet": "片段", "saved_sources": [], "matched_by": "keyword"}


def line(hits, index=0, **kwargs) -> str | None:
    return annotate(OWNER, hits, **kwargs)[index].get("timeline")


def test_unlinked_hit_gets_its_date_and_who_said_it(world):
    cid = conversation()
    _, turn = message(cid)
    user, bot = line([hit(cid, turn)]), line([hit(cid, turn, role="assistant")])
    assert user.startswith("2026-11-03 你当时说的话，只代表当时的说法") and "看法" not in user
    assert "助手当时的回答" in bot


def test_hits_keep_order_and_the_input_is_not_changed(world):
    cid = conversation()
    hits = [hit(cid, message(cid)[1], "2026-12-01"), hit(cid, message(cid)[1], "2026-11-03"), hit(cid, message(cid)[1], "2026-11-20")]
    out = annotate(OWNER, hits)
    assert [h["turn_id"] for h in out] == [h["turn_id"] for h in hits]
    assert all("timeline" not in h for h in hits)
    assert "本批里最新的一条" in out[0]["timeline"] and "本批里最早的一条" in out[1]["timeline"]
    assert "本批里" not in out[2]["timeline"]
    assert "本批里" not in annotate(OWNER, hits[:1])[0]["timeline"]


def test_superseded_view_names_its_successor_by_the_event_link(world):
    cid = conversation()
    (m1, t1), (m2, t2) = message(cid), message(cid)
    view(cid, m1, t1, "NVDA", DAY1)
    view(cid, m2, t2, "NVDA", DAY2, NEW_WORDS)
    old, current = annotate(OWNER, [hit(cid, t1), hit(cid, t2, "2026-12-01")])
    assert "2026-12-01已被新看法（2026-12-01）取代，该新看法现行" in old["timeline"]
    assert "现在仍有效" in current["timeline"] and "取代" not in current["timeline"]
    assert OLD_WORDS not in old["timeline"] and NEW_WORDS not in current["timeline"]


def test_succession_still_found_when_the_events_cannot_be_read(world, monkeypatch):
    cid = conversation()
    (m1, t1), (m2, t2) = message(cid), message(cid)
    view(cid, m1, t1, "NVDA", DAY1)
    view(cid, m2, t2, "NVDA", DAY2, NEW_WORDS)
    monkeypatch.setattr(memory_timeline, "MemoryEvent", None)
    assert "已被新看法（2026-12-01）取代，该新看法现行" in line([hit(cid, t1)])


def test_a_view_is_linked_by_its_turn_even_without_a_source_message(world):
    cid = conversation()
    _, turn = message(cid)
    view(cid, None, turn, "NVDA", DAY1)
    assert "现在仍有效" in line([hit(cid, turn)])


def test_dropped_and_archived_views_are_not_current(world):
    cid = conversation()
    (m1, t1), (m2, t2) = message(cid), message(cid)
    view(cid, m1, t1, "AAPL", DAY1)
    view(cid, m2, t2, "TSLA", DAY1)
    owner_views.drop(OWNER, "AAPL", at=DAY2)
    owner_views.archive(OWNER, view_id_of("TSLA"), "stale", at=DAY2)
    dropped, archived = annotate(OWNER, [hit(cid, t1), hit(cid, t2)])
    assert "2026-12-01已撤回，不再是当前内容" in dropped["timeline"]
    assert "2026-12-01已归档，不再是当前内容" in archived["timeline"]
    assert "取代" not in dropped["timeline"] + archived["timeline"] and "stale" not in archived["timeline"]


def view_id_of(symbol: str) -> str:
    with SessionLocal() as db:
        return str(db.query(OwnerView).filter(OwnerView.owner_hash == OWNER, OwnerView.symbol == symbol).one().id)


def test_profile_item_replaced_by_an_explicit_link(world):
    cid = conversation()
    (m1, t1), (m2, t2) = message(cid), message(cid)
    old = item("旧偏好", m1, status="archived", archived_at=DAY2)
    new = item("新偏好", m2, at=DAY2)
    replaced_by(old, new)
    out = annotate(OWNER, [hit(cid, t1), hit(cid, t2, "2026-12-01")])
    assert "当时记下的偏好，2026-12-01已被新条目（2026-12-01）取代，该新条目现行" in out[0]["timeline"]
    assert "当时记下的偏好，现在仍有效" in out[1]["timeline"]
    assert "旧偏好" not in out[0]["timeline"]


def test_same_topic_without_a_link_is_not_a_replacement(world):
    cid = conversation()
    (m1, t1), (m2, _) = message(cid), message(cid)
    item("旧偏好", m1, status="archived", archived_at=DAY2)       # archived by the cap, no event naming a successor
    item("同类偏好", m2, at=DAY2)
    text = line([hit(cid, t1)])
    assert "已归档，不再是当前内容" in text and "取代" not in text and "2026-12-01（" not in text


def test_unconfirmed_guesses_are_marked(world):
    cid = conversation()
    (m1, t1), (m2, t2), (m3, t3) = message(cid), message(cid), message(cid)
    item("推测一", m1, status="proposed", origin="pattern")
    item("推测二", m2, origin="inferred")
    item("明说的", m3)
    proposed, inferred, said = annotate(OWNER, [hit(cid, t1), hit(cid, t2), hit(cid, t3)])
    assert "只是推测，未经你确认" in proposed["timeline"]
    assert "现在仍有效，但属推测，未经你确认" in inferred["timeline"]
    assert "未经你确认" not in said["timeline"]


def test_a_successor_outside_the_scope_is_not_mentioned(world):
    ca, cb = conversation(bot_id=BOT_A), conversation(bot_id=BOT_B)
    (m1, t1), (m2, _) = message(ca), message(cb)
    view(ca, m1, t1, "NVDA", DAY1)
    view(cb, m2, new_id(), "NVDA", DAY2, NEW_WORDS)
    specialist = line([hit(ca, t1)], bot_ids=[str(BOT_A)])
    assert "已被新看法取代" in specialist and "2026-12-01（" not in specialist and "新看法现行" not in specialist and "（2026-12-01）" not in specialist
    assert "（2026-12-01）取代，该新看法现行" in line([hit(ca, t1)])      # the default bot sees all of the owner's


def test_a_profile_successor_of_another_layer_is_not_mentioned(world):
    cid = conversation(bot_id=BOT_A)
    (m1, t1), (m2, _) = message(cid), message(conversation(bot_id=BOT_B))
    old = item("旧偏好", m1, status="archived", archived_at=DAY2, bot_id=BOT_A)
    new = item("别处偏好", m2, at=DAY2, bot_id=BOT_B)
    replaced_by(old, new)
    text = line([hit(cid, t1)], bot_ids=[str(BOT_A)])
    assert "已归档，不再是当前内容" in text and "取代" not in text


def test_nothing_is_added_outside_the_owners_listed_conversations(world):
    mine, theirs = conversation(bot_id=BOT_A), conversation(OTHER, bot_id=BOT_A)
    archived, ruler = conversation(archived_at=DAY1), conversation(origin="ruler")
    turns = {name: message(cid)[1] for name, cid in (("mine", mine), ("theirs", theirs), ("archived", archived), ("ruler", ruler))}
    hits = [hit(mine, turns["mine"]), hit(theirs, turns["theirs"]), hit(archived, turns["archived"]), hit(ruler, turns["ruler"]),
            hit("not-an-id", "nor-this"), hit(mine, "")]
    out = annotate(OWNER, hits)
    assert [bool(h.get("timeline")) for h in out] == [True, False, False, False, False, True]
    assert all("timeline" not in h for h in annotate(OWNER, hits[:1], bot_ids=[str(BOT_B)]))
    assert all("timeline" not in h for h in annotate(OWNER, hits[:1], bot_ids=[]))
    assert all("timeline" not in h for h in annotate(OTHER, hits[:1]))
    assert annotate(OWNER, []) == []


def test_a_view_of_another_owner_is_never_a_fact_of_a_hit(world):
    cid = conversation()
    m, turn = message(cid)
    owner_views.record(OTHER, "NVDA", OLD_WORDS, QUOTE, source_message_id=m, conversation_id=cid, turn_id=turn, at=DAY1)
    assert "看法" not in line([hit(cid, turn)])


def test_the_line_is_capped(world):
    cid = conversation()
    m, turn = message(cid)
    for n in range(8):
        item(f"偏好{n}", m)
    for symbol in ("NVDA", "AAPL", "TSLA", "MSFT"):
        view(cid, m, turn, symbol, DAY1)
    text = line([hit(cid, turn)])
    assert len(text) <= TIMELINE_MAX_CHARS and text.count("当时记下的") <= memory_timeline.FACTS_PER_HIT


def test_helpers():
    assert memory_timeline._day(datetime(2026, 1, 2, 23, 0)) == "2026-01-02"
    assert memory_timeline._day(None) is None
    assert len(memory_timeline._cap("字" * 500)) == TIMELINE_MAX_CHARS and memory_timeline._cap("短") == "短"
    marks = memory_timeline._order_marks([{"date": "2026-01-02"}, {"date": "2026-01-01"}, {"date": "bad"}])
    assert marks == {0: "本批里最新的一条", 1: "本批里最早的一条"}
    assert memory_timeline._order_marks([{"date": "2026-01-02"}, {"date": "2026-01-02"}]) == {}
