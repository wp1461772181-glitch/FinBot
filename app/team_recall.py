"""Long-range recall for a chat-mode team room.

``hydrate(room, run, job, visible)`` returns a plain string that the engine puts into the stripped view as
``snap["recall"]``. It is rebuilt on every call and never persisted. Nothing here touches the database, a model or
any other room.

What goes in (all of it from this room, all of it from messages in ``visible``):
  * the room's pinned notes and shared materials, with the visible message a note points at;
  * old messages that were quoted: by a note, by the message this job replies to, or the job's reply target itself;
  * this member's own earlier posts (positions, questions, evidence with sources), with author and date;
  * a few older posts of other members and of the user that match the current conversation.

Older posts are picked by lightweight lexical overlap with the live conversation: ASCII words, tickers and CJK
bigrams, weighted by how rare each term is in this room, plus a small recency bonus. No keyword lists, no routing, no
embeddings. The text is rendered as labelled data lines; it contains no instructions for the model.

Messages the brain already shows (the newest ``RECENT_SKIP`` visible ones) are not repeated, except quoted or pinned
ones. Messages absent from ``visible`` (same-stage posts of other members, anything later) are never used, even
when a note or quote points at them.
"""
from __future__ import annotations

import math
import re
import unicodedata
from typing import Any

AGENT_KINDS = ("plan", "report", "challenge", "summary")   # kinds a member posts; same as the engine's AGENT_KINDS

MAX_RECALL_CHARS = 6000        # hard cap on the returned string
CAP_NOTES, CAP_QUOTED, CAP_OWN, CAP_GROUP = 1800, 1200, 1800, 1200   # per-section budgets (characters)
MAX_NOTES, MAX_QUOTED, MAX_OWN, MAX_GROUP = 8, 6, 6, 6               # per-section item limits
NOTE_CLIP, QUOTE_CLIP, OWN_CLIP, GROUP_CLIP = 300, 400, 360, 220     # characters of one item
RECENT_SKIP = 24               # newest visible messages: already in the brain's window, not repeated
MAX_SCAN = 1500                # older candidates considered per call (newest first)
DOC_CHARS = 2000               # characters of a message used for matching
MAX_QUERY_TOKENS = 80
MIN_RELEVANCE = 0.8            # summed rarity-weighted overlap needed to count as relevant
CONTINUITY_OWN = 2             # newest own older posts kept even without any lexical match
RECENCY_WEIGHT, RECENCY_HALF_LIFE = 0.35, 40.0
MAX_SOURCES = 2

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+")
_WORD = re.compile(r"\^?[A-Za-z0-9][A-Za-z0-9.\-=]{0,19}")
_TICKER = re.compile(r"^(?:\^?[A-Z]{2,5}(?:[.\-][A-Z]{1,2})?|\d{6}|\d{5}|0\d{3}|\d{4}\.[A-Za-z]{2,3}|\d{5,6}\.[A-Za-z]{2,3})$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}")
_SPACE = re.compile(r"\s+")
TICKER_WEIGHT = 2.0

_H_NOTES = "【置顶资料】"
_H_QUOTED = "【被引用的旧消息】"
_H_OWN = "【你此前在本群的发言】"
_H_GROUP = "【本群较早的相关发言】"


# ---------------------------------------------------------------- text helpers

def _clip(text: Any, limit: int) -> str:
    """One line, no section brackets (so a post cannot forge a header), at most ``limit`` characters."""
    if not isinstance(text, str):
        return ""
    flat = _SPACE.sub(" ", text.replace("【", "〔").replace("】", "〕")).strip()
    return flat if len(flat) <= limit else flat[: max(limit - 1, 0)].rstrip() + "…"


def _day(msg: dict) -> str:
    found = _DAY.match(msg.get("created_at") if isinstance(msg.get("created_at"), str) else "")
    return found.group(0) if found else ""


def _who(msg: dict) -> str:
    author = msg.get("author")
    if isinstance(author, str) and author.strip():
        return _clip(author, 40)
    return "用户" if msg.get("kind") == "user" else "成员"


def _text(msg: dict) -> str:
    return msg.get("text") if isinstance(msg.get("text"), str) else ""


def _head(msg: dict) -> str:
    day = _day(msg)
    return f"{day} {_who(msg)}" if day else _who(msg)


# ---------------------------------------------------------------- lexical matching

def _tokens(text: str) -> dict[str, float]:
    """Terms of ``text`` with weights: ASCII words and CJK bigrams 1.0, tickers 2.0 (lower-cased)."""
    found: dict[str, float] = {}
    text = unicodedata.normalize("NFKC", text[:DOC_CHARS])
    for raw in _WORD.findall(text):
        raw = raw.rstrip(".-=")
        if len(raw) < 2:
            continue
        weight = TICKER_WEIGHT if _TICKER.match(raw) else 1.0
        for token in {raw.lower(), raw.lower().split(".")[0]}:
            if len(token) >= 2:
                found[token] = max(found.get(token, 0.0), weight)
    for run in _CJK.findall(text):
        if len(run) == 1:
            found.setdefault(run, 1.0)
        for i in range(len(run) - 1):
            found.setdefault(run[i:i + 2], 1.0)
    return found


