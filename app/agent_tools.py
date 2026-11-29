from __future__ import annotations
import asyncio
import copy
import json
import os
import re
import time
import hashlib
from datetime import UTC, date, datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator
from langchain_core.tools import tool
from sqlalchemy import text
from .config import DATABASE_URL
from .symbols import normalize_market_symbol
from .knowledge.runtime import current_research_context
from .knowledge.retrieval import KnowledgeUnavailable, retrieve_faq, retrieve_materials, retrieve_analysis
from .agent_workflow.fp_flags import flag
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

def _rag_enabled() -> bool:
    return os.getenv("RAG_ENABLED", "false").strip().lower() in {"1", "true", "yes"}

async def _legacy_materials(symbol: str, keyword: str, limit: int) -> dict:
    from .knowledge.runtime import current_research_context
    context = current_research_context()
    owner = context.owner_hash if context else None
    # The stream sets this only after checking the configured owner credential.
    allow_unmapped = bool(context and getattr(context, "legacy_unmapped_owner", False))
    now = datetime.now(UTC)
    cutoff = context.cutoff if context and context.cutoff else now
    if not isinstance(cutoff, datetime) or cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValueError("legacy materials cutoff must be timezone-aware")
    cutoff = cutoff.astimezone(UTC)
    params = {"symbol": symbol, "pattern": f"%{_like(keyword)}%", "limit": limit,
              "owner": owner, "allow_unmapped": allow_unmapped, "cutoff": cutoff, "now": now}
    owner_table = await _query("SELECT to_regclass('public.knowledge_upload_owners') IS NOT NULL AS present", {})
    has_owner_table = bool(owner_table and owner_table[0]["present"])
    owner_join = "LEFT JOIN knowledge_upload_owners o ON o.upload_id=u.id" if has_owner_table else ""
    owner_filter = (
      "((o.owner_hash IS NOT NULL AND o.owner_hash=:owner) OR (o.owner_hash IS NULL AND :allow_unmapped))"
      if has_owner_table else "(:allow_unmapped AND CAST(:owner AS text) IS NOT NULL)"
    )
    uploaded = await _query(f"""SELECT u.id, u.title, u.source_url, u.published_at, u.observed_at,
      left(u.content_text,1200) AS excerpt, length(u.content_text) AS body_length, false AS source_truncated,
      'uploaded_media' AS material_type
      FROM uploaded_evidence u {owner_join}
      WHERE u.symbol=:symbol AND (u.title ILIKE :pattern ESCAPE E'\\\\' OR u.content_text ILIKE :pattern ESCAPE E'\\\\')
      AND u.observed_at<=:cutoff AND (u.published_at IS NULL OR u.published_at<=:cutoff)
      AND {owner_filter}
      ORDER BY u.published_at DESC NULLS LAST LIMIT :limit""", params)
    if not uploaded:
        terms = [t.strip() for t in re.split(r'[\s:：,，、]+', keyword) if len(t.strip()) >= 2 and t.strip().upper() != symbol]
        if terms:
            term_clauses = " OR ".join(f"(u.title ILIKE :t{i} ESCAPE E'\\\\' OR u.content_text ILIKE :t{i} ESCAPE E'\\\\')" for i in range(min(5, len(terms))))
            term_params = {**params, **{f"t{i}": f"%{_like(t)}%" for i, t in enumerate(terms[:5])}}
            uploaded = await _query(f"""SELECT u.id, u.title, u.source_url, u.published_at, u.observed_at,
              left(u.content_text,1200) AS excerpt, length(u.content_text) AS body_length, false AS source_truncated,
              'uploaded_media' AS material_type
              FROM uploaded_evidence u {owner_join}
              WHERE u.symbol=:symbol AND ({term_clauses})
              AND u.observed_at<=:cutoff AND (u.published_at IS NULL OR u.published_at<=:cutoff)
              AND {owner_filter}
              ORDER BY u.published_at DESC NULLS LAST LIMIT :limit""", term_params)
    filings = await _query("""SELECT id, primary_document AS title, source_url, filed_at AS published_at,
      observed_at, content_observed_at, content_text, content_text_sha256, content_length,
      content_excerpt AS excerpt, length(content_excerpt) AS body_length,
      content_truncated AS source_truncated, content_excerpt_sha256, 'official_filing' AS material_type
      FROM sec_filing_inventory WHERE symbol=:symbol AND content_status='fetched'
      AND content_excerpt IS NOT NULL AND content_observed_at IS NOT NULL AND content_observed_at<=:cutoff
      AND content_observed_at<=:now AND observed_at<=:cutoff AND observed_at<=:now
      AND (filed_at IS NULL OR filed_at<=CAST(:cutoff AS date))
      AND (primary_document ILIKE :pattern ESCAPE E'\\\\' OR COALESCE(content_excerpt,'') ILIKE :pattern ESCAPE E'\\\\')
      ORDER BY filed_at DESC LIMIT :limit""", params)
    if not filings:
        terms = [t.strip() for t in re.split(r'[\s:：,，、]+', keyword) if len(t.strip()) >= 2 and t.strip().upper() != symbol]
        if terms:
            f_clauses = " OR ".join(f"(primary_document ILIKE :t{i} ESCAPE E'\\\\' OR COALESCE(content_excerpt,'') ILIKE :t{i} ESCAPE E'\\\\')" for i in range(min(5, len(terms))))
            f_params = {**params, **{f"t{i}": f"%{_like(t)}%" for i, t in enumerate(terms[:5])}}
            filings = await _query(f"""SELECT id, primary_document AS title, source_url, filed_at AS published_at,
              observed_at, content_observed_at, content_text, content_text_sha256, content_length,
              content_excerpt AS excerpt, length(content_excerpt) AS body_length,
              content_truncated AS source_truncated, content_excerpt_sha256, 'official_filing' AS material_type
              FROM sec_filing_inventory WHERE symbol=:symbol AND content_status='fetched'
              AND content_excerpt IS NOT NULL AND content_observed_at IS NOT NULL AND content_observed_at<=:cutoff
              AND content_observed_at<=:now AND observed_at<=:cutoff AND observed_at<=:now
              AND (filed_at IS NULL OR filed_at<=CAST(:cutoff AS date))
              AND ({f_clauses})
              ORDER BY filed_at DESC LIMIT :limit""", f_params)
    import hashlib
    verified = []
    for row in filings:
        full = row.pop("content_text", None) or ""
        preview = row.get("excerpt") or ""
        body = full or preview
        digest = (row.pop("content_text_sha256", None) if full else None) or row.get("content_excerpt_sha256")
        if not body or not digest or hashlib.sha256(body.encode()).hexdigest() != digest:
            continue
        row["body_length"] = int(row.pop("content_length", 0) or len(body))
        # ``source_truncated`` only means something when the saved body really
        # is the frozen 80k preview; a full filing is complete by definition.
        row["source_truncated"] = bool(row.get("source_truncated")) if not full else False
        row["excerpt"] = body
        verified.append(row)
    filings = verified
    rows = sorted(uploaded + filings, key=lambda row: str(row.get("published_at") or ""), reverse=True)[:limit]
    for row in rows:
        if row.get("material_type") == "official_filing" and row.get("content_observed_at"):
            row["observed_at"] = max(row["observed_at"], row["content_observed_at"])
        row.pop("content_observed_at", None)
        row.pop("content_excerpt_sha256", None)
        source_truncated=row.pop("source_truncated",False);body_length=row.pop("body_length",0)
        row["excerpt_coverage"]="partial_excerpt" if source_truncated or body_length>3000 else "complete_saved_body"
        row["saved_text"]="frozen_80k_preview" if source_truncated else "full_document"
        whole = row["excerpt"]
        row["excerpt"] = whole[:3000]
        # The shown excerpt is a cut; the whole saved text rides beside it (never shown) so the number
        # checker reads all of it.  A body that is itself a frozen preview, or that the query only
        # fetched the first 1200 characters of, is partial: a figure missing from it is "insufficient".
        if len(whole) > 3000:
            row["_evidence_text"] = whole
        if source_truncated or (row.get("material_type") == "uploaded_media" and body_length > len(whole)):
            row["evidence_incomplete"] = True
    return {"ok": True, "data": [{k:_json(v) for k,v in row.items()} for row in rows],
            "source": "uploaded_evidence + sec_filing_inventory (saved records)",
            "as_of": _json(max((r["observed_at"] for r in rows if r.get("observed_at")), default=None)),
            "_retrieval_mode": "legacy"}

async def _legacy_faq(keyword: str) -> dict:
    pattern=f"%{_like(keyword)}%"
    rows=await _query("SELECT question, answer, category FROM agent_faq WHERE question ILIKE :pattern ESCAPE E'\\\\' OR category ILIKE :pattern ESCAPE E'\\\\' ORDER BY id LIMIT 5", {"pattern":pattern})
    return {"ok":True,"data":rows,"source":"agent_faq (saved FAQ)","as_of":None,"_retrieval_mode":"legacy"}

ASYNC_URL = DATABASE_URL
_async_engine = create_async_engine(ASYNC_URL, pool_pre_ping=True, connect_args={"connect_timeout": 3})
_async_session = async_sessionmaker(_async_engine, expire_on_commit=False)

def normalize_agent_symbol(value: str) -> str:
    return normalize_market_symbol(value)

def _like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

def _json(value):
    if isinstance(value, (date, datetime)): return value.isoformat()
    if isinstance(value, (dict, list, int, float, bool)): return value
    return str(value) if value is not None else None

class SymbolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(min_length=1, max_length=12)
    @field_validator("symbol")
    @classmethod
    def valid(cls, value): return normalize_agent_symbol(value)
class PriceArgs(SymbolArgs):
    limit: int = Field(default=5, ge=1, le=366)
    days: int | None = Field(default=None,ge=1,le=3660)
    start: str | None = Field(default=None,pattern=r"^\d{4}-\d{2}-\d{2}$")
    end: str | None = Field(default=None,pattern=r"^\d{4}-\d{2}-\d{2}$")
class MaterialArgs(SymbolArgs):
    keyword: str = Field(min_length=1, max_length=80)
    source_id: str | None = Field(default=None, max_length=36)
    limit: int = Field(default=5, ge=1, le=10)
