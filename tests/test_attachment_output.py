"""Files it makes for him (docs/finbot-files-plan-2026-11-29, step 2): Markdown and Excel, with the sources their markers point at."""
import io
import json
import uuid

import pytest

from app import attachment_output, attachments
from app.database import Base, SessionLocal, engine
from tests.test_kernel_loop import call, env, make_context, run, script, step  # noqa: F401  (fixtures)

OWNER = "a" * 64
CITES = [{"ordinal": 1, "title": "GPRE 10-Q 2026Q3", "source_url": "https://www.sec.gov/x", "published_at": "2026-11-06", "source_type": "official_filing"},
         {"ordinal": 2, "title": "GPRE 10-K 2025", "source_url": "https://www.sec.gov/y", "published_at": "2026-02-10", "source_type": "official_filing"},
         {"ordinal": 3, "title": "a page not used", "url": "https://example.com"}]


@pytest.fixture
def store(disposable_database, tmp_path, monkeypatch):
    monkeypatch.setenv("FINBOT_ATTACHMENTS_DIR", str(tmp_path / "files"))
    Base.metadata.create_all(engine, tables=[attachments.Attachment.__table__])
    with SessionLocal() as db:
        db.query(attachments.Attachment).delete()
        db.commit()
    yield tmp_path / "files"
    with SessionLocal() as db:
        db.query(attachments.Attachment).delete()
        db.commit()


def test_a_markdown_file_carries_the_sources_its_markers_name():
    content, text = attachment_output.markdown("# GPRE\n\n营收 4.96 亿美元 [1]，九座工厂 [2]。", CITES)
    assert content.decode() == text and text.startswith("# GPRE")
    assert "## 来源" in text and "- [1] GPRE 10-Q 2026Q3（2026-11-06） https://www.sec.gov/x" in text and "[3]" not in text.split("## 来源")[1]
    named = attachment_output.markdown("没有标记的内容", CITES, sources=[3])[1]
    assert "- [3] a page not used https://example.com" in named
    assert "## 来源" not in attachment_output.markdown("没有引用", CITES)[1]
    with pytest.raises(attachment_output.OutputError, match="empty_file"):
        attachment_output.markdown("  ", CITES)


def test_a_workbook_keeps_numbers_as_numbers_never_runs_a_formula_and_adds_a_sources_sheet():
    import openpyxl
    sheets = [{"name": "利润表", "rows": [["指标", "2026Q3", "来源"], ["营业收入", 495990, "[1]"], ["毛利率%", 28.83, "[1]"], ["备注", "=1+1", None]]},
              {"name": "利润表", "rows": [["重名", 1]]}]
    content, text, info = attachment_output.workbook(sheets, CITES)
    book = openpyxl.load_workbook(io.BytesIO(content))
    assert book.sheetnames == ["利润表", "利润表_2", "来源"]
    first = book["利润表"]
    assert first["B2"].value == 495990 and first["B3"].value == 28.83 and first["A1"].font.bold and first.freeze_panes == "A2"
    assert first["B4"].value == "=1+1" and first["B4"].data_type == "s"          # text from a page never runs in his spreadsheet
    assert [c.value for c in book["来源"][2]] == ["[1]", "GPRE 10-Q 2026Q3", "2026-11-06", "https://www.sec.gov/x"] and book["来源"].max_row == 2
    assert "## 工作表「利润表」\n指标 | 2026Q3 | 来源\n营业收入 | 495990 | [1]" in text and [s["name"] for s in info["sheets"]] == ["利润表", "利润表_2", "来源"]
    with pytest.raises(attachment_output.OutputError, match="too_many_sheets"):
        attachment_output.workbook([{"name": f"s{i}", "rows": [["a"]]} for i in range(11)], CITES)
    with pytest.raises(attachment_output.OutputError, match="file_too_long"):
        attachment_output.workbook([{"name": "s", "rows": [["a"] * 51]}], CITES)


def test_the_file_name_gets_the_extension_of_what_it_is():
    assert attachment_output._ext("GPRE 研究笔记", ".md") == "GPRE 研究笔记.md"
    assert attachment_output._ext("对比.xlsx", ".xlsx") == "对比.xlsx" and attachment_output._ext("对比.csv", ".xlsx") == "对比.xlsx"
    assert attachment_output._ext("../../x.md", ".md") == "x.md"


def test_a_made_file_is_an_output_of_the_turn_and_reads_back(store):
    conversation, turn = uuid.uuid4(), uuid.uuid4()
    made = attachment_output.make(OWNER, conversation, turn, {"kind": "xlsx", "filename": "三家对比", "sheets": [{"name": "营收", "rows": [["公司", "营收"], ["GPRE", 495990]]}]}, CITES)
    assert made["origin"] == "output" and made["filename"] == "三家对比.xlsx" and made["turn_id"] == str(turn) and (store / made["id"]).is_file()
    row = attachments.get(OWNER, made["id"])
    assert "GPRE | 495990" in attachments.page(row)["excerpt"]
    assert attachments.scene_lines(OWNER, conversation, turn) is None          # the scene lists what he sent, not what it made
    assert attachments.of_turns(OWNER, [turn])[str(turn)][0]["origin"] == "output"
    with pytest.raises(attachment_output.OutputError, match="invalid_file_kind"):
        attachment_output.make(OWNER, conversation, turn, {"kind": "pdf"}, CITES)


