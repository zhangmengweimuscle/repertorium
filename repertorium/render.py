from __future__ import annotations

import html
import re
from typing import Any

from .links import resolve_target
from .parser_common import inline_text
from .paths import READING_SPEC
from .store import Store
from .util import column_letter

MD_SPECIAL = set("\\`*_[]")
PLACEHOLDER_IMG = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=="


def esc_md(text: Any) -> str:
    s = str(text if text is not None else "").replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    for ch in s:
        if ch in MD_SPECIAL:
            out.append("\\" + ch)
        elif ch == "<":
            out.append("&lt;")
        elif ch == ">":
            out.append("&gt;")
        elif ch == "&":
            out.append("&amp;")
        else:
            out.append(ch)
    return "".join(out).replace("\n", "<br>")


def _code_span(text: str) -> str:
    raw = str(text).replace("\n", " ")
    longest = max((len(m.group(0)) for m in re.finditer(r"`+", raw)), default=0)
    ticks = "`" * (longest + 1)
    pad = " " if raw.startswith("`") or raw.endswith("`") else ""
    return ticks + pad + raw + pad + ticks


def _external_href(href: str) -> str:
    return (href.replace(" ", "%20").replace("(", "%28").replace(")", "%29")
            .replace("<", "%3C").replace(">", "%3E").replace("\n", ""))


def _contains_decorative_image(nodes: list[dict[str, Any]] | None) -> bool:
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        if node.get("type") == "image" and node.get("role") == "decorative":
            return True
        if node.get("type") == "link" and _contains_decorative_image(node.get("children") or []):
            return True
    return False


def render_inlines_md(nodes: list[dict[str, Any]], store: Store) -> str:
    out: list[str] = []
    for node in nodes or []:
        typ = node.get("type")
        if typ == "text":
            raw = str(node.get("text") or "")
            marks = node.get("marks") or []
            if "code" in marks:
                out.append(_code_span(raw))
            else:
                value = esc_md(raw)
                if "em" in marks and value:
                    value = "*" + value + "*"
                if "strong" in marks and value:
                    value = "**" + value + "**"
                out.append(value)
        elif typ == "link":
            children = node.get("children") or []
            label = render_inlines_md(children, store)
            if not label.strip():
                if _contains_decorative_image(children):
                    continue
                label = "链接"
            target = resolve_target(node.get("target"), store)
            kind = target.get("kind")
            if target.get("status") == "resolved":
                if kind == "internal_anchor":
                    out.append("[%s](#%s)" % (label, target["anchor"]))
                elif kind == "external_url":
                    out.append("[%s](<%s>)" % (label, _external_href(str(target.get("href") or ""))))
                elif kind == "local_document":
                    anchor = str(target.get("target_anchor") or "").replace(" ", "%20")
                    href = "repertorium://document/%s?version=%s&anchor=%s" % (
                        target.get("document_id"), target.get("target_version_id"), anchor,
                    )
                    out.append("[%s](<%s>)" % (label, href))
                else:
                    out.append(label)
            else:
                reason = esc_md(target.get("reason") or "链接不可用")
                out.append("%s〔链接不可用：%s〕" % (label, reason))
        elif typ == "image":
            if node.get("role") == "decorative":
                continue
            alt = esc_md(node.get("alt") or "图片")
            if node.get("status") == "resolved" and node.get("asset_id"):
                out.append("![%s](/api/v1/assets/%s)" % (alt, node["asset_id"]))
            else:
                out.append("_%s_" % esc_md("〔图片：%s（%s）〕" % (node.get("alt") or "图片", node.get("reason") or "图片未转换")))
        elif typ == "footnote_ref":
            out.append("〔%s%s〕" % (esc_md(node.get("label") or "注"), esc_md(node.get("id") or "")))
        else:
            out.append(esc_md(inline_text([node])))
    return "".join(out)


