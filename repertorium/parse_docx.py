from __future__ import annotations

import os
import posixpath
import re
import zipfile
from typing import Any
from xml.etree import ElementTree as ET

from .parser_common import (
    ParseContext, ParseError, finalize_document, inline_text, make_table, text_cell, warning,
)

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
V = "{urn:schemas-microsoft-com:vml}"
PR = "{http://schemas.openxmlformats.org/package/2006/relationships}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
MAX_XML = 256 * 1024 * 1024
MAX_ENTRIES = 20000
RASTER_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".bmp": "image/bmp", ".webp": "image/webp", ".tif": "image/tiff", ".tiff": "image/tiff",
    ".emf": "image/x-emf", ".wmf": "image/x-wmf",
}


def _read_part(zf: zipfile.ZipFile, name: str, limit: int = MAX_XML) -> bytes | None:
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    if info.file_size > limit:
        raise ParseError("part_too_large", "文档内部文件过大，已停止解析")
    data = zf.read(info)
    if len(data) > limit:
        raise ParseError("part_too_large", "文档内部文件过大，已停止解析")
    return data


def _xml(zf: zipfile.ZipFile, name: str) -> ET.Element | None:
    data = _read_part(zf, name)
    if data is None:
        return None
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise ParseError("bad_xml", "Office 文档内部 XML 无法解析：" + str(exc))


def _rels(zf: zipfile.ZipFile, part: str) -> dict[str, dict[str, str]]:
    base = posixpath.dirname(part)
    rels_name = posixpath.join(base, "_rels", posixpath.basename(part) + ".rels")
    root = _xml(zf, rels_name)
    result: dict[str, dict[str, str]] = {}
    if root is None:
        return result
    for rel in root.findall(PR + "Relationship"):
        rid = rel.get("Id") or ""
        result[rid] = {
            "target": rel.get("Target") or "",
            "mode": rel.get("TargetMode") or "",
            "type": rel.get("Type") or "",
        }
    return result


def _part_for_rel(base_dir: str, target: str) -> str | None:
    target = (target or "").replace("\\", "/")
    if target.startswith("/"):
        part = posixpath.normpath(target.lstrip("/"))
    else:
        part = posixpath.normpath(posixpath.join(base_dir, target))
    if part == ".." or part.startswith("../") or part.startswith("/"):
        return None
    return part


def _val(el: ET.Element | None, default: str = "") -> str:
    return el.get(W + "val", default) if el is not None else default


def _on_off(el: ET.Element | None) -> bool:
    if el is None:
        return False
    val = el.get(W + "val")
    return str(val or "1").lower() not in ("0", "false", "off")


