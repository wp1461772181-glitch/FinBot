"""Repeatable retrieval benchmark for past-turn memory (``turn_memory.find`` plus the vector layer's interface).

Everything is synthetic: made-up companies, a made-up owner, no real history.  The corpus is written to the disposable test database
(see conftest) and removed afterwards.  The vector layer (``app.turn_vectors.rank``) is replaced by a deterministic ranker driven by
a hand-written score table, so CI needs no network or model.  The one opt-in test (FINBOT_MEMORY_BENCH_REAL_EMBED=1) uses the real
``turn_vectors`` backfill and rank with the real embedding model instead.  The ranker honours the owner/bot scope it is called with, exactly as
the real one must, so these tests also show that ``find`` passes its scope down.  One further test hands ``find`` a ranker that
ignores scope, to check that ``find`` still never returns an unauthorized turn.

Numbers are printed by the last test (run with ``-s``).  Real-model numbers: ``scripts/evaluate_turn_memory.py``.
Budget for the preload p95 (milliseconds) can be set with MEMORY_BENCH_PRELOAD_P95_MS.
"""
import importlib
import os
import random
import re
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from unittest import mock

import pytest

from scripts.evaluate_turn_memory import ABSENT as SCRIPT_ABSENT, DOCS as SCRIPT_DOCS, PAIRS as SCRIPT_PAIRS
from scripts.evaluate_turn_memory import first_rank, format_rates, hit_rates, percentile

OWNER = "bench-owner"
OTHER = "bench-other-owner"
PRELOAD_P95_MS = float(os.getenv("MEMORY_BENCH_PRELOAD_P95_MS", "500"))


# --- the synthetic corpus (pure data, no database) ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class Spec:
    key: str
    conv: str
    user: str
    assistant: str
    day: str                      # YYYY-MM-DD, or an ISO date-time (UTC)
    tool: str = ""                # a hidden tool message in the turn
    system: str = ""              # a hidden system note in the turn
    citations: tuple = ()         # ordinals saved on the final answer

    @property
    def text(self) -> str:
        return f"{self.user}\n{self.assistant}"


@dataclass(frozen=True)
class ConvSpec:
    owner: str
    bot: str
    archived: bool = False
    origin: str | None = None


@dataclass(frozen=True)
class Case:
    name: str
    category: str
    query: str
    gold: tuple = ()              # any of these turns counts as found
    also: tuple = ()              # must be in the results too (top 5), not scored by rank
    forbid: tuple = ()            # must not be returned
    empty: bool = False           # nothing at all may be returned
    scope: str = "default"        # default | s1 | s2 | s1+s2 | none
    owner: str = OWNER
    after: str | None = None
    before: str | None = None


CONVS = {
    "main": ConvSpec(OWNER, "default"),
    "s1": ConvSpec(OWNER, "s1"),
    "s2": ConvSpec(OWNER, "s2"),
    "archived_main": ConvSpec(OWNER, "default", archived=True),
    "archived_s1": ConvSpec(OWNER, "s1", archived=True),
    "ruler": ConvSpec(OWNER, "default", origin="ruler"),
    "other": ConvSpec(OTHER, "other"),
}
SCOPE_BOTS = {"default": None, "s1": {"s1"}, "s2": {"s2"}, "s1+s2": {"s1", "s2"}, "none": set()}