class FilingArgs(SymbolArgs):
    form: Literal["10-K", "10-Q", "8-K"] | None = None
    accession_number: str | None = Field(default=None, pattern=r"^\d{10}-\d{2}-\d{6}$")
    source_id: str | None = Field(default=None, max_length=36)
    filed_year: int | None = Field(default=None, ge=1990, le=2100)
    financial_only: bool = False
    latest: bool = False
    limit: int = Field(default=5, ge=1, le=10)
    # 11-29: read on through one filing's saved text, or jump to a chapter (the default excerpt is 12 KB the code picks).
    offset: int | None = Field(default=None, ge=0, le=20_000_000, description="Read ONE filing's saved text from this character on, a page (about 24,000 characters) at a time: 0 is the beginning; the result's next_offset is where to read on. Pick the filing with source_id, accession_number or latest.")
    section: str | None = Field(default=None, min_length=1, max_length=80, description='Read ONE filing from this chapter on: an item number ("Item 1", "Item 1A", "Item 7") or words of its heading ("Risk Factors"). The result lists the chapters it found (sections) with their offsets.')
class FAQArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keyword: str = Field(min_length=1, max_length=80)

async def _query(sql, params):
    async with _async_session() as session:
        async with session.begin():
            await session.execute(text("SET LOCAL statement_timeout = '4000ms'"))
            result = await session.execute(text(sql), params)
            return [dict(row) for row in result.mappings().all()]

async def _index_state(source_id: str) -> str:
    present=await _query("SELECT to_regclass('public.knowledge_documents') IS NOT NULL AS present",{})
    if not present or not present[0]["present"]: return "not_imported"
    rows=await _query("""SELECT d.status, count(c.id) FILTER (WHERE c.status='ready') AS ready_chunks
      FROM knowledge_documents d LEFT JOIN knowledge_chunks c ON c.document_id=d.id
      WHERE d.source_id=:id GROUP BY d.id,d.status ORDER BY d.created_at DESC LIMIT 1""",{"id":source_id})
    if not rows:return "not_imported"
    return "ready" if rows[0]["ready_chunks"] else "index_pending"

async def _expanded_retrieval(function, symbol: str, keyword: str, limit: int, source_id: str | None):
    """Search with the user's own wording first; widen only if that found nothing to rank.

    Query 扩写 costs a model call, so it buys something only where a miss is otherwise silent: the
    index may hold a passage under wording the question did not use.  A hit costs what it always
    did, and the variants are thrown away after this search (so the index still holds one copy)."""
    from .knowledge.query_understanding import query_variants
    rows=[];seen=set();first=None
    async def attempt(query):
        nonlocal first
        found = await function(symbol, query, limit, source_id=source_id) if source_id else await function(symbol, query, limit)
        if first is None:first=found
        for row in found.get("data") or []:
            key=(row.get("id"),row.get("analysis_version"),row.get("material_type")) if isinstance(row,dict) else None
            if key not in seen:
                seen.add(key);rows.append(row)
            if len(rows)>=limit:break
    # A Chinese question against English filings can return rows that do not contain the asked
    # metric: 'cloud revenue' finds a balance sheet, the turn answers 'no verifiable data' and the
    # number sits one paragraph away. Those variants are model-written translations of the same
    # question, so a hit is now a miss with an escape hatch instead of a dead end.
    chinese=any('\u4e00'<=ch<='\u9fff' for ch in keyword)
    # Written while the first search runs: the extra recall must not cost its latency.
    speculative=asyncio.ensure_future(query_variants(keyword)) if (not source_id and chinese) else None
    await attempt(keyword)
    if not source_id and (not rows or chinese):
        variants=await speculative if speculative is not None else await query_variants(keyword)
        for query in variants[1:]:
            await attempt(query)
            if len(rows)>=limit:break
    elif speculative is not None:
        speculative.cancel()
    if first is None:first={'ok':True,'data':[],'source':'knowledge','as_of':None}
    return {**first,"data":rows[:limit],"as_of":max((str(row.get("observed_at")) for row in rows if isinstance(row,dict) and row.get("observed_at")),default=first.get("as_of"))}

_PRICE_SET_CACHE: dict[str, dict] = {}
PRICE_SET_FIELDS: tuple[str, ...] = ("open", "high", "low", "close", "volume")


def _iso_date_str(val: object) -> str:
    if isinstance(val, datetime):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    return str(val or "")[:10]


def _iso_datetime_str(val: object) -> str:
    if isinstance(val, datetime):
        dt = val if val.tzinfo else val.replace(tzinfo=UTC)
        return dt.astimezone(UTC).isoformat()
    text_val = str(val or "").strip()
    if not text_val:
        return ""
    try:
        dt = datetime.fromisoformat(text_val.replace("Z", "+00:00"))
        dt = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC).isoformat()
    except ValueError:
        return text_val


def _canonical_price_tuple(row: dict) -> list:
    return [
        str(row.get("id") or ""),
        _iso_date_str(row.get("trading_date")),
        float(row["open"]) if row.get("open") is not None else None,
        float(row["high"]) if row.get("high") is not None else None,
        float(row["low"]) if row.get("low") is not None else None,
        float(row["close"]) if row.get("close") is not None else None,
        int(row["volume"]) if row.get("volume") is not None else None,
        _iso_datetime_str(row.get("fetched_at")),
    ]


def compute_price_set_digest(rows: list[dict]) -> str:
    """Deterministic SHA-256 digest over ascending `[id, trading_date, open, high, low, close, volume, fetched_at]`."""
    asc = sorted(rows, key=lambda r: (_iso_date_str(r.get("trading_date")), str(r.get("id") or "")))
    payload = [_canonical_price_tuple(r) for r in asc]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def build_price_set_row(rows: list[dict], symbol: str | None = None) -> tuple[dict, dict]:
    """Build `(receipt_row, server_meta)` for a >10 row price series."""
    asc = sorted(rows, key=lambda r: (_iso_date_str(r.get("trading_date")), str(r.get("id") or "")))
    digest = compute_price_set_digest(asc)
    set_id = f"ps_{digest[:16]}"
    first_row = asc[0]
    last_row = asc[-1]
    sym = str(first_row.get("symbol") or symbol or "").upper()
    receipt = {
        "source_type": "saved_price_set",
        "set_id": set_id,
        "symbol": sym,
        "n": len(asc),
        "start_date": _iso_date_str(first_row.get("trading_date")),
        "end_date": _iso_date_str(last_row.get("trading_date")),
        "first_close": float(first_row["close"]),
        "last_close": float(last_row["close"]),
        "fields_available": list(PRICE_SET_FIELDS),
    }
    meta = {
        "set_id": set_id,
        "symbol": sym,
        "row_ids": [str(r["id"]) for r in asc],
        "n": len(asc),
        "start_date": receipt["start_date"],
        "end_date": receipt["end_date"],
        "first_close": receipt["first_close"],
        "last_close": receipt["last_close"],
        "fields_available": list(PRICE_SET_FIELDS),
        "parent_digest": digest,
        "source": str(last_row.get("source") or "market_prices"),
        "fetched_at": _iso_datetime_str(last_row.get("fetched_at")),
    }
    if len(_PRICE_SET_CACHE) >= 512:
        _PRICE_SET_CACHE.pop(next(iter(_PRICE_SET_CACHE)), None)
    _PRICE_SET_CACHE[set_id] = meta
    return receipt, meta


def get_cached_price_set(set_id: str) -> dict | None:
    return _PRICE_SET_CACHE.get(set_id)


def load_vectors(
    row_ids: list[str],
    field: str,
    *,
    expected_digest: str | None = None,
) -> tuple[list[float], list[str], str]:
    """Reload `row_ids` from `market_prices`, verify row completeness and `parent_digest`, and return `(values, trading_dates, digest)`."""
    import uuid
    from sqlalchemy import select
    from .agent_workflow.formula_sandbox import FormulaError
    from .database import SessionLocal
    from .models import MarketPrice

    if field not in PRICE_SET_FIELDS:
        raise FormulaError("formula_input_unbound", hint=f"Unsupported price field `{field}`.")
    if not isinstance(row_ids, list) or not (1 <= len(row_ids) <= 2000):
        raise FormulaError("formula_parent_missing", hint="Parent row_ids list is missing or out of bounds.")

    uuids: list[uuid.UUID] = []
    for rid in row_ids:
        try:
            uuids.append(uuid.UUID(str(rid)))
        except (ValueError, TypeError) as exc:
            raise FormulaError("formula_parent_missing", hint=f"Invalid market_prices UUID: {rid}") from exc

    if len(set(uuids)) != len(uuids):
        raise FormulaError("formula_parent_missing", hint="Duplicate UUIDs in parent row_ids.")

    with SessionLocal() as session:
        stmt = (
            select(MarketPrice)
            .where(MarketPrice.id.in_(uuids))
            .order_by(MarketPrice.trading_date.asc(), MarketPrice.id.asc())
        )
        db_rows = list(session.scalars(stmt))

    if len(db_rows) != len(uuids) or {r.id for r in db_rows} != set(uuids):
        raise FormulaError("formula_parent_missing", hint="One or more parent price rows are missing from market_prices.")

    row_dicts = [
        {
            "id": str(r.id),
            "symbol": r.symbol,
            "trading_date": r.trading_date.isoformat(),
            "open": float(r.open),
            "high": float(r.high),
            "low": float(r.low),
            "close": float(r.close),
            "volume": int(r.volume),
            "source": r.source,
            "fetched_at": _iso_datetime_str(r.fetched_at),
        }
        for r in db_rows
    ]
    digest = compute_price_set_digest(row_dicts)
    if expected_digest is not None and digest != expected_digest:
        raise FormulaError("formula_parent_changed", hint="Parent market_prices rows changed since the set was read.")

    values = [float(r[field]) for r in row_dicts]
    dates = [r["trading_date"] for r in row_dicts]
    return values, dates, digest


@tool(args_schema=PriceArgs)
async def query_stock_prices(symbol: str, limit: int = 5, days: int | None = None, start: str | None = None, end: str | None = None) -> dict:
    """Read saved daily stock prices; this is not a live quote."""
    from datetime import date,timedelta
    try:
        lower=date.fromisoformat(start) if start else (datetime.now(UTC).date()-timedelta(days=days) if days else None)
        upper=date.fromisoformat(end) if end else datetime.now(UTC).date()
        if (days and start) or (lower and lower>upper):raise ValueError
    except ValueError:return {"ok":False,"data":[],"error_code":"invalid_date_range"}
    filters=" AND trading_date<=CAST(:upper AS date)"+(" AND trading_date>=CAST(:lower AS date)" if lower else "")
    rows = await _query("SELECT id, symbol, trading_date, open, high, low, close, volume, source, fetched_at FROM market_prices WHERE symbol=:symbol"+filters+" ORDER BY trading_date DESC LIMIT :limit", {"symbol":symbol,"limit":limit,"lower":str(lower) if lower else None,"upper":str(upper)})
    serialized = [{k:_json(v) for k,v in r.items()} for r in rows]
    if len(serialized) > 10:
        receipt, _ = build_price_set_row(serialized, symbol=symbol)
        return {"ok":True,"data":[receipt],"source":"market_prices","as_of":_json(rows[0]["fetched_at"]) if rows else None}
    return {"ok":True,"data":serialized,"source":"market_prices","as_of":_json(rows[0]["fetched_at"]) if rows else None}

