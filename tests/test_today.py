"""The 「今天」 snapshot (app/today.py): owner only, read only, owners kept apart, a 7-day window, deduplicated and capped,
and ``unavailable`` told apart from an empty answer."""
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app import today
from app.agent_chat_models import (AgentBot, AgentConversation, AgentInboxItem, AgentMessage, AgentResearchQueue, DossierPin,
                                   OwnerView, PortfolioTransaction, ViewAssumption, ViewAssumptionCheck)
from app.attachments import Attachment
from app.database import Base, SessionLocal, engine
from app.models import SecFilingInventory

OWNER = "a" * 64
OTHER = "b" * 64
NOW = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
MODELS = [AgentConversation, AgentMessage, AgentBot, AgentResearchQueue, AgentInboxItem, PortfolioTransaction, OwnerView,
          ViewAssumption, ViewAssumptionCheck, SecFilingInventory, Attachment, DossierPin]


def _clear():
    with SessionLocal() as db:
        for model in (DossierPin, AgentMessage, AgentConversation,
                      *[m for m in MODELS if m not in (DossierPin, AgentMessage, AgentConversation)]):
            db.query(model).delete()
        db.commit()


@pytest.fixture
def tables(disposable_database):
    from app.earnings_calendar import EarningsCalendar
    from app.models import MarketPrice

    Base.metadata.create_all(
        engine,
        tables=[m.__table__ for m in MODELS] + [MarketPrice.__table__, EarningsCalendar.__table__],
    )
    _clear()
    yield
    _clear()


def put(*rows):
    with SessionLocal() as db:
        db.add_all(rows)
        db.commit()


def holding(owner, symbol, shares=10):
    return PortfolioTransaction(owner_hash=owner, symbol=symbol, kind="opening", quantity=shares, price=10,
                                occurred_on=date(2026, 1, 2))


def inbox(owner, kind, title, *, section="brief", status="unread", age_days=1, key=None, body="", sources=None, payload=None):
    return AgentInboxItem(owner_hash=owner, section=section, kind=kind, title=title, body=body, sources=sources or [],
                          payload=payload or {}, dedupe_key=key or f"{kind}:{uuid.uuid4()}", status=status,
                          created_at=NOW - timedelta(days=age_days))


def filing(symbol, accession, form, filed, url="https://www.sec.gov/Archives/x.htm", review="pending_review"):
    return SecFilingInventory(symbol=symbol, cik="0000320193", accession_number=accession, form=form, filed_at=filed,
                              primary_document="x.htm", source_url=url, source="sec", review_status=review,
                              observed_at=NOW - timedelta(days=1), content_status="not_fetched", content_excerpt="X" * 5000)


def test_companies_union_held_first_and_counts_by_owner(tables):
    put(holding(OWNER, "AAPL"), holding(OWNER, "MSFT"),
        PortfolioTransaction(owner_hash=OWNER, symbol="MSFT", kind="sell", quantity=10, price=11, occurred_on=date(2026, 2, 1)),
        AgentResearchQueue(owner_hash=OWNER, symbols=["nvda", "AAPL", "not a symbol!", "NVDA"]),
        OwnerView(owner_hash=OWNER, symbol="TSLA", text="长期看好", quote="q", status="active"),
        OwnerView(owner_hash=OWNER, symbol="NVDA", text="旧看法", quote="q", status="superseded"),
        holding(OTHER, "ZZZ"), AgentResearchQueue(owner_hash=OTHER, symbols=["ZZZ"]),
        OwnerView(owner_hash=OTHER, symbol="ZZZ", text="别人的", quote="q", status="active"))
    result = today.collect(OWNER, NOW)
    assert [(c["symbol"], c["held"], c["watched"], c["view"]) for c in result["companies"]] == [
        ("AAPL", True, True, None), ("NVDA", False, True, None), ("TSLA", False, False, "长期看好")]
    assert all(c["name"] for c in result["companies"])
    assert result["counts"] == {"holdings": 1, "watching": 2, "views": 1, "pending": 0}
    assert result["as_of"] == NOW.isoformat() and result["unavailable"] == []


