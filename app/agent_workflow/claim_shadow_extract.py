"""Pure functions for LLM claim judge stage 2 (shadow mode): sentence extraction & source adaptation.

Spec: ``.local/design-judge-stage2.md`` §2.
No database, file, environment, or network access.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, NamedTuple, Sequence

from .claim_judge import (
    MAX_SOURCE_CHARS,
    MAX_SOURCES,
    JudgeSource,
)
from .evidence import (
    _BULLET,
    _NUMERIC_ONLY_SOURCE_TYPES,
    _event_matches,
    _passage_sources,
    _reviewable_lines,
    citation_markers,
    cited_passages,
    reports_absence,
    CLAIM_FEATURES,
)

MAX_SENTENCES = 12

_SOURCE_LIST_LINE = re.compile(
    r"^(?:(?:[-*+]|\d+[.)])\s*)?(?:\[\d+\]|来源[:：]|参考(?:来源|文献|资料)[:：]|引用(?:来源)?[:：])"
)


@dataclass(frozen=True)
class Candidate:
    idx: int
    text: str
    ordinals: tuple[int, ...]
    tier: int
    original_idx: int = 0


class SelectionResult(tuple):
    """3-tuple (candidates, skipped, unknown_types) with extra stats."""

    def __new__(
        cls,
        candidates: list[Candidate],
        skipped: dict[str, int],
        unknown_types: list[str],
        sentences_over_cap: int = 0,
        sentence_candidates: int = 0,
        skipped_audit: list[dict] | None = None,
    ):
        instance = super().__new__(cls, (candidates, skipped, unknown_types))
        instance.skipped_audit = skipped_audit or []
        instance.candidates = candidates
        instance.skipped = skipped
        instance.unknown_types = unknown_types
        instance.sentences_over_cap = sentences_over_cap
        instance.sentence_candidates = sentence_candidates
        return instance


def _is_heading(stripped: str) -> bool:
    return stripped.startswith("#") or bool(re.fullmatch(r"\*\*[^*]+\*\*\s*", stripped))


def _is_too_short(text: str) -> bool:
    clean = re.sub(r"\[\d+\]", "", text)
    clean_chars = re.sub(r"[\s\W_]+", "", clean)
    return len(clean_chars) < 6


AUDIT_RATE_PERCENT = 10


def _audit(audit: list[dict], category: str, text: str) -> None:
    """Deterministic audit sample of skipped items: picked by hash of the item, never judged or counted as support."""
    digest = hashlib.sha256(f"{category}\n{text}".encode("utf-8")).hexdigest()
    if int(digest[:8], 16) % 100 < AUDIT_RATE_PERCENT:
        audit.append({"category": category, "text": text.strip()[:300], "sha256": digest[:16]})


def classify_tier(passage: str, sources: Sequence[dict]) -> int:
    """Classify sentence tier according to §2.5:

    Tier 1: 事件句 (hits CLAIM_FEATURES via _event_matches)
    Tier 2: 定性句 (no numbers other than calendar years)
    Tier 3: 含数字句 (other sentences with numbers)
    Tier 4: 纯数字来源 (cited sources all in _NUMERIC_ONLY_SOURCE_TYPES and not Tier 1)
    """
    if any(_event_matches(passage, terms)[1] for terms in CLAIM_FEATURES):
        return 1

    if sources and all(s.get("source_type") in _NUMERIC_ONLY_SOURCE_TYPES for s in sources):
        return 4

    clean = re.sub(r"\[\d+\]", "", passage)
    clean_no_years = re.sub(r"\b(?:19|20)\d{2}(?:年)?\b|\b\d{4}年\b", "", clean)
    if not re.search(r"\d", clean_no_years):
        return 2

    return 3


def select_sentences(
    answer: str,
    citations: Sequence[dict],
    max_sentences: int = MAX_SENTENCES,
) -> SelectionResult:
    """Select sentences to judge from answer and citations, applying §2 skip rules and §2.5 tiers."""
    skipped: dict[str, int] = {
        "table_row": 0,
        "source_list": 0,
        "heading": 0,
        "inference": 0,
        "absence": 0,
        "too_short": 0,
        "duplicate": 0,
        "unavailable_source": 0,
        "picture": 0,
    }
    unknown_types: list[str] = []
    audit: list[dict] = []
    candidates: list[Candidate] = []
    seen_passages: set[str] = set()
    indexed = {str(c["ordinal"]): c for c in citations if isinstance(c, dict) and "ordinal" in c}

    rows = _reviewable_lines(answer, citations)
    for row_index, (_line, stripped, checked) in enumerate(rows):
        if checked is None:
            continue

        table_header = ""
        if stripped.startswith("|"):
            for prior in range(row_index - 1, -1, -1):
                previous = rows[prior][1]
                if not previous.startswith("|"):
                    break
                if rows[prior][2] is None and "-" in previous and prior > 0:
                    table_header = rows[prior - 1][1]
                    break
            if not table_header:
                skipped["table_row"] += 1
                _audit(audit, "table_row", stripped)
                continue

        if _SOURCE_LIST_LINE.match(stripped):
            if citation_markers(stripped, citations):
                skipped["source_list"] += 1
                _audit(audit, "source_list", stripped)
            continue

        if _is_heading(stripped) and not citation_markers(checked, citations):
            skipped["heading"] += 1
            _audit(audit, "heading", checked)
            continue

        bullet = _BULLET.match(stripped)
        line_body = checked[bullet.end():] if bullet else checked

        for passage in cited_passages(line_body):
            p = passage.strip()
            if not p:
                continue

            markers = citation_markers(p, citations)
            if not markers:
                continue

            if reports_absence(p):
                skipped["absence"] += 1
                _audit(audit, "absence", p)
                continue

            if _is_too_short(p):
                skipped["too_short"] += 1
                _audit(audit, "too_short", p)
                continue

            squashed = re.sub(r"\s+", " ", p).strip()
            if squashed in seen_passages:
                skipped["duplicate"] += 1
                _audit(audit, "duplicate", p)
                continue
            seen_passages.add(squashed)

            p_sources = _passage_sources(p, citations, indexed)
            raw_cited = [indexed[m] for m in markers if m in indexed]
            if not p_sources:
                if raw_cited and all(s.get("source_type") == "unavailable" for s in raw_cited):
                    skipped["unavailable_source"] += 1
                    _audit(audit, "unavailable_source", p)
                continue

            if all(s.get("source_type") == "unavailable" for s in p_sources):
                skipped["unavailable_source"] += 1
                _audit(audit, "unavailable_source", p)
                continue
            if all(s.get("image") for s in p_sources):
                # Read from a picture (files plan step 4): the source has no text to hold it, and its citation already says
                # 「来自图片，未逐字核对」.  Judged against nothing it would read as "not in the source": a false mark.
                skipped["picture"] += 1
                _audit(audit, "picture", p)
                continue

            ordinals_list: list[int] = []
            for m in markers:
                try:
                    val = int(m)
                    if str(val) in indexed and val not in ordinals_list:
                        ordinals_list.append(val)
                except (ValueError, TypeError):
                    continue

            ordinals = tuple(ordinals_list[:MAX_SOURCES])
            tier = classify_tier(p, p_sources)
            candidates.append(Candidate(
                idx=len(candidates),
                text=(table_header + "\n" + p if table_header else p),
                ordinals=ordinals,
                tier=tier,
                original_idx=len(candidates),
            ))

    total_candidates = len(candidates)
    sorted_candidates = sorted(candidates, key=lambda c: (c.tier, c.original_idx))
    selected = sorted_candidates[:max_sentences]
    over_cap = max(0, total_candidates - max_sentences)

    final_candidates = [
        Candidate(
            idx=i,
            text=c.text,
            ordinals=c.ordinals,
            tier=c.tier,
            original_idx=c.original_idx,
        )
        for i, c in enumerate(selected)
    ]

    return SelectionResult(
        candidates=final_candidates,
        skipped=skipped,
        unknown_types=unknown_types,
        sentences_over_cap=over_cap,
        sentence_candidates=total_candidates,
        skipped_audit=audit,
    )


def to_judge_source(citation: dict) -> tuple[JudgeSource, dict]:
    """Adapt a single citation dictionary into (JudgeSource, storage_metadata_dict) per §2.4."""
    fields = citation.get("fields")
    field_lines: list[str] = []
    if isinstance(fields, dict) and fields:
        for k, v in fields.items():
            if v is not None:
                field_lines.append(f"{k}={v}")
    else:
        for key in ("title", "symbol", "trading_date", "published_at", "filed_at"):
            val = citation.get(key)
            if val is not None and str(val).strip():
                field_lines.append(f"{key}={val}")

    field_text = "\n".join(field_lines)[:600] if field_lines else ""
    quote = str(citation.get("quote") or "").strip()

    figures = str(citation.get("figures") or "").strip()
    figures_text = figures if figures and (figures not in quote) else ""

    evidence_quotes = citation.get("evidence_quotes") or []
    seen_quotes: set[str] = {s for s in (field_text, quote, figures_text) if s}
    extra_quotes: list[str] = []
    for eq in evidence_quotes:
        if isinstance(eq, str) and eq.strip() and eq.strip() not in seen_quotes:
            extra_quotes.append(eq.strip())
            seen_quotes.add(eq.strip())

    check_text = str(citation.get("check_text") or "").strip()
    check_remainder = ""
    if check_text:
        q_stripped = quote.strip("… \t\r\n")
        if q_stripped and check_text.startswith(q_stripped):
            check_remainder = check_text[len(q_stripped):].lstrip()
        else:
            check_remainder = check_text

    segments = [s for s in (field_text, quote, figures_text, *extra_quotes, check_remainder) if s]
    assembled_text = "\n".join(segments)

    chars_total = len(assembled_text)
    sha256 = hashlib.sha256(assembled_text.encode("utf-8")).hexdigest()
    truncated = chars_total > MAX_SOURCE_CHARS
    text_sent = assembled_text[:MAX_SOURCE_CHARS]

    complete = bool(citation.get("saved_text") == "full_document" and not truncated)

    ordinal = int(citation.get("ordinal", 0))
    source_type = citation.get("source_type")

    source = JudgeSource(
        ordinal=ordinal,
        text=text_sent,
        source_type=source_type,
        complete=complete,
    )

    meta = {
        "source_type": source_type,
        "saved_text": citation.get("saved_text"),
        "title": citation.get("title"),
        "source_url": citation.get("source_url") or citation.get("url"),
        "published_at": citation.get("published_at") or citation.get("filed_at") or citation.get("trading_date"),
        "chars_total": chars_total,
        "sha256": sha256,
        "text_sent": text_sent,
        "complete_sent": complete,
        "truncated": truncated,
    }

    return source, meta


def to_judge_sources(
    ordinals: Sequence[int],
    citations: Sequence[dict],
) -> tuple[list[JudgeSource], dict[str, dict]]:
    """Convert cited ordinals into (list[JudgeSource], sources_metadata_dict) per §2.4."""
    indexed = {int(c["ordinal"]): c for c in citations if isinstance(c, dict) and "ordinal" in c}
    sources: list[JudgeSource] = []
    meta_dict: dict[str, dict] = {}

    for ord_val in ordinals[:MAX_SOURCES]:
        c = indexed.get(ord_val)
        if c:
            src, meta = to_judge_source(c)
            sources.append(src)
            meta_dict[str(ord_val)] = meta

    return sources, meta_dict