def _query(parts: list[tuple[str, float]]) -> dict[str, float]:
    """Merge weighted texts into one term->weight map (largest weight wins), capped to the heaviest terms."""
    merged: dict[str, float] = {}
    for text, scale in parts:
        if not text:
            continue
        for token, weight in _tokens(text).items():
            merged[token] = max(merged.get(token, 0.0), weight * scale)
    if len(merged) > MAX_QUERY_TOKENS:
        keep = sorted(merged.items(), key=lambda kv: (-kv[1], kv[0]))[:MAX_QUERY_TOKENS]
        merged = dict(keep)
    return merged


class _Doc:
    __slots__ = ("key", "pos", "terms", "term_count", "raw", "rel")

    def __init__(self, key: str, pos: int, text: str, query) -> None:
        terms = _tokens(text)
        self.key, self.pos = key, pos
        self.term_count = len(terms)
        self.terms = {t for t in terms if t in query}
        self.raw = 0.0   # summed rarity-weighted overlap with the query
        self.rel = 0.0   # the same, damped by document length


def _score(docs: list[_Doc], query: dict[str, float]) -> None:
    if not docs or not query:
        return
    total = len(docs)
    df = {t: 0 for t in query}
    for doc in docs:
        for t in query:
            if t in doc.terms:
                df[t] += 1
    idf = {t: max(0.0, math.log((total + 1) / (n + 0.5))) for t, n in df.items()}
    for doc in docs:
        doc.raw = sum(query[t] * idf[t] for t in query if t in doc.terms)
        doc.rel = doc.raw / (1.0 + math.log10(1 + doc.term_count))


def _recency(rank: int) -> float:
    return RECENCY_WEIGHT * 0.5 ** (rank / RECENCY_HALF_LIFE)


# ---------------------------------------------------------------- selection and rendering

def _take(lines: list[tuple[int, str]], cap: int, limit: int) -> list[str]:
    """``lines`` are (position, text) in priority order. Keep what fits, return in chronological order."""
    chosen: list[tuple[int, str]] = []
    used = 0
    for pos, line in lines:
        if len(chosen) >= limit:
            break
        if used + len(line) + 1 > cap:
            continue
        chosen.append((pos, line))
        used += len(line) + 1
    chosen.sort(key=lambda item: item[0])
    return [line for _, line in chosen]


def _sources(msg: dict) -> str:
    out = []
    for src in (msg.get("sources") or [])[:MAX_SOURCES] if isinstance(msg.get("sources"), list) else []:
        if not isinstance(src, dict):
            continue
        title, url = _clip(src.get("title"), 60), _clip(src.get("url"), 120)
        if title or url:
            out.append(" ".join(x for x in (title, url) if x))
    return f" 〔来源：{'；'.join(out)}〕" if out else ""


def _quote_ids(msg: dict) -> list[str]:
    ids = msg.get("quote_ids")
    return [q for q in ids if isinstance(q, str)] if isinstance(ids, list) else []


