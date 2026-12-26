import asyncio, hashlib, logging, threading, uuid, json
from collections import OrderedDict
from sqlalchemy import text, bindparam, literal_column, select, func, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from .config import DATABASE_URL
from .agent_chat_models import (AgentConversation, AgentConversationSummary, AgentConversationTitle, AgentMessage,
                                AgentResearchQueue)
from . import agent_context as layers
from . import agent_recall as recall
from . import turn_vectors
from .agent_workflow.fp_flags import flag
log=logging.getLogger(__name__)
ASYNC_URL=DATABASE_URL
engine=create_async_engine(ASYNC_URL,pool_pre_ping=True,connect_args={"connect_timeout":3})
Session=async_sessionmaker(engine,expire_on_commit=False)
async def _recall(hook,*args):
    # The past-conversation index is derived data: a failed update never fails the write it follows.
    await asyncio.to_thread(recall.safe_hook,hook,*args)
def owner_hash(credential: str)->str: return hashlib.sha256(credential.encode()).hexdigest()
def _message_bytes(m):
    return layers.row_bytes({"role":m.role,"content":m.content,"tool_calls":m.tool_calls,
                             "tool_call_id":m.tool_call_id,"status":m.status,"turn_id":str(m.turn_id)})
async def create_conversation(credential: str, origin: str | None = None)->str:
    async with Session() as s:
        obj=AgentConversation(owner_hash=owner_hash(credential),origin=origin); s.add(obj); await s.commit(); return str(obj.id)
async def verify_conversation(conversation_id: str, credential: str)->bool:
    try: cid=uuid.UUID(conversation_id)
    except ValueError:return False
    async with Session() as s:
        return await s.scalar(select(AgentConversation.id).where(AgentConversation.id==cid,AgentConversation.owner_hash==owner_hash(credential))) is not None
async def append_message(conversation_id: str, turn_id: str, role: str, content: str, *, tool_calls=None, tool_call_id=None,status="complete",message_id: str | None = None):
    """Store one row; returns its sequence.  ``message_id``: the row's id when the caller needs to name it before it is stored (the owner's
    messages, which the answers say they answer)."""
    async with Session() as s:
        cid=uuid.UUID(conversation_id)
        seq=(await s.scalar(select(func.coalesce(func.max(AgentMessage.sequence),0)).where(AgentMessage.conversation_id==cid)))+1
        s.add(AgentMessage(**({"id":uuid.UUID(message_id)} if message_id else {}),conversation_id=cid,turn_id=uuid.UUID(turn_id),sequence=seq,role=role,content=content,tool_calls=tool_calls,tool_call_id=tool_call_id,status=status))
        conv=await s.get(AgentConversation,cid)
        if conv: conv.updated_at=func.now()
        await s.commit()
    if role=="user":await _recall(recall.index_question,conversation_id,content)
    if role=="assistant" and status=="complete" and content.strip():
        try:turn_vectors.schedule(conversation_id,turn_id)    # opt-in, background, owner-only; derived data, so a failure is not the answer's
        except Exception:log.warning("turn vector hook failed",exc_info=True)
    return seq
async def message_texts(conversation_id: str, ids) -> dict:
    """The user messages of this conversation with these ids, id -> text (what an answer on this page quotes from an earlier page)."""
    try:cid=uuid.UUID(str(conversation_id))
    except ValueError:return {}
    wanted = []
    for item in ids:
        try:wanted.append(uuid.UUID(str(item)))
        except ValueError:pass
    if not wanted:return {}
    async with Session() as s:
        rows=(await s.execute(select(AgentMessage.id,AgentMessage.content).where(AgentMessage.conversation_id==cid,
              AgentMessage.role=="user",AgentMessage.id.in_(wanted)))).all()
    return {str(i):content for i,content in rows}
async def move_message(conversation_id: str, message_id: str, turn_id: str) -> bool:
    """Put a stored row under another turn (the owner's message that a running turn took in: from then on it is part of that turn).
    False when there is no such row in this conversation."""
    async with Session() as s:
        row=await s.get(AgentMessage,uuid.UUID(message_id))
        if row is None or row.conversation_id!=uuid.UUID(conversation_id): return False
        row.turn_id=uuid.UUID(turn_id)
        await s.commit()
        return True
async def history(conversation_id: str, credential: str, limit_bytes=14000):
    if not await verify_conversation(conversation_id,credential): return None
    async with Session() as s:
        rows=(await s.scalars(select(AgentMessage).where(AgentMessage.conversation_id==uuid.UUID(conversation_id)).order_by(AgentMessage.sequence.desc()).limit(500))).all()
        rows=list(reversed(rows))
        output=[]; used=0
        # Keep complete turns only; group by turn ID and include newest full groups.
        groups=[(group[0].turn_id,group) for group in layers.group_by_turn(rows,key=lambda row:row.turn_id)]
        for _,group in reversed(groups):
            if not group or group[0].role != "user" or group[-1].role != "assistant" or group[-1].status != "complete":
                continue
            size=sum(_message_bytes(m) for m in group)
            if used+size>limit_bytes: break
            output[0:0]=[{"id":str(m.id),"role":m.role,"content":m.content,"tool_calls":m.tool_calls,"tool_call_id":m.tool_call_id,"status":m.status,"turn_id":str(m.turn_id)} for m in group]; used+=size
        return output
CONTEXT_ROWS = 500       # how many of the newest rows a turn reads


def _made_segment(x) -> dict:
    return {"seq": x.seq, "from_sequence": x.from_sequence, "upto_sequence": x.upto_sequence, "content": x.content,
            "turn_ids": [str(t) for t in x.turn_ids] if x.turn_ids else None}


