from __future__ import annotations

import os
import re
import zipfile
from pathlib import Path
from typing import Any

from .officeconv import convert_to_ooxml
from .parse_docx import parse_docx
from .parse_html import parse_html
from .parse_mhtml import parse_mhtml
from .parse_plain import parse_csv, parse_markdown, parse_text
from .parse_xlsx import parse_xlsx
from .parser_common import ParseContext, ParseError, warning
from .paths import DataPaths
from .util import extension_of

SUPPORTED_FORMATS = {"doc", "docx", "wps", "xls", "xlsx", "et", "csv", "html", "htm", "mht", "mhtml", "txt", "md"}
MIME_BY_FORMAT = {
    "doc": "application/msword", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "wps": "application/vnd.ms-works", "xls": "application/vnd.ms-excel",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "et": "application/vnd.ms-excel", "csv": "text/csv", "html": "text/html", "htm": "text/html",
    "mht": "multipart/related", "mhtml": "multipart/related",
    "txt": "text/plain", "md": "text/markdown",
}


def normalized_format(ext: str) -> str:
    ext = ext.lower().lstrip(".")
    if ext in ("mht", "mhtml"):
        return "mhtml"
    return "html" if ext == "htm" else ext


def detect_format(path: str, original_name: str) -> tuple[str, str, list[dict[str, Any]]]:
    """Return (declared_format, actual_kind, warnings).

    actual_kind is one of docx, xlsx, html, mhtml, txt, md, csv, legacy_word, legacy_excel,
    encrypted, unsupported.
    """
    ext = normalized_format(extension_of(original_name) or extension_of(path))
    warnings: list[dict[str, Any]] = []
    with open(path, "rb") as fh:
        head = fh.read(65536)
    if not head:
        raise ParseError("empty", "文件为空，没有可提取的内容")
    if len(head) >= 8 and head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        if ext in ("docx", "xlsx"):
            # OOXML files become OLE compound documents when encrypted/password protected.
            return ext, "encrypted", warnings
        if b"EncryptionInfo" in head or "EncryptionInfo".encode("utf-16le") in head or b"EncryptedPackage" in head:
            return ext, "encrypted", warnings
        if ext in ("xls", "et") or (ext in ("xlsx",) and not zipfile.is_zipfile(path)):
            return ext, "legacy_excel", warnings
        if ext in ("doc", "wps", "docx"):
            return ext, "legacy_word", warnings
        # Unknown extension but clearly a legacy Office file: refuse rather than guess.
        return ext, "unsupported", warnings
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(path) as zf:
                names = set(zf.namelist())
                if any(n.endswith("EncryptionInfo") or n == "EncryptionInfo" for n in names):
                    return ext, "encrypted", warnings
                if "word/document.xml" in names:
                    return ext, "docx", warnings
                if "xl/workbook.xml" in names:
                    return ext, "xlsx", warnings
        except (zipfile.BadZipFile, OSError):
            raise ParseError("corrupt_zip", "文件像是压缩的 Office 文档，但包已损坏")
        if ext in ("docx", "xlsx", "doc", "xls", "wps", "et"):
            raise ParseError("unsupported_format", "ZIP 内不是可识别的 DOCX/XLSX 文档")
        if ext in ("html", "htm"):
            # Some saved pages are zip archives. Dynamic/zip site bundles are out of P0.
            raise ParseError("unsupported_format", "HTML 是一个压缩站点包，不是可直接读取的单文件 HTML")
        return ext, "unsupported", warnings
    if head.startswith(b"%PDF") or head.lstrip().startswith(b"%PDF"):
        return ext, "unsupported", warnings
    if head.lstrip().startswith(b"{\\rtf"):
        return ext, "unsupported", warnings
    text_head = head.decode("utf-8", "ignore").lstrip("\ufeff \t\r\n").lower()
    html_like = text_head.startswith("<!doctype html") or "<html" in text_head or "<body" in text_head or "<table" in text_head or "<head" in text_head
    mime_like = (
        ("content-type:" in text_head and ("multipart/" in text_head or "text/html" in text_head))
        and ("mime-version:" in text_head or "content-location:" in text_head or "content-transfer-encoding:" in text_head)
    )
    if mime_like or (ext == "mhtml" and not html_like):
        return ext, "mhtml", warnings
    if ext in ("html", "htm") or html_like:
        return ext, "html", warnings
    if ext == "md":
        return ext, "md", warnings
    if ext == "csv":
        return ext, "csv", warnings
    if ext == "txt":
        return ext, "txt", warnings
    if ext in ("doc", "docx", "wps", "xls", "xlsx", "et"):
        # A text/csv file renamed as Office must not be guessed as Office.
        raise ParseError("format_mismatch", "文件扩展名是 %s，但内容不是可识别的 Office 文档" % (ext or "未知"))
    return ext or "unknown", "unsupported", warnings


def parse_file(path: str, original_name: str, ctx: ParseContext, paths: DataPaths, *,
               source_format: str | None = None, actual_kind: str | None = None,
               pre_warnings: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    declared = normalized_format(source_format or extension_of(original_name) or extension_of(path))
    if not actual_kind:
        declared, actual_kind, _ = detect_format(path, original_name)
    warnings = list(pre_warnings or [])
    original_title = os.path.splitext(os.path.basename(original_name))[0].strip() or "未命名文档"
    converter = ""
    actual_format = actual_kind
    if actual_kind == "encrypted":
        raise ParseError("encrypted", "这个 Office 文件已加密/受密码保护，P0 不支持解密，请先另存为未加密文件")
    if actual_kind == "unsupported":
        raise ParseError("unsupported_format", "不支持的文件格式或内容无法识别")
    if actual_kind in ("legacy_word", "legacy_excel"):
        converted, converter = convert_to_ooxml(path, paths, declared)
        actual_kind = "docx" if actual_kind == "legacy_word" else "xlsx"
        actual_format = actual_kind
        path = converted
    if actual_kind == "docx":
        parsed = parse_docx(path, ctx, original_title=original_title, source_format=declared,
                            converter=converter, actual_format="docx")
    elif actual_kind == "xlsx":
        parsed = parse_xlsx(path, ctx, original_title=original_title, source_format=declared,
                            converter=converter, actual_format="xlsx")
    elif actual_kind == "html":
        with open(path, "rb") as fh:
            data = fh.read()
        parsed = parse_html(data, ctx, original_title=original_title, source_format=declared or "html")
    elif actual_kind == "mhtml":
        parsed = parse_mhtml(path, ctx, original_title=original_title, source_format=declared or "mhtml")
    elif actual_kind == "md":
        with open(path, "rb") as fh:
            data = fh.read()
        parsed = parse_markdown(data, ctx, original_title=original_title)
    elif actual_kind == "csv":
        with open(path, "rb") as fh:
            data = fh.read()
        parsed = parse_csv(data, ctx, original_title=original_title, original_name=original_name)
    elif actual_kind == "txt":
        with open(path, "rb") as fh:
            data = fh.read()
        parsed = parse_text(data, ctx, original_title=original_title)
    else:
        raise ParseError("unsupported_format", "不支持的文件格式")
    parsed["warnings"] = warnings + list(parsed.get("warnings", []))
    parsed["actual_format"] = actual_format
    parsed["converter"] = converter
    if not parsed.get("blocks") and not parsed.get("tables"):
        raise ParseError("empty", "文件没有可提取的文字或表格")
    if not os.path.exists(path) or os.path.getsize(path) < 0:
        raise ParseError("unreadable", "文件无法读取")
    return parsed