def hydrate(room: dict, run: dict, job: dict, visible: list) -> str:
    """Recall text for one member's turn, built only from this room's ``visible`` messages and notes."""
    if not isinstance(room, dict) or not isinstance(visible, list):
        return ""
    run = run if isinstance(run, dict) else {}
    job = job if isinstance(job, dict) else {}

    # Defence in depth: the engine already filters, but a same-run post of the same or a later stage never counts.
    stage, run_id = job.get("_stage"), run.get("id")
    msgs: list[dict] = []
    for m in visible:
        if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not m["id"]:
            continue
        if (isinstance(stage, int) and run_id is not None and m.get("run_id") == run_id
                and m.get("kind") in AGENT_KINDS and isinstance(m.get("_stage"), int) and m["_stage"] >= stage):
            continue
        msgs.append(m)
    if not msgs:
        return ""
    by_id = {m["id"]: m for m in msgs}
    pos = {m["id"]: i for i, m in enumerate(msgs)}
    recent_from = max(len(msgs) - RECENT_SKIP, 0)
    bot_id = job.get("bot_id") if isinstance(job.get("bot_id"), str) else ""

    # What the conversation is about right now.
    target = by_id.get(job.get("reply_to")) if isinstance(job.get("reply_to"), str) else None
    latest_user = next((m for m in reversed(msgs) if m.get("kind") == "user"), None)
    topic = room.get("topic") if isinstance(room.get("topic"), str) else ""
    assignment = job.get("assignment") if isinstance(job.get("assignment"), str) else ""
    question = run.get("question") if isinstance(run.get("question"), str) else ""
    parts: list[tuple[str, float]] = [(_text(target), 2.0) if target else ("", 0.0), (assignment, 2.0), (question, 2.0),
                                      (_text(latest_user) if latest_user else "", 2.0), (topic, 0.5)]
    parts += [(_text(m), 1.0) for m in msgs[-3:]]
    query = _query(parts)

    # Candidates: older visible messages, newest first, bounded.
    older = list(range(recent_from))[-MAX_SCAN:]
    docs: dict[str, _Doc] = {}
    for i in older:
        m = msgs[i]
        if m.get("kind") == "system":
            continue
        docs[m["id"]] = _Doc(m["id"], i, _text(m), query)
    notes = [n for n in (room.get("notes") or []) if isinstance(n, dict)] if isinstance(room.get("notes"), list) else []
    note_docs: list[_Doc] = []
    for i, note in enumerate(notes):
        symbol = note.get("symbol") if isinstance(note.get("symbol"), str) else ""
        note_docs.append(_Doc(f"note:{i}", i, f"{symbol} {_text(note)}", query))
    _score(list(docs.values()) + note_docs, query)
    order = sorted(docs.values(), key=lambda d: -d.pos)           # newest first
    rank = {d.key: r for r, d in enumerate(order)}

    used: set[str] = set()
    sections: list[str] = []

    # 1. Pinned notes and shared materials, with the visible message each one points at.
    ranked_notes = sorted(note_docs, key=lambda d: (-(d.rel + _recency(len(note_docs) - 1 - d.pos)), -d.pos))
    note_lines: list[tuple[int, str]] = []
    for d in ranked_notes:
        note = notes[d.pos]
        symbol = _clip(note.get("symbol"), 20)
        day = _day(note)
        label = " ".join(x for x in (day, f"[{symbol}]" if symbol else "") if x)
        line = f"- {label} {_clip(_text(note), NOTE_CLIP)}".replace("-  ", "- ").rstrip()
        source = by_id.get(note.get("message_id")) if isinstance(note.get("message_id"), str) else None
        if source is not None:
            line += f"\n  引用 {_head(source)}：{_clip(_text(source), QUOTE_CLIP)}"
            used.add(source["id"])
        if _text(note).strip() or source is not None:
            note_lines.append((d.pos, line))
    picked = _take(note_lines, CAP_NOTES, MAX_NOTES)
    if picked:
        sections.append("\n".join([_H_NOTES] + picked))

    # 2. Older messages quoted by the live conversation, and the message being replied to.
    wanted: list[str] = []
    if target is not None:
        wanted += [target["id"]] + _quote_ids(target)
    if latest_user is not None:
        wanted += _quote_ids(latest_user)
    quoted_lines: list[tuple[int, str]] = []
    for mid in wanted:
        m = by_id.get(mid)
        if m is None or mid in used or pos[mid] >= recent_from or m.get("kind") == "system":
            continue
        used.add(mid)
        quoted_lines.append((pos[mid], f"- {_head(m)}：{_clip(_text(m), QUOTE_CLIP)}{_sources(m)}"))
    picked = _take(quoted_lines, CAP_QUOTED, MAX_QUOTED)
    if picked:
        sections.append("\n".join([_H_QUOTED] + picked))

    # 3. This member's own earlier posts: positions, questions, evidence.
    own = [d for d in order if bot_id and msgs[d.pos].get("bot_id") == bot_id
           and msgs[d.pos].get("kind") in AGENT_KINDS and d.key not in used]
    own_lines: list[tuple[int, str]] = []
    own_ranked = sorted(enumerate(own), key=lambda item: (-(item[1].rel + _recency(item[0])), item[0]))
    for newest_rank, d in own_ranked:
        if d.raw < MIN_RELEVANCE and newest_rank >= CONTINUITY_OWN:
            continue
        m = msgs[d.pos]
        reply = next((by_id[q] for q in _quote_ids(m) if q in by_id), None)
        to = f" 回复{_who(reply)}" if reply is not None else ""
        own_lines.append((d.pos, f"- {_head(m)}{to}：{_clip(_text(m), OWN_CLIP)}{_sources(m)}"))
        used.add(d.key)
    picked = _take(own_lines, CAP_OWN, MAX_OWN)
    if picked:
        sections.append("\n".join([_H_OWN] + picked))

    # 4. Older posts of others and of the user that match what is being discussed.
    group = [d for d in order if d.key not in used and d.raw >= MIN_RELEVANCE
             and not (bot_id and msgs[d.pos].get("bot_id") == bot_id and msgs[d.pos].get("kind") in AGENT_KINDS)]
    group.sort(key=lambda d: (-(d.rel + _recency(rank[d.key])), -d.pos))
    group_lines = []
    for d in group:
        m = msgs[d.pos]
        group_lines.append((d.pos, f"- {_head(m)}：{_clip(_text(m), GROUP_CLIP)}{_sources(m)}"))
    picked = _take(group_lines, CAP_GROUP, MAX_GROUP)
    if picked:
        sections.append("\n".join([_H_GROUP] + picked))

    result = "\n".join(sections)
    if len(result) > MAX_RECALL_CHARS:
        cut = result[: MAX_RECALL_CHARS - 1]
        result = (cut.rsplit("\n", 1)[0] if "\n" in cut else cut) + "…"
    return result