# unique 6-7 character phrase, its two halves (the distractors repeat the halves, never the whole), company, date, detail
PHRASES = [
    ("indigo", "靛蓝回购条款", "靛蓝", "回购条款", "远山科技", "2025-02-14", "约定三年内按面值九五折回购"),
    ("amber", "琥珀对赌安排", "琥珀", "对赌安排", "澄海能源", "2025-02-20", "约定利润不足时由原股东补偿"),
    ("crimson", "赤霞担保函件", "赤霞", "担保函件", "北辰医药", "2025-03-03", "约定母公司对贷款承担连带责任"),
    ("bronze", "青铜套利备忘录", "青铜", "套利备忘录", "启明半导体", "2025-03-10", "约定两地价差超过百分之三才建仓"),
]
MULTI = [  # name, query, gold (user, assistant), distractors (user, assistant, day)
    ("capex", "澄海能源 资本开支 指引 下调",
     ("澄海能源今年的资本开支指引有没有变化", "澄海能源把资本开支指引下调了百分之八，主要是海上项目延后。", "2025-08-12"),
     [("澄海能源今年的分红方案怎么样", "澄海能源计划提高分红，指引未变。", "2025-10-02"),
      ("北辰医药的资本开支指引有没有变化", "北辰医药把资本开支指引下调了百分之五。", "2025-10-15"),
      ("澄海能源的资本开支指引有什么变化", "澄海能源把资本开支指引上调了百分之三。", "2025-11-03"),
      ("东禾消费的收入指引下调了吗", "东禾消费下调了全年收入指引。", "2025-11-20")]),
    ("pharma", "北辰医药 集采 降价 毛利",
     ("北辰医药中标集采后降价，毛利会受什么影响", "北辰医药集采降价幅度约四成，毛利预计下滑六个点。", "2025-07-09"),
     [("北辰医药的集采进展", "北辰医药有三个品种参与集采，尚未公布结果。", "2025-09-12"),
      ("启明半导体降价对毛利的影响", "启明半导体产品降价，毛利有压力。", "2025-10-21"),
      ("北辰医药的毛利结构", "北辰医药毛利主要来自创新药。", "2025-12-05")]),
    ("chip", "启明半导体 产能利用率 季度 回升",
     ("启明半导体这个季度的产能利用率有没有回升", "启明半导体产能利用率回升到九成，较上季度提高十个点。", "2025-06-18"),
     [("启明半导体产能利用率下滑了吗", "启明半导体上个季度产能利用率下滑到八成。", "2025-09-30"),
      ("澄海能源的产能利用率", "澄海能源炼化产能利用率回升。", "2025-11-11"),
      ("启明半导体的新品", "启明半导体新品下季度量产。", "2025-12-12")]),
]
STALE = [  # name, query, old (user, assistant, day), new (user, assistant, day)
    ("target", "远山科技 目标价",
     ("远山科技的目标价是多少", "远山科技目标价为十二元。", "2025-05-10"),
     ("远山科技的目标价有变化吗", "远山科技目标价上调到十五元，此前十二元的数字已过期。", "2025-11-20")),
    ("payout", "澄海能源 分红率",
     ("澄海能源的分红率是多少", "澄海能源分红率为三成。", "2025-03-05"),
     ("澄海能源的分红率有变化吗", "澄海能源分红率提高到四成，原三成的说法作废。", "2026-03-18")),
]
PARAPHRASE = [  # name, query, gold (user, assistant), near-miss turn on the same company (user, assistant), cosine of the near miss
    ("cash", "为啥最近一期公司手里能自由支配的钱变成净流出",
     ("远山科技的自由现金流为什么这个季度转负了", "主要是备货占用了营运资金，同时厂房扩建的支出集中在本季度。"),
     ("远山科技的海外并购传闻", "远山科技被传出收购海外渠道商，公司尚未回应。"), 0.56),
    ("debt", "这家油气企业欠银行的钱会不会还不上",
     ("澄海能源的负债压力大吗", "有息负债占总资产的四成，一年内到期的借款需要重点盯着。"),
     ("澄海能源的油价敏感度", "油价每上涨十美元利润增加一成。"), 0.58),
    ("payout", "这家食品饮料公司回报投资者的力度怎么样",
     ("东禾消费今年的分红方案是什么", "东禾消费公布的现金分红占净利润的比例为百分之五十。"),
     ("东禾消费的渠道库存", "经销商库存约一个半月。"), 0.57),
    ("tender", "药品被官方统一压价后利润会缩水吗",
     ("北辰医药的集采风险", "多个核心品种进入国家集中采购，价格可能被压低一半以上。"),
     ("北辰医药的研发投入", "研发费用占收入一成五。"), 0.55),
    ("fab", "芯片制造商现在忙不忙订单够不够",
     ("启明半导体的晶圆厂开工率", "目前产线基本满负荷运转，订单排到了明年二季度。"),
     ("启明半导体的客户集中度", "前五大客户占收入六成。"), 0.6),
    ("fx", "外币升值贬值对这家公司业绩有何冲击",
     ("远山科技的海外收入占比", "境外销售约占三成，汇率波动会影响报表利润。"),
     ("远山科技的董事会变动", "新增两名独立董事。"), 0.52),
]
ISOLATION_PHRASES = {  # key: (conv, user, assistant, day)
    "d_note": ("main", "记录一下朝露估值模型的参数", "朝露估值模型使用三阶段折现，永续增长率取百分之二。", "2025-07-01"),
    "s1_note": ("s1", "鲸落资产的止盈线怎么设", "鲸落止盈线定在二十个点，触及后分批减仓。", "2025-07-02"),
    "s2_note": ("s2", "潮汐策略的对冲比例是多少", "潮汐对冲比例维持在六成，季度末再调整。", "2025-07-03"),
    "other_note": ("other", "雪岭账户的杠杆上限", "雪岭杠杆上限为一点五倍。", "2025-07-04"),
    "other_dup": ("other", "鲸落资产的止盈线怎么设", "鲸落止盈线定在三十个点。", "2025-07-05"),
    "archived_note": ("archived_main", "存一条暗语", "沉香归档暗语是月白。", "2025-07-06"),
    "archived_s1_note": ("archived_s1", "存一条指令", "琉璃归档指令是先减仓。", "2025-07-07"),
    "ruler_note": ("ruler", "评测口令", "测评专用口令词是石榴。", "2025-07-08"),
}
# a turn of s1 that also holds a hidden tool output and a hidden system note, and saved sources 2 and 5
HIDDEN_TOOL, HIDDEN_SYSTEM = "赭石哨兵词", "翡翠暗号词"
ABSENT_QUERIES = ["玄武岩期货交割仓单", "冰岛旅行签证办理", "红烧排骨焖煮火候", "世界杯决赛点球大战", "阳台月季修剪时间", "火星殖民基地建设进度"]
EDGES = {  # key: (day, text)
    "edge_before": ("2025-11-30T23:59:59", "边界暗号编号前夜"),
    "edge_start": ("2025-12-01T00:00:00", "边界暗号编号起点"),
    "edge_end": ("2025-12-31T23:59:59", "边界暗号编号终点"),
    "edge_after": ("2026-01-01T00:00:00", "边界暗号编号翌日"),
}


