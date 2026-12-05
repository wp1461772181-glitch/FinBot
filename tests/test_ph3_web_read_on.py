"""12-05, pre-hardcode audit S3 and the M-3 leftover on saving a page.

- A web page longer than its excerpt can be read on: ``web_research`` with query = the page's URL and ``offset``.
- Saving a page that never spells the company's name is no longer refused after he pressed confirm: the card says so
  (``FINBOT_PH3_WEB_SAVE_ENTITY_NOTE``); the refusal itself is tested in test_agent_confirmed_write_failures.py.
"""
import asyncio
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import app.agent_web_research as web
from app.kernel import act, toolrun

URL = "https://example.com/long-report"
BODY = "".join(f"Paragraph {n:04d} revenue was {n} million dollars.\n" for n in range(1200))     # about 50,000 characters


def _page(monkeypatch):
    async def forbidden(*_a, **_k):
        raise AssertionError("a URL read never searches")

    async def fetch(url, limit):
        assert url == URL
        return url, "text/html", f"<html><title>Long report</title><body><p>{BODY}</p></body></html>".encode()
    monkeypatch.setattr(web, "_search", forbidden)
    monkeypatch.setattr(web, "_get_public", fetch)


def _text():
    return web.extract_page(f"<html><title>Long report</title><body><p>{BODY}</p></body></html>", URL,
                            web.datetime.now(web.UTC))["_evidence_text"]


def test_a_plain_url_read_says_how_long_the_page_is_and_where_to_read_on(monkeypatch):
    _page(monkeypatch)
    row = asyncio.run(web._research(URL))["data"][0]
    whole = _text()
    assert row["excerpt"] == whole[:web.MAX_EXCERPT] and row["truncated"] is True
    assert row["chars_total"] == len(whole) and row["next_offset"] == web.MAX_EXCERPT
    assert row["_evidence_text"] == whole


def test_reading_on_returns_the_next_part_and_the_offset_after_it(monkeypatch):
    _page(monkeypatch)
    whole = _text()
    row = asyncio.run(web._research(URL, offset=web.MAX_EXCERPT))["data"][0]
    assert row["excerpt"] == whole[web.MAX_EXCERPT:web.MAX_EXCERPT + web.WEB_PAGE_CHARS]
    assert row["offset"] == web.MAX_EXCERPT and row["chars_total"] == len(whole)
    assert row["next_offset"] == web.MAX_EXCERPT + web.WEB_PAGE_CHARS
    assert row["_evidence_text"] == whole          # a figure from this part is checked against the whole page


def test_the_last_part_has_no_next_offset_and_an_offset_past_the_end_is_empty(monkeypatch):
    _page(monkeypatch)
    whole = _text()
    last = asyncio.run(web._research(URL, offset=len(whole) - 100))["data"][0]
    assert last["excerpt"] == whole[-100:] and last["next_offset"] is None
    beyond = asyncio.run(web._research(URL, offset=len(whole) + 5))["data"]
    assert all(not r.get("next_offset") for r in beyond)


def test_a_short_page_read_from_zero_is_whole():
    row = {"excerpt": "short page", "truncated": False}
    web._page_window(row, 0, url_read=True)
    assert row == {"excerpt": "short page", "truncated": False, "offset": 0, "chars_total": 10, "next_offset": None}


def test_a_search_row_showing_passages_says_how_long_its_page_is():
    row = {"excerpt": "the passages that matched", "_evidence_text": "x" * 9000, "truncated": True}
    web._page_window(row, None)
    assert row["chars_total"] == 9000 and "next_offset" not in row        # a selection: reading on starts from offset 0


def test_offset_needs_the_page_url():
    assert web.WebResearchArgs(query=URL, offset=5000).offset == 5000
    with pytest.raises(ValidationError):
        web.WebResearchArgs(query="Apple revenue", offset=5000)


def test_the_tool_says_how_to_read_on():
    from app.agent_tools import TOOL_REGISTRY
    tool = TOOL_REGISTRY["web_research"]
    assert "offset" in tool.args_schema.model_fields and "next_offset" in tool.description


def test_a_page_read_on_from_its_middle_is_not_what_a_save_would_store():
    run = SimpleNamespace(web_rows={}, new_sets=[], context=SimpleNamespace(owner_hash="o", conversation_id="c"))
    first = {"url": URL, "excerpt": "start", "title": "Long report"}
    toolrun._keep_pages(run, "web_research", {"data": [first]})
    toolrun._keep_pages(run, "web_research", {"data": [{"url": URL, "excerpt": "middle", "offset": 5000}]})
    assert run.web_rows[URL]["excerpt"] == "start" and len(run.new_sets) == 1


# --- the card of a page that never spells the company ---------------------------------------------------------------

PAGE_URL = "https://example.com/apple-q1"
UNNAMED = {"url": PAGE_URL, "title": "苹果一季度财报解读", "excerpt": "这家 iPhone 制造商营收增长 8%。",
           "published_at": "2026-01-05T00:00:00+00:00", "fetched_at": "2026-01-06T00:00:00+00:00", "body_provenance": "page", "truncated": False}
NAMED = {**UNNAMED, "excerpt": "Apple 营收增长 8%。"}


def _card(monkeypatch, page, **args):
    monkeypatch.setattr(act, "_already_saved", lambda *a: None)
    run = SimpleNamespace(context=SimpleNamespace(identity_credential="x" * 64, owner_hash="o", conversation_id="c", bot_id=None, bot_name="",
                                                  tool_scope=None, default_company=None, watchlist=()),
                          user_text="", question="", turn_id="t", web_rows={PAGE_URL: page}, citations=[], proposals=[], question_card=None,
                          carried_sets=[])
    return asyncio.run(act.prepare(run, "ingest_web_source", {"url": PAGE_URL, **args}))


def test_the_card_says_when_the_page_never_spells_the_company(monkeypatch):
    out = _card(monkeypatch, UNNAMED, symbol="AAPL", company="Apple Inc.")
    assert out.display["alternative"].startswith(act.ENTITY_NOTICE.format(names="Apple Inc.」或「AAPL"))
    assert "_notice" not in out.display
    run = SimpleNamespace(context=SimpleNamespace(conversation_id="c"), turn_id="t", started=0, question_card=None, proposals=[])
    result, outcome = act._collect(run, out)
    assert outcome == "proposed" and "Apple Inc.」或「AAPL" in result["data"][0]["notice"]      # the model is told, for Telegram and WeChat


def test_a_page_that_names_the_company_gets_no_note(monkeypatch):
    out = _card(monkeypatch, NAMED, symbol="AAPL", company="Apple Inc.")
    assert "注意" not in out.display["alternative"] and out.notice is None


def test_with_the_switch_off_the_card_is_as_before(monkeypatch):
    monkeypatch.setenv("FINBOT_PH3_WEB_SAVE_ENTITY_NOTE", "off")
    out = _card(monkeypatch, UNNAMED, symbol="AAPL", company="Apple Inc.")
    assert "注意" not in out.display["alternative"] and out.notice is None