def forecast_target(contract):
    """What a forecast's probabilities are about: the close on one date against an anchor close."""
    if not isinstance(contract,dict) or not isinstance(contract.get('anchor_close'),(int,float)):return None
    anchor=float(contract['anchor_close']);threshold=float(contract.get('threshold') or 0)
    above,below,pct=round(anchor*(1+threshold),2),round(anchor*(1-threshold),2),round(threshold*100,2)
    end,start=contract.get('target_end_date'),contract.get('anchor_date')
    return {'anchor_date':start,'anchor_close':round(anchor,2),'threshold_pct':pct,'target_end_date':end,
            'horizon_sessions':contract.get('horizon_sessions'),'bullish_above':above,'bearish_below':below,
            'meaning':(f'预测 {end} 的收盘价相对 {start} 收盘价 {round(anchor,2)} 的涨跌：bullish（看多）= 收盘高于 {above}（涨超 {pct:g}%），'
                       f'bearish（看空）= 低于 {below}（跌超 {pct:g}%），neutral（中性）= 在两者之间。')}

def forecast_reasons(brief):
    """A version's reasons as plain statements, for and against, so a revision and the version it revised
    compare from one read.  Bounded so both versions fit the 8,000-byte tool result the model is shown."""
    if not isinstance(brief,dict):return None
    return {key:[str(item['statement'])[:100] for item in brief.get(key) or [] if isinstance(item,dict) and item.get('statement')][:4]
            for key in ('supporting','counter')}

def forecast_snapshot(row):
    """The exact saved forecast projection shared by read tools and citation restore."""
    probabilities=next((row.get(k) for k in ('decision_probabilities','joint_probabilities','baseline_probabilities') if row.get(k) not in (None,'null')),None)
    # The manifest and report are read only to derive `decider`; they never enter the projection (tool results are bounded).
    data={k:_json(v) for k,v in row.items() if k not in ('research_brief','decision_probabilities','joint_probabilities','baseline_probabilities','target_contract','parent_version_id','model_manifest','research_report')}
    data['probabilities']=probabilities
    from .forecast_decider import decider_from_manifest
    data['decider']=decider_from_manifest(row.get('model_manifest'),row.get('research_report'))
    data['target']=forecast_target(row.get('target_contract'))
    data['reasons']=forecast_reasons(row.get('research_brief'))
    return data

@tool(args_schema=SymbolArgs)
async def query_latest_forecast(symbol: str) -> dict:
    """Read the latest saved research forecast snapshot. A revision comes with the version it revised
    (role previous_version), each with its probabilities and reasons, so comparing the two needs no other read."""
    columns="id, root_id, version_no, decision_at, model_status, decision_probabilities, joint_probabilities, baseline_probabilities, research_brief, created_at, target_contract, parent_version_id, model_manifest, research_report"
    try:
        rows = await _query("SELECT "+columns+" FROM forecast_versions_v2 WHERE symbol=:symbol AND root_id IN (SELECT v.id FROM forecast_versions_v2 v JOIN forecast_jobs_v2 j ON j.id = v.job_id WHERE v.symbol=:symbol AND v.root_id=v.id AND v.model_manifest->>'hidden_control' IS DISTINCT FROM 'true' AND j.time_mode IS DISTINCT FROM 'historical_research' ORDER BY v.created_at DESC, v.id DESC LIMIT 1) ORDER BY version_no DESC, created_at DESC, id DESC LIMIT 1", {"symbol":symbol})
        if rows:
            row=rows[0]
            data=[forecast_snapshot(row)]
            if row.get("parent_version_id"):
                # A revision is read with the version it revised, so "what changed" has both sides.
                parent=await _query("SELECT "+columns+" FROM forecast_versions_v2 WHERE id=:id AND symbol=:symbol", {"id":row["parent_version_id"],"symbol":symbol})
                if parent:data.append({**forecast_snapshot(parent[0]),"role":"previous_version"})
            return {"ok":True,"data":data,"source":"forecast_versions_v2 workspace current root","as_of":_json(row["created_at"])}
        return {"ok":True,"data":[],"source":"forecast_versions_v2 workspace current root","as_of":None}
    except Exception:
        raise

@tool(args_schema=MaterialArgs)
async def query_materials(symbol: str, keyword: str, source_id: str | None = None, limit: int = 5) -> dict:
    """Find saved uploaded and official research material using a natural language question."""
    if source_id and not _rag_enabled():
        direct = await query_sec_filings.coroutine(symbol=symbol, source_id=source_id, limit=1)
        if direct.get("data"):
            return {**direct, "_retrieval_mode": "direct_original_index_pending"}
    if not _rag_enabled() and source_id is None:
        return await _legacy_materials(symbol, keyword, limit)
    try:
        found = await _expanded_retrieval(retrieve_materials, symbol, keyword, limit, source_id)
        if found.get("data") or not source_id: return found
    except KnowledgeUnavailable as exc:
        if not source_id:
            return {"ok":False,"data":None,"error_code":exc.code,"source":"knowledge_chunks","as_of":None}
    direct = await query_sec_filings.coroutine(symbol=symbol, source_id=source_id, limit=1)
    return {**direct, "_retrieval_mode": "direct_original_index_pending"} if direct.get("data") else {
        "ok": False, "data": None, "error_code": "no_source", "source": "knowledge_chunks", "as_of": None}


@tool(args_schema=MaterialArgs)
async def search_material_analysis(symbol: str, keyword: str, source_id: str | None = None, limit: int = 5) -> dict:
    """Search saved AI analysis as derived material; verify claims against original sources when asked."""
    if source_id and not _rag_enabled():
        direct = await query_material_analysis.coroutine(symbol=symbol, source_id=source_id)
        return {**direct, "_retrieval_mode": "direct_derived_index_pending"} if direct.get("data") else {
            "ok": False, "data": None, "error_code": "no_analysis", "source": "material_analysis_versions", "as_of": None}
    if not _rag_enabled():
        return {"ok":False,"data":None,"error_code":"knowledge_unavailable","source":"material_analysis_versions","as_of":None}
    try:
        found = await _expanded_retrieval(retrieve_analysis, symbol, keyword, limit, source_id)
        if found.get("data") or not source_id: return found
    except KnowledgeUnavailable as exc:
        if not source_id: return {"ok":False,"data":None,"error_code":exc.code,"source":"material_analysis_versions","as_of":None}
    direct = await query_material_analysis.coroutine(symbol=symbol, source_id=source_id)
    return {**direct, "_retrieval_mode": "direct_derived_index_pending"} if direct.get("data") else {
        "ok":False,"data":None,"error_code":"no_analysis","source":"material_analysis_versions","as_of":None}

@tool(args_schema=FilingArgs)
async def query_sec_filings(symbol: str, form: str | None = None, accession_number: str | None = None,
                            source_id: str | None = None, filed_year: int | None = None,
                            financial_only: bool = False, latest: bool = False, limit: int = 5,
                            offset: int | None = None, section: str | None = None) -> dict:
    """Read saved SEC filings (no request to SEC). Each row's excerpt is about 12,000 characters the system picks (the financial statements when it finds them) of saved_characters in all. To read the rest of ONE filing, pass offset (0 is the beginning; then the result's next_offset) or section ("Item 1", "Item 1A", "Risk Factors"): a page of about 24,000 characters comes back with the chapters found in the filing and their offsets."""
    page = (offset, section) if offset is not None or section else None
    if flag('FINBOT_SW1_READ_WIDEN', True):
        return await _sec_filings_widened(symbol, form, accession_number, source_id, filed_year, financial_only, latest, limit, page=page)
    return await _sec_filings_read(symbol, form, accession_number, source_id, filed_year, financial_only, latest, limit, page=page)

async def _sec_filings_read(symbol: str, form: str | None, accession_number: str | None, source_id: str | None,
                            filed_year: int | None, financial_only: bool, latest: bool, limit: int, *, page=None) -> dict:
    """The saved-inventory read itself; the widened path calls it once or twice.  ``page``: (offset, section) of a paged read of one filing."""
    if page is not None:limit=1
    from .knowledge.runtime import current_research_context
    context=current_research_context()
    cutoff=context.cutoff if context and context.cutoff else datetime.now(UTC)
    if latest:limit=1
    filters=""
    params={"symbol":symbol,"limit":min(50,max(20,limit*5)),"cutoff":cutoff}
    if form is not None: filters+=" AND form=:form";params["form"]=form
    if accession_number is not None: filters+=" AND accession_number=:accession";params["accession"]=accession_number
    if source_id is not None:
        try: source_id=str(__import__('uuid').UUID(source_id))
        except ValueError:return {"ok":False,"data":None,"error_code":"invalid_source_id","source":"sec_filing_inventory","as_of":None}
        filters+=" AND id=CAST(:source_id AS uuid)";params["source_id"]=source_id
    if filed_year is not None: filters+=" AND EXTRACT(YEAR FROM filed_at)=:year";params["year"]=filed_year
    if financial_only: filters+=" AND form IN ('10-K','10-Q')"
    rows=await _query("SELECT id, symbol, accession_number, form, filed_at, source_url, content_source_url, content_status, content_truncated, content_excerpt_sha256, content_excerpt, content_text, content_text_sha256, content_length, observed_at, content_kind, content_document_name, related_attachment_status FROM sec_filing_inventory WHERE symbol=:symbol AND content_status='fetched' AND observed_at<=:cutoff AND content_observed_at<=:cutoff AND filed_at<=CAST(:cutoff AS date)"+filters+" ORDER BY filed_at DESC, accession_number DESC LIMIT :limit",params)
    for row in rows:
        full=row.get("content_text") or ""
        excerpt,body_hash_valid=saved_filing_excerpt(row)
        body_length=int(row.get("content_length") or len(full or (row.get("content_excerpt") or "")))
        row["body_hash_valid"]=body_hash_valid
        row["excerpt"]=excerpt
        # Two different questions: how much of the saved body is shown here, and
        # whether the saved body is the whole filing or the frozen preview.
        row["excerpt_coverage"]="complete_saved_body" if len(excerpt)>=body_length else "partial_excerpt"
        if row.get("content_kind") == "exhibit_99_1":
            row["saved_text"] = "exhibit_99_1_only"
        elif row.get("form") == "8-K" and row.get("content_kind") == "primary_document":
            row["saved_text"] = "primary_document_only"
        else:
            row["saved_text"] = "full_document" if full else "frozen_80k_preview"
        row["saved_characters"]=body_length
        if page is not None:row["_body"]=full or row.get("content_excerpt") or ""
        for key in ("content_excerpt","content_excerpt_sha256","content_text","content_text_sha256","content_length"): row.pop(key,None)
    rows=[row for row in rows if row.get('body_hash_valid')]
    if limit == 1 and rows:
        from .agent_workflow.source_selection import choose_filing
        selected = choose_filing(rows, accession_number=accession_number, form=form,
                                 year=filed_year, financial_only=financial_only)
        rows = [selected] if selected else []
    rows = rows[:limit]
    if page is not None:
        for row in rows:row.update(filing_page(row.pop("_body",""),*page))
    for row in rows: row["index_status"] = await _index_state(str(row["id"]))
    return {"ok":True,"data":[{k:_json(v) for k,v in r.items()} for r in rows],"source":"sec_filing_inventory (saved inventory)","as_of":_json(rows[0]["observed_at"]) if rows else None,
            "error_code":"no_source" if not rows else None}