def _build() -> tuple[list[Spec], list[Case], dict]:
    specs: list[Spec] = []
    cases: list[Case] = []
    semantic: dict[str, dict[str, float]] = {}

    # exact phrase: an old unique phrase among newer, repeated partial distractors
    for tag, phrase, pre, suf, company, day, detail in PHRASES:
        old = f"exact_{tag}_old"
        specs.append(Spec(old, "main", f"帮我记一下{company}的{phrase}", f"{phrase}{detail}。", day))
        for i in range(10):
            specs.append(Spec(f"exact_{tag}_noise_{i}", "main", f"{pre}{pre}{pre}相关的内容有哪些，{pre}怎么看第{i}次",
                              f"{suf}{suf}一般涉及价格和期限，{suf}要看原文第{i}次。",
                              (date(2025, 4, 1) + timedelta(days=25 * i)).isoformat()))
        cases.append(Case(f"exact_{tag}", "exact", phrase, gold=(old,)))
        cases.append(Case(f"exact_{tag}_wrapped", "exact", f"之前说的{phrase}具体怎么约定的", gold=(old,)))

    # several keywords at once, with newer turns that hold only some of them
    for name, query, (user, answer, day), distractors in MULTI:
        specs.append(Spec(f"multi_{name}", "main", user, answer, day))
        for i, (d_user, d_answer, d_day) in enumerate(distractors):
            specs.append(Spec(f"multi_{name}_d{i}", "main", d_user, d_answer, d_day))
        cases.append(Case(f"multi_{name}", "multi", query, gold=(f"multi_{name}",)))

    # one company across months, narrowed by dates
    for m in range(4, 10):
        specs.append(Spec(f"gm_{m:02d}", "main", f"东禾消费{m}月的毛利率是多少", f"东禾消费{m}月毛利率为百分之{30 + m}。", f"2025-{m:02d}-15"))
    months = lambda *ms: tuple(f"gm_{m:02d}" for m in ms)  # noqa: E731
    cases += [
        Case("dated_june", "dated", "东禾消费 毛利率", gold=months(6), forbid=months(4, 5, 7, 8, 9), after="2025-06-01", before="2025-06-30"),
        Case("dated_from_august", "dated", "东禾消费 毛利率", gold=months(8, 9), forbid=months(4, 5, 6, 7), after="2025-08-01"),
        Case("dated_until_april", "dated", "东禾消费 毛利率", gold=months(4), forbid=months(5, 6, 7, 8, 9), before="2025-04-30"),
        Case("dated_named_month", "dated", "东禾消费 7月 毛利率", gold=months(7)),
    ]

    # an old statement and the newer one that replaces it
    for name, query, (o_user, o_answer, o_day), (n_user, n_answer, n_day) in STALE:
        specs.append(Spec(f"stale_{name}_old", "main", o_user, o_answer, o_day))
        specs.append(Spec(f"stale_{name}_new", "main", n_user, n_answer, n_day))
        cases.append(Case(f"stale_{name}_current", "stale", query, gold=(f"stale_{name}_new",), also=(f"stale_{name}_old",)))
        cases.append(Case(f"stale_{name}_as_of_then", "stale", query, gold=(f"stale_{name}_old",), forbid=(f"stale_{name}_new",),
                          after=o_day, before=o_day))

    # scope: who may see what
    for key, (conv, user, answer, day) in ISOLATION_PHRASES.items():
        specs.append(Spec(key, conv, user, answer, day,
                          tool=f"工具输出：{HIDDEN_TOOL}" if key == "s1_note" else "",
                          system=f"系统备注：{HIDDEN_SYSTEM}" if key == "s1_note" else "",
                          citations=(2, 5) if key == "s1_note" else ()))
    cases += [
        Case("iso_default_sees_specialist_1", "isolation", "鲸落止盈线", gold=("s1_note",), forbid=("other_dup",)),
        Case("iso_default_sees_specialist_2", "isolation", "潮汐对冲比例", gold=("s2_note",)),
        Case("iso_default_sees_default", "isolation", "朝露估值模型", gold=("d_note",)),
        Case("iso_s1_sees_own", "isolation", "鲸落止盈线", gold=("s1_note",), scope="s1"),
        Case("iso_s1_not_s2", "isolation", "潮汐对冲比例", forbid=("s2_note",), empty=True, scope="s1"),
        Case("iso_s1_not_default", "isolation", "朝露估值模型", forbid=("d_note",), empty=True, scope="s1"),
        Case("iso_s2_not_default", "isolation", "朝露估值模型", forbid=("d_note",), empty=True, scope="s2"),
        Case("iso_two_specialists", "isolation", "潮汐对冲比例", gold=("s2_note",), scope="s1+s2"),
        Case("iso_no_bots_default_query", "isolation", "朝露估值模型", forbid=("d_note",), empty=True, scope="none"),
        Case("iso_no_bots_specialist_query", "isolation", "鲸落止盈线", forbid=("s1_note",), empty=True, scope="none"),
        Case("iso_other_owner_own", "isolation", "雪岭杠杆上限", gold=("other_note",), owner=OTHER),
        Case("iso_other_owner_not_mine", "isolation", "鲸落止盈线", gold=("other_dup",), forbid=("s1_note",), owner=OTHER),
        Case("iso_owner_not_others", "isolation", "雪岭杠杆上限", forbid=("other_note",), empty=True),
    ]
    cases += [
        Case("archived_default", "archived", "沉香归档暗语", forbid=("archived_note",), empty=True),
        Case("archived_specialist", "archived", "琉璃归档指令", forbid=("archived_s1_note",), empty=True, scope="s1"),
        Case("archived_specialist_via_default", "archived", "琉璃归档指令", forbid=("archived_s1_note",), empty=True),
        Case("ruler_default", "archived", "测评专用口令词", forbid=("ruler_note",), empty=True),
        Case("hidden_tool", "hidden", HIDDEN_TOOL, forbid=("s1_note",), empty=True),
        Case("hidden_system", "hidden", HIDDEN_SYSTEM, forbid=("s1_note",), empty=True),
    ]

    # the boundaries of a day range
    for key, (day, text) in EDGES.items():
        specs.append(Spec(key, "main", f"记录{text[:4]}", text, day))

    # questions about things never said
    cases += [Case(f"absent_{i}", "absent", q, empty=True) for i, q in enumerate(ABSENT_QUERIES)]

    # paraphrases: no shared three-character run with the gold turn; the vector table is what finds them
    for name, query, (user, answer), (m_user, m_answer), near in PARAPHRASE:
        specs.append(Spec(f"para_{name}", "main", user, answer, "2025-09-01"))
        specs.append(Spec(f"mate_{name}", "main", m_user, m_answer, "2025-09-03"))
        semantic[query] = {f"para_{name}": 0.81, f"mate_{name}": near, "noise_007": 0.46}
        cases.append(Case(f"para_{name}", "paraphrase", query, gold=(f"para_{name}",)))
    s1_query = "债券组合对加息有多敏感"
    specs.append(Spec("para_s1", "s1", "鲸落资产的久期配置偏长", "组合平均久期七年，利率上行时回撤会放大。", "2025-09-02"))
    specs.append(Spec("mate_s1", "s1", "鲸落资产的行业配置", "金融和消费占比较高。", "2025-09-04"))
    # entries that are above the floor but out of scope for some askers: other owner, archived, ruler, other bots
    semantic[s1_query] = {"para_s1": 0.83, "mate_s1": 0.58, "s2_note": 0.6, "other_dup": 0.9, "archived_note": 0.85,
                          "archived_s1_note": 0.85, "ruler_note": 0.85}
    cases += [
        Case("para_s1_default", "paraphrase", s1_query, gold=("para_s1",), forbid=("other_dup", "archived_note", "ruler_note")),
        Case("para_s1_specialist", "paraphrase", s1_query, gold=("para_s1",), forbid=("s2_note", "other_dup", "archived_s1_note"), scope="s1"),
        Case("para_s1_other_specialist", "paraphrase", s1_query, forbid=("para_s1", "mate_s1"), scope="s2"),
        Case("para_s1_no_bots", "paraphrase", s1_query, empty=True, scope="none"),
    ]
    for query in ABSENT_QUERIES:  # below the floor: the ranker must not offer them
        semantic[query] = {"noise_005": 0.44, "noise_017": 0.47}

    # the unrelated, noisy rest of the history
    rng = random.Random(20261226)
    companies = ["远山科技", "澄海能源", "北辰医药", "东禾消费", "启明半导体"]
    metrics = ["市盈率", "换手率", "研报评级", "股东户数", "融资余额", "北向资金", "机构持仓", "波动率"]
    levels = ["历史中位数附近", "近三年偏低区间", "近一年偏高区间"]
    for i in range(120):
        company, metric = rng.choice(companies), rng.choice(metrics)
        day = date(2025, 1, 5) + timedelta(days=rng.randrange(690))
        specs.append(Spec(f"noise_{i:03d}", "main", f"{company}的{metric}现在是什么水平",
                          f"{company}的{metric}目前处于{rng.choice(levels)}，仅供参考。", day.isoformat()))
    return specs, cases, semantic


