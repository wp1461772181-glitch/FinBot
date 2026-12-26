import hashlib
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import research_dossier as dossier
from app.agent_chat_models import (AgentConversation, AgentMessage, AgentResearchQueue, DossierPin, OwnerView, PortfolioTransaction,
                                   ViewAssumption, ViewAssumptionCheck)
from app.database import Base, SessionLocal, engine
from app.models import SecFilingInventory

NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)
SYMBOL = "DOSA"


def _hash(credential: str) -> str:
    return hashlib.sha256(credential.encode()).hexdigest()


@pytest.fixture()
def api(monkeypatch):
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr("app.agent_chat_identity.owner_credential_matches", lambda value: str(value).startswith("owner-"))
    app = FastAPI()
    app.include_router(dossier.router)
    return TestClient(app)


@pytest.fixture()
def owner():
    credential = f"owner-{uuid.uuid4().hex}"
    return {"credential": credential, "hash": _hash(credential), "headers": {"X-Chat-Session": credential}}


@pytest.fixture()
def other():
    credential = f"owner-{uuid.uuid4().hex}"
    return {"credential": credential, "hash": _hash(credential), "headers": {"X-Chat-Session": credential}}


def _chat(owner_hash, turns, **conversation):
    """One conversation with ``turns``: each a list of (role, content, status, tool_calls).  Returns (conversation id, [turn ids])."""
    cid, tids = uuid.uuid4(), []
    with SessionLocal() as db:
        db.add(AgentConversation(id=cid, owner_hash=owner_hash, **conversation))
        db.flush()
        sequence = 0
        for rows in turns:
            tid = uuid.uuid4()
            tids.append(tid)
            for role, content, status, calls in rows:
                sequence += 1
                db.add(AgentMessage(conversation_id=cid, turn_id=tid, sequence=sequence, role=role, content=content, status=status, tool_calls=calls))
        db.commit()
    return cid, tids


def _plain_turn(question="NVDA 还能买吗？", answer="先看估值。"):
    return [("user", question, "complete", None), ("assistant", answer, "complete", None)]


def _pin(api, owner, cid, tid, symbol=SYMBOL):
    return api.post(f"/agent-chat/dossiers/{symbol}/notes", json={"conversation_id": str(cid), "turn_id": str(tid)}, headers=owner["headers"])


def test_owner_only_and_symbol_validation(api, owner):
    assert api.get(f"/agent-chat/dossiers/{SYMBOL}").status_code == 403
    assert api.get(f"/agent-chat/dossiers/{SYMBOL}", headers={"X-Chat-Session": "guest-1"}).status_code == 403
    body = {"conversation_id": str(uuid.uuid4()), "turn_id": str(uuid.uuid4())}
    assert api.post(f"/agent-chat/dossiers/{SYMBOL}/notes", json=body).status_code == 403
    assert api.delete(f"/agent-chat/dossiers/{SYMBOL}/notes/{uuid.uuid4()}").status_code == 403
    for bad in ("AB1", "TOOLONGX", "A%20B", "AAPL..B"):
        assert api.get(f"/agent-chat/dossiers/{bad}", headers=owner["headers"]).status_code == 422
    # a ticker needs no place in any list, and the share-class forms both work
    got = api.get("/agent-chat/dossiers/brk-b", headers=owner["headers"])
    assert got.status_code == 200 and got.json()["symbol"] == "BRK.B"
    assert got.headers["cache-control"] == "no-store"


def test_empty_dossier_shape(owner):
    Base.metadata.create_all(bind=engine)
    out = dossier.collect(owner["hash"], "zzqx")
    assert out["symbol"] == "ZZQX" and out["name"] == "ZZQX"
    assert out["held"] is False and out["watched"] is False
    assert out["views"] == [] and out["filings"] == [] and out["notes"] == [] and out["unavailable"] == []
    assert datetime.fromisoformat(out["as_of"]).tzinfo is not None
    with pytest.raises(ValueError):
        dossier.collect(owner["hash"], "no way")


