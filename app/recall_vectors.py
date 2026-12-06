"""Past conversations found by meaning (``agent_recall.search``'s second way of looking).

The lexical index matches the words of the question against the words of a conversation, so 「上次聊电动车」 does not find the
conversation that only ever said TSLA.  Here each index row (a conversation's questions, a summary segment) is embedded with the
knowledge store's model (OpenRouter ``baai/bge-m3``) and a question is compared with them by cosine.  An owner has a few hundred
rows, so the vectors live beside the rows in PostgreSQL and are compared in memory; no vector collection is kept for them.

Nothing here is required for recall to work: without the key file, the table or the network, ``rank`` says why and the caller
searches by words alone.

    python -m app.recall_vectors            # how many rows have a vector, how many are missing or stale (reads only)
    python -m app.recall_vectors --apply    # embed the missing and stale ones
    python -m app.recall_vectors --ask "上次聊电动车"   # the closest rows and their cosines (to check FLOOR against real text)
"""
from __future__ import annotations

import hashlib
import logging
import os
import time
import uuid

log = logging.getLogger(__name__)

# Measured from the box (2026-12-06, ten requests): eight took 0.7-1.4 s, two took 7-8 s.  So a question gives a request 3 s and
# asks once more: the slow one is dropped and its repeat is usually a fast one.  Both failing, recall goes on by words.
QUERY_TIMEOUT_SECONDS = 3.0
QUERY_ATTEMPTS = 2
DOWN_SECONDS = 60.0             # after a failed request, searches in this time go by words without asking again
TOP_UP_ROWS = 24                # rows without a current vector that one search embeds along with its question
BATCH = 48
TEXT_CHARS = 2400               # of a row's title and text; the model reads about this much well
# Cosine below this is not "about the same thing".  On the owner's own rows (the shadow copy, 2026-12-06) questions about things
# never discussed (a recipe, a football result) peaked at 0.43-0.47 and questions about things discussed at 0.55-0.66.  What passes
# is a hint, shown as found by meaning, for the reading model to weigh.
FLOOR = 0.5
# A row of a few characters (a conversation that is only 「你好」) has no subject to compare; its vector came out near 0.5 to
# almost any question on the box.  Such a row is still found by its words.
MIN_ROW_CHARS = 8


def comparable(title: str, text: str) -> bool:
    return len((title if title != text else "").strip()) + len(text.strip()) >= MIN_ROW_CHARS


def row_text(title: str, text: str) -> str:
    return (f"{title}\n{text}" if title else text)[:TEXT_CHARS]


def text_hash(title: str, text: str) -> str:
    return hashlib.sha256(row_text(title, text).encode("utf-8")).hexdigest()


def _key(environ=os.environ) -> str | None:
    from .knowledge.box_index import DEFAULT_EMBED_ENV, read_env_file
    path = environ.get("RAG_EMBED_ENV_FILE", DEFAULT_EMBED_ENV)
    try:
        return read_env_file(path).get("OPENROUTER_API_KEY") or None
    except OSError:
        return None


def embed(texts: list[str], *, timeout: float = QUERY_TIMEOUT_SECONDS, attempts: int = QUERY_ATTEMPTS) -> list[list[float]]:
    """Unit vectors for the texts, or an exception whose text is safe to show (never the key or the response).  The indexer's own
    client (``box_index.OpenRouterEmbedder``) waits a minute and retries three times, which a question should not sit through."""
    import httpx

    from . import model_usage
    from .knowledge.box_index import DIMENSIONS, EMBED_MODEL, EMBED_URL, RETRYABLE, _unit
    key = _key()
    if not key:
        raise RuntimeError("no_embedding_key")
    began, last = time.monotonic(), RuntimeError("embedding_failed")
    for attempt in range(max(1, attempts)):
        if attempt:
            time.sleep((1.0 if timeout > 10 else 0.2) * attempt)
        try:
            response = httpx.post(EMBED_URL, json={"model": EMBED_MODEL, "input": list(texts), "encoding_format": "float"},
                                  headers={"Authorization": "Bearer " + key}, timeout=httpx.Timeout(timeout, connect=min(3.0, timeout)))
        except Exception as exc:  # noqa: BLE001 - the request's own details (the key) never reach the log
            last = RuntimeError(f"embedding_{type(exc).__name__}")
            continue
        if response.status_code >= 400:
            last = RuntimeError(f"embedding_status_{response.status_code}")
            if response.status_code in RETRYABLE:
                continue
            break
        try:
            data = response.json()
            rows = sorted(data.get("data") or [], key=lambda row: row.get("index", 0))
            vectors = [_unit(row.get("embedding") or []) for row in rows]
        except Exception as exc:  # noqa: BLE001
            last = RuntimeError(f"embedding_{type(exc).__name__}")
            continue
        if len(vectors) != len(texts) or any(len(v) != DIMENSIONS for v in vectors):
            last = RuntimeError("embedding_shape")
            break
        usage = data.get("usage") or {}
        model_usage.record(provider="openrouter", model=EMBED_MODEL, ok=True, ms=round((time.monotonic() - began) * 1000),
                           usage={"prompt_tokens": usage.get("prompt_tokens") or usage.get("total_tokens") or 0,
                                  "total_tokens": usage.get("total_tokens") or usage.get("prompt_tokens") or 0})
        return vectors
    model_usage.record(provider="openrouter", model=EMBED_MODEL, ok=False, error=str(last), ms=round((time.monotonic() - began) * 1000))
    raise last