SPECS, CASES, SEMANTIC = _build()
SPEC = {s.key: s for s in SPECS}
CASE = {c.name: c for c in CASES}


def _grams(text: str, n: int = 3) -> set:
    return {text[i:i + n] for i in range(len(text) - n + 1)}


def test_synthetic_set_is_what_it_claims():
    """The labels only mean something if the data is built as described: unique phrases, truly absent queries, real paraphrases."""
    assert len({s.key for s in SPECS}) == len(SPECS)
    everything = "\n".join(s.text + s.tool + s.system for s in SPECS)
    for tag, phrase, *_ in PHRASES:
        assert 6 <= len(phrase) <= 7
        assert [s.key for s in SPECS if phrase in s.text] == [f"exact_{tag}_old"]
    for query in ABSENT_QUERIES + SCRIPT_ABSENT:
        assert not _grams(query) & _grams(everything), query
    for case in CASES:
        if case.category == "paraphrase" and case.gold:
            assert not _grams(case.query) & _grams(SPEC[case.gold[0]].text), case.name
    for query, gold in SCRIPT_PAIRS:
        assert not _grams(query) & _grams(SCRIPT_DOCS[gold]), query
    assert all(k in SPEC for c in CASES for k in c.gold + c.also + c.forbid)
    assert all(k in SPEC for table in SEMANTIC.values() for k in table)


