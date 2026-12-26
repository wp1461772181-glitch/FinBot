"""The owner's past turns found by meaning (``rank``), for memory recall.

One vector per finished turn: the owner's last question of the turn and the final answer (head and tail), embedded with the same
BGE-M3 model as ``recall_vectors``.  The table (``agent_turn_vectors``) keeps vectors and hashes only, never text; who may see a turn is
decided on every ``rank`` by joining the conversation (owner, not archived, not an evaluation run, bot scope) and the final answer row.

It is OFF unless ``FINBOT_TURN_VECTORS=1``: with it unset nothing is sent to the embedding service, by the live hook, by ``rank`` or by
the command line.  It is the owner's only: turns of conversations that belong to another owner are never indexed or ranked.  What leaves
the process is limited to the owner's question and the completed final answer of a turn in an unarchived conversation, and the search
query of ``rank``; never an attachment, a tool result or a tool request.
Nothing here is evidence; a hit only says which turn to read.

A vector is used only while its source is unchanged: it records the final answer row's id and the Postgres ``xmin`` of the question row
and of the answer row, and ``rank``, ``status`` and ``backfill`` all compare them with the rows as they are now.  A row edited in place
gets a new ``xmin``, so its old vector is neither ranked nor counted as current.  ``xmin`` is only the fast check: a write that leaves the
embedded text alone (the reconciliation stored under ``tool_calls``) also changes it.  ``repair``, ``backfill`` and ``index_turn`` then compare
the hash of the text as it is now with the vector's ``text_hash`` and, when equal, only write the new marker: nothing is embedded.  Changed text
stays stale until it is embedded again.  With the feature on, ``reconcile.store`` calls ``refresh_marker`` right after its write, and
``index_turn`` re-reads the turn with the answer row locked just before it writes a vector, so a sidecar written meanwhile leaves no gap.

    python -m app.turn_vectors                      # counts: turns that could be indexed, are indexed, wait (reads only)
    python -m app.turn_vectors --apply --limit 200  # embed up to 200 missing or stale turns, newest first; safe to repeat
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import Text, and_, cast, exists, func, literal_column, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from .agent_chat_models import AgentConversation, AgentMessage, AgentTask, AgentTaskRun, AgentTurnVector
from .database import SessionLocal

log = logging.getLogger(__name__)

ENV = "FINBOT_TURN_VECTORS"
VERSION = 2                     # raise it when the text recipe below changes: every older vector then counts as stale
QUESTION_CHARS = 600
ANSWER_HEAD = 1000
ANSWER_TAIL = 400               # a long answer ends with its conclusion, so the end is embedded too
FLOOR = 0.5                     # as recall_vectors.FLOOR: below this cosine a turn is not "about the same thing"
MAX_CANDIDATES = 3000           # newest vectors compared by one ``rank`` (8-12 MB); the scope is applied before this cap
BATCH = 16
HOOK_TIMEOUT = 10.0
HOOK_BACKLOG = 8                # live indexing waits for at most this many turns; more are left for the command line
DOWN_SECONDS = 30.0
QUERY_CACHE_SECONDS = 300.0
QUERY_CACHE_SIZE = 64
MAINTAIN_LIMIT = 32             # the most turns one periodic pass embeds
MAINTAIN_BATCH = 8
REPAIR_SCAN = 500               # the most stale markers one ``repair`` reads
MAINTAIN_BACKOFF = 1200.0       # after a pass whose embedding failed: no embedding for this long, doubled on each failure
MAINTAIN_BACKOFF_MAX = 3600.0
SKIPPED_PROTOCOL_KEYS = ("task_post", "clarification")      # an answer row that is a routine post or a card, not an answer to him
NON_BLANK = r"\S"                                           # Postgres regex: the text has a character that is not whitespace

_F, _LATER, _Q = aliased(AgentMessage, name="final"), aliased(AgentMessage, name="later"), aliased(AgentMessage, name="question")
_down_until = 0.0
_lock = threading.Lock()
_queries: OrderedDict = OrderedDict()
_backlog = 0
_pool: ThreadPoolExecutor | None = None
_retry_after = 0.0
_retry_failures = 0


def enabled() -> bool:
    return os.environ.get(ENV, "").strip() == "1"


def _model() -> str:
    from .knowledge.box_index import EMBED_MODEL
    return EMBED_MODEL


def _external(timeout: float):
    """The embedding service of ``recall_vectors`` (looked up when called); the only place a request leaves the process."""
    from . import recall_vectors
    return lambda texts: recall_vectors.embed(texts, timeout=timeout, attempts=1)


def configured_owner() -> str | None:
    from .agent_chat_store import owner_hash
    from .agent_task_runner import owner_credential
    credential = owner_credential()
    return owner_hash(credential) if credential else None


def turn_text(question: str, answer: str) -> str:
    """What is embedded: the question and a bounded part of the answer, whitespace folded."""
    ask, reply = " ".join(str(question).split())[:QUESTION_CHARS], " ".join(str(answer).split())
    if len(reply) > ANSWER_HEAD + ANSWER_TAIL:
        reply = f"{reply[:ANSWER_HEAD]} … {reply[-ANSWER_TAIL:]}"
    # answer first, then the question: best rank-1 on BGE-M3 in our four-format comparison
    return f"{reply}\n{ask}"


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pack(vector):
    import numpy
    return numpy.asarray(vector, dtype="<f4").tobytes()


# --- which turns may be indexed ----------------------------------------------------------------------------------

def _is_answer():
    """SQL condition on ``_F``: the row is an answer, not a tool request (``tool_calls.calls`` set and not empty, whatever its content) and
    not a card or a routine post (``SKIPPED_PROTOCOL_KEYS``).  The JSON sidecar is only tested, never selected."""
    calls = cast(_F.tool_calls["calls"], Text)
    return and_(or_(calls.is_(None), calls.in_(("[]", "null"))),
                *[cast(_F.tool_calls[key], Text).is_(None) for key in SKIPPED_PROTOCOL_KEYS])


def _question_id():
    """SQL: the id of the owner's last question before ``_F`` in its turn (NULL when there is none or only system posts)."""
    from .agent_recall import owner_message_clause
    return (select(AgentMessage.id).where(AgentMessage.conversation_id == _F.conversation_id, AgentMessage.turn_id == _F.turn_id,
                                          AgentMessage.sequence < _F.sequence, owner_message_clause())
            .order_by(AgentMessage.sequence.desc()).limit(1).correlate(_F).scalar_subquery())


