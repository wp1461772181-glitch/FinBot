from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from app.agent_web_research import WebResearchArgs, extract_page, validate_public_url


def test_web_tool_accepts_one_query_or_https_url():
    assert WebResearchArgs(query_or_url="AAPL revenue outlook").query
    assert WebResearchArgs(query_or_url="https://example.com/report").query


@pytest.mark.parametrize("url", [
    "http://example.com/", "https://127.0.0.1/", "https://user@example.com/",
    "https://example.com:8443/", "https://localhost/", "file:///etc/passwd",
])
def test_public_url_validator_rejects_unsafe_targets(url):
    with pytest.raises(ValueError):
        validate_public_url(url)


def test_html_extractor_keeps_page_excerpt_and_does_not_invent_publish_time():
    html = "<html><head><title>Quarter results</title></head><body><script>ignore me</script><p>Revenue rose 12%.</p></body></html>"
    page = extract_page(html, "https://example.com/", datetime(2026, 10, 12, tzinfo=timezone.utc))
    assert page["title"] == "Quarter results"
    assert "Revenue rose 12%." in page["excerpt"]
    assert "ignore me" not in page["excerpt"]
    assert page["published_at"] is None
    assert page["fetched_at"] == "2026-10-12T00:00:00+00:00"


def test_web_research_is_registered_as_one_read_only_agent_tool():
    from app.agent_tools import TOOL_REGISTRY

    assert "web_research" in TOOL_REGISTRY
    fields = TOOL_REGISTRY["web_research"].args_schema.model_fields
    assert set(fields) == {"query", "company", "days_back", "max_results", "offset"}
    assert any(getattr(item, "ge", None) == 1 for item in fields["days_back"].metadata)
    assert any(getattr(item, "le", None) == 365 for item in fields["days_back"].metadata)


def test_literal_url_read_never_calls_search_backend(monkeypatch):
    import asyncio
    import app.agent_web_research as web
    async def forbidden(_query):raise AssertionError("Tavily search must not run")
    async def fetch(url,limit):
        assert url=="https://example.com/report"
        return url,"text/html",b"<html><title>Report</title><body><p>Report body.</p></body></html>"
    monkeypatch.setattr(web,"_search",forbidden)
    monkeypatch.setattr(web,"_get_public",fetch)
    result=asyncio.run(web._research("https://example.com/report"))
    assert result["ok"] and result["data"][0]["url"]=="https://example.com/report"


def test_web_citation_history_restores_owned_snapshot_without_chunk_lookup(monkeypatch):
    from app.agent_chat_stream import _restore_citations

    def forbidden(*_args, **_kwargs):
        raise AssertionError("web citation must not query the knowledge chunk API")
    monkeypatch.setattr("app.knowledge.models.KnowledgeChunk", forbidden, raising=False)
    item={"ordinal": 1, "chunk_id": None, "document_id": None, "title": "Public report",
          "section": "", "source_url": "https://example.com/report", "quote": "Revenue grew 12%.",
          "observed_at": "2026-10-12T00:00:00+00:00", "published_at": None,
          "source_type": "web", "truncated": False}
    restored=_restore_citations([item], "owner-session")
    assert restored == [item]


def test_challenge_pages_are_reported_without_attempting_to_bypass_them():
    from app.agent_web_research import is_challenge_page

    assert is_challenge_page("<title>Verify you are human</title><p>Captcha required</p>")
    assert not is_challenge_page("<title>Annual report</title><p>Revenue increased.</p>")