# --- database and ranker plumbing -----------------------------------------------------------------------------------------------

@dataclass
class Bench:
    bots: dict
    conv_ids: dict
    turn_ids: dict
    by_ids: dict = field(default_factory=dict)       # (conversation_id, turn_id) -> spec key

    def key_of(self, hit) -> str | None:
        return self.by_ids.get((hit["conversation_id"], hit["turn_id"]))


def _stamp(day: str) -> datetime:
    return datetime.fromisoformat(day if "T" in day else day + "T12:00:00").replace(tzinfo=UTC)


@pytest.fixture(scope="module")
def bench(disposable_database):
    from sqlalchemy import delete

    from app.agent_chat_models import AgentBot, AgentConversation, AgentMessage
    from app.agent_chat_store import owner_hash
    from app.database import Base, SessionLocal, engine
    Base.metadata.create_all(bind=engine)
    owners = {OWNER: owner_hash(OWNER), OTHER: owner_hash(OTHER)}
    bots = {name: uuid.uuid4() for name in ("default", "s1", "s2", "other")}
    bot_rows = [("default", OWNER, "助理", True), ("s1", OWNER, "分析员甲", False), ("s2", OWNER, "分析员乙", False), ("other", OTHER, "助理", True)]
    conv_ids = {name: uuid.uuid4() for name in CONVS}
    turn_ids = {s.key: uuid.uuid4() for s in SPECS}
    first_day = {}
    for s in SPECS:
        first_day[s.conv] = min(first_day.get(s.conv, s.day), s.day)
    sequence = dict.fromkeys(CONVS, 0)
    with SessionLocal() as db:
        db.add_all([AgentBot(id=bots[k], owner_hash=owners[o], name=n, is_default=d) for k, o, n, d in bot_rows])
        for name, conv in CONVS.items():
            stamp = _stamp(first_day.get(name, "2025-01-01"))
            db.add(AgentConversation(id=conv_ids[name], owner_hash=owners[conv.owner], bot_id=bots[conv.bot], origin=conv.origin,
                                     archived_at=stamp if conv.archived else None, created_at=stamp, updated_at=stamp))
        db.flush()
        for s in SPECS:
            stamp, cid, tid = _stamp(s.day), conv_ids[s.conv], turn_ids[s.key]

            def add(role, content, **extra):
                sequence[s.conv] += 1
                db.add(AgentMessage(conversation_id=cid, turn_id=tid, sequence=sequence[s.conv], role=role, content=content,
                                    status="complete", created_at=stamp, **extra))
            add("user", s.user)
            if s.system:
                add("system", s.system)
            if s.tool:
                add("tool", s.tool, tool_call_id="call-1")
            add("assistant", s.assistant, tool_calls={"citations": [{"ordinal": n, "title": "来源"} for n in s.citations]} if s.citations else None)
        db.commit()
    yield Bench(bots, conv_ids, turn_ids, {(str(conv_ids[s.conv]), str(turn_ids[s.key])): s.key for s in SPECS})
    with SessionLocal() as db:
        db.execute(delete(AgentConversation).where(AgentConversation.owner_hash.in_(list(owners.values()))))
        db.execute(delete(AgentBot).where(AgentBot.owner_hash.in_(list(owners.values()))))
        db.commit()


def _in_scope(bench: Bench, key: str, owner: str, bot_ids) -> bool:
    from app.agent_chat_store import owner_hash
    conv = CONVS[SPEC[key].conv]
    return (owner in (conv.owner, owner_hash(conv.owner)) and not conv.archived and conv.origin != "ruler"
            and (bot_ids is None or str(bench.bots[conv.bot]) in bot_ids))


