"""The owner's 「今天」 page data: one read-only snapshot of what is worth looking at now.

``GET /agent-chat/today`` (owner only) returns the companies he follows (held first), the most useful recent signals
(``highlights``, at most 12) and the questions he asked lately (``recent``, at most 6: different questions, a long conversation may
give several; each names its conversation and turn).  Nothing is written, no model
is called and no setting or read mark is touched.  Every source is read on its own, with bounded column-limited queries
(never a filing's text or a message's full body); a source that fails is named in ``unavailable`` and left out, so an
empty list means "nothing there" and ``unavailable`` means "could not look".

Highlights, in this order of importance: a current thesis assumption whose newest check is ``broken``, unresolved
confirmations, filings the local inventory holds for his companies, unread alerts (news / price), unread finished
task briefs.  Thesis issues the thesis check files in the inbox (``agent_tasks.add_item`` kind ``thesis``) are shown
too (unless the thesis list already shows that filing's broken assumption, or a newer check superseded the change).  Companies
he pinned a chat turn to (and nothing else) follow the held, watched and viewed ones.  Signals count for 7 days, except a
confirmation, which stays until it is answered or expires.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from datetime import UTC, datetime, time, timedelta
from urllib.parse import urlsplit

from fastapi import APIRouter, Header
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import aliased

from . import portfolio
from .agent_chat_models import (AgentBot, AgentConversation, AgentInboxItem, AgentMessage, AgentResearchQueue, DossierPin,
                                OwnerView, ViewAssumption, ViewAssumptionCheck)
from .agent_chat_store import owner_hash
from .agent_chat_stream import _owner_only
from .agent_recall import owner_message_clause
from .attachments import Attachment
from .company_directory import ALIASES, COMPANIES
from .database import SessionLocal
from .models import SecFilingInventory
from .owner_views import display_name

log = logging.getLogger(__name__)

router = APIRouter(prefix="/agent-chat", tags=["today"])

SIGNAL_DAYS = 7
RECENT_DAYS = 14
MAX_HIGHLIGHTS = 12
MAX_RECENT = 6
RECENT_ROWS = 150
MAX_SYMBOLS = 120
FILINGS_PER_SYMBOL = 2

_RANK = {"thesis": 0, "confirm": 1, "filing": 2, "alert": 2, "task": 3}
_INBOX_KINDS = {"thesis": "thesis", "filing": "filing", "news": "alert", "price": "alert", "task_brief": "task"}

_SYMBOL = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
_TITLE_SYMBOL = re.compile(r"^([A-Z][A-Z0-9.\-]{0,9})\s")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_TAGS = re.compile(r"<[^>]*>")
_MARKS = re.compile(r"\s*\[\d{1,3}\]")
_MARKDOWN = re.compile(r"[#*`]+")
_PRIVATE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY|\bsk-[A-Za-z0-9_\-]{16,}|\bAKIA[0-9A-Z]{16}\b"
                      r"|(?i:api[_-]?key|secret|token|password)\s*[:=]\s*\S{8,}")


def _plain(value, limit: int) -> str:
    text = _MARKDOWN.sub("", _MARKS.sub("", _TAGS.sub("", str(value or ""))))
    text = " ".join(_CONTROL.sub(" ", text).split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _symbol(value) -> str | None:
    symbol = str(value or "").strip().upper()
    return symbol if _SYMBOL.fullmatch(symbol) else None


def _safe_url(value) -> str | None:
    url = str(value or "").strip()
    if not url or len(url) > 2048 or _CONTROL.search(url) or " " in url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        return None
    return url


def _source_url(sources) -> str | None:
    for source in sources if isinstance(sources, list) else []:
        url = _safe_url(source.get("url")) if isinstance(source, dict) else None
        if url:
            return url
    return None


def _section(db, name: str, unavailable: list[str], read, default):
    """Run one read in its own savepoint: a missing table or a failed query leaves the other sections intact."""
    try:
        with db.begin_nested():
            return read()
    except Exception:
        log.warning("today: %s unavailable", name, exc_info=True)
        unavailable.append(name)
        return default


def _highlight(id_: str, kind: str, symbol: str | None, title: str, detail: str, at: datetime, url: str | None,
               ref: str | None = None) -> dict:
    """``_ref`` (the filing's accession, when there is one) only keeps two filings with the same title apart; ``collect`` drops it."""
    return {"id": id_, "kind": kind, "symbol": symbol, "title": _plain(title, 120), "detail": _plain(detail, 240),
            "at": _utc(at).isoformat(), "source_url": url, "_ref": ref}


# --- sources -------------------------------------------------------------------------------------------------

def _held(db, owner: str) -> list[str]:
    ledger = portfolio.replay(portfolio.load_transactions(db, owner))
    return sorted(s for s in (_symbol(k) for k, p in ledger.positions.items() if p.shares > 0) if s)


def _queue(db, owner: str) -> list[str]:
    stored = db.scalar(select(AgentResearchQueue.symbols).where(AgentResearchQueue.owner_hash == owner))
    return list(dict.fromkeys(s for s in (_symbol(v) for v in stored or []) if s))[:60]


def _views(db, owner: str) -> dict[str, str]:
    rows = db.execute(select(OwnerView.symbol, OwnerView.text)
                      .where(OwnerView.owner_hash == owner, OwnerView.status == "active")
                      .order_by(OwnerView.created_at.desc()).limit(200)).all()
    return {s: _plain(text, 200) for symbol, text in rows if (s := _symbol(symbol))}


def _pinned(db, owner: str) -> list[str]:
    """Companies he pinned a chat turn to, newest pin first: only pins on his own live conversations (not archived, not the
    evaluation harness's)."""
    pin, chat = DossierPin, AgentConversation
    newest = func.max(pin.created_at)
    rows = db.execute(select(pin.symbol, newest).join(chat, chat.id == pin.conversation_id)
                      .where(pin.owner_hash == owner, chat.owner_hash == owner, chat.archived_at.is_(None), chat.origin.is_(None))
                      .group_by(pin.symbol).order_by(newest.desc(), pin.symbol).limit(60)).all()
    return list(dict.fromkeys(s for s in (_symbol(symbol) for symbol, _at in rows) if s))


_CAUTIONS = {"quote_not_found": "引文没能在原文里找到", "basis_unaudited": "数字未经审计",
             "caution_mark": "数字带有提示标记", "from_other_filing": "数字取自另一份申报"}


def _caution(flags) -> str:
    notes = [_CAUTIONS[f] for f in dict.fromkeys(f for f in flags if isinstance(f, str)) if f in _CAUTIONS] \
        if isinstance(flags, list) else []
    return f"注意：{'；'.join(notes)}，请自己核对。" if notes else ""


def _when(model):
    """When a check's filing happened; a check without a filing time counts from when it was written."""
    return func.coalesce(model.filed_at, model.created_at)


def _not_future(model, now: datetime):
    return or_(model.filed_at.is_(None), model.filed_at <= now)


def _later(newer, check, now: datetime):
    """``newer`` is the later check of the same assumption: by filing time, then written time, then id.  A filing dated after
    ``now`` is not a check at all."""
    return and_(newer.assumption_id == check.assumption_id, _not_future(newer, now),
                or_(_when(newer) > _when(check),
                    and_(_when(newer) == _when(check),
                         or_(newer.created_at > check.created_at,
                             and_(newer.created_at == check.created_at, newer.id > check.id)))))


def _thesis(db, owner: str, since: datetime, now: datetime | None = None) -> tuple[list[dict], set[tuple[str, str, str]]]:
    """(highlights, ``(symbol, accession, assumption id)`` of each one): assumptions of a current view whose newest check is
    ``broken``.  Newest means the latest filing, not the last one written, so an old filing checked late changes nothing."""
    now = _utc(now) if now else datetime.now(UTC)
    check, newer = ViewAssumptionCheck, aliased(ViewAssumptionCheck)
    rows = db.execute(
        select(check.id, check.symbol, check.accession_number, check.assumption_id, check.form, check.filed_at, check.created_at,
               check.reason, check.flags, ViewAssumption.text)
        .join(ViewAssumption, ViewAssumption.id == check.assumption_id)
        .join(OwnerView, OwnerView.id == check.view_id)
        .where(check.owner_hash == owner, check.verdict == "broken", check.created_at >= since, _not_future(check, now),
               ViewAssumption.owner_hash == owner, ViewAssumption.status == "active",
               OwnerView.owner_hash == owner, OwnerView.status == "active",
               ~exists().where(_later(newer, check, now)))
        .order_by(check.created_at.desc()).limit(20)).all()
    accessions = {r.accession_number for r in rows}
    urls = {(s.upper(), a): _safe_url(u) for s, a, u in db.execute(
        select(SecFilingInventory.symbol, SecFilingInventory.accession_number, SecFilingInventory.source_url)
        .where(SecFilingInventory.accession_number.in_(sorted(accessions)))).all()} if accessions else {}
    found, shown = [], set()
    for cid, symbol, accession, assumption_id, form, filed_at, created_at, reason, flags, text in rows:
        basis = f"{form or '申报'}（{filed_at:%Y-%m-%d} 提交）：" if filed_at else ""
        caution = _caution(flags)
        reason = _plain(reason, max(60, 240 - len(basis) - len(caution)))
        found.append(_highlight(f"thesis:{cid}", "thesis", _symbol(symbol), f"{symbol} 看法的依据未通过：{_plain(text, 60)}",
                                f"{basis}{reason}{caution}", created_at, urls.get((str(symbol).upper(), accession)), accession))
        shown.add((str(symbol).upper(), accession, str(assumption_id)))
    return found, shown


def _latest_accessions(db, owner: str, ids: set[str], now: datetime) -> dict[str, str]:
    """Accession of the newest check (any verdict) of each assumption in ``ids``, ordered as in ``_thesis``."""
    keys = []
    for value in ids:
        try:
            keys.append(uuid.UUID(value))
        except (ValueError, AttributeError, TypeError):
            continue
    if not keys:
        return {}
    check = ViewAssumptionCheck
    rows = db.execute(select(check.assumption_id, check.accession_number, check.filed_at, check.created_at, check.id)
                      .where(check.owner_hash == owner, check.assumption_id.in_(keys), _not_future(check, now))).all()
    best: dict[str, tuple] = {}
    for assumption_id, accession, filed_at, created_at, cid in rows:
        order = (_utc(filed_at or created_at), _utc(created_at), cid)
        if str(assumption_id) not in best or order > best[str(assumption_id)][0]:
            best[str(assumption_id)] = (order, accession)
    return {a: v[1] for a, v in best.items()}


def _changes(value) -> list[tuple[str, str]]:
    """``(assumption id, verdict)`` of the changes a thesis inbox item carries; anything malformed is left out."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return [(str(c["assumption_id"]), str(c.get("verdict"))) for c in value if isinstance(c, dict) and c.get("assumption_id")] \
        if isinstance(value, list) else []


def _inbox(db, owner: str, since: datetime, now: datetime, shown: set[tuple[str, str, str]] = frozenset()
           ) -> tuple[list[dict], int, set[str]]:
    """(highlights, unresolved confirmations, accessions of filings already alerted)."""
    item = AgentInboxItem
    columns = (item.id, item.kind, item.title, func.left(item.body, 600), item.sources, item.dedupe_key, item.created_at,
               item.payload["symbol"].as_string(), item.payload["expires_at"].as_string(), item.payload["earnings"].as_string(),
               item.payload["accession_number"].as_string(), item.payload["changes"])
    briefs = db.execute(select(*columns).where(item.owner_hash == owner, item.section == "brief", item.status == "unread",
                                               item.kind.in_(list(_INBOX_KINDS)), item.created_at >= since)
                        .order_by(item.created_at.desc()).limit(60)).all()
    confirms = db.execute(select(*columns).where(item.owner_hash == owner, item.section == "confirm",
                                                 item.status.in_(("unread", "read")))
                          .order_by(item.created_at.desc()).limit(100)).all()
    wanted = {a for r in briefs if r[1] == "thesis" for a, _v in _changes(r[11])}
    latest = _latest_accessions(db, owner, wanted, now) if wanted else {}
    found, accessions, pending = [], set(), 0
    for section, rows in (("brief", briefs), ("confirm", confirms)):
        for iid, kind, title, body, sources, dedupe_key, created_at, symbol, expires_at, earnings, filed, changes in rows:
            ref = None
            if section == "confirm":
                try:
                    if expires_at and _utc(datetime.fromisoformat(expires_at.replace("Z", "+00:00"))) <= now:
                        continue
                except ValueError:
                    pass
                pending += 1
                mapped = "confirm"
            else:
                mapped = _INBOX_KINDS[kind]
                parts = (dedupe_key or "").split(":")
                if mapped == "thesis":
                    # Key and payload name the filing; ``thesis:<accession>:<symbol>:<hash>``.
                    ref = filed or (parts[1] if parts[0] == "thesis" and len(parts) > 3 else None)
                    who = _symbol(symbol) or (_symbol(parts[2]) if parts[0] == "thesis" and len(parts) > 3 else None)
                    if _stale_thesis(_changes(changes), who, ref, latest, shown):
                        continue
                if mapped == "filing":
                    accession = earnings or (parts[-1] if parts[0] == "filing" else "")
                    if accession:
                        accessions.add(accession)
                        ref = accession
            if mapped == "thesis":
                body = (body or "").split("\n来源：", 1)[0]
                body = body.replace("要不要改看法由你定。", "").rstrip()
            match = _TITLE_SYMBOL.match(title or "")
            found.append(_highlight(f"inbox:{iid}", mapped, _symbol(symbol) or (match and match.group(1)) or None, title, body,
                                    created_at, _source_url(sources), ref))
    return found, pending, accessions


def _stale_thesis(changes: list[tuple[str, str]], symbol: str | None, accession: str | None, latest: dict[str, str],
                  shown: set[tuple[str, str, str]]) -> bool:
    """True when a thesis inbox item says nothing new: every change in it was superseded by a newer check, or is a broken
    assumption the thesis list already shows for that filing.  A recovery that still stands is kept.  An item without
    changes (older ones) is dropped only when its filing is already shown for that company."""
    if not changes:
        return any(s == symbol and a == accession for s, a, _id in shown)
    return not any((accession is None or latest.get(aid, accession) == accession)
                   and not (verdict == "broken" and (symbol, accession, aid) in shown) for aid, verdict in changes)


def _filings(db, symbols: list[str], since: datetime, skip: set[str], now: datetime | None = None) -> list[dict]:
    """Filings of his companies in the local inventory; not the text, which stays in the database.  A filing dated after
    today is a bad date, not news."""
    if not symbols:
        return []
    today_ = (_utc(now) if now else datetime.now(UTC)).date()
    row = SecFilingInventory
    rows = db.execute(select(row.symbol, row.cik, row.accession_number, row.form, row.filed_at, row.source_url)
                      .where(row.symbol.in_(symbols[:MAX_SYMBOLS]), row.filed_at >= since.date(), row.filed_at <= today_,
                             row.review_status != "rejected")
                      .order_by(row.filed_at.desc(), row.observed_at.desc()).limit(60)).all()
    found, per_symbol = [], {}
    for symbol, _cik, accession, form, filed_at, url in rows:
        if accession in skip or per_symbol.get(symbol, 0) >= FILINGS_PER_SYMBOL:
            continue
        per_symbol[symbol] = per_symbol.get(symbol, 0) + 1
        found.append(_highlight(f"filing:{accession}", "filing", symbol, f"{symbol} 新申报 {form}",
                                f"SEC EDGAR 披露 {symbol} 的 {form}，申报日 {filed_at:%Y-%m-%d}。",
                                datetime.combine(filed_at, time.min, tzinfo=UTC), _safe_url(url), accession))
    return found


_WORDS = re.compile(r"[a-z0-9]+")
_CJK_RUN = re.compile(r"[\u3400-\u9fff]+")
_PHRASE = (r"(?:请|麻烦)?(?:继续|接着说?|然后呢?|好的?|是的?|对的?|嗯|可以|行|没问题|谢谢|多谢|详细点|详细些|展开|展开说说|再说说|还有呢|为什么|为啥"
           r"|yes|yeah|yep|ok|okay|sure|continue|go on|more|thanks?|thank you|why)(?:吧|啊|呢|的|了|一下|点)?")
_FOLLOW_UP = re.compile(rf"(?:{_PHRASE}\s*){{1,3}}")        # at most three phrases: bounded backtracking
_STRIP = re.compile(r"[\W_]+")
MIN_TOPIC_TOKENS = 5        # fewer word pieces than this is a short reply, not a topic: it only fills a gap
PER_CONVERSATION = 2        # first pass: one long chat does not take the whole list


def _tokens(text: str) -> set[str]:
    """Word pieces of a question: Latin words and numbers, and every two neighbouring Chinese characters."""
    lowered = text.casefold()
    found = {w for w in _WORDS.findall(_CJK_RUN.sub(" ", lowered)) if len(w) > 1 or w.isdigit()}
    for run in _CJK_RUN.findall(lowered):
        if len(run) == 1:
            found.add(run)
        else:
            found.update(run[i:i + 2] for i in range(len(run) - 1))
    return found


def _is_follow_up(question: str) -> bool:
    return bool(_FOLLOW_UP.fullmatch(_STRIP.sub(" ", question.casefold()).strip()))


_UPPER_WORD = re.compile(r"(?<![A-Za-z])[A-Z]{2,5}(?![A-Za-z])")
_NOT_TICKERS = frozenset(
    "AI GPU CPU EPS PE PB PS ROE ROA ROI ROIC CEO CFO CTO ETF IPO FY USD GDP CPI PPI SEC API QOQ YOY TTM FCF EBIT EBITDA "
    "MACD RSI KDJ OK PK VS TMT ESG PMI FOMC".split())
_QUARTER_EN = re.compile(r"(?<![a-z])q([1-4])(?![0-9])")
_QUARTER_ZH = re.compile(r"(?<![上下前本这])第?([一二三四1-4])季度")
_YEAR = re.compile(r"(?<![0-9])(20[0-9]{2})(?![0-9])|fy\s?([0-9]{2})(?![0-9])")
_HALF = re.compile(r"(上|下)半年|(?<![a-z])h([12])(?![0-9])")
_LATIN_ALIASES = re.compile(
    r"(?<![a-z0-9])(" + "|".join(re.escape(a) for a in sorted(ALIASES, key=len, reverse=True) if a.isascii()) + r")(?![a-z0-9])")
_CJK_ALIASES = tuple(a for a in ALIASES if not a.isascii())
_DIGITS = {"一": "1", "二": "2", "三": "3", "四": "4"}


def _anchors(text: str) -> frozenset[str]:
    """What a question is about: the companies and the explicit periods it names.  Two questions that share a template but differ
    here (NVDA / AMD, Q1 / Q2, 英伟达 / 苹果) are different topics.  A company is a ticker, a name from the company directory, or an
    unknown capitalised ticker; a period is a quarter, a year or a half year.  Relative words (「上一个季度」, 「最新」) are not anchors."""
    lowered = text.casefold()
    found = {f"co:{ALIASES[a]}" for a in _LATIN_ALIASES.findall(lowered)}
    found.update(f"co:{ALIASES[a]}" for a in _CJK_ALIASES if a in lowered)
    for word in _UPPER_WORD.findall(text):
        if word in COMPANIES or (word.casefold() not in ALIASES and word not in _NOT_TICKERS):
            found.add(f"co:{word}")
    found.update(f"co:{w.upper()}" for w in _WORDS.findall(lowered) if len(w) >= 4 and w.upper() in COMPANIES)
    found.update(f"q:{q}" for q in _QUARTER_EN.findall(lowered))
    found.update(f"q:{_DIGITS.get(q, q)}" for q in _QUARTER_ZH.findall(lowered))
    for year, short in _YEAR.findall(lowered):
        found.add(f"y:{year or '20' + short}")
    found.update(f"h:{'12'[half == '下'] if half else n}" for half, n in _HALF.findall(lowered))
    return frozenset(found)


def _same_question(a: set[str], b: set[str]) -> bool:
    """A repeat or a light rewording: most word pieces of the shorter one are in the other.  Different numbers (Q2 and Q3, 2025 and 2026)
    make different questions."""
    if not a or not b:
        return a == b
    if {t for t in a if t[-1].isdigit()} != {t for t in b if t[-1].isdigit()}:
        return False
    shared = len(a & b)
    return shared / len(a | b) >= 0.6 or (min(len(a), len(b)) >= 4 and shared / min(len(a), len(b)) >= 0.85)


def _topics(rows) -> list[tuple]:
    """Pick at most ``MAX_RECENT`` different questions from rows (newest first): ``(conversation, turn, bot, question, at)``.

    Unusable ones go first (private text, too short, a bare 「继续」), then repeats of a newer question: similar wording with the same
    companies and periods.  A different company or period is a different topic, however alike the wording.  Questions with enough words come
    before short ones, and no conversation gives more than ``PER_CONVERSATION`` until the rest have had their turn; the picks are
    returned newest first.  The question is his own words, cut and cleaned; nothing is inferred or added."""
    pool, turns = [], set()
    for conversation_id, turn_id, content, created_at, bot_id in rows:
        question = _plain(content, 160)
        if turn_id in turns or len(question) < 4 or _PRIVATE.search(content or "") or _is_follow_up(question):
            continue
        turns.add(turn_id)
        tokens = _tokens(question)
        anchors = _anchors(question)
        if any(anchors == other[6] and _same_question(tokens, other[5]) for other in pool):
            continue
        pool.append((conversation_id, turn_id, bot_id, question, created_at, tokens, anchors))
    strong = [p for p in pool if len(p[5]) >= MIN_TOPIC_TOKENS]
    weak = [p for p in pool if len(p[5]) < MIN_TOPIC_TOKENS]
    picked: list[tuple] = []
    for group, cap in ((strong, PER_CONVERSATION), (strong, None), (weak, None)):
        for p in group:
            if len(picked) == MAX_RECENT:
                break
            if p not in picked and (cap is None or sum(q[0] == p[0] for q in picked) < cap):
                picked.append(p)
    picked.sort(key=lambda p: _utc(p[4]), reverse=True)
    return [p[:5] for p in picked]


def _recent(db, owner: str, now: datetime) -> list[dict]:
    """His latest different questions (a long conversation can give several): no archived or test conversations, no task posts, no
    unanswered turns, none with files.  Bounded: the newest ``RECENT_ROWS`` questions of the last ``RECENT_DAYS`` days, 800 characters each."""
    answer = aliased(AgentMessage)
    rows = db.execute(
        select(AgentMessage.conversation_id, AgentMessage.turn_id, func.left(AgentMessage.content, 800),
               AgentMessage.created_at, AgentConversation.bot_id)
        .join(AgentConversation, AgentConversation.id == AgentMessage.conversation_id)
        .where(AgentConversation.owner_hash == owner, AgentConversation.archived_at.is_(None),
               AgentConversation.origin.is_(None), AgentMessage.created_at >= now - timedelta(days=RECENT_DAYS),
               owner_message_clause(),
               exists().where(answer.conversation_id == AgentMessage.conversation_id, answer.turn_id == AgentMessage.turn_id,
                              answer.role == "assistant", answer.status == "complete", answer.content != ""),
               ~exists().where(Attachment.conversation_id == AgentMessage.conversation_id,
                               Attachment.turn_id == AgentMessage.turn_id))
        .order_by(AgentMessage.created_at.desc(), AgentMessage.sequence.desc()).limit(RECENT_ROWS)).all()
    picked = _topics(rows)
    bot_ids = {p[2] for p in picked if p[2]}
    names = dict(db.execute(select(AgentBot.id, AgentBot.name).where(AgentBot.owner_hash == owner, AgentBot.id.in_(bot_ids))).all()) \
        if bot_ids else {}
    return [{"conversation_id": str(c), "turn_id": str(t), "bot_id": str(b) if b else None,
             "bot_name": _plain(names[b], 40) if b in names else None, "question": q, "at": _utc(at).isoformat()}
            for c, t, b, q, at in picked]


# --- snapshot ------------------------------------------------------------------------------------------------

def collect(owner_hash: str, now: datetime | None = None) -> dict:
    """The snapshot for one owner (see the module doc).  Read-only: the session is rolled back, never committed."""
    now = _utc(now) if now else datetime.now(UTC)
    since = now - timedelta(days=SIGNAL_DAYS)
    unavailable: list[str] = []
    with SessionLocal() as db:
        held = _section(db, "holdings", unavailable, lambda: _held(db, owner_hash), [])
        queue = _section(db, "watching", unavailable, lambda: _queue(db, owner_hash), [])
        views = _section(db, "views", unavailable, lambda: _views(db, owner_hash), {})
        followed = list(dict.fromkeys([*held, *queue, *views]))
        pinned = _section(db, "pinned", unavailable, lambda: _pinned(db, owner_hash), [])
        symbols = list(dict.fromkeys([*followed, *pinned]))
        thesis, shown = _section(db, "thesis", unavailable, lambda: _thesis(db, owner_hash, since, now), ([], set()))
        inbox, pending, accessions = _section(db, "inbox", unavailable,
                                               lambda: _inbox(db, owner_hash, since, now, shown), ([], 0, set()))
        filings = _section(db, "filings", unavailable, lambda: _filings(db, followed, since, accessions, now), [])
        recent = _section(db, "recent", unavailable, lambda: _recent(db, owner_hash, now), [])
        held_set, pinned_set = set(held), set(pinned)
        companies = [{"symbol": s, "name": display_name(s), "held": s in held_set, "watched": s in queue, "view": views.get(s),
                      "pinned": s in pinned_set} for s in symbols]
        from .today_market import enrich
        _section(db, "market", unavailable, lambda: enrich(db,companies,now), None)
        db.rollback()
    grouped_refs = {(h["symbol"], h["_ref"]) for h in inbox if h.get("_ref") and h.get("kind") == "thesis"}
    thesis = [h for h in thesis if (h["symbol"], h.get("_ref")) not in grouped_refs]
    ranked = sorted([*thesis, *inbox, *filings], key=lambda h: (_RANK[h["kind"]], h["symbol"] not in held_set,
                                                                  -datetime.fromisoformat(h["at"]).timestamp()))
    highlights, ids, texts = [], set(), set()
    for h in ranked:
        ref = h.pop("_ref", None)
        text = (h["kind"], h["symbol"], h["title"].casefold(), ref)
        if h["id"] in ids or text in texts:
            continue
        ids.add(h["id"])
        texts.add(text)
        highlights.append(h)
    companies.sort(key=lambda c: not c["held"])
    return {"as_of": now.isoformat(),
            "counts": {"holdings": len(held), "watching": len(queue), "views": len(views), "pending": pending},
            "companies": companies, "highlights": highlights[:MAX_HIGHLIGHTS], "recent": recent,
            "unavailable": unavailable}


@router.get("/today")
async def today_endpoint(x_chat_session: str | None = Header(default=None)):
    owner = owner_hash(_owner_only(x_chat_session))
    from fastapi.responses import JSONResponse
    body = await asyncio.to_thread(collect, owner)
    return JSONResponse(body, headers={"Cache-Control":"no-store"})