async def _read_full(conversation_id: str, credential: str, limit: int):
    """The newest ``limit`` rows (oldest first, every column as stored), the summary segments and how many rows were read; None
    when the conversation is not this credential's."""
    if not await verify_conversation(conversation_id, credential):
        return None
    cid = uuid.UUID(conversation_id)
    async with Session() as s:
        rows = (await s.scalars(select(AgentMessage).where(AgentMessage.conversation_id == cid)
                                .order_by(AgentMessage.sequence.desc()).limit(limit))).all()
        segments = (await s.scalars(select(AgentConversationSummary)
                                    .where(AgentConversationSummary.conversation_id == cid)
                                    .order_by(AgentConversationSummary.seq.asc()))).all()
    stored = [{"id": str(m.id), "role": m.role, "content": m.content, "tool_calls": m.tool_calls, "tool_call_id": m.tool_call_id,
               "status": m.status, "turn_id": m.turn_id, "sequence": m.sequence} for m in reversed(rows)]
    return stored, [_made_segment(x) for x in segments], len(rows)


# --- the lean read of a kernel turn -----------------------------------------------------------------------------------
# A long conversation is mostly bytes the model is never sent: tool result bodies, the checking text of every citation, the
# result of every traced tool call.  The kernel's first model call needs the rows only through ``agent_context`` (who said what, the
# turn each row belongs to, the status and sequence that order and cut them, the citations the catalogue lists and the
# ``reply_to`` that pairs an answer with its questions) and through the legacy web hydration in ``agent_workflow.semantic``
# (audit tasks and gate, the ``web_research`` trace outcome, the web citations).  ``lean_protocol`` is the one statement of what of a
# stored answer is kept; the database returns the stored bodies and this module trims them.
# The full read stays the default: a caller that wants the rows as stored (``l1_rows`` with tool bodies) does not pass ``lean``.

PROTOCOL_KEEP = ("calls", "reasoning_content", "reasoning_details", "reply_to")   # the protocol fields a model history carries
AUDIT_KEEP = ("tasks", "gate_passed")           # what the legacy web hydration reads of an answer's audit
TRACE_KEEP = "web_research"                      # ...and the only tool trace it reads


def _lean_trace(item: dict) -> dict:
    result = item.get("result")
    return {"name": item.get("name"), "status": item.get("status"), "call_id": item.get("call_id"),
            "result": {"ok": result.get("ok"), "count": result.get("count")} if isinstance(result, dict) else None}


CITATION_KEEP = ("ordinal", "title", "source_type", "quote", "unavailable", "derived", "parents", "check_text")
QUOTE_KEEP = 128                                 # a quote up to this many characters is kept exactly


def _lean_citation(item):
    """The lean projection of one stored citation.

    THIS PROJECTED ROW IS ONLY FOR ``turn_catalogue_entry`` (the catalogue the model is shown).  It is NEVER used to show a user the
    original quote: a long non-web quote is cut to its first character here, because the catalogue only reads ``bool(quote)``.

    A web citation keeps every key (the legacy hydration reads them) with ``check_text`` emptied when present.  Any other citation
    keeps only ``CITATION_KEEP`` (``check_text`` emptied when present, a quote longer than ``QUOTE_KEEP`` reduced to its first
    character so its truthiness survives) and, of its ``calculation``, only ``parents`` when that is a mapping.  Anything that is
    not a mapping is returned as it is.  Idempotent."""
    if not isinstance(item, dict):
        return item
    if item.get("source_type") == "web":
        return {**item, "check_text": ""} if "check_text" in item else item
    lean = {key: item[key] for key in CITATION_KEEP if key in item}
    if "check_text" in lean:
        lean["check_text"] = ""
    quote = lean.get("quote")
    if isinstance(quote, str) and len(quote) > QUOTE_KEEP:
        lean["quote"] = quote[:1]
    if "calculation" in item:
        calculation = item["calculation"]
        lean["calculation"] = ({key: calculation[key] for key in ("parents",) if key in calculation}
                               if isinstance(calculation, dict) else calculation)
    return lean


def lean_protocol(protocol):
    """The part of a stored assistant ``tool_calls`` record that a kernel turn reads, and nothing heavy.

    Kept as stored: ``PROTOCOL_KEEP``; every citation as projected by ``_lean_citation`` (a web citation whole with its checking text
    emptied, because the legacy hydration marks a citation that had one ``evidence_incomplete``; any other citation reduced to the
    keys the turn catalogue reads, with a long quote cut to its first character); of the audit only ``AUDIT_KEEP``; of the tool
    trace only the ``web_research`` entries, each with its name, status, call id and the ``ok`` and ``count`` of its result.
    Anything that is not a mapping (an older list, nothing) is returned as it is.  Idempotent."""
    if not isinstance(protocol, dict):
        return protocol
    lean = {key: protocol[key] for key in PROTOCOL_KEEP if key in protocol}
    if "citations" in protocol:
        citations = protocol["citations"]
        lean["citations"] = [_lean_citation(item) for item in citations] if isinstance(citations, list) else citations
    if "audit" in protocol:
        audit = protocol["audit"]
        lean["audit"] = {key: audit[key] for key in AUDIT_KEEP if key in audit} if isinstance(audit, dict) else audit
    if "tool_trace" in protocol:
        trace = protocol["tool_trace"]
        lean["tool_trace"] = ([_lean_trace(item) for item in trace if isinstance(item, dict) and item.get("name") == TRACE_KEEP]
                              if isinstance(trace, list) else trace)
    return lean


def lean_row(row: dict) -> dict:
    """A stored row as the lean read returns it: a tool row without its body, an answer with ``lean_protocol``."""
    if row.get("role") == "tool":
        return {**row, "content": ""}
    if row.get("role") == "assistant":
        return {**row, "tool_calls": lean_protocol(row.get("tool_calls"))}
    return row


# The read is two narrow steps.  Step one reads each row's metadata (never a body) for the newest rows, fresh on every request.  Step
# two reads the bodies (``content``, ``tool_calls``) of the non-tool rows whose projection is not in the cache, in one select, and
# ``lean_protocol`` trims them here.  A tool row's body is never read: its content is empty and its ``tool_calls`` ``None``.
# The cache holds only the compact projection of a row body, keyed by (conversation, message, xmin): any update of a row gives it
# a new xmin, so an edited row is a miss.  Everything that can change under a row (sequence, turn, status, which rows are the
# newest) comes from step one, so the cache cannot make those stale.  It is a process-wide, bounded LRU; a hit is decoded from
# bytes, so nobody can mutate what the cache holds.

