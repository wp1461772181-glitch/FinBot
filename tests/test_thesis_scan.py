"""The thesis scan (app/thesis_scan.py): which filings are due, what is written, what reaches the inbox.  Postgres; no network, no model.

The numeric checker and the text reader are replaced by fakes (their own tests cover them); filings, views, assumptions, checks and inbox items
are real rows."""
import itertools
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app import owner_thesis as thesis
from app import owner_views, thesis_scan
from app.agent_chat_models import AgentInboxItem, EarningsHistory, OwnerView, ViewAssumption, ViewAssumptionCheck
from app.agent_chat_store import owner_hash
from app.database import Base, SessionLocal, engine
from app.models import SecFilingInventory

OWNER = owner_hash("owner")
OTHER = owner_hash("somebody-else")
T0 = datetime(2026, 11, 1, tzinfo=UTC)          # the assumptions are made
NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
FRESH = NOW - timedelta(hours=1)                # an inventory row seen an hour ago: its 48 hours of waiting have just begun
_COUNTER = itertools.count(1)


def done(verdict, reason="本季毛利率 68.2%（FY2027 Q1，10-Q）"):
    return {"state": "done", "verdict": verdict, "period_end": date(2026, 9, 30), "form": "10-Q", "filed_at": date(2026, 11, 5),
            "evidence": {"metric": "gross_margin", "value": "0.682"}, "reason": reason, "flags": []}


def pending(why="facts_not_ready"):
    return {"state": "pending", "why": why}


def ans(verdict="holds", reason="管理层仍在加码云", quote="", flags=()):
    return {"verdict": verdict, "reason": reason, "evidence": {"quote": quote, "location": "Item 7", "source_url": "https://sec.example/x"},
            "flags": list(flags), "model": "m-1"}


class FakeReader:
    def __init__(self):
        self.calls, self.answer, self.hook = [], (lambda a: None), None

    def check_text(self, owner, symbol, filing, assumptions):
        self.calls.append({"owner": owner, "symbol": symbol, "filing": filing, "ids": [a["id"] for a in assumptions]})
        if self.hook:
            self.hook()
        return {a["id"]: r for a in assumptions if (r := self.answer(a))}


@pytest.fixture
def world(disposable_database, monkeypatch):
    Base.metadata.create_all(engine)
    made = SimpleNamespace(filings=[], histories=[], outcomes={}, reader=FakeReader())

    def wipe():
        with SessionLocal() as s:
            for model in (ViewAssumptionCheck, ViewAssumption, OwnerView):
                s.query(model).delete()
            s.query(AgentInboxItem).filter(AgentInboxItem.owner_hash.in_([OWNER, OTHER])).delete()
            for identity in made.filings:
                s.query(SecFilingInventory).filter(SecFilingInventory.id == identity).delete()
            for accession in made.histories:
                s.query(EarningsHistory).filter(EarningsHistory.accession == accession).delete()
            s.commit()
    wipe()
    thesis_scan._FAILED.clear()

    def fake_check(symbol, assumption, accession, db=None):
        outcome = made.outcomes.get(accession, pending())
        return outcome(assumption) if callable(outcome) else outcome
    monkeypatch.setattr(thesis_scan.numeric, "check", fake_check)
    monkeypatch.setattr(thesis_scan, "_reader", lambda: made.reader)
    yield made
    wipe()


def view(symbol="NVDA", owner=OWNER) -> str:
    return owner_views.record(owner, symbol, "毛利率撑得住", "我觉得英伟达毛利率撑得住")["view"]["id"]


def num(**kw):
    return {"text": "毛利率守在 70% 以上", "kind": "numeric", "metric": "gross_margin", "comparator": "gte", "threshold_low": "0.70", **kw}


def txt(text="管理层继续押注云", **kw):
    return {"text": text, "kind": "textual", "falsifier": "管理层削减云投入", **kw}


def assume(specs, symbol="NVDA", owner=OWNER, at=T0) -> list[str]:
    created = thesis.record(owner, view(symbol, owner), specs, at=at)
    return [a["id"] for a in created["assumptions"]]