def _version():
    """SQL: the fingerprint of what a vector is made from: the question row's id and ``xmin`` and the answer row's ``xmin``.  A row changed in
    place gets a new ``xmin``, so a vector made before the change no longer matches."""
    colon = literal_column("':'")
    return func.concat(cast(_Q.id, Text), colon, cast(literal_column("question.xmin"), Text), colon, cast(literal_column("final.xmin"), Text))


def _row():
    """The columns ``_prepare`` reads (no JSON sidecar): conversation_id, turn_id, answer id, answer text, question text, fingerprint."""
    return _F.conversation_id, _F.turn_id, _F.id, _F.content, _Q.content, _version()


def _finals(owner: str, model: str, *columns, conversation_id=None, turn_id=None, state: str | None = None, scope: list | None = None):
    """A select of the final answer row of each live turn of ``owner`` (``_F``; ``_Q`` is its question; ``AgentTurnVector`` is its vector or NULL).
    A turn counts when its last assistant row is complete, has text and is an answer (``_is_answer``), the owner asked in it (system posts are not
    his words), and its conversation is his, not archived, not an evaluation run's and not a scheduled task's run.  An older answer is not the
    final one once a later assistant row exists.  ``state`` "pending": only the turns without a current vector; "current": only those with one
    (same answer row, model, version and fingerprint).  ``scope``: bot ids (None: all)."""
    V, C = AgentTurnVector, AgentConversation
    where = [C.owner_hash == owner, C.archived_at.is_(None), or_(C.origin.is_(None), C.origin != "ruler"),
             _F.role == "assistant", _F.status == "complete",
             ~exists().where(_LATER.conversation_id == _F.conversation_id, _LATER.turn_id == _F.turn_id,
                             _LATER.role == "assistant", _LATER.sequence > _F.sequence),
             ~exists().where(AgentTaskRun.conversation_id == C.id), ~exists().where(AgentTask.last_conversation_id == C.id)]
    if state != "current":
        # Indexed question+answer pairs were already content- and sidecar-checked
        # at indexing time. For state="current", the source_version guard (question
        # id, question/answer xmin, model and version, message_id) invalidates any
        # row whose question or answer changed since. So skip the nonblank and
        # _is_answer() filters here, which would otherwise read every large answer
        # JSON during the live vector comparison.
        where.extend([
            _F.content.op("~")(NON_BLANK),
            _Q.content.op("~")(NON_BLANK),
            _is_answer(),
        ])
    if conversation_id is not None:
        where += [_F.conversation_id == conversation_id, _F.turn_id == turn_id]
    if scope is not None:
        where.append(C.bot_id.in_(scope))
    current = and_(V.turn_id.is_not(None), V.owner_hash == owner, V.message_id == _F.id, V.model == model, V.version == VERSION,
                   V.source_version == _version())
    if state == "pending":
        where.append(~current)
    elif state == "current":
        where.append(current)
    return (select(*columns).select_from(_F).join(C, C.id == _F.conversation_id).join(_Q, _Q.id == _question_id())
            .outerjoin(V, and_(V.conversation_id == _F.conversation_id, V.turn_id == _F.turn_id)).where(*where))


