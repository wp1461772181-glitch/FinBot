"""today._topics keeps different companies and periods apart, and still drops repeats and light rewordings."""
from datetime import UTC, datetime, timedelta

from app.today import _topics

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def _rows(*questions, conversation="c1"):
    """Newest first, one turn each."""
    return [(conversation, f"t{i}", q, NOW - timedelta(minutes=i), "bot") for i, q in enumerate(questions)]


def _asked(rows):
    return [t[3] for t in _topics(rows)]


def test_six_symbols_with_one_template_stay_six():
    symbols = ["NVDA", "AMD", "TSLA", "AAPL", "MSFT", "GOOGL"]
    for template in ("帮我研究一下{}上一个季度的财报和毛利率", "{}最新业绩"):
        assert len(_asked(_rows(*[template.format(s) for s in symbols]))) == 6


def test_two_periods_of_one_company_stay_apart():
    assert len(_asked(_rows("帮我分析一下NVDA Q2的财报和毛利率", "帮我分析一下NVDA Q1的财报和毛利率"))) == 2
    assert len(_asked(_rows("帮我分析一下NVDA 2025年的财报和毛利率", "帮我分析一下NVDA 2024年的财报和毛利率"))) == 2
    assert len(_asked(_rows("帮我分析一下NVDA 二季度的财报和毛利率", "帮我分析一下NVDA 三季度的财报和毛利率"))) == 2


def test_chinese_company_names_stay_apart():
    assert len(_asked(_rows("帮我研究一下英伟达上一个季度的财报和毛利率",
                            "帮我研究一下苹果上一个季度的财报和毛利率",
                            "帮我研究一下微软上一个季度的财报和毛利率"))) == 3


def test_name_and_ticker_of_one_company_are_the_same_topic():
    assert len(_asked(_rows("帮我研究一下英伟达上一个季度的财报和毛利率", "帮我研究一下NVDA上一个季度的财报和毛利率"))) == 1


def test_exact_repeat_is_dropped():
    question = "帮我研究一下NVDA上一个季度的财报和毛利率"
    assert _asked(_rows(question, question)) == [question]


def test_light_rewording_is_dropped_and_newest_kept():
    newest = "帮我研究一下NVDA上一个季度的财报和毛利率吧"
    assert _asked(_rows(newest, "帮我研究一下NVDA上一个季度的财报和毛利率")) == [newest]


def test_order_and_conversations_are_kept():
    rows = [("c1", "t1", "帮我研究一下NVDA上一个季度的财报和毛利率", NOW, "bot"),
            ("c2", "t2", "帮我研究一下AMD上一个季度的财报和毛利率", NOW - timedelta(minutes=1), "bot"),
            ("c1", "t3", "帮我研究一下TSLA上一个季度的财报和毛利率", NOW - timedelta(minutes=2), "bot")]
    assert [(t[0], "NVDA" in t[3], "AMD" in t[3]) for t in _topics(rows)] == [("c1", True, False), ("c2", False, True), ("c1", False, False)]
    assert "TSLA" in _topics(rows)[2][3]