def filing(world, form="10-Q", filed=date(2026, 11, 5), symbol="NVDA", *, accepted=None, text="Revenue grew. Cloud spending rose.",
           status="fetched", observed=None, earnings=False) -> str:
    n = next(_COUNTER)
    accession = f"{n:010d}-26-{n:06d}"
    seen = observed or datetime.combine(filed, datetime.min.time(), tzinfo=UTC)
    with SessionLocal() as s:
        row = SecFilingInventory(symbol=symbol, cik=f"{n:010d}", accession_number=accession, form=form, filed_at=filed, accepted_at=accepted,
                                 primary_document="x.htm", source_url=f"https://sec.example/{accession}.htm", source="sec-edgar",
                                 review_status="pending_review", observed_at=seen, content_status=status,
                                 content_text=text if status == "fetched" else None)
        s.add(row)
        if earnings:
            s.add(EarningsHistory(symbol=symbol, quarter="2027Q1", accession=accession, released_at=seen))
            world.histories.append(accession)
        s.commit()
        world.filings.append(row.id)
    return accession


def checks(assumption_id=None):
    with SessionLocal() as s:
        query = s.query(ViewAssumptionCheck)
        if assumption_id:
            query = query.filter(ViewAssumptionCheck.assumption_id == assumption_id)
        rows = query.order_by(ViewAssumptionCheck.filed_at).all()
        return [(r.accession_number, r.verdict, r.judged_by, r.reason, r.notified_at, r.filed_at, r.model, r.flags) for r in rows]


def inbox(owner=OWNER):
    with SessionLocal() as s:
        rows = s.query(AgentInboxItem).filter(AgentInboxItem.owner_hash == owner, AgentInboxItem.kind == "thesis").order_by(AgentInboxItem.created_at).all()
        return [{"section": r.section, "title": r.title, "body": r.body, "payload": r.payload, "dedupe_key": r.dedupe_key} for r in rows]


# --- the filing time ---------------------------------------------------------------------------------------------------------------------

def test_filing_time_is_the_acceptance_time_or_the_start_of_the_day():
    day = date(2026, 11, 5)
    assert thesis_scan.filing_time(day, "2026-11-05T21:05:00.000Z") == datetime(2026, 11, 5, 21, 5, tzinfo=UTC)
    assert thesis_scan.filing_time(day, "20261105210500") == datetime(2026, 11, 5, 21, 5, tzinfo=UTC)
    start = datetime(2026, 11, 5, tzinfo=UTC)
    for bad in (None, "", "garbage", "2026-11-05T21:05:00", "2026-12-25T00:00:00Z"):      # unreadable, no zone, or far from filed_at
        assert thesis_scan.filing_time(day, bad) == start


# --- which filings count -----------------------------------------------------------------------------------------------------------------

def test_only_filings_after_the_assumption_and_of_the_right_kind_are_checked(world):
    ids = assume([num()], at=datetime(2026, 11, 10, 12, tzinfo=UTC))
    old = filing(world, filed=date(2026, 11, 5))
    same_day_no_time = filing(world, filed=date(2026, 11, 10))                      # start of day is before the assumption: not later
    same_day_before = filing(world, filed=date(2026, 11, 10), accepted="2026-11-10T11:00:00Z")
    same_day_after = filing(world, filed=date(2026, 11, 10), accepted="2026-11-10T13:00:00Z")
    later = filing(world, filed=date(2026, 11, 12))
    plain_8k = filing(world, form="8-K", filed=date(2026, 11, 13))                  # not an earnings release
    release = filing(world, form="8-K", filed=date(2026, 11, 14), earnings=True)
    future = filing(world, filed=date(2026, 11, 25))                                # after "now"
    for accession in (old, same_day_no_time, same_day_before, same_day_after, later, plain_8k, release, future):
        world.outcomes[accession] = done("holds")
    out = thesis_scan.run(OWNER, NOW)
    assert [c[0] for c in checks(ids[0])] == [same_day_after, later, release] and out["written"] == 3