def test_an_owner_with_nothing_gets_empty_lists_and_nothing_unavailable(tables):
    put(holding(OTHER, "ZZZ"), inbox(OTHER, "news", "ZZZ 新闻线索"))
    assert today.collect(OWNER, NOW) == {
        "as_of": NOW.isoformat(), "counts": {"holdings": 0, "watching": 0, "views": 0, "pending": 0}, "companies": [],
        "highlights": [], "recent": [], "unavailable": []}


def test_highlights_are_ranked_deduplicated_and_filtered_without_writing(tables):
    view = OwnerView(id=uuid.uuid4(), owner_hash=OWNER, symbol="AAPL", text="服务收入继续增长", quote="q", status="active")
    broken, held_up = uuid.uuid4(), uuid.uuid4()
    first = dict(owner_hash=OWNER, view_id=view.id, symbol="AAPL", kind="textual", falsifier="f")
    put(holding(OWNER, "AAPL"), AgentResearchQueue(owner_hash=OWNER, symbols=["NVDA"]), view,
        ViewAssumption(id=broken, text="服务收入增速不低于 10%", **first), ViewAssumption(id=held_up, text="毛利率稳定", **first),
        ViewAssumptionCheck(owner_hash=OWNER, assumption_id=broken, view_id=view.id, symbol="AAPL", accession_number="A-1",
                            form="10-Q", filed_at=NOW - timedelta(days=1), verdict="broken", judged_by="code",
                            reason="服务收入同比增长 6%", created_at=NOW - timedelta(days=1)),
        ViewAssumptionCheck(owner_hash=OWNER, assumption_id=held_up, view_id=view.id, symbol="AAPL", accession_number="A-1",
                            verdict="broken", judged_by="code", reason="旧结论", created_at=NOW - timedelta(days=3)),
        ViewAssumptionCheck(owner_hash=OWNER, assumption_id=held_up, view_id=view.id, symbol="AAPL", accession_number="A-2",
                            verdict="holds", judged_by="code", reason="已恢复", created_at=NOW - timedelta(days=2)),
        # filings: the 10-Q is already an inbox alert; the 8-K has a bad link; old, rejected and foreign ones stay out
        filing("AAPL", "0000320193-26-000001", "10-Q", date(2026, 12, 24)),
        filing("AAPL", "0000320193-26-000002", "8-K", date(2026, 12, 23), url="javascript:alert(1)"),
        filing("AAPL", "0000320193-26-000003", "8-K", date(2026, 12, 25), review="rejected"),
        filing("NVDA", "0001045810-26-000009", "8-K", date(2026, 12, 10)),
        filing("ZZZ", "0000000001-26-000001", "8-K", date(2026, 12, 25)),
        inbox(OWNER, "filing", "AAPL 新申报 10-Q", key="filing:0000320193:0000320193-26-000001", age_days=1),
        inbox(OWNER, "news", "NVDA 新闻线索", body="路透：英伟达 [1]", sources=[{"url": "https://example.com/n"}], age_days=2),
        inbox(OWNER, "news", "NVDA 旧线索", age_days=10),
        inbox(OWNER, "price", "NVDA 跌破 100", status="read"),
        inbox(OWNER, "task_brief", "晨报", body="## 要点\n**AAPL** 平稳 [1]", age_days=0),
        inbox(OWNER, "action", "记一笔买入", section="confirm", age_days=30),
        inbox(OWNER, "action", "过期的", section="confirm", payload={"expires_at": (NOW - timedelta(hours=1)).isoformat()}),
        inbox(OWNER, "action", "已跳过", section="confirm", status="dismissed"),
        inbox(OTHER, "action", "别人的确认", section="confirm"), inbox(OTHER, "news", "ZZZ 新闻线索"))
    with SessionLocal() as db:
        before = [(i.id, i.status) for i in db.query(AgentInboxItem).order_by(AgentInboxItem.id)]
    result = today.collect(OWNER, NOW)
    items = result["highlights"]
    assert [h["kind"] for h in items] == ["thesis", "confirm", "filing", "filing", "alert", "task"]
    assert items[0]["title"].startswith("AAPL") and "6%" in items[0]["detail"] and items[0]["at"] == (NOW - timedelta(days=1)).isoformat()
    assert items[1]["title"] == "记一笔买入" and result["counts"]["pending"] == 1
    assert (items[2]["symbol"], items[2]["title"]) == ("AAPL", "AAPL 新申报 10-Q")
    bad = items[3]
    assert bad["id"] == "filing:0000320193-26-000002" and bad["source_url"] is None and bad["at"] == "2026-12-23T00:00:00+00:00"
    assert items[4]["source_url"] == "https://example.com/n" and "[1]" not in items[4]["detail"]
    assert items[5]["detail"] == "要点 AAPL 平稳"
    assert not {h["id"] for h in items} & {"filing:0000320193-26-000001", "filing:0000320193-26-000003", "filing:0000000001-26-000001"}
    with SessionLocal() as db:
        assert [(i.id, i.status) for i in db.query(AgentInboxItem).order_by(AgentInboxItem.id)] == before