def _prepare(row) -> tuple | None:
    """(conversation_id, turn_id, message_id, text, hash, fingerprint) of a ``_row`` result, or None when the turn has nothing to embed."""
    conversation_id, turn_id, message_id, answer, question, version = row[:6]
    if not (question or "").strip() or not (answer or "").strip():
        return None
    text = turn_text(question, answer)
    return conversation_id, turn_id, message_id, text, text_hash(text), version


def _embed(texts: list[str], embedder) -> list:
    vectors = embedder(list(texts))
    sizes = {len(v) for v in vectors}
    if len(vectors) != len(texts) or len(sizes) != 1 or 0 in sizes:
        raise RuntimeError("embedding_shape")
    return vectors


def _store(db, owner: str, items: list, vectors: list, model: str) -> None:
    V = AgentTurnVector
    for (conversation_id, turn_id, message_id, _text, digest, version), vector in zip(items, vectors):
        values = {"conversation_id": conversation_id, "turn_id": turn_id, "owner_hash": owner, "message_id": message_id,
                  "text_hash": digest, "source_version": version, "model": model, "version": VERSION, "vector": _pack(vector)}
        db.execute(insert(V).values(**values).on_conflict_do_update(
            index_elements=[V.conversation_id, V.turn_id],
            set_={k: values[k] for k in ("owner_hash", "message_id", "text_hash", "source_version", "model", "version", "vector")}
            | {"updated_at": func.now()}))


def _refresh(db, owner: str, model: str, item: tuple, old) -> bool:
    """Write the current fingerprint of ``item`` into its vector, with no embedding, when the vector is still the one that was read (same
    answer row, model, version, ``text_hash`` and old marker).  The item's text and fingerprint come from one statement, so the marker is
    true for the text it hashes; a later change gives the rows a new ``xmin``.  False: the vector changed meanwhile, leave it to the next pass.
    ``updated_at`` is kept, as ``rank`` keeps the newest vectors."""
    V = AgentTurnVector
    done = db.execute(update(V).where(V.conversation_id == item[0], V.turn_id == item[1], V.owner_hash == owner, V.message_id == item[2],
                                      V.model == model, V.version == VERSION, V.text_hash == item[4], V.source_version.is_not_distinct_from(old))
                      .values(source_version=item[5], updated_at=V.updated_at))
    return done.rowcount == 1


def _settle(owner: str, model: str, rows: list) -> tuple[list, int, int]:
    """(items to embed, markers refreshed, rows with nothing to embed) of pages made by ``_page``.  A vector of the same answer row, model and
    version whose ``text_hash`` equals the current text only gets its marker written; one that lost a race is left alone for the next pass."""
    fresh, refreshed, empty = [], 0, 0
    with SessionLocal() as db:
        for row in rows:
            item = _prepare(row)
            if item is None:
                empty += 1
            elif tuple(row[7:12]) != (owner, item[2], item[4], model, VERSION):
                fresh.append(item)
            elif _refresh(db, owner, model, item, row[12]):
                refreshed += 1
        db.commit()
    return fresh, refreshed, empty