def test_another_owner_is_never_read_or_written(world):
    mine = assume([num()])
    theirs = assume([num()], owner=OTHER)
    accession = filing(world)
    world.outcomes[accession] = done("broken")
    thesis_scan.run(OWNER, NOW)
    assert len(checks(mine[0])) == 1 and checks(theirs[0]) == []
    assert len(inbox(OWNER)) == 1 and inbox(OTHER) == []


def test_a_withdrawn_assumption_or_a_superseded_view_is_not_checked(world):
    ids = assume([num(), num(text="营收同比 20% 以上", metric="revenue_yoy", threshold_low="0.2")])
    thesis.update(OWNER, "NVDA", [{"op": "withdraw", "assumption_id": ids[1]}])
    accession = filing(world)
    world.outcomes[accession] = done("holds")
    thesis_scan.run(OWNER, NOW)
    assert [c[1] for c in checks()] == ["holds"] and checks(ids[1]) == []
    owner_views.record(OWNER, "NVDA", "改看法了", "我现在觉得英伟达不行")                  # a new version without assumptions
    filing(world, filed=date(2026, 11, 12))
    assert thesis_scan.run(OWNER, NOW)["groups"] == 0


# --- numeric: verdicts, notifications, reruns -------------------------------------------------------------------------------------------

def test_a_broken_figure_is_written_and_told_once_and_a_rerun_writes_nothing(world):
    ids = assume([num()])
    accession = filing(world)
    world.outcomes[accession] = done("broken")
    first = thesis_scan.run(OWNER, NOW)
    again = thesis_scan.run(OWNER, NOW + timedelta(minutes=10))
    assert first["written"] == 1 and first["notified"] == 1 and again["groups"] == 0 and again["written"] == 0
    [(acc, verdict, judge, reason, notified, filed_at, model, flags)] = checks(ids[0])
    assert (acc, verdict, judge, model) == (accession, "broken", "code", None) and notified == NOW
    assert filed_at == datetime(2026, 11, 5, tzinfo=UTC) and "68.2%" in reason
    [item] = inbox()
    assert item["section"] == "brief" and item["dedupe_key"].startswith(f"thesis:{accession}:NVDA")
    assert "NVDA" in item["title"] and "10-Q（2026-11-05）" in item["body"] and "毛利率守在 70% 以上" in item["body"] and "68.2%" in item["body"]
    assert f"https://sec.example/{accession}.htm" in item["body"] and "建议" not in item["body"]


def test_holds_and_unknown_are_stored_but_not_told(world):
    ids = assume([num(), num(text="营收同比 20% 以上", metric="revenue_yoy", threshold_low="0.2")])
    accession = filing(world)
    world.outcomes[accession] = lambda a: done("holds") if a["metric"] == "gross_margin" else done("unknown", "判断不了：库里没有可用的数")
    out = thesis_scan.run(OWNER, NOW)
    assert out["written"] == 2 and out["notified"] == 0 and inbox() == []
    assert sorted(c[1] for c in checks()) == ["holds", "unknown"] and all(c[4] is None for c in checks())


def test_filings_are_taken_oldest_first_and_only_a_change_is_told(world):
    ids = assume([num()])
    f1, f2, f3, f4 = (filing(world, filed=date(2026, 11, d)) for d in (5, 8, 11, 14))
    world.outcomes.update({f1: done("broken"), f2: done("broken"), f3: done("unknown", "判断不了"), f4: done("holds")})
    thesis_scan.run(OWNER, NOW)
    assert [(c[0], c[1]) for c in checks(ids[0])] == [(f1, "broken"), (f2, "broken"), (f3, "unknown"), (f4, "holds")]
    assert [(i["payload"]["changes"][0]["verdict"], i["payload"]["changes"][0]["was"]) for i in inbox()] == [("broken", None), ("holds", "broken")]
    assert "恢复成立" in inbox()[1]["body"]