CACHE_ENTRIES = 3500                 # rows kept
CACHE_BYTES = 16 * 1024 * 1024       # their projected bytes
CACHE_ENTRY_BYTES = 1024 * 1024      # a larger projection is read each time and not kept (it would push out many smaller ones)
_XMIN = literal_column("xmin::text").label("xmin")
_MESSAGES = AgentMessage.__table__


class _ProjectionCache:
    """A bounded LRU of immutable row projections as bytes.  Thread-safe; every operation is short and never awaits."""

    def __init__(self, max_entries: int, max_bytes: int, max_entry_bytes: int):
        self.max_entries, self.max_bytes, self.max_entry_bytes = max_entries, max_bytes, max_entry_bytes
        self._items: OrderedDict = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            blob = self._items.get(key)
            if blob is not None:
                self._items.move_to_end(key)
            return blob

    def put(self, key, blob: bytes) -> None:
        size = len(blob)
        if size > self.max_entry_bytes or size > self.max_bytes:
            return
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._bytes -= len(old)
            self._items[key] = blob
            self._bytes += size
            while self._items and (len(self._items) > self.max_entries or self._bytes > self.max_bytes):
                _, evicted = self._items.popitem(last=False)
                self._bytes -= len(evicted)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0

    def stats(self) -> tuple[int, int]:
        with self._lock:
            return len(self._items), self._bytes


_CACHE = _ProjectionCache(CACHE_ENTRIES, CACHE_BYTES, CACHE_ENTRY_BYTES)


def _project(role: str, content, tool_calls) -> bytes:
    """The lean body of a non-tool row (``lean_row``'s ``content`` and ``tool_calls``) as bytes."""
    protocol = lean_protocol(tool_calls) if role == "assistant" else tool_calls
    return json.dumps({"content": content, "tool_calls": protocol}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _lean_rows_stmt(cid, limit: int):
    """Step one: the newest rows' metadata, no body column at all."""
    return (select(_MESSAGES.c.id, _MESSAGES.c.sequence, _MESSAGES.c.turn_id, _MESSAGES.c.role, _MESSAGES.c.status,
                   _MESSAGES.c.tool_call_id, _XMIN)
            .where(_MESSAGES.c.conversation_id == cid).order_by(_MESSAGES.c.sequence.desc()).limit(limit))


def _bodies_stmt(cid, ids):
    """Step two: the bodies of these rows of this conversation (the conversation is scoped here as well as in step one)."""
    return (select(_MESSAGES.c.id, _MESSAGES.c.content, _MESSAGES.c.tool_calls, _XMIN)
            .where(_MESSAGES.c.conversation_id == cid, _MESSAGES.c.id.in_(ids)))


async def _fetch_lean_rows(s, cid, limit: int) -> list[dict]:
    """The newest ``limit`` rows of a conversation, oldest first, in the lean form (see ``lean_row``): the metadata is read from the
    database now; an answer's or question's body comes from the projection cache when the row's xmin is unchanged, else from one batched
    select, and is cached.  A tool row has an empty ``content`` and no ``tool_calls``."""
    meta = (await s.execute(_lean_rows_stmt(cid, limit))).all()
    meta.reverse()                       # oldest first: the newest rows are touched last and are the last the LRU evicts
    cid_text = str(cid)
    roles = {r.id: r.role for r in meta}
    keys = {r.id: (cid_text, str(r.id), r.xmin) for r in meta if r.role != "tool"}
    blobs, missing = {}, []
    for row_id, key in keys.items():
        blob = _CACHE.get(key)
        if blob is None:
            missing.append(row_id)
        else:
            blobs[row_id] = blob
    if missing:
        for row in (await s.execute(_bodies_stmt(cid, missing))).all():
            blob = _project(roles[row.id], row.content, row.tool_calls)
            blobs[row.id] = blob
            if row.xmin == keys[row.id][2]:   # the version step one saw (always, in a repeatable-read transaction)
                _CACHE.put(keys[row.id], blob)
        if len(blobs) != len(keys):
            raise LookupError("a row of the lean read disappeared")
    out = []
    for r in meta:
        body = json.loads(blobs[r.id]) if r.id in blobs else {"content": "", "tool_calls": None}
        out.append({"id": str(r.id), "role": r.role, "content": body["content"], "tool_calls": body["tool_calls"],
                    "tool_call_id": r.tool_call_id, "status": r.status, "turn_id": r.turn_id, "sequence": r.sequence})
    return out


async def _read_lean(conversation_id: str, credential: str, limit: int):
    """``_read_full`` in the lean form, in one read-only repeatable-read transaction: the owner check, the rows' metadata, the bodies
    and the summaries all see one snapshot, and the metadata and the ownership are read from the database on every request."""
    try:
        cid = uuid.UUID(conversation_id)
    except ValueError:
        return None
    async with Session() as s:
        await s.connection(execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True})
        owned = await s.scalar(select(AgentConversation.id).where(AgentConversation.id == cid,
                                                                  AgentConversation.owner_hash == owner_hash(credential)))
        if owned is None:
            return None
        rows = await _fetch_lean_rows(s, cid, limit)
        segments = (await s.scalars(select(AgentConversationSummary)
                                    .where(AgentConversationSummary.conversation_id == cid)
                                    .order_by(AgentConversationSummary.seq.asc()))).all()
    return rows, [_made_segment(x) for x in segments], len(rows)