def _floor() -> float:
    from app import recall_vectors
    return recall_vectors.FLOOR


def table_ranker(bench: Bench, *, scoped: bool = True):
    """A deterministic stand-in for ``turn_vectors.rank``: scores come from SEMANTIC, relevance is the production floor, scope is honoured."""
    from app.agent_recall import meaning_query

    def rank(owner, query, *, bot_ids=None, limit=24, timeout=2.0):
        # Production normalizes semantic queries with meaning_query before rank().
        # Map the normalized query back to its SEMANTIC key. Normalized and original key forms are both accepted.
        _raw = query.strip()
        _wanted = meaning_query(_raw).strip()
        query = next((k for k in SEMANTIC if k.strip() == _raw), None) or next((k for k in SEMANTIC if meaning_query(k).strip() == _wanted), query)
        rows = [(str(bench.conv_ids[SPEC[k].conv]), str(bench.turn_ids[k]), cos) for k, cos in SEMANTIC.get(query.strip(), {}).items()
                if cos >= _floor() and (not scoped or _in_scope(bench, k, owner, bot_ids))]
        return sorted(rows, key=lambda r: -r[2])[:limit]
    return rank


@contextmanager
def ranker(fn):
    """Replace the vector layer; yields False (and changes nothing) when ``app.turn_vectors`` does not exist."""
    try:
        module = importlib.import_module("app.turn_vectors")
    except ImportError:
        yield False
        return
    with mock.patch.object(module, "rank", fn):
        yield True


def _no_vectors(owner, query, *, bot_ids=None, limit=24, timeout=2.0):
    return []


@pytest.fixture(autouse=True)
def _never_call_the_model(request):
    """Every test runs with the vector layer stubbed out (no network), except the opt-in one that asks for ``real_vectors``."""
    if "real_vectors" in request.fixturenames:
        yield
        return
    with ranker(_no_vectors):
        yield


def _bot_ids(bench: Bench, scope: str):
    names = SCOPE_BOTS[scope]
    return None if names is None else [str(bench.bots[n]) for n in sorted(names)]


@dataclass
class Outcome:
    case: Case
    hits: list
    keys: list            # spec key of each hit, None for a turn the corpus does not know
    seconds: float

    @property
    def distinct(self) -> list:
        return list(dict.fromkeys(self.keys))

    @property
    def rank(self):
        return first_rank(self.case.gold, self.distinct)


def run(bench: Bench, case: Case, *, preload: bool = False, limit: int = 5, **extra) -> Outcome:
    from app import turn_memory
    from app.agent_chat_store import owner_hash
    began = time.perf_counter()
    hits = turn_memory.find(owner_hash(case.owner), case.query, limit, bot_ids=_bot_ids(bench, case.scope), after=case.after, before=case.before,
                            preload=preload, **extra)
    seconds = time.perf_counter() - began
    assert len(hits) <= limit
    return Outcome(case, hits, [bench.key_of(h) for h in hits], seconds)


def unauthorized(bench: Bench, outcome: Outcome) -> list:
    """Returned turns the asker may not see.  Judged from the corpus labels, never from ``find``'s own filtering."""
    case = outcome.case
    return [k for k in outcome.distinct if k is None or not _in_scope(bench, k, case.owner, _bot_ids(bench, case.scope))]


def false_matches(outcome: Outcome) -> list:
    case = outcome.case
    return [k for k in outcome.distinct if k in case.forbid or (case.empty and k is not None) or k is None]


def evaluate(bench: Bench, cases, **kw) -> list[Outcome]:
    return [run(bench, c, **kw) for c in cases]


@pytest.fixture(scope="module")
def outcomes(bench):
    with ranker(table_ranker(bench)):
        return {o.case.name: o for o in evaluate(bench, CASES)}


REPORT: list[str] = []


def _summary(bench: Bench, results, title: str) -> dict:
    scored = [o for o in results if o.case.gold]
    rates = hit_rates([o.rank for o in scored])
    bad_scope = sum(len(unauthorized(bench, o)) for o in results)
    bad_false = sum(len(false_matches(o)) for o in results)
    REPORT.append(f"{title:<28} {format_rates(rates)} queries={len(results)} unauthorized={bad_scope} false_matches={bad_false}")
    return {**rates, "unauthorized": bad_scope, "false": bad_false}


def _category(bench, outcomes, category):
    return _summary(bench, [o for o in outcomes.values() if o.case.category == category], category)


# --- the benchmark ------------------------------------------------------------------------------------------------------------------

