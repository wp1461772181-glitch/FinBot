#!/usr/bin/env python3
"""Opt-in evaluation of past-turn memory with the real embedding model, on SYNTHETIC data only.

Nothing here reads a real conversation or sends real metadata to the model; every text below is made up in this file.  Without a flag
the script only prints the size of the data sets (no network, no database).

    python scripts/evaluate_turn_memory.py               # data set sizes only
    python scripts/evaluate_turn_memory.py --model       # PURE MODEL RETRIEVAL: embed synthetic docs + queries, rank by cosine
    python scripts/evaluate_turn_memory.py --end-to-end  # END-TO-END: index with turn_vectors.backfill, search with turn_memory.find on a
                                                         # disposable test_* PostgreSQL, real embedding model

The two modes answer different questions and their numbers must not be compared:
  * --model measures only the embedding model: no database, no word search, no owner/bot scope, no recency.  It tells whether the
    model separates a paraphrase from distractors and whether ``recall_vectors.FLOOR`` rejects questions about things never said.
  * --end-to-end runs the opt-in pytest benchmark (tests/test_memory_benchmark.py, test_real_embedding_end_to_end) with
    FINBOT_TURN_VECTORS=1: the synthetic turns are stored by ``turn_vectors.backfill`` and found by ``turn_memory.find`` through the real
    ``turn_vectors.rank`` (storage, owner/bot scope, cosine floor).  Positives (hit@1/3/5, MRR) and negatives (false matches) are reported
    separately; any scope breach fails, and so does a gold hit@5 below 90%.  The synthetic rows are removed with their test conversations.
    It sends only synthetic text to the embedding service.

The model key is read the way the app does (``recall_vectors``); the key and the response body are never printed.
"""
import argparse
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

KS = (1, 3, 5)

# --- pure helpers (also used by tests/test_memory_benchmark.py) ---------------------------------------------------------------------


def first_rank(gold, ranked) -> int | None:
    """1-based position of the first item of ``ranked`` that is in ``gold``; None when none is."""
    wanted = set(gold)
    for position, item in enumerate(ranked, start=1):
        if item in wanted:
            return position
    return None


def hit_rates(ranks, ks=KS) -> dict:
    """``ranks`` is one first_rank per query (None: not found).  Returns n, hit@k for each k, and the mean reciprocal rank."""
    n = len(ranks)
    out = {"n": n}
    for k in ks:
        out[f"hit@{k}"] = (sum(1 for r in ranks if r is not None and r <= k) / n) if n else 0.0
    out["mrr"] = (sum(1 / r for r in ranks if r) / n) if n else 0.0
    return out


def percentile(values, pct: float) -> float:
    """Nearest-rank percentile (pct in 0..100); 0.0 for no values."""
    ordered = sorted(values)
    if not ordered:
        return 0.0
    return ordered[max(0, math.ceil(pct / 100 * len(ordered)) - 1)]