class FinancialsArgs(SymbolArgs):
    metrics: list[Literal["revenue","cost_of_revenue","gross_profit","operating_income","net_income","operating_cash_flow","total_assets","cash_and_equivalents","total_liabilities","stockholders_equity"]] | None = Field(default=None, max_length=10)
    fiscal_year: int | None = Field(default=None, ge=1990, le=2100)
    fiscal_period: Literal["FY","Q1","Q2","Q3","Q4"] | None = None
    form: Literal["10-K","10-Q"] | None = None
    # Read at import, like the schema it documents: with READ_WIDEN off, latest keeps the old single-filing meaning and says nothing.
    latest: bool = Field(default=False, description=("Newest periods first across all saved filings (no filing is dropped)." if flag('FINBOT_SW1_READ_WIDEN', True) else None))
    limit: int = Field(default=20, ge=1, le=40)

@tool(args_schema=FinancialsArgs)
async def query_financials(symbol: str, metrics: list[str] | None = None, fiscal_year: int | None = None,
                           fiscal_period: str | None = None, form: str | None = None, latest: bool = False,
                           limit: int = 20) -> dict:
    """Exact figures each saved 10-K/10-Q reported in XBRL: revenue, cost of revenue, gross profit, operating income, net income, operating cash flow, total assets, cash, total liabilities, stockholders equity. Each row states its fiscal year/quarter, period dates and unit. Prefer it over filing text for these numbers."""
    if flag('FINBOT_SW1_READ_WIDEN', True):
        return await _financials_widened(symbol, metrics, fiscal_year, fiscal_period, form, latest, limit)
    from .knowledge.runtime import current_research_context
    from .agent_workflow.financials import figure_rows
    context=current_research_context()
    cutoff=context.cutoff if context and context.cutoff else datetime.now(UTC)
    params={"symbol":symbol,"cutoff":cutoff}
    filters=" AND form=:form" if form else ""
    if form:params["form"]=form
    filings=await _query("SELECT id, symbol, form, accession_number, filed_at, source_url, content_source_url, content_financials FROM sec_filing_inventory WHERE symbol=:symbol AND form IN ('10-K','10-Q','20-F') AND content_status='fetched' AND content_financials IS NOT NULL AND observed_at<=:cutoff AND filed_at<=CAST(:cutoff AS date)"+filters+" ORDER BY filed_at DESC, accession_number DESC LIMIT 12",params)
    if latest:filings=filings[:1]
    rows=[];seen=set()
    # The newest filing restates older periods too; its figure for a period is the one kept.
    for filing in filings:
        for row in figure_rows(filing,metrics=metrics,fiscal_year=fiscal_year,fiscal_period=fiscal_period):
            key=(row["metric"],row["period_start"],row["period_end"])
            if key in seen:continue
            seen.add(key);rows.append(row)
    rows=rows[:limit]
    return {"ok":True,"data":[{k:_json(v) for k,v in r.items()} for r in rows],"source":"sec_filing_inventory.content_financials (saved XBRL)",
            "as_of":rows[0]["filed_at"] if rows else None,"error_code":"no_reported_figures" if not rows else None}

_FINANCIAL_FILINGS_SQL=("SELECT id, symbol, form, accession_number, filed_at, source_url, content_source_url, content_financials FROM sec_filing_inventory "
    "WHERE symbol=:symbol AND form IN ('10-K','10-Q','20-F') AND content_status='fetched' AND content_financials IS NOT NULL "
    "AND observed_at<=:cutoff AND filed_at<=CAST(:cutoff AS date)")
# FINBOT_RELEASE_FIGURES: the 8-K earnings press release's figures for a period no periodic report covers yet (app/release_figures.py).
_PRESS_RELEASE_SQL=("SELECT id, symbol, form, accession_number, filed_at, source_url, content_source_url, content_financials FROM sec_filing_inventory "
    "WHERE symbol=:symbol AND form='8-K' AND content_status='fetched' AND content_financials IS NOT NULL "
    "AND position('press_release_unaudited' in CAST(content_financials AS text))>0 "
    "AND observed_at<=:cutoff AND filed_at<=CAST(:cutoff AS date) ORDER BY filed_at DESC, accession_number DESC LIMIT 3")
_FINANCIAL_METRICS=("revenue","cost_of_revenue","gross_profit","operating_income","net_income","operating_cash_flow",
    "total_assets","cash_and_equivalents","total_liabilities","stockholders_equity")
WIDEN_ROW_LIMIT=12   # rows a widening may add on top of limit (SW1 §2.2)

async def _library_rows(symbol: str, cutoff) -> list[dict]:
    """The company's saved periodic filings, newest first: metadata only, whatever a request filtered."""
    rows=await _query("SELECT id, form, filed_at, content_status, content_financials IS NOT NULL AS has_xbrl FROM sec_filing_inventory "
        "WHERE symbol=:symbol AND form IN ('10-K','10-Q','20-F') AND observed_at<=:cutoff AND filed_at<=CAST(:cutoff AS date) "
        "ORDER BY filed_at DESC, accession_number DESC LIMIT 24",{"symbol":symbol,"cutoff":cutoff})
    return [{**row,"id":str(row["id"])} for row in rows]