def test_a_repeated_verdict_and_a_first_holds_are_silent(world):
    ids = assume([num()])
    f1, f2, f3 = (filing(world, filed=date(2026, 11, d)) for d in (5, 8, 11))
    world.outcomes.update({f1: done("holds"), f2: done("broken"), f3: done("broken")})
    thesis_scan.run(OWNER, NOW)
    assert len(inbox()) == 1 and inbox()[0]["payload"]["accession_number"] == f2


def test_a_check_older_than_a_stored_one_is_history_and_says_nothing(world):
    ids = assume([num()])
    older, newer = filing(world, filed=date(2026, 11, 5), observed=FRESH), filing(world, filed=date(2026, 11, 12))
    world.outcomes.update({older: pending(), newer: done("holds")})
    thesis_scan.run(OWNER, NOW)
    world.outcomes[older] = done("broken")
    thesis_scan.run(OWNER, NOW + timedelta(minutes=10))
    assert [c[1] for c in checks(ids[0])] == ["broken", "holds"] and inbox() == []


def test_one_filing_one_message_for_every_change_in_it(world):
    ids = assume([num(), txt()])
    accession = filing(world)
    world.outcomes[accession] = done("broken")
    world.reader.answer = lambda a: ans("broken", "管理层宣布削减云投入", quote="we will reduce cloud capex", flags=["quote_not_found"])
    out = thesis_scan.run(OWNER, NOW)
    assert out["written"] == 2 and out["notified"] == 1
    [item] = inbox()
    assert "2 条依据有变化" in item["title"] and "管理层继续押注云" in item["body"] and "we will reduce cloud capex" in item["body"]
    assert "引文没能在原文里找到" in item["body"] and "毛利率守在 70% 以上" in item["body"]
    assert all(c[4] == NOW for c in checks())


def test_a_superseded_release_gets_no_row_and_the_ten_q_is_checked_on_its_own(world):
    ids = assume([num()])
    release = filing(world, form="8-K", filed=date(2026, 11, 5), earnings=True)
    tenq = filing(world, filed=date(2026, 11, 12))
    world.outcomes.update({release: {"state": "superseded"}, tenq: done("holds")})
    out = thesis_scan.run(OWNER, NOW)
    assert out["superseded"] == 1 and [c[0] for c in checks(ids[0])] == [tenq]


# --- pending ----------------------------------------------------------------------------------------------------------------------------

def test_pending_waits_48_hours_from_availability_then_writes_unknown(world):
    ids = assume([num()])
    seen = datetime(2026, 11, 12, 9, tzinfo=UTC)                  # filed on the 5th, but the inventory saw it only now
    accession = filing(world, filed=date(2026, 11, 5), observed=seen)
    first = thesis_scan.run(OWNER, seen + timedelta(hours=47, minutes=59))
    assert first["pending"] == 1 and first["written"] == 0 and checks() == []
    thesis_scan.run(OWNER, seen + timedelta(hours=48))
    [(acc, verdict, judge, reason, notified, *_rest)] = checks(ids[0])
    assert (acc, verdict, judge, reason, notified) == (accession, "unknown", "code", thesis_scan.REASON_FIGURES, None) and inbox() == []


def test_figures_that_arrive_in_time_are_checked_normally(world):
    ids = assume([num()])
    accession = filing(world, observed=FRESH)
    thesis_scan.run(OWNER, NOW)
    assert checks() == []
    world.outcomes[accession] = done("broken")
    thesis_scan.run(OWNER, NOW + timedelta(minutes=10))
    assert [c[1] for c in checks(ids[0])] == ["broken"] and len(inbox()) == 1


def test_text_waits_for_the_filing_text_then_writes_unknown(world):
    ids = assume([txt()])
    seen = datetime(2026, 11, 6, tzinfo=UTC)
    filing(world, status="not_fetched", observed=seen)
    out = thesis_scan.run(OWNER, seen + timedelta(hours=10))
    assert out["pending"] == 1 and world.reader.calls == [] and checks() == []
    thesis_scan.run(OWNER, seen + timedelta(hours=48))
    assert [(c[1], c[3], c[7]) for c in checks(ids[0])] == [("unknown", thesis_scan.REASON_TEXT, ["text_missing"])] and world.reader.calls == []