def _pack(vector: list[float]) -> bytes:
    import numpy
    return numpy.asarray(vector, dtype="<f4").tobytes()


def _store(db, rows, vectors, model: str) -> None:
    from sqlalchemy.dialects.postgresql import insert

    from .agent_chat_models import AgentConversationRecallVector as Vector
    for row, vector in zip(rows, vectors):
        values = {"conversation_id": row.conversation_id, "seq": row.seq, "owner_hash": row.owner_hash,
                  "text_hash": text_hash(row.title, row.text), "model": model, "vector": _pack(vector)}
        db.execute(insert(Vector).values(**values).on_conflict_do_update(
            index_elements=[Vector.conversation_id, Vector.seq],
            set_={k: values[k] for k in ("owner_hash", "text_hash", "model", "vector")}))


_down_until = 0.0      # monotonic time until which the embedding is taken as down (one process; a wrong value costs one request)


def rank(owner: str, query: str, rows: list, *, embedder=None, top_up_rows: int = TOP_UP_ROWS) -> tuple[dict[tuple[uuid.UUID, int], float], str | None]:
    """Cosine of the question with each of ``rows`` that has a current vector, as ``{(conversation_id, seq): cosine}``, and None;
    or ``{}`` and why meaning could not be used.  ``rows`` are plain values (conversation_id, seq, owner_hash, title, text), not
    session-bound objects.  Rows without a current vector are embedded with the question, the newest ``TOP_UP_ROWS`` of them, so
    the index catches up as it is used.

    It opens its own short sessions and holds none while the request to the embedding service is out.  After a failed request the
    next ``DOWN_SECONDS`` of searches do not ask again."""
    global _down_until
    import numpy
    from sqlalchemy import select

    from .agent_chat_models import AgentConversationRecallVector as Vector
    from .database import SessionLocal
    from .knowledge.box_index import EMBED_MODEL
    if not rows:
        return {}, None
    if embedder is None and not _key():
        return {}, "no_embedding_key"
    if time.monotonic() < _down_until:
        return {}, "embedding_recently_failed"
    embedder = embedder or embed
    try:
        with SessionLocal() as db:
            stored = {(v.conversation_id, v.seq): (v.text_hash, v.vector)
                      for v in db.scalars(select(Vector).where(Vector.owner_hash == owner, Vector.model == EMBED_MODEL))}
    except Exception as exc:  # noqa: BLE001 - derived data: a missing table is a reason, not a failure of recall
        return {}, f"vectors_unavailable_{type(exc).__name__}"
    current, missing = {}, []
    for row in rows:
        have = stored.get((row.conversation_id, row.seq))
        if have is not None and have[0] == text_hash(row.title, row.text):
            current[(row.conversation_id, row.seq)] = numpy.frombuffer(have[1], dtype="<f4")
        elif comparable(row.title, row.text):
            missing.append(row)
    current = {key: vector for key, vector in current.items() if key in {(r.conversation_id, r.seq) for r in rows if comparable(r.title, r.text)}}
    top_up = missing[:max(0, top_up_rows)]
    began = time.monotonic()
    try:
        vectors = embedder([query[:TEXT_CHARS], *(row_text(r.title, r.text) for r in top_up)])
    except Exception as exc:  # noqa: BLE001 - the caller goes on by words and says so
        _down_until = time.monotonic() + DOWN_SECONDS
        log.warning("recall by meaning unavailable: %s (%.1fs)", str(exc)[:80], time.monotonic() - began)
        return {}, str(exc)[:80] or type(exc).__name__
    wanted = numpy.asarray(vectors[0], dtype="<f4")
    if top_up:
        try:
            with SessionLocal() as db:
                _store(db, top_up, vectors[1:], EMBED_MODEL)
                db.commit()
        except Exception:  # noqa: BLE001 - this search still uses them; the next one embeds them again
            log.warning("recall vectors not stored", exc_info=True)
        for row, vector in zip(top_up, vectors[1:]):
            current[(row.conversation_id, row.seq)] = numpy.asarray(vector, dtype="<f4")
    return {key: float(numpy.dot(wanted, vector)) for key, vector in current.items() if vector.shape == wanted.shape}, None