async def _financials_widened(symbol,metrics,fiscal_year,fiscal_period,form,latest,limit) -> dict:
    """SW1 item 1: every saved filing's figures are read (newest first); a form filter that hides the answer is widened
    one rung; the receipt says what was read, what was held back and why. Extra rows never count against limit."""
    from .agent_workflow.financials import figure_rows
    from .agent_workflow.filing_coverage import (LIST_LIMIT,NEAREST_LIMIT,Q4_NOTE,current_period,day,document_period,
        filing_key,freshness,library_summary,next_period,order_latest,coverage_receipt)
    context=current_research_context()
    cutoff=context.cutoff if context and context.cutoff else datetime.now(UTC)
    base={"symbol":symbol,"cutoff":cutoff}
    async def read(form_filter=None,only_id=None,rows_cap=12):
        params=dict(base);extra=""
        if form_filter:extra+=" AND form=:form";params["form"]=form_filter
        if only_id:extra+=" AND id=CAST(:id AS uuid)";params["id"]=only_id
        return await _query(_FINANCIAL_FILINGS_SQL+extra+f" ORDER BY filed_at DESC, accession_number DESC LIMIT {int(rows_cap)}",params)
    filings=await read(form)
    library=await _library_rows(symbol,cutoff)
    press=await _query(_PRESS_RELEASE_SQL,base) if flag('FINBOT_RELEASE_FIGURES',True) else []
    by_key={}
    def remember(found):
        for filing in found:by_key.setdefault(filing_key(filing.get("form"),filing.get("filed_at")),filing)
    remember(filings)
    everything=None
    async def unfiltered():
        # Read at most once: the form-widening and the Q4 level share it, and it is the filings list when no form is asked.
        nonlocal everything
        if everything is None:
            everything=filings if not form else await read(None)
            remember(everything)
        return everything
    if press:
        # A release counts only while it is ahead of every periodic report.  Once a 10-Q/10-K reports its period (or a later
        # one), that report is the source for the whole period: no leftover metric of the release, and no note saying the
        # newest figures still come from an unaudited release.
        reported=max((str(r["period_end"])[:10] for f in await unfiltered() for r in figure_rows(f)),default="")
        press=[f for f in press if max((str(r["period_end"])[:10] for r in figure_rows(f)),default="")>reported]
    remember(press)
    def figures(source,*,wanted=metrics,year=fiscal_year,period=fiscal_period,spans=None):
        found=[]
        for filing in source:
            for row in figure_rows(filing,metrics=wanted,fiscal_year=year,fiscal_period=period):
                if spans is None or row["period_span"] in spans:found.append(row)
        return found
    seen=set()
    def fresh(rows):
        # The newest filing's figure for a period is the one kept: filings arrive newest first.
        kept=[]
        for row in rows:
            key=(row["metric"],row["period_start"],row["period_end"],row["period_span"])
            if key not in seen:seen.add(key);kept.append(row)
        return kept
    def covered(source):
        # What the periodic reports already state: a press-release figure for the same metric, period end and span gives way to it.
        return {(r["metric"],str(r["period_end"])[:10],r["period_span"]) for f in source for r in figure_rows(f)}
    def uncovered(rows,source):
        have=covered(source)
        return [r for r in rows if (r["metric"],str(r["period_end"])[:10],r["period_span"]) not in have]
    press_rows=uncovered(figures(press),filings) if press and not form else []
    main=fresh(press_rows+figures(filings))
    widened_form=False
    if form and not main:
        # W1: the form filter hid every figure asked for; read without it, and mark what came from there.
        main=fresh(figures(await unfiltered()))
        for row in main:row["widened"]="form"
        widened_form=bool(main)
    if latest:main=order_latest(main)
    shown=main[:limit];left_out=main[limit:]
    appended=[]
    q4=False
    if fiscal_period=="Q4" and fiscal_year is not None:
        # Q4 level: no three-month figure for this fourth quarter; the year's annual and nine-month figures stand in.
        wanted=list(metrics) if metrics else list(_FINANCIAL_METRICS)
        have={r["metric"] for r in main if r["fiscal_year"]==fiscal_year and r["fiscal_period"]=="Q4" and r["period_span"]=="quarter"}
        lacking=[m for m in wanted if m not in have]
        if lacking:
            q4=True
            components=fresh(figures(await unfiltered(),wanted=lacking,year=fiscal_year,period=None,spans={"annual","ytd9"}))
            for row in components:row["widened"]="q4_components"
            appended+=components
    if form and main and not widened_form:
        # W2: a newer filing of another periodic form, with XBRL, that the form filter hid.
        newest_read=max(day(r["filed_at"]) for r in main)
        newer=[item for item in library if item["form"]!=form and item["content_status"]=="fetched" and item["has_xbrl"]
               and day(item["filed_at"])>newest_read]
        if newer:
            target=newer[0]
            if everything is not None:source=[f for f in everything if str(f.get("id"))==target["id"]]
            else:source=await read(only_id=target["id"],rows_cap=1)
            remember(source)
            added=fresh(figures(source))
            for row in added:row["widened"]="newer_other_form"
            appended+=added
    final=shown+appended[:WIDEN_ROW_LIMIT]
    # A mark from the facts' own cross-check (company_facts, 11-29: a period whose net income is above its revenue): shown beside the figure.
    try:
        from .company_facts import cautions
        marks=await asyncio.to_thread(cautions,symbol) if final else {}
    except Exception:marks={}
    for row in final:
        mark=marks.get((row["metric"],str(row["period_end"])[:10],row["period_span"])) if not row.get("basis") else None      # a periodic report's figure, not a release's
        if mark:row["caution"]=mark
    rungs={}
    for row in final:
        if row.get("widened"):
            key=(row["widened"],)+filing_key(row["form"],row["filed_at"])
            rungs[key]=rungs.get(key,0)+1
    widened=[{"rung":rung,"form":f_form,"filed_at":f_filed,"rows":count} for (rung,f_form,f_filed),count in rungs.items()][:LIST_LIMIT]
    read_keys={filing_key(r["form"],r["filed_at"]) for r in final}
    shown_keys={filing_key(r["form"],r["filed_at"]) for r in shown}
    filings_read=[{"form":k[0],"filed_at":k[1],"period":document_period(by_key[k]) if k in by_key else None}
                  for k in sorted(read_keys,key=lambda k:k[1],reverse=True)[:LIST_LIMIT]]
    not_read=[]
    if form:
        for item in library:
            key=filing_key(item["form"],item["filed_at"])
            if item["form"]==form or item["content_status"]!="fetched" or not item["has_xbrl"] or key in read_keys:continue
            not_read.append({"form":key[0],"filed_at":key[1],"period":None,"why":"form_filter"})
    cut_keys={}
    for row in left_out:
        key=filing_key(row["form"],row["filed_at"])
        if key not in shown_keys and key not in read_keys:cut_keys.setdefault(key,None)
    for key in cut_keys:
        not_read.append({"form":key[0],"filed_at":key[1],"period":document_period(by_key[key]) if key in by_key else None,"why":"limit"})
    if press and form:
        # An explicit form filter is the caller's scope: a newer press release is named, not mixed in.
        pending=uncovered([r for f in press for r in figure_rows(f)],await unfiltered())
        for key in dict.fromkeys(filing_key(r["form"],r["filed_at"]) for r in pending):
            not_read.append({"form":key[0],"filed_at":key[1],"period":document_period(by_key[key]) if key in by_key else None,"why":"form_filter"})
    not_read.sort(key=lambda n:n["filed_at"],reverse=True)
    shown_labels={r["period_label"] for r in final}
    periods_left_out=[]
    for row in left_out:
        if row["period_label"] not in shown_labels and row["period_label"] not in periods_left_out:periods_left_out.append(row["period_label"])
    nearest=None
    if not final and fiscal_year is not None:
        # Nothing matched: name the real periods nearest the one asked for, from what is already read.
        ranked=sorted(figures(await unfiltered(),year=None,period=None),key=lambda r:(abs(r["fiscal_year"]-fiscal_year),-day(r["period_end"]).toordinal()))
        nearest=[]
        for row in ranked:
            if row["period_label"] not in nearest:nearest.append(row["period_label"])
            if len(nearest)>=NEAREST_LIMIT:break
    press_note=None
    press_shown=[r for r in final if r.get("basis")=="press_release_unaudited"]
    if press_shown:
        top=max(press_shown,key=lambda r:(str(r["period_end"]),r["filed_at"]))
        document=by_key.get(filing_key(top["form"],top["filed_at"]))
        press_note={"form":top["form"],"filed_at":top["filed_at"],"period":(document_period(document) if document else None) or top["period_label"],
                    "period_end":str(top["period_end"])[:10]}
    fresh_note=None
    if flag("FINBOT_SW1_FRESHNESS",True):
        saved=[item for item in library if item["content_status"]=="fetched" and item["has_xbrl"]]
        latest_period=latest_end=next_label=None
        head=by_key.get(filing_key(saved[0]["form"],saved[0]["filed_at"])) if saved else None
        if head is not None and current_period(head) is not None:
            cp=current_period(head)
            latest_period=document_period(head);latest_end=str(cp["end"])[:10]
            next_label=next_period(cp.get("fiscal_year"),cp.get("fiscal_period"))
        fresh_note=freshness(library,saved,cutoff,latest_period=latest_period,latest_end=latest_end,next_period_label=next_label)
        if press_note:
            # The newest period's figures are on the table (from the release): the rhythm's "next period is not in the library" no longer holds.
            said=(f"{press_note['period']}（截至 {press_note['period_end']}）的数字来自 {press_note['filed_at']} 提交的 8-K 业绩新闻稿，"
                  "未经审计；正式季报入库后以季报为准。")
            if fresh_note and fresh_note.get("kind")=="registered_not_saved":
                fresh_note={**fresh_note,"note":fresh_note["note"]+said}
            else:
                fresh_note={"kind":"press_release_ahead","overdue":False,"note":(f"库内最新一期正式报告是 {latest_period}。" if latest_period else "")+said}
    coverage=coverage_receipt(filters={"latest":latest,"form":form,"fiscal_year":fiscal_year,"fiscal_period":fiscal_period,"limit":limit},
        filings_read=filings_read,not_read=not_read,widened=widened,rows_left_out=len(left_out),periods_left_out=periods_left_out,
        library=({**library_summary(library),"press_release":press_note} if press_note else library_summary(library)),nearest_periods=nearest,q4_note=Q4_NOTE if q4 else None,freshness=fresh_note)
    return {"ok":True,"data":[{k:_json(v) for k,v in r.items()} for r in final],"source":"sec_filing_inventory.content_financials (saved XBRL)",
            "as_of":final[0]["filed_at"] if final else None,"error_code":"no_reported_figures" if not final else None,
            "meta":{"coverage":coverage}}

RELEASE_FIGURES_NOTE=(" Before a quarter's 10-Q/10-K is filed, the newest period's figures may come from the 8-K earnings press release: such rows carry"
    " basis: press_release_unaudited, are unaudited, and the answer must say so. Once the periodic report for the same period is filed, its figures replace them.")
if flag('FINBOT_RELEASE_FIGURES', True) and flag('FINBOT_SW1_READ_WIDEN', True):
    # Read at import, like the schema it documents (and only on the path that reads the releases).
    query_financials.description=query_financials.description+RELEASE_FIGURES_NOTE

async def _sec_filings_widened(symbol,form,accession_number,source_id,filed_year,financial_only,latest,limit,*,page=None) -> dict:
    """SW1 item 1 for filing text: a form filter that hides every filing is widened once; the receipt lists the filings
    held back by the form or financial_only filter that are newer than what was returned."""
    from .agent_workflow.filing_coverage import LIST_LIMIT,day,filing_key,library_summary,coverage_receipt
    context=current_research_context()
    cutoff=context.cutoff if context and context.cutoff else datetime.now(UTC)
    result=await _sec_filings_read(symbol,form,accession_number,source_id,filed_year,financial_only,latest,limit,page=page)
    rows=result.get("data") or []
    widened=[]
    if form and not rows and result.get("ok"):
        retry=await _sec_filings_read(symbol,None,accession_number,source_id,filed_year,financial_only,latest,limit,page=page)
        if retry.get("data"):
            result=retry;rows=retry["data"]
            for row in rows:
                row["widened"]="form"
                widened.append({"rung":"form","form":row.get("form"),"filed_at":str(row.get("filed_at") or "")[:10],"rows":1})
    library=await _library_rows(symbol,cutoff)
    read_keys={filing_key(r.get("form"),r.get("filed_at")) for r in rows}
    newest_read=max((day(r.get("filed_at")) for r in rows if r.get("filed_at")),default=None)
    not_read=[]
    for item in library:
        key=filing_key(item["form"],item["filed_at"])
        if item["content_status"]!="fetched" or key in read_keys:continue
        excluded=(bool(form) and item["form"]!=form) or (bool(financial_only) and item["form"] not in ("10-K","10-Q"))
        if not excluded or (newest_read is not None and day(item["filed_at"])<=newest_read):continue
        not_read.append({"form":key[0],"filed_at":key[1],"period":None,"why":"form_filter"})
    filings_read=[{"form":k[0],"filed_at":k[1],"period":None}
                  for k in sorted(read_keys,key=lambda k:k[1],reverse=True)[:LIST_LIMIT]]
    coverage=coverage_receipt(filters={"form":form,"accession_number":accession_number,"source_id":source_id,"filed_year":filed_year,
            "financial_only":financial_only,"latest":latest,"limit":limit},
        filings_read=filings_read,not_read=not_read,widened=widened[:LIST_LIMIT],library=library_summary(library))
    return {**result,"data":rows,"meta":{"coverage":coverage}}

@tool(args_schema=FAQArgs)
async def query_research_faq(keyword: str) -> dict:
    """Answer a natural language question from the approved research FAQ."""
    if not _rag_enabled():
        return await _legacy_faq(keyword)
    try:
        return await retrieve_faq(keyword)
    except KnowledgeUnavailable as exc:
        return {"ok":False,"data":None,"error_code":exc.code,"source":"knowledge_chunks:research_faq","as_of":None}