def test_tavily_is_default_and_missing_key_does_not_fallback(monkeypatch):
    import asyncio
    from app.agent_web_research import _search
    monkeypatch.delenv("WEB_RESEARCH_BACKEND", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    async def run():
        with pytest.raises(ValueError, match="search_backend_key_missing"):
            await _search("AAPL revenue")
    asyncio.run(run())


def test_rfc2822_publisher_time_is_normalized_and_future_time_rejected():
    from app.agent_web_research import _valid_timestamp
    assert _valid_timestamp("Tue, 14 Jul 2026 00:00:00 GMT") == "2026-07-14T00:00:00+00:00"
    assert _valid_timestamp("Tue, 14 Jul 2099 00:00:00 GMT") is None


def test_tavily_json_null_does_not_become_none_evidence(monkeypatch):
    import asyncio
    import httpx
    import app.agent_chat_api as chat_api
    from app.agent_web_research import _search
    monkeypatch.setenv("TAVILY_API_KEY", "unit-test-only")
    monkeypatch.delenv("WEB_RESEARCH_BACKEND", raising=False)
    payload={"results": [{"url": None, "title": None, "content": None, "raw_content": None,
                           "published_date": "Tue, 14 Jul 2026 00:00:00 GMT"}]}
    async def handler(_request): return httpx.Response(200, json=payload)
    monkeypatch.setattr(chat_api, "PinnedPublicTransport", lambda **_kwargs: httpx.MockTransport(handler))
    rows=asyncio.run(_search("AMD news"))
    assert rows == [{"url": "", "title": "", "snippet": "", "raw_content": "",
                     "published_at": "2026-07-14T00:00:00+00:00"}]


def test_public_fetch_validates_every_redirect_hop_before_requesting(monkeypatch):
    import asyncio
    import httpx
    import app.agent_chat_api as chat_api
    from app.agent_web_research import _get_public

    requests=[]
    async def handler(request):
        requests.append(str(request.url))
        return httpx.Response(302,headers={"location":"https://127.0.0.1/private"})
    monkeypatch.setattr(chat_api,"PinnedPublicTransport",lambda **_kwargs:httpx.MockTransport(handler))
    async def run():
        with pytest.raises(ValueError,match="unsafe_public_url"):
            await _get_public("https://example.com/start",limit=100)
    asyncio.run(run())
    assert requests==["https://example.com/start"]


def test_public_fetch_enforces_response_byte_limit(monkeypatch):
    import asyncio
    import httpx
    import app.agent_chat_api as chat_api
    from app.agent_web_research import _get_public

    async def handler(_request):return httpx.Response(200,headers={"content-type":"text/html"},content=b"12345")
    monkeypatch.setattr(chat_api,"PinnedPublicTransport",lambda **_kwargs:httpx.MockTransport(handler))
    async def run():
        with pytest.raises(ValueError,match="response_too_large"):
            await _get_public("https://example.com/",limit=4)
    asyncio.run(run())


def test_public_fetch_never_replays_cookies_from_page_responses(monkeypatch):
    import asyncio
    import httpx
    import app.agent_chat_api as chat_api
    from app.agent_web_research import _get_public

    seen=[]
    async def handler(request):
        seen.append(request.headers.get("cookie"))
        if len(seen)==1:return httpx.Response(302,headers={"location":"https://example.com/final","set-cookie":"session=private"})
        return httpx.Response(200,headers={"content-type":"text/html"},content=b"<p>Public</p>")
    monkeypatch.setattr(chat_api,"PinnedPublicTransport",lambda **_kwargs:httpx.MockTransport(handler))
    async def run():await _get_public("https://example.com/start",limit=100)
    asyncio.run(run())
    assert seen==[None,None]


def test_oversized_search_response_retries_without_raw_content_instead_of_failing(monkeypatch):
    """S5 live acceptance: one long article makes Tavily's raw_content larger than the response
    cap (195 kB for 'Apple revenue news'), so the whole search used to fail as
    web_research_unavailable.  The retry asks for snippets only; each page is then read through the
    normal bounded public fetch."""
    import asyncio
    import app.agent_web_research as web
    asked = []

    async def search(query, include_raw_content=True, **_typed_args):
        asked.append(include_raw_content)
        if include_raw_content:
            raise ValueError("response_too_large")
        return [{"url": "https://example.com/apple", "title": "Apple revenue", "snippet": "Apple revenue rose.",
                 "raw_content": "", "published_at": "2026-10-12T00:00:00+00:00"}]

    async def fetch(url, limit):
        return url, "text/html", b"<html><title>Apple revenue</title><body><p>Apple revenue rose 6%.</p></body></html>"

    monkeypatch.setattr(web, "_search", search)
    monkeypatch.setattr(web, "_get_public", fetch)
    result = asyncio.run(web._research("Apple revenue news"))
    assert result["ok"] and result["data"][0]["url"] == "https://example.com/apple"
    assert "Apple revenue rose 6%." in result["data"][0]["excerpt"]
    assert result["data"][0]["body_provenance"] == "public_page_fetch"
    assert asked == [True, False]


def test_other_search_failures_are_not_retried(monkeypatch):
    """GUARD: only the size failure has a degraded retry; an unavailable backend stays one call."""
    import asyncio
    import app.agent_web_research as web
    asked = []

    async def search(query, include_raw_content=True, **_typed_args):
        asked.append(include_raw_content)
        raise ValueError("search_backend_unavailable")

    monkeypatch.setattr(web, "_search", search)
    with pytest.raises(ValueError, match="search_backend_unavailable"):
        asyncio.run(web._research("Apple revenue news"))
    assert asked == [True]


def test_search_can_ask_tavily_for_snippets_only(monkeypatch):
    """The degraded request really leaves raw content out, and keeps the news topic and bounds."""
    import asyncio
    import json
    import httpx
    import app.agent_chat_api as chat_api
    from app.agent_web_research import _search
    monkeypatch.setenv("TAVILY_API_KEY", "unit-test-only")
    monkeypatch.delenv("WEB_RESEARCH_BACKEND", raising=False)
    bodies = []

    async def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"results": []})

    monkeypatch.setattr(chat_api, "PinnedPublicTransport", lambda **_kwargs: httpx.MockTransport(handler))
    asyncio.run(_search("AMD news"))
    asyncio.run(_search("AMD news", include_raw_content=False))
    assert [body["include_raw_content"] for body in bodies] == [True, False]
    assert all(body["topic"] == "news" and body["max_results"] == 5 for body in bodies)


# --- S6: relevance-based excerpt ----------------------------------------------------------------
# Live S5 failure: the tool fetches up to MAX_EXCERPT characters of page text, but the chat layer
# cuts every string field to its first 700 characters by position, so the sentence that names the
# requested metric never reached the evidence gate.  The tool now builds the (<= 700 character)
# excerpt from the passages that match the query; the gate itself is unchanged.

LEAD = "Cupertino hosted its annual developer event on Thursday."
APPLE_HIT = "Apple said revenue rose 6% to $94.9 billion in the quarter, led by services."


def _filler(index):
    return f"Paragraph {index} describes venue logistics, parking and session schedules for attendees."


def _long_text(hit, *, before=30, after=8):
    return " ".join([LEAD, *(_filler(i) for i in range(before)), hit, *(_filler(100 + i) for i in range(after))])


def _article_html(title, hit, *, before=30, after=8):
    paragraphs = [LEAD, *(_filler(i) for i in range(before)), hit, *(_filler(100 + i) for i in range(after))]
    return f"<html><head><title>{title}</title></head><body>" + "".join(f"<p>{p}</p>" for p in paragraphs) + "</body></html>"


def _fake_web(monkeypatch, rows, pages=None):
    import app.agent_web_research as web
    pages = pages or {}

    async def search(_query, include_raw_content=True, **_typed_args):
        return rows

    async def fetch(url, limit):
        body = pages[url]
        if isinstance(body, Exception):
            raise body
        return url, "text/html", body.encode()

    monkeypatch.setattr(web, "_search", search)
    monkeypatch.setattr(web, "_get_public", fetch)
    return web