def _cell_md_marker(table: dict[str, Any], row_index: int, col_index: int) -> str:
    for merge in table.get("merges") or []:
        if merge["row_start"] == row_index and merge["col_start"] == col_index:
            return "〔合%d〕" % int(merge.get("index", 1))
    return ""


def _display_cell(cell: dict[str, Any]) -> str:
    value = cell.get("display") if cell.get("display") is not None else cell.get("value")
    return "" if value is None else str(value)


def _escape_cell(text: str) -> str:
    s = str(text if text is not None else "").replace("\r\n", "\n").replace("\r", "\n")
    s = s.replace("\\", "\\\\").replace("|", "\\|")
    s = html.escape(s, quote=False)
    for ch in "*_`[]":
        s = s.replace(ch, "\\" + ch)
    return s.replace("\n", "<br>")


def _md_table_fragment(header: list[str], rows: list[list[str]]) -> list[str]:
    def fmt(cells: list[str]) -> str:
        return "| " + " | ".join(_escape_cell(c) for c in cells) + " |"
    lines = [fmt(header), "| " + " | ".join("---" for _ in header) + " |"]
    lines.extend(fmt(r) for r in rows)
    return lines


def render_table_md(table: dict[str, Any], store: Store, *, include_children: bool = True,
                    max_rows_per_fragment: int = 200, max_cols_per_fragment: int = 25) -> str:
    tid = table["id"]
    rows = list(store.iter_rows(tid))
    row_count = len(rows)
    col_count = int(table.get("col_count") or 0)
    if col_count <= 0:
        return ""
    header_indices = [int(i) for i in (table.get("headers") or []) if 0 <= int(i) < row_count]
    header_idx = header_indices[0] if header_indices else None
    header_row = rows[header_idx] if header_idx is not None else None
    data_rows = [r for r in rows if r["row_index"] != header_idx]
    merges = table.get("merges") or []
    merges_by_anchor = {(m["row_start"], m["col_start"]): m for m in merges}

    def text_at(row: dict[str, Any], col: int, marker_ok: bool = True) -> str:
        cells = row.get("cells") or []
        value = _display_cell(cells[col]) if col < len(cells) else ""
        if marker_ok:
            marker = _cell_md_marker(table, int(row["row_index"]), col)
            if marker:
                value = (value + " " + marker).strip()
        return value

    def base_header() -> list[str]:
        if header_row is not None:
            return [text_at(header_row, c) for c in range(col_count)]
        return ["列 " + column_letter(int(table.get("origin_col", 1)) - 1 + c) for c in range(col_count)]

    def merge_notes(row_indices: set[int], col_start: int, col_end: int) -> list[str]:
        notes: list[str] = []
        for m in merges:
            if m["row_start"] in row_indices and m["col_start"] <= col_end and m["col_end"] >= col_start:
                notes.append("- 合%d：%s（%d 行 × %d 列）" % (
                    int(m.get("index", 0)), m.get("range_label") or "", int(m.get("row_span", 0)), int(m.get("col_span", 0)),
                ))
        return notes

    col_ranges = [(s, min(col_count, s + max_cols_per_fragment) - 1)
                  for s in range(0, col_count, max_cols_per_fragment)]
    wide = len(col_ranges) > 1
    all_lines: list[str] = []
    for ci, (cs, ce) in enumerate(col_ranges):
        chunk_cols = list(range(cs, ce + 1))
        if wide:
            all_lines.append("*（宽表按列展示：第 %d–%d 列，共 %d 列；每片保留“原行号”列以便对齐。）*" % (cs + 1, ce + 1, col_count))
            all_lines.append("")
        header_cells = base_header()[cs:ce + 1]
        if wide:
            header_cells = ["原行号"] + header_cells
        # Row identity is repeated in every column fragment; data columns are never duplicated.
        data_fragments = [data_rows[s:s + max_rows_per_fragment] for s in range(0, len(data_rows), max_rows_per_fragment)]
        if not data_fragments:
            data_fragments = [[]]
        for fi, fragment in enumerate(data_fragments):
            if len(data_fragments) > 1:
                start = fi * max_rows_per_fragment + 1
                end = start + len(fragment) - 1
                all_lines.append("*（续表：第 %d–%d 条数据行，共 %d 条数据行。）*" % (start, end, len(data_rows)))
                all_lines.append("")
            out_rows: list[list[str]] = []
            for row in fragment:
                vals = [text_at(row, c) for c in chunk_cols]
                if wide:
                    vals = [str(row.get("original_row"))] + vals
                out_rows.append(vals)
            all_lines.extend(_md_table_fragment(header_cells, out_rows))
            row_ids = {int(r["row_index"]) for r in fragment}
            if header_row is not None:
                row_ids.add(int(header_row["row_index"]))
            notes = merge_notes(row_ids, cs, ce)
            if notes:
                all_lines.append("")
                all_lines.append("> 合并单元格说明（标记由阅读投影添加，不是原值）：")
                all_lines.extend("> " + n for n in notes)
            all_lines.append("")
    text = "\n".join(all_lines).rstrip()
    if include_children:
        children = store.child_tables(tid)
        for child in children:
            meta = child.get("meta") or {}
            text += "\n\n**嵌套表（位于父表第 %s 行第 %s 列）**\n\n%s" % (
                int(meta.get("parent_row_original", 0)), int(meta.get("parent_col_original", 0)),
                render_table_md(child, store, include_children=True),
            )
    return text