def test_the_kernel_makes_the_file_after_the_reads_shows_it_and_does_not_count_it_as_outside_material(env, store, monkeypatch):
    from app.kernel import toolrun
    monkeypatch.setattr(toolrun, "owner_credential_matches", lambda value: bool(value))
    conversation, turn = str(uuid.uuid4()), str(uuid.uuid4())
    fake = script(env, [step(calls=[call("c1", "query_financials", {"symbol": "AAPL"}),
                                    call("c2", "make_file", {"kind": "markdown", "filename": "苹果笔记", "content": "收入 100 [1]"})]),
                        step(text="文件做好了，里面是收入那一行 [1]")])
    import asyncio
    from app.kernel import loop
    events = []

    async def emit(event):
        events.append(event)
    asyncio.run(loop.run_turn("把这个存成文件", make_context(owner_hash=OWNER, conversation_id=conversation), emit,
                              [{"role": "system", "content": "endpoint"}, {"role": "user", "content": "把这个存成文件"}], {"turn_id": turn}))
    shown = [e for e in events if e.get("event") == "file"]
    assert len(shown) == 1 and shown[0]["file"]["filename"] == "苹果笔记.md" and shown[0]["file"]["origin"] == "output"
    told = json.loads(fake.calls[1]["messages"][-1]["content"])
    assert told["ok"] is True and "回答下面" in told["data"][0]["note"]
    with SessionLocal() as db:
        row = db.get(attachments.Attachment, uuid.UUID(shown[0]["file"]["id"]))
        text = attachments.get(OWNER, row.id).text
    assert "收入 100 [1]" in text and "## 来源" in text and "- [1]" in text            # the read of this very step is its source


def test_a_guest_cannot_make_a_file(env, store, monkeypatch):
    from app.kernel import toolrun
    monkeypatch.setattr(toolrun, "owner_credential_matches", lambda value: False)
    fake = script(env, [step(calls=[call("c1", "make_file", {"kind": "markdown", "filename": "x", "content": "y"})]), step(text="好")])
    result, events = run("存成文件", context=make_context(owner_hash=OWNER, conversation_id=str(uuid.uuid4())))
    assert not [e for e in events if e.get("event") == "file"]


def test_sheet_names_that_clash_are_renamed_with_a_counter_and_never_loop():
    long = "长" * 29 + "_2"
    sheets = [{"name": long, "rows": [["a"]]}, {"name": long, "rows": [["b"]]}, {"name": long, "rows": [["c"]]}, {"name": "来源", "rows": [["d"]]}]
    _, _, info = attachment_output.workbook(sheets, CITES)
    names = [s["name"] for s in info["sheets"]]
    assert len(set(n.casefold() for n in names)) == 4 and all(len(n) <= 31 for n in names) and names[3] == "来源_2"


def test_control_characters_never_stop_a_file_and_a_cut_or_a_nan_is_handled():
    import openpyxl
    cites = [{"ordinal": 1, "title": "Revenue\x0bnote\nline two", "url": "https://e.com/\x01x"}]
    content, text, info = attachment_output.workbook([{"name": "表\x01一", "rows": [["a\x00b", float("nan"), "x" * 2500, "[1]"]]}], cites)
    book = openpyxl.load_workbook(io.BytesIO(content))
    first = book.worksheets[0]
    assert first.title == "表一" and first["A1"].value == "ab" and first["B1"].value is None and len(first["C1"].value) == attachment_output.CELL_CHARS
    assert book["来源"]["B2"].value == "Revenuenote line two" and "有 1 个单元格超过" in info["note"]
    md = attachment_output.markdown("正文 [1]", cites)[1]
    assert "- [1] Revenuenote line two https://e.com/x" in md
    assert attachment_output.markdown("正文 [1]\n\n## 来源\n- 我自己写的", cites)[1].count("## 来源") == 1


def test_make_file_is_offered_only_where_the_file_reaches_him():
    from app.kernel import loop
    from tests.test_kernel_loop import make_context
    import app.kernel.loop as module
    original = module.owner_credential_matches
    module.owner_credential_matches = lambda value: True
    try:
        names = lambda **extra: {s["function"]["name"] for s in loop._tool_schemas(make_context(**extra))}
        assert "make_file" in names() and "make_file" in names(via="web")
        assert "make_file" in names(via="telegram") and "make_file" not in names(via="wechat") and "make_file" not in names(unattended=True)
        assert "make_file" not in {s["function"]["name"] for s in loop._wake_schemas(make_context())}
    finally:
        module.owner_credential_matches = original


def test_on_telegram_it_is_told_the_file_goes_after_the_answer(env, store, monkeypatch):
    from app.kernel import toolrun
    monkeypatch.setattr(toolrun, "owner_credential_matches", lambda value: bool(value))
    fake = script(env, [step(calls=[call("c1", "make_file", {"kind": "markdown", "filename": "笔记", "content": "一行"})]), step(text="好了")])
    import asyncio
    from app.kernel import loop

    async def emit(event):
        return None
    asyncio.run(loop.run_turn("存成文件", make_context(owner_hash=OWNER, conversation_id=str(uuid.uuid4()), via="telegram"), emit,
                              [{"role": "system", "content": "endpoint"}, {"role": "user", "content": "存成文件"}], {"turn_id": str(uuid.uuid4())}))
    told = json.loads(fake.calls[1]["messages"][-1]["content"])
    assert "Telegram" in told["data"][0]["note"] and "回答下面" not in told["data"][0]["note"]