def test_position_queue_views_checks_and_filings(api, owner, other):
    Base.metadata.create_all(bind=engine)
    old_view, new_view, foreign_view = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    assumption, replaced = uuid.uuid4(), uuid.uuid4()
    with SessionLocal() as db:
        db.add(AgentResearchQueue(owner_hash=owner["hash"], symbols=["AAPL", "dosa"]))
        db.add(PortfolioTransaction(owner_hash=owner["hash"], symbol=SYMBOL, kind="opening", quantity=10, price=5, occurred_on=date(2026, 1, 2)))
        db.add(PortfolioTransaction(owner_hash=other["hash"], symbol="OTHR", kind="opening", quantity=10, price=5, occurred_on=date(2026, 1, 2)))
        db.add_all([
            OwnerView(id=old_view, owner_hash=owner["hash"], symbol=SYMBOL, text="旧看法", quote="旧看法原话", status="superseded",
                      created_at=NOW - timedelta(days=30), ended_at=NOW - timedelta(days=5)),
            OwnerView(id=new_view, owner_hash=owner["hash"], symbol=SYMBOL, text="新看法", quote="新看法原话", status="active", created_at=NOW - timedelta(days=5)),
            OwnerView(id=foreign_view, owner_hash=other["hash"], symbol=SYMBOL, text="别人的看法", quote="别人的原话", status="active", created_at=NOW)])
        db.add_all([
            ViewAssumption(id=assumption, owner_hash=owner["hash"], view_id=new_view, symbol=SYMBOL, ordinal=0, text="毛利率稳定", falsifier="低于 70%", kind="numeric"),
            ViewAssumption(id=replaced, owner_hash=owner["hash"], view_id=old_view, symbol=SYMBOL, ordinal=0, text="旧依据", falsifier="无", kind="textual", status="replaced"),
            ViewAssumption(owner_hash=other["hash"], view_id=foreign_view, symbol=SYMBOL, ordinal=0, text="别人的依据", falsifier="无", kind="textual")])
        db.flush()
        db.add_all([
            ViewAssumptionCheck(owner_hash=owner["hash"], assumption_id=assumption, view_id=new_view, symbol=SYMBOL, accession_number="0001-26-000001",
                                form="10-Q", filed_at=NOW - timedelta(days=60), period_end=date(2026, 6, 30), verdict="holds", judged_by="code",
                                reason="毛利率 74%", created_at=NOW - timedelta(days=60)),
            ViewAssumptionCheck(owner_hash=owner["hash"], assumption_id=assumption, view_id=new_view, symbol=SYMBOL, accession_number="0001-26-000002",
                                form="10-K", filed_at=NOW - timedelta(days=2), verdict="broken", judged_by="model", reason="毛利率 61%",
                                flags=["unmatched_figure", 7, ""], created_at=NOW - timedelta(days=2),
                                evidence={"source_url": "https://www.sec.gov/a", "location": "第 3 页", "quote": "gross margin 61%", "secret": "x"}),
            ViewAssumptionCheck(owner_hash=owner["hash"], assumption_id=assumption, view_id=new_view, symbol=SYMBOL, accession_number="0001-26-000003",
                                form="8-K", verdict="surprising", judged_by="model", reason="?", created_at=NOW - timedelta(days=1),
                                evidence={"source_url": "javascript:alert(1)"})])
        db.add_all([
            SecFilingInventory(symbol=SYMBOL, cik="0000000001", accession_number="0001-26-000010", form="10-K", filed_at=date(2026, 2, 1),
                               primary_document="a.htm", source_url="https://www.sec.gov/10k", source="sec", review_status="pending_review",
                               observed_at=NOW, content_status="not_fetched", content_text="x" * 50),
            SecFilingInventory(symbol=SYMBOL, cik="0000000001", accession_number="0001-26-000011", form="8-K", filed_at=date(2026, 3, 1),
                               primary_document="b.htm", source_url="ftp://bad.example/8k", source="sec", review_status="accepted",
                               observed_at=NOW, content_status="not_fetched"),
            SecFilingInventory(symbol=SYMBOL, cik="0000000001", accession_number="0001-26-000012", form="10-Q", filed_at=date(2026, 4, 1),
                               primary_document="c.htm", source_url="https://www.sec.gov/10q", source="sec", review_status="rejected",
                               observed_at=NOW, content_status="not_fetched")])
        db.commit()
    try:
        out = api.get(f"/agent-chat/dossiers/{SYMBOL}", headers=owner["headers"]).json()
        assert out["held"] is True and out["watched"] is True and out["unavailable"] == []
        assert [v["text"] for v in out["views"]] == ["新看法", "旧看法"]
        assert [v["status"] for v in out["views"]] == ["active", "superseded"] and out["views"][1]["ended_at"] is not None
        current, history = out["views"]
        assert [a["status"] for a in history["assumptions"]] == ["replaced"]
        (item,) = current["assumptions"]
        assert item["text"] == "毛利率稳定" and item["kind"] == "numeric"
        assert [c["accession_number"] for c in item["checks"]] == ["0001-26-000003", "0001-26-000002", "0001-26-000001"]
        unknown, broken, holds = item["checks"]
        assert unknown["verdict"] == "unknown" and unknown["evidence"] == {} and unknown["flags"] == []
        assert broken["verdict"] == "broken" and broken["flags"] == ["unmatched_figure"] and broken["judged_by"] == "model"
        assert broken["evidence"] == {"source_url": "https://www.sec.gov/a", "location": "第 3 页", "quote": "gross margin 61%"}
        assert holds["period_end"] == "2026-06-30" and holds["flags"] == []
        # newest filing first, a rejected one left out, an unsafe link dropped (the filing stays)
        assert [f["accession_number"] for f in out["filings"]] == ["0001-26-000011", "0001-26-000010"]
        assert out["filings"][0]["source_url"] is None and out["filings"][1]["source_url"] == "https://www.sec.gov/10k"
        assert out["filings"][1]["title"] == "10-K 年报" and out["filings"][1]["filed_at"] == "2026-02-01"
        assert "别人" not in str(out)
        mine = api.get(f"/agent-chat/dossiers/{SYMBOL}", headers=other["headers"]).json()
        assert [v["text"] for v in mine["views"]] == ["别人的看法"] and mine["held"] is False and mine["watched"] is False
    finally:
        with SessionLocal() as db:
            db.query(SecFilingInventory).filter(SecFilingInventory.symbol == SYMBOL).delete()
            db.commit()


