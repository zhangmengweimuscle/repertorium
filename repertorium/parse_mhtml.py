from __future__ import annotations

from email import policy
from email.parser import BytesParser
from email.message import Message
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from .parse_html import parse_html
from .parser_common import ParseContext, ParseError


def _header(part: Message, name: str) -> str:
    value = part.get(name)
    return str(value).strip() if value is not None else ""


def _add_key(resources: dict[str, dict[str, Any]], key: str, resource: dict[str, Any]) -> None:
    normalized = unquote(str(key or "")).strip().strip("<>").split("#", 1)[0].strip().lower()
    if normalized:
        resources.setdefault(normalized, resource)


def _add_resource_keys(resources: dict[str, dict[str, Any]], part: Message,
                      main_location: str, resource: dict[str, Any]) -> None:
    cid = _header(part, "Content-ID")
    if cid:
        normalized = unquote(cid).strip().strip("<>").strip().lower()
        for key in ("cid:" + normalized, normalized, "<" + normalized + ">"):
            resources.setdefault(key, resource)
    locations: list[str] = []
    for header in ("Content-Location", "Content-Base"):
        value = _header(part, header)
        if value:
            locations.append(value)
    if main_location:
        for value in list(locations):
            try:
                locations.append(urljoin(main_location, value))
            except ValueError:
                pass
    for location in locations:
        clean = unquote(location).strip().strip("<>").split("#", 1)[0].strip()
        if not clean:
            continue
        _add_key(resources, clean, resource)
        _add_key(resources, location.strip(), resource)
        try:
            path = urlsplit(clean).path
        except ValueError:
            path = ""
        if path:
            for key in (path, path.lstrip("/")):
                _add_key(resources, key, resource)
            basename = path.rstrip("/").rsplit("/", 1)[-1]
            _add_key(resources, basename, resource)


def _as_bytes(part: Message) -> bytes | None:
    try:
        raw = part.get_payload(decode=True)
    except Exception:
        raw = None
    if raw is None:
        try:
            value = part.get_payload()
        except Exception:
            return None
        if isinstance(value, str):
            charset = part.get_content_charset() or "utf-8"
            try:
                raw = value.encode(charset, "replace")
            except LookupError:
                raw = value.encode("utf-8", "replace")
    if isinstance(raw, str):
        raw = raw.encode("utf-8", "replace")
    return bytes(raw) if isinstance(raw, (bytes, bytearray)) else None


def parse_mhtml(path: str, ctx: ParseContext, *, original_title: str,
                source_format: str = "mhtml") -> dict[str, Any]:
    """Parse a saved web page archive (.mht/.mhtml) with multipart/related parts.

    The HTML part is parsed by the same hardened HTML reader as a plain page.
    Embedded raster images are resolved from Content-ID (cid:) or
    Content-Location/URL references without fetching anything from the network.
    """
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        message = BytesParser(policy=policy.default).parsebytes(data)
    except Exception as exc:
        raise ParseError("mhtml_parse_error", "MHTML 文件无法按 MIME 解析：" + str(exc)[:160]) from exc

    parts: list[Message] = list(message.walk())
    html_part: Message | None = None
    for part in parts:
        if part.is_multipart():
            continue
        if part.get_content_type() != "text/html":
            continue
        try:
            disposition = (part.get_content_disposition() or "").lower()
        except Exception:
            disposition = ""
        if disposition == "attachment":
            continue
        html_part = part
        break
    if html_part is None:
        for part in parts:
            if part.is_multipart():
                continue
            if part.get_content_type() in ("application/xhtml+xml", "text/xhtml"):
                html_part = part
                break
    if html_part is None:
        raise ParseError("mhtml_no_html", "MHTML 中没有找到可读取的 HTML 主文档；可能是不含网页正文的归档")

    html_bytes = _as_bytes(html_part)
    if not html_bytes:
        raise ParseError("mhtml_no_html", "MHTML 的 HTML 主文档为空，无法提取内容")
    charset = (html_part.get_content_charset() or message.get_content_charset() or "").lower()
    main_location = (_header(html_part, "Content-Location") or _header(message, "Content-Location")
                     or _header(html_part, "Content-Base") or _header(message, "Content-Base"))

    resources: dict[str, dict[str, Any]] = {}
    image_parts = 0
    for part in parts:
        if part is html_part or part.is_multipart():
            continue
        if part.get_content_maintype().lower() != "image":
            continue
        raw = _as_bytes(part)
        if raw is None:
            continue
        mime = part.get_content_type().lower()
        mime = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg",
                "image/x-png": "image/png", "image/x-ms-bmp": "image/bmp"}.get(mime, mime)
        resource = {"mime": mime, "data": raw}
        _add_resource_keys(resources, part, main_location, resource)
        image_parts += 1

    parsed = parse_html(
        html_bytes, ctx, original_title=original_title, source_format=source_format or "mhtml",
        charset_hint=charset, embedded_resources=resources, base_url=main_location,
    )
    parsed["meta"] = {
        "actual_format": "mhtml", "html_format": "html",
        "source_encoding": (parsed.get("meta") or {}).get("source_encoding", ""),
        "mhtml_image_parts": image_parts,
    }
    return parsed
