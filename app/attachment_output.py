"""Files it makes for him (docs/finbot-files-plan-2026-11-29, step 2): a Markdown document or an Excel workbook, kept as an attachment of
the conversation (``origin: output``) for him to download.  ``make_file`` is the kernel's tool; it changes nothing of his.

The model writes the words and the figures, with ``[n]`` markers as in an answer; the system lays the file out and adds the sources the
markers point at (a 「来源」 section, or a 「来源」 sheet), from the turn's citations: the file carries where its figures came from.
A string never becomes a formula in a cell (an ``=`` from a page could otherwise run in his spreadsheet).
"""
from __future__ import annotations

import io
import re

MAX_MARKDOWN_CHARS = 200_000
MAX_SHEETS = 10
MAX_ROWS = 5_000
MAX_COLS = 50
MAX_CELLS = 200_000
CELL_CHARS = 2_000
_MARK = re.compile(r"\[(\d{1,4})\]")


class OutputError(ValueError):
    pass


def _ext(name: str, ext: str) -> str:
    """His file's name as given, with the extension of what it is (an extension it was given is dropped)."""
    from .attachments import clean_name
    base = clean_name(name)
    for known in (".markdown", ".xlsx", ".xls", ".md", ".txt", ".csv"):
        if base.casefold().endswith(known):
            base = base[: -len(known)]
            break
    return (base.strip() or "文件") + ext


def cited(texts, citations: list[dict], sources=None) -> list[dict]:
    """The citations a file points at: those named in ``sources``, else those its ``[n]`` markers name; in ordinal order."""
    wanted = set(int(n) for n in sources or ()) if sources else {int(m) for text in texts for m in _MARK.findall(str(text or ""))}
    return [c for c in sorted(citations or [], key=lambda c: c.get("ordinal") or 0) if c.get("ordinal") in wanted]


def _clean(text) -> str:
    """Text a cell, a sheet name or a line may hold: no control characters (openpyxl refuses them, and a source's title from a page or a
    PDF can carry one the model cannot see or change), no line breaks."""
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    return " ".join(ILLEGAL_CHARACTERS_RE.sub("", str(text or "")).split())


def _source_row(citation: dict) -> list[str]:
    when = _clean(citation.get("published_at") or citation.get("filed_at") or citation.get("trading_date") or "")[:10]
    where = _clean(citation.get("source_url") or citation.get("url") or "")
    return [f"[{citation.get('ordinal')}]", _clean(citation.get("title"))[:300], when, where]


def markdown(content: str, citations: list[dict], sources=None) -> tuple[bytes, str]:
    text = str(content or "").replace("\r\n", "\n").strip()
    if not text:
        raise OutputError("empty_file")
    if len(text) > MAX_MARKDOWN_CHARS:
        raise OutputError("file_too_long")
    used = cited([text], citations, sources)
    if used and not re.search(r"(?m)^#{1,6}\s*来源\s*$", text):          # a 来源 section it wrote itself is kept, not doubled
        lines = ["", "", "## 来源", ""]
        for c in used:
            number, title, when, where = _source_row(c)
            lines.append(f"- {number} {title}" + (f"（{when}）" if when else "") + (f" {where}" if where else ""))
        text += "\n".join(lines)
    text += "\n"
    return text.encode("utf-8"), text


def _value(value, cut: list):
    import math
    if value is None or isinstance(value, bool) or isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None          # NaN or infinity: an empty cell (Excel cannot open one)
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    text = ILLEGAL_CHARACTERS_RE.sub("", str(value))
    if len(text) > CELL_CHARS:
        cut.append(1)
        text = text[:CELL_CHARS]
    return text