async def conversation_context(conversation_id: str, credential: str, *, window: int | None = None,
                               l1_bytes: int | None = None, l2_bytes: int | None = None, l3_bytes: int | None = None,
                               anchored: bool = False, upto_sequence: int | None = None, exclude_turns=(), lean: bool = False):
    """What the next turn of this conversation carries of the turns before it, by layer (the rule is
    ``agent_context.layer_rows``; this reads the rows and the segments).  None when the conversation
    is not this credential's.  ``anchored`` (kernel turns) moves the layer boundary on a fixed grid.
    ``upto_sequence`` / ``exclude_turns``: the history as of a moment, without the rows of turns that were still running then
    (a separate turn started from a message that arrived while another turn worked, 3c).

    ``lean`` (the kernel sending history to the model, nothing else): the rows come back without what that turn never reads, a tool
    row's body and an answer's checking text, trace results and audit detail (``lean_protocol``).  Every layer, the turns, the
    catalogue, the summary coverage, the unfinished turns and the messages built from them are the same as the full read gives; only
    ``l1_rows`` differs, and only in those fields.  A caller that needs the rows as stored (the context report, the summary) leaves
    it off.  If the lean read fails for any reason the full one is made, so the option can only make a turn faster."""
    limit = layers.ANCHORED_ROWS if anchored else CONTEXT_ROWS
    read = None
    if lean:
        try:
            read = await _read_lean(conversation_id, credential, limit)
        except Exception as exc:     # the type only: a database error can carry statement parameters
            log.warning("the lean read failed (%s); reading the conversation in full", type(exc).__name__)
        else:
            if read is None:
                return None
    if read is None:
        read = await _read_full(conversation_id, credential, limit)
        if read is None:
            return None
    rows, made, fetched = read
    # The sizes follow the window of the model that will read them (the catalog's window; default 128k).
    sizes = layers.layer_sizes(window) if window else (layers.L1_BYTES, layers.L2_BYTES, layers.L3_BYTES)
    l1_bytes, l2_bytes, l3_bytes = (given if given is not None else size
                                    for given, size in zip((l1_bytes, l2_bytes, l3_bytes), sizes))
    skip = {uuid.UUID(str(t)) for t in exclude_turns or ()}
    stored = [row for row in rows if (upto_sequence is None or row["sequence"] <= upto_sequence) and row["turn_id"] not in skip]
    if not anchored:
        return layers.layer_rows(stored, made, l1_bytes=l1_bytes, l2_bytes=l2_bytes, l3_bytes=l3_bytes)
    stored, front = layers.window_rows(stored, made[-1]["upto_sequence"] if made else 0, fetched >= limit, layers.ANCHOR_GRID)
    # Kernel turns only: each turn's citation entry stands after its own answer (a stable prefix), not once after the question.
    inline = {"inline_catalogue": True} if flag("FINBOT_KERNEL_INLINE_CATALOGUE", True) else {}
    return layers.layer_rows(stored, made, l1_bytes=l1_bytes, l2_bytes=l2_bytes, l3_bytes=l3_bytes,
                             anchor_grid=layers.ANCHOR_GRID, anchor_front=front, **inline)


async def load_turn_citation(conversation_id: str, credential: str, turn_id: str, ordinal: int) -> dict:
    """Read one immutable citation manifest entry from an owned final answer."""
    try:
        cid, tid = uuid.UUID(conversation_id), uuid.UUID(turn_id)
        if isinstance(ordinal, bool) or not isinstance(ordinal, int) or ordinal < 1:
            return {"ok": False, "error_code": "history_citation_invalid"}
    except (ValueError, TypeError, AttributeError):
        return {"ok": False, "error_code": "history_citation_not_found"}
    async with Session() as s:
        owner = await s.scalar(select(AgentConversation.id).where(
            AgentConversation.id == cid, AgentConversation.owner_hash == owner_hash(credential)))
        if owner is None: return {"ok": False, "error_code": "history_citation_not_found"}
        rows = (await s.scalars(select(AgentMessage).where(AgentMessage.conversation_id == cid,
            AgentMessage.turn_id == tid, AgentMessage.role == "assistant").order_by(AgentMessage.sequence))).all()
    finals = [m for m in rows if m.status == "complete" and m.content and not (
        isinstance(m.tool_calls, dict) and m.tool_calls.get("calls"))]
    if not finals: return {"ok": False, "error_code": "history_citation_not_found"}
    if len(finals) != 1: return {"ok": False, "error_code": "history_citation_invalid"}
    manifest = finals[0].tool_calls.get("citations", []) if isinstance(finals[0].tool_calls, dict) else []
    if not isinstance(manifest, list): return {"ok": False, "error_code": "history_citation_invalid"}
    candidate_matches = [c for c in manifest if isinstance(c, dict) and c.get("ordinal") == ordinal]
    if any(isinstance(c.get("ordinal"), bool) or not isinstance(c.get("ordinal"), int) for c in candidate_matches):
        return {"ok": False, "error_code": "history_citation_invalid"}
    matches = candidate_matches
    if len(matches) > 1: return {"ok": False, "error_code": "history_citation_invalid"}
    if not matches: return {"ok": False, "error_code": "history_citation_not_found"}
    if (not isinstance(matches[0].get("source_type"), str) or not isinstance(matches[0].get("title"), str)
            or not isinstance(matches[0].get("quote"), str)):
        return {"ok": False, "error_code": "history_citation_invalid"}
    return {"ok": True, "citation": dict(matches[0]), "origin": {"turn_id": str(tid), "ordinal": ordinal}}


READ_TURN_CHARS = 12000


def _cut_text(text: str) -> tuple[str, bool]:
    """A stored text for ``read_turn``: whole, or its first 12,000 characters and a mark saying how long it was."""
    text = text or ""
    if len(text) <= READ_TURN_CHARS: return text, False
    return text[:READ_TURN_CHARS] + f"\n…（已截断，原文共 {len(text)} 字）", True