def cosine(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


def format_rates(rates: dict) -> str:
    return f"n={rates['n']} " + " ".join(f"hit@{k}={rates[f'hit@{k}']:.2f}" for k in KS) + f" mrr={rates['mrr']:.2f}"


# --- synthetic pure-model data set --------------------------------------------------------------------------------------------------
# Each query is a paraphrase of exactly one document and shares no three-character run with it (checked by the tests).
# Labels were written independently of any model score.

DOCS = {
    "cash": "远山科技的自由现金流这个季度转负了。主要是备货占用了营运资金，同时厂房扩建的支出集中在本季度。",
    "debt": "澄海能源的有息负债占总资产的四成，一年内到期的借款需要重点盯着。",
    "payout": "东禾消费公布的现金分红占净利润的比例为百分之五十。",
    "tender": "北辰医药多个核心品种进入国家集中采购，价格可能被压低一半以上。",
    "fab": "启明半导体的产线基本满负荷运转，订单排到了明年二季度。",
    "fx": "远山科技境外销售约占三成，汇率波动会影响报表利润。",
    "duration": "鲸落资产组合平均久期七年，利率上行时回撤会放大。",
    "buyback": "靛蓝回购条款约定三年内按面值九五折回购。",
    "capex": "澄海能源把资本开支指引下调了百分之八，主要是海上项目延后。",
    "inventory": "东禾消费的经销商库存约一个半月，渠道压力不大。",
    "rd": "北辰医药的研发费用占收入一成五，新药管线在三期临床。",
    "customer": "启明半导体前五大客户占收入六成，客户集中度偏高。",
}
PAIRS = [  # (query, gold doc id)
    ("为啥最近一期公司手里能自由支配的钱变成净流出", "cash"),
    ("这家油气企业欠银行的钱会不会还不上", "debt"),
    ("这家食品饮料公司回报投资者的力度怎么样", "payout"),
    ("药品被官方统一压价后利润会缩水吗", "tender"),
    ("芯片制造商现在忙不忙订单够不够", "fab"),
    ("外币升值贬值对这家公司业绩有何冲击", "fx"),
    ("债券组合对加息有多敏感", "duration"),
    ("约定好将来按什么价钱把股份买回去", "buyback"),
    ("这家能源企业今年打算少花多少钱建设", "capex"),
    ("卖货的中间商手里压了多久的货", "inventory"),
    ("新药开发花的钱占营业额多少", "rd"),
    ("这家芯片公司是不是过度依赖几个大买家", "customer"),
]
ABSENT = ["玄武岩期货交割仓单", "冰岛旅行签证办理", "红烧排骨焖煮火候", "世界杯决赛点球大战", "阳台月季修剪时间"]


def run_model(embed=None) -> dict:
    """PURE MODEL RETRIEVAL.  Returns the metrics (and prints nothing); ``embed`` defaults to ``recall_vectors.embed``."""
    from app import recall_vectors
    embed = embed or recall_vectors.embed
    ids = list(DOCS)
    texts = [recall_vectors.row_text("", DOCS[i]) for i in ids] + [q for q, _ in PAIRS] + ABSENT
    vectors = []
    for start in range(0, len(texts), recall_vectors.BATCH):
        vectors += embed(texts[start:start + recall_vectors.BATCH])
    docs, queries = vectors[:len(ids)], vectors[len(ids):]
    ranks, gold_cosines = [], []
    for (query, gold), vector in zip(PAIRS, queries):
        scored = sorted(((cosine(vector, d), i) for d, i in zip(docs, ids)), reverse=True)
        ranks.append(first_rank([gold], [i for _, i in scored]))
        gold_cosines.append(next(c for c, i in scored if i == gold))
    absent_peaks = [max(cosine(v, d) for d in docs) for v in queries[len(PAIRS):]]
    floor = recall_vectors.FLOOR
    return {"rates": hit_rates(ranks), "floor": floor, "docs": len(ids),
            "gold_below_floor": sum(1 for c in gold_cosines if c < floor), "gold_cosines": gold_cosines,
            "absent_n": len(absent_peaks), "absent_peaks": absent_peaks,
            "absent_false": sum(1 for c in absent_peaks if c >= floor)}


def print_model(result: dict) -> None:
    print("== PURE MODEL RETRIEVAL (embedding model only: no database, no word search, no scope; synthetic data) ==")
    print(f"paraphrase queries over {result['docs']} documents: {format_rates(result['rates'])}")
    print(f"gold cosine min/median/max: {min(result['gold_cosines']):.2f}/{percentile(result['gold_cosines'], 50):.2f}/"
          f"{max(result['gold_cosines']):.2f}; below FLOOR {result['floor']}: {result['gold_below_floor']} of {result['rates']['n']}")
    print(f"absent queries: {result['absent_n']}; peak cosine max {max(result['absent_peaks']):.2f}; "
          f"false matches at FLOOR: {result['absent_false']}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--model", action="store_true", help="pure model retrieval on synthetic pairs (calls the embedding API)")
    parser.add_argument("--end-to-end", action="store_true", help="run the pytest end-to-end benchmark (backfill, find, rank) with real embeddings")
    args = parser.parse_args(argv)
    print(f"synthetic data: {len(DOCS)} documents, {len(PAIRS)} paraphrase queries, {len(ABSENT)} absent queries")
    if args.model:
        try:
            print_model(run_model())
        except Exception as exc:  # noqa: BLE001 - only the error type is shown, never its message
            print(f"embedding failed: {type(exc).__name__}")
            return 2
    if args.end_to_end:
        from sqlalchemy.engine import make_url
        url = os.getenv("TEST_DATABASE_URL", "postgresql+psycopg://market_evidence:market_evidence_dev@localhost:55432/test_market_evidence")
        if not (make_url(url).database or "").startswith("test_"):
            print("Refusing: TEST_DATABASE_URL must name a test_* database")
            return 2
        os.environ["TEST_DATABASE_URL"] = url
        os.environ["FINBOT_MEMORY_BENCH_REAL_EMBED"] = "1"
        import pytest
        print("== END-TO-END (turn_vectors.backfill + turn_memory.find on a disposable PostgreSQL; real embeddings) ==")
        return int(pytest.main(["-q", "-s", "tests/test_memory_benchmark.py", "-k", "real_embedding or zz_report"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