def status(owner: str | None = None) -> dict:
    from sqlalchemy import select

    from .agent_chat_models import AgentConversationRecall as Row, AgentConversationRecallVector as Vector
    from .database import SessionLocal
    from .knowledge.box_index import EMBED_MODEL
    with SessionLocal() as db:
        rows = db.scalars(select(Row) if owner is None else select(Row).where(Row.owner_hash == owner)).all()
        stored = {(v.conversation_id, v.seq): v.text_hash for v in db.scalars(select(Vector).where(Vector.model == EMBED_MODEL))}
    live = [r for r in rows if comparable(r.title, r.text)]
    current = sum(1 for r in live if stored.get((r.conversation_id, r.seq)) == text_hash(r.title, r.text))
    return {"rows": len(live), "current": current, "to_embed": len(live) - current}


def backfill(owner: str | None = None, *, embedder=None) -> dict:
    """Embed every index row that has no current vector.  Safe to run again; a failed batch is reported and the rest go on."""
    from sqlalchemy import select

    from .agent_chat_models import AgentConversationRecall as Row, AgentConversationRecallVector as Vector
    from .database import SessionLocal
    from .knowledge import box_index
    encode = embedder or (lambda texts: embed(texts, timeout=60.0, attempts=box_index.ATTEMPTS))     # embed: looked up when called
    done = failed = 0
    with SessionLocal() as db:
        rows = db.scalars(select(Row) if owner is None else select(Row).where(Row.owner_hash == owner)).all()
        stored = {(v.conversation_id, v.seq): v.text_hash for v in db.scalars(select(Vector).where(Vector.model == box_index.EMBED_MODEL))}
        todo = [r for r in rows if comparable(r.title, r.text) and stored.get((r.conversation_id, r.seq)) != text_hash(r.title, r.text)]
        for start in range(0, len(todo), BATCH):
            part = todo[start:start + BATCH]
            try:
                _store(db, part, encode([row_text(r.title, r.text) for r in part]), box_index.EMBED_MODEL)
                db.commit()
                done += len(part)
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                failed += len(part)
                log.warning("recall vector batch failed: %s", str(exc)[:80])
    return {"embedded": done, "failed": failed}


def probe(question: str, top: int = 8) -> list[dict]:
    """The rows closest to a question and how close, for looking at FLOOR against real conversations.  Embeds nothing but the question."""
    from collections import Counter

    from sqlalchemy import select

    from .agent_chat_models import AgentConversationRecall as Row
    from .database import SessionLocal
    with SessionLocal() as db:
        rows = db.scalars(select(Row)).all()
    if not rows:
        return []
    owner = Counter(r.owner_hash for r in rows).most_common(1)[0][0]
    mine = [r for r in rows if r.owner_hash == owner]
    cosines, why = rank(owner, question, mine, top_up_rows=0)
    if why:
        return [{"unavailable": why}]
    by_key = {(r.conversation_id, r.seq): r for r in mine}
    return [{"cosine": round(c, 3), "shown": c >= FLOOR, "title": by_key[k].title[:40], "text": by_key[k].text[:60].replace("\n", " ")}
            for k, c in sorted(cosines.items(), key=lambda kv: kv[1], reverse=True)[:top]]


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    from pathlib import Path

    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
    parser = argparse.ArgumentParser(description="Vectors of the past-conversation index.")
    parser.add_argument("--apply", action="store_true", help="embed the missing and stale rows; without it only the counts are printed")
    parser.add_argument("--ask", help="print the closest index rows to this question, with their cosines (of the owner with the most rows)")
    args = parser.parse_args(argv)
    if args.ask:
        print(json.dumps(probe(args.ask), ensure_ascii=False, indent=1))
        return 0
    report = {"before": status()}
    if args.apply:
        report["run"] = backfill()
        report["after"] = status()
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 1 if (report.get("run") or {}).get("failed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
