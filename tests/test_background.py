import asyncio

from app import background


def test_loops_isolated_and_survive_errors():
    calls = {"bad": 0, "good": 0}

    def bad():
        calls["bad"] += 1
        raise RuntimeError("boom")

    def good():
        calls["good"] += 1

    async def run():
        tasks = background.start((("bad", 0.01, bad), ("good", 0.01, good)))
        await asyncio.sleep(0.15)
        await background.stop(tasks)

    asyncio.run(run())
    assert calls["bad"] >= 2 and calls["good"] >= 2  # failure did not stop either loop


def test_enabled_flag(monkeypatch):
    monkeypatch.delenv("BACKGROUND_LOOPS", raising=False)
    assert not background.enabled()
    monkeypatch.setenv("BACKGROUND_LOOPS", "true")
    assert background.enabled()


def test_default_intervals():
    assert {n: i for n, i, _ in background.LOOPS} == {"routine-tasks": 300, "sec-monitor": 3600, "market-refresh": 3600, "earnings-monitor": 60,
                                                         "news-poll": 900, "release-figures": 600, "company-facts": 21600, "work-watch": 60, "memory-jobs": 600,
                                                         "morning-brief": 60, "duty-selfcheck": 60, "earnings-calendar": 21600, "earnings-prep": 60,
                                                         "knowledge-index": 120, "follow-ups": 300, "attachment-purge": 3600,
                                                         "thesis-check": 600, "turn-vectors": 600, "team-auto": 60}


def test_thesis_check_runs_for_the_configured_owner_only_and_the_switch_turns_it_off(monkeypatch):
    from app import agent_task_runner, thesis_scan
    from app.agent_chat_store import owner_hash
    asked = []
    monkeypatch.setattr(thesis_scan, "run", lambda owner: asked.append(owner) or {"groups": 0})
    monkeypatch.setattr(agent_task_runner, "owner_credential", lambda: "the-owner")
    monkeypatch.delenv("FINBOT_THESIS_CHECK", raising=False)
    background.run_thesis_check()                       # on by default
    assert asked == [owner_hash("the-owner")]
    monkeypatch.setenv("FINBOT_THESIS_CHECK", "off")
    background.run_thesis_check()
    assert asked == [owner_hash("the-owner")]
    monkeypatch.setenv("FINBOT_THESIS_CHECK", "on")
    monkeypatch.setattr(agent_task_runner, "owner_credential", lambda: None)      # no configured owner: nobody to check for
    background.run_thesis_check()
    assert asked == [owner_hash("the-owner")]


def test_news_poll_runs_one_refresh_and_the_switch_turns_it_off(monkeypatch):
    from app import fin_news_engine as news
    calls = []
    monkeypatch.setattr(news, "background_refresh", lambda: calls.append(1) or {"polled_sources": ["a"], "saved_count": 3, "errors": {}})
    monkeypatch.setenv("FINBOT_NEWS_BACKGROUND_POLL", "off")
    background.run_news_poll()
    assert calls == []
    monkeypatch.setenv("FINBOT_NEWS_BACKGROUND_POLL", "on")
    background.run_news_poll()
    assert calls == [1]


def test_background_refresh_is_skipped_while_another_refresh_runs(monkeypatch):
    from app import fin_news_engine as news
    polled = []
    monkeypatch.setattr(news, "poll_once", lambda *a, **k: polled.append(1) or {"ok": True, "polled_sources": ["a"], "saved_count": 1, "errors": {}})
    assert news._REFRESH_LOCK.acquire(blocking=False)
    try:
        assert news.background_refresh()["skipped"] == "refresh_in_progress" and polled == []
    finally:
        news._REFRESH_LOCK.release()
    assert news.background_refresh()["polled_sources"] == ["a"] and polled == [1]
    assert news._REFRESH_LOCK.acquire(blocking=False)
    news._REFRESH_LOCK.release()


def test_the_company_facts_sweep_refreshes_every_symbol_and_logs_one_line(monkeypatch, caplog):
    from app import company_facts
    from app import sec_filings
    asked = []
    monkeypatch.setattr(sec_filings, "store_missing_figures", lambda: asked.append(1) or {"asked": 2, "stored": 1, "symbols": ["ABC"]})      # never SEC from a test
    monkeypatch.setattr(company_facts, "refresh_all", lambda: asked.append(2) or {"symbols": 3, "facts": 40, "ratios": 20, "check_failures": [],
                                                                                 "cautions": [{"symbol": "ABC"}], "errors": {"XYZ": "boom"}})
    with caplog.at_level("INFO", logger="app.background"):
        background.run_company_facts()
    assert asked == [1, 2]          # reports stored without figures are asked again before the facts are rebuilt
    assert [r.getMessage() for r in caplog.records if "company facts" in r.getMessage()] == ["company facts: symbols=3 facts=40 ratios=20 errors=['XYZ'] marks=1"]
    assert [r.getMessage() for r in caplog.records if "missing figures" in r.getMessage()] == ["missing figures: asked=2 stored=1 symbols=['ABC']"]


def test_a_missing_figures_pass_that_fails_does_not_stop_the_facts_sweep(monkeypatch):
    from app import company_facts, sec_filings
    ran = []
    monkeypatch.setattr(sec_filings, "store_missing_figures", lambda: (_ for _ in ()).throw(RuntimeError("sec down")))
    monkeypatch.setattr(company_facts, "refresh_all", lambda: ran.append(1) or {"symbols": 0, "facts": 0, "ratios": 0, "check_failures": [], "errors": {}})
    background.run_company_facts()
    assert ran == [1]


def test_turn_vector_pass_runs_only_when_opted_in(monkeypatch):
    from app import turn_vectors
    passes = []
    monkeypatch.setattr(turn_vectors, "maintain", lambda: passes.append(1) or {"repaired": 1, "embedded": 0})
    monkeypatch.delenv("FINBOT_TURN_VECTORS", raising=False)
    background.run_turn_vectors()
    assert passes == []
    monkeypatch.setenv("FINBOT_TURN_VECTORS", "1")
    background.run_turn_vectors()
    assert passes == [1]