FILING_EXCERPT_BYTES = 12_000
# The excerpt a citation quotes is clipped to this many characters before it is
# attached to the citation, so the verifier compares against the same slice.
CITATION_QUOTE_CHARACTERS = 5000


def saved_filing_excerpt(record, *, limit: int=FILING_EXCERPT_BYTES, legacy: bool=False) -> tuple[str, bool]:
    """The excerpt a tool shows for one saved filing, and whether its body matches.

    Both the reading tool and the citation verifier must derive this the same way:
    the verifier compares the quoted text with it, so a divergence reports a live
    citation as expired. ``record`` is a row mapping or a SecFilingInventory.
    ``legacy`` reproduces the previous excerpt rule, so quotes saved under it still verify.
    """
    def field(name):
        return record.get(name) if isinstance(record, dict) else getattr(record, name, None)
    full=field("content_text") or ""
    body=full or field("content_excerpt") or ""
    digest=field("content_text_sha256") if full else field("content_excerpt_sha256")
    if not body or not digest or hashlib.sha256(body.encode()).hexdigest()!=digest:
        return "", False
    return (_legacy_substantive_excerpt if legacy else _substantive_excerpt)(body, limit=limit), True


_LEGACY_STATEMENT=re.compile(r"(?im)^[ \t]*(?:[A-Z][A-Z &'(),.-]+ )?(?:CONDENSED |CONSOLIDATED |COMBINED )*(?:BALANCE SHEETS|STATEMENTS OF (?:OPERATIONS|INCOME|CASH FLOWS|COMPREHENSIVE INCOME|SHAREHOLDERS.? EQUITY))\b[^\n]*")
# Issuers title the same statements differently: Microsoft writes INCOME STATEMENTS, Apple
# CONSOLIDATED STATEMENTS OF OPERATIONS.  A heading is only the statement itself when figures
# follow it; the same words in the table of contents are followed by page numbers.
_STATEMENT=re.compile(r"(?im)^[ \t]*(?:[A-Z][A-Z &'(),.-]+ )?(?:CONDENSED |CONSOLIDATED |COMBINED )*(?:BALANCE SHEETS|STATEMENTS OF (?:OPERATIONS|INCOME|EARNINGS|CASH FLOWS|COMPREHENSIVE INCOME|SHAREHOLDERS.? EQUITY|STOCKHOLDERS.? EQUITY)|(?:COMPREHENSIVE )?INCOME STATEMENTS|CASH FLOWS? STATEMENTS|(?:STOCKHOLDERS|SHAREHOLDERS).? EQUITY STATEMENTS)\b[^\n]*")
_TABLE_SIGNAL=re.compile(r"\(in (?:millions|thousands|billions)|\b\d{1,3}(?:,\d{3})+\b",re.I)
_ITEM=re.compile(r"(?im)^[ \t]*item\s+\d+(?:\.\d+)?\b[^\n]*")


def _clip(passage: str, limit: int) -> str:
    # The limit applies to the UTF-8 tool payload, including multibyte text.
    clipped=passage.encode('utf-8')[:limit].decode('utf-8','ignore')
    if len(clipped)<len(passage):
        boundary=clipped.rfind('\n')
        if boundary>=limit//2: clipped=clipped[:boundary]
    return clipped


def _substantive_excerpt(body: str, limit: int=3000) -> str:
    """Select substantive filing text while reporting that it is only an excerpt."""
    text=body or ""
    start=None;first=None
    for match in _STATEMENT.finditer(text):
        if first is None:first=match.start()
        if len(_TABLE_SIGNAL.findall(text[match.end():match.end()+800]))>=3:start=match.start();break
    if start is None:start=first
    if start is None:
        item=_ITEM.search(text);start=item.start() if item else 0
    return _clip(text[start:],limit)


def _legacy_substantive_excerpt(body: str, limit: int=3000) -> str:
    text=body or ""
    statement=_LEGACY_STATEMENT.search(text)
    item=_ITEM.search(text)
    start=statement.start() if statement else item.start() if item else 0
    return _clip(text[start:],limit)

FILING_PAGE_BYTES = 24_000
FILING_SECTIONS_MAX = 40
TOC_GAP = 400       # a heading followed by another within this many characters is a line of the table of contents, not a chapter
_SECTION=re.compile(r"(?im)^[ \t]*item[ \t]+(\d{1,2}(?:\.\d{2})?[A-C]?)\b[ \t.:\u2014\u2013-]*([^\n]{0,90})")


_PART=re.compile(r"(?im)^[ \t]*part[ \t]+(IV|I{1,3})\b")


def _item_rank(item: str) -> tuple:
    number=re.match(r"\d+(?:\.\d+)?",item)
    return (float(number.group(0)) if number else 0.0, item)


def filing_sections(body: str) -> list[dict]:
    """The chapters of a saved filing as its ``Item N`` headings give them: ``[{"item", "title", "offset"}]`` in order (and ``part`` when
    the filing has PART headings: a 10-Q names Item 1 in both of its parts).

    The table of contents comes first and names every chapter too.  It is the run of headings from the first one on that stand close
    together (``TOC_GAP``), and the next heading still belongs to it when its number goes on upward (the contents' last line, with a
    preface after it).  After it, a heading is a chapter; one named again later (a cross-reference at the start of a line) keeps the
    first place that has text under it, else the last place it is named."""
    body=body or ""
    found=[(m.start(),m.group(1).upper(),m.group(2).strip()) for m in _SECTION.finditer(body)]
    if not found:return []
    gaps=[(found[i+1][0] if i+1<len(found) else len(body))-found[i][0] for i in range(len(found))]
    contents=0
    while contents<len(found) and gaps[contents]<=TOC_GAP:contents+=1
    if contents>=3:
        # the contents' last line: its gap is the preface, its number still goes on upward
        if contents<len(found) and _item_rank(found[contents][1])>_item_rank(found[contents-1][1]) and any(
                _item_rank(later[1])<_item_rank(found[contents][1]) for later in found[contents+1:]):contents+=1
    else:contents=0          # no table of contents to speak of: every heading is a chapter
    parts=[(m.start(),m.group(1).upper()) for m in _PART.finditer(body)]
    def part_of(offset):
        before=[name for start,name in parts if start<=offset]
        return before[-1] if before else None
    best={}
    for index in range(contents,len(found)):
        start,item,title=found[index]
        key=(part_of(start),item);chapter=gaps[index]>TOC_GAP
        if key not in best or not best[key][3]:best[key]=(start,item,title,chapter,key[0])
    return [{"item":item,"title":title[:90],"offset":start,**({"part":part} if part else {})}
            for start,item,title,_chapter,part in sorted(best.values(),key=lambda entry:entry[0])][:FILING_SECTIONS_MAX]


def _section_start(body: str, section: str, sections: list[dict]) -> int | None:
    """Where the chapter the model named begins: by item number ("Item 1A", "1A"), else by words of a heading, else by a short line
    of the text that holds those words."""
    wanted=" ".join(str(section or "").split())
    number=re.fullmatch(r"(?i)(?:part\s+(IV|I{1,3})\s*,?\s*)?(?:item\s*)?(\d{1,2}(?:\.\d{2})?[A-C]?)\.?",wanted)
    if number:
        part=(number.group(1) or "").upper() or None
        return next((s["offset"] for s in sections if s["item"]==number.group(2).upper() and (part is None or s.get("part")==part)),None)
    lowered=wanted.casefold()
    by_title=next((s["offset"] for s in sections if lowered in s["title"].casefold()),None)
    if by_title is not None:return by_title
    for match in re.finditer(re.escape(wanted),body,re.I):
        line_start=body.rfind("\n",0,match.start())+1
        line_end=body.find("\n",match.end());line_end=len(body) if line_end<0 else line_end
        if line_end-line_start<=120:return line_start          # a heading is a short line
    return None


def filing_page(body: str, offset: int | None, section: str | None) -> dict:
    """One page of a saved filing for the reading tool: what replaces the row's excerpt, where it is in the body and how to read on.
    A chapter that is not found reads from the beginning and says so (``section_found: false``), with the chapters that were found."""
    body=body or "";sections=filing_sections(body);found=None
    if offset is not None:start=min(int(offset),len(body))
    else:
        located=_section_start(body,section,sections)
        found=located is not None;start=located or 0
    text=_clip(body[start:],FILING_PAGE_BYTES)
    end=start+len(text)
    page={"excerpt":text,"offset":start,"body_offset":start,"chars_total":len(body),"next_offset":end if end<len(body) else None,
          "complete":end>=len(body),"excerpt_coverage":"complete_saved_body" if start==0 and end>=len(body) else "page",
          "sections":sections,"note":f"这是已保存正文的第 {start+1}–{end} 字，共 {len(body)} 字。"+("" if end>=len(body) else f"接着读传 offset={end}；")+"sections 是这份申报里找到的章节和各自的 offset。"}
    if found is not None:page["section_found"]=found
    if found is False:page["note"]="没找到这一章，下面从头开始。"+page["note"]
    return page


def filing_page_holds(record, offset, quote) -> bool:
    """A citation made from a paged read (``body_offset``) is live while the filing's saved body still holds its quote at that place."""
    def field(name):
        return record.get(name) if isinstance(record, dict) else getattr(record, name, None)
    full=field("content_text") or ""
    body=full or field("content_excerpt") or ""
    digest=field("content_text_sha256") if full else field("content_excerpt_sha256")
    if not body or not digest or hashlib.sha256(body.encode()).hexdigest()!=digest:return False
    return type(offset) is int and offset>=0 and isinstance(quote,str) and bool(quote) and body[offset:offset+len(quote)]==quote


def _safe_source_url(value: str | None) -> str | None:
    if not value:return None
    from urllib.parse import parse_qsl,urlsplit,urlunsplit,urlencode
    try:parts=urlsplit(value)
    except ValueError:return None
    if parts.scheme not in {'https','http'} or not parts.hostname:return None
    try:host=parts.hostname.encode('idna').decode('ascii')
    except UnicodeError:return None
    try:port=parts.port
    except ValueError:return None
    if port is not None:
        if not 1<=port<=65535:return None
        host=f'{host}:{port}'
    query=[(key,val) for key,val in parse_qsl(parts.query,keep_blank_values=True)
      if not re.search(r'(?:password|secret|token|credential|api.?key)',key,re.I)]
    return urlunsplit((parts.scheme,host,parts.path,urlencode(query,doseq=True),''))

