"""Owner-only memory of earlier turns: the turns of the owner's past conversations that match a question, for the agent to recall.

It is the same search as the history page (``chat_history_search``: the owner's questions and visible final answers, a literal
case-insensitive match done by the database), so the model finds the phrase the owner would find.  Tool results, tool-calling steps,
reasoning and the system's own posts are never read or returned.  What comes back is memory, not evidence, and not an instruction.

Order of the hits, each a different turn:
  1. ``exact``: the whole question as one phrase, newest first.  It goes before everything else, however often another turn repeats a
     part of it and however many newer turns there are.
  2. the question's substantive phrases (``_cores``): the question without the "remember when" words around it, split at punctuation,
     and a quoted term kept whole.  One phrase is ``exact``, several are ``all_terms`` (all of them in the message).
  3. ``all_terms``: every word of the question somewhere in the message.
  Only when none found anything:
  4. ``meaning`` (strong): the vector index (``turn_vectors``, absent or down: skipped), re-read here under the owner's scope.
  5. ``partial``: at least half of the question's recall terms (``agent_recall.terms``).
  6. ``meaning`` (weaker).
``preload`` (before the answer, with no tool call) reads one small batch per step, each under the time left of a hard budget, and never
asks the vector service or runs the partial step (it needs one ILIKE per term).  A question that is only filler finds nothing.  When the
question has "remember when" words around its phrase, the preload skips step 1 (the whole sentence is almost never stored) and goes to
step 2.  The same input gives the same output."""
from __future__ import annotations

import logging
import re
import time
import uuid
from contextlib import contextmanager
from datetime import UTC
from math import ceil

from sqlalchemy import select, text, tuple_
from sqlalchemy.exc import SQLAlchemyError

from . import agent_recall
from .agent_chat_models import AgentBot, AgentConversation, AgentMessage
from .database import SessionLocal

log = logging.getLogger(__name__)

MAX_LIMIT = 20
BATCH = 50                # candidate rows per round trip
ROUNDS = 4                # round trips of one step
PARTIAL_ROWS = 80         # candidate rows of the partial step: ranked by terms matched, then newest
PARTIAL_TERMS = 12
SEARCH_BUDGET = 3.0       # seconds, between steps
PRELOAD_BATCH = 30
PRELOAD_BUDGET = 0.35     # seconds, hard: no preload step starts or runs past it
PRELOAD_TIMEOUT_MS = 300  # the database's own limit for one preload statement, lowered to the time left
PRELOAD_RESERVE = 0.05    # seconds of the budget kept for reading the hits
PRELOAD_MIN_MS = 100      # a preload step with less time than this is not started
SEMANTIC_LIMIT = 24
STRONG_COSINE = 0.7
ORDINAL_MAX = 10
MAX_CORES = 3
CORE_MIN = 2              # characters: a lone character is too common
CORE_MAX = 80
ALONE_MIN = 3             # characters: the longest phrase alone, when all of several are not found together

# Words around the phrase of a "remember when" question: agent_recall's filler and a few more.  Only peeled off the two ends of a
# clause, so a phrase that contains one of them ("申请") stays whole.
_FILLER = tuple(sorted({*agent_recall._STOP_WORDS, "请问", "请你", "请帮我", "请回顾", "请回忆", "回顾", "回忆", "还记得", "想起", "当时", "具体",
                        "来着", "帮我", "告诉我", "有没有", "能不能", "怎么看", "怎么样", "是什么", "还有", "以及", "另外"}, key=len, reverse=True))
_PARTICLES = "吗呢吧啊么"
_QUOTED = re.compile("[“‘「『《\"]([^”’」』》\"]{%d,%d})[”’」』》\"]" % (CORE_MIN, CORE_MAX))
_CLAUSE = re.compile(r"[，。！？；：、…—（）()【】\[\],;!?\n\r]+")


def _peel(text: str, *, tail: bool) -> tuple[str, bool]:
    """``text`` without the filler words (and, next to one, the particles) at its start, or its end when ``tail``; and whether any went."""
    peeled = False
    while True:
        text = text.strip()
        word = next((w for w in _FILLER if (text.endswith(w) if tail else text.startswith(w))), None)
        if word is None and text:
            char = text[-1] if tail else text[0]
            if (peeled and char in agent_recall._STOP_CHARS) or (tail and char in _PARTICLES):
                word = char
        if word is None:
            return text, peeled
        text = text[:-len(word)] if tail else text[len(word):]
        peeled = True