def _trim_inlines(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    nodes = list(nodes)
    while nodes and nodes[0].get("type") == "text" and not str(nodes[0].get("text") or ""):
        nodes.pop(0)
    while nodes and nodes[-1].get("type") == "text" and not str(nodes[-1].get("text") or ""):
        nodes.pop()
    if nodes and nodes[0].get("type") == "text":
        nodes[0] = dict(nodes[0])
        nodes[0]["text"] = str(nodes[0]["text"]).lstrip()
    if nodes and nodes[-1].get("type") == "text":
        nodes[-1] = dict(nodes[-1])
        nodes[-1]["text"] = str(nodes[-1]["text"]).rstrip()
    return [n for n in nodes if n.get("type") != "text" or str(n.get("text") or "")]


class DocxParser:
    def __init__(self, path: str, ctx: ParseContext, *, original_title: str,
                 source_format: str, converter: str = "", actual_format: str = "docx"):
        self.path = path
        self.ctx = ctx
        self.original_title = original_title
        self.source_format = source_format
        self.converter = converter
        self.actual_format = actual_format
        self.tables: list[dict[str, Any]] = []
        self.assets: list[dict[str, Any]] = []
        self.warnings: list[dict[str, Any]] = []
        self.blocks: list[dict[str, Any]] = []
        self.source_toc: list[dict[str, Any]] = []
        self.footnotes: dict[str, str] = {}
        self.endnotes: dict[str, str] = {}
        self.zf: zipfile.ZipFile | None = None
        self.rels: dict[str, dict[str, str]] = {}
        self.styles: dict[str, str] = {}
        self.numbering: dict[tuple[str, str], bool] = {}
        self._pending_bookmarks: list[str] = []
        self._warned_comments = False

    def parse(self) -> dict[str, Any]:
        try:
            zf = zipfile.ZipFile(self.path)
        except (OSError, zipfile.BadZipFile) as exc:
            raise ParseError("not_ooxml", "不是有效的 DOCX/WPS 文档包：" + str(exc))
        self.zf = zf
        try:
            infos = zf.infolist()
            if len(infos) > MAX_ENTRIES:
                raise ParseError("too_many_parts", "文档内部条目过多，已拒绝解析")
            if sum(i.file_size for i in infos) > 768 * 1024 * 1024:
                raise ParseError("too_large_uncompressed", "文档解包后体积过大，已拒绝解析")
            self.rels = _rels(zf, "word/document.xml")
            styles_root = _xml(zf, "word/styles.xml")
            if styles_root is not None:
                for style in styles_root.findall(W + "style"):
                    sid = style.get(W + "styleId") or ""
                    nm = style.find(W + "name")
                    if sid:
                        self.styles[sid] = (nm.get(W + "val") if nm is not None else sid) or sid
            numbering_root = _xml(zf, "word/numbering.xml")
            if numbering_root is not None:
                abstract: dict[str, dict[str, bool]] = {}
                for an in numbering_root.findall(W + "abstractNum"):
                    aid = an.get(W + "abstractNumId") or ""
                    lvls: dict[str, bool] = {}
                    for lvl in an.findall(W + "lvl"):
                        ilvl = lvl.get(W + "ilvl") or "0"
                        fmt = _val(lvl.find(W + "numFmt"), "decimal")
                        lvls[ilvl] = fmt.lower() != "bullet"
                    abstract[aid] = lvls
                for num in numbering_root.findall(W + "num"):
                    nid = num.get(W + "numId") or ""
                    aref = num.find(W + "abstractNumId")
                    aid = _val(aref, "")
                    for ilvl, ordered in abstract.get(aid, {}).items():
                        self.numbering[(nid, ilvl)] = ordered
            self._load_notes(zf, "word/footnotes.xml", "footnote", self.footnotes)
            self._load_notes(zf, "word/endnotes.xml", "endnote", self.endnotes)
            root = _xml(zf, "word/document.xml")
            if root is None:
                raise ParseError("missing_document", "文档缺少 word/document.xml")
            body = root.find(W + "body")
            if body is not None:
                self._walk(body)
                self._extract_textboxes(body)
            self._append_headers_footers()
            self._append_notes()
            if "word/comments.xml" in zf.namelist():
                comments = _xml(zf, "word/comments.xml")
                if comments is not None and len(list(comments)):
                    if not self._warned_comments:
                        self.warnings.append(warning(
                            "comments_not_converted", "文档包含批注，P0 未将批注正文转换进阅读内容",
                            scope={"part": "word/comments.xml"}, completeness=True,
                        ))
                        self._warned_comments = True
            if root.find(".//" + W + "del") is not None or root.find(".//" + W + "ins") is not None:
                self.warnings.append(warning(
                    "revisions_present", "文档含修订痕迹；已按当前可见文本收录，删改前的版本未单独还原",
                    completeness=False,
                ))
            title = self.original_title
            core = _xml(zf, "docProps/core.xml")
            if core is not None:
                t = core.find("{http://purl.org/dc/elements/1.1/}title")
                if t is not None and (t.text or "").strip():
                    title = (t.text or "").strip()
            parsed = finalize_document(
                self.ctx, title=title, blocks=self.blocks, tables=self.tables,
                assets=self.assets, warnings=self.warnings, source_format=self.source_format,
                converter=self.converter, title_source="metadata" if title != self.original_title else "filename",
            )
            # Source TOC fields are hints, not an authority. Flag stale entries without
            # inventing headings from them.
            stale_toc = 0
            for item in self.source_toc:
                anchor_name = str(item.get("anchor") or "")
                if anchor_name and anchor_name not in parsed.get("bookmarks", {}):
                    stale_toc += 1
            if stale_toc:
                parsed["warnings"].append(warning(
                    "toc_entry_unresolved", "原始目录中有 %d 个条目在当前文档里找不到目标；权威目录仅由真实标题生成" % stale_toc,
                    scope={"count": stale_toc}, completeness=False,
                ))
            parsed["meta"] = {"source_toc": self.source_toc, "actual_format": self.actual_format}
            return parsed
        finally:
            zf.close()
            self.zf = None

    def _load_notes(self, zf: zipfile.ZipFile, part: str, tag: str, target: dict[str, str]) -> None:
        root = _xml(zf, part)
        if root is None:
            return
        for note in root.findall(W + tag):
            nid = note.get(W + "id") or ""
            if not nid or nid in ("-1", "0"):
                continue
            lines: list[str] = []
            for p in note.findall(W + "p"):
                nodes = self._parse_inline_container(p, [])
                text = inline_text(_trim_inlines(nodes)).strip()
                if text:
                    lines.append(text)
            if lines:
                target[nid] = "\n".join(lines)

    def _style_name(self, style_id: str) -> str:
        return self.styles.get(style_id, style_id)

    def _heading_level(self, p: ET.Element, ppr: ET.Element | None) -> int:
        style_id = ""
        if ppr is not None:
            style_id = _val(ppr.find(W + "pStyle"))
        name = self._style_name(style_id)
        for candidate in (name, style_id):
            norm = candidate.strip().casefold().replace("_", " ")
            m = re.match(r"^(?:heading|标题)\s*([1-9])$", norm)
            if m:
                return min(9, int(m.group(1)))
            m = re.match(r"^(?:heading|标题)\s*([1-9])$", norm.replace(" ", ""))
            if m:
                return min(9, int(m.group(1)))
        if ppr is not None:
            ol = ppr.find(W + "outlineLvl")
            if ol is not None:
                try:
                    v = int(_val(ol, "-1"))
                    if 0 <= v <= 8:
                        return v + 1
                except ValueError:
                    pass
        return 0

    def _paragraph_style(self, p: ET.Element) -> tuple[str, ET.Element | None]:
        ppr = p.find(W + "pPr")
        style_id = _val(ppr.find(W + "pStyle")) if ppr is not None else ""
        return style_id, ppr

    def _is_toc_style(self, style_id: str) -> bool:
        name = self._style_name(style_id).strip().casefold()
        sid = style_id.strip().casefold()
        return bool(re.match(r"^(?:toc|目录)\s*[1-9]$", name) or re.match(r"^(?:toc|目录)\s*[1-9]$", sid))

    def _run_marks(self, r: ET.Element, base: list[str]) -> list[str]:
        marks = list(base)
        rpr = r.find(W + "rPr")
        if rpr is not None:
            if _on_off(rpr.find(W + "b")):
                marks.append("strong")
            if _on_off(rpr.find(W + "i")):
                marks.append("em")
            style = _val(rpr.find(W + "rStyle")).casefold()
            if "code" in style or "代码" in style:
                marks.append("code")
        return list(dict.fromkeys(marks))

    @staticmethod
    def _push_text(out: list[dict[str, Any]], text: str, marks: list[str]) -> None:
        if not text:
            return
        if out and out[-1].get("type") == "text" and out[-1].get("marks", []) == marks:
            out[-1]["text"] += text
        else:
            out.append({"type": "text", "text": text, "marks": list(marks)})

    def _extract_images(self, node: ET.Element, alt: str = "") -> None:
        # The caller receives inline nodes via _images list while parsing a run.
        pass

    def _add_image(self, out: list[dict[str, Any]], rid: str, alt: str) -> None:
        if not rid or self.zf is None:
            return
        rel = self.rels.get(rid)
        if not rel or rel.get("mode") == "External":
            return
        part = _part_for_rel("word", rel.get("target") or "")
        if not part:
            return
        ext = posixpath.splitext(part)[1].lower()
        mime = RASTER_MIME.get(ext)
        if not mime:
            self.warnings.append(warning(
                "image_not_converted", "文档含不支持的图片格式（%s），未转换" % (ext or "未知"),
                scope={"part": part}, completeness=True,
            ))
            out.append({"type": "image", "alt": alt, "status": "unavailable", "reason": "不支持的图片格式"})
            return
        try:
            data = _read_part(self.zf, part, limit=self.ctx.max_asset_bytes)
        except ParseError:
            data = None
        if not data:
            self.warnings.append(warning(
                "image_missing", "文档引用的图片无法读取", scope={"part": part}, completeness=True,
            ))
            out.append({"type": "image", "alt": alt, "status": "unavailable", "reason": "图片无法读取"})
            return
        asset = self.ctx.new_asset(data, mime)
        if not any(a["id"] == asset["id"] for a in self.assets):
            self.assets.append(asset)
        out.append({"type": "image", "asset_id": asset["id"], "alt": alt or "图片", "status": "resolved"})

    def _parse_run(self, r: ET.Element, out: list[dict[str, Any]], base_marks: list[str]) -> None:
        marks = self._run_marks(r, base_marks)
        for child in r:
            tag = child.tag
            if tag == W + "rPr":
                continue
            if tag == W + "t" or tag == M + "t":
                self._push_text(out, child.text or "", marks)
            elif tag == W + "tab":
                self._push_text(out, "\t", marks)
            elif tag in (W + "br", W + "cr"):
                self._push_text(out, "\n", marks)
            elif tag == W + "noBreakHyphen":
                self._push_text(out, "-", marks)
            elif tag == W + "softHyphen":
                continue
            elif tag == W + "footnoteReference":
                out.append({"type": "footnote_ref", "id": child.get(W + "id") or "", "label": "注"})
            elif tag == W + "endnoteReference":
                out.append({"type": "footnote_ref", "id": child.get(W + "id") or "", "label": "尾注"})
            elif tag in (W + "drawing", W + "pict", "{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent"):
                self._extract_run_visuals(child, out, marks)
            elif tag == W + "object":
                self.warnings.append(warning(
                    "embedded_object", "文档含嵌入对象，P0 未转换对象内部内容", completeness=True,
                ))
            elif tag == W + "sym":
                self._push_text(out, child.get(W + "char") or "", marks)
            elif tag == W + "instrText" or tag == W + "delText":
                continue
            elif tag == W + "commentReference":
                if not self._warned_comments:
                    self.warnings.append(warning(
                        "comments_not_converted", "文档含批注，P0 未将批注正文转换进阅读内容",
                        completeness=True,
                    ))
                    self._warned_comments = True
            elif tag == W + "rPrChange":
                continue
            elif len(child):
                self._parse_run(child, out, marks)

    def _extract_run_visuals(self, node: ET.Element, out: list[dict[str, Any]], marks: list[str]) -> None:
        if node.tag.endswith("AlternateContent"):
            ns = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
            branch = node.find(ns + "Choice") or node.find(ns + "Fallback")
            if branch is not None:
                for child in branch:
                    if child.tag in (W + "drawing", W + "pict"):
                        self._extract_run_visuals(child, out, marks)
            return
        alt = ""
        doc_pr = next(node.iter(WP + "docPr"), None)
        if doc_pr is not None:
            alt = doc_pr.get("descr") or doc_pr.get("title") or doc_pr.get("name") or ""
        seen: set[str] = set()
        for el in node.iter():
            rid = ""
            if el.tag == A + "blip":
                rid = el.get(R + "embed") or el.get(R + "link") or ""
            elif el.tag == V + "imagedata":
                rid = el.get(R + "id") or ""
            if rid and rid not in seen:
                seen.add(rid)
                self._add_image(out, rid, alt)
        if next(node.iter("{http://schemas.openxmlformats.org/drawingml/2006/chart}chart"), None) is not None:
            self.warnings.append(warning(
                "chart_not_fully_converted", "文档含图表，P0 仅保留可读取的文字/图片，不还原图表数据",
                completeness=True,
            ))

    def _parse_inline_container(self, node: ET.Element, marks: list[str]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for child in node:
            tag = child.tag
            if tag == W + "r":
                self._parse_run(child, out, marks)
            elif tag == W + "hyperlink":
                rid = child.get(R + "id") or ""
                anchor = child.get(W + "anchor") or ""
                rel = self.rels.get(rid) if rid else None
                href = (rel.get("target") or "") if rel else ""
                kids = self._parse_inline_container(child, marks)
                if kids:
                    out.append({
                        "type": "link",
                        "children": kids,
                        "_raw_link": {"href": href, "anchor": anchor, "origin": "docx"},
                    })
            elif tag == W + "fldSimple":
                kids = self._parse_inline_container(child, marks)
                instr = child.get(W + "instr") or ""
                match = re.search(r'HYPERLINK\s+(?:"([^"]+)"|(\S+))', instr, re.I)
                if match:
                    target = match.group(1) or match.group(2) or ""
                    am = re.search(r"\\l\s+\"([^\"]+)\"", instr)
                    out.append({
                        "type": "link", "children": kids,
                        "_raw_link": {"href": target, "anchor": am.group(1) if am else "", "origin": "docx"},
                    })
                else:
                    out.extend(kids)
            elif tag in (W + "ins", W + "smartTag", W + "customXml", W + "moveTo", W + "sdt"):
                container = child.find(W + "sdtContent") if tag == W + "sdt" else child
                if container is not None:
                    out.extend(self._parse_inline_container(container, marks))
            elif tag == W + "sdtContent":
                out.extend(self._parse_inline_container(child, marks))
            elif tag in (W + "del", W + "moveFrom", W + "bookmarkStart", W + "bookmarkEnd"):
                continue
            elif tag == W + "rPr":
                continue
            elif tag == W + "oMath":
                text = "".join(t.text or "" for t in child.iter(M + "t"))
                self._push_text(out, text, marks)
            elif tag in (W + "t", W + "instrText"):
                self._push_text(out, child.text or "", marks)
            elif len(child):
                out.extend(self._parse_inline_container(child, marks))
        return out

    def _collect_toc(self, node: ET.Element) -> None:
        for h in node.iter(W + "hyperlink"):
            label = "".join(t.text or "" for t in h.iter(W + "t")).strip()
            anchor = h.get(W + "anchor") or ""
            if label or anchor:
                self.source_toc.append({"label": label, "anchor": anchor})
        if not list(node.iter(W + "hyperlink")):
            for p in node.iter(W + "p"):
                label = "".join(t.text or "" for t in p.iter(W + "t")).strip()
                if label:
                    self.source_toc.append({"label": label, "anchor": ""})

    def _bookmarks_in(self, node: ET.Element) -> list[str]:
        names: list[str] = []
        for bm in node.iter(W + "bookmarkStart"):
            name = bm.get(W + "name") or ""
            if name and not name.startswith("_GoBack"):
                names.append(name)
        return names

    def _walk(self, container: ET.Element, *, in_toc: bool = False) -> None:
        for child in container:
            tag = child.tag
            if tag == W + "p":
                self._handle_paragraph(child, in_toc=in_toc)
            elif tag == W + "tbl":
                self._handle_table(child)
            elif tag == W + "sdt":
                gallery = ""
                for g in child.iter(W + "docPartGallery"):
                    gallery = _val(g)
                    break
                is_toc = in_toc or ("table of contents" in gallery.casefold()) or ("目录" in gallery)
                content = child.find(W + "sdtContent")
                if content is not None:
                    if is_toc:
                        self._collect_toc(content)
                        self._walk(content, in_toc=True)
                    else:
                        self._walk(content, in_toc=in_toc)
            elif tag == W + "bookmarkStart":
                name = child.get(W + "name") or ""
                if name and not name.startswith("_GoBack"):
                    self._pending_bookmarks.append(name)
            elif tag in (W + "ins", W + "customXml", W + "smartTag", W + "moveTo"):
                self._walk(child, in_toc=in_toc)
            elif tag == W + "altChunk":
                self.warnings.append(warning(
                    "altchunk_not_converted", "文档含外部嵌入块（altChunk），P0 未转换",
                    completeness=True,
                ))
            elif tag in (W + "sectPr", W + "bookmarkEnd", W + "del", W + "moveFrom"):
                continue

    def _handle_paragraph(self, p: ET.Element, *, in_toc: bool = False) -> None:
        style_id, ppr = self._paragraph_style(p)
        if in_toc or self._is_toc_style(style_id):
            if not in_toc:
                self._collect_toc(p)
            return
        nodes = _trim_inlines(self._parse_inline_container(p, []))
        if not nodes:
            # A bookmark may sit in an otherwise empty paragraph before content.
            self._pending_bookmarks.extend(b for b in self._bookmarks_in(p) if b not in self._pending_bookmarks)
            return
        text = inline_text(nodes).strip()
        names = self._pending_bookmarks + [b for b in self._bookmarks_in(p) if b not in self._pending_bookmarks]
        self._pending_bookmarks = []
        level = self._heading_level(p, ppr)
        if level and text:
            block = {"type": "heading", "level": level, "text": text, "inlines": nodes, "_bookmarks": names}
        else:
            ordered, list_level = self._list_info(ppr, style_id)
            if ordered is not None or list_level:
                block = {
                    "type": "list_item", "ordered": bool(ordered), "level": list_level,
                    "inlines": nodes, "text": text, "_bookmarks": names,
                }
            else:
                block = {"type": "paragraph", "inlines": nodes, "text": text, "_bookmarks": names}
        # Empty text headings are not headings; list items with empty text are useless.
        if block["type"] == "heading" and not text:
            return
        if not text and not any(n.get("type") == "image" for n in nodes):
            return
        self.blocks.append(block)

    def _list_info(self, ppr: ET.Element | None, style_id: str) -> tuple[bool | None, int]:
        if ppr is not None:
            num = ppr.find(W + "numPr")
            if num is not None:
                nid = _val(num.find(W + "numId"))
                ilvl = _val(num.find(W + "ilvl"), "0")
                try:
                    lv = int(ilvl) + 1
                except ValueError:
                    lv = 1
                ordered = self.numbering.get((nid, ilvl))
                if ordered is None:
                    ordered = True
                return bool(ordered), lv
        name = self._style_name(style_id).casefold()
        if name.startswith("list") or name.startswith("列表"):
            m = re.search(r"([1-9])", name)
            return False, int(m.group(1)) if m else 1
        return None, 0

    def _cell_text(self, tc: ET.Element, *, nested_box: list[dict[str, Any]] | None = None) -> str:
        lines: list[str] = []
        for child in tc:
            if child.tag == W + "p":
                nodes = _trim_inlines(self._parse_inline_container(child, []))
                text = inline_text(nodes).strip()
                if text:
                    lines.append(text)
            elif child.tag == W + "tbl":
                sub = self._parse_table(child)
                if sub:
                    if nested_box is not None:
                        nested_box.append(sub)
                    lines.append("〔嵌套表：%s〕" % sub["name"])
            elif child.tag in (W + "sdt", W + "sdtContent", W + "customXml"):
                inner = self._cell_text(child, nested_box=nested_box)
                if inner:
                    lines.append(inner)
        return "\n".join(lines).strip()

    def _handle_table(self, tbl: ET.Element) -> None:
        table = self._parse_table(tbl)
        if table:
            self.tables.append(table)
            self.tables.extend(table.pop("_nested_tables", []))
            self.blocks.append({"type": "table_ref", "table_id": table["id"], "_bookmarks": self._pending_bookmarks})
            self._pending_bookmarks = []

    def _parse_table(self, tbl: ET.Element) -> dict[str, Any] | None:
        rows_el = [ch for ch in tbl if ch.tag == W + "tr"]
        if not rows_el:
            # rows can be wrapped in customXml/sdt
            rows_el = [tr for tr in tbl.iter(W + "tr") if tr is not tbl]
        if not rows_el:
            return None
        parsed_rows: list[list[dict[str, Any]]] = []
        header_rows: list[int] = []
        active_vertical: dict[int, dict[str, Any]] = {}
        merges: list[dict[str, Any]] = []
        nested_roots: list[tuple[int, int, dict[str, Any]]] = []
        for r_index, tr in enumerate(rows_el):
            row_cells: list[dict[str, Any]] = []
            col = 0
            trpr = tr.find(W + "trPr")
            if trpr is not None and trpr.find(W + "tblHeader") is not None:
                header_rows.append(r_index)
            continued: set[int] = set()
            started: set[int] = set()
            cells_el = [ch for ch in tr if ch.tag == W + "tc"]
            if not cells_el:
                cells_el = [tc for tc in tr.iter(W + "tc")]
            for tc in cells_el:
                tcpr = tc.find(W + "tcPr")
                span = 1
                vmerge = None
                if tcpr is not None:
                    try:
                        span = max(1, int(_val(tcpr.find(W + "gridSpan"), "1")))
                    except ValueError:
                        span = 1
                    vmerge = tcpr.find(W + "vMerge")
                while len(row_cells) < col + span:
                    row_cells.append(text_cell(""))
                vmode = ""
                if vmerge is not None:
                    vmode = vmerge.get(W + "val") or "continue"
                # Ensure gaps before this cell are blank cells.
                if vmode == "continue" and col in active_vertical:
                    active_vertical[col]["row_end"] = r_index
                    active_vertical[col]["col_end"] = max(active_vertical[col]["col_end"], col + span - 1)
                    continued.add(col)
                    col += span
                    continue
                box: list[dict[str, Any]] = []
                text = self._cell_text(tc, nested_box=box)
                row_cells[col] = text_cell(text)
                # Clear any placeholders covered horizontally.
                for c2 in range(col + 1, col + span):
                    row_cells[c2] = text_cell("")
                if box:
                    for sub in box:
                        nested_roots.append((r_index, col, sub))
                if vmode == "restart":
                    active_vertical[col] = {
                        "row_start": r_index, "row_end": r_index, "col_start": col, "col_end": col,
                    }
                    active_vertical[col]["col_end"] = col + span - 1
                    started.add(col)
                elif vmode not in ("continue",) and span > 1:
                    # Purely horizontal merge: complete within this row.
                    merges.append({"row_start": r_index, "row_end": r_index, "col_start": col, "col_end": col + span - 1})
                col += span
            # Keep a vertical merge alive while it is continuing or was just started.
            next_active: dict[int, dict[str, Any]] = {}
            for c0, merge in active_vertical.items():
                if c0 in continued or c0 in started:
                    next_active[c0] = merge
                elif merge["row_end"] > merge["row_start"]:
                    if merge not in merges:
                        merges.append(merge)
            active_vertical = next_active
            parsed_rows.append(row_cells)
        # A vertical merge may run through the last row; finalise any still-active ones.
        for merge in active_vertical.values():
            if merge["row_end"] > merge["row_start"] and merge not in merges:
                merges.append(merge)
        # De-duplicate merge dicts that may have been appended at start and continuation.
        unique_merges: list[dict[str, Any]] = []
        seen_merge: set[tuple[int, int, int, int]] = set()
        for m in merges:
            if m["row_end"] > 0 and (m["row_start"], m["row_end"], m["col_start"], m["col_end"]) not in seen_merge:
                key = (m["row_start"], m["row_end"], m["col_start"], m["col_end"])
                if key[0] != key[1] or key[2] != key[3]:
                    seen_merge.add(key)
                    unique_merges.append(m)
        max_cols = max((len(r) for r in parsed_rows), default=0)
        if max_cols <= 0:
            return None
        norm_rows: list[dict[str, Any]] = []
        for r_index, row in enumerate(parsed_rows):
            row = row + [text_cell("") for _ in range(max_cols - len(row))]
            norm_rows.append({"original_row": r_index + 1, "cells": row[:max_cols]})
        # Fill blank leading cells after a row that skipped columns: already represented by empty placeholders.
        if not header_rows and norm_rows:
            first = norm_rows[0]["cells"]
            nonempty = [c for c in first if str(c.get("display") or "").strip()]
            if len(nonempty) >= 2 and all(c.get("type") == "string" for c in nonempty):
                header_rows = [0]
        ctx = self.ctx
        name = "表格 %d" % (len(self.tables) + 1)
        # Allocate the parent ID before nested tables so nested rows can point at it.
        # make_table allocates an ID; use a provisional namespace by temporarily
        # constructing the parent first, then nested.
        meta: dict[str, Any] = {"header_mode": "explicit" if header_rows else "none"}
        parent = make_table(
            ctx, name=name, kind="doc_table", rows=norm_rows, col_count=max_cols,
            origin_row=1, origin_col=1, headers=header_rows, merges=unique_merges, meta=meta,
        )
        # Top-level nested tables get this parent's ID and cell coordinates.
        # Their own descendants already point at them.
        nested_flat: list[dict[str, Any]] = []
        for r_index, col, nested in nested_roots:
            nested["name"] = "嵌套表"
            nested["meta"]["parent_table_id"] = parent["id"]
            nested["meta"]["parent_row_index"] = r_index
            nested["meta"]["parent_col_index"] = col
            nested["meta"]["parent_row_original"] = r_index + 1
            nested["meta"]["parent_col_original"] = col + 1
            nested_flat.append(nested)
            nested_flat.extend(nested.pop("_nested_tables", []))
        parent["_nested_tables"] = nested_flat
        return parent

    def _extract_textboxes(self, body: ET.Element) -> None:
        textboxes = list(body.iter(W + "txbxContent"))
        if not textboxes:
            return
        lines: list[str] = []
        for tb in textboxes:
            for p in tb.iter(W + "p"):
                nodes = _trim_inlines(self._parse_inline_container(p, []))
                text = inline_text(nodes).strip()
                if text:
                    lines.append(text)
        if lines:
            self.blocks.append({
                "type": "callout", "title": "文本框", "text": "\n".join(lines),
                "inlines": [{"type": "text", "text": "\n".join(lines), "marks": []}],
            })
            self.warnings.append(warning(
                "textboxes_separated", "文本框内容已从正文中单独列出，未混入原版面位置",
                completeness=False,
            ))

    def _append_headers_footers(self) -> None:
        if self.zf is None:
            return
        groups: dict[str, list[str]] = {"页眉": [], "页脚": []}
        for rel in self.rels.values():
            typ = rel.get("type") or ""
            if rel.get("mode") == "External":
                continue
            kind = "页眉" if typ.endswith("/header") else "页脚" if typ.endswith("/footer") else ""
            if not kind:
                continue
            part = _part_for_rel("word", rel.get("target") or "")
            if not part:
                continue
            root = _xml(self.zf, part)
            if root is None:
                continue
            for p in root.iter(W + "p"):
                nodes = _trim_inlines(self._parse_inline_container(p, []))
                text = inline_text(nodes).strip()
                if text:
                    groups[kind].append(text)
        for kind, lines in groups.items():
            if lines:
                sep = " / "
                text = sep.join(dict.fromkeys(lines))
                self.blocks.append({
                    "type": "callout", "title": kind, "text": text,
                    "inlines": [{"type": "text", "text": text, "marks": []}],
                })

    def _append_notes(self) -> None:
        lines: list[str] = []
        for nid, text in self.footnotes.items():
            lines.append("〔注%s〕%s" % (nid, text))
        for nid, text in self.endnotes.items():
            lines.append("〔尾注%s〕%s" % (nid, text))
        if lines:
            text = "\n".join(lines)
            self.blocks.append({
                "type": "callout", "title": "脚注与尾注", "text": text,
                "inlines": [{"type": "text", "text": text, "marks": []}],
            })


def parse_docx(path: str, ctx: ParseContext, *, original_title: str, source_format: str,
               converter: str = "", actual_format: str = "docx") -> dict[str, Any]:
    parser = DocxParser(path, ctx, original_title=original_title, source_format=source_format,
                        converter=converter, actual_format=actual_format)
    parsed = parser.parse()
    return parsed