def _row(url, title, *, raw="", snippet="A search snippet that is only a lead."):
    return {"url": url, "title": title, "snippet": snippet, "raw_content": raw,
            "published_at": "2026-10-12T00:00:00+00:00"}


def _pieces_are_verbatim(excerpt, text):
    return all(piece in text for piece in excerpt.split(" … "))


def test_focus_excerpt_keeps_the_sentence_that_names_the_requested_metric():
    from app.agent_web_research import focus_excerpt
    text = _long_text(APPLE_HIT)
    assert text.index(APPLE_HIT) > 1500 and len(text) > 2000
    out = focus_excerpt(text, "Apple revenue news")
    assert len(out) <= 4000
    assert APPLE_HIT in out
    assert out.startswith(LEAD)                      # the first sentence is kept while the budget allows
    assert out.index(LEAD) < out.index(APPLE_HIT)    # original order
    assert " … " not in out                          # the widened budget covers lead-to-hit contiguously, nothing is skipped
    assert _pieces_are_verbatim(out, text)


def test_focus_excerpt_is_unchanged_when_nothing_matches_or_no_term_is_usable():
    from app.agent_web_research import focus_excerpt
    text = _long_text("The keynote closed with a demonstration of new camera hardware.")
    assert focus_excerpt(text, "Apple revenue news") == text      # no sentence names Apple or revenue
    assert focus_excerpt(text, "latest news") == text             # only generic words: no usable term
    chatter = _long_text("The latest news from the venue is that parking is full.")
    assert focus_excerpt(chatter, "latest news") == chatter       # ... even when the text uses those words
    cn_chatter = _long_text("会场外的新闻报道称停车位已经满了。")
    assert focus_excerpt(cn_chatter, "最新 新闻报道") == cn_chatter
    assert focus_excerpt(cn_chatter, "新闻报道") == cn_chatter
    assert focus_excerpt(text, "") == text
    assert focus_excerpt("", "Apple revenue") == ""
    short = "Apple revenue rose 6%."
    assert focus_excerpt(short, "Apple revenue") == short         # already within the bound


def test_focus_excerpt_matches_case_insensitively_and_by_metric_synonym_group():
    from app.agent_web_research import focus_excerpt
    upper = _long_text("APPLE REPORTED REVENUE OF $94.9 BILLION.")
    assert "APPLE REPORTED REVENUE OF $94.9 BILLION." in focus_excerpt(upper, "apple revenue")
    # The evidence gate treats revenue / sales / 营收 / 收入 / 营业收入 as one group; so does the excerpt.
    sales = _long_text("Apple's net sales were $94.9 billion for the September quarter.")
    assert "Apple's net sales were $94.9 billion" in focus_excerpt(sales, "Apple revenue news")
    cjk_hit = "苹果公司本季度营业收入同比增长6%，达到949亿美元。"
    assert cjk_hit in focus_excerpt(_long_text(cjk_hit), "Apple revenue news",company="苹果")
    eps = _long_text("Apple's earnings per share came in at $1.64.")
    assert "Apple's earnings per share came in at $1.64." in focus_excerpt(eps, "Apple EPS")


def test_focus_excerpt_follows_the_gate_when_one_phrase_asks_for_two_metric_groups():
    """'earnings per share' makes the gate require both the profit and the EPS group."""
    from app.agent_web_research import focus_excerpt
    profit = "Apple's net income was $23.6 billion for the quarter."
    eps = "Apple's EPS came in at $1.64 for the period."
    text = " ".join(["Opening remarks came first.", *(_filler(i) for i in range(14)), profit,
                     *(_filler(50 + i) for i in range(14)), eps, *(_filler(90 + i) for i in range(6))])
    out = focus_excerpt(text, "Apple earnings per share", limit=250)
    assert len(out) <= 250 and profit in out and eps in out


def test_focus_excerpt_understands_cjk_terms_with_and_without_spaces():
    from app.agent_web_research import focus_excerpt
    lead = "苹果公司周四在库比蒂诺举行年度开发者活动。"
    filler = [f"第{i}段介绍了活动场地、停车安排和各场分会的日程安排，与财务数据无关。" for i in range(30)]
    hit = "苹果公司本季度营收同比增长6%，达到949亿美元，服务业务贡献明显。"
    text = lead + "".join(filler) + hit + "".join(f"补充{i}段继续介绍会场的其他安排。" for i in range(8))
    assert text.index(hit) > 1000
    for query in ("苹果 营收 新闻", "苹果营收新闻", "帮我找一下跟苹果营收相关的新闻报道"):
        out = focus_excerpt(text, query, company="Apple")
        assert hit in out, query
        assert len(out) <= 4000 and out.startswith(lead) and _pieces_are_verbatim(out, text)
    assert hit in focus_excerpt(text, "AAPL revenue",company="苹果")             # ticker and metric words in another script


def test_focus_excerpt_covers_every_requested_term_before_it_fills_the_budget():
    from app.agent_web_research import focus_excerpt
    sentences = ["Apple opened the developer conference in Cupertino."]
    sentences += [f"Apple engineers presented session {i} about tooling and the new SDK." for i in range(12)]
    revenue_only = "Revenue grew 6% year over year, the company said."
    sentences.append(revenue_only)
    text = " ".join(sentences)
    out = focus_excerpt(text, "Apple revenue", limit=200)
    assert len(out) <= 200 and revenue_only in out and "Apple" in out
    assert _pieces_are_verbatim(out, text)