def test_a_failing_section_is_named_and_the_rest_answer(owner, monkeypatch):
    def broken(db, owner_hash, symbol):
        raise RuntimeError("boom")
    monkeypatch.setattr(dossier, "_filings", broken)
    out = dossier.collect(owner["hash"], SYMBOL)
    assert out["unavailable"] == ["filings"] and out["filings"] == [] and out["views"] == []


def test_pin_note_flow(api, owner, other):
    long_answer = "答" * (dossier.ANSWER_CHARS + 50)
    tool_turn = [("user", "问一", "complete", None), ("assistant", "", "complete", {"calls": [{"id": "c1"}]}),
                 ("tool", "TOOL TRACE", "complete", None), ("assistant", "最终回答", "complete", None)]
    cid, (plain, long_one, traced, running, failed) = _chat(owner["hash"], [
        _plain_turn("问题甲", "回答甲"), _plain_turn("问题乙", long_answer), tool_turn,
        [("user", "还在跑", "complete", None), ("assistant", "", "complete", {"calls": [{"id": "c2"}]})],
        [("user", "失败", "complete", None), ("assistant", "半截", "failed", None)]])
    first = _pin(api, owner, cid, plain)
    assert first.status_code == 200 and first.json()["saved"] is True
    again = _pin(api, owner, cid, plain)
    assert again.json() == first.json()
    assert _pin(api, owner, cid, long_one).status_code == 200
    assert _pin(api, owner, cid, traced).status_code == 200
    for refused in (running, failed, uuid.uuid4()):
        assert _pin(api, owner, cid, refused).status_code == 404
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(DossierPin).where(DossierPin.owner_hash == owner["hash"])) == 3

    notes = api.get(f"/agent-chat/dossiers/{SYMBOL}", headers=owner["headers"]).json()["notes"]
    assert [n["turn_id"] for n in notes] == [str(traced), str(long_one), str(plain)]      # newest pin first
    by_turn = {n["turn_id"]: n for n in notes}
    assert by_turn[str(plain)]["question"] == "问题甲" and by_turn[str(plain)]["answer"] == "回答甲"
    assert by_turn[str(plain)]["conversation_id"] == str(cid) and by_turn[str(plain)]["bot_id"] is None
    assert by_turn[str(traced)]["question"] == "问一" and by_turn[str(traced)]["answer"] == "最终回答"
    assert "TOOL TRACE" not in str(notes)
    cut = by_turn[str(long_one)]["answer"]
    assert len(cut) == dossier.ANSWER_CHARS and cut.endswith("…")
    # another symbol's dossier does not show them
    assert api.get("/agent-chat/dossiers/OTHR", headers=owner["headers"]).json()["notes"] == []