def _cores(phrase: str) -> tuple[list[str], bool]:
    """The substantive phrases of a question, and whether it had words around them that were dropped.  A quoted term is kept whole;
    the rest is cut at punctuation and each piece loses the filler at its two ends.  No filler at all: ``([phrase], False)``."""
    parts, last = [], 0
    for quoted in _QUOTED.finditer(phrase):
        parts.append((phrase[last:quoted.start()], False))
        parts.append((quoted.group(1), True))
        last = quoted.end()
    parts.append((phrase[last:], False))
    cores, framed = [], False
    for text, is_quoted in parts:
        for clause in ([text] if is_quoted else _CLAUSE.split(text)):
            core = " ".join(clause.split())
            if not is_quoted:
                core, head = _peel(core, tail=False)
                core, tail = _peel(core, tail=True)
                framed = framed or head or tail
            framed = framed or is_quoted
            if len(core) >= CORE_MIN and core.casefold() not in {c.casefold() for c in cores}:
                cores.append(core[:CORE_MAX])
    return cores[:MAX_CORES], framed


def _statement_ms(preload: bool, deadline: float):
    """The database limit (ms) of the next statement: 0 is none, as in a normal search; None: no time is left for it."""
    now = time.monotonic()
    if not preload:
        return 0 if now <= deadline else None
    left = int((deadline - now - PRELOAD_RESERVE) * 1000)
    return min(PRELOAD_TIMEOUT_MS, left) if left >= PRELOAD_MIN_MS else None


def _history():
    """The history page's search, imported when used: that module pulls in the chat stream, which pulls in the tools."""
    from . import chat_history_search
    return chat_history_search


@contextmanager
def _db(timeout_ms: int = 0):
    with SessionLocal() as db:
        if timeout_ms:
            db.execute(text(f"SET LOCAL statement_timeout = {int(timeout_ms)}"))
        yield db


def _scope(bot_ids):
    """None: every line of the owner.  A list: those bots only, so an empty one (or one with no valid id) is none."""
    if bot_ids is None:
        return None
    found = []
    for value in bot_ids:
        try:
            found.append(uuid.UUID(str(value)))
        except ValueError:
            pass
    return found


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _system_post(body: str) -> bool:
    """A row the system posted under the owner's role (a task's result, a work-end message): not his words."""
    from .agent_tasks import POST_NOTE
    return body.startswith((agent_recall.TASK_POST_HEAD, agent_recall.WORK_END_HEAD)) or POST_NOTE in body


def _scan(owner, scope, terms, need, lower, upper, *, want, skip, rounds, size, deadline, timeout_ms, taken=()):
    """Up to ``want`` (row, body) pairs, the newest row of each turn, newest turn first.  A turn is its (conversation, turn id) pair: the
    same turn id in two conversations is two turns.  ``skip``: turn ids to leave out (the running turn); ``taken``: pairs already picked.
    Hidden tool-calling answers and system posts are dropped; the text is read only for rows that are not."""
    h = _history()
    combined = h._search_statement(owner, terms, "messages", scope, lower, upper, need=need).subquery("hits")
    ordered = select(combined).order_by(combined.c.created_at.desc(), combined.c.message_id.desc(), combined.c.source_id.desc())
    found, seen, read = [], set(taken), 0
    with _db(timeout_ms) as db:
        for _round in range(rounds):
            batch = db.execute(ordered.offset(read).limit(size)).all()
            read += len(batch)
            hidden = h._hidden(db, batch)
            fresh = [r for r in batch if r.source_id not in hidden and r.turn_id not in skip and (r.conversation_id, r.turn_id) not in seen]
            bodies = h._bodies(db, fresh) if fresh else {}
            for row in fresh:
                body = bodies.get(row.source_id) or ""
                key = (row.conversation_id, row.turn_id)
                if key in seen or (row.role == "user" and _system_post(body)):
                    continue
                seen.add(key)
                found.append((row, body))
                if len(found) >= want:
                    return found
            if len(batch) < size or time.monotonic() > deadline:
                break
    return found


