from __future__ import annotations

import datetime as _dt
import posixpath
import re
import zipfile
from decimal import Decimal, InvalidOperation
from typing import Any
from xml.etree import ElementTree as ET

from .parser_common import (
    ParseContext, ParseError, finalize_document, make_table, plain_inlines, text_cell, warning,
)
from .util import column_index, column_letter, parse_a1

S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PR = "{http://schemas.openxmlformats.org/package/2006/relationships}"
REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
MAX_XML = 512 * 1024 * 1024
MAX_ENTRIES = 30000
MAX_UNCOMPRESSED = 2 * 1024 * 1024 * 1024
MAX_CELLS_PER_SHEET = 8_000_000

BUILTIN_DATE_IDS = set(range(14, 23)) | {27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 45, 46, 47, 50, 51, 52, 53, 54, 55, 56, 57, 58}
BUILTIN_TIME_ONLY_IDS = {18, 19, 20, 21, 45, 46, 47}
BUILTIN_DATETIME_IDS = {22}


def _read(zf: zipfile.ZipFile, name: str, limit: int = MAX_XML) -> bytes | None:
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    if info.file_size > limit:
        raise ParseError("part_too_large", "工作簿内部文件过大，已停止解析")
    data = zf.read(info)
    if len(data) > limit:
        raise ParseError("part_too_large", "工作簿内部文件过大，已停止解析")
    return data


def _xml(zf: zipfile.ZipFile, name: str, limit: int = MAX_XML) -> ET.Element | None:
    data = _read(zf, name, limit)
    if data is None:
        return None
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise ParseError("bad_xml", "工作簿内部 XML 无法解析：" + str(exc))


def _rels(zf: zipfile.ZipFile, part: str) -> dict[str, str]:
    base = posixpath.dirname(part)
    name = posixpath.join(base, "_rels", posixpath.basename(part) + ".rels")
    root = _xml(zf, name)
    out: dict[str, str] = {}
    if root is None:
        return out
    for rel in root.findall(REL + "Relationship"):
        out[rel.get("Id") or ""] = rel.get("Target") or ""
    return out


def _zip_part(base_dir: str, target: str) -> str | None:
    target = (target or "").replace("\\", "/")
    if target.startswith("/"):
        part = posixpath.normpath(target.lstrip("/"))
    else:
        part = posixpath.normpath(posixpath.join(base_dir, target))
    if part == ".." or part.startswith("../"):
        return None
    return part


def _format_is_date(code: str) -> tuple[bool, bool, bool]:
    """Return (is_date_or_time, has_time, has_date). Ignores literals and colour brackets."""
    if not code:
        return False, False, False
    # Remove quoted literals, escaped chars and bracket tokens not representing elapsed time.
    cleaned = re.sub(r'"[^"]*"', "", code)
    cleaned = re.sub(r"\\.", "", cleaned)
    cleaned = re.sub(r"\[[^\]]*\]", lambda m: "[h]" if m.group(0).lower() in ("[h]", "[hh]") else "", cleaned)
    low = cleaned.lower()
    has_date = bool(re.search(r"[yd]", low))
    has_time = bool(re.search(r"[hs]", low)) or bool(re.search(r"\[h\]", low))
    # A bare m can mean month or minute; with date markers it is date, with time markers it is time.
    if not has_date and not has_time and "m" in low:
        has_date = True
    if has_date and re.search(r"(?:h|\[h\]).*?(?:m|s)", low):
        has_time = True
    return (has_date or has_time), has_time, has_date


class StyleTable:
    def __init__(self, root: ET.Element | None):
        self.num_fmts: dict[int, str] = {}
        self.xfs: list[tuple[int, bool, bool, bool, bool]] = []
        if root is None:
            return
        for nf in root.findall(S + "numFmts/" + S + "numFmt"):
            try:
                nid = int(nf.get("numFmtId") or "0")
            except ValueError:
                continue
            self.num_fmts[nid] = nf.get("formatCode") or ""
        cell_xfs = root.find(S + "cellXfs")
        if cell_xfs is not None:
            for xf in cell_xfs.findall(S + "xf"):
                try:
                    nid = int(xf.get("numFmtId") or "0")
                except ValueError:
                    nid = 0
                code = self.num_fmts.get(nid, "")
                is_date = nid in BUILTIN_DATE_IDS
                has_time = nid in BUILTIN_TIME_ONLY_IDS or nid in BUILTIN_DATETIME_IDS
                time_only = nid in BUILTIN_TIME_ONLY_IDS
                if code:
                    d, t, hd = _format_is_date(code)
                    if not (nid in BUILTIN_DATE_IDS and not t):
                        is_date, has_time, time_only = d, t, (t and not hd)
                    elif nid in BUILTIN_TIME_ONLY_IDS:
                        time_only = True
                percent = "%" in code
                self.xfs.append((nid, bool(is_date), bool(has_time), percent, bool(time_only)))

    def style(self, idx: int | None) -> tuple[int, bool, bool, bool, bool]:
        if idx is None or idx < 0 or idx >= len(self.xfs):
            return (0, False, False, False, False)
        return self.xfs[idx]