def _page(owner: str, model: str, size: int, after=None, *, marked: bool = False):
    """A page of turns without a current vector, newest first, after the cursor ``after`` (created_at, answer id): the columns of ``_row``, the
    answer's ``created_at`` and the vector's owner, answer id, text hash, model, version and marker.  ``marked``: only the turns whose vector is of the
    same answer row, model and version, so it is stale by its marker or by its text."""
    V = AgentTurnVector
    page = (_finals(owner, model, *_row(), _F.created_at, V.owner_hash, V.message_id, V.text_hash, V.model, V.version, V.source_version,
                    state="pending").order_by(_F.created_at.desc(), _F.id.desc()))
    if marked:
        page = page.where(V.owner_hash == owner, V.message_id == _F.id, V.model == model, V.version == VERSION)
    if after is not None:
        page = page.where(or_(_F.created_at < after[0], and_(_F.created_at == after[0], _F.id < after[1])))
    return page.limit(size)


# --- increment: one turn, after its answer is stored -------------------------------------------------------------

def _sync_marker(db, cid, tid, owner: str, model: str, item: tuple) -> str | None:
    """For a turn that already has a vector of the same owner, answer row, model, version and ``text_hash`` as ``item``: "current" when its
    marker is the item's, "repaired" after writing it (no embedding; the text is the one embedded).  None: no such vector, or it changed
    meanwhile, so the turn needs embedding."""
    same = (owner, item[2], item[4], model, VERSION)
    have = db.get(AgentTurnVector, (cid, tid))
    if not (have and (have.owner_hash, have.message_id, have.text_hash, have.model, have.version) == same):
        return None
    if have.source_version == item[5]:
        return "current"
    if _refresh(db, owner, model, item, have.source_version):
        db.commit()
        return "repaired"
    db.rollback()
    db.expire_all()
    have = db.get(AgentTurnVector, (cid, tid))
    if have and (have.owner_hash, have.message_id, have.text_hash, have.model, have.version, have.source_version) == (*same, item[5]):
        return "current"
    return None


def _locked(db, owner: str, model: str, cid, tid, item: tuple) -> tuple:
    """``item`` as it is now, read with the answer row locked (``reconcile.store`` locks it too), just before the vector is written.  When the
    answer row and the hash of the text are still ``item``'s, the vector is of the text as it is now and gets the marker read here, so a
    sidecar written while it was being embedded leaves no stale marker.  Otherwise ``item`` is kept, whose old marker never matches."""
    row = db.execute(_finals(owner, model, *_row(), conversation_id=cid, turn_id=tid).with_for_update(of=_F)).first()
    now = _prepare(row) if row is not None else None
    return now if now is not None and (now[2], now[4]) == (item[2], item[4]) else item


def refresh_marker(message_id) -> str:
    """Right after a write to an answer row that leaves its text alone (``reconcile.store``): write the new marker into the vector of that one
    turn, in the database only, nothing embedded or sent.  Does nothing unless ``FINBOT_TURN_VECTORS=1``.  A turn without a vector, or one whose
    text, owner, answer row, model or version differ, is left alone (``index_turn`` and ``repair`` handle it).  Returns
    off | no_owner | skipped | current | repaired | failed; never raises."""
    try:
        if not enabled():
            return "off"
        owner = configured_owner()
        if not owner:
            return "no_owner"
        model = _model()
        with SessionLocal() as db:
            ids = db.execute(select(AgentMessage.conversation_id, AgentMessage.turn_id).where(AgentMessage.id == uuid.UUID(str(message_id)))).first()
            if ids is None:
                return "skipped"
            row = db.execute(_finals(owner, model, *_row(), conversation_id=ids[0], turn_id=ids[1])).first()
            item = _prepare(row) if row is not None else None
            if item is None or item[2] != uuid.UUID(str(message_id)):
                return "skipped"
            return _sync_marker(db, ids[0], ids[1], owner, model, item) or "skipped"
    except Exception as exc:  # noqa: BLE001 - derived data; the periodic ``repair`` still finds the turn
        log.warning("turn vector marker not refreshed: %s", type(exc).__name__)
        return "failed"