def test_pending_work_does_not_starve_a_ready_filing(world, monkeypatch):
    monkeypatch.setattr(thesis_scan, "MAX_WORK_PER_RUN", 1)
    ids = assume([num()])
    waiting = [filing(world, filed=date(2026, 11, d), observed=FRESH) for d in (3, 4, 5)]        # older than the ready one, no figures yet
    ready = filing(world, filed=date(2026, 11, 12))
    world.outcomes[ready] = done("holds")
    out = thesis_scan.run(OWNER, NOW)
    assert [c[0] for c in checks(ids[0])] == [ready] and out["pending"] == 3 and out["work"] == 1


def test_the_work_of_one_run_is_bounded_and_the_rest_comes_next_run(world, monkeypatch):
    monkeypatch.setattr(thesis_scan, "MAX_WORK_PER_RUN", 2)
    ids = assume([num()])
    for day in (5, 6, 7):
        world.outcomes[filing(world, filed=date(2026, 11, day))] = done("holds")
    assert thesis_scan.run(OWNER, NOW)["written"] == 2
    assert thesis_scan.run(OWNER, NOW + timedelta(minutes=10))["written"] == 1 and len(checks(ids[0])) == 3


# --- text: one call per filing, retries ---------------------------------------------------------------------------------------------------

def test_the_text_assumptions_of_one_filing_go_to_the_reader_in_one_call(world):
    ids = assume([txt(), txt("云收入继续高增长"), num()])
    accession = filing(world, text="Cloud revenue rose 40%.")
    world.outcomes[accession] = done("holds")
    world.reader.answer = lambda a: ans("holds", quote="Cloud revenue rose 40%.")
    thesis_scan.run(OWNER, NOW)
    [call] = world.reader.calls
    assert call["ids"] == ids[:2] and call["owner"] == OWNER and call["symbol"] == "NVDA"
    assert call["filing"] == {"accession_number": accession, "form": "10-Q", "filed_at": "2026-11-05", "content_text": "Cloud revenue rose 40%.",
                              "source_url": f"https://sec.example/{accession}.htm"}
    rows = {c[1:3] for c in checks()}
    assert rows == {("holds", "code"), ("holds", "model")} and {c[6] for c in checks()} == {None, "m-1"}


def test_a_missing_answer_is_retried_with_backoff_then_becomes_unknown(world):
    ids = assume([txt(), txt("云收入继续高增长")])
    filing(world)
    world.reader.answer = lambda a: ans("holds") if a["id"] == ids[0] else None
    thesis_scan.run(OWNER, NOW)
    assert [c[1] for c in checks(ids[0])] == ["holds"] and checks(ids[1]) == []
    thesis_scan.run(OWNER, NOW + timedelta(minutes=5))                             # still backed off: no call
    assert len(world.reader.calls) == 1
    thesis_scan.run(OWNER, NOW + timedelta(minutes=11))                            # second attempt asks for the missing one only
    assert world.reader.calls[1]["ids"] == [ids[1]] and checks(ids[1]) == []
    thesis_scan.run(OWNER, NOW + timedelta(minutes=20))                            # backed off for 20 minutes now
    assert len(world.reader.calls) == 2
    out = thesis_scan.run(OWNER, NOW + timedelta(minutes=32))                      # third attempt: give up
    assert len(world.reader.calls) == 3 and out["written"] == 1
    assert [(c[1], c[3], c[7]) for c in checks(ids[1])] == [("unknown", thesis_scan.REASON_MODEL, ["model_no_answer"])]
    assert thesis_scan.run(OWNER, NOW + timedelta(hours=2))["groups"] == 0 and len(world.reader.calls) == 3


