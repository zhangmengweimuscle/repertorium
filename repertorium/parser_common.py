from __future__ import annotations

import posixpath
import re
import secrets
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urlsplit

from .util import column_letter, compact_json, html_escape_text, normalize_search_text, normalize_ws, parse_a1, sha256_bytes


DOCUMENT_EXTENSIONS = {
    ".doc", ".docx", ".wps", ".xls", ".xlsx", ".et", ".csv", ".html", ".htm", ".mht", ".mhtml",
    ".txt", ".md",
}


class ParseError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def warning(code: str, message: str, *, scope: dict[str, Any] | None = None,
            completeness: bool = True) -> dict[str, Any]:
    return {
        "code": code,
        "message": message,
        "scope": scope or {},
        "severity": "completeness" if completeness else "notice",
    }


@dataclass
class ParseContext:
    version_id: str
    source_rel_path: str | None = None
    inbox_root: str | None = None
    source_abs_path: str | None = None
    max_asset_bytes: int = 32 * 1024 * 1024
    _table_seq: int = 0

    def next_table_id(self) -> str:
        self._table_seq += 1
        return "tbl_%s_%04d" % (self.version_id.replace("ver_", "")[-12:], self._table_seq)

    def new_asset(self, data: bytes, media_type: str) -> dict[str, Any]:
        digest = sha256_bytes(data)
        return {
            "id": "ast_" + digest[:24],
            "media_type": media_type,
            "size": len(data),
            "sha256": digest,
            "data": data,
        }


def text_cell(text: Any, cell_type: str = "string") -> dict[str, Any]:
    value = "" if text is None else str(text)
    return {"type": cell_type, "value": value, "display": value}


def numeric_cell(raw: str, display: str | None = None) -> dict[str, Any]:
    return {"type": "number", "value": raw, "raw": raw, "display": display if display is not None else raw}


def make_table(ctx: ParseContext, *, name: str, kind: str, rows: list[dict[str, Any]],
               col_count: int, origin_row: int = 1, origin_col: int = 1, hidden: bool = False,
               headers: list[int] | None = None, merges: list[dict[str, Any]] | None = None,
               warnings: list[str] | None = None, caption: str = "",
               meta: dict[str, Any] | None = None) -> dict[str, Any]:
    table_id = ctx.next_table_id()
    # Normalise rows: sequential row_index, original_row, fixed-length cell arrays.
    normalised: list[dict[str, Any]] = []
    for i, row in enumerate(rows):
        cells = list(row.get("cells", []))
        if len(cells) < col_count:
            cells += [text_cell("") for _ in range(col_count - len(cells))]
        elif len(cells) > col_count:
            # Keep data; do not silently drop cells beyond declared width.
            col_count = len(cells)
        for j, cell in enumerate(cells):
            if not isinstance(cell, dict):
                cells[j] = text_cell(cell)
        normalised.append({
            "row_index": i,
            "original_row": int(row.get("original_row", origin_row + i)),
            "cells": cells[:col_count],
        })
    # Pad rows to final width if a later row widened the table.
    for row in normalised:
        if len(row["cells"]) < col_count:
            row["cells"] += [text_cell("") for _ in range(col_count - len(row["cells"]))]

    header_rows = sorted(set(int(h) for h in (headers or []) if 0 <= int(h) < len(normalised)))
    merge_out: list[dict[str, Any]] = []
    for idx, merge in enumerate(merges or []):
        rs = int(merge.get("row_start", merge.get("row", 0)))
        cs = int(merge.get("col_start", merge.get("col", 0)))
        re_ = int(merge.get("row_end", rs + int(merge.get("row_span", 1)) - 1))
        ce = int(merge.get("col_end", cs + int(merge.get("col_span", 1)) - 1))
        if rs >= len(normalised):
            continue
        re_ = min(re_, len(normalised) - 1)
        cs = max(0, min(cs, col_count - 1))
        ce = max(cs, min(ce, col_count - 1))
        if rs == re_ and cs == ce:
            continue
        row_a = normalised[rs]["original_row"]
        row_b = normalised[re_]["original_row"]
        col_a = column_letter(origin_col - 1 + cs)
        col_b = column_letter(origin_col - 1 + ce)
        merge_out.append({
            "index": len(merge_out) + 1,
            "row_start": rs, "row_end": re_, "col_start": cs, "col_end": ce,
            "row_span": re_ - rs + 1, "col_span": ce - cs + 1,
            "range_label": str(merge.get("range_label") or ("%s%d:%s%d" % (col_a, row_a, col_b, row_b))),
        })

    tbl: dict[str, Any] = {
        "id": table_id,
        "name": name or "表 %d" % ctx._table_seq,
        "kind": kind,
        "caption": caption or "",
        "row_count": len(normalised),
        "col_count": col_count,
        "origin_row": origin_row,
        "origin_col": origin_col,
        "hidden": bool(hidden),
        "headers": header_rows,
        "columns": [],
        "merges": merge_out,
        "warnings": list(warnings or []),
        "meta": dict(meta or {}),
        "rows": normalised,
    }
    compute_columns(tbl)
    return tbl