def test_highlights_are_capped_at_twelve_without_repeats(tables):
    put(*[inbox(OWNER, "news", f"NVDA 线索 {n}", age_days=n / 10) for n in range(14)],
        inbox(OWNER, "news", "NVDA 线索 0", age_days=0.05))
    items = today.collect(OWNER, NOW)["highlights"]
    assert len(items) == 12
    assert len({h["id"] for h in items}) == 12 and len({h["title"] for h in items}) == 12


def test_a_failing_source_is_unavailable_not_empty(tables, monkeypatch):
    put(holding(OWNER, "AAPL"), inbox(OWNER, "news", "AAPL 新闻线索"))

    def boom(*args, **kwargs):
        raise RuntimeError("down")
    monkeypatch.setattr(today, "_filings", boom)
    result = today.collect(OWNER, NOW)
    assert result["unavailable"] == ["filings"]
    assert [h["kind"] for h in result["highlights"]] == ["alert"] and result["counts"]["holdings"] == 1


def _conversation(owner, question, *, answered=True, age_days=1, bot_id=None, archived=False, origin=None, role="user"):
    conversation, turn = uuid.uuid4(), uuid.uuid4()
    at = NOW - timedelta(days=age_days)
    rows = [AgentConversation(id=conversation, owner_hash=owner, bot_id=bot_id, origin=origin, created_at=at,
                              archived_at=at if archived else None),
            AgentMessage(conversation_id=conversation, turn_id=turn, sequence=1, role=role, content=question, created_at=at)]
    if answered:
        rows.append(AgentMessage(conversation_id=conversation, turn_id=turn, sequence=2, role="assistant", content="答复",
                                 created_at=at + timedelta(seconds=5)))
    return conversation, turn, rows


def test_recent_keeps_only_real_answered_threads_of_the_owner(tables):
    bot = uuid.uuid4()
    put(AgentBot(id=bot, owner_hash=OWNER, name="英伟达组"))
    keep, turn, rows = _conversation(OWNER, "英伟达新 CEO 对毛利率有什么影响？", bot_id=bot)
    put(*rows)
    earlier, at = uuid.uuid4(), NOW - timedelta(days=5)        # an older answered question of the same thread is listed too
    put(AgentMessage(conversation_id=keep, turn_id=earlier, sequence=3, role="user", content="更早的问题", created_at=at),
        AgentMessage(conversation_id=keep, turn_id=earlier, sequence=4, role="assistant", content="答复", created_at=at))
    excluded = [_conversation(OWNER, "归档的会话问题", archived=True), _conversation(OWNER, "评测用问题", origin="ruler"),
                _conversation(OWNER, "还没回答的问题", answered=False), _conversation(OWNER, "【例行任务结果】晨报内容"),
                _conversation(OWNER, "三个月前的问题", age_days=60), _conversation(OTHER, "别人的问题"),
                _conversation(OWNER, "帮我记一下 -----BEGIN RSA PRIVATE KEY----- MIIE"), _conversation(OWNER, "工具输出", role="tool")]
    attached = _conversation(OWNER, "帮我看看这份附件里的数字")
    for _c, _t, rows in [*excluded, attached]:
        put(*rows)
    put(Attachment(owner_hash=OWNER, conversation_id=attached[0], turn_id=attached[1], filename="a.pdf", kind="pdf",
                   media_type="application/pdf", size=1, sha256="0" * 64))
    recent = today.collect(OWNER, NOW)["recent"]
    assert recent == [{"conversation_id": str(keep), "turn_id": str(turn), "bot_id": str(bot), "bot_name": "英伟达组",
                       "question": "英伟达新 CEO 对毛利率有什么影响？", "at": (NOW - timedelta(days=1)).isoformat()},
                      {"conversation_id": str(keep), "turn_id": str(earlier), "bot_id": str(bot), "bot_name": "英伟达组",
                       "question": "更早的问题", "at": at.isoformat()}]


