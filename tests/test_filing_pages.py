"""11-29: a saved filing can be read on (``offset``) or from a chapter (``section``), a page at a time, instead of only the 12 KB the code
picks.  A page's citation stays live while the filing's saved body holds its quote at the place it was read."""
import asyncio
import copy
import hashlib
import uuid
from datetime import UTC, date, datetime

from app.agent_chat_stream import _restore_citations
from app.agent_tools import FILING_PAGE_BYTES, filing_page, filing_page_holds, filing_sections
from app.agent_workflow.evidence import number_rows
import pytest

from app.database import Base, SessionLocal, engine
from app.knowledge.runtime import research_context
from app.models import SecFilingInventory



@pytest.fixture
def tables(disposable_database):
    Base.metadata.create_all(engine)


TOC = "TABLE OF CONTENTS\nItem 1. Business 3\nItem 1A. Risk Factors 9\nItem 7. Management's Discussion and Analysis 30\nItem 8. Financial Statements 45\n\n"
BUSINESS = "Item 1. Business\nWe produce ethanol at nine plants with 1.0 billion gallons of capacity. " + "The company employs 900 people. " * 300 + "\n"
RISKS = "Item 1A. Risk Factors\nOur margins depend on the 45Z credit. " + "Corn prices move our costs. " * 900 + "\n"
MDA = "Item 7. Management's Discussion and Analysis of Financial Condition\nRevenue fell on the Obion sale. " + "Crush margins improved. " * 300 + "\n"
STATEMENTS = "Item 8. Financial Statements\nCONSOLIDATED STATEMENTS OF OPERATIONS\n(in thousands)\nRevenues 1,388,000 1,663,000\nNet income 186,000 (133,000)\n" + "Notes. " * 200
BODY = TOC + BUSINESS + RISKS + MDA + STATEMENTS


def test_the_chapters_are_the_headings_with_text_under_them_not_the_table_of_contents():
    sections = filing_sections(BODY)
    assert [s["item"] for s in sections] == ["1", "1A", "7", "8"]
    assert sections[0]["offset"] == BODY.index("Item 1. Business\nWe produce") and sections[1]["title"] == "Risk Factors"
    assert filing_sections("no headings here") == []


def test_a_chapter_of_a_few_lines_is_where_it_is_named_last_not_its_line_in_the_table_of_contents():
    body = ("TABLE OF CONTENTS\nItem 1. Business 3\nItem 1B. Unresolved Staff Comments 20\nItem 2. Properties 21\n\n"
            + "Item 1. Business\n" + "We make things. " * 100 + "\nItem 1B. Unresolved Staff Comments.\nNone.\nItem 2. Properties\n" + "We own plants. " * 100)
    by_item = {s["item"]: s["offset"] for s in filing_sections(body)}
    assert by_item["1B"] == body.index("Item 1B. Unresolved Staff Comments.\nNone.") and by_item["1"] == body.index("Item 1. Business\nWe make")
    assert [s["item"] for s in filing_sections(body)] == ["1", "1B", "2"]


def test_a_chapter_by_number_or_by_words_of_its_heading():
    by_number = filing_page(BODY, None, "Item 1")
    assert by_number["section_found"] is True and by_number["excerpt"].startswith("Item 1. Business\nWe produce ethanol at nine plants")
    assert filing_page(BODY, None, "1a")["offset"] == BODY.index("Item 1A. Risk Factors\nOur margins")
    assert filing_page(BODY, None, "risk factors")["offset"] == BODY.index("Item 1A. Risk Factors\nOur margins")
    assert filing_page(BODY, None, "CONSOLIDATED STATEMENTS OF OPERATIONS")["excerpt"].startswith("CONSOLIDATED STATEMENTS OF OPERATIONS")
    missing = filing_page(BODY, None, "Item 9B")
    assert missing["section_found"] is False and missing["offset"] == 0 and missing["note"].startswith("没找到这一章") and missing["sections"]


def test_reading_on_page_by_page_covers_the_whole_body_once():
    offset, seen, pages = 0, "", 0
    while offset is not None:
        page = filing_page(BODY, offset, None)
        assert len(page["excerpt"].encode()) <= FILING_PAGE_BYTES and page["chars_total"] == len(BODY)
        seen += page["excerpt"]
        offset, pages = page["next_offset"], pages + 1
        assert pages < 20
    assert seen == BODY and pages > 1 and page["complete"] is True
    assert filing_page(BODY, 10 ** 9, None)["excerpt"] == ""           # past the end: nothing, and it says it is complete