async def read_turn(conversation_id: str, credential: str, turn_id: str) -> dict | None:
    """One earlier turn of this conversation as it was said: the owner's message(s) of the turn in order, its final answer, its time and the
    turns just before and after.  None when the conversation is not this credential's or has no such turn."""
    try:
        cid, tid = uuid.UUID(str(conversation_id)), uuid.UUID(str(turn_id))
    except (ValueError, TypeError, AttributeError):
        return None
    async with Session() as s:
        owned = await s.scalar(select(AgentConversation.id).where(AgentConversation.id == cid, AgentConversation.owner_hash == owner_hash(credential)))
        if owned is None: return None
        rows = (await s.scalars(select(AgentMessage).where(AgentMessage.conversation_id == cid, AgentMessage.role.in_(("user", "assistant")))
                                .order_by(AgentMessage.sequence))).all()
    first: dict = {}
    for m in rows:
        first.setdefault(m.turn_id, m.sequence)
    if tid not in first: return None
    order = sorted(first, key=first.get)
    at = order.index(tid)
    mine = [m for m in rows if m.turn_id == tid]
    users = [m for m in mine if m.role == "user"]
    final = next((m for m in reversed(mine) if m.role == "assistant" and (m.content or "").strip()
                  and not (isinstance(m.tool_calls, dict) and m.tool_calls.get("calls"))), None)
    named = layers.reply_to_of({"tool_calls": final.tool_calls} if final is not None else None)
    if named:     # the answer names the messages it answered; a message it did not answer is not part of this turn's story
        answered = [m for m in users if str(m.id) in named]
        users = answered or users
    texts = [_cut_text(m.content) for m in users]
    answer = _cut_text(final.content) if final is not None else (None, False)
    stamp = (users[0] if users else mine[0]).created_at
    return {"turn_id": str(tid), "time": stamp.isoformat() if stamp else None, "user_messages": [t for t, _ in texts], "answer": answer[0], "answer_status": (final.status or "complete") if final is not None else "no_answer",
            "cut": any(c for _, c in texts) or answer[1], "previous_turn_id": str(order[at - 1]) if at else None,
            "next_turn_id": str(order[at + 1]) if at + 1 < len(order) else None}


async def citation_remembered(conversation_id: str, credential: str, turn_id: str, ordinal: int) -> bool:
    """Whether a {turn_id, ordinal} may be fetched although the turn is no longer in the visible catalogue:
    the newest rolling summary names it as a source, or the turn lies inside what the summary covers."""
    try:
        cid, tid = uuid.UUID(conversation_id), uuid.UUID(turn_id)
    except (ValueError, TypeError, AttributeError):
        return False
    if not await verify_conversation(conversation_id, credential):
        return False
    async with Session() as s:
        latest = (await s.scalars(select(AgentConversationSummary).where(AgentConversationSummary.conversation_id == cid)
                                  .order_by(AgentConversationSummary.seq.desc()).limit(1))).first()
        if latest is None:
            return False
        rolling = layers.parse_rolling(latest.content)
        for key in layers.ROLLING_SOURCED:
            for item in (rolling or {}).get(key, []):
                if isinstance(item, dict) and item.get("turn_id") == turn_id and item.get("ordinal") == ordinal:
                    return True
        last = await s.scalar(select(func.max(AgentMessage.sequence)).where(AgentMessage.conversation_id == cid,
                                                                             AgentMessage.turn_id == tid))
    return last is not None and last <= latest.upto_sequence


async def append_summary(conversation_id: str, from_sequence: int, upto_sequence: int, content: str, turn_ids=None) -> bool:
    """Append the next summary segment.  False when it would not move the covered range forward
    (another task got there first) or when the segment number was taken in the meantime."""
    cid = uuid.UUID(conversation_id)
    async with Session() as s:
        last = (await s.execute(select(AgentConversationSummary.seq, AgentConversationSummary.upto_sequence)
                                .where(AgentConversationSummary.conversation_id == cid)
                                .order_by(AgentConversationSummary.seq.desc()).limit(1))).first()
        if last is not None and upto_sequence <= last.upto_sequence:
            return False
        s.add(AgentConversationSummary(conversation_id=cid, seq=(last.seq if last else 0) + 1,
                                       from_sequence=from_sequence, upto_sequence=upto_sequence, content=content,
                                       turn_ids=[str(t) for t in turn_ids] if turn_ids else None))
        seq=(last.seq if last else 0) + 1
        try:
            await s.commit()
        except IntegrityError:
            await s.rollback()
            return False
    await _recall(recall.index_summary, conversation_id, seq, content)
    return True


def _eligible_turn_groups(rows):
    groups=layers.group_by_turn(rows,key=lambda row:row.turn_id)
    # A tool-request row is written complete before its tools run, so a turn that ends on one
    # is still running: its answer is not there yet and must not be restored half-finished.
    def tool_request(row):
        protocol=getattr(row,"tool_calls",None)
        return isinstance(protocol,dict) and bool(protocol.get("calls"))
    return [group for group in groups
            if group and group[0].role=="user" and group[-1].role=="assistant"
            and group[-1].status in {"complete","failed","cancelled"}
            and not tool_request(group[-1])]


def _select_message_page(groups, before_sequence=None, limit_turns=20):
    """Choose complete turns for the browser, newest first.

    The browser history is not the model context: it has no total byte budget.  A page
    is bounded by whole turns so a restored answer always carries its own tool rows;
    before_sequence is the exclusive cursor returned as next_before.
    """
    # Turns that ran together overlap in their rows.  A page is a set of whole turns taken in the order they were answered (the order of
    # the model's history too), so the cursor is a position in that order: every turn left for the next page ends before it.
    groups=sorted(groups,key=lambda group:group[-1].sequence)
    if before_sequence is not None:
        groups=[group for group in groups if group[-1].sequence < before_sequence]
    if limit_turns is None:
        selected,rest=groups,[]
    else:
        keep=max(1,min(100,int(limit_turns)))
        selected,rest=groups[-keep:],groups[:-keep]
    has_more=bool(rest)
    next_before=None
    if has_more and selected:
        # The first row of the oldest turn on the page, as always, when everything left ends before it; else (a turn left behind
        # overlaps it) the last row of that turn, which every turn left ends before.
        next_before=selected[0][0].sequence if selected[0][0].sequence > max(group[-1].sequence for group in rest) else selected[0][-1].sequence
    return selected,has_more,next_before