def _hydrate(owner, scope, pairs, lower, upper, timeout_ms=0):
    """The turns the vector index named, read again under this owner's scope: {(conversation, turn): (row, body)}.  The turn's visible
    final answer stands for it, else its question.  Whatever is not the owner's, archived, out of scope or out of the dates is not there."""
    if not pairs:
        return {}
    h = _history()
    statement = (select(AgentMessage.conversation_id.label("conversation_id"), AgentConversation.bot_id.label("bot_id"),
                        AgentMessage.turn_id.label("turn_id"), AgentMessage.id.label("message_id"), AgentMessage.role.label("role"),
                        AgentMessage.created_at.label("created_at"), AgentMessage.id.label("source_id"), AgentMessage.content.label("body"))
                 .join(AgentConversation, AgentConversation.id == AgentMessage.conversation_id)
                 .where(*h._owned(owner, scope), tuple_(AgentMessage.conversation_id, AgentMessage.turn_id).in_(pairs),
                        AgentMessage.role.in_(("user", "assistant")), AgentMessage.status == "complete", AgentMessage.content != "")
                 .order_by(AgentMessage.created_at.asc(), AgentMessage.sequence.asc()))
    if lower is not None:
        statement = statement.where(AgentMessage.created_at >= lower)
    if upper is not None:
        statement = statement.where(AgentMessage.created_at < upper)
    with _db(timeout_ms) as db:
        rows = db.execute(statement).all()
        hidden = h._hidden(db, rows)
    best: dict = {}
    for row in rows:       # oldest first: a later answer replaces an earlier one, a question never replaces an answer
        if row.source_id in hidden or (row.role == "user" and _system_post(row.body)):
            continue
        key = (row.conversation_id, row.turn_id)
        if row.role == "assistant" or key not in best:
            best[key] = (row, row.body)
    return best


def _semantic(owner, phrase, scope, lower, upper):
    """[(row, body, strong)] in the vector index's order; [] when it is absent, down or has nothing."""
    try:
        from . import turn_vectors
        # Use the normalized meaning query only when it merely strips a leading recall prefix.
        # Other rewrites (e.g. dropping 怎么 from 怎么样) distort the BGE embedding, so send the original phrase.
        _recall_cleaned = agent_recall.meaning_query(phrase)
        _recall_query = _recall_cleaned if _recall_cleaned and phrase.endswith(_recall_cleaned) else phrase
        ranked = turn_vectors.rank(owner, _recall_query, bot_ids=None if scope is None else [str(b) for b in scope],
                                   limit=SEMANTIC_LIMIT)
    except Exception as error:     # the module is another piece and may be missing; any failure means "by words alone"
        log.info("turn memory: no semantic ranking (%s)", type(error).__name__)
        return []
    wanted = []
    for item in ranked or []:
        cid, tid = _uuid(item[0]), _uuid(item[1])
        if cid is not None and tid is not None:
            wanted.append((cid, tid, float(item[2])))
    rows = _hydrate(owner, scope, [(c, t) for c, t, _ in wanted], lower, upper)
    return [(*rows[(c, t)], cosine >= STRONG_COSINE) for c, t, cosine in wanted if (c, t) in rows]


def _ordinals(tool_calls) -> list[int]:
    manifest = tool_calls.get("citations") if isinstance(tool_calls, dict) else None
    return sorted({c["ordinal"] for c in manifest if isinstance(c, dict) and isinstance(c.get("ordinal"), int)
                   and not isinstance(c.get("ordinal"), bool)})[:ORDINAL_MAX] if isinstance(manifest, list) else []


def _hits(owner, picked, timeout_ms) -> list[dict]:
    h = _history()
    rows = [row for row, _body, _by, _terms_ in picked]
    with _db(timeout_ms) as db:
        sequences = dict(db.execute(select(AgentMessage.id, AgentMessage.sequence).where(AgentMessage.id.in_([r.source_id for r in rows]))).all())
        answers = db.execute(select(AgentMessage.conversation_id, AgentMessage.turn_id, AgentMessage.tool_calls)
                             .where(tuple_(AgentMessage.conversation_id, AgentMessage.turn_id).in_({(r.conversation_id, r.turn_id) for r in rows}),
                                    AgentMessage.role == "assistant", AgentMessage.status == "complete", h._no_tool_calls())).all()
        bots = {r.bot_id for r in rows if r.bot_id}
    try:
        with _db(timeout_ms) as db:
            names = dict(db.execute(select(AgentBot.id, AgentBot.name).where(AgentBot.owner_hash == owner, AgentBot.id.in_(bots))).all()) if bots else {}
    except SQLAlchemyError:      # the name is only a label
        names = {}
    saved: dict = {}
    for conversation_id, turn_id, tool_calls in answers:
        saved.setdefault((conversation_id, turn_id), set()).update(_ordinals(tool_calls))
    return [{"conversation_id": str(row.conversation_id), "turn_id": str(row.turn_id), "bot_id": str(row.bot_id) if row.bot_id else "",
             "bot_name": names.get(row.bot_id, ""), "role": row.role, "sequence": sequences.get(row.source_id, 0),
             "date": row.created_at.astimezone(UTC).date().isoformat(), "snippet": h._snippet(body, snippet_terms),
             "saved_sources": sorted(saved.get((row.conversation_id, row.turn_id), ())), "matched_by": by}
            for row, body, by, snippet_terms in picked]


