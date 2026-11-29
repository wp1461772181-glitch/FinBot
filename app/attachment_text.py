"""Taking the text out of an uploaded file, in a child process with a time and a memory limit (``app.attachments.store`` runs it).

A file he sends may be malformed or hostile: a PDF that takes minutes to parse, a docx whose XML unpacks to hundreds of megabytes, an
xlsx with entity declarations.  On the box (4 GB, shared with Postgres) none of that may take the API down, so the parsing runs here, in
its own process: ``run`` starts it with ``LIMITS`` and kills it at the deadline.  This module imports nothing of the app (only the
standard library, pypdf and openpyxl), so the child starts quickly and touches no database.

The child reads one JSON header line and the file's bytes on stdin and writes one JSON line: ``{"ok": true, "kind", "text", "info"}`` or
``{"ok": false, "code"}``.  Codes: ``unreadable``, ``unsupported`` (the parent turns them into his sentences).
"""
from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import zipfile
from datetime import date, datetime
from pathlib import Path

LIMITS = {"seconds": 60, "memory": 1_500_000_000, "zip_unpacked": 200_000_000, "zip_members": 20_000, "xml_part": 30_000_000,
          "text_chars": 2_000_000, "sheet_rows": 20_000, "sheet_cols": 200, "pdf_pages": 2_000}


class Refused(ValueError):
    pass


# --- the child -------------------------------------------------------------------------------------------------------------