def test_pins_are_owner_scoped_and_hidden_when_the_chat_is(api, owner, other):
    cid, (turn,) = _chat(owner["hash"], [_plain_turn()])
    # someone else's conversation cannot be pinned, and an unknown one looks the same
    assert _pin(api, other, cid, turn).status_code == 404
    note = _pin(api, owner, cid, turn).json()["id"]
    assert api.get(f"/agent-chat/dossiers/{SYMBOL}", headers=other["headers"]).json()["notes"] == []
    # another owner can neither unpin it nor unpin it through another symbol
    assert api.delete(f"/agent-chat/dossiers/{SYMBOL}/notes/{note}", headers=other["headers"]).json() == {"removed": False}
    assert api.delete(f"/agent-chat/dossiers/OTHR/notes/{note}", headers=owner["headers"]).json() == {"removed": False}
    assert api.delete(f"/agent-chat/dossiers/{SYMBOL}/notes/not-an-id", headers=owner["headers"]).status_code == 422

    def notes():
        return api.get(f"/agent-chat/dossiers/{SYMBOL}", headers=owner["headers"]).json()["notes"]
    assert len(notes()) == 1
    with SessionLocal() as db:           # archived: hidden, then back when restored (the pin itself stays)
        db.get(AgentConversation, cid).archived_at = NOW
        db.commit()
    assert notes() == []
    with SessionLocal() as db:
        row = db.get(AgentConversation, cid)
        row.archived_at, row.origin = None, "ruler"
        db.commit()
    assert notes() == []
    assert _pin(api, owner, cid, turn).status_code == 404
    with SessionLocal() as db:
        db.get(AgentConversation, cid).origin = None
        db.commit()
    assert len(notes()) == 1

    assert api.delete(f"/agent-chat/dossiers/{SYMBOL}/notes/{note}", headers=owner["headers"]).json() == {"removed": True}
    assert api.delete(f"/agent-chat/dossiers/{SYMBOL}/notes/{note}", headers=owner["headers"]).json() == {"removed": False}
    assert notes() == []
    with SessionLocal() as db:           # unpinning leaves the chat alone
        assert db.get(AgentConversation, cid) is not None
        assert db.scalar(select(func.count()).select_from(AgentMessage).where(AgentMessage.conversation_id == cid)) == 2