def test_focus_excerpt_prefers_the_passage_with_more_distinct_query_terms():
    from app.agent_web_research import focus_excerpt
    single = "Revenue was discussed briefly."
    double = "Apple revenue rose 6% on iPhone demand."
    text = " ".join(["Opening remarks came first.", single, "Unrelated filler about venue logistics here.",
                     double, "Closing remarks ended the call."])
    out = focus_excerpt(text, "Apple revenue", limit=len(double) + len("Opening remarks came first.") + 6)
    assert double in out and single not in out


def test_focus_excerpt_keeps_the_first_sentence_ahead_of_further_matches():
    from app.agent_web_research import focus_excerpt
    hit = "Revenue grew 6% year over year."
    text = " ".join([LEAD, *(f"Apple engineer {i} presented a session." for i in range(20)), hit])
    out = focus_excerpt(text, "Apple revenue", limit=170)
    assert len(out) <= 170 and out.startswith(LEAD) and hit in out


def test_focus_excerpt_does_not_cut_a_requested_term_in_two():
    from app.agent_web_research import focus_excerpt
    cjk = "介" * 347 + "营收增长明显" + "安" * 1500      # the hard cut would fall between 营 and 收
    out = focus_excerpt(cjk, "营收")
    assert len(out) <= 4000 and "营收增长明显" in out
    latin = "Apple " + "ab " * 113 + "net income rose 6% in the period " + "cd " * 400   # a space cut would split the phrase
    out = focus_excerpt(latin, "Apple net income")
    assert len(out) <= 4000 and "net income rose 6%" in out


def test_focus_excerpt_fills_the_budget_by_score_before_it_adds_plain_text():
    from app.agent_web_research import focus_excerpt
    hit, extra = "Apple revenue rose 6%.", "Apple also opened a new store."
    text = " ".join([LEAD, *(f"Filler line {i}." for i in range(10)), hit, *(f"Filler line {20 + i}." for i in range(5)),
                     extra, *(f"Filler line {40 + i}." for i in range(5))])
    out = focus_excerpt(text, "Apple revenue", limit=150)
    assert len(out) <= 150 and out.startswith(LEAD) and hit in out and extra in out


def test_focus_excerpt_uses_explicit_company_for_alias_spellings():
    from app.agent_web_research import focus_excerpt
    english = "Apple opened a new store in Paris."
    chinese = "苹果公司在巴黎新开了一家零售店。"
    for hit, query in ((english, "AAPL news"), (chinese, "Apple news"), (english, "苹果 新闻")):
        out = focus_excerpt(_long_text(hit), query,company="苹果" if "苹果" in hit else "Apple")
        assert len(out) <= 4000 and hit in out, query


def test_focus_excerpt_short_terms_match_whole_words_only():
    from app.agent_web_research import focus_excerpt
    steps, real = "Epsilon Systems hired new engineers.", "EPS came in at $1.64."
    text = " ".join(["Opening line.", steps, *(f"Filler {i}." for i in range(30)), real])
    out = focus_excerpt(text, "EPS", limit=60)
    assert real in out and steps not in out and len(out) <= 60


def test_focus_excerpt_never_exceeds_the_bound_and_never_invents_text():
    from app.agent_web_research import focus_excerpt
    cases = {
        "one unpunctuated line": " ".join(["alpha"] * 700) + " revenue " + " ".join(["omega"] * 300),
        "cjk without punctuation": "介绍" * 800 + "营收增长" + "安排" * 300,
        "many short lines": "\n".join(("Apple revenue line %d" % i) if i % 7 == 0 else f"line {i}" for i in range(900)),
        "every sentence matches": " ".join(f"Apple revenue statement {i} was published today." for i in range(120)),
        "one huge matching sentence": "Apple " + "growth " * 400 + "revenue " + "growth " * 100,
        # G2-B1: the company-beside-the-metric rule must keep both properties as well
        "another company's revenue sentence beside an Apple lead": " ".join(
            [APPLE_LEAD, SAMSUNG, SUBJECTLESS, *(_filler(i) for i in range(40))]),
        "metric sentences that each need their neighbour": " ".join(
            f"Apple chief executive spoke on call {i}. The company's revenue rose {i}% in the period." for i in range(60)),
        "a metric sentence first, the company after it": " ".join(
            [SUBJECTLESS, APPLE_LEAD, *(_filler(i) for i in range(40))]),
    }
    for name, text in cases.items():
        for limit in (700, 300, 90):
            out = focus_excerpt(text, "Apple revenue news", limit=limit)
            assert 0 < len(out) <= limit, (name, limit, len(out))
            assert _pieces_are_verbatim(out, text), (name, limit)


def test_focus_excerpt_term_groups_are_the_ones_the_evidence_gate_uses():
    from app.agent_web_research import METRIC_GROUPS
    from app.agent_workflow.evidence import METRIC_GROUPS as gate_metrics
    assert gate_metrics is METRIC_GROUPS
    import inspect
    from app.agent_workflow import evidence
    assert 'company_directory' not in inspect.getsource(evidence)


def test_web_research_returns_the_matching_passages_not_the_leading_characters(monkeypatch):
    import asyncio
    url = "https://example.com/apple-results"
    web = _fake_web(monkeypatch, [_row(url, "Apple results: a closer look")],
                    {url: _article_html("Apple results: a closer look", APPLE_HIT)})
    result = asyncio.run(web.web_research.coroutine(query_or_url="Apple revenue news"))
    row = result["data"][0]
    assert result["ok"] and row["body_provenance"] == "public_page_fetch"
    assert len(row["excerpt"]) <= 4000
    assert APPLE_HIT in row["excerpt"] and row["excerpt"].startswith(LEAD)
    assert row["truncated"] is False                 # the widened budget now covers this page in full