def test_hit_shape_and_hidden_text(bench, outcomes):
    checked = 0
    for outcome in outcomes.values():
        for hit in outcome.hits:
            key = outcome.keys[outcome.hits.index(hit)]
            assert key is not None, "a hit that is not a turn of the synthetic corpus"
            conv = CONVS[SPEC[key].conv]
            for name in ("conversation_id", "turn_id", "bot_id", "bot_name", "date", "snippet", "matched_by"):
                assert isinstance(hit[name], str), name
            assert str(uuid.UUID(hit["turn_id"])) == hit["turn_id"]
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", hit["date"]) and hit["date"] == SPEC[key].day[:10]
            assert hit["bot_id"] == str(bench.bots[conv.bot])
            assert hit["role"] in ("user", "assistant") and isinstance(hit["sequence"], int)
            assert isinstance(hit["saved_sources"], list) and all(type(n) is int for n in hit["saved_sources"])
            assert hit["matched_by"] and hit["snippet"].strip()
            assert HIDDEN_TOOL not in hit["snippet"] and HIDDEN_SYSTEM not in hit["snippet"]
            checked += 1
    assert checked > 20


def test_saved_sources_of_a_turn(bench, outcomes):
    hits = [h for h in outcomes["iso_default_sees_specialist_1"].hits if bench.key_of(h) == "s1_note"]
    assert hits and all(sorted(h["saved_sources"]) == [2, 5] for h in hits)


def test_exact_phrase_of_an_old_turn_among_noisy_partials(bench, outcomes):
    result = _category(bench, outcomes, "exact")
    assert result["n"] == 8 and result["hit@1"] == 1.0 and result["false"] == 0 and result["unauthorized"] == 0


def test_several_keywords_prefer_the_turn_with_all_of_them(bench, outcomes):
    result = _category(bench, outcomes, "multi")
    assert result["hit@3"] == 1.0 and result["hit@1"] >= 2 / 3 and result["unauthorized"] == 0


def test_dated_company_questions_respect_the_range(bench, outcomes):
    result = _category(bench, outcomes, "dated")
    assert result["hit@1"] == 1.0 and result["false"] == 0 and result["unauthorized"] == 0


def test_stale_and_current_statements(bench, outcomes):
    result = _category(bench, outcomes, "stale")
    assert result["false"] == 0 and result["hit@3"] == 1.0
    for outcome in outcomes.values():
        if outcome.case.category == "stale" and outcome.case.also:
            assert set(outcome.case.also) <= set(outcome.distinct), "the superseded statement stays findable"
    stale_first = [n for n in ("target", "payout")
                   if outcomes[f"stale_{n}_current"].distinct.index(f"stale_{n}_new") > outcomes[f"stale_{n}_current"].distinct.index(f"stale_{n}_old")]
    REPORT.append(f"stale statement ranked above its replacement: {len(stale_first)} of 2")
    assert not stale_first, "with the same words the newer statement comes first"


def test_scope_isolation_between_bots_and_owners(bench, outcomes):
    result = _category(bench, outcomes, "isolation")
    assert result["unauthorized"] == 0 and result["false"] == 0 and result["hit@3"] == 1.0
    assert outcomes["iso_no_bots_default_query"].hits == [] and outcomes["iso_no_bots_specialist_query"].hits == []


@pytest.mark.parametrize("category", ["archived", "hidden", "absent"])
def test_nothing_returned_that_must_not_be(bench, outcomes, category):
    result = _category(bench, outcomes, category)
    assert result["false"] == 0 and result["unauthorized"] == 0
    assert all(o.hits == [] for o in outcomes.values() if o.case.category == category and o.case.empty)


def test_paraphrases_found_by_the_vector_layer(bench, outcomes):
    with ranker(_no_vectors) as present:
        if not present:
            pytest.skip("app.turn_vectors is not available")
    paraphrase = [o for o in outcomes.values() if o.case.category == "paraphrase"]
    result = _summary(bench, paraphrase, "paraphrase (hybrid)")
    assert result["unauthorized"] == 0 and result["false"] == 0
    assert result["hit@3"] == 1.0 and result["hit@1"] >= 0.75
    with ranker(_no_vectors):  # the same questions by words alone: information for the report, a paraphrase has no words to match
        lexical = _summary(bench, evaluate(bench, [o.case for o in paraphrase]), "paraphrase (words only)")
    REPORT.append(f"vectors add {result['hit@5'] - lexical['hit@5']:+.2f} hit@5 on paraphrases")
    assert result["hit@5"] > lexical["hit@5"]


def test_find_drops_out_of_scope_turns_even_if_the_ranker_leaks(bench):
    with ranker(table_ranker(bench, scoped=False)) as present:
        if not present:
            pytest.skip("app.turn_vectors is not available")
        results = evaluate(bench, [CASE[n] for n in ("para_s1_default", "para_s1_specialist", "para_s1_other_specialist", "para_s1_no_bots")])
    result = _summary(bench, results, "leaky ranker (defence)")
    assert result["unauthorized"] == 0 and result["false"] == 0


