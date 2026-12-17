from __future__ import annotations

import csv
import io
import os
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from .parser_common import (
    ParseContext, ParseError, finalize_document, inline_text, make_table, text_cell,
    trim_inlines, warning,
)
from .util import decode_bytes, normalize_ws


_INLINE_RE = re.compile(
    r"(`+)(.+?)\1|\*\*(.+?)\*\*|__(.+?)__|\*([^*\n]+?)\*|_([^_\n]+?)_|!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)|\[([^\]]+)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)"
)


def _escape_marks(out: list[dict[str, Any]], text: str, marks: list[str]) -> None:
    if not text:
        return
    if out and out[-1].get("type") == "text" and out[-1].get("marks", []) == marks:
        out[-1]["text"] += text
    else:
        out.append({"type": "text", "text": text, "marks": marks})


def parse_md_inlines(text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    pos = 0
    for m in _INLINE_RE.finditer(text):
        if m.start() > pos:
            _escape_marks(out, text[pos:m.start()], [])
        if m.group(2) is not None:
            _escape_marks(out, m.group(2), ["code"])
        elif m.group(3) is not None or m.group(4) is not None:
            _escape_marks(out, m.group(3) if m.group(3) is not None else m.group(4), ["strong"])
        elif m.group(5) is not None or m.group(6) is not None:
            _escape_marks(out, m.group(5) if m.group(5) is not None else m.group(6), ["em"])
        elif m.group(7) is not None:
            out.append({"type": "image", "alt": m.group(7), "status": "unavailable",
                        "reason": "Markdown 源文件中的图片未随文档导入"})
        elif m.group(9) is not None:
            kids = parse_md_inlines(m.group(9))
            out.append({"type": "link", "children": kids,
                        "_raw_link": {"href": m.group(10), "anchor": "", "origin": "md"}})
        pos = m.end()
    if pos < len(text):
        _escape_marks(out, text[pos:], [])
    return trim_inlines(out)


def _split_md_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells: list[str] = []
    buf: list[str] = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "|":
            cells.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return [c.replace("<br>", "\n").replace("<br/>", "\n").replace("<br />", "\n") for c in cells]


def _is_md_table_sep(line: str) -> bool:
    cells = _split_md_row(line)
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c.strip()) for c in cells)