def test_web_research_applies_the_same_selection_to_extracted_and_fallback_content(monkeypatch):
    import asyncio
    raw_text = _long_text(APPLE_HIT)
    extracted, broken = "https://example.com/extracted", "https://example.com/broken"
    web = _fake_web(
        monkeypatch,
        [_row(extracted, "Extracted", raw=raw_text), _row(broken, "Broken page", raw=raw_text)],
        {extracted: _article_html("Extracted", "Unrelated filler only."), broken: ValueError("upstream_unavailable")})
    rows = asyncio.run(web.web_research.coroutine(query_or_url="Apple revenue news"))["data"]
    assert [row["body_provenance"] for row in rows] == ["tavily_extracted_content"] * 2
    for row in rows:
        assert len(row["excerpt"]) <= 4000 and APPLE_HIT in row["excerpt"] and row["truncated"] is False


def test_web_research_leaves_a_page_without_any_match_exactly_as_before(monkeypatch):
    import asyncio
    from app.agent_web_research import MAX_EXCERPT
    url = "https://example.com/camera"
    html = _article_html("Camera hardware", "The keynote closed with a demonstration of new camera hardware.")
    web = _fake_web(monkeypatch, [_row(url, "Camera hardware")], {url: html})
    row = asyncio.run(web.web_research.coroutine(query_or_url="Apple revenue news"))["data"][0]
    assert 2000 < len(row["excerpt"]) <= MAX_EXCERPT
    assert row["excerpt"].startswith(LEAD)
    assert row["excerpt"] == web.extract_page(html, url, datetime(2026, 10, 12, tzinfo=timezone.utc))["excerpt"]


def test_web_research_exact_url_read_keeps_the_leading_characters(monkeypatch):
    import asyncio
    url = "https://example.com/apple-results"
    web = _fake_web(monkeypatch, [], {url: _article_html("Apple results", APPLE_HIT)})
    row = asyncio.run(web.web_research.coroutine(query_or_url=url))["data"][0]
    assert len(row["excerpt"]) > 2000 and row["excerpt"].startswith(LEAD)
    assert APPLE_HIT in row["excerpt"]               # still inside the page text; nothing was focused


def test_revenue_sentence_survives_bounding_and_the_unchanged_gate_accepts_it(monkeypatch):
    """The live S5 failure end to end at the unit level: three long pages whose revenue sentence is
    far from the top.  Bounded exactly as the chat layer bounds it, the unchanged evidence gate
    must see the metric (before the fix: requested_metric_missing:revenue)."""
    import asyncio
    from app.agent_chat_stream import bounded_tool_result
    from app.agent_workflow.graph import deterministic_confidence_gate
    urls = [f"https://news.example.com/apple-{n}" for n in (1, 2, 3)]
    rows = [_row(url, f"Apple headline {n}", snippet="s" * 900) for n, url in enumerate(urls, 1)]
    pages = {url: _article_html(f"Apple headline {n}", APPLE_HIT, before=25 + n) for n, url in enumerate(urls, 1)}
    web = _fake_web(monkeypatch, rows, pages)
    result = asyncio.run(web.web_research.coroutine(query_or_url="Apple revenue news"))
    bounded = bounded_tool_result(result)
    assert all(APPLE_HIT in row["excerpt"] for row in bounded["data"]) and len(bounded["data"]) == 3
    assert deterministic_confidence_gate("Apple revenue news", bounded, [], ["AAPL"],company="Apple") == (True, "heuristic_coverage_pass")


# --- G2-B1 / item 8: a metric sentence needs the company next to it ------------------------------
# The gate pools the text of all rows and asks for the metric and for the company anywhere in it,
# so an excerpt made of "an Apple headline" plus "the company's revenue rose 20%" (a sentence
# that, on the page, followed a sentence about another company) passed as Apple revenue.  The
# excerpt is therefore chosen so that, when the query names a company and a metric, a metric
# sentence is only shown together with a sentence that names the company.

APPLE_LEAD = "Apple unveiled its new iPhone lineup at an event in Cupertino on Tuesday."
SAMSUNG = "Samsung said on Wednesday that it would raise prices for its Galaxy phones next year."
SUBJECTLESS = "The company's revenue rose 20% year over year, helped by strong demand and pricing."
MENTION = "Apple chief executive Tim Cook spoke to analysts after the close on Thursday."
METRIC_NEXT = "The company's revenue rose 6% to $94.9 billion in the quarter, led by services."


def _fillers(count, start=0):
    return [_filler(start + index) for index in range(count)]


def test_focus_excerpt_keeps_a_metric_sentence_that_follows_another_companys_sentence_and_carries_its_context():
    """Wordlist cleanup (b): Apple lead, a Samsung sentence, then 'the company's revenue rose 20%'.
    The revenue sentence has no company beside it, so it is demoted - not dropped.  With budget
    to spare it is shown, together with the sentence before it, after the anchored lead."""
    from app.agent_web_research import focus_excerpt
    text = " ".join([APPLE_LEAD, SAMSUNG, SUBJECTLESS, *_fillers(60)])
    assert len(text) > 4000
    out = focus_excerpt(text, "Apple revenue news")
    assert out.startswith(APPLE_LEAD) and len(out) <= 4000 and _pieces_are_verbatim(out, text)
    assert f"{SAMSUNG} {SUBJECTLESS}" in out                  # kept, with its previous sentence for context