def test_recent_lists_different_questions_newest_first_up_to_the_cap(tables):
    topics = ["苹果服务收入的增速能否持续", "英伟达数据中心毛利率走势如何", "微软云业务资本开支会不会过高", "特斯拉交付量下滑的原因是什么",
              "亚马逊广告业务对利润的贡献有多大", "谷歌搜索份额被 AI 侵蚀了吗", "Meta 的 Reality Labs 亏损还会扩大吗"]
    made = [_conversation(OWNER, text, age_days=n + 1) for n, text in enumerate(topics)]
    for _c, _t, rows in made:
        put(*rows)
    result = today.collect(OWNER, NOW)["recent"]
    assert [r["conversation_id"] for r in result] == [str(c) for c, _t, _r in made[:today.MAX_RECENT]]
    assert today.MAX_RECENT == 6


def test_the_route_is_owner_only(tables, monkeypatch):
    def only_owner(credential):
        if credential != "o" * 40:
            raise HTTPException(403, "owner_only")
        return credential
    monkeypatch.setattr(today, "_owner_only", only_owner)
    monkeypatch.setattr(today, "owner_hash", lambda credential: OWNER)
    put(holding(OWNER, "AAPL"))
    api = FastAPI()
    api.include_router(today.router)
    client = TestClient(api)
    assert client.get("/agent-chat/today").status_code == 403
    assert client.get("/agent-chat/today", headers={"X-Chat-Session": "g" * 40}).status_code == 403
    body = client.get("/agent-chat/today", headers={"X-Chat-Session": "o" * 40}).json()
    assert body["counts"]["holdings"] == 1 and set(body) == {"as_of", "counts", "companies", "highlights", "recent", "unavailable"}


def test_main_registers_both_routers():
    source = (Path(__file__).resolve().parent.parent / "app" / "main.py").read_text(encoding="utf-8")
    assert "app.include_router(today_router)" in source and "app.include_router(research_dossier_router)" in source


# --- thesis: one line per broken assumption, the newest filing decides --------------------------------------------

def _assumptions(*texts, symbol="AAPL"):
    view = OwnerView(id=uuid.uuid4(), owner_hash=OWNER, symbol=symbol, text="看法", quote="q", status="active")
    return view, [ViewAssumption(id=uuid.uuid4(), text=text, owner_hash=OWNER, view_id=view.id, symbol=symbol, kind="textual",
                                 falsifier="f") for text in texts]


def _check(view, assumption, accession, verdict, *, written, filed=None, flags=None, id_=None):
    return ViewAssumptionCheck(id=id_ or uuid.uuid4(), owner_hash=OWNER, assumption_id=assumption.id, view_id=view.id, symbol="AAPL",
                               accession_number=accession, form="10-Q", filed_at=filed, verdict=verdict, judged_by="code",
                               reason=f"{accession} 的结论", flags=flags or [], created_at=written)


def _thesis_item(accession, changes, *, age_days=1, symbol="AAPL"):
    return inbox(OWNER, "thesis", f"{symbol} · 10-Q（{accession}）：依据有变化", key=f"thesis:{accession}:{symbol}:{uuid.uuid4().hex[:8]}",
                 age_days=age_days, payload={"symbol": symbol, "accession_number": accession,
                                             "changes": [{"assumption_id": str(a.id), "verdict": v, "was": None} for a, v in changes]})


def _thesis_ids(result):
    return [h["id"] for h in result["highlights"] if h["kind"] == "thesis"]