class AnalysisArgs(SymbolArgs):
    accession_number: str | None = Field(default=None,min_length=10,max_length=24)
    source_id: str | None = Field(default=None,min_length=1,max_length=36)
    form: str | None = Field(default=None,pattern=r"^(10-Q|10-K|8-K)$")
    financial_only: bool = False

@tool(args_schema=AnalysisArgs)
async def query_material_analysis(symbol: str, accession_number: str | None = None, source_id: str | None = None,
                                  form: str | None = None, financial_only: bool = False) -> dict:
    """Read the latest saved AI analysis of a material; this is an AI summary, not original filing text or an official fact record.
    A material analysed more than once comes with the version before it (role previous_version), so the two can be compared."""
    from .knowledge.runtime import current_research_context
    context=current_research_context()
    if source_id:
        try: source_id=str(__import__('uuid').UUID(source_id))
        except ValueError:return {"ok":False,"data":None,"error_code":"invalid_source_id","source":"material_analysis_versions","as_of":None}
    now=datetime.now(UTC)
    cutoff=context.cutoff if context and context.cutoff else now
    if not isinstance(cutoff,datetime) or cutoff.tzinfo is None or cutoff.utcoffset() is None:
        return {"ok":False,"data":None,"error_code":"invalid_material_analysis_cutoff","source":"material_analysis_versions","as_of":None}
    cutoff=cutoff.astimezone(UTC)
    params={"symbol":symbol,"accession":accession_number,"source_id":source_id,"form":form,
            "financial_only":financial_only,"cutoff":cutoff,"now":now}
    rows=await _query("""SELECT v.id,v.evidence_version_id,v.source_type,v.source_id,v.version_no,v.created_at,v.actual_model,v.payload,v.source_manifest,
      e.content_sha256,e.source_snapshot,e.citations,e.symbol,e.published_at,e.observed_at,
      s.accession_number,s.filed_at AS filing_filed_at,s.source_url AS filing_url,s.content_source_url,s.content_excerpt_sha256 AS filing_body_hash,s.content_excerpt AS filing_text,s.content_observed_at AS filing_content_observed_at,s.observed_at AS filing_observed_at,
      u.title AS upload_title,u.source_url AS upload_url,u.content_text AS upload_text,u.content_sha256 AS upload_body_hash,u.published_at AS upload_published_at,u.observed_at AS upload_observed_at
      FROM material_analysis_versions v JOIN evidence_event_versions_v2 e ON e.id=v.evidence_version_id
      LEFT JOIN sec_filing_inventory s ON v.source_type='official_filing' AND s.id=v.source_id AND s.symbol=e.symbol AND s.content_status='fetched'
      LEFT JOIN uploaded_evidence u ON v.source_type='uploaded_media' AND u.id=v.source_id AND u.symbol=e.symbol
      WHERE e.symbol=:symbol AND (CAST(:accession AS text) IS NULL OR s.accession_number=CAST(:accession AS text))
      AND (CAST(:source_id AS text) IS NULL OR CAST(v.source_id AS text)=CAST(:source_id AS text))
      AND (CAST(:form AS text) IS NULL OR s.form=CAST(:form AS text))
      AND (:financial_only=false OR s.form IN ('10-Q','10-K'))
      AND e.published_at<=:cutoff AND e.observed_at<=:cutoff AND e.published_at<=:now AND e.observed_at<=:now
      AND v.created_at<=:cutoff AND v.created_at<=:now
      ORDER BY COALESCE(s.filed_at,CAST(u.published_at AS date)) DESC NULLS LAST,
        v.version_no DESC,v.created_at DESC,v.id DESC LIMIT 100""",params)
    if source_id: rows=[row for row in rows if str(row.get('source_id'))==source_id]
    verified=[]
    for row in rows:
        if row['source_type']=='official_filing':
            original=_safe_source_url(row.get('content_source_url') or row.get('filing_url'))
            manifest=row.get('source_manifest') or {}; frozen=row.get('source_snapshot') or {}
            analysis_text=frozen.get('analysis_text')
            if (not row.get('accession_number') or not original or not row.get('filing_text') or not analysis_text
                or row.get('content_sha256')!=row.get('filing_body_hash')
                or hashlib.sha256(row['filing_text'].encode()).hexdigest()!=row.get('filing_body_hash')
                or manifest.get('source_id')!=str(row.get('source_id'))
                or manifest.get('source_type')!='official_filing'
                or manifest.get('content_sha256')!=row.get('filing_body_hash')
                or manifest.get('evidence_version_id')!=str(row.get('evidence_version_id'))
                or frozen.get('source_id')!=str(row.get('source_id'))
                or frozen.get('content_sha256')!=row.get('filing_body_hash')): continue
            if hashlib.sha256(analysis_text.encode()).hexdigest()!=manifest.get('analysis_text_sha256'):continue
            if any(not isinstance(row.get(key),datetime) or row[key].astimezone(UTC)>min(now,cutoff) for key in ('filing_content_observed_at','filing_observed_at')):continue
            if not isinstance(row.get('filing_filed_at'),date) or row['filing_filed_at']>min(now.date(),cutoff.date()):continue
            source_text=analysis_text
        else:
            owner=await _query("SELECT owner_hash FROM knowledge_upload_owners WHERE upload_id=CAST(:id AS uuid)",{"id":str(row['source_id'])})
            mapped=owner[0]['owner_hash'] if owner else None
            allowed=bool(context and mapped and context.owner_hash==mapped)
            if mapped is None: allowed=bool(context and getattr(context,'legacy_unmapped_owner',False))
            if not allowed or not row.get('upload_text'): continue
            manifest=row.get('source_manifest') or {}; frozen=row.get('source_snapshot') or {}
            analysis_text=frozen.get('analysis_text')
            if (not analysis_text or row.get('content_sha256')!=row.get('upload_body_hash')
                or manifest.get('source_id')!=str(row.get('source_id'))
                or manifest.get('source_type')!='uploaded_media'
                or manifest.get('content_sha256')!=row.get('upload_body_hash')
                or manifest.get('evidence_version_id')!=str(row.get('evidence_version_id'))
                or frozen.get('source_id')!=str(row.get('source_id'))
                or frozen.get('content_sha256')!=row.get('upload_body_hash')
                or hashlib.sha256(analysis_text.encode()).hexdigest()!=manifest.get('analysis_text_sha256')): continue
            if any(not isinstance(row.get(key),datetime) or row[key].astimezone(UTC)>min(now,cutoff) for key in ('upload_published_at','upload_observed_at')):continue
            original=_safe_source_url(row.get('upload_url'))
            if not original:continue
            source_text=analysis_text
        summary=(row.get('payload') or {}).get('summary')
        if not isinstance(summary,str) or not summary.strip():continue
        quotes=[]
        for group in ('facts','supporting','counter','uncertainties','key_numbers'):
            for item in (row.get('payload') or {}).get(group,[]) or []:
                for citation in item.get('citations',[]) if isinstance(item,dict) else []:
                    quote=citation.get('quote') if isinstance(citation,dict) else None
                    if quote and quote in source_text and quote not in quotes: quotes.append(str(quote))
        manifest=row.get('source_manifest') or {}
        safe_manifest={key:manifest[key] for key in ('source_type','source_id','source_hash','content_sha256','truncated','coverage_incomplete') if key in manifest}
        verified.append({"source_type":row['source_type'],"source_id":str(row['source_id']),"accession_number":row.get('accession_number'),
          "source_url":original,"analysis_id":str(row['id']),"version_no":row['version_no'],"created_at":_json(row['created_at']),
          "published_at":_json(row['published_at']),"observed_at":_json(row['observed_at']),"model":row['actual_model'],
          "summary":summary[:900],"evidence_quotes":quotes[:3],"source_manifest":safe_manifest,
          # The summary shown is capped; the whole of it rides beside it for the number checker.
          **({"_evidence_text":summary} if len(summary)>900 else {}),
          "classification":"saved_ai_analysis_not_official_source_text"})
    latest=[];seen=set()
    for row in verified:
        key=row['source_id']
        if key not in seen:latest.append(row);seen.add(key)
    for row in latest[:1]: row["index_status"] = await _index_state(row["source_id"])
    # One requested analysis keeps the complete tool response safely below the 8KB tool budget.
    data=latest[:1]
    # A material analysed again is read with the version before it, so the two can be compared.  That one
    # comes without quotes, and the latest gives up its own if both would not fit the budget together.
    previous=next((row for row in verified if data and row['source_id']==data[0]['source_id'] and row['version_no']<data[0]['version_no']),None)
    if previous:
        data.append({**previous,"evidence_quotes":[],"role":"previous_version"})
        if len(json.dumps(data,ensure_ascii=False,default=str).encode())>7500:data[0]={**data[0],"evidence_quotes":[]}
    return {"ok":True,"data":data,"source":"material_analysis_versions joined to frozen evidence and current source","as_of":latest[0]['created_at'] if latest else None,
            "error_code":"no_analysis" if not latest else None}

class PortfolioQueryArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str | None = Field(default=None, min_length=1, max_length=12, description="Only this holding (plus the account line); omit for the whole portfolio.")
    @field_validator("symbol")
    @classmethod
    def valid(cls, value): return None if value is None else normalize_agent_symbol(value)

@tool(args_schema=PortfolioQueryArgs)
async def query_portfolio(symbol: str | None = None) -> dict:
    """Read the owner's own portfolio (持仓): available funds (可用资金), total assets, each position's shares, average cost (平均成本), diluted cost (摊薄成本), latest price with its data date, floating and today's P&L (今日盈亏), position weight (仓位占比), realized P&L and the owner's plan prices. Owner only. Every figure is in the row's excerpt, so cite its [n]; to price a hypothetical purchase read the stock's price and use calculate."""
    from . import portfolio
    context = current_research_context()
    owner = context.owner_hash if context else None
    if not owner:
        return {"ok": False, "data": [], "error_code": "owner_login_required"}
    summary = await asyncio.to_thread(portfolio.build_summary, owner)
    rows = portfolio.evidence_rows(summary)
    if symbol:
        rows = [r for r in rows if r["symbol"] in (None, symbol)]
        if not any(r["symbol"] == symbol for r in rows):
            rows.append({"id": f"portfolio:{symbol}", "source_type": "portfolio", "title": f"{symbol} 持仓", "symbol": symbol,
                         "excerpt": f"目前没有持有 {symbol}。", "price_date": summary.get("price_date")})
    return {"ok": True, "data": rows, "source": "portfolio (owner's manual ledger + saved market_prices)",
            "as_of": summary.get("price_date")}