def test_focus_excerpt_demoted_metric_sentences_only_get_the_budget_the_anchored_ones_leave():
    """Anchored sentences (the company named in or right before the metric sentence) are packed first;
    a demoted one then takes what is left - with its previous sentence when both fit, alone when not."""
    from app.agent_web_research import focus_excerpt
    anchored_metric = "Apple revenue rose 6% in the period, the company said."
    text = " ".join([APPLE_LEAD, SAMSUNG, SUBJECTLESS, *_fillers(5), anchored_metric, *_fillers(5, 50)])
    assert len(text) > 1000
    tight = focus_excerpt(text, "Apple revenue news", limit=150)       # room for the anchored pair only
    assert APPLE_LEAD in tight and anchored_metric in tight and "revenue rose 20%" not in tight
    alone = focus_excerpt(text, "Apple revenue news", limit=250)       # room for the demoted sentence, not its neighbour
    assert SUBJECTLESS in alone and SAMSUNG not in alone and anchored_metric in alone
    both = focus_excerpt(text, "Apple revenue news", limit=400)        # room for the demoted sentence with its neighbour
    assert f"{SAMSUNG} {SUBJECTLESS}" in both and anchored_metric in both
    for out in (tight, alone, both):
        assert out.index(APPLE_LEAD) < out.index(anchored_metric) and _pieces_are_verbatim(out, text)
    assert alone.index(SUBJECTLESS) < alone.index(anchored_metric)    # original order is kept


def test_focus_excerpt_keeps_a_metric_sentence_together_with_the_sentence_that_names_the_company():
    """RED: the sentence before the metric sentence names Apple.  It is eligible, and the sentence
    before it is carried along (verbatim, adjacent) even though plain fill would not reach it."""
    from app.agent_web_research import focus_excerpt
    apples = [f"Apple engineers presented session {i} about tooling and the new SDK." for i in range(14)]
    text = " ".join([LEAD, *apples, *_fillers(10), MENTION, METRIC_NEXT, *_fillers(8, 100)])
    out = focus_excerpt(text, "Apple revenue news")
    assert f"{MENTION} {METRIC_NEXT}" in out
    assert len(out) <= 4000 and _pieces_are_verbatim(out, text)


def test_focus_excerpt_fill_takes_demoted_metric_sentences_before_plain_text():
    """Many metric sentences about other companies (demoted): they are not dropped.  The fill phase
    takes them, in original order, ahead of plain filler text, after the anchored lead."""
    from app.agent_web_research import focus_excerpt
    others = [f"Samsung revenue rose {n}% in the period, the company said." for n in range(8, 20)]
    text = " ".join([APPLE_LEAD, *_fillers(1), *others, *_fillers(30, 50)])
    out = focus_excerpt(text, "Apple revenue news", limit=600)
    assert len(text) > 600 and len(out) <= 600
    assert out.startswith(APPLE_LEAD) and others[0] in out and others[3] in out
    assert _filler(50) not in out                    # the budget went to the metric sentences, not to filler
    assert [out.index(sentence) for sentence in others if sentence in out] == sorted(
        out.index(sentence) for sentence in others if sentence in out)
    assert _pieces_are_verbatim(out, text)


def test_focus_excerpt_a_metric_sentence_that_names_the_company_itself_needs_no_neighbour():
    """GUARD: the existing case, kept (also with the company only as a ticker)."""
    from app.agent_web_research import focus_excerpt
    for hit, query in ((APPLE_HIT, "Apple revenue news"), ("AAPL revenue rose 6% in the quarter.", "Apple revenue"),
                       ("苹果公司本季度营收同比增长6%，达到949亿美元。", "Apple revenue")):
        text = _long_text(hit)
        assert hit in focus_excerpt(text, query,company="苹果" if "苹果" in hit else "AAPL" if hit.startswith("AAPL") else "Apple"), (hit, query)


def test_focus_excerpt_query_without_a_company_or_without_a_metric_is_unchanged():
    """GUARD: the ranking needs a company AND a metric in the query; whichever the query, a metric
    sentence is no longer dropped for lack of a company beside it."""
    from app.agent_web_research import focus_excerpt
    text = " ".join([LEAD, *_fillers(60), SUBJECTLESS, *_fillers(8, 100)])
    assert len(text) > 4000
    assert SUBJECTLESS in focus_excerpt(text, "revenue news")          # no company in the query
    assert SUBJECTLESS in focus_excerpt(text, "Samsung revenue")       # demoted, but kept: its metric is still uncovered
    text = " ".join([LEAD, *_fillers(60), "Apple opened a new store in Paris.", *_fillers(8, 100)])
    assert "Apple opened a new store in Paris." in focus_excerpt(text, "Apple news")   # no metric in the query


def test_a_subjectless_revenue_sentence_beside_another_company_is_now_shown_to_the_model(monkeypatch):
    """Wordlist cleanup (b), end to end: the excerpt is no longer filtered by the neighbour rule, so
    the Samsung paragraph's revenue sentence reaches the model with its context.  Whose figure it
    is, is the model's reading (and the user's, through the citation); the pooled-text gate is
    not asserted here."""
    import asyncio
    from app.agent_chat_stream import bounded_tool_result
    url = "https://news.example.com/roundup"
    paragraphs = [APPLE_LEAD, SAMSUNG, SUBJECTLESS, *_fillers(30)]
    page = ("<html><head><title>Phone roundup</title></head><body>"
            + "".join(f"<p>{text}</p>" for text in paragraphs) + "</body></html>")
    web = _fake_web(monkeypatch, [_row(url, "Phone roundup")], {url: page})
    bounded = bounded_tool_result(asyncio.run(web.web_research.coroutine(query_or_url="Apple revenue news")))
    excerpt = bounded["data"][0]["excerpt"]
    assert "revenue rose 20%" in excerpt and "Samsung said on Wednesday" in excerpt and excerpt.startswith(APPLE_LEAD)