def compute_columns(tbl: dict[str, Any]) -> None:
    rows = tbl.get("rows", [])
    header_index = tbl.get("headers", [None])[0] if tbl.get("headers") else None
    header_cells = rows[header_index]["cells"] if header_index is not None and header_index < len(rows) else []
    cols: list[dict[str, Any]] = []
    for col in range(int(tbl.get("col_count", 0))):
        types: list[str] = []
        for row in rows:
            cells = row.get("cells", [])
            if col < len(cells):
                cell = cells[col]
                ctype = str(cell.get("type") or "")
                if ctype and ctype != "blank" and (cell.get("display") or cell.get("value") is not None):
                    types.append(ctype)
        unique = sorted(set(types))
        inferred = unique[0] if len(unique) == 1 else ("mixed" if unique else "empty")
        label = ""
        if col < len(header_cells):
            label = str(header_cells[col].get("display") or "")
        cols.append({
            "index": col,
            "letter": column_letter(int(tbl.get("origin_col", 1)) - 1 + col),
            "label": label,
            "type": inferred,
        })
    tbl["columns"] = cols


def register_table(ctx: ParseContext, tables: list[dict[str, Any]], tbl: dict[str, Any]) -> dict[str, Any]:
    """Tables are normalised by make_table, which also allocates the ID."""
    tables.append(tbl)
    return tbl


def _safe_local_rel(href: str, ctx: ParseContext) -> str | None:
    """Resolve a local hyperlink to an inbox-relative POSIX path without opening files."""
    if not ctx.source_rel_path or not href:
        return None
    try:
        parts = urlsplit(href)
    except ValueError:
        return None
    raw_path = unquote(parts.path or "")
    if not raw_path:
        return None
    raw_path = raw_path.replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", raw_path) or raw_path.startswith("//"):
        # Absolute path: only map it back when it lies under the inbox root.
        inbox = ctx.inbox_root
        if not inbox:
            return None
        try:
            from pathlib import Path
            rel = Path(raw_path).resolve().relative_to(Path(inbox).resolve())
            return rel.as_posix()
        except (ValueError, OSError):
            return None
    if raw_path.startswith("/"):
        return None
    source_dir = posixpath.dirname(ctx.source_rel_path.replace("\\", "/"))
    rel = posixpath.normpath(posixpath.join(source_dir, raw_path))
    if rel == ".." or rel.startswith("../") or rel.startswith("/"):
        return None
    return rel