def test_pin_per_company_is_capped(api, owner, monkeypatch):
    monkeypatch.setattr(dossier, "MAX_PINS", 2)
    cid, turns = _chat(owner["hash"], [_plain_turn(), _plain_turn(), _plain_turn()])
    assert _pin(api, owner, cid, turns[0]).status_code == 200
    assert _pin(api, owner, cid, turns[1]).status_code == 200
    assert _pin(api, owner, cid, turns[2]).status_code == 409
    assert _pin(api, owner, cid, turns[0]).status_code == 200      # a rerun of an existing pin is not a new one


def test_pin_cap_counts_only_pins_that_show(api, owner, monkeypatch):
    monkeypatch.setattr(dossier, "MAX_PINS", 2)
    old, old_turns = _chat(owner["hash"], [_plain_turn(), _plain_turn()], archived_at=NOW)
    ruler, ruler_turns = _chat(owner["hash"], [_plain_turn()], origin="ruler")
    live, live_turns = _chat(owner["hash"], [_plain_turn(), _plain_turn(), _plain_turn()])
    with SessionLocal() as db:        # old pins: two archived, one ruler, one whose turn no longer exists
        db.add_all([DossierPin(owner_hash=owner["hash"], symbol=SYMBOL, conversation_id=cid, turn_id=tid, created_at=NOW + timedelta(minutes=i))
                    for i, (cid, tid) in enumerate([(old, old_turns[0]), (old, old_turns[1]), (ruler, ruler_turns[0]), (live, uuid.uuid4())])])
        db.commit()
    assert _pin(api, owner, live, live_turns[0]).status_code == 200
    assert _pin(api, owner, live, live_turns[1]).status_code == 200
    assert _pin(api, owner, live, live_turns[2]).status_code == 409      # two shown pins are the limit
    assert _pin(api, owner, live, live_turns[0]).status_code == 200
    notes = api.get(f"/agent-chat/dossiers/{SYMBOL}", headers=owner["headers"]).json()["notes"]
    assert sorted(n["turn_id"] for n in notes) == sorted([str(live_turns[0]), str(live_turns[1])])
    with SessionLocal() as db:        # nothing was deleted
        assert db.scalar(select(func.count()).select_from(DossierPin).where(DossierPin.owner_hash == owner["hash"])) == 6


def test_notes_skip_hidden_and_missing_pins_before_the_limit(api, owner, monkeypatch):
    monkeypatch.setattr(dossier, "MAX_NOTES", 2)
    old, old_turns = _chat(owner["hash"], [_plain_turn()], archived_at=NOW)
    live, live_turns = _chat(owner["hash"], [_plain_turn("问一", "答一"), _plain_turn("问二", "答二")])
    with SessionLocal() as db:        # the newest pins are the ones that show nothing
        db.add_all([DossierPin(owner_hash=owner["hash"], symbol=SYMBOL, conversation_id=old, turn_id=old_turns[0], created_at=NOW + timedelta(hours=3)),
                    DossierPin(owner_hash=owner["hash"], symbol=SYMBOL, conversation_id=live, turn_id=uuid.uuid4(), created_at=NOW + timedelta(hours=2)),
                    DossierPin(owner_hash=owner["hash"], symbol=SYMBOL, conversation_id=live, turn_id=live_turns[0], created_at=NOW),
                    DossierPin(owner_hash=owner["hash"], symbol=SYMBOL, conversation_id=live, turn_id=live_turns[1], created_at=NOW - timedelta(hours=1))])
        db.commit()
    notes = api.get(f"/agent-chat/dossiers/{SYMBOL}", headers=owner["headers"]).json()["notes"]
    assert sorted(n["answer"] for n in notes) == ["答一", "答二"]


def _answered_at(cid, turn_id, when):
    """Set the creation time of the final answer of a turn (the original answer time, which a pin must not replace)."""
    with SessionLocal() as db:
        row = db.scalars(select(AgentMessage).where(AgentMessage.conversation_id == cid, AgentMessage.turn_id == turn_id,
                                                    AgentMessage.role == "assistant")).one()
        row.created_at = when
        db.commit()


