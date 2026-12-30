from app.team_engine import MAX_SOURCES, _clean_sources


def test_local_evidence_with_empty_url_is_preserved():
    raw = [
        {"title": "AAPL quote", "url": "", "excerpt": "price 190.10"},
        {"title": "MSFT quote", "url": "", "excerpt": "price 410.25"},
    ]
    out = _clean_sources(raw)
    assert len(out) == 2
    assert out[0] == {"title": "AAPL quote", "url": "", "excerpt": "price 190.10"}
    assert out[1] == {"title": "MSFT quote", "url": "", "excerpt": "price 410.25"}


def test_local_evidence_missing_url_key_is_preserved():
    out = _clean_sources([{"title": "Financials", "excerpt": "revenue 100"}])
    assert len(out) == 1
    assert out[0]["url"] == ""
    assert out[0]["title"] == "Financials"


def test_local_evidence_requires_title_and_excerpt():
    raw = [
        {"title": "", "url": "", "excerpt": "orphan excerpt"},
        {"title": "No excerpt", "url": "", "excerpt": ""},
        {"url": ""},
    ]
    assert _clean_sources(raw) == []


def test_different_local_rows_are_not_collapsed():
    raw = [
        {"title": "AAPL quote", "url": "", "excerpt": "price 190.10"},
        {"title": "AAPL quote", "url": "", "excerpt": "price 191.00"},
        {"title": "AAPL quote", "url": "", "excerpt": "price 190.10"},
    ]
    out = _clean_sources(raw)
    assert [s["excerpt"] for s in out] == ["price 190.10", "price 191.00"]


def test_unsafe_non_empty_urls_are_rejected():
    raw = [
        {"title": "js", "url": "javascript:alert(1)", "excerpt": "x"},
        {"title": "ftp", "url": "ftp://example.com/a", "excerpt": "x"},
        {"title": "file", "url": "file:///etc/passwd", "excerpt": "x"},
        {"title": "rel", "url": "/internal/path", "excerpt": "x"},
        {"title": "ok", "url": "https://example.com/a", "excerpt": "good"},
    ]
    out = _clean_sources(raw)
    assert len(out) == 1
    assert out[0]["url"] == "https://example.com/a"


def test_same_url_with_distinct_excerpts_keeps_both_rows_in_order():
    raw = [
        {"title": "Filing", "url": "https://example.com/filing", "excerpt": "first passage"},
        {"title": "Filing", "url": "https://example.com/filing", "excerpt": "second passage"},
    ]
    out = _clean_sources(raw)
    assert len(out) == 2
    assert out[0]["excerpt"] == "first passage"
    assert out[1]["excerpt"] == "second passage"


def test_same_url_and_same_excerpt_is_deduplicated():
    raw = [
        {"title": "Filing", "url": "https://example.com/filing", "excerpt": "same"},
        {"title": "Filing again", "url": "https://example.com/filing", "excerpt": "same"},
    ]
    out = _clean_sources(raw)
    assert len(out) == 1
    assert out[0]["title"] == "Filing"


def test_mixed_local_and_web_rows_keep_order():
    raw = [
        {"title": "Local", "url": "", "excerpt": "stored quote"},
        {"title": "Web", "url": "https://example.com/a", "excerpt": "web text"},
        {"title": "Bad", "url": "javascript:void(0)", "excerpt": "nope"},
        {"title": "Web 2", "url": "https://example.com/a", "excerpt": "other text"},
    ]
    out = _clean_sources(raw)
    assert [s["title"] for s in out] == ["Local", "Web", "Web 2"]


def test_max_sources_is_respected_for_local_rows():
    raw = [
        {"title": f"Row {i}", "url": "", "excerpt": f"value {i}"}
        for i in range(MAX_SOURCES + 5)
    ]
    assert len(_clean_sources(raw)) == MAX_SOURCES