def test_a_failing_reader_and_a_bad_verdict_are_failed_attempts_not_crashes(world):
    ids = assume([txt(), txt("云收入继续高增长")])
    filing(world)
    world.reader.answer = lambda a: (_ for _ in ()).throw(RuntimeError("model down"))
    assert thesis_scan.run(OWNER, NOW)["retry"] == 2 and checks() == []
    world.reader.answer = lambda a: {"verdict": "maybe", "reason": "?"}
    assert thesis_scan.run(OWNER, NOW + timedelta(minutes=11))["retry"] == 2 and checks() == []
    world.reader.answer = lambda a: ans("holds")
    thesis_scan.run(OWNER, NOW + timedelta(minutes=40))
    assert [c[1] for c in checks()] == ["holds", "holds"]


def test_a_scan_that_fails_on_one_company_goes_on_with_the_next(world, monkeypatch):
    assume([num()], symbol="NVDA")
    assume([num()], symbol="AAPL")
    nvda, aapl = filing(world, symbol="NVDA"), filing(world, symbol="AAPL", filed=date(2026, 11, 6))
    world.outcomes[aapl] = done("holds")
    real = thesis_scan._numeric
    monkeypatch.setattr(thesis_scan, "_numeric", lambda job, a, now, stats: (_ for _ in ()).throw(RuntimeError("x")) if job["symbol"] == "NVDA" else real(job, a, now, stats))
    out = thesis_scan.run(OWNER, NOW)
    assert out["errors"] == 1 and [c[0] for c in checks()] == [aapl]


# --- writing under the lock ----------------------------------------------------------------------------------------------------------------

def test_an_assumption_withdrawn_while_the_model_worked_is_not_written(world):
    ids = assume([txt(), txt("云收入继续高增长")])
    filing(world)
    world.reader.answer = lambda a: ans("broken", "管理层削减了云投入")
    world.reader.hook = lambda: thesis.update(OWNER, "NVDA", [{"op": "withdraw", "assumption_id": ids[0]}])
    out = thesis_scan.run(OWNER, NOW)
    assert checks(ids[0]) == [] and [c[1] for c in checks(ids[1])] == ["broken"] and out["dropped"] == 1
    assert [i["payload"]["changes"][0]["assumption_id"] for i in inbox()] == [ids[1]]


def test_a_view_replaced_while_the_model_worked_writes_nothing(world):
    ids = assume([txt()])
    filing(world)
    world.reader.answer = lambda a: ans("broken", "管理层削减了云投入")
    world.reader.hook = lambda: owner_views.record(OWNER, "NVDA", "改看法了", "我现在觉得英伟达不行")
    thesis_scan.run(OWNER, NOW)
    assert checks() == [] and inbox() == []


def test_a_row_written_meanwhile_wins_and_nothing_is_doubled(world):
    ids = assume([txt()])
    accession = filing(world)
    world.reader.answer = lambda a: ans("broken", "管理层削减了云投入")
    world.reader.hook = lambda: thesis.record_check(OWNER, ids[0], accession_number=accession, verdict="holds", judged_by="model")
    thesis_scan.run(OWNER, NOW)
    assert [c[1] for c in checks(ids[0])] == ["holds"] and inbox() == []


# --- caps on work, rejected filings, text switch, history order, cautions ----------------------------------------------------------------------

def test_the_per_company_cap_is_on_work_so_pending_filings_never_starve_a_newer_one(world):
    ids = assume([num()])
    for day in range(2, 15):                                                          # 13 older filings whose figures are not in yet
        filing(world, filed=date(2026, 11, day), observed=FRESH)
    ready = filing(world, filed=date(2026, 11, 16))
    world.outcomes[ready] = done("holds")
    out = thesis_scan.run(OWNER, NOW)
    assert [c[0] for c in checks(ids[0])] == [ready] and out["pending"] == 13 and out["work"] == 1


def test_more_than_twelve_filings_of_one_company_are_taken_twelve_per_run_oldest_first(world):
    ids = assume([num()])
    accessions = [filing(world, filed=date(2026, 11, day)) for day in range(2, 16)]  # 14 ready filings
    world.outcomes.update(dict.fromkeys(accessions, done("holds")))
    assert thesis_scan.run(OWNER, NOW)["written"] == thesis_scan.MAX_FILINGS_PER_SYMBOL == 12
    assert [c[0] for c in checks(ids[0])] == accessions[:12]
    assert thesis_scan.run(OWNER, NOW + timedelta(minutes=10))["written"] == 2
    assert [c[0] for c in checks(ids[0])] == accessions