def _excel_datetime(serial: float, date1904: bool, has_time: bool, time_only: bool) -> tuple[str, str]:
    try:
        if date1904:
            base = _dt.datetime(1904, 1, 1)
            value = base + _dt.timedelta(days=serial)
        else:
            # Excel's fictitious 1900-02-29: serials below 60 use the 1899-12-31 epoch.
            if serial < 60:
                value = _dt.datetime(1899, 12, 31) + _dt.timedelta(days=serial)
            else:
                value = _dt.datetime(1899, 12, 30) + _dt.timedelta(days=serial)
    except (OverflowError, ValueError):
        return str(serial), str(serial)
    # Round to nearest second to undo floating serial noise.
    value = (value + _dt.timedelta(milliseconds=500)).replace(microsecond=0)
    frac = abs(serial - int(serial))
    show_time = has_time or frac > 1e-9 or time_only
    if time_only:
        disp = value.strftime("%H:%M:%S")
        return disp, disp
    if show_time:
        disp = value.strftime("%Y-%m-%d %H:%M:%S")
        return value.isoformat(timespec="seconds"), disp
    disp = value.strftime("%Y-%m-%d")
    return value.date().isoformat(), disp


def _cell_from_xml(c: ET.Element, shared: list[str], styles: StyleTable, date1904: bool) -> dict[str, Any] | None:
    ctype = c.get("t") or ""
    f_el = c.find(S + "f")
    formula = (f_el.text or "").strip() if f_el is not None else ""
    if not formula and f_el is not None:
        # Shared formula followers carry only si; retain an explicit marker instead of blank.
        formula = "SHARED%s" % (f_el.get("si") or "")
        formula = "={shared si=%s}" % (f_el.get("si") or "")
    v_el = c.find(S + "v")
    raw_v = v_el.text if v_el is not None else None
    has_cached = v_el is not None
    is_el = c.find(S + "is")
    try:
        sidx = int(c.get("s") or "0")
    except ValueError:
        sidx = 0
    _nid, is_date, has_time, percent, time_only = styles.style(sidx)
    base: dict[str, Any]
    if ctype == "s":
        try:
            value = shared[int(raw_v or "0")]
        except (ValueError, IndexError):
            value = ""
        base = text_cell(value)
        has_cached = v_el is not None
    elif ctype == "inlineStr":
        value = "".join(t.text or "" for t in is_el.iter(S + "t")) if is_el is not None else (raw_v or "")
        base = text_cell(value)
    elif ctype in ("str", "d"):
        value = raw_v or ""
        base = text_cell(value)
    elif ctype == "b":
        if raw_v is None:
            base = text_cell("")
        else:
            b = raw_v.strip() in ("1", "true", "TRUE")
            base = {"type": "boolean", "value": b, "display": "TRUE" if b else "FALSE"}
            has_cached = True
    elif ctype == "e":
        base = {"type": "error", "value": raw_v or "", "display": raw_v or ""}
    else:
        if raw_v is not None and raw_v.strip() != "":
            raw = raw_v.strip()
            if is_date:
                try:
                    serial = float(raw)
                    machine, display = _excel_datetime(serial, date1904, has_time, time_only)
                    base = {"type": "date", "value": machine, "raw": raw, "display": display}
                except ValueError:
                    base = text_cell(raw)
            elif percent:
                try:
                    val = Decimal(raw) * Decimal(100)
                    display = format(val.normalize(), "f") + "%"
                    base = {"type": "number", "value": raw, "raw": raw, "display": display}
                except InvalidOperation:
                    base = {"type": "number", "value": raw, "raw": raw, "display": raw}
            else:
                base = {"type": "number", "value": raw, "raw": raw, "display": raw}
        else:
            base = {"type": "blank", "value": None, "display": ""}
            has_cached = False if formula else has_cached
    if formula:
        base["formula"] = formula
        base["has_cached"] = bool(has_cached)
        if not has_cached:
            base["type"] = "formula"
            base["value"] = None
            base["display"] = "=" + formula + "（未计算）"
    # A parsed empty string is still a value; cells with no value/formula are padding, not stored.
    if not formula and base.get("type") == "blank":
        return None
    return base