def test_notes_carry_the_original_answer_time_and_sort_by_it(api, owner):
    cid, (old, new, middle) = _chat(owner["hash"], [_plain_turn("旧问", "旧答"), _plain_turn("新问", "新答"), _plain_turn("中问", "中答")])
    answered = {old: NOW - timedelta(days=40), new: NOW - timedelta(days=1), middle: NOW - timedelta(days=10)}
    for turn_id, when in answered.items():
        _answered_at(cid, turn_id, when)
    for turn_id in (new, old, middle):          # pinned in an order that differs from the answer order
        assert _pin(api, owner, cid, turn_id).status_code == 200
    notes = api.get(f"/agent-chat/dossiers/{SYMBOL}", headers=owner["headers"]).json()["notes"]
    assert [n["turn_id"] for n in notes] == [str(new), str(middle), str(old)]      # newest original answer first
    with SessionLocal() as db:
        pinned_at = {str(p.turn_id): p.created_at for p in db.scalars(select(DossierPin).where(DossierPin.owner_hash == owner["hash"]))}
    for note in notes:
        at = datetime.fromisoformat(note["at"])
        assert at == answered[uuid.UUID(note["turn_id"])]
        assert at != pinned_at[note["turn_id"]]


def test_a_late_check_of_an_older_filing_does_not_override_the_current_verdict(api, owner):
    Base.metadata.create_all(bind=engine)
    view, assumption = uuid.uuid4(), uuid.uuid4()
    with SessionLocal() as db:
        db.add(OwnerView(id=view, owner_hash=owner["hash"], symbol=SYMBOL, text="看法", quote="原话", status="active", created_at=NOW - timedelta(days=90)))
        db.add(ViewAssumption(id=assumption, owner_hash=owner["hash"], view_id=view, symbol=SYMBOL, ordinal=0, text="依据", falsifier="否", kind="textual"))
        db.flush()

        def check(accession, verdict, filed_at, created_at):
            return ViewAssumptionCheck(owner_hash=owner["hash"], assumption_id=assumption, view_id=view, symbol=SYMBOL, accession_number=accession,
                                       form="10-Q", filed_at=filed_at, verdict=verdict, judged_by="code", reason="r", created_at=created_at)
        db.add_all([
            check("late-old", "holds", NOW - timedelta(days=60), NOW - timedelta(hours=1)),                      # judged last, filed long ago
            check("current", "broken", NOW - timedelta(days=2), NOW - timedelta(days=2)),
            check("same-filing-later-check", "unknown", NOW - timedelta(days=2), NOW - timedelta(days=2) + timedelta(hours=1)),
            check("no-filing-time", "holds", None, NOW - timedelta(days=1))])      # falls back to its own time
        db.commit()
    out = api.get(f"/agent-chat/dossiers/{SYMBOL}", headers=owner["headers"]).json()
    (item,) = out["views"][0]["assumptions"]
    assert [c["accession_number"] for c in item["checks"]] == ["no-filing-time", "same-filing-later-check", "current", "late-old"]
    assert item["checks"][2]["verdict"] == "broken"


def test_every_pin_can_be_shown(api, owner):
    assert dossier.MAX_PINS == dossier.MAX_NOTES
    cid, turns = _chat(owner["hash"], [_plain_turn(f"问{i}", f"答{i}") for i in range(dossier.MAX_NOTES + 1)])
    for turn_id in turns[:-1]:
        assert _pin(api, owner, cid, turn_id).status_code == 200
    assert _pin(api, owner, cid, turns[-1]).status_code == 409
    notes = api.get(f"/agent-chat/dossiers/{SYMBOL}", headers=owner["headers"]).json()["notes"]
    assert {n["turn_id"] for n in notes} == {str(t) for t in turns[:-1]}