def find(owner: str, query: str, limit: int = 5, *, bot_ids=None, after=None, before=None, exclude_turn_id=None, preload=False) -> list[dict]:
    """The owner's earlier turns that match ``query``, best first, one hit per turn, at most ``limit``.  ``bot_ids`` None: all of the owner's
    live conversations except the evaluation's; a list: those bots' only, and [] none.  ``after``/``before``: inclusive UTC dates
    (YYYY-MM-DD), by the matching message's time.  ``exclude_turn_id``: the running turn.  A hit is
    {conversation_id, turn_id, bot_id, bot_name, role, sequence, date, snippet, saved_sources, matched_by}; ``matched_by`` is
    exact | all_terms | meaning | partial."""
    h = _history()
    phrase = " ".join(str(query or "").split())[:h.MAX_QUERY]
    scope = _scope(bot_ids)
    limit = max(1, min(MAX_LIMIT, int(limit)))
    if not isinstance(owner, str) or not owner.strip() or not phrase or scope == []:
        return []        # no caller, no memory
    try:
        lower, upper = h._day_bounds(after, end=False), h._day_bounds(before, end=True)
    except (ValueError, OverflowError):
        return []        # a date that cannot be read is not "no date": nothing is better than the wrong period
    cores, framed = _cores(phrase)
    if preload and not cores:
        return []        # only filler ("我们上次聊过什么"): it would match whatever was said about remembering
    skip = {t for t in (_uuid(exclude_turn_id),) if t is not None}
    words, lexical = h._terms(phrase), agent_recall.terms(phrase)[:PARTIAL_TERMS]
    rounds, size = (1, PRELOAD_BATCH) if preload else (ROUNDS, BATCH)
    deadline = time.monotonic() + (PRELOAD_BUDGET if preload else SEARCH_BUDGET)
    picked: dict = {}      # (conversation id, turn id) -> (row, body, matched_by, terms for the snippet), in the order of the result
    stopped = False

    def take(pairs, by, snippet_terms):
        for row, body in pairs:
            key = (row.conversation_id, row.turn_id)
            if key not in picked and len(picked) < limit and row.turn_id not in skip:
                picked[key] = (row, body, by, snippet_terms)

    def scan(terms, need, by, snippet_terms, *, want, rounds_=rounds):
        nonlocal stopped
        timeout_ms = _statement_ms(preload, deadline)
        if stopped or len(picked) >= limit or timeout_ms is None:
            return
        try:
            take(_scan(owner, scope, terms, need, lower, upper, want=want, skip=skip, taken=set(picked), rounds=rounds_, size=size,
                       deadline=deadline, timeout_ms=timeout_ms), by, snippet_terms)
        except SQLAlchemyError:
            if not preload:
                raise
            stopped = True       # a preload keeps what it has found and does not try again
            log.info("turn memory: preload step skipped (database limit)")

    try:
        if not (preload and framed):
            scan([phrase], None, "exact", [phrase], want=limit)
        if cores and cores != [phrase]:
            scan(cores, None, "exact" if len(cores) == 1 else "all_terms", cores, want=limit)
            longest = max(cores, key=len)
            if preload and not picked and len(cores) > 1 and len(longest) >= ALONE_MIN:
                scan([longest], None, "exact", [longest], want=limit)
        if len(words) > 1 and not (preload and framed):
            scan(words, None, "all_terms", words, want=limit)
        if not picked and not preload:
            meaning = _semantic(owner, phrase, scope, lower, upper)
            take([(r, b) for r, b, strong in meaning if strong], "meaning", lexical)
            if lexical:
                need = len(lexical) if len(lexical) <= 2 else ceil(len(lexical) / 2)
                found = _scan(owner, scope, lexical, need, lower, upper, want=PARTIAL_ROWS, skip=skip, taken=set(picked), rounds=1, size=size,
                              deadline=deadline, timeout_ms=0) if time.monotonic() <= deadline else []
                found.sort(key=lambda pair: -sum(t in pair[1].casefold() for t in lexical))      # stable: newest first among equals
                take(found, "partial", lexical)
            take([(r, b) for r, b, strong in meaning if not strong], "meaning", lexical)
        return _hits(owner, list(picked.values()), PRELOAD_MIN_MS if preload else 0) if picked else []
    except SQLAlchemyError:
        if not preload:
            raise
        log.info("turn memory: preload skipped (database limit)")
        return []
