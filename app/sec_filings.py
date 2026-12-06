"""Small, review-only SEC EDGAR filing inventory.

This module uses only SEC's published company-ticker and submissions JSON
endpoints, then constructs document URLs from the resulting CIK and accession
number.  It deliberately does not crawl user-supplied links, make LLM calls,
or use a filing as forecast input.  Primary documents are fetched only after a
user explicitly asks for the already-inventoried filing, and their retained
text is bounded so a long 10-K cannot become an unbounded database payload.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime
import html as _html_module
from html.parser import HTMLParser
from pathlib import Path
from threading import Lock
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .agent_workflow.fp_flags import flag
from .database import engine
from .models import SecFilingInventory
from .services import normalize_symbol
from .symbols import normalize_market_symbol, sec_ticker_matches
from .xbrl_financials import FACT_FORMS, as_payload, collect


SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions"
SEC_ARCHIVES_URL = "https://www.sec.gov/Archives/edgar/data"
SEC_SOURCE = "sec-edgar"
DEFAULT_SEC_TICKERS = frozenset({"AAPL", "MSFT", "GOOGL", "AMZN", "NVDA", "META", "TSLA"})
# Compatibility alias for stable default monitor schedules; runtime admission is dynamic.
SUPPORTED_SEC_TICKERS = DEFAULT_SEC_TICKERS
SUPPORTED_FORMS = frozenset({"10-K", "10-Q", "8-K", "DEF 14A", "20-F", "40-F"})
DEFAULT_TIMEOUT_SECONDS = 20
# SEC's published upper limit is 10 requests/second.  This client waits at
# least 0.2 seconds between its own requests, staying below five/second.
MIN_REQUEST_INTERVAL_SECONDS = 0.2
# JSON metadata (ticker maps, submission lists) stays small; a primary filing
# document is HTML and routinely runs to several megabytes (the largest 10-K in
# the current universe is an 8.1 MB file), so it gets the larger ceiling that
# the batch backfill already used.
MAX_FILING_BYTES = 5_000_000
MAX_PRIMARY_DOCUMENT_BYTES = 50_000_000
MAX_EXCERPT_CHARACTERS = 80_000
MAX_DISCOVERED_FILINGS = 40
PRIMARY_DOCUMENT_CONTENT_TYPES = frozenset({"text/html", "text/plain", "application/xhtml+xml"})
_SAFE_PRIMARY_DOCUMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,511}$")
_SAFE_ACCESSION = re.compile(r"^\d{10}-\d{2}-\d{6}$")
_SAFE_SUBMISSIONS_PAGE = re.compile(r"^CIK\d{10}-submissions-\d{3}\.json$")
# EDGAR filers spell the same exhibit many ways ("ex-99.1.htm", "exhibit99-1.htm",
# "d123456dex991.htm", "avgo-08022026x8kxex99.htm"). The earlier pattern required a
# separator immediately before "ex", so a real 8-K whose results exhibit was named
# ``avgo-08022026x8kxex99.htm`` was reported as having no related exhibit and its
# quarterly figures never reached the analysis.
_EXHIBIT_99_1 = re.compile(r"(?i)ex(?:hibit)?[-_.]?99(?:[-_.]?0?1)?\.(?:htm|html|txt)$")
# The official file type SEC publishes per document in <accession>-index-headers.html
# (SGML header: <TYPE>EX-99.1 ... <FILENAME>q3fy27pr.htm).  File names are the filer's
# choice ("q3fy27pr.htm"), the type is not.
_EXHIBIT_TYPE_99_1 = re.compile(r"^EX-99\.0*1$")
_EXHIBIT_TYPE_99 = re.compile(r"^EX-99$")
_HEADER_DOCUMENT_TYPE = re.compile(r"<TYPE>\s*([^\s<]+)")
_HEADER_DOCUMENT_FILENAME = re.compile(r"<FILENAME>\s*([^\s<]+)")
_HEADER_DOCUMENT_SEQUENCE = re.compile(r"<SEQUENCE>\s*(\d+)")
_PROCESS_RATE_LOCK = Lock()
_NEXT_PROCESS_REQUEST_AT: float | None = None


class _NoRedirectHandler(HTTPRedirectHandler):
    """EDGAR discovery never needs a redirect; fail closed if one appears."""

    def redirect_request(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return None


DEFAULT_SEC_OPENER = build_opener(_NoRedirectHandler()).open


class SecFilingsError(ValueError):
    """Safe, user-displayable SEC discovery or retrieval failure."""


class SecFilingNotFoundError(SecFilingsError):
    """The requested accession is not present for the requested symbol."""


class SecTickerNotListedError(SecFilingsError):
    """SEC's ticker list has no such symbol: an ETF, a fund or a foreign listing that files nothing with SEC.  Not a failure to
    reach SEC; the monitor counts such a symbol as not applicable instead of failed."""


@dataclass(frozen=True)
class DiscoveredSecFiling:
    cik: str
    accession_number: str
    form: str
    filed_at: date
    accepted_at: str | None
    primary_document: str
    source_url: str


@dataclass(frozen=True)
class SecDiscoveryCoverage:
    """Bounded history result; incomplete scans must never advance a watermark."""

    filings: tuple[DiscoveredSecFiling, ...]
    complete: bool
    pages_read: int
    next_page: str | None


@dataclass(frozen=True)
class SecRelatedExhibit:
    document_name: str
    source_url: str
    content: "SecFilingContent"


@dataclass(frozen=True)
class SecFilingContent:
    excerpt: str
    excerpt_sha256: str
    truncated: bool
    # Full plain text of the fetched document.  ``excerpt`` remains the frozen
    # preview used by analyses and citations; retrieval and indexing use
    # ``text`` so nothing past the preview boundary is silently dropped.
    text: str = ""
    text_sha256: str = ""

    @classmethod
    def from_text(cls, text: str) -> "SecFilingContent":
        excerpt = text[:MAX_EXCERPT_CHARACTERS]
        return cls(
            excerpt=excerpt,
            excerpt_sha256=hashlib.sha256(excerpt.encode("utf-8")).hexdigest(),
            truncated=len(text) > len(excerpt),
            text=text,
            text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        )


class _TextCollector(HTMLParser):
    """Drop markup while keeping paragraph, list, and table boundaries readable."""

    _PARAGRAPH_TAGS = frozenset({"address", "article", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "p", "section"})
    _BLOCK_TAGS = frozenset({
        "dd", "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer", "header",
        "li", "main", "ol", "table", "tbody", "tfoot", "thead", "tr", "ul",
    })
    # ``ix:header``/``ix:hidden`` hold inline-XBRL contexts, dimension members, and
    # namespace references. Browsers hide them, but a markup-only parser would emit
    # them as prose: on a real 10-K the frozen excerpt began with ~33,000 characters
    # of these labels before the first readable line, so the analysis window saw tag
    # soup instead of the financial statements.
    _IGNORED_TAGS = frozenset({"script", "style", "noscript", "ix:header", "ix:hidden"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        normalized_tag = tag.casefold()
        if normalized_tag in self._IGNORED_TAGS:
            self._ignored_depth += 1
            return
        if self._ignored_depth:
            return
        if normalized_tag == "br":
            self._parts.append("\n")
        elif normalized_tag in self._PARAGRAPH_TAGS:
            self._parts.append("\n\n")
        elif normalized_tag in self._BLOCK_TAGS:
            self._parts.append("\n")
        elif normalized_tag in {"td", "th"}:
            self._parts.append("\t")

    def handle_endtag(self, tag: str) -> None:
        normalized_tag = tag.casefold()
        if normalized_tag in self._IGNORED_TAGS and self._ignored_depth:
            self._ignored_depth -= 1
            return
        if self._ignored_depth:
            return
        if normalized_tag in self._PARAGRAPH_TAGS:
            self._parts.append("\n\n")
        elif normalized_tag in self._BLOCK_TAGS:
            self._parts.append("\n")
        elif normalized_tag in {"td", "th"}:
            self._parts.append("\t")

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth and data:
            self._parts.append(data)

    def text(self) -> str:
        joined = "".join(self._parts).replace("\xa0", " ")
        lines = [re.sub(r"[\t\f\v ]+", " ", line).strip() for line in joined.splitlines()]
        normalized = "\n".join(lines)
        return re.sub(r"\n{3,}", "\n\n", normalized).strip()


class SecEdgarProvider:
    """A conservative, injectable stdlib client for the documented SEC APIs."""

    def __init__(
        self,
        *,
        user_agent: str | None = None,
        opener: Callable = DEFAULT_SEC_OPENER,
        sleeper: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        max_primary_document_bytes: int = MAX_PRIMARY_DOCUMENT_BYTES,
    ) -> None:
        user_agent = user_agent if user_agent is not None else configured_sec_user_agent()
        if not user_agent.strip() or "@" not in user_agent:
            raise SecFilingsError("SEC user agent must identify a contact email address")
        if not 1 <= max_primary_document_bytes <= MAX_PRIMARY_DOCUMENT_BYTES:
            raise SecFilingsError("SEC primary document size limit is invalid")
        self._user_agent = user_agent.strip()
        self._opener = opener
        self._sleeper = sleeper
        self._clock = clock
        self._max_primary_document_bytes = max_primary_document_bytes

    def discover(self, symbol: str) -> list[DiscoveredSecFiling]:
        normalized_symbol = _supported_symbol(symbol)
        tickers = self._get_json(SEC_TICKERS_URL)
        cik = _cik_for_symbol(tickers, normalized_symbol)
        submissions = self._get_json(f"{SEC_SUBMISSIONS_URL}/CIK{cik}.json")
        return _recent_filings(submissions, cik)

    def discover_between(
        self,
        symbol: str,
        *,
        start_date: date,
        end_date: date,
        max_pages: int = 3,
        max_filings: int = 1_000,
        resume_page: str | None = None,
    ) -> SecDiscoveryCoverage:
        """Scan recent and declared older SEC submissions pages with a hard cap."""
        normalized = _supported_symbol(symbol)
        if start_date > end_date or max_pages < 0 or max_filings < 1:
            raise SecFilingsError("invalid SEC history range or retrieval budget")
        cik = _cik_for_symbol(self._get_json(SEC_TICKERS_URL), normalized)
        submissions = self._get_json(f"{SEC_SUBMISSIONS_URL}/CIK{cik}.json")
        candidates = list(_recent_filings(submissions, cik, limit=None))
        page_descriptors = submissions.get("filings", {}).get("files") or []
        if not isinstance(page_descriptors, list):
            raise SecFilingsError("SEC history page list is invalid")
        eligible: list[str] = []
        for descriptor in page_descriptors:
            if not isinstance(descriptor, dict):
                raise SecFilingsError("SEC history page metadata is invalid")
            name = descriptor.get("name")
            if not isinstance(name, str) or not _SAFE_SUBMISSIONS_PAGE.fullmatch(name) or not name.startswith(f"CIK{cik}-"):
                raise SecFilingsError("SEC history page name is unsafe")
            try:
                first = date.fromisoformat(descriptor["filingFrom"])
                last = date.fromisoformat(descriptor["filingTo"])
            except (KeyError, TypeError, ValueError) as exc:
                raise SecFilingsError("SEC history page dates are invalid") from exc
            if first <= end_date and last >= start_date:
                eligible.append(name)
        if resume_page is not None:
            if resume_page not in eligible:
                raise SecFilingsError("SEC history resume page is no longer available for this scan")
            eligible = eligible[eligible.index(resume_page) :]
        pages_read = 0
        for name in eligible[:max_pages]:
            page = self._get_json(f"{SEC_SUBMISSIONS_URL}/{name}")
            candidates.extend(_recent_filings({"filings": {"recent": page}}, cik, limit=None))
            pages_read += 1
        deduped = {filing.accession_number: filing for filing in candidates if start_date <= filing.filed_at <= end_date}
        ordered = sorted(deduped.values(), key=lambda filing: (filing.filed_at, filing.accession_number), reverse=True)
        incomplete_pages = eligible[max_pages:]
        complete = not incomplete_pages and len(ordered) <= max_filings
        return SecDiscoveryCoverage(
            filings=tuple(ordered[:max_filings]),
            complete=complete,
            pages_read=pages_read,
            next_page=incomplete_pages[0] if incomplete_pages else None,
        )

    def fetch_exhibit_99_1(self, filing: SecFilingInventory) -> SecRelatedExhibit | None:
        """Read one 8-K results exhibit from its canonical accession directory."""
        if filing.form != "8-K":
            return None
        canonical_url = canonical_sec_filing_url(
            cik=filing.cik,
            accession_number=filing.accession_number,
            primary_document=filing.primary_document,
        )
        if filing.source_url != canonical_url:
            raise SecFilingsError("saved SEC filing URL does not match its official filing identity")
        directory_url = canonical_url.rsplit("/", 1)[0]
        index = self._get_json(f"{directory_url}/index.json")
        directory = index.get("directory")
        items = directory.get("item") if isinstance(directory, dict) else None
        if not isinstance(items, list):
            raise SecFilingsError("SEC accession directory has no valid item list")
        names = [item.get("name") for item in items if isinstance(item, dict)]
        document_name = None
        if flag("FINBOT_SEC_EXHIBIT_BY_TYPE", True):
            document_name = self._exhibit_99_1_by_type(filing.accession_number, directory_url, names)
        if document_name is None:
            candidates = sorted(
                name for name in names
                if isinstance(name, str) and _SAFE_PRIMARY_DOCUMENT.fullmatch(name) and _EXHIBIT_99_1.search(name)
            )
            if not candidates:
                return None
            if len(candidates) > 1:
                raise SecFilingsError("SEC accession has multiple possible exhibit 99.1 documents")
            document_name = candidates[0]
        source_url = f"{directory_url}/{document_name}"
        raw = self._get_bytes(
            source_url,
            allowed_content_types=PRIMARY_DOCUMENT_CONTENT_TYPES,
            reject_nul_bytes=True,
        )
        text = _html_text(raw)
        return SecRelatedExhibit(
            document_name=document_name,
            source_url=source_url,
            content=SecFilingContent.from_text(text),
        )

    def _exhibit_99_1_by_type(self, accession_number: str, directory_url: str, names: list) -> str | None:
        """File name of the EX-99.1 document by SEC's own file type, or None.

        Best effort: a header that cannot be fetched or read, or one without an
        EX-99.1 entry, returns None so the caller falls back to the file-name
        pattern.  Several EX-99.1 entries (rare) resolve to the lowest SEQUENCE.
        """
        if not _SAFE_ACCESSION.fullmatch(accession_number or ""):
            return None
        try:
            raw = self._get_bytes(
                f"{directory_url}/{accession_number}-index-headers.html",
                allowed_content_types=PRIMARY_DOCUMENT_CONTENT_TYPES,
                reject_nul_bytes=True,
            )
        except Exception:
            return None
        listed = {name for name in names if isinstance(name, str)}
        exact: list[tuple[int, str]] = []
        bare: list[tuple[int, str]] = []
        blocks = _html_module.unescape(raw.decode("utf-8", errors="replace")).split("<DOCUMENT>")[1:]
        for position, block in enumerate(blocks):
            doc_type = _HEADER_DOCUMENT_TYPE.search(block)
            doc_name = _HEADER_DOCUMENT_FILENAME.search(block)
            if not doc_type or not doc_name:
                continue
            name = doc_name.group(1).strip()
            if not _SAFE_PRIMARY_DOCUMENT.fullmatch(name) or name not in listed:
                continue
            # Only a text exhibit can be read (the file-name pattern allowed the same three): a PDF or image typed
            # EX-99.1 would make the download fail instead of leaving the primary document in use.
            if not name.casefold().endswith((".htm", ".html", ".txt")):
                continue
            sequence = _HEADER_DOCUMENT_SEQUENCE.search(block)
            order = (int(sequence.group(1)) if sequence else position + 1, name)
            kind = doc_type.group(1).strip().upper()
            if _EXHIBIT_TYPE_99_1.fullmatch(kind):
                exact.append(order)
            elif _EXHIBIT_TYPE_99.fullmatch(kind):
                bare.append(order)
        chosen = exact or bare
        return min(chosen)[1] if chosen else None

    def fetch_primary_document(self, filing: SecFilingInventory) -> SecFilingContent:
        if not filing.primary_document.casefold().endswith((".htm", ".html", ".txt")):
            raise SecFilingsError("SEC primary document format is not supported for text review")
        canonical_url = canonical_sec_filing_url(
            cik=filing.cik,
            accession_number=filing.accession_number,
            primary_document=filing.primary_document,
        )
        if filing.source_url != canonical_url:
            raise SecFilingsError("saved SEC filing URL does not match its official filing identity")
        raw = self._get_bytes(
            canonical_url,
            max_bytes=self._max_primary_document_bytes,
            allowed_content_types=PRIMARY_DOCUMENT_CONTENT_TYPES,
            reject_nul_bytes=True,
        )
        text = _html_text(raw)
        return SecFilingContent.from_text(text)

    def company_concept(self, cik: str, concept: str) -> dict:
        """One XBRL concept as SEC publishes it for this registrant."""
        number = str(cik).strip().lstrip("0") or "0"
        if not number.isdigit():
            raise SecFilingsError("SEC CIK is not numeric")
        return self._get_json(
            f"https://data.sec.gov/api/xbrl/companyconcept/CIK{int(number):010d}/us-gaap/{concept}.json")

    def _get_json(self, url: str) -> dict:
        raw = self._get_bytes(url, max_bytes=MAX_FILING_BYTES)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SecFilingsError("SEC returned an invalid JSON response") from exc
        if not isinstance(payload, dict):
            raise SecFilingsError("SEC returned an invalid JSON response")
        return payload

    def _get_bytes(
        self,
        url: str,
        *,
        max_bytes: int = MAX_FILING_BYTES,
        allowed_content_types: frozenset[str] | None = None,
        reject_nul_bytes: bool = False,
    ) -> bytes:
        self._wait_for_rate_limit()
        request = Request(
            url,
            headers={
                "User-Agent": self._user_agent,
                "Accept": "application/json, text/html, text/plain;q=0.9, */*;q=0.1",
            },
        )
        try:
            with self._opener(request, timeout=DEFAULT_TIMEOUT_SECONDS) as response:
                raw = response.read(max_bytes + 1)
                content_type = _response_content_type(response)
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            raise SecFilingsError("SEC request failed; no filing data was saved") from exc
        if len(raw) > max_bytes:
            raise SecFilingsError("SEC response exceeds the configured retrieval limit")
        if allowed_content_types is not None and content_type not in allowed_content_types:
            raise SecFilingsError("SEC primary document has an unsupported content type")
        if reject_nul_bytes and b"\x00" in raw:
            raise SecFilingsError("SEC primary document contains binary data")
        resolved_url = getattr(response, "geturl", lambda: url)()
        if resolved_url != url:
            raise SecFilingsError("SEC redirect was rejected")
        return raw

    def _wait_for_rate_limit(self) -> None:
        global _NEXT_PROCESS_REQUEST_AT
        with _PROCESS_RATE_LOCK:
            now = self._clock()
            next_allowed = _NEXT_PROCESS_REQUEST_AT if _NEXT_PROCESS_REQUEST_AT is not None else now
            remaining = max(0.0, next_allowed - now)
            _NEXT_PROCESS_REQUEST_AT = max(now, next_allowed) + MIN_REQUEST_INTERVAL_SECONDS
        if remaining > 0:
            self._sleeper(remaining)


def scan_sec_filings(
    *, symbol: str, db: Session, provider: SecEdgarProvider | None = None, observed_at: datetime | None = None
) -> tuple[list[SecFilingInventory], int, int]:
    """Discover official filing metadata and persist only new accessions."""
    normalized_symbol = _supported_symbol(symbol)
    observed_at = _require_aware_utc(observed_at or datetime.now(UTC))
    discovered = (provider or SecEdgarProvider()).discover(normalized_symbol)
    if not discovered:
        return [], 0, 0

    accessions = {filing.accession_number for filing in discovered}
    existing = {
        row.accession_number: row
        for row in db.query(SecFilingInventory)
        .filter(SecFilingInventory.symbol == normalized_symbol)
        .filter(SecFilingInventory.accession_number.in_(accessions))
        .all()
    }
    created = 0
    for filing in discovered:
        if filing.accession_number in existing:
            continue
        row = (
            SecFilingInventory(
                symbol=normalized_symbol,
                cik=filing.cik,
                accession_number=filing.accession_number,
                form=filing.form,
                filed_at=filing.filed_at,
                accepted_at=filing.accepted_at,
                primary_document=filing.primary_document,
                source_url=filing.source_url,
                source=SEC_SOURCE,
                review_status="pending_review",
                human_review_note=None,
                reviewed_at=None,
                content_status="not_fetched",
                observed_at=observed_at,
                content_observed_at=None,
                content_excerpt=None,
                content_excerpt_sha256=None,
                content_truncated=False,
                content_error=None,
                content_source_url=None,
                content_document_name=None,
                content_kind=None,
                related_attachment_status="not_checked" if filing.form == "8-K" else "not_applicable",
                related_attachment_error=None,
            )
        )
        try:  # another writer (the monitor, or a build) may have stored this accession since we looked: skip it, keep the rest
            with db.begin_nested():
                db.add(row)
        except IntegrityError:
            continue
        created += 1
    db.commit()
    saved = (
        db.query(SecFilingInventory)
        .filter(SecFilingInventory.symbol == normalized_symbol)
        .filter(SecFilingInventory.accession_number.in_(accessions))
        .order_by(SecFilingInventory.filed_at.desc(), SecFilingInventory.accession_number.desc())
        .all()
    )
    return saved, created, len(discovered) - created


def inventory_for_symbol(*, symbol: str, db: Session) -> list[SecFilingInventory]:
    normalized_symbol = _supported_symbol(symbol)
    return (
        db.query(SecFilingInventory)
        .filter(SecFilingInventory.symbol == normalized_symbol)
        .order_by(SecFilingInventory.filed_at.desc(), SecFilingInventory.accession_number.desc())
        .all()
    )


def fetch_inventory_content(
    *,
    symbol: str,
    accession_number: str,
    db: Session,
    provider: SecEdgarProvider | None = None,
    observed_at: datetime | None = None,
    content_observed_at_factory: Callable[[], datetime] | None = None,
    force_refresh: bool = False,
    recheck_attachment: bool = False,
    refresh_facts: bool = True,
    xbrl_errors: list | None = None,
) -> tuple[SecFilingInventory, bool]:
    """Fetch one inventoried SEC document and preserve 8-K attachment provenance.

    ``recheck_attachment`` re-runs only the Exhibit 99.1 lookup for an 8-K whose
    earlier lookup ended ``not_found`` or ``unavailable`` while its primary
    document is already saved.  A found exhibit replaces the saved text through
    the normal path below; a still-missing one leaves the row exactly as it
    was, and a failed lookup raises ``SecFilingsError`` with the row untouched.
    Everything else behaves as without the flag.

    For an 8-K, the checked same-accession Exhibit 99.1 is preferred when it
    exists.  If no matching exhibit exists, the primary document remains a
    usable source and the negative lookup is retained.  A failed attachment
    lookup also retains the primary document, but records incomplete coverage
    instead of implying that every related document was read.
    """
    normalized_symbol = _supported_symbol(symbol)
    filing = (
        db.query(SecFilingInventory)
        .filter(
            SecFilingInventory.symbol == normalized_symbol,
            SecFilingInventory.accession_number == accession_number,
        )
        .one_or_none()
    )
    if filing is None:
        raise SecFilingNotFoundError("SEC filing is not in this symbol's inventory; scan it first")
    attachment_checked = filing.related_attachment_status in {"fetched", "not_found", "unavailable"}
    if (
        recheck_attachment
        and not force_refresh
        and filing.form == "8-K"
        and filing.content_status == "fetched"
        and filing.related_attachment_status in {"not_found", "unavailable"}
    ):
        base = provider or SecEdgarProvider()
        fetch_exhibit = getattr(base, "fetch_exhibit_99_1", None)
        if not callable(fetch_exhibit):
            return filing, True
        rechecked = fetch_exhibit(filing)  # SecFilingsError propagates; the row is untouched
        if rechecked is None:
            return filing, True
        provider = _PrefetchedExhibitProvider(base, rechecked)
        force_refresh = True
    if (
        not force_refresh
        and filing.content_status == "fetched"
        and filing.content_excerpt is not None
        and filing.content_text is not None
        and (filing.form != "8-K" or attachment_checked)
    ):
        return filing, True

    observed_at = _require_aware_utc(observed_at or datetime.now(UTC))
    completed_at = content_observed_at_factory or (lambda: observed_at)
    try:
        active_provider = provider or SecEdgarProvider()
        content = None
        content_source_url = filing.source_url
        content_document_name = filing.primary_document
        content_kind = "primary_document"
        related_attachment_status = "not_applicable"
        related_attachment_error = None
        if filing.form == "8-K":
            fetch_exhibit = getattr(active_provider, "fetch_exhibit_99_1", None)
            if not callable(fetch_exhibit):
                exhibit = None
                related_attachment_status = "unavailable"
                related_attachment_error = "SEC provider cannot inspect related 8-K attachments"
            else:
                try:
                    exhibit = fetch_exhibit(filing)
                except SecFilingsError as exc:
                    exhibit = None
                    related_attachment_status = "unavailable"
                    related_attachment_error = str(exc)
                else:
                    if exhibit is None:
                        related_attachment_status = "not_found"
                    else:
                        content = exhibit.content
                        content_source_url = exhibit.source_url
                        content_document_name = exhibit.document_name
                        content_kind = "exhibit_99_1"
                        related_attachment_status = "fetched"
        if content is None:
            content = active_provider.fetch_primary_document(filing)
    except SecFilingsError as exc:
        if force_refresh and filing.content_status == "fetched" and filing.content_excerpt:
            raise
        filing.content_status = "unavailable"
        filing.content_error = str(exc)
        filing.content_observed_at = _require_aware_utc(completed_at())
        db.commit()
        db.refresh(filing)
        return filing, False

    filing.content_excerpt = content.excerpt
    filing.content_excerpt_sha256 = content.excerpt_sha256
    filing.content_truncated = content.truncated
    filing.content_text = content.text or None
    filing.content_text_sha256 = content.text_sha256 or None
    filing.content_length = len(content.text) if content.text else None
    filing.content_status = "fetched"
    filing.content_error = None
    # Record the moment after the provider returned, never the request's
    # start time.  V2 callers inject this clock in controlled time tests.
    filing.content_observed_at = _require_aware_utc(completed_at())
    filing.content_source_url = content_source_url
    filing.content_document_name = content_document_name
    filing.content_kind = content_kind
    filing.related_attachment_status = related_attachment_status
    filing.related_attachment_error = related_attachment_error
    # Pull the filing's own reported figures while we are already talking to
    # SEC.  An analysis then quotes revenue and cash flow instead of guessing
    # them from formatted prose.  A missing or throttled XBRL response must not
    # cost us the text that was just fetched, so it stays optional.
    if filing.form in FACT_FORMS and filing.filed_at is not None:
        # Figures the filing already has are kept when SEC gives none this time (a forced re-fetch during a rate limit must not empty
        # them: 11-29, a revenue tag that cannot be asked now yields no figures at all, see xbrl_financials.collect).
        try:
            figures = collect(active_provider, filing.cik, form=filing.form, filed_at=filing.filed_at, errors=xbrl_errors)
            payload = as_payload(figures) or None
        except Exception:
            payload = None
        if _covers(payload, filing.content_financials):
            filing.content_financials = payload
    stored_figures = bool(filing.content_financials)
    symbol = filing.symbol
    db.commit()
    if stored_figures and refresh_facts:
        # (a caller that fetches many filings in a row passes refresh_facts=False and refreshes the symbol once at the end)
        # After the commit and in a session of its own: this transaction is not held, and a refresh problem is swallowed (and logged) there.
        from .company_facts import refresh_quietly
        refresh_quietly(symbol)
    db.refresh(filing)
    return filing, False


def _covers(new: list | None, stored: list | None) -> bool:
    """Whether newly collected figures may replace the stored ones: there were none, or the new ones hold every metric the stored ones do
    (SEC rate-limited on one metric must not cost a filing a figure it had)."""
    had = {f.get("metric") for f in stored or [] if isinstance(f, dict)}
    got = {f.get("metric") for f in new or [] if isinstance(f, dict)}
    return not had or (bool(new) and had <= got)


MISSING_FIGURES_DAYS = 120       # how far back a periodic report without figures is asked for them again
_ASKED_AT: dict[str, float] = {}  # accession -> when this process last asked for its figures: those not asked yet go first
MISSING_FIGURES_PER_PASS = 5


def store_missing_figures(*, provider: SecEdgarProvider | None = None, today: date | None = None, symbol: str | None = None) -> dict:
    """Ask XBRL again for recent periodic reports whose body is stored and whose figures are not (SEC was rate-limited when they were fetched,
    or a revenue tag could not be asked: xbrl_financials.collect keeps nothing then).  A company whose archive is built is not built again and
    the monitors read a fetched filing from the store, so nothing else asks.  At most MISSING_FIGURES_PER_PASS filings a pass, newest first;
    returns ``{"asked", "stored", "symbols"}`` (the caller refreshes the facts of ``symbols``).  ``symbol`` limits the pass to one company."""
    from datetime import timedelta

    from sqlalchemy import select

    from .database import SessionLocal
    since = (today or datetime.now(UTC).date()) - timedelta(days=MISSING_FIGURES_DAYS)
    out = {"asked": 0, "stored": 0, "symbols": []}
    with SessionLocal() as db:
        # "No figures" is a SQL NULL or a JSON null (what assigning None to the column stores), so the rows are told apart here, not in SQL.
        recent = db.execute(select(SecFilingInventory.symbol, SecFilingInventory.accession_number, SecFilingInventory.content_financials).where(
            SecFilingInventory.form.in_(sorted(FACT_FORMS)), SecFilingInventory.content_status == "fetched", SecFilingInventory.filed_at >= since,
            *([SecFilingInventory.symbol == symbol] if symbol else [])).order_by(SecFilingInventory.filed_at.desc())).all()
        # Newest first among those this process has not asked yet, then the ones asked longest ago: a report SEC will never give figures
        # for (an IFRS 20-F) takes its turn and does not keep a later one waiting.
        waiting = sorted(((s, a) for s, a, figures in recent if not figures), key=lambda item: _ASKED_AT.get(item[1], 0.0))[:MISSING_FIGURES_PER_PASS]
        active = provider or (SecEdgarProvider() if waiting else None)
        for symbol, accession in waiting:
            out["asked"] += 1
            _ASKED_AT[accession] = time.monotonic()
            try:
                stored = store_inventory_figures(symbol=symbol, accession_number=accession, db=db, provider=active)
            except Exception:  # noqa: BLE001 - one filing SEC will not answer for does not stop the rest
                db.rollback()
                stored = False
            if stored:
                out["stored"] += 1
                if symbol not in out["symbols"]:
                    out["symbols"].append(symbol)
    return out


def store_inventory_figures(*, symbol: str, accession_number: str, db: Session, provider: SecEdgarProvider | None = None,
                            xbrl_errors: list | None = None) -> bool:
    """Collect the XBRL figures of a filing whose body is already stored but whose figures are not (an earlier fetch met a rate limit);
    the body is not fetched again.  True if figures are now stored."""
    filing = (db.query(SecFilingInventory).filter(SecFilingInventory.symbol == _supported_symbol(symbol),
                                                   SecFilingInventory.accession_number == accession_number).one_or_none())
    if filing is None or filing.content_status != "fetched" or filing.form not in FACT_FORMS or filing.filed_at is None:
        return False
    figures = collect(provider or SecEdgarProvider(), filing.cik, form=filing.form, filed_at=filing.filed_at, errors=xbrl_errors)
    payload = as_payload(figures) or None
    if not payload:
        return False
    filing.content_financials = payload
    db.commit()
    return True


class _PrefetchedExhibitProvider:
    """Hands an already-fetched exhibit to the normal persist path (no second request)."""

    def __init__(self, inner, exhibit) -> None:
        self._inner = inner
        self._exhibit = exhibit

    def fetch_exhibit_99_1(self, filing):
        return self._exhibit

    def __getattr__(self, name):
        return getattr(self._inner, name)


def review_inventory_filing(
    *,
    symbol: str,
    accession_number: str,
    decision: str,
    note: str,
    db: Session,
    reviewed_at: datetime | None = None,
) -> SecFilingInventory:
    """Persist one human source-relevance decision without changing source data."""
    normalized_symbol = _supported_symbol(symbol)
    if decision not in {"accepted", "rejected"}:
        raise SecFilingsError("review decision must be accepted or rejected")
    note = note.strip()
    if not note:
        raise SecFilingsError("review note must not be empty")
    filing = (
        db.query(SecFilingInventory)
        .filter(
            SecFilingInventory.symbol == normalized_symbol,
            SecFilingInventory.accession_number == accession_number,
        )
        .one_or_none()
    )
    if filing is None:
        raise SecFilingNotFoundError("SEC filing is not in this symbol's inventory; scan it first")
    if filing.review_status != "pending_review":
        raise SecFilingsError("SEC filing already has an immutable human review decision")
    filing.review_status = decision
    filing.human_review_note = note
    filing.reviewed_at = _require_aware_utc(reviewed_at or datetime.now(UTC))
    db.commit()
    db.refresh(filing)
    return filing


def create_sec_filing_inventory_table() -> None:
    """Create the inventory table and safely widen the first pre-review shape."""
    SecFilingInventory.__table__.create(bind=engine, checkfirst=True)
    # The project currently uses create_all rather than a general migration
    # framework. These two additions make the already-created first inventory
    # table compatible with the later human-review fields without touching
    # source metadata or existing pending rows.
    with engine.begin() as connection:
        connection.execute(
            text("ALTER TABLE sec_filing_inventory ALTER COLUMN accepted_at TYPE VARCHAR(40)")
        )
        connection.execute(
            text(
                "ALTER TABLE sec_filing_inventory "
                "ADD COLUMN IF NOT EXISTS human_review_note VARCHAR(700)"
            )
        )
        connection.execute(
            text(
                "ALTER TABLE sec_filing_inventory "
                "ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMP WITH TIME ZONE"
            )
        )
        for definition in (
            "content_source_url VARCHAR(2048)",
            "content_document_name VARCHAR(512)",
            "content_kind VARCHAR(32)",
            "related_attachment_status VARCHAR(32)",
            "related_attachment_error VARCHAR(280)",
            "content_text TEXT",
            "content_text_sha256 VARCHAR(64)",
            "content_length INTEGER",
            "content_financials JSONB",
        ):
            connection.execute(
                text(f"ALTER TABLE sec_filing_inventory ADD COLUMN IF NOT EXISTS {definition}")
            )
        connection.execute(
            text("ALTER TABLE sec_filing_inventory DROP CONSTRAINT IF EXISTS ck_sec_filing_inventory_form")
        )
        connection.execute(
            text(
                "ALTER TABLE sec_filing_inventory "
                "ADD CONSTRAINT ck_sec_filing_inventory_form "
                "CHECK (form IN ('10-K', '10-Q', '8-K', 'DEF 14A', '20-F', '40-F'))"
            )
        )
        connection.execute(
            text("ALTER TABLE sec_filing_inventory DROP CONSTRAINT IF EXISTS ck_sec_filing_inventory_review_status")
        )
        connection.execute(
            text(
                "ALTER TABLE sec_filing_inventory "
                "ADD CONSTRAINT ck_sec_filing_inventory_review_status "
                "CHECK (review_status IN ('pending_review', 'accepted', 'rejected'))"
            )
        )


def configured_sec_user_agent() -> str:
    """Read the local project setting without overriding a process setting."""
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
    user_agent = os.getenv("SEC_EDGAR_USER_AGENT", "").strip()
    if not user_agent:
        raise SecFilingsError(
            "SEC_EDGAR_USER_AGENT must identify this application and a contact email address"
        )
    return user_agent


def canonical_sec_filing_url(*, cik: str, accession_number: str, primary_document: str) -> str:
    """Construct the only archive URL eligible for an inventoried filing."""
    if not re.fullmatch(r"\d{10}", cik):
        raise SecFilingsError("saved SEC filing has an invalid CIK")
    if not _SAFE_ACCESSION.fullmatch(accession_number):
        raise SecFilingsError("saved SEC filing has an invalid accession number")
    if not _SAFE_PRIMARY_DOCUMENT.fullmatch(primary_document):
        raise SecFilingsError("saved SEC filing has an invalid primary document")
    return f"{SEC_ARCHIVES_URL}/{int(cik)}/{accession_number.replace('-', '')}/{primary_document}"


def _supported_symbol(symbol: str) -> str:
    try:
        return normalize_market_symbol(normalize_symbol(symbol))
    except ValueError as exc:
        raise SecFilingsError(str(exc)) from exc


def _cik_for_symbol(tickers: dict, symbol: str) -> str:
    for item in tickers.values():
        if not isinstance(item, dict):
            continue
        ticker = item.get("ticker")
        cik = item.get("cik_str")
        if sec_ticker_matches(symbol, ticker) and isinstance(cik, int | str):
            try:
                return f"{int(cik):010d}"
            except (TypeError, ValueError) as exc:
                raise SecFilingsError("SEC ticker mapping is invalid") from exc
    raise SecTickerNotListedError("SEC does not list this ticker; check the symbol spelling or share class")


def _recent_filings(payload: dict, cik: str, *, limit: int | None = MAX_DISCOVERED_FILINGS) -> list[DiscoveredSecFiling]:
    recent = payload.get("filings", {}).get("recent")
    if not isinstance(recent, dict):
        raise SecFilingsError("SEC submissions response is missing recent filings")
    forms = recent.get("form")
    accession_numbers = recent.get("accessionNumber")
    filing_dates = recent.get("filingDate")
    acceptance_times = recent.get("acceptanceDateTime")
    primary_documents = recent.get("primaryDocument")
    if not all(isinstance(values, list) for values in (forms, accession_numbers, filing_dates, primary_documents)):
        raise SecFilingsError("SEC submissions response has invalid filing columns")
    if acceptance_times is None:
        acceptance_times = [None] * len(forms)
    if not isinstance(acceptance_times, list):
        raise SecFilingsError("SEC submissions response has invalid filing columns")
    if len({len(forms), len(accession_numbers), len(filing_dates), len(primary_documents), len(acceptance_times)}) != 1:
        raise SecFilingsError("SEC submissions response has inconsistent filing columns")

    filings: list[DiscoveredSecFiling] = []
    for form, accession, filed, accepted_at, primary_document in zip(
        forms, accession_numbers, filing_dates, acceptance_times, primary_documents, strict=True
    ):
        if form not in SUPPORTED_FORMS:
            continue
        if not all(isinstance(value, str) for value in (accession, filed, primary_document)):
            continue
        if not _SAFE_PRIMARY_DOCUMENT.fullmatch(primary_document):
            continue
        try:
            filed_at = date.fromisoformat(filed)
        except ValueError:
            continue
        accession_compact = accession.replace("-", "")
        if len(accession_compact) != 18 or not accession_compact.isdigit():
            continue
        if accepted_at is not None and not _is_supported_sec_acceptance_time(accepted_at):
            raise SecFilingsError("SEC submissions response has an invalid acceptance timestamp")
        filings.append(
            DiscoveredSecFiling(
                cik=cik,
                accession_number=accession,
                form=form,
                filed_at=filed_at,
                accepted_at=accepted_at,
                primary_document=primary_document,
                source_url=f"{SEC_ARCHIVES_URL}/{int(cik)}/{accession_compact}/{primary_document}",
            )
        )
        if limit is not None and len(filings) >= limit:
            break
    return filings


def _html_text(raw: bytes) -> str:
    collector = _TextCollector()
    try:
        collector.feed(raw.decode("utf-8", errors="replace"))
        collector.close()
    except Exception as exc:
        raise SecFilingsError("SEC document could not be parsed") from exc
    text = collector.text()
    if not text:
        raise SecFilingsError("SEC document did not contain readable text")
    return text


def _require_aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise SecFilingsError("observed_at must include a timezone")
    return value.astimezone(UTC)


def _response_content_type(response: object) -> str | None:
    headers = getattr(response, "headers", None)
    get_content_type = getattr(headers, "get_content_type", None)
    if not callable(get_content_type):
        return None
    content_type = get_content_type()
    return content_type.casefold() if isinstance(content_type, str) else None


def _is_supported_sec_acceptance_time(value: object) -> bool:
    """Accept SEC's ISO-UTC field and the older compact EDGAR representation."""
    if not isinstance(value, str):
        return False
    if len(value) > 40:
        return False
    if re.fullmatch(r"\d{14}", value):
        try:
            datetime.strptime(value, "%Y%m%d%H%M%S")
        except ValueError:
            return False
        return True
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None