def _render_toc_md(items: list[dict[str, Any]], depth: int, lines: list[str]) -> None:
    for node in items:
        lines.append("%s- [%s](#%s)" % ("  " * depth, esc_md(node.get("title") or ""), node.get("anchor") or ""))
        _render_toc_md(node.get("children") or [], depth + 1, lines)


def render_markdown(doc: dict[str, Any], version: dict[str, Any], store: Store) -> str:
    content = version.get("content") or {}
    title = str(content.get("title") or doc.get("title") or "未命名文档")
    warnings = version.get("warnings") or []
    status = version.get("status") or "ready"
    lines: list[str] = ["# " + esc_md(title), ""]
    if status == "partial":
        lines.append("> **状态：部分可用（有内容未转换）**")
        lines.append(">")
        for w in warnings:
            if w.get("severity") == "completeness":
                lines.append("> - " + esc_md(w.get("message") or "有内容未转换"))
        lines.append("")
    elif warnings:
        lines.append("> **状态：可使用**（有提示，见文末和元数据）")
        lines.append("")
    lines.append("**目录**")
    lines.append("")
    outline = content.get("outline") or []
    if outline:
        _render_toc_md(outline, 0, lines)
    else:
        lines.append("*本文无标题目录。*")
    lines.append("")
    blocks = content.get("blocks") or []
    for block in blocks:
        typ = block.get("type")
        anchor = block.get("anchor")
        if typ != "heading" and anchor:
            lines.append('<a id="%s"></a>' % html.escape(str(anchor), quote=True))
            lines.append("")
        if typ == "heading":
            level = max(1, min(9, int(block.get("level", 1))))
            hashes = "#" * min(6, level + 1)
            lines.append('<a id="%s"></a>' % html.escape(str(anchor or ""), quote=True))
            lines.append("")
            lines.append(hashes + " " + (render_inlines_md(block.get("inlines") or [], store) if block.get("inlines") else esc_md(block.get("text") or "")))
            lines.append("")
        elif typ in ("paragraph", "quote", "list_item"):
            rendered = render_inlines_md(block.get("inlines") or [], store)
            if not rendered and block.get("text"):
                rendered = esc_md(block.get("text"))
            if not rendered:
                continue
            if typ == "list_item":
                indent = "  " * max(0, int(block.get("level", 1)) - 1)
                marker = "1. " if block.get("ordered") else "- "
                lines.append(indent + marker + rendered)
            elif typ == "quote":
                lines.append("> " + rendered.replace("<br>", "\n> "))
            else:
                lines.append(rendered)
            lines.append("")
        elif typ == "callout":
            title_text = esc_md(block.get("title") or "提示")
            body = render_inlines_md(block.get("inlines") or [], store) if block.get("inlines") else esc_md(block.get("text") or "")
            lines.append("> **%s**" % title_text)
            lines.append(">")
            lines.extend("> " + part for part in body.split("<br>"))
            lines.append("")
        elif typ == "code":
            raw = str(block.get("text") or "")
            longest = max((len(m.group(0)) for m in re.finditer(r"`{3,}", raw)), default=2)
            fence = "`" * (longest + 1)
            lines.append(fence + str(block.get("language") or ""))
            lines.extend(raw.split("\n"))
            lines.append(fence)
            lines.append("")
        elif typ == "separator":
            lines.append("---")
            lines.append("")
        elif typ == "table_ref":
            table = store.get_table(block.get("table_id") or "")
            if not table:
                lines.append("*〔表格数据不可用〕*")
                lines.append("")
                continue
            if table.get("hidden"):
                lines.append("> **隐藏工作表：** 下表来自源文件中处于隐藏状态的工作表。")
                lines.append("")
            if block.get("caption") and not table.get("hidden"):
                lines.append("*%s*" % esc_md(block["caption"]))
                lines.append("")
            lines.append(render_table_md(table, store))
            lines.append("")
        elif typ == "image":
            rendered = render_inlines_md([block], store)
            if rendered:
                lines.append(rendered)
                lines.append("")
        else:
            if block.get("text"):
                lines.append(esc_md(block.get("text")))
                lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("**资料信息**")
    lines.append("")
    lines.append("- 原始文件：%s" % esc_md(version.get("original_name") or doc.get("source_name") or ""))
    lines.append("- 格式：%s（实际解析为 %s）" % (esc_md(doc.get("format") or ""), esc_md(version.get("actual_format") or "")))
    lines.append("- 版本：%s" % esc_md(version.get("id") or ""))
    lines.append("- 原始件 SHA-256：%s" % esc_md(version.get("content_sha256") or ""))
    lines.append("- 完成时间：%s" % esc_md(version.get("completed_at") or ""))
    if version.get("converter"):
        lines.append("- 转换器：%s" % esc_md(version["converter"]))
    stats = version.get("stats") or {}
    lines.append("- 主要对象数：标题 %s，表格 %s，表格行 %s，图片 %s" % (
        stats.get("headings", 0), stats.get("tables", 0), stats.get("table_rows", 0), stats.get("images", 0),
    ))
    if int(stats.get("decorative_images") or 0) > 0:
        lines.append("- 装饰图：已识别并省略 %s 张（Logo/头像/隐藏副本）；图片资产仍保留" % stats.get("decorative_images"))
    for w in warnings:
        if w.get("severity") != "completeness":
            lines.append("- 提示：%s" % esc_md(w.get("message") or ""))
    lines.append("")
    return "\n".join(lines)