class XlsxParser:
    def __init__(self, path: str, ctx: ParseContext, *, original_title: str, source_format: str,
                 converter: str = "", actual_format: str = "xlsx"):
        self.path = path
        self.ctx = ctx
        self.original_title = original_title
        self.source_format = source_format
        self.converter = converter
        self.actual_format = actual_format
        self.tables: list[dict[str, Any]] = []
        self.warnings: list[dict[str, Any]] = []
        self.assets: list[dict[str, Any]] = []
        self.blocks: list[dict[str, Any]] = []

    def parse(self) -> dict[str, Any]:
        try:
            zf = zipfile.ZipFile(self.path)
        except (OSError, zipfile.BadZipFile) as exc:
            raise ParseError("not_ooxml", "不是有效的 XLSX/WPS 表格包：" + str(exc))
        with zf:
            infos = zf.infolist()
            if len(infos) > MAX_ENTRIES or sum(i.file_size for i in infos) > MAX_UNCOMPRESSED:
                raise ParseError("too_large_uncompressed", "工作簿解包后体积或条目数过大，已拒绝解析")
            wroot = _xml(zf, "xl/workbook.xml")
            if wroot is None:
                raise ParseError("missing_workbook", "工作簿缺少 xl/workbook.xml")
            rels = _rels(zf, "xl/workbook.xml")
            wpr = wroot.find(S + "workbookPr")
            date1904 = bool(wpr is not None and str(wpr.get("date1904") or "").lower() in ("1", "true"))
            shared: list[str] = []
            ss_root = _xml(zf, "xl/sharedStrings.xml")
            if ss_root is not None:
                for si in ss_root.findall(S + "si"):
                    shared.append("".join(t.text or "" for t in si.iter(S + "t")))
            styles = StyleTable(_xml(zf, "xl/styles.xml"))
            sheets = wroot.findall(S + "sheets/" + S + "sheet")
            for sheet_index, sheet in enumerate(sheets, 1):
                name = sheet.get("name") or ("工作表%d" % sheet_index)
                rid = sheet.get(R + "id") or ""
                target = rels.get(rid) or ""
                part = _zip_part("xl", target)
                if not part:
                    self.warnings.append(warning(
                        "sheet_unreadable", "工作表“%s”的部件路径无法解析，未转换" % name,
                        scope={"sheet": name}, completeness=True,
                    ))
                    continue
                state = (sheet.get("state") or "visible").lower()
                hidden = state in ("hidden", "veryhidden", "very hidden")
                root = _xml(zf, part)
                if root is None:
                    self.warnings.append(warning(
                        "sheet_unreadable", "工作表“%s”的内容缺失，未转换" % name,
                        scope={"sheet": name}, completeness=True,
                    ))
                    continue
                if root.find(S + "sheetData") is None:
                    continue
                table = self._parse_sheet(root, name, hidden, shared, styles, date1904)
                if table is None:
                    continue
                self.tables.append(table)
                self.blocks.append({"type": "heading", "level": 1, "text": name, "inlines": plain_inlines(name)})
                # A heading with no inlines still renders; plain_inlines returns [] for empty name,
                # but sheet names are non-empty.
                caption = ""
                if hidden:
                    caption = "隐藏工作表"
                self.blocks.append({"type": "table_ref", "table_id": table["id"], "caption": caption})
                if hidden:
                    self.warnings.append(warning(
                        "hidden_sheet_included", "工作表“%s”在源文件中处于隐藏状态，已保留并标出" % name,
                        scope={"sheet": name, "table_id": table["id"]}, completeness=False,
                    ))
                for tag, code, message in (
                    ("drawing", "sheet_drawing_not_converted", "含图片/图表/绘图的嵌入内容，P0 未转换这些对象"),
                    ("legacyDrawing", "sheet_drawing_not_converted", "含旧式绘图的嵌入内容，P0 未转换这些对象"),
                    ("oleObjects", "sheet_ole_not_converted", "含嵌入对象（OLE），P0 未转换对象内部内容"),
                    ("controls", "sheet_controls_not_converted", "含表单控件，P0 未转换控件内容"),
                ):
                    if root.find(S + tag) is not None:
                        self.warnings.append(warning(
                            code, "工作表“%s”%s" % (name, message),
                            scope={"sheet": name, "table_id": table["id"]}, completeness=True,
                        ))
            title = self.original_title
            core = _xml(zf, "docProps/core.xml")
            if core is not None:
                t = core.find("{http://purl.org/dc/elements/1.1/}title")
                if t is not None and (t.text or "").strip():
                    title = (t.text or "").strip()
            parsed = finalize_document(
                self.ctx, title=title, blocks=self.blocks, tables=self.tables, assets=self.assets,
                warnings=self.warnings, source_format=self.source_format, converter=self.converter,
                title_source="metadata" if title != self.original_title else "filename",
            )
            parsed["meta"] = {"actual_format": self.actual_format, "date1904": date1904}
            return parsed

    def _parse_sheet(self, root: ET.Element, name: str, hidden: bool, shared: list[str],
                     styles: StyleTable, date1904: bool) -> dict[str, Any] | None:
        cells_by_row: dict[int, dict[int, dict[str, Any]]] = {}
        min_col = 10**9
        max_col = -1
        cell_count = 0
        sheet_data = root.find(S + "sheetData")
        if sheet_data is None:
            return None
        for row in sheet_data.findall(S + "row"):
            try:
                orig_r = int(row.get("r") or "0")
            except ValueError:
                orig_r = 0
            if orig_r <= 0:
                orig_r = len(cells_by_row) + 1
            col_cursor = 0
            row_cells: dict[int, dict[str, Any]] = {}
            for c in row.findall(S + "c"):
                ref = c.get("r") or ""
                pos = parse_a1(ref)
                if pos:
                    _r, col = pos
                else:
                    col = col_cursor
                col_cursor = col + 1
                cell = _cell_from_xml(c, shared, styles, date1904)
                if cell is None:
                    continue
                row_cells[col] = cell
                cell_count += 1
                if cell_count > MAX_CELLS_PER_SHEET:
                    raise ParseError("too_many_cells", "工作表“%s”的非空单元格过多，超过安全解析上限" % name)
                if col < min_col:
                    min_col = col
                if col > max_col:
                    max_col = col
            if row_cells:
                cells_by_row[orig_r] = row_cells
        if not cells_by_row:
            return None
        # Merged ranges. Only keep those anchored in a stored row/cell; blank continuation rows
        # are not invented. The label always uses original source coordinates.
        merges_raw: list[tuple[int, int, int, int, str]] = []
        merge_root = root.find(S + "mergeCells")
        if merge_root is not None:
            for mc in merge_root.findall(S + "mergeCell"):
                ref = mc.get("ref") or ""
                if ":" not in ref:
                    continue
                a, b = ref.split(":", 1)
                pa, pb = parse_a1(a), parse_a1(b)
                if not pa or not pb:
                    continue
                r1, c1 = pa[0] + 1, pa[1]
                r2, c2 = pb[0] + 1, pb[1]
                if r1 > r2:
                    r1, r2 = r2, r1
                if c1 > c2:
                    c1, c2 = c2, c1
                if r1 not in cells_by_row or c1 not in cells_by_row[r1]:
                    continue
                merges_raw.append((r1, r2, c1, c2, "%s%d:%s%d" % (
                    column_letter(c1), r1, column_letter(c2), r2,
                )))
                min_col = min(min_col, c1)
                max_col = max(max_col, c2)
        # Keep only content rows; merges are mapped to available row indices.
        orig_rows = sorted(cells_by_row.keys())
        row_index_of = {orig: idx for idx, orig in enumerate(orig_rows)}
        col_count = max_col - min_col + 1
        rows: list[dict[str, Any]] = []
        for orig_r in orig_rows:
            cells = [text_cell("") for _ in range(col_count)]
            for col, cell in cells_by_row[orig_r].items():
                if 0 <= col - min_col < col_count:
                    cells[col - min_col] = cell
            rows.append({"original_row": orig_r, "cells": cells})
        merges: list[dict[str, Any]] = []
        for r1, r2, c1, c2, label in merges_raw:
            rs = row_index_of.get(r1)
            if rs is None:
                continue
            # Map end to the last stored row not beyond the merge's end row.
            candidates = [idx for orig, idx in row_index_of.items() if r1 <= orig <= r2]
            re_ = max(candidates) if candidates else rs
            merges.append({
                "row_start": rs, "row_end": re_, "col_start": c1 - min_col, "col_end": c2 - min_col,
                "range_label": label,
            })
        # The first non-empty row is a presentation hint if it looks like labels rather than numbers.
        headers: list[int] = []
        first = rows[0]["cells"] if rows else []
        nonempty = [c for c in first if c.get("type") not in ("blank",) and str(c.get("display") or "").strip()]
        strings = [c for c in nonempty if c.get("type") in ("string", "date")]
        numeric = [c for c in nonempty if c.get("type") == "number"]
        if nonempty and strings and len(strings) >= len(numeric):
            headers = [0]
        return make_table(
            self.ctx, name=name, kind="sheet", rows=rows, col_count=col_count,
            origin_row=orig_rows[0], origin_col=min_col + 1, hidden=hidden, headers=headers,
            merges=merges, warnings=[], meta={"header_mode": "heuristic" if headers else "none", "state": "hidden" if hidden else "visible"},
        )


def parse_xlsx(path: str, ctx: ParseContext, *, original_title: str, source_format: str,
               converter: str = "", actual_format: str = "xlsx") -> dict[str, Any]:
    return XlsxParser(path, ctx, original_title=original_title, source_format=source_format,
                      converter=converter, actual_format=actual_format).parse()