def _scan_zip(content: bytes, limits: dict) -> tuple[zipfile.ZipFile, str]:
    """The zip's kind (docx or xlsx) once it is known to be safe to open: its size unpacked, its member count, every XML part under
    ``xml_part``, written in UTF-8 (a UTF-16 part could hide what is checked next) and declaring no DOCTYPE or entity."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise Refused("unreadable") from exc
    infos = archive.infolist()
    if len(infos) > limits["zip_members"] or sum(i.file_size for i in infos) > limits["zip_unpacked"]:
        raise Refused("unreadable")
    for info in infos:
        if not info.filename.endswith((".xml", ".rels", ".vml")):
            continue
        if info.file_size > limits["xml_part"]:
            raise Refused("unreadable")
        with archive.open(info) as member:
            head = member.read(4)
            if head[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in head:
                raise Refused("unreadable")
            tail = head
            while chunk := member.read(1 << 16):
                if b"<!DOCTYPE" in tail + chunk or b"<!ENTITY" in tail + chunk:
                    raise Refused("unreadable")
                tail = chunk[-16:]
            if b"<!DOCTYPE" in tail or b"<!ENTITY" in tail:
                raise Refused("unreadable")
    names = {i.filename for i in infos}
    if "word/document.xml" in names:
        return archive, "docx"
    if "xl/workbook.xml" in names:
        return archive, "xlsx"
    raise Refused("unsupported")


def _decode(content: bytes) -> str:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8", "replace")


def _pdf(content: bytes, limits: dict) -> tuple[str, dict]:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(content))
    if reader.is_encrypted:
        raise Refused("unreadable")
    parts, pages, length, count = [], [], 0, len(reader.pages)
    for number, page in enumerate(reader.pages, 1):
        if number > limits["pdf_pages"] or length > limits["text_chars"]:
            break
        head = f"[第 {number} 页]\n"
        body = (page.extract_text() or "").strip()
        pages.append(length)
        parts.append(head + body + "\n\n")
        length += len(head) + len(body) + 2
    text = "".join(parts)
    info: dict = {"pages": pages, "page_count": count}
    if len(pages) < count:
        info["note"] = f"这份 PDF 有 {count} 页，只读了前 {len(pages)} 页。"
    if not re.sub(r"\[第 \d+ 页\]\s*", "", text).strip():
        info["note"] = "这份 PDF 没有能抽出的文字（可能是扫描件或图片），系统现在读不了里面的内容。"
    return text, info


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx(archive: zipfile.ZipFile, limits: dict) -> tuple[str, dict]:
    """Paragraphs and table rows, read as a stream (the XML is never held whole) and stopped at ``text_chars``."""
    from xml.etree.ElementTree import iterparse
    lines, length, cut = [], 0, False
    depth_table = 0
    row: list[str] = []
    with archive.open("word/document.xml") as source:
        for event, element in iterparse(source, events=("start", "end")):
            tag = element.tag
            if event == "start":
                if tag == f"{_W}tbl":
                    depth_table += 1
                continue
            if tag == f"{_W}tc" and depth_table:
                row.append("".join(t.text or "" for t in element.iter(f"{_W}t")).strip())
                element.clear()
            elif tag == f"{_W}tr" and depth_table:
                lines.append(" | ".join(row))
                row = []
                element.clear()
            elif tag == f"{_W}tbl":
                depth_table -= 1
                lines.append("")
                element.clear()
            elif tag == f"{_W}p" and not depth_table:
                lines.append("".join(t.text or "" for t in element.iter(f"{_W}t")))
                element.clear()
            else:
                continue
            length += len(lines[-1]) + 1 if lines else 0
            if length > limits["text_chars"]:
                cut = True
                break
    info = {"note": "文件太长，只读了前面一部分。"} if cut else {}
    return "\n".join(lines).strip() + "\n", info


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat() if (value.hour, value.minute, value.second) == (0, 0, 0) else value.isoformat(sep=" ", timespec="minutes")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        return repr(value) if not value.is_integer() else str(int(value))
    return " ".join(str(value).split())


def _xlsx(content: bytes, limits: dict) -> tuple[str, dict]:
    import openpyxl
    book = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    parts, sheets, length, cut = [], [], 0, False
    try:
        for sheet in book.worksheets:
            head = f"## 工作表「{sheet.title}」\n"
            rows = []
            for index, values in enumerate(sheet.iter_rows(values_only=True, max_col=limits["sheet_cols"])):
                if index >= limits["sheet_rows"]:
                    cut = True
                    break
                cells = [_cell(v) for v in values]
                while cells and not cells[-1]:
                    cells.pop()
                if cells:
                    rows.append(" | ".join(cells))
            block = head + "\n".join(rows) + "\n\n"
            sheets.append({"name": sheet.title, "offset": length, "rows": len(rows)})
            parts.append(block)
            length += len(block)
            if length > limits["text_chars"]:
                break
    finally:
        book.close()
    info: dict = {"sheets": sheets}
    if cut:
        info["note"] = f"有的工作表超过 {limits['sheet_rows']} 行，只读了前 {limits['sheet_rows']} 行。"
    return "".join(parts), info


def extract(content: bytes, kind: str, limits: dict | None = None) -> tuple[str, str, dict]:
    """(kind, text, info) of one file; ``kind`` "zip" is told apart here (docx or xlsx).  Raises Refused with a code."""
    limits = {**LIMITS, **(limits or {})}
    try:
        if kind == "zip":
            archive, kind = _scan_zip(content, limits)
            text, info = _docx(archive, limits) if kind == "docx" else _xlsx(content, limits)
        elif kind == "pdf":
            text, info = _pdf(content, limits)
        else:
            text, info = _decode(content).replace("\r\n", "\n"), {}
    except Refused:
        raise
    except Exception as exc:  # noqa: BLE001 - a broken or hostile file raises anything; it is one answer: it cannot be read
        raise Refused("unreadable") from exc
    text = text.replace("\x00", "")        # Postgres text holds no NUL
    if len(text) > limits["text_chars"]:
        text = text[: limits["text_chars"]]
        info["cut"] = True
        info["note"] = (info.get("note", "") + f"文件太长，只保留了前 {limits['text_chars']:,} 个字。").strip()
    info["chars"] = len(text)
    return kind, text, info


def child() -> None:
    raw = sys.stdin.buffer.read()
    header, _, content = raw.partition(b"\n")
    request = json.loads(header)
    try:
        kind, text, info = extract(content, request["kind"], request.get("limits"))
        out = {"ok": True, "kind": kind, "text": text, "info": info}
    except Refused as exc:
        out = {"ok": False, "code": str(exc)}
    sys.stdout.write(json.dumps(out, ensure_ascii=False))
    sys.stdout.flush()


# --- the parent ------------------------------------------------------------------------------------------------------------

class TooSlow(Exception):
    pass


def _limit(memory: int):
    def apply():          # in the child, before it runs: its address space is capped (Linux; macOS ignores RLIMIT_AS)
        try:
            import resource
            resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        except (ImportError, ValueError, OSError):
            pass
    return apply


def run(content: bytes, kind: str, limits: dict | None = None) -> tuple[str, str, dict]:
    """``extract`` in a child process: killed after ``seconds``, its memory capped.  Raises Refused (a code) or TooSlow."""
    limits = {**LIMITS, **(limits or {})}
    root = str(Path(__file__).resolve().parent.parent)
    header = json.dumps({"kind": kind, "limits": limits}).encode() + b"\n"
    command = [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {root!r}); from app.attachment_text import child; child()"]
    try:
        done = subprocess.run(command, input=header + content, capture_output=True, timeout=limits["seconds"],
                              preexec_fn=_limit(limits["memory"]) if sys.platform.startswith("linux") else None, check=False)
    except subprocess.TimeoutExpired as exc:
        raise TooSlow() from exc
    try:
        out = json.loads(done.stdout.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise Refused("unreadable") from exc          # killed (out of memory) or crashed: the file is what it could not read
    if not out.get("ok"):
        raise Refused(out.get("code") or "unreadable")
    return out["kind"], out["text"], out["info"]