def test_a_rejected_filing_is_never_checked(world):
    ids = assume([num()])
    rejected, accepted = filing(world, filed=date(2026, 11, 5)), filing(world, filed=date(2026, 11, 8))
    with SessionLocal() as s:
        s.query(SecFilingInventory).filter(SecFilingInventory.accession_number == rejected).update({"review_status": "rejected"})
        s.commit()
    world.outcomes.update({rejected: done("broken"), accepted: done("holds")})
    out = thesis_scan.run(OWNER, NOW)
    assert out["groups"] == 1 and [c[0] for c in checks(ids[0])] == [accepted] and inbox() == []


@pytest.mark.parametrize("value", ["0", "off"])
def test_with_text_switched_off_text_assumptions_get_no_job_no_retry_and_no_unknown(world, monkeypatch, value):
    monkeypatch.setenv("FINBOT_THESIS_TEXT", value)
    ids = assume([txt(), num()])
    waiting = filing(world, filed=date(2026, 11, 5), status="not_fetched", observed=datetime(2026, 11, 6, tzinfo=UTC))      # text long overdue
    ready = filing(world, filed=date(2026, 11, 8))
    world.outcomes.update({waiting: done("holds"), ready: done("holds")})
    world.reader.answer = lambda a: None                                             # would count as a failed attempt if it were asked
    for minutes in (0, 11, 40):
        out = thesis_scan.run(OWNER, NOW + timedelta(minutes=minutes))
        assert out["retry"] == 0 and out["pending"] == 0
    assert world.reader.calls == [] and thesis_scan._FAILED == {}
    assert checks(ids[0]) == [] and [c[0] for c in checks(ids[1])] == [waiting, ready]
    monkeypatch.delenv("FINBOT_THESIS_TEXT")                                         # switched on again: the text is checked then
    world.reader.answer = lambda a: ans("holds")
    thesis_scan.run(OWNER, NOW + timedelta(hours=2))
    assert [c[1] for c in checks(ids[0])] == ["unknown", "holds"]            # the first filing's text never arrived in 48 hours


def test_a_check_written_late_for_an_earlier_filing_does_not_become_the_latest(world):
    ids = assume([num()])
    older, newer = filing(world, filed=date(2026, 11, 5), observed=FRESH), filing(world, filed=date(2026, 11, 12))
    world.outcomes.update({older: pending(), newer: done("holds")})
    thesis_scan.run(OWNER, NOW)
    world.outcomes[older] = done("broken")
    thesis_scan.run(OWNER, NOW + timedelta(minutes=10))                              # created later, filed earlier
    [row] = thesis.for_view(OWNER, _active_view())
    assert row["latest_check"]["accession_number"] == newer and row["latest_check"]["verdict"] == "holds"
    assert thesis.latest_check(OWNER,ids[0])["accession_number"] == newer
    assert [c["accession_number"] for c in row["checks"]] == [newer, older]


def _active_view() -> str:
    with SessionLocal() as s:
        return s.query(OwnerView).filter(OwnerView.owner_hash == OWNER, OwnerView.symbol == "NVDA", OwnerView.status == owner_views.ACTIVE).one().id


def test_a_text_change_with_weak_evidence_says_so_and_never_says_not_holding_twice(world):
    assume([txt()])
    filing(world)
    world.reader.answer = lambda a: ans("broken", "依据不成立：管理层削减了云投入", quote="",
                                        flags=["quote_missing", "quote_not_found", "unmatched_figures"])
    thesis_scan.run(OWNER, NOW)
    [item] = inbox()
    assert item["body"].count("不成立") == 1
    assert "注意：" in item["body"] and "请自己核对" in item["body"]
    assert all(text in item["body"] for text in ("没有给出原文", "引文没能在原文里找到", "数字和原文对不上"))
    assert "原文：" not in item["body"]