# ----------------------------------------------------------------- HTML preview

def _esc_html(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _inline_html(nodes: list[dict[str, Any]], store: Store) -> str:
    out: list[str] = []
    for node in nodes or []:
        typ = node.get("type")
        if typ == "text":
            text = _esc_html(node.get("text") or "").replace("\n", "<br>")
            marks = node.get("marks") or []
            if "code" in marks:
                text = "<code>%s</code>" % text
            if "em" in marks:
                text = "<em>%s</em>" % text
            if "strong" in marks:
                text = "<strong>%s</strong>" % text
            out.append(text)
        elif typ == "link":
            children = node.get("children") or []
            label = _inline_html(children, store)
            if not label:
                if _contains_decorative_image(children):
                    continue
                label = "链接"
            target = resolve_target(node.get("target"), store)
            if target.get("status") != "resolved":
                reason = _esc_html(target.get("reason") or "链接不可用")
                out.append('<span class="link-disabled" title="%s">%s <small>〔链接不可用：%s〕</small></span>' % (reason, label, reason))
            elif target.get("kind") == "internal_anchor":
                out.append('<a class="internal-link" href="#%s">%s</a>' % (_esc_html(target.get("anchor")), label))
            elif target.get("kind") == "external_url":
                out.append('<a class="external-link" href="%s" target="_blank" rel="noopener noreferrer nofollow">%s ↵</a>' % (
                    _esc_html(target.get("href") or ""), label))
            elif target.get("kind") == "local_document":
                out.append('<a class="doc-link" href="#" data-doc-id="%s" data-version-id="%s" data-anchor="%s">%s</a>' % (
                    _esc_html(target.get("document_id") or ""), _esc_html(target.get("target_version_id") or ""),
                    _esc_html(target.get("target_anchor") or ""), label))
            else:
                out.append(label)
        elif typ == "image":
            if node.get("role") == "decorative":
                continue
            alt = _esc_html(node.get("alt") or "图片")
            if node.get("status") == "resolved" and node.get("asset_id"):
                out.append('<img class="doc-image" data-asset-id="%s" alt="%s" src="%s">' % (
                    _esc_html(node["asset_id"]), alt, PLACEHOLDER_IMG))
            else:
                out.append('<span class="image-unavailable">〔图片：%s（%s）〕</span>' % (
                    alt, _esc_html(node.get("reason") or "图片未转换")))
        elif typ == "footnote_ref":
            out.append('<sup class="footnote-ref">〔%s%s〕</sup>' % (_esc_html(node.get("label") or "注"), _esc_html(node.get("id") or "")))
        else:
            out.append(_esc_html(inline_text([node])))
    return "".join(out)


def _outline_html(items: list[dict[str, Any]]) -> str:
    if not items:
        return '<p class="muted">本文无标题目录。</p>'
    parts = ["<ul>"]
    for node in items:
        parts.append('<li><a href="#%s">%s</a>%s</li>' % (
            _esc_html(node.get("anchor") or ""), _esc_html(node.get("title") or ""),
            _outline_html(node.get("children") or []) if node.get("children") else "",
        ))
    parts.append("</ul>")
    return "".join(parts)


def _preview_table_html(table: dict[str, Any], store: Store, *, max_rows: int = 100,
                        include_children: bool = True) -> str:
    tid = table["id"]
    row_count = int(table.get("row_count") or 0)
    col_count = int(table.get("col_count") or 0)
    # Fetch header rows plus enough data rows for the preview limit.
    fetch_n = min(row_count, max_rows + len(table.get("headers") or []))
    fetched = store.get_rows(tid, 0, fetch_n)
    if not fetched:
        return '<p class="muted">（空表）</p>'
    row_pos = {int(r["row_index"]): i for i, r in enumerate(fetched)}
    headers = set(int(i) for i in (table.get("headers") or []))
    merges = table.get("merges") or []
    merge_anchor: dict[tuple[int, int], dict[str, Any]] = {}
    covered: set[tuple[int, int]] = set()
    for m in merges:
        rs, re_, cs, ce = int(m["row_start"]), int(m["row_end"]), int(m["col_start"]), int(m["col_end"])
        if rs not in row_pos:
            continue
        # Clip rowspans to the fetched window.
        end_shown = min(re_, max(row_pos.keys()))
        if cs >= col_count or ce < 0:
            continue
        m2 = dict(m)
        m2["_rendered_rowspan"] = end_shown - rs + 1
        merge_anchor[(rs, cs)] = m2
        for rr in range(rs, end_shown + 1):
            for cc in range(cs, ce + 1):
                if rr == rs and cc == cs:
                    continue
                covered.add((rr, cc))
    parts = ['<div class="table-scroll"><table class="data-table"><tbody>']
    for row in fetched:
        ri = int(row["row_index"])
        parts.append('<tr data-row-index="%d" data-original-row="%s">' % (ri, _esc_html(row.get("original_row"))))
        tag = "th" if ri in headers else "td"
        for ci in range(col_count):
            if (ri, ci) in covered:
                continue
            cell = row["cells"][ci] if ci < len(row["cells"]) else {"display": ""}
            value = _esc_html(_display_cell(cell)).replace("\n", "<br>")
            attrs = ""
            m = merge_anchor.get((ri, ci))
            if m:
                span_c = int(m["col_end"]) - int(m["col_start"]) + 1
                span_r = int(m.get("_rendered_rowspan") or m.get("row_span") or 1)
                attrs = ' class="merged-cell"'
                if span_r > 1:
                    attrs += ' rowspan="%d"' % span_r
                if span_c > 1:
                    attrs += ' colspan="%d"' % span_c
            parts.append('<%s%s data-col-index="%d" data-col="%s">%s</%s>' % (
                tag, attrs, ci, _esc_html(column_letter(int(table.get("origin_col", 1)) - 1 + ci)), value, tag))
        parts.append("</tr>")
    parts.append("</tbody></table></div>")
    if row_count > len(fetched):
        parts.append('<p class="table-truncated">预览显示前 %d 行，源表共 %d 行；完整数据通过分页接口读取。</p>' % (len(fetched), row_count))
    html_text = "".join(parts)
    if include_children:
        for child in store.child_tables(tid):
            meta = child.get("meta") or {}
            html_text += '<div class="nested-table"><h4>嵌套表（父表第 %s 行第 %s 列）</h4>%s</div>' % (
                _esc_html(meta.get("parent_row_original", "")), _esc_html(meta.get("parent_col_original", "")),
                _preview_table_html(child, store, max_rows=max_rows, include_children=True),
            )
    return html_text


def render_preview_html(doc: dict[str, Any], version: dict[str, Any], store: Store,
                        *, max_rows: int = 100) -> str:
    content = version.get("content") or {}
    title = str(content.get("title") or doc.get("title") or "未命名文档")
    warnings = version.get("warnings") or []
    status = version.get("status") or "ready"
    parts: list[str] = ['<article class="doc-view" data-reading-spec="%s">' % _esc_html(READING_SPEC)]
    parts.append('<header class="doc-head"><h1>%s</h1>' % _esc_html(title))
    parts.append('<div class="doc-status"><span class="status-pill %s">%s</span>' % (
        "partial" if status == "partial" else "ready", "部分可用（有内容未转换）" if status == "partial" else "可使用"))
    if warnings:
        parts.append('<details class="warning-details"%s><summary>%d 条提示/警告</summary><ul>' % (
            " open" if status == "partial" else "", len(warnings)))
        for w in warnings:
            parts.append("<li>%s</li>" % _esc_html(w.get("message") or ""))
        parts.append("</ul></details>")
    parts.append("</div></header>")
    parts.append('<nav class="toc" aria-label="标题目录"><div class="toc-title">目录</div>%s</nav>' % _outline_html(content.get("outline") or []))
    parts.append('<main class="doc-body">')
    for block in content.get("blocks") or []:
        typ = block.get("type")
        anchor = str(block.get("anchor") or "")
        if typ == "heading":
            level = max(1, min(9, int(block.get("level", 1))))
            tag = "h%d" % min(6, level + 1)
            content_html = _inline_html(block.get("inlines") or [], store) if block.get("inlines") else _esc_html(block.get("text") or "")
            parts.append('<%s id="%s" class="section-heading level-%d">%s</%s>' % (
                tag, _esc_html(anchor), level, content_html, tag))
        elif typ == "paragraph":
            inner = _inline_html(block.get("inlines") or [], store)
            if inner:
                parts.append('<p id="%s">%s</p>' % (_esc_html(anchor), inner))
        elif typ == "list_item":
            inner = _inline_html(block.get("inlines") or [], store)
            if not inner:
                continue
            indent = "  " * max(0, int(block.get("level", 1)) - 1)
            marker = "1." if block.get("ordered") else "•"
            parts.append('<div id="%s" class="list-item level-%d" style="margin-left:%dpx"><span class="li-marker">%s</span>%s</div>' % (
                _esc_html(anchor), max(1, int(block.get("level", 1))), (max(1, int(block.get("level", 1))) - 1) * 22,
                marker, inner))
        elif typ == "quote":
            inner = _inline_html(block.get("inlines") or [], store) if block.get("inlines") else _esc_html(block.get("text") or "")
            if inner:
                parts.append('<blockquote id="%s">%s</blockquote>' % (_esc_html(anchor), inner))
        elif typ == "callout":
            body = _inline_html(block.get("inlines") or [], store) if block.get("inlines") else _esc_html(block.get("text") or "")
            parts.append('<aside id="%s" class="callout"><strong>%s</strong><div>%s</div></aside>' % (
                _esc_html(anchor), _esc_html(block.get("title") or "提示"), body))
        elif typ == "code":
            parts.append('<pre id="%s"><code>%s</code></pre>' % (_esc_html(anchor), _esc_html(block.get("text") or "")))
        elif typ == "separator":
            parts.append("<hr>")
        elif typ == "table_ref":
            table = store.get_table(block.get("table_id") or "")
            if not table:
                parts.append('<p class="muted">〔表格数据不可用〕</p>')
                continue
            parts.append('<section id="%s" class="table-block" data-table-id="%s">' % (_esc_html(anchor), _esc_html(table["id"])))
            if table.get("hidden"):
                parts.append('<div class="warning-inline">隐藏工作表：以下内容来自源文件中处于隐藏状态的工作表。</div>')
            if block.get("caption") and not table.get("hidden"):
                parts.append('<div class="table-caption">%s</div>' % _esc_html(block["caption"]))
            parts.append(_preview_table_html(table, store, max_rows=max_rows))
            parts.append("</section>")
        elif typ == "image":
            inner = _inline_html([block], store)
            if inner:
                parts.append('<p id="%s">%s</p>' % (_esc_html(anchor), inner))
        elif block.get("text"):
            parts.append('<p id="%s">%s</p>' % (_esc_html(anchor), _esc_html(block.get("text") or "")))
    parts.append("</main>")
    parts.append('<footer class="doc-meta"><strong>资料信息</strong><ul>')
    parts.append("<li>原始文件：%s</li>" % _esc_html(version.get("original_name") or doc.get("source_name") or ""))
    parts.append("<li>格式：%s（实际解析为 %s）</li>" % (_esc_html(doc.get("format") or ""), _esc_html(version.get("actual_format") or "")))
    parts.append("<li>版本：%s</li>" % _esc_html(version.get("id") or ""))
    parts.append("<li>原始件 SHA-256：<code>%s</code></li>" % _esc_html(version.get("content_sha256") or ""))
    parts.append("<li>完成时间：%s</li>" % _esc_html(version.get("completed_at") or ""))
    if version.get("converter"):
        parts.append("<li>转换器：%s</li>" % _esc_html(version["converter"]))
    stats = version.get("stats") or {}
    parts.append("<li>主要对象数：标题 %s，表格 %s，表格行 %s，图片 %s</li>" % (
        stats.get("headings", 0), stats.get("tables", 0), stats.get("table_rows", 0), stats.get("images", 0)))
    if int(stats.get("decorative_images") or 0) > 0:
        parts.append("<li>装饰图：已识别并省略 %s 张（Logo/头像/隐藏副本）；图片资产仍保留</li>" % stats.get("decorative_images"))
    parts.append("</ul></footer></article>")
    return "".join(parts)