def finalize_document(ctx: ParseContext, *, title: str, blocks: list[dict[str, Any]],
                      tables: list[dict[str, Any]], assets: list[dict[str, Any]],
                      warnings: list[dict[str, Any]], source_format: str,
                      converter: str = "", title_source: str = "filename") -> dict[str, Any]:
    """Assign stable IDs/anchors, build outline, resolve links that need the full document."""
    sec_no = 0
    bookmarks: dict[str, str] = {}
    outline_flat: list[dict[str, Any]] = []
    for index, block in enumerate(blocks, 1):
        block["id"] = block.get("id") or "b-%04d" % index
        if block.get("type") == "heading":
            sec_no += 1
            block["level"] = max(1, min(9, int(block.get("level", 1))))
            block["anchor"] = block.get("anchor") or "sec-%04d" % sec_no
            block["block_id"] = block["id"]
            outline_flat.append({
                "title": str(block.get("text") or ""),
                "level": block["level"],
                "anchor": block["anchor"],
                "block_id": block["id"],
            })
        else:
            block["anchor"] = block.get("anchor") or block["id"]
        for name in block.pop("_bookmarks", []) or []:
            if name and name not in bookmarks:
                bookmarks[name] = block["anchor"]
        # table_ref blocks receive a stable anchor and share it with the search locator.
        if block.get("type") == "table_ref":
            for table in tables:
                if table["id"] == block.get("table_id"):
                    table.setdefault("meta", {})["anchor"] = block["anchor"]
                    break

    def find_anchor(raw: str | None) -> str | None:
        if not raw:
            return None
        key = raw.lstrip("#")
        return bookmarks.get(key) or bookmarks.get(unquote(key))

    def convert_target(inline: dict[str, Any]) -> None:
        raw = inline.pop("_raw_link", None)
        if raw is None:
            return
        href = str(raw.get("href") or "").strip()
        anchor_hint = str(raw.get("anchor") or "").lstrip("#") or None
        origin = raw.get("origin") or source_format
        # Internal anchor: w:hyperlink/@w:anchor, or #fragment without a path.
        if not href or href.startswith("#"):
            wanted = anchor_hint or (unquote(href[1:]) if href.startswith("#") else "")
            target_anchor = find_anchor(wanted)
            if target_anchor:
                inline["target"] = {"kind": "internal_anchor", "status": "resolved", "anchor": target_anchor}
            else:
                inline["target"] = {"kind": "internal_anchor", "status": "unresolved",
                                    "reason": "目标在当前文档中找不到"}
            return
        try:
            split = urlsplit(href)
        except ValueError:
            inline["target"] = {"kind": "unresolved", "status": "unresolved", "reason": "链接地址无法识别"}
            return
        scheme = split.scheme.lower()
        if scheme in ("http", "https", "mailto"):
            # Strip whitespace/control chars; never auto-open, only explicit click in reader.
            clean = "".join(ch for ch in href if ord(ch) >= 32).strip()
            if scheme == "mailto" or split.netloc:
                inline["target"] = {"kind": "external_url", "status": "resolved", "href": clean, "scheme": scheme}
            else:
                inline["target"] = {"kind": "unresolved", "status": "unresolved", "reason": "外部链接格式不安全"}
            return
        if scheme in ("javascript", "data", "vbscript", "ms-msdt") or scheme.startswith("repertorium"):
            inline["target"] = {"kind": "unresolved", "status": "unresolved", "reason": "不安全的链接协议"}
            return
        if scheme and scheme != "file":
            inline["target"] = {"kind": "unresolved", "status": "unresolved", "reason": "不支持的外部链接协议"}
            return
        # File paths, relative local links, and file:// links.
        href_path = href
        if scheme == "file":
            href_path = split.path or ""
            if split.netloc and split.netloc not in ("", "localhost"):
                href_path = "//" + split.netloc + href_path
        initial_anchor = anchor_hint
        if not initial_anchor and split.fragment and scheme != "file":
            initial_anchor = unquote(split.fragment)
        rel = _safe_local_rel(href_path, ctx)
        ext = posixpath.splitext(split.path.lower())[1]
        if rel:
            if ext in DOCUMENT_EXTENSIONS:
                inline["target"] = {
                    "kind": "local_document", "status": "pending",
                    "_lookup": {"rel_path": rel, "anchor_hint": initial_anchor},
                }
            else:
                inline["target"] = {
                    "kind": "local_asset", "status": "unresolved",
                    "reason": "本地附件或非文档目标尚未入库",
                    "_lookup": {"rel_path": rel, "anchor_hint": initial_anchor},
                }
        else:
            is_doc_target = ext in DOCUMENT_EXTENSIONS or not ext
            inline["target"] = {
                "kind": "local_document" if is_doc_target else "local_asset",
                "status": "unresolved", "reason": "目标尚未入库或链接不在受管来源内",
            }

    for block in blocks:
        for inline in block.get("inlines", []) or []:
            if isinstance(inline, dict) and inline.get("type") == "link":
                convert_target(inline)
        if block.get("type") == "link_list":
            for inline in block.get("inlines", []) or []:
                convert_target(inline)

    # Build a nested outline from real heading levels.
    root_children: list[dict[str, Any]] = []
    stack: list[dict[str, Any]] = []
    for item in outline_flat:
        node = dict(item)
        node["children"] = []
        while stack and stack[-1]["level"] >= node["level"]:
            stack.pop()
        if stack:
            stack[-1]["children"].append(node)
        else:
            root_children.append(node)
        stack.append(node)

    content = {
        "contract": "1.0",
        "title": title,
        "title_source": title_source,
        "blocks": blocks,
        "outline": root_children,
        "bookmarks": bookmarks,
    }
    return {
        "title": title,
        "source_format": source_format,
        "converter": converter,
        "blocks": blocks,
        "outline": root_children,
        "outline_flat": outline_flat,
        "bookmarks": bookmarks,
        "content": content,
        "tables": tables,
        "assets": assets,
        "warnings": warnings,
    }


def inline_text(inlines: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for node in inlines:
        typ = node.get("type")
        if typ == "text":
            parts.append(str(node.get("text") or ""))
        elif typ == "link":
            parts.append(inline_text(node.get("children") or []))
        elif typ == "image":
            if node.get("role") == "decorative":
                continue
            alt = str(node.get("alt") or "")
            if alt:
                parts.append(alt)
    return "".join(parts)


def trim_inlines(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    nodes = list(nodes)
    if nodes and nodes[0].get("type") == "text":
        nodes[0] = dict(nodes[0])
        nodes[0]["text"] = str(nodes[0].get("text") or "").lstrip()
    if nodes and nodes[-1].get("type") == "text":
        nodes[-1] = dict(nodes[-1])
        nodes[-1]["text"] = str(nodes[-1].get("text") or "").rstrip()
    return [n for n in nodes if n.get("type") != "text" or str(n.get("text") or "")]


def plain_inlines(text: str, marks: list[str] | None = None) -> list[dict[str, Any]]:
    if not text:
        return []
    return [{"type": "text", "text": text, "marks": list(marks or [])}]


def text_of_cell(cell: dict[str, Any]) -> str:
    return str(cell.get("display") if cell.get("display") is not None else cell.get("value", ""))