def workbook(sheets: list[dict], citations: list[dict], sources=None) -> tuple[bytes, str, dict]:
    """(xlsx bytes, the text it reads as, its sheets) for ``sheets``: [{"name", "rows": [[cell, ...], ...]}], the first row the header."""
    import openpyxl
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    if not sheets:
        raise OutputError("empty_file")
    if len(sheets) > MAX_SHEETS:
        raise OutputError("too_many_sheets")
    if sum(len(s.get("rows") or []) * max((len(r) for r in s.get("rows") or [[]]), default=0) for s in sheets) > MAX_CELLS:
        raise OutputError("file_too_long")
    book = openpyxl.Workbook()
    book.remove(book.active)
    texts, shown, info_sheets, length, cut = [], [], [], 0, []
    taken = set()
    for index, sheet in enumerate(sheets, 1):
        rows = sheet.get("rows") or []
        if len(rows) > MAX_ROWS or any(len(r) > MAX_COLS for r in rows):
            raise OutputError("file_too_long")
        base = re.sub(r"[\[\]:*?/\\]", "_", _clean(sheet.get("name") or f"表{index}")).strip().strip("'")[:31] or f"表{index}"
        name, n = base, 1
        while name.casefold() in taken or name.casefold() in ("来源", "history"):     # a counter: each try is a new name
            n += 1
            if n > 100:
                raise OutputError("too_many_sheets")
            name = f"{base[: 31 - len(str(n)) - 1]}_{n}"
        taken.add(name.casefold())
        target = book.create_sheet(name)
        widths: dict[int, int] = {}
        for r, row in enumerate(rows, 1):
            for c, raw in enumerate(row, 1):
                value = _value(raw, cut)
                cell = target.cell(row=r, column=c, value=value)
                if isinstance(value, str):
                    cell.data_type = "s"          # never a formula, whatever the text begins with
                if r == 1:
                    cell.font = Font(bold=True)
                widths[c] = max(widths.get(c, 0), min(60, len(str(value if value is not None else "")) + 2))
            texts.append(" | ".join("" if v is None else str(v) for v in row))
        for c, width in widths.items():
            target.column_dimensions[get_column_letter(c)].width = max(8, width)
        if rows:
            target.freeze_panes = "A2"
        block = f"## 工作表「{name}」\n" + "\n".join(" | ".join("" if v is None else str(v) for v in row) for row in rows) + "\n\n"
        info_sheets.append({"name": name, "offset": length, "rows": len(rows)})
        shown.append(block)
        length += len(block)
    used = cited(texts, citations, sources)
    if used:
        target = book.create_sheet("来源")
        header = ["编号", "标题", "日期", "链接"]
        target.append(header)
        for cell in target[1]:
            cell.font = Font(bold=True)
        rows = [_source_row(c) for c in used]
        for row in rows:
            target.append(row)
            for cell in target[target.max_row]:
                cell.data_type = "s"
        for c, width in ((1, 8), (2, 60), (3, 12), (4, 60)):
            target.column_dimensions[get_column_letter(c)].width = width
        block = "## 工作表「来源」\n" + "\n".join(" | ".join(r) for r in [header, *rows]) + "\n\n"
        info_sheets.append({"name": "来源", "offset": length, "rows": len(rows) + 1})
        shown.append(block)
    out = io.BytesIO()
    book.save(out)
    info = {"sheets": info_sheets}
    if cut:
        info["note"] = f"有 {len(cut)} 个单元格超过 {CELL_CHARS} 字，只保留了前 {CELL_CHARS} 字。"
    return out.getvalue(), "".join(shown), info


def make(owner_hash: str, conversation_id, turn_id, args: dict, citations: list[dict]) -> dict:
    """Build the file ``args`` describe and keep it as an output attachment of this turn.  Raises OutputError (a short code)."""
    from . import attachments
    kind = args.get("kind")
    if kind == "markdown":
        content, text = markdown(args.get("content") or "", citations, args.get("sources"))
        name, info = _ext(args.get("filename") or "", ".md"), {}
    elif kind == "xlsx":
        content, text, info = workbook(args.get("sheets") or [], citations, args.get("sources"))
        name = _ext(args.get("filename") or "", ".xlsx")
    else:
        raise OutputError("invalid_file_kind")
    return attachments.store_output(owner_hash, conversation_id, turn_id, name, kind, content, text, info)


HINTS = {"empty_file": "文件是空的：Markdown 写在 content 里，Excel 写在 sheets 里（每张表一个 rows，第一行是表头）。",
         "file_too_long": f"文件太大了：Markdown 最多 {MAX_MARKDOWN_CHARS:,} 字；Excel 每张表最多 {MAX_ROWS} 行、{MAX_COLS} 列，合计不超过 {MAX_CELLS:,} 格。",
         "too_many_sheets": f"Excel 最多 {MAX_SHEETS} 张表。", "invalid_file_kind": "kind 只能是 markdown 或 xlsx。",
         "no_conversation": "这一轮没有对话可以挂文件。"}