def index_turn(conversation_id, turn_id, *, owner: str | None = None, embedder=None, model: str | None = None) -> str:
    """Embed one turn if it is indexable and has no current vector.  A vector whose text is unchanged only gets its marker written.  Returns
    off | no_owner | skipped | current | repaired | indexed | failed; never raises."""
    global _down_until
    try:
        if embedder is None and not enabled():
            return "off"
        if embedder is None and time.monotonic() < _down_until:
            return "failed"
        owner = owner or configured_owner()
        if not owner:
            return "no_owner"
        model = model or _model()
        cid, tid = uuid.UUID(str(conversation_id)), uuid.UUID(str(turn_id))
        with SessionLocal() as db:
            row = db.execute(_finals(owner, model, *_row(), conversation_id=cid, turn_id=tid)).first()
            item = _prepare(row) if row is not None else None
            if item is None:
                return "skipped"
            synced = _sync_marker(db, cid, tid, owner, model, item)
            if synced:
                return synced
        try:
            vectors = _embed([item[3]], embedder or _external(HOOK_TIMEOUT))
        except Exception:
            if embedder is None:
                _down_until = time.monotonic() + DOWN_SECONDS
            raise
        with SessionLocal() as db:
            if enabled():
                item = _locked(db, owner, model, cid, tid, item)
            _store(db, owner, [item], vectors, model)
            db.commit()
        return "indexed"
    except Exception as exc:  # noqa: BLE001 - derived data: a failure here never touches the turn that triggered it
        log.warning("turn vector not stored: %s", type(exc).__name__)
        return "failed"


def _run_hook(conversation_id: str, turn_id: str) -> None:
    global _backlog
    try:
        index_turn(conversation_id, turn_id)
    finally:
        with _lock:
            _backlog -= 1


def schedule(conversation_id, turn_id) -> bool:
    """Index a finished turn in the background (one worker).  Returns at once and does nothing when the feature is off or the line is long."""
    global _backlog, _pool
    if not enabled():
        return False
    with _lock:
        if _backlog >= HOOK_BACKLOG:
            return False
        _backlog += 1
        _pool = _pool or ThreadPoolExecutor(max_workers=1, thread_name_prefix="turn-vectors")
        pool = _pool
    try:
        pool.submit(_run_hook, str(conversation_id), str(turn_id))
    except Exception:  # noqa: BLE001
        with _lock:
            _backlog -= 1
        return False
    return True


# --- backfill and status (the command line) ---------------------------------------------------------------------

def status(owner: str | None = None, *, model: str | None = None) -> dict:
    """Aggregate counts only: indexable turns, those with a current vector, those waiting."""
    owner, model = owner or configured_owner(), model or _model()
    if not owner:
        return {"turns": 0, "current": 0, "pending": 0}
    with SessionLocal() as db:
        turns = db.scalar(_finals(owner, model, func.count()))
        pending = db.scalar(_finals(owner, model, func.count(), state="pending"))
    return {"turns": turns, "current": turns - pending, "pending": pending}