def _is_postgres(session) -> bool:
    """Whether this session talks to PostgreSQL (the paged SQL below needs it); a stand-in session in a test does not."""
    try:
        return session.get_bind().dialect.name=="postgresql"
    except Exception:
        return False


# Whether a stored row asks for tools (``tool_calls`` is a protocol object with a non-empty ``calls``): the SQL form of the test in
# ``_eligible_turn_groups``.  A turn that ends on such a row is still running.  Written on the JSON column without a jsonb cast (which
# rejects a stored \u0000), and only ever evaluated on the final rows of the turns a page is choosing among.
_TOOL_REQUEST_SQL=("coalesce((json_typeof(m.tool_calls)='object') AND (CASE json_typeof(m.tool_calls -> 'calls') "
                   "WHEN 'array' THEN json_array_length(m.tool_calls -> 'calls')>0 "
                   "WHEN 'object' THEN (m.tool_calls -> 'calls')::text ~ '[^\\s{}]' "
                   "WHEN 'string' THEN (m.tool_calls ->> 'calls')<>'' "
                   "WHEN 'number' THEN (m.tool_calls ->> 'calls')::numeric<>0 "
                   "WHEN 'boolean' THEN (m.tool_calls ->> 'calls')='true' ELSE false END), false)")
# Turn metadata only: no content, no tool_calls.  One row per turn that starts with the owner's message and ends with an assistant row that
# is complete, failed or cancelled, newest answer first.  The row order inside a turn is the stored order (sequence, then time, then id).
_TURN_CANDIDATES_SQL=("SELECT t.turn_id AS turn_id, t.first_seq AS first_seq, t.last_seq AS last_seq, t.last_id AS last_id FROM ("
    "SELECT turn_id, min(sequence) AS first_seq, max(sequence) AS last_seq, "
    "(array_agg(role ORDER BY sequence ASC, created_at ASC, id ASC))[1] AS first_role, "
    "(array_agg(role ORDER BY sequence DESC, created_at DESC, id DESC))[1] AS last_role, "
    "(array_agg(status ORDER BY sequence DESC, created_at DESC, id DESC))[1] AS last_status, "
    "(array_agg(id ORDER BY sequence DESC, created_at DESC, id DESC))[1] AS last_id "
    "FROM agent_messages WHERE conversation_id = :cid GROUP BY turn_id) t "
    "WHERE t.first_role = 'user' AND t.last_role = 'assistant' AND t.last_status IN ('complete','failed','cancelled')")


def _turn_candidates_statement(before_sequence, limit, offset):
    sql=_TURN_CANDIDATES_SQL+(" AND t.last_seq < :before" if before_sequence is not None else "")
    sql+=" ORDER BY t.last_seq DESC, t.first_seq DESC, t.turn_id DESC"
    if limit is not None: sql+=" LIMIT :lim OFFSET :off"
    return text(sql)


async def _select_turns_sql(s, cid, before_sequence, keep):
    """The page chosen in SQL, from metadata alone: (turns oldest first, has_more, next_before); each turn is (turn_id, first_seq, last_seq).
    The same choice as ``_select_message_page`` over ``_eligible_turn_groups``: whole turns in the order they were answered, the cursor
    exclusive, ``keep`` None for all of them."""
    want=None if keep is None else keep+1       # one more than the page, to know whether anything older is left and where it ends
    found=[]; offset=0
    while True:
        params={"cid":cid}
        if before_sequence is not None: params["before"]=int(before_sequence)
        if want is not None: params.update(lim=want,off=offset)
        rows=(await s.execute(_turn_candidates_statement(before_sequence,want,offset),params)).all()
        # A turn whose final row still asks for tools is running: leave it out (read on the few rows of this batch only).
        running=set()
        if rows:
            ask=(text("SELECT m.id AS id FROM agent_messages m WHERE m.conversation_id = :cid AND m.id IN :ids AND "+_TOOL_REQUEST_SQL)
                 .bindparams(bindparam("ids",expanding=True)))
            running={r.id for r in (await s.execute(ask,{"cid":cid,"ids":[r.last_id for r in rows]})).all()}
        found.extend(r for r in rows if r.last_id not in running)
        if want is None or len(rows)<want or len(found)>=want: break
        offset+=want
    chosen=found if keep is None else found[:keep]
    rest=[] if keep is None else found[keep:]
    next_before=None
    if rest and chosen:
        oldest=chosen[-1]
        # As in _select_message_page: the first row of the oldest turn on the page when everything left ends before it, else its last row.
        next_before=oldest.first_seq if oldest.first_seq>rest[0].last_seq else oldest.last_seq
    return [(r.turn_id,r.first_seq,r.last_seq) for r in reversed(chosen)],bool(rest),next_before


async def _load_turn_rows(s, cid, turn_ids):
    """The whole rows of the chosen turns (and only those), grouped by turn, in the order each turn was stored."""
    by_turn={turn_id:[] for turn_id in turn_ids}
    for start in range(0,len(turn_ids),500):
        part=turn_ids[start:start+500]
        rows=(await s.scalars(select(AgentMessage).where(AgentMessage.conversation_id==cid,AgentMessage.turn_id.in_(part))
                              .order_by(AgentMessage.sequence.asc(),AgentMessage.created_at.asc(),AgentMessage.id.asc()))).all()
        for m in rows: by_turn[m.turn_id].append(m)
    return by_turn