def test_a_broken_assumption_and_its_own_inbox_alert_are_one_item_with_source_and_caution(tables):
    view, (assumption,) = _assumptions("服务收入增速不低于 10%")
    broken = _check(view, assumption, "A-1", "broken", filed=NOW - timedelta(days=2), written=NOW - timedelta(days=1),
                    flags=["quote_not_found", "unknown_flag"])
    put(view, assumption, broken, holding(OWNER, "AAPL"),
        filing("AAPL", "A-1", "10-Q", date(2026, 12, 24), url="https://www.sec.gov/Archives/a1.htm"),
        _thesis_item("A-1", [(assumption, "broken")]))
    result = today.collect(OWNER, NOW)
    assert _thesis_ids(result) == [f"thesis:{broken.id}"]
    top = result["highlights"][0]
    assert top["source_url"] == "https://www.sec.gov/Archives/a1.htm"
    assert "引文没能在原文里找到" in top["detail"] and "请自己核对" in top["detail"] and "unknown_flag" not in top["detail"]
    assert all(not h["id"].startswith("inbox:") for h in result["highlights"])


def test_an_unsafe_filing_link_is_not_shown_for_a_thesis_item(tables):
    view, (assumption,) = _assumptions("毛利率稳定")
    put(view, assumption, _check(view, assumption, "A-1", "broken", written=NOW - timedelta(days=1)),
        filing("AAPL", "A-1", "10-Q", date(2026, 12, 24), url="javascript:alert(1)"))
    assert today.collect(OWNER, NOW)["highlights"][0]["source_url"] is None


def test_a_recovery_in_the_same_filing_is_kept_once(tables):
    view, (still, back) = _assumptions("服务收入增速不低于 10%", "毛利率稳定")
    put(view, still, back, holding(OWNER, "AAPL"),
        _check(view, still, "A-1", "broken", filed=NOW - timedelta(days=2), written=NOW - timedelta(days=1)),
        _check(view, back, "P-1", "broken", filed=NOW - timedelta(days=60), written=NOW - timedelta(days=50)),
        _check(view, back, "A-1", "holds", filed=NOW - timedelta(days=2), written=NOW - timedelta(days=1)),
        _thesis_item("A-1", [(still, "broken"), (back, "holds")]))
    result = today.collect(OWNER, NOW)
    assert len(_thesis_ids(result)) == 1
    assert len([h for h in result["highlights"] if h["id"].startswith("inbox:")]) == 1


def test_a_thesis_alert_a_newer_check_superseded_is_hidden_but_generic_alerts_stay(tables):
    view, (assumption,) = _assumptions("服务收入增速不低于 10%")
    put(view, assumption,
        _check(view, assumption, "A-1", "broken", filed=NOW - timedelta(days=5), written=NOW - timedelta(days=4)),
        _check(view, assumption, "A-2", "holds", filed=NOW - timedelta(days=2), written=NOW - timedelta(days=2)),
        _thesis_item("A-1", [(assumption, "broken")], age_days=4),
        _thesis_item("A-2", [(assumption, "holds")], age_days=2),
        inbox(OWNER, "thesis", "旧版依据提醒", key="thesis:legacy"),
        inbox(OWNER, "news", "AAPL 新闻线索", age_days=3))
    result = today.collect(OWNER, NOW)
    assert not any(h["id"].startswith("thesis:") for h in result["highlights"])
    titles = {h["title"] for h in result["highlights"]}
    assert titles == {"AAPL · 10-Q（A-2）：依据有变化", "旧版依据提醒", "AAPL 新闻线索"}


def test_the_latest_filing_decides_not_the_last_one_checked_and_future_filings_do_not_count(tables):
    view, (current, old_late, future) = _assumptions("现行依据", "旧申报补查", "未来申报")
    kept = uuid.uuid4()
    put(view, current, old_late, future,
        # newest filing is broken; an old filing checked afterwards says holds: still broken
        _check(view, current, "C-2", "broken", filed=NOW - timedelta(days=5), written=NOW - timedelta(days=4), id_=kept),
        _check(view, current, "C-1", "holds", filed=NOW - timedelta(days=60), written=NOW - timedelta(days=1)),
        # newest filing holds; an old broken filing checked afterwards must not bring the alert back
        _check(view, old_late, "L-2", "holds", filed=NOW - timedelta(days=4), written=NOW - timedelta(days=3)),
        _check(view, old_late, "L-1", "broken", filed=NOW - timedelta(days=60), written=NOW - timedelta(days=1)),
        # a "holds" dated after today is not a check
        _check(view, future, "F-1", "broken", filed=NOW - timedelta(days=3), written=NOW - timedelta(days=2), id_=uuid.uuid4()),
        _check(view, future, "F-2", "holds", filed=NOW + timedelta(days=3), written=NOW - timedelta(days=1)))
    ids = _thesis_ids(today.collect(OWNER, NOW))
    assert len(ids) == 2 and f"thesis:{kept}" in ids