def backfill(owner: str | None = None, *, limit: int, embedder=None, model: str | None = None, batch: int = BATCH) -> dict:
    """Embed up to ``limit`` indexable turns without a current vector, newest first, ``batch`` at a time.  Each page is read just before it is
    sent, so a conversation archived or a row changed meanwhile is not sent; turns that cannot be indexed are not in the page at all, so they
    never use up the limit.  Safe to run again; a failed batch is counted and the run stops after three in a row (the service is down).
    With ``embedder`` None it does nothing unless ``FINBOT_TURN_VECTORS=1``.  Returns counts only."""
    done = failed = skipped = bad_streak = 0
    if embedder is None and not enabled():
        return {"embedded": 0, "failed": 0, "skipped": 0}
    owner, model = owner or configured_owner(), model or _model()
    if not owner or limit <= 0:
        return {"embedded": 0, "failed": 0, "skipped": 0}
    encode = embedder or _external(60.0)
    size, after = max(1, batch), None
    while done + failed < limit and bad_streak < 3:
        with SessionLocal() as db:
            rows = db.execute(_page(owner, model, min(size, limit - done - failed), after)).all()
        if not rows:
            break
        after = (rows[-1][6], rows[-1][2])
        part, refreshed, empty = _settle(owner, model, rows)      # a turn whose text is already embedded costs no embedding and no limit
        skipped += empty
        if refreshed:
            log.info("turn vectors: %s markers refreshed without embedding", refreshed)
        if not part:
            continue
        try:
            vectors = _embed([item[3] for item in part], encode)
            with SessionLocal() as db:
                _store(db, owner, part, vectors, model)
                db.commit()
            done, bad_streak = done + len(part), 0
        except Exception as exc:  # noqa: BLE001
            failed, bad_streak = failed + len(part), bad_streak + 1
            log.warning("turn vector batch failed: %s", type(exc).__name__)
    return {"embedded": done, "failed": failed, "skipped": skipped}


def repair(owner: str | None = None, *, model: str | None = None, scan: int = REPAIR_SCAN) -> dict:
    """Write the new marker of every vector whose answer or question row was written again without a change of the embedded text (the
    reconciliation stored under ``tool_calls``), newest first, reading at most ``scan`` stale vectors.  Database only: nothing is embedded or
    sent.  Vectors whose text changed are counted as ``stale`` and left for ``backfill``.  Returns ``{"repaired", "stale"}``."""
    owner, model = owner or configured_owner(), model or _model()
    repaired = stale = seen = 0
    after = None
    while owner and seen < scan:
        with SessionLocal() as db:
            rows = db.execute(_page(owner, model, min(50, scan - seen), after, marked=True)).all()
        if not rows:
            break
        seen, after = seen + len(rows), (rows[-1][6], rows[-1][2])
        _fresh, refreshed, _empty = _settle(owner, model, rows)
        repaired, stale = repaired + refreshed, stale + len(_fresh)
    return {"repaired": repaired, "stale": stale}


def maintain(owner: str | None = None, *, limit: int = MAINTAIN_LIMIT, embedder=None, model: str | None = None) -> dict:
    """One periodic pass (``background.run_turn_vectors``): ``repair``, then ``backfill`` of at most ``limit`` turns in small batches.  Nothing
    happens unless ``FINBOT_TURN_VECTORS=1`` (or an ``embedder`` is given).  After a failed embedding the next passes only repair, for a time
    that doubles with each failure, and a pass is left to the live hook while the hook has turns waiting.  Never raises; counts only."""
    global _retry_after, _retry_failures
    out = {"repaired": 0, "stale": 0, "embedded": 0, "failed": 0, "skipped": 0}
    if embedder is None and not enabled():
        return out
    try:
        owner, model = owner or configured_owner(), model or _model()
        if not owner:
            return out
        out |= repair(owner, model=model)
        with _lock:
            waiting = _backlog > 0 or time.monotonic() < _retry_after
        if waiting or limit <= 0:
            return out
        out |= backfill(owner, limit=limit, embedder=embedder, model=model, batch=MAINTAIN_BATCH)
        if out["failed"]:
            _retry_failures += 1
            _retry_after = time.monotonic() + min(MAINTAIN_BACKOFF_MAX, MAINTAIN_BACKOFF * 2 ** (_retry_failures - 1))
        else:
            _retry_failures, _retry_after = 0, 0.0
    except Exception as exc:  # noqa: BLE001 - derived data, and the tables may not be ready yet when the loops start
        log.warning("turn vector pass failed: %s", type(exc).__name__)
    return out


# --- rank ---------------------------------------------------------------------------------------------------------

def _bot_scope(bot_ids) -> list[uuid.UUID] | None:
    """None: every conversation of the owner; a list: those bots only (an empty list: none)."""
    if bot_ids is None:
        return None
    scope = []
    for item in bot_ids:
        try:
            scope.append(uuid.UUID(str(item)))
        except ValueError:
            continue
    return scope