async def _postgres_message_page(s, cid, before_sequence, limit_turns):
    """The page by narrow turn metadata first, then the full rows of the chosen turns: an idle page of a long conversation reads a few
    turns instead of every stored row.  Returns (selected groups, has_more, next_before, compactions)."""
    keep=None if limit_turns is None else max(1,min(100,int(limit_turns)))
    await s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    turns,has_more,next_before=await _select_turns_sql(s,cid,before_sequence,keep)
    by_turn=await _load_turn_rows(s,cid,[turn_id for turn_id,_,_ in turns])
    selected=[by_turn[turn_id] for turn_id,_,_ in turns if by_turn[turn_id]]
    versions=(await s.scalars(select(AgentConversationSummary).where(AgentConversationSummary.conversation_id==cid)
                              .order_by(AgentConversationSummary.seq.asc()))).all()
    compactions=[]
    if any(layers.parse_rolling(version.content) is not None for version in versions):
        # A notice sits after the last answer that existed when the summary was made: read the answers' ids and times, not their text
        # (the first character stands for "has text").
        marks=(await s.execute(select(AgentMessage.turn_id,AgentMessage.role,AgentMessage.status,AgentMessage.created_at,
                                      func.left(AgentMessage.content,1).label("content"))
                               .where(AgentMessage.conversation_id==cid,AgentMessage.role=="assistant",AgentMessage.status=="complete",AgentMessage.content!="")
                               .order_by(AgentMessage.sequence.asc(),AgentMessage.created_at.asc(),AgentMessage.id.asc()))).all()
        compactions=compaction_notices(marks,versions)
    return selected,has_more,next_before,compactions


_VERSION_SQL=("SELECT "
    "(SELECT md5(coalesce(string_agg(agent_messages.id::text||'|'||agent_messages.sequence::text||'|'||agent_messages.turn_id::text||'|'||agent_messages.xmin::text, ',' "
    "ORDER BY agent_messages.sequence, agent_messages.id), '')) FROM agent_messages WHERE agent_messages.conversation_id = c.id) AS messages, "
    "(SELECT md5(coalesce(string_agg(s.seq::text||'|'||s.xmin::text, ',' ORDER BY s.seq), '')) "
    "FROM agent_conversation_summaries s WHERE s.conversation_id = c.id) AS summaries "
    "FROM agent_conversations c WHERE c.id = :cid AND c.owner_hash = :owner")


async def message_version(conversation_id: str, credential: str) -> str | None:
    """An opaque string that changes whenever the stored rows a history page shows change; None when the conversation is not this
    credential's.  It is a digest of each message's id, sequence, turn and the transaction that last wrote the row (``xmin``), so a new
    row, a deleted row, a row moved to another turn and a row rewritten in place (the figure check stored after an answer) all change it,
    and so does a new summary.  Nothing is cached: one statement reads only those narrow columns, never a message body.  Callers read the
    page after taking the version: a write in between makes the next version differ, so a change is seen late at worst, never skipped."""
    try: cid=uuid.UUID(conversation_id)
    except (ValueError,TypeError,AttributeError): return None
    async with Session() as s:
        row=(await s.execute(text(_VERSION_SQL),{"cid":cid,"owner":owner_hash(credential)})).first()
    if row is None: return None
    return hashlib.sha256(f"messages-v1|{row.messages}|{row.summaries}".encode()).hexdigest()


async def owned_message_page(conversation_id: str, credential: str, *, before_sequence=None, limit_turns=20):
    """One page of complete turns for the browser, independent of the model context budget."""
    if not await verify_conversation(conversation_id,credential): return None
    async with Session() as s:
        postgres=_is_postgres(s)
        if postgres:
            selected,has_more,next_before,compactions=await _postgres_message_page(s,uuid.UUID(conversation_id),before_sequence,limit_turns)
    if not postgres:
        # Not PostgreSQL (a stand-in session): the earlier whole-conversation read, same choice made in Python.
        async with Session() as s:
            rows=(await s.scalars(select(AgentMessage)
                  .where(AgentMessage.conversation_id==uuid.UUID(conversation_id))
                  .order_by(AgentMessage.sequence.asc()))).all()
        async with Session() as s:
            versions=(await s.scalars(select(AgentConversationSummary)
                      .where(AgentConversationSummary.conversation_id==uuid.UUID(conversation_id))
                      .order_by(AgentConversationSummary.seq.asc()))).all()
        selected,has_more,next_before=_select_message_page(_eligible_turn_groups(rows),before_sequence,limit_turns)
        compactions=compaction_notices(rows,versions)
    # The files sent with each turn's message (11-29): shown on his message as it was sent.
    try:
        from . import attachments
        import asyncio as _asyncio
        files=await _asyncio.to_thread(attachments.of_turns,owner_hash(credential),{str(m.turn_id) for group in selected for m in group})
    except Exception:
        files={}
    # His files on his message; the files it made (step 2) on the turn's final answer.
    sent={t:[f for f in items if f.get("origin")=="upload"] for t,items in files.items()}
    made={t:[f for f in items if f.get("origin")=="output"] for t,items in files.items()}
    final={str(group[-1].id) for group in selected if group and group[-1].role=="assistant" and getattr(group[-1],"id",None)}
    def extra(m):
        key=str(m.turn_id)
        if m.role=="user" and sent.get(key):return {"attachments":sent[key]}
        if m.role=="assistant" and str(getattr(m,"id",""))in final and made.get(key):return {"files":made[key]}
        return {}
    return {"messages":[{**({"id":str(m.id)} if getattr(m,"id",None) else {}),"role":m.role,"content":m.content,"tool_calls":m.tool_calls,"tool_call_id":m.tool_call_id,
                         "status":m.status,"turn_id":str(m.turn_id),**extra(m)}
                for group in selected for m in group],
            "has_more":has_more,"next_before":next_before,
            "compactions":compactions}


def compaction_notices(rows,versions):
    """The 「已压缩 N 轮」 lines of a conversation: one per rolling summary version, placed after the newest
    turn that existed when it was made, with the summary text to open.  Legacy free-text segments make none."""
    notices=[]
    for version in versions:
        rolling=layers.parse_rolling(version.content)
        if rolling is None: continue
        # After the last answer that existed then (an unfinished turn gets its notice once it has answered).
        before=[m for m in rows if m.role=="assistant" and m.content and m.status=="complete"
                and m.created_at and version.created_at and m.created_at<=version.created_at]
        notices.append({"id":version.seq,"after_turn_id":str(before[-1].turn_id) if before else None,
                        "turns":int(rolling.get("turns_compacted",0)),"total":int(rolling.get("total_compacted",0)),
                        "focus":rolling.get("focus"),"summary":layers.render_rolling(rolling),
                        "created_at":version.created_at.isoformat() if version.created_at else None})
    return notices