def parse_markdown(data: bytes, ctx: ParseContext, *, original_title: str) -> dict[str, Any]:
    text, encoding, enc_warnings = decode_bytes(data)
    warnings = [warning("encoding_fallback", w, completeness=False) for w in enc_warnings]
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    i = 0
    para: list[str] = []

    def flush_para() -> None:
        nonlocal para
        if not para:
            return
        joined = "\n".join(x.strip() for x in para if x.strip())
        para = []
        if not joined:
            return
        nodes = parse_md_inlines(joined)
        if nodes:
            blocks.append({"type": "paragraph", "inlines": nodes, "text": inline_text(nodes)})

    while i < len(lines):
        line = lines[i]
        fence = re.match(r"^\s*(```+|~~~+)\s*([\w+-]*)\s*$", line)
        if fence:
            flush_para()
            token = fence.group(1)
            lang = fence.group(2) or ""
            code_lines: list[str] = []
            i += 1
            while i < len(lines) and not re.match(r"^\s*" + re.escape(token[0]) + "{" + str(len(token)) + r",}\s*$", lines[i]):
                code_lines.append(lines[i])
                i += 1
            if i < len(lines):
                i += 1
            blocks.append({"type": "code", "text": "\n".join(code_lines), "language": lang})
            continue
        hm = re.match(r"^\s{0,3}(#{1,9})\s+(.*?)(?:\s+#+)?\s*$", line)
        if hm:
            flush_para()
            title_text = hm.group(2).strip()
            nodes = parse_md_inlines(title_text)
            if inline_text(nodes).strip():
                blocks.append({"type": "heading", "level": len(hm.group(1)), "text": inline_text(nodes).strip(), "inlines": nodes})
            i += 1
            continue
        # Setext headings
        if line.strip() and i + 1 < len(lines) and re.match(r"^\s{0,3}(=+|-+)\s*$", lines[i + 1]) and not para:
            level = 1 if lines[i + 1].strip().startswith("=") else 2
            nodes = parse_md_inlines(line.strip())
            if inline_text(nodes).strip():
                blocks.append({"type": "heading", "level": level, "text": inline_text(nodes).strip(), "inlines": nodes})
                i += 2
                continue
        if line.lstrip().startswith("|") and i + 1 < len(lines) and _is_md_table_sep(lines[i + 1]):
            flush_para()
            header = _split_md_row(line)
            rows_raw: list[list[str]] = [header]
            i += 2
            while i < len(lines) and lines[i].lstrip().startswith("|") and lines[i].strip():
                rows_raw.append(_split_md_row(lines[i]))
                i += 1
            cols = max(len(r) for r in rows_raw)
            rows: list[dict[str, Any]] = []
            for ri, raw in enumerate(rows_raw):
                raw = raw + [""] * (cols - len(raw))
                rows.append({"original_row": ri + 1, "cells": [text_cell(c) for c in raw[:cols]]})
            tbl = make_table(ctx, name="Markdown 表格 %d" % (len(tables) + 1), kind="source_md",
                             rows=rows, col_count=cols, headers=[0], meta={"header_mode": "explicit"})
            tables.append(tbl)
            blocks.append({"type": "table_ref", "table_id": tbl["id"]})
            continue
        lm = re.match(r"^(\s*)([-+*]|\d+[.)])\s+(.*)$", line)
        if lm:
            flush_para()
            indent = len(lm.group(1).replace("\t", "    "))
            nodes = parse_md_inlines(lm.group(3).strip())
            if nodes:
                blocks.append({
                    "type": "list_item", "ordered": not lm.group(2)[0] in "-+*",
                    "level": min(9, indent // 2 + 1), "inlines": nodes, "text": inline_text(nodes).strip(),
                })
            i += 1
            continue
        if re.match(r"^\s{0,3}>\s?", line):
            flush_para()
            quote_lines: list[str] = []
            while i < len(lines) and re.match(r"^\s{0,3}>\s?", lines[i]):
                quote_lines.append(re.sub(r"^\s{0,3}>\s?", "", lines[i]))
                i += 1
            qtext = "\n".join(quote_lines).strip()
            if qtext:
                nodes = parse_md_inlines(qtext)
                blocks.append({"type": "quote", "inlines": nodes, "text": inline_text(nodes)})
            continue
        if not line.strip():
            flush_para()
            i += 1
            continue
        if re.match(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$", line):
            flush_para()
            blocks.append({"type": "separator"})
            i += 1
            continue
        para.append(line)
        i += 1
    flush_para()
    if any(n.get("status") == "unavailable" for b in blocks for n in b.get("inlines", []) if isinstance(n, dict) and n.get("type") == "image"):
        warnings.append(warning("md_images_not_imported", "Markdown 源文件中的图片未随文档导入，仅保留替代文字",
                                completeness=True))
    parsed = finalize_document(ctx, title=original_title, blocks=blocks, tables=tables, assets=[],
                               warnings=warnings, source_format="md", title_source="filename")
    parsed["meta"] = {"actual_format": "md", "source_encoding": encoding}
    return parsed


def parse_text(data: bytes, ctx: ParseContext, *, original_title: str) -> dict[str, Any]:
    text, encoding, enc_warnings = decode_bytes(data)
    warnings = [warning("encoding_fallback", w, completeness=False) for w in enc_warnings]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks: list[dict[str, Any]] = []
    for chunk in re.split(r"\n\s*\n+", text):
        chunk = chunk.strip("\n")
        if not chunk.strip():
            continue
        # Plain text has no structural markup: preserve lines as literal line breaks.
        value = chunk.strip()
        blocks.append({
            "type": "paragraph", "text": value,
            "inlines": [{"type": "text", "text": value, "marks": []}],
        })
    parsed = finalize_document(ctx, title=original_title, blocks=blocks, tables=[], assets=[],
                               warnings=warnings, source_format="txt", title_source="filename")
    parsed["meta"] = {"actual_format": "txt", "source_encoding": encoding}
    return parsed


def _infer_csv_type(text: str) -> str:
    s = text.strip()
    if not s:
        return "empty"
    low = s.casefold()
    if low in ("true", "false"):
        return "boolean"
    if re.fullmatch(r"[+-]?\d+", s):
        return "integer"
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?", s):
        try:
            Decimal(s)
            return "number"
        except InvalidOperation:
            pass
    if re.fullmatch(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?", s):
        return "date_hint"
    return "string"


def parse_csv(data: bytes, ctx: ParseContext, *, original_title: str, original_name: str) -> dict[str, Any]:
    text, encoding, enc_warnings = decode_bytes(data)
    warnings = [warning("encoding_fallback", w, completeness=False) for w in enc_warnings]
    sample = text[:65536]
    delimiter = ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in (",", ";", "\t", "|")}
        delimiter = max(counts, key=counts.get) if counts and max(counts.values()) > 0 else ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    rows_raw: list[tuple[int, list[str]]] = []
    line_no = 0
    try:
        for row in reader:
            line_no += 1
            if not row or all(str(v).strip() == "" for v in row):
                continue
            rows_raw.append((line_no, row))
    except csv.Error as exc:
        raise ParseError("csv_parse_error", "CSV 无法解析：" + str(exc))
    if not rows_raw:
        raise ParseError("empty", "CSV 文件没有数据行")
    cols = max(len(r) for _, r in rows_raw)
    rows: list[dict[str, Any]] = []
    for idx, (orig_line, raw) in enumerate(rows_raw):
        raw = raw + [""] * (cols - len(raw))
        cells: list[dict[str, Any]] = []
        for val in raw[:cols]:
            text_val = str(val)
            inferred = _infer_csv_type(text_val)
            cells.append({"type": "string", "value": text_val, "display": text_val,
                          "inferred_type": inferred if inferred != "string" else None})
        rows.append({"original_row": idx + 1, "cells": cells})
    table = make_table(ctx, name=os.path.splitext(original_name)[0] or "CSV", kind="csv",
                       rows=rows, col_count=cols, headers=[0], warnings=[],
                       meta={"header_mode": "heuristic", "delimiter": delimiter})
    blocks = [{"type": "table_ref", "table_id": table["id"]}]
    parsed = finalize_document(ctx, title=original_title, blocks=blocks, tables=[table], assets=[],
                               warnings=warnings, source_format="csv", title_source="filename")
    parsed["meta"] = {"actual_format": "csv", "source_encoding": encoding, "delimiter": delimiter}
    return parsed