_QUOTE_CACHE: dict[str, tuple[float, dict]] = {}

class MarketQuoteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbols: list[str] = Field(min_length=1, max_length=50, description="Fetch latest read-only market quote and recent daily close for up to 5 US tickers (including symbols not yet saved in market_prices).")

def _fetch_yahoo_market_quote(sym: str, timeout: float = 5.0) -> dict | None:
    import urllib.request
    yahoo_sym = sym.strip().upper().replace(".", "-")
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{yahoo_sym}?interval=1d&range=5d"
    req = urllib.request.Request(url, headers={"User-Agent": "market-evidence-agent/0.1 (+sentinel intraday)"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    result = ((payload.get("chart") or {}).get("result") or [None])[0] or {}
    stamps = result.get("timestamp") or []
    quote = (((result.get("indicators") or {}).get("quote")) or [{}])[0]
    closes = quote.get("close") or []
    meta = result.get("meta") or {}
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")

    valid_points = [(stamps[i], float(closes[i])) for i in range(min(len(stamps), len(closes))) if closes[i] is not None]
    if not valid_points:
        return None
    last_stamp, last_close = valid_points[-1]
    trading_date = datetime.fromtimestamp(last_stamp, UTC).date().isoformat()
    price = round(last_close, 2)
    prev_close = round(float(prev), 2) if prev is not None else (round(valid_points[-2][1], 2) if len(valid_points) >= 2 else price)
    change_pct = round((price / prev_close - 1) * 100, 2) if prev_close else 0.0
    return {
        "price": price,
        "prev_close": prev_close,
        "change_pct": change_pct,
        "trading_date": trading_date,
    }

@tool(args_schema=MarketQuoteArgs)
async def query_market_quote(symbols: list[str]) -> dict:
    """Fetch latest read-only market quote and recent daily close for up to 5 US tickers (including symbols not yet saved in market_prices)."""
    target_symbols = []
    for s in symbols:
        raw = str(s or "").strip().upper()
        if not raw:
            continue
        try:
            sym = normalize_agent_symbol(raw)
        except Exception:
            sym = raw
        if sym not in target_symbols:
            target_symbols.append(sym)

    capped = len(target_symbols) > 5
    target_symbols = target_symbols[:5]

    now_ts = time.time()
    data = []

    for sym in target_symbols:
        cached = _QUOTE_CACHE.get(sym)
        if cached and (now_ts - cached[0] < 60.0):
            data.append(copy.deepcopy(cached[1]))
            continue

        record = None
        # 1. Query local market_prices table
        try:
            db_rows = await _query(
                "SELECT trading_date, close FROM market_prices WHERE symbol=:symbol ORDER BY trading_date DESC LIMIT 2",
                {"symbol": sym}
            )
            if db_rows:
                price = round(float(db_rows[0]["close"]), 2)
                trading_date = _iso_date_str(db_rows[0]["trading_date"])
                if len(db_rows) >= 2 and db_rows[1]["close"] is not None:
                    prev_close = round(float(db_rows[1]["close"]), 2)
                else:
                    prev_close = price
                change_pct = round((price / prev_close - 1) * 100, 2) if prev_close else 0.0
                record = {
                    "source_type": "market_quote",
                    "symbol": sym,
                    "price": price,
                    "close": price,
                    "prev_close": prev_close,
                    "change_pct": change_pct,
                    "trading_date": trading_date,
                    "excerpt": f"{sym} 最新收盘价 {price}（交易日 {trading_date}，前收 {prev_close}，涨跌幅 {change_pct}%）。",
                    "status": "ok",
                }
        except Exception:
            pass

        # 2. If not found locally, call Yahoo Finance chart API with timeout 5.0s
        if not record:
            try:
                remote_info = await asyncio.to_thread(_fetch_yahoo_market_quote, sym, timeout=5.0)
                if remote_info:
                    p = remote_info["price"]
                    pc = remote_info["prev_close"]
                    cp = remote_info["change_pct"]
                    td = remote_info["trading_date"]
                    record = {
                        "source_type": "market_quote",
                        "symbol": sym,
                        "price": p,
                        "close": p,
                        "prev_close": pc,
                        "change_pct": cp,
                        "trading_date": td,
                        "excerpt": f"{sym} 最新收盘价 {p}（交易日 {td}，前收 {pc}，涨跌幅 {cp}%）。",
                        "status": "ok",
                    }
            except Exception:
                pass

        # 3. Fallback when unavailable
        if not record:
            record = {
                "source_type": "market_quote",
                "symbol": sym,
                "status": "unavailable",
                "excerpt": f"{sym} 暂无可用的市场报价。",
            }
        else:
            _QUOTE_CACHE[sym] = (now_ts, copy.deepcopy(record))

        data.append(record)

    meta = {}
    if capped:
        meta["capped_at"] = 5
    return {"ok": True, "data": data, "meta": meta, "source": "market_quote (read-only)"}

class AlertsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str | None = Field(default=None, min_length=1, max_length=12, description="Optional symbol to filter sentinel alerts.")
    limit: int = Field(default=20, ge=1, le=50, description="Max alerts to read (up to 50).")

    @field_validator("symbol")
    @classmethod
    def valid_symbol(cls, value): return None if value is None else normalize_agent_symbol(value)

@tool(args_schema=AlertsArgs)
async def query_alerts(symbol: str | None = None, limit: int = 20) -> dict:
    """Read recent price/news/filing sentinel alerts from the local alert store."""
    from pathlib import Path
    import sqlite3
    db_env = os.environ.get("SENTINEL_DB_PATH")
    path = Path(db_env) if db_env else (Path(__file__).resolve().parent.parent / "data" / "sentinel.db")
    if not path.exists() or not path.is_file():
        return {"ok": True, "status": "ok", "data": [], "meta": {"note": "sentinel_db_not_found"}}

    limit_val = min(max(1, limit), 50)

    def _read_alerts_ro() -> list[dict]:
        try:
            conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True, timeout=2.0)
            conn.row_factory = sqlite3.Row
            try:
                if symbol:
                    cur = conn.execute(
                        "SELECT id, symbol, kind, text, created_at FROM alerts WHERE symbol = ? AND kind != 'record' ORDER BY id DESC LIMIT ?",
                        (symbol, limit_val)
                    )
                else:
                    cur = conn.execute(
                        "SELECT id, symbol, kind, text, created_at FROM alerts WHERE kind != 'record' ORDER BY id DESC LIMIT ?",
                        (limit_val,)
                    )
                db_rows = cur.fetchall()
            finally:
                conn.close()
        except Exception:
            return []

        results = []
        for r in db_rows:
            row_id = r["id"]
            sym = r["symbol"]
            kind = r["kind"]
            txt = r["text"] or ""
            created_at = r["created_at"]
            try:
                dt_str = datetime.fromtimestamp(created_at, UTC).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                dt_str = str(created_at)
            excerpt = f"[{dt_str}] {sym} {kind}: {txt}".strip()
            results.append({
                "id": f"alert:{row_id}",
                "source_type": "portfolio",
                "symbol": sym,
                "kind": kind,
                "text": txt,
                "created_at": created_at,
                "excerpt": excerpt,
            })
        return results

    rows = await asyncio.to_thread(_read_alerts_ro)
    return {"ok": True, "status": "ok", "data": rows, "source": "sentinel.db alerts"}

class HoldingsOverviewArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

@tool(args_schema=HoldingsOverviewArgs)
async def query_holdings_overview() -> dict:
    """Read the owner's portfolio positions together with each holding's latest formal forecast, earnings judgment, and position plan in one call."""
    from . import portfolio
    context = current_research_context()
    owner = context.owner_hash if context else None
    if not owner:
        return {"ok": False, "data": [], "error_code": "owner_login_required"}
    summary = await asyncio.to_thread(portfolio.build_summary, owner)
    rows = portfolio.evidence_rows(summary)

    for r in rows:
        sym = r.get("symbol")
        if not sym:
            continue
        try:
            fc_rows = await _query(
                "SELECT id, version_no, decision_at, decision_probabilities, joint_probabilities, baseline_probabilities, target_contract "
                "FROM forecast_versions_v2 WHERE symbol=:symbol ORDER BY created_at DESC, version_no DESC, id DESC LIMIT 1",
                {"symbol": sym}
            )
            if fc_rows:
                fc = fc_rows[0]
                v_no = fc.get("version_no") or 1
                d_date = _iso_date_str(fc.get("decision_at"))
                probs = next((fc.get(k) for k in ('decision_probabilities', 'joint_probabilities', 'baseline_probabilities') if fc.get(k) not in (None, 'null')), None)
                if isinstance(probs, str):
                    try:
                        probs = json.loads(probs)
                    except Exception:
                        probs = {}
                if isinstance(probs, dict):
                    bullish = probs.get("bullish")
                    neutral = probs.get("neutral")
                    bearish = probs.get("bearish")
                    if bullish is not None and neutral is not None and bearish is not None:
                        b_pct = f"{float(bullish)*100:.1f}" if float(bullish) <= 1.0 else f"{float(bullish):.1f}"
                        n_pct = f"{float(neutral)*100:.1f}" if float(neutral) <= 1.0 else f"{float(neutral):.1f}"
                        be_pct = f"{float(bearish)*100:.1f}" if float(bearish) <= 1.0 else f"{float(bearish):.1f}"
                        fc_text = f"最新 20 交易日预测（第 {v_no} 版，决策日 {d_date}）：看涨 {b_pct}%、持平 {n_pct}%、看跌 {be_pct}%。"
                        r["excerpt"] = (r.get("excerpt", "").rstrip("。") + "；" + fc_text).strip("；")
                        r["forecast_probabilities"] = probs
                        r["forecast_version_no"] = v_no
        except Exception:
            pass

    return {"ok": True, "data": rows, "source": "portfolio (owner's manual ledger + latest forecasts)",
            "as_of": summary.get("price_date")}

from .agent_web_research import web_research

TOOL_REGISTRY={item.name:item for item in [
    query_stock_prices, query_latest_forecast, query_materials, query_sec_filings,
    query_financials, query_research_faq, query_material_analysis, search_material_analysis,
    web_research, query_portfolio, query_market_quote, query_alerts, query_holdings_overview
]}
def tool_schemas(*, owner: bool = True):
    from .agent_tool_catalog import schemas
    return schemas(owner=owner)