async def owned_messages(conversation_id: str,credential: str):
    """All complete turns for legacy callers; the browser uses owned_message_page."""
    page=await owned_message_page(conversation_id,credential,limit_turns=None)
    return None if page is None else page["messages"]

def ensure_conversation_archive_column() -> None:
    """Add the archive column to an existing table.  A fresh database gets it from the model.

    This module's own engine is the async one; startup DDL must use the synchronous engine.
    """
    from sqlalchemy import text
    from .database import engine as sync_engine
    with sync_engine.begin() as connection:
        connection.execute(text("ALTER TABLE agent_conversations ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ"))
        # The bot whose line a conversation is (agent_bots); NULL until the default bot adopts it.
        connection.execute(text("ALTER TABLE agent_conversations ADD COLUMN IF NOT EXISTS bot_id UUID"))
        # Where a conversation came from when it was not the owner ("ruler"): left out of the memory review (11-28).
        connection.execute(text("ALTER TABLE agent_conversations ADD COLUMN IF NOT EXISTS origin VARCHAR(16)"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_agent_conversations_bot_id ON agent_conversations (bot_id)"))
        # The turns a summary covers, by id (3c: turns that ran together overlap in their rows).  Older segments keep NULL and read by range.
        connection.execute(text("ALTER TABLE IF EXISTS agent_conversation_summaries ADD COLUMN IF NOT EXISTS turn_ids JSON"))


async def set_conversation_archived(credential: str, conversation_id: str, archived: bool) -> bool:
    """Archive (hide) or restore one of this credential's conversations.  False when it is not theirs."""
    try:
        cid = uuid.UUID(conversation_id)
    except ValueError:
        return False
    async with Session() as s:
        owned = await s.scalar(select(AgentConversation.id).where(
            AgentConversation.id == cid, AgentConversation.owner_hash == owner_hash(credential)))
        if owned is None:
            return False
        row = await s.get(AgentConversation, cid)
        row.archived_at = func.now() if archived else None
        await s.commit()
        return True


async def finish_conversation(conversation_id: str, status: str):
    async with Session() as s:
        conv=await s.get(AgentConversation,uuid.UUID(conversation_id))
        if conv:
            conv.status=status
            await s.commit()

async def list_conversations(credential: str, limit: int = 20, offset: int = 0, include_archived: bool = False):
    """Return only conversations owned by this credential, with a bounded title lookup: the name the
    owner gave it, else the first question.  Archived conversations are hidden unless asked for."""
    async with Session() as s:
        first_question = (select(AgentMessage.content)
            .where(AgentMessage.conversation_id == AgentConversation.id, AgentMessage.role == "user")
            .order_by(AgentMessage.sequence.asc()).limit(1).scalar_subquery())
        rows = (await s.execute(
            select(AgentConversation.id, AgentConversation.created_at, AgentConversation.updated_at, first_question,
                   AgentConversationTitle.title)
            .outerjoin(AgentConversationTitle, AgentConversationTitle.conversation_id == AgentConversation.id)
            .where(AgentConversation.owner_hash == owner_hash(credential))
            .where(AgentConversation.archived_at.is_(None) if not include_archived else true())
            .order_by(AgentConversation.updated_at.desc(), AgentConversation.id.desc())
            .offset(offset).limit(limit)
        )).all()
        output = []
        for cid, created_at, updated_at, title, custom in rows:
            output.append({"id": str(cid), "created_at": created_at.isoformat(), "updated_at": updated_at.isoformat(),
                           "title": (custom or title or "新建对话")[:120], "custom_title": bool(custom)})
        return output


async def set_conversation_title(credential: str, conversation_id: str, title: str | None) -> bool:
    """Name (or, with None, un-name) one of this owner's conversations.  False when it is not theirs."""
    try:
        cid = uuid.UUID(conversation_id)
    except ValueError:
        return False
    async with Session() as s:
        owned = await s.scalar(select(AgentConversation.id).where(
            AgentConversation.id == cid, AgentConversation.owner_hash == owner_hash(credential)))
        if owned is None:
            return False
        row = await s.get(AgentConversationTitle, cid)
        if not title:
            if row is not None:
                await s.delete(row)
        elif row is None:
            s.add(AgentConversationTitle(conversation_id=cid, title=title))
        else:
            row.title = title
        await s.commit()
    await _recall(recall.index_title, conversation_id)
    return True


MAX_RESEARCH_QUEUE = 30  # the same bound as the front end's list


def clean_queue(symbols) -> list[str]:
    """Tickers in the form the workspace uses, each once, at most MAX_RESEARCH_QUEUE; anything else is dropped."""
    from .symbols import normalize_market_symbol
    seen: list[str] = []
    for value in symbols if isinstance(symbols, (list, tuple)) else []:
        try:
            symbol = normalize_market_symbol(value)
        except ValueError:
            continue
        if symbol not in seen:
            seen.append(symbol)
    return seen[:MAX_RESEARCH_QUEUE]


async def get_research_queue(credential: str) -> list[str] | None:
    """The owner's saved queue; None when none was ever saved (an empty list is a queue the owner emptied)."""
    async with Session() as s:
        row = await s.get(AgentResearchQueue, owner_hash(credential))
        return None if row is None else clean_queue(row.symbols)


async def put_research_queue(credential: str, symbols) -> list[str]:
    queue = clean_queue(symbols)
    async with Session() as s:
        row = await s.get(AgentResearchQueue, owner_hash(credential))
        if row is None:
            s.add(AgentResearchQueue(owner_hash=owner_hash(credential), symbols=queue))
        else:
            row.symbols = queue
        await s.commit()
    return queue

