from __future__ import annotations

import hashlib
from typing import Any

from .parser_common import inline_text
from .util import compact_json


def build_search_segments(title: str, blocks: list[dict[str, Any]],
                          tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    current_heading = ""
    for block in blocks:
        typ = block.get("type")
        if typ == "heading":
            current_heading = str(block.get("text") or "").strip()
            text = current_heading
            locator = {
                "kind": "heading", "block_id": block.get("id"), "anchor": block.get("anchor"),
                "heading_path": [current_heading] if current_heading else [],
            }
            kind = "heading"
        elif typ == "table_ref":
            # Table rows are indexed as precise row locators below.
            continue
        else:
            if typ in ("paragraph", "list_item", "quote"):
                text = str(block.get("text") or "").strip()
                if not text:
                    text = inline_text(block.get("inlines") or []).strip()
            elif typ == "callout":
                prefix = str(block.get("title") or "").strip()
                body = str(block.get("text") or "").strip()
                text = ((prefix + "：") if prefix else "") + body
            elif typ == "code":
                text = str(block.get("text") or "").strip()
            else:
                text = str(block.get("text") or inline_text(block.get("inlines") or [])).strip()
            locator = {
                "kind": "block", "block_id": block.get("id"), "anchor": block.get("anchor"),
                "heading_path": [current_heading] if current_heading else [],
            }
            kind = "body"
        if text.strip():
            segments.append({
                "kind": kind, "label": current_heading or title, "text": text,
                "locator": locator,
            })

    for table in tables:
        name = str(table.get("name") or "")
        headers = set(table.get("headers") or [])
        anchor = (table.get("meta") or {}).get("anchor")
        for row in table.get("rows") or []:
            cells = row.get("cells") or []
            displayed: list[str] = []
            for cell in cells:
                value = str(cell.get("display") if cell.get("display") is not None else cell.get("value") or "").strip()
                if value:
                    displayed.append(value)
            if not displayed:
                continue
            ri = int(row.get("row_index", 0))
            kind = "table_header" if ri in headers else "table_row"
            segments.append({
                "kind": kind, "label": name, "text": " ｜ ".join(displayed),
                "locator": {
                    "kind": "table_row", "table_id": table["id"], "table_name": name,
                    "row_index": ri, "original_row": row.get("original_row"),
                    "hidden_sheet": bool(table.get("hidden")), "anchor": anchor,
                },
            })
    return segments


def compute_content_hash(content: dict[str, Any], tables: list[dict[str, Any]],
                         assets: list[dict[str, Any]]) -> str:
    h = hashlib.sha256()
    h.update(b"repertorium-content-1\0")
    h.update(compact_json(content).encode("utf-8"))
    for table in tables:
        meta = {k: v for k, v in table.items() if k not in ("rows", "_nested_tables")}
        h.update(b"\0table\0")
        h.update(compact_json(meta).encode("utf-8"))
        for row in table.get("rows") or []:
            h.update(b"\0row\0")
            h.update(str(row.get("original_row")).encode("ascii"))
            h.update(b"\0")
            h.update(compact_json(row.get("cells") or []).encode("utf-8"))
    for asset in sorted(assets, key=lambda a: str(a.get("id"))):
        h.update(b"\0asset\0" + str(asset.get("id")).encode("ascii"))
    return h.hexdigest()


def build_stats(blocks: list[dict[str, Any]], tables: list[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[str, int] = {"blocks": len(blocks), "headings": 0, "paragraphs": 0, "tables": len(tables),
                              "table_rows": 0, "images": 0, "decorative_images": 0}
    for b in blocks:
        typ = b.get("type")
        if typ == "heading":
            counts["headings"] += 1
        elif typ in ("paragraph", "list_item", "quote"):
            counts["paragraphs"] += 1
        for inline in b.get("inlines") or []:
            if isinstance(inline, dict) and inline.get("type") == "image":
                if inline.get("role") == "decorative":
                    counts["decorative_images"] += 1
                else:
                    counts["images"] += 1
    for t in tables:
        counts["table_rows"] += len(t.get("rows") or [])
    return counts