def test_focus_excerpt_a_leading_metric_sentence_that_names_no_company_is_not_the_lead():
    """The first sentence is normally kept as the lead; a metric sentence about nobody is demoted, so
    it is not kept as the lead ahead of anchored sentences.  Nothing precedes it, so no neighbour
    can anchor it.  Under a tight budget the anchored sentence wins; with room it is shown too."""
    from app.agent_web_research import focus_excerpt
    anchored_metric = "Apple revenue rose 6% in the period, the company said."
    text = " ".join([SUBJECTLESS, APPLE_LEAD, anchored_metric, *_fillers(30)])
    tight = focus_excerpt(text, "Apple revenue news", limit=169)       # holds the two anchored sentences, not the lead as well
    anchored_block = f"{APPLE_LEAD} {anchored_metric}"
    # Invariants (not an exact string: leftover budget may be filled with plain sentences, by the
    # ordinary fill semantics): the excerpt opens with the anchored lead and its metric sentence,
    # the subjectless metric sentence neither leads nor takes their place, and whatever follows the
    # anchored block is only whole plain filler sentences.
    assert len(tight) <= 169
    assert tight.startswith(anchored_block)
    assert not tight.startswith(SUBJECTLESS) and SUBJECTLESS not in tight
    tail = [piece.strip() for piece in tight[len(anchored_block):].split("…") if piece.strip()]
    assert all(any(piece in filler for filler in _fillers(30)) for piece in tail)
    roomy = focus_excerpt(text, "Apple revenue news", limit=250)       # room: demoted, not dropped
    assert roomy.startswith(SUBJECTLESS) and anchored_metric in roomy


def test_focus_excerpt_is_not_empty_when_every_sentence_is_a_metric_sentence_about_nobody():
    """A page made only of revenue statements that never name the company used to come back empty
    (the row was dropped as without excerpt).  Those sentences are demoted, not dropped: the
    budget is filled with them, and the model reads whose figures they are."""
    from app.agent_web_research import _focus_source, focus_excerpt
    text = " ".join(f"The company's revenue rose {i}% year over year." for i in range(60))
    assert 700 < len(text) <= 4000
    assert focus_excerpt(text, "Apple revenue news") == text           # fits: returned as it is
    source = {"excerpt": text}
    _focus_source(source, "Apple revenue news")
    assert source["excerpt"] == text and "truncated" not in source
    small = focus_excerpt(text, "Apple revenue news", limit=300)       # does not fit: filled with them
    assert 0 < len(small) <= 300 and _pieces_are_verbatim(small, text)
    assert small.startswith("The company's revenue rose 0%")


def test_focus_excerpt_demotion_never_breaks_the_bound_the_order_or_verbatim_text():
    """Property (seeded): over random pages of Apple sentences, subjectless revenue sentences,
    other companies' revenue sentences and filler, output stays within the bound and is made of
    verbatim pieces in original order, and a page that fits comes back unchanged (nothing is
    dropped for lack of a company beside a metric sentence any more)."""
    import random
    from app.agent_web_research import focus_excerpt
    pools = {
        "apple": [f"Apple engineers presented session {i} about tooling and the new SDK." for i in range(40)],
        "apple_metric": [f"Apple revenue rose {i}% in the period, the company said." for i in range(40)],
        "subjectless": [f"The company's revenue rose {i}% year over year on strong demand." for i in range(40)],
        "other": [f"Samsung said revenue fell {i}% in the quarter on weak phone demand." for i in range(40)],
        "filler": [f"Paragraph {i} describes venue logistics, parking and schedules for attendees." for i in range(40)],
    }
    for seed in range(120):
        rng = random.Random(seed)
        kinds = [rng.choice(list(pools)) for _ in range(rng.randint(10, 80))]
        used = {kind: iter(rng.sample(pool, len(pool))) for kind, pool in pools.items()}
        sentences = [next(used[kind]) for kind in kinds]
        text = " ".join(sentences)
        for limit in (700, 300, 120):
            out = focus_excerpt(text, "Apple revenue news", limit=limit)
            assert len(out) <= max(limit, len(text) if len(text) <= limit else 0)
            assert _pieces_are_verbatim(out, text), (seed, limit)
            if len(text) <= limit:
                assert out == text                                 # a page that fits is never filtered
                continue
            positions = [text.index(piece) for piece in out.split(" … ")]
            assert positions == sorted(positions), (seed, limit)    # original order


# --- G2-B1: the truncated flag of a fallback row is computed before the cut ----------------------

def test_search_says_when_it_cut_the_raw_content_of_a_result(monkeypatch):
    """RED: _search keeps MAX_EXCERPT characters of raw_content and the caller could no longer
    tell whether anything was cut (len(raw) > MAX_EXCERPT is false after the cut)."""
    import asyncio
    import httpx
    import app.agent_chat_api as chat_api
    from app.agent_web_research import MAX_EXCERPT, _search
    monkeypatch.setenv("TAVILY_API_KEY", "unit-test-only")
    monkeypatch.delenv("WEB_RESEARCH_BACKEND", raising=False)
    payload = {"results": [
        {"url": "https://example.com/long", "title": "Long", "content": "s", "raw_content": "a" * (MAX_EXCERPT + 700)},
        {"url": "https://example.com/exact", "title": "Exact", "content": "s", "raw_content": "b" * MAX_EXCERPT},
        {"url": "https://example.com/short", "title": "Short", "content": "s", "raw_content": "c" * 300}]}

    async def handler(_request):
        return httpx.Response(200, json=payload)

    monkeypatch.setattr(chat_api, "PinnedPublicTransport", lambda **_kwargs: httpx.MockTransport(handler))
    long_row, exact_row, short_row = asyncio.run(_search("Apple news"))
    assert len(long_row["raw_content"]) == MAX_EXCERPT and long_row["raw_content_truncated"] is True
    assert "raw_content_truncated" not in exact_row and "raw_content_truncated" not in short_row