def _query_vector(query: str, embedder, model: str):
    import numpy
    key = (model, hashlib.sha256(query.encode("utf-8")).hexdigest())
    now = time.monotonic()
    with _lock:
        hit = _queries.get(key)
        if hit and now - hit[0] < QUERY_CACHE_SECONDS:
            return hit[1]
    vector = numpy.asarray(_embed([query], embedder)[0], dtype="<f4")
    norm = float(numpy.linalg.norm(vector))
    if not norm or not numpy.isfinite(norm):
        raise RuntimeError("embedding_shape")
    vector = vector / norm
    with _lock:
        _queries[key] = (now, vector)
        while len(_queries) > QUERY_CACHE_SIZE:
            _queries.popitem(last=False)
    return vector


def _live_vectors(owner: str, scope: list | None, model: str) -> list[tuple]:
    """(conversation_id, turn_id, vector bytes) of the owner's live turns in scope, newest first.  Owner, archive, evaluation-run and bot
    conditions are in the WHERE, so the cap applies to what is allowed.  The vector counts only while its answer row is still the turn's last
    assistant row, complete and an answer, and the question and answer rows are unchanged since it was made (``_finals`` state "current")."""
    V = AgentTurnVector
    query = (_finals(owner, model, V.conversation_id, V.turn_id, V.vector, state="current", scope=scope)
             .order_by(V.updated_at.desc()).limit(MAX_CANDIDATES))
    with SessionLocal() as db:
        return [tuple(row) for row in db.execute(query)]


def rank(owner: str, query: str, *, bot_ids=None, limit: int = 24, timeout: float = 2.0, embedder=None, model: str | None = None) -> list[tuple[str, str, float]]:
    """``[(conversation_id, turn_id, cosine)]``, closest first, of the owner's live turns in scope whose cosine with ``query`` is at least FLOOR.
    ``bot_ids`` None: every conversation of the owner; a list: those bots'; empty: nothing.  Reads only; any failure, or the feature being
    off, gives ``[]`` (the caller goes on by words)."""
    global _down_until
    query = " ".join(str(query or "").split())[:QUESTION_CHARS]
    scope = _bot_scope(bot_ids)
    if not owner or not query or limit <= 0 or scope == []:
        return []
    if embedder is None and (not enabled() or time.monotonic() < _down_until):
        return []
    try:
        import numpy
        model = model or _model()
        try:
            wanted = _query_vector(query, embedder or _external(timeout), model)
        except Exception:
            if embedder is None:
                _down_until = time.monotonic() + DOWN_SECONDS
            raise
        rows = [row for row in _live_vectors(owner, scope, model) if len(row[2]) == wanted.shape[0] * 4]
        if not rows:
            return []
        matrix = numpy.frombuffer(b"".join(row[2] for row in rows), dtype="<f4").reshape(len(rows), -1)
        norms = numpy.linalg.norm(matrix, axis=1)
        scores = (matrix @ wanted) / numpy.where(norms > 0, norms, 1.0)
        order = numpy.argsort(-scores)[:limit]
        return [(str(rows[i][0]), str(rows[i][1]), float(scores[i])) for i in order if scores[i] >= FLOOR]
    except Exception as exc:  # noqa: BLE001
        log.warning("turn ranking unavailable: %s", type(exc).__name__)
        return []


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    from pathlib import Path

    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
    parser = argparse.ArgumentParser(description="Vectors of the owner's past turns (opt-in: FINBOT_TURN_VECTORS=1).")
    parser.add_argument("--status", action="store_true", help="print the counts (the default)")
    parser.add_argument("--apply", action="store_true", help="embed missing and stale turns, newest first; needs --limit")
    parser.add_argument("--limit", type=int, help="the most turns one --apply embeds (1-1000)")
    args = parser.parse_args(argv)
    report = {"enabled": enabled(), "before": status()}
    if args.apply:
        if not enabled():
            print(json.dumps({**report, "error": f"set {ENV}=1 to embed"}, ensure_ascii=False, indent=1))
            return 2
        if not args.limit or not 1 <= args.limit <= 1000:
            print(json.dumps({**report, "error": "--apply needs --limit between 1 and 1000"}, ensure_ascii=False, indent=1))
            return 2
        report["run"] = backfill(limit=args.limit)
        report["after"] = status()
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 1 if (report.get("run") or {}).get("failed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