def test_same_time_checks_are_ordered_by_written_time_then_id(tables):
    view, (assumption,) = _assumptions("依据")
    low, high = sorted([uuid.uuid4(), uuid.uuid4()])
    at = NOW - timedelta(days=2)
    put(view, assumption,
        _check(view, assumption, "T-1", "holds", filed=at, written=at, id_=low),
        _check(view, assumption, "T-2", "broken", filed=at, written=at, id_=high))
    assert _thesis_ids(today.collect(OWNER, NOW)) == [f"thesis:{high}"]


def test_same_title_filings_with_different_accessions_are_both_listed_and_future_ones_are_not(tables):
    put(holding(OWNER, "AAPL"),
        filing("AAPL", "0000320193-26-000010", "8-K", date(2026, 12, 22)),
        filing("AAPL", "0000320193-26-000011", "8-K", date(2026, 12, 26)),
        filing("AAPL", "0000320193-26-000012", "8-K", date(2026, 12, 27)),
        inbox(OWNER, "filing", "AAPL 新申报 8-K", key="filing:0000320193:0000320193-26-000020"),
        inbox(OWNER, "filing", "AAPL 新申报 8-K", key="filing:0000320193:0000320193-26-000021", age_days=2))
    items = today.collect(OWNER, NOW)["highlights"]
    assert {h["id"] for h in items if h["id"].startswith("filing:")} == {"filing:0000320193-26-000010", "filing:0000320193-26-000011"}
    assert len([h for h in items if h["id"].startswith("inbox:")]) == 2


# --- companies he only pinned -------------------------------------------------------------------------------------

def test_pinned_only_companies_follow_the_followed_ones_and_only_his_live_pins_count(tables):
    live, live_turn, live_rows = _conversation(OWNER, "英伟达怎么样？")
    archived, archived_turn, archived_rows = _conversation(OWNER, "旧问题", archived=True)
    ruler, ruler_turn, ruler_rows = _conversation(OWNER, "评测用问题", origin="ruler")
    foreign, foreign_turn, foreign_rows = _conversation(OTHER, "别人的问题")
    other_own, other_turn, other_rows = _conversation(OTHER, "别人的另一个问题")
    put(*live_rows, *archived_rows, *ruler_rows, *foreign_rows, *other_rows)

    def pin(owner, symbol, conversation, turn, age_days=1):
        return DossierPin(owner_hash=owner, symbol=symbol, conversation_id=conversation, turn_id=turn,
                          created_at=NOW - timedelta(days=age_days))
    put(holding(OWNER, "AAPL"), AgentResearchQueue(owner_hash=OWNER, symbols=["MSFT"]),
        OwnerView(owner_hash=OWNER, symbol="TSLA", text="长期看好", quote="q", status="active"),
        pin(OWNER, "nvda", live, live_turn, 2), pin(OWNER, "AAPL", live, live_turn, 3), pin(OWNER, "AMD", live, live_turn, 1),
        pin(OWNER, "NVDA", live, uuid.uuid4(), 5), pin(OWNER, "bad sym!", live, live_turn),
        pin(OWNER, "ARCH", archived, archived_turn), pin(OWNER, "RULER", ruler, ruler_turn),
        pin(OWNER, "FOREIGN", foreign, foreign_turn), pin(OTHER, "ZZZ", other_own, other_turn))
    result = today.collect(OWNER, NOW)
    assert [(c["symbol"], c["held"], c["watched"], c["view"]) for c in result["companies"]] == [
        ("AAPL", True, False, None), ("MSFT", False, True, None), ("TSLA", False, False, "长期看好"),
        ("AMD", False, False, None), ("NVDA", False, False, None)]
    assert {c["symbol"]: c["pinned"] for c in result["companies"]} == {"AAPL": True, "MSFT": False, "TSLA": False, "AMD": True, "NVDA": True}
    assert result["counts"] == {"holdings": 1, "watching": 1, "views": 1, "pending": 0} and result["unavailable"] == []