def test_fallback_row_is_truncated_exactly_when_the_search_text_was_cut(monkeypatch):
    """RED: a page that cannot be fetched falls back to the search engine's text.  The row said
    truncated=False for text that _search had cut at 5,000 characters."""
    import asyncio
    from app.agent_web_research import MAX_EXCERPT
    cut_url, whole_url = "https://example.com/cut", "https://example.com/whole"
    cut = {**_row(cut_url, "Cut", raw=("alpha " * 900)[:MAX_EXCERPT]), "raw_content_truncated": True}
    whole = _row(whole_url, "Whole", raw="alpha " * 100)
    web = _fake_web(monkeypatch, [cut, whole],
                    {cut_url: ValueError("upstream_unavailable"), whole_url: ValueError("upstream_unavailable")})
    rows = asyncio.run(web.web_research.coroutine(query_or_url="Apple revenue news"))["data"]
    assert [row["body_provenance"] for row in rows] == ["tavily_extracted_content"] * 2
    assert [row["truncated"] for row in rows] == [True, False]


def test_focus_excerpt_does_not_filter_analysts_reuters_management_subjects():
    from app.agent_web_research import focus_excerpt
    lead = "Nvidia reported record financial results for the quarter."
    reuters = "Reuters reported revenue of $30 billion."
    analysts = "Analysts expect revenue to reach $12B."
    mgmt = "Management guided Q4 margin to 75%."
    # Under titled heading, analyst expectations at index 0 are preserved
    out_analysts = focus_excerpt(f"{analysts} Further details followed.", "NVDA revenue", heading="Nvidia Earnings", company="Nvidia")
    assert analysts in out_analysts

    # Following company lead, Reuters and Management sentences are preserved
    text = f"{lead} {reuters} {lead} {mgmt}"
    out = focus_excerpt(text, "NVDA revenue margin", heading="Nvidia", company="Nvidia")
    assert reuters in out
    assert mgmt in out


def test_research_named_span_leaves_out_undated_and_old_pages(monkeypatch):
    monkeypatch.setenv("FINBOT_PH2_WEB_DATE_SOFT", "off")   # the old contract (an undated page is left out); the PH2 behaviour is in test_ph2_tier2.py
    import asyncio
    from datetime import datetime, timezone, timedelta
    import app.agent_web_research as web

    # _research measures the span against the real clock (fetched_at), so the fixture is built from the same clock;
    # a pinned date let the "fresh" page fall outside the 7-day span once the real date moved on.
    now = datetime.now(timezone.utc)
    old_time = (now - timedelta(days=30)).isoformat()
    fresh_time = (now - timedelta(days=2)).isoformat()

    rows = [
        {"url": "https://example.com/undated", "title": "Undated News", "snippet": "snippet",
         "raw_content": "Undated news content", "published_at": None},
        {"url": "https://example.com/fresh", "title": "Fresh News", "snippet": "snippet",
         "raw_content": "Fresh news content", "published_at": fresh_time},
        {"url": "https://example.com/old", "title": "Old News", "snippet": "snippet",
         "raw_content": "Old news content", "published_at": old_time},
    ]

    async def search(query, include_raw_content=True, max_results=5, days_back=None):
        return [r for r in rows if r["published_at"] is None or web.published_within(r["published_at"], days_back, now)]

    async def fetch(url, limit):
        return url, "text/html", b"<html><body><p>News body</p></body></html>"

    monkeypatch.setattr(web, "_search", search)
    monkeypatch.setattr(web, "_get_public", fetch)

    res = asyncio.run(web._research("NVDA news", days_back=7))
    assert res["ok"]
    urls = [r["url"] for r in res["data"]]
    # A named span is a strict freshness contract (see tests/test_freshness.py): a page
    # with no readable date cannot be shown to be inside it, so it is left out, as is
    # the dated page outside the span.  Undated pages are kept when no span is named.
    assert "https://example.com/undated" not in urls
    assert "https://example.com/fresh" in urls
    assert "https://example.com/old" not in urls


def test_a_complete_short_page_in_long_markup_is_not_marked_truncated():
    """The page text decides whether the excerpt was cut: a one-sentence article inside 10 KB of empty markup is complete."""
    from app.agent_web_research import MAX_EXCERPT
    markup = '<span class="nav-item" data-track="menu"></span>' * 200
    html = f"<html><head><title>Short</title></head><body>{markup}<p>Revenue rose 12% in the quarter.</p></body></html>"
    assert len(html.encode("utf-8")) > MAX_EXCERPT
    page = extract_page(html, "https://example.com/", datetime(2026, 10, 12, tzinfo=timezone.utc))
    assert page["excerpt"] == "Revenue rose 12% in the quarter."
    assert page["truncated"] is False and "_evidence_text" not in page
    long_html = f"<html><body><p>{'Revenue rose 12%. ' * 400}</p></body></html>"
    long_page = extract_page(long_html, "https://example.com/", datetime(2026, 10, 12, tzinfo=timezone.utc))
    assert long_page["truncated"] is True and len(long_page["_evidence_text"]) > MAX_EXCERPT


def test_a_link_heavy_first_passage_is_neither_the_lead_nor_filler_of_the_excerpt():
    """A navigation bar at the top of a page is mostly links: it is not kept as the lead and the budget
    is not spent on it; the sentence holding the query terms is kept."""
    from app.agent_web_research import focus_excerpt
    nav = ("[Home](https://example.com/) [Markets](https://example.com/markets) "
           "[Stocks](https://example.com/stocks) [News](https://example.com/news)")
    text = "\n".join([nav, *(_filler(i) for i in range(70)), APPLE_HIT, *(_filler(100 + i) for i in range(10))])
    assert len(text) > 4000
    excerpt = focus_excerpt(text, "Apple revenue")
    assert APPLE_HIT in excerpt
    assert "[Home]" not in excerpt and "example.com/markets" not in excerpt