def _saved(body):
    now = datetime.now(UTC)
    symbol = "P" + "".join(chr(65 + int(c, 16)) for c in uuid.uuid4().hex[:4])        # letters only: a ticker
    with SessionLocal() as db:
        row = SecFilingInventory(symbol=symbol, cik="0000000009", accession_number=f"0000000009-26-{uuid.uuid4().int % 1000000:06}", form="10-K",
                                 filed_at=date.today(), primary_document="a.htm", source_url="https://www.sec.gov/a.htm", source="sec-edgar",
                                 review_status="pending_review", observed_at=now, content_status="fetched", content_text=body,
                                 content_text_sha256=hashlib.sha256(body.encode()).hexdigest(), content_length=len(body),
                                 content_excerpt=body[:80000], content_excerpt_sha256=hashlib.sha256(body[:80000].encode()).hexdigest(),
                                 content_observed_at=now)
        db.add(row)
        db.commit()
        return symbol, str(row.id)


def _read(**args):
    from app.agent_tools import query_sec_filings
    with research_context("filing-pages-test"):
        return asyncio.run(query_sec_filings.ainvoke(args))


def test_the_tool_reads_a_chapter_and_then_on_and_the_plain_read_is_unchanged(tables):
    symbol, identity = _saved(BODY)
    plain = _read(symbol=symbol, latest=True)["data"][0]
    assert plain["excerpt"].startswith("CONSOLIDATED STATEMENTS OF OPERATIONS") and "offset" not in plain and "sections" not in plain
    page = _read(symbol=symbol, source_id=identity, section="Item 1A")["data"][0]
    assert page["excerpt"].startswith("Item 1A. Risk Factors\nOur margins depend on the 45Z credit.") and page["excerpt_coverage"] == "page"
    assert page["next_offset"] and [s["item"] for s in page["sections"]] == ["1", "1A", "7", "8"] and "_body" not in page
    onward = _read(symbol=symbol, source_id=identity, offset=page["next_offset"])["data"][0]
    assert onward["offset"] == page["next_offset"] and BODY[onward["offset"]:].startswith(onward["excerpt"][:200])


def test_a_page_s_citation_is_live_where_it_was_read_and_expires_when_the_text_there_changes(tables):
    symbol, identity = _saved(BODY)
    page = _read(symbol=symbol, source_id=identity, section="Item 7")["data"][0]
    citations = []
    number_rows("query_sec_filings", [page], citations, {})
    assert citations[0]["body_offset"] == page["offset"] and citations[0]["quote"] == page["excerpt"][:5000]
    assert _restore_citations(copy.deepcopy(citations), "guest")[0]["source_type"] == "official_filing"
    moved = copy.deepcopy(citations)
    moved[0]["body_offset"] += 7
    assert _restore_citations(moved, "guest")[0]["source_type"] == "unavailable"
    with SessionLocal() as db:
        row = db.get(SecFilingInventory, uuid.UUID(identity))
        assert filing_page_holds(row, page["offset"], page["excerpt"][:5000]) and not filing_page_holds(row, page["offset"], "not what it says")
        assert not filing_page_holds(row, None, page["excerpt"][:5000])


def test_the_contents_last_line_with_a_preface_after_it_is_still_the_contents():
    """Review finding 7: the last line of the table of contents has the preface after it, not the next heading."""
    toc = "Item 1. Business 3\nItem 7. Discussion 30\nItem 8. Statements 45\nItem 16. Summary 90\n"
    body = toc + "Forward-looking statements. " * 40 + "\nItem 1. Business\n" + "We make things. " * 80 + "\nItem 7. Discussion\n" + "It went well. " * 80 \
        + "\nItem 8. Statements\n" + "Numbers. " * 80 + "\nItem 16. Summary\nNone.\n"
    by_item = {s["item"]: s["offset"] for s in filing_sections(body)}
    assert by_item["16"] == body.index("Item 16. Summary\nNone.") and by_item["1"] == body.index("Item 1. Business\nWe make")


def test_a_10q_names_item_1_in_both_parts_and_either_can_be_asked_for():
    body = ("PART I\nItem 1. Financial Statements\n" + "Balance sheet. " * 60 + "\nItem 2. Management's Discussion\n" + "Revenue fell. " * 60
            + "\nPART II\nItem 1. Legal Proceedings\n" + "None of note. " * 60 + "\nItem 1A. Risk Factors\n" + "As before. " * 60)
    sections = filing_sections(body)
    assert [(s.get("part"), s["item"]) for s in sections] == [("I", "1"), ("I", "2"), ("II", "1"), ("II", "1A")]
    assert filing_page(body, None, "Item 1")["excerpt"].startswith("Item 1. Financial Statements")
    assert filing_page(body, None, "Part II Item 1")["excerpt"].startswith("Item 1. Legal Proceedings")


def test_pages_of_multibyte_text_and_of_one_very_long_line_still_join_back_to_the_body():
    for body in ("公司生产乙醇。" * 9000, "A" * 100_000, "行一\n" + "😀" * 9000 + "\n行三"):
        offset, seen, pages = 0, "", 0
        while offset is not None:
            page = filing_page(body, offset, None)
            assert page["excerpt"] or page["complete"]              # never an empty page that says read on
            seen += page["excerpt"]
            offset, pages = page["next_offset"], pages + 1
            assert pages < 200
        assert seen == body