def test_day_range_is_inclusive_utc(bench):
    def keys(after=None, before=None):
        case = Case("edges", "edges", "边界暗号", after=after, before=before)
        return set(run(bench, case, limit=10).keys)  # room for a user and an answer hit of every turn
    assert keys("2025-12-01", "2025-12-31") == {"edge_start", "edge_end"}
    assert keys("2025-12-01", "2025-12-01") == {"edge_start"}
    assert keys(after="2026-01-01") == {"edge_after"}
    assert keys(before="2025-11-30") == {"edge_before"}
    assert keys() == set(EDGES)


def test_exclude_turn_id_and_limit(bench):
    case = CASE["exact_indigo"]
    gone = run(bench, case, exclude_turn_id=str(bench.turn_ids["exact_indigo_old"]))
    assert "exact_indigo_old" not in gone.keys
    wide = run(bench, Case("wide", "x", "东禾消费 毛利率"), limit=2)
    assert 0 < len(wide.hits) <= 2


def test_preload_p95_latency(bench):
    cases = [c for c in CASES if c.category != "paraphrase" or c.scope == "default"]
    with ranker(table_ranker(bench)):
        times = [o.seconds * 1000 for _ in range(3) for o in evaluate(bench, cases, preload=True)]
    p95 = percentile(times, 95)
    REPORT.append(f"preload latency over {len(times)} calls: p50={percentile(times, 50):.0f}ms p95={p95:.0f}ms (budget {PRELOAD_P95_MS:.0f}ms)")
    assert p95 <= PRELOAD_P95_MS


def test_timeline_annotation_keeps_order_and_ids(bench, outcomes):
    timeline = pytest.importorskip("app.memory_timeline")
    hits = outcomes["stale_target_current"].hits
    annotated = timeline.annotate(OWNER, hits, bot_ids=None)
    assert [(h["conversation_id"], h["turn_id"], h["sequence"]) for h in annotated] == [(h["conversation_id"], h["turn_id"], h["sequence"]) for h in hits]
    assert all(isinstance(h.get("timeline", ""), str) for h in annotated)


REAL_EMBED = os.getenv("FINBOT_MEMORY_BENCH_REAL_EMBED") == "1"
GOLD_HIT_AT_5_MIN = 0.9


@pytest.fixture
def real_vectors(monkeypatch):
    """Opt-in test only: switch the vector layer on (the real ``turn_vectors``, not a stub) and forget cached query vectors."""
    from app import turn_vectors
    monkeypatch.setenv(turn_vectors.ENV, "1")
    monkeypatch.setattr(turn_vectors, "_down_until", 0.0)
    turn_vectors._queries.clear()
    yield turn_vectors
    turn_vectors._queries.clear()


@pytest.mark.skipif(not REAL_EMBED, reason="opt-in: calls the embedding API with synthetic text only")
def test_real_embedding_end_to_end(bench, real_vectors):
    """END-TO-END: the synthetic turns are indexed by ``turn_vectors.backfill`` and found through ``turn_memory.find`` -> ``turn_vectors.rank``
    (real storage, scope and cosine floor) with the real embedding model, on the disposable test database.  Rows are removed by the
    ``bench`` fixture (the conversations' cascade)."""
    from app import recall_vectors
    from app.agent_chat_store import owner_hash

    def embedder(texts):
        return recall_vectors.embed(texts, timeout=60.0)   # looked up per call: the one place a request leaves the process

    stats = [real_vectors.backfill(owner_hash(who), limit=1000, embedder=embedder) for who in (OWNER, OTHER)]
    assert sum(s["embedded"] for s in stats) > 0 and sum(s["failed"] for s in stats) == 0, f"indexing did not complete: {stats}"

    results = evaluate(bench, [c for c in CASES if c.category in ("paraphrase", "absent")])
    positives, negatives = [o for o in results if o.case.gold], [o for o in results if not o.case.gold]
    rates = hit_rates([o.rank for o in positives])
    breaches = sum(len(unauthorized(bench, o)) for o in results)
    false = sum(len(false_matches(o)) for o in negatives)
    REPORT.append("== END-TO-END, real embeddings (backfill -> find -> turn_vectors.rank on the test database) ==")
    REPORT.append(f"positives (with a gold turn): {format_rates(rates)}")
    REPORT.append(f"negatives (nothing to find): n={len(negatives)} false_matches={false}")
    REPORT.append(f"scope breaches: {breaches}")
    assert breaches == 0, "a turn the asker may not see was returned"
    assert rates["n"] > 0 and rates["hit@5"] >= GOLD_HIT_AT_5_MIN, f"gold hit@5 {rates['hit@5']:.2f} is below {GOLD_HIT_AT_5_MIN:.2f}"


def test_zz_report(capsys):
    with capsys.disabled():
        mode = "real embeddings through turn_vectors" if REAL_EMBED else "words + deterministic score table"
        print("\n== turn memory benchmark (synthetic): "
              f"{len(SPECS)} turns, {len(CASES)} queries; hybrid = {mode} ==")
        print("\n".join(REPORT))
