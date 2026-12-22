#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone MHTML image-structure probe for calibrating Repertorium plan A.

Only Python's standard library is used. The probe does not modify the input,
does not execute scripts and never fetches URLs. It reports DOM ancestry,
image attributes/CSS hints and candidate decorative/content roles. It does not
print the document body or image bytes.
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import os
import re
import struct
import sys
import tempfile
import time
from collections import Counter, OrderedDict, defaultdict
from email import policy
from email.message import Message
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

PROBE_VERSION = "1.0"

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr",
}
SKIP_CONTAINERS = {"script", "style", "noscript", "template"}
LANDMARK_TAGS = {"header", "nav", "footer", "aside", "main", "article", "figure", "form", "dialog", "section"}
ROLE_LANDMARK = {
    "banner": "header", "navigation": "nav", "contentinfo": "footer",
    "complementary": "aside", "main": "main", "article": "article",
}
RASTER_MIME = {"image/png", "image/jpeg", "image/gif", "image/bmp", "image/webp"}

DECOR_IMAGE_WORDS = [
    "logo", "avatar", "avartar", "icon", "ico", "sprite", "badge", "emblem", "brandmark", "brand-mark",
    "brand-logo", "site-logo", "company-logo", "user-avatar", "useravatar", "user-pic", "userpic",
    "user-icon", "profile-pic", "profile-picture", "profile-image", "headimg", "portrait", "qrcode",
    "qr-code", "qr_code", "share", "social", "weixin", "wechat", "weibo", "favicon", "fav-icon",
    "watermark", "spacer", "blank.gif", "pixel.gif", "tracking", "emoji", "emoticon", "loading.gif",
    "头像", "标志", "徽标", "商标", "图标", "二维码", "分享", "装饰", "水印", "占位",
]
DECOR_ANCESTOR_WORDS = [
    "header", "masthead", "topbar", "top-bar", "navbar", "nav-bar", "navigation", "menu", "sidebar",
    "side-bar", "footer", "site-footer", "page-footer", "toolbar", "banner", "breadcrumb", "advert",
    "ads-box", "ad-slot", "userbar", "user-bar", "user-panel", "user-info", "profilebar", "account-bar",
    "brandbar", "brand-bar", "brand-header", "site-brand", "global-nav", "top-nav",
]
CONTENT_WORDS = [
    "chart", "graph", "plot", "diagram", "figure", "screenshot", "screen-shot", "screen_shot",
    "illustration", "trend", "dashboard", "infographic", "photograph", "gallery", "chart-img",
    "content-image", "article-image", "main-image", "hero-image",
    "图表", "流程图", "示意图", "节点图", "审批节点图", "截图", "趋势图", "曲线", "统计图", "照片", "插图", "数据图",
]
CSS_PROPS = {
    "position", "display", "visibility", "opacity", "float", "z-index",
    "width", "height", "max-width", "max-height", "top", "right", "bottom", "left",
    "background-image", "clip-path", "transform",
}
CSS_HIDE_PROPS = {"display", "visibility", "opacity"}
CSS_POSITION_PROPS = {"position", "float", "z-index", "clip-path", "transform"}


class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict[str, str] | None = None, parent: "Node | None" = None):
        self.tag = tag
        self.attrs = attrs or {}
        self.children: list[Node | str] = []
        self.parent = parent


class TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#document")
        self.stack: list[Node] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attrs_dict = {str(k).lower(): ("" if v is None else str(v)) for k, v in attrs}
        node = Node(tag, attrs_dict, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attrs_dict = {str(k).lower(): ("" if v is None else str(v)) for k, v in attrs}
        self.stack[-1].children.append(Node(tag, attrs_dict, self.stack[-1]))

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in VOID_TAGS:
            return
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if data:
            self.stack[-1].children.append(data)


def iter_nodes(node: Node):
    yield node
    for child in node.children:
        if isinstance(child, Node):
            yield from iter_nodes(child)


def raw_text(node: Node, limit: int = 50000) -> str:
    parts: list[str] = []
    total = 0

    def rec(current: Node) -> None:
        nonlocal total
        for item in current.children:
            if total >= limit:
                return
            if isinstance(item, str):
                take = item[: max(0, limit - total)]
                parts.append(take)
                total += len(take)
            else:
                rec(item)

    rec(node)
    return "".join(parts)


def ancestors(node: Node, include_self: bool = False) -> list[Node]:
    result: list[Node] = []
    current = node if include_self else node.parent
    while current is not None and current.tag != "#document":
        result.append(current)
        current = current.parent
    result.reverse()
    return result


def short(text: Any, limit: int = 80) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    return value if len(value) <= limit else value[: max(0, limit - 1)] + "~"


def node_label(node: Node, max_classes: int = 4) -> str:
    result = node.tag
    node_id = node.attrs.get("id") or ""
    if node_id:
        result += "#" + short(node_id, 28).replace(" ", "_")
    classes = [c for c in (node.attrs.get("class") or "").split() if c]
    for cls in classes[:max_classes]:
        result += "." + short(cls, 28).replace(" ", "_")
    if len(classes) > max_classes:
        result += "+" + str(len(classes) - max_classes)
    role = (node.attrs.get("role") or "").strip()
    if role:
        result += "[role=" + short(role, 18) + "]"
    return result


def path_label(node: Node, max_nodes: int = 9) -> str:
    chain = ancestors(node, include_self=True)
    shown = chain[-max_nodes:]
    text = " > ".join(node_label(n) for n in shown)
    if len(chain) > len(shown):
        text = "... > " + text
    return short(text, 190)


def class_id_tokens(nodes: list[Node]) -> set[str]:
    tokens: set[str] = set()
    for node in nodes:
        for value in (node.attrs.get("class") or "", node.attrs.get("id") or ""):
            for token in re.split(r"\s+", value.lower()):
                if token:
                    tokens.add(token)
    return tokens


def keyword_hits(text: str, words: list[str]) -> list[str]:
    low = text.lower()
    hits: list[str] = []
    for word in words:
        word_low = word.lower()
        if re.search(r"[\u4e00-\u9fff]", word_low):
            found = word_low in low
        else:
            found = re.search(r"(?<![a-z0-9])" + re.escape(word_low) + r"(?![a-z0-9])", low) is not None
        if found:
            hits.append(word)
    return hits


def parse_declarations(text: str) -> dict[str, str]:
    decls: dict[str, str] = {}
    for part in str(text or "").split(";"):
        if ":" not in part:
            continue
        prop, value = part.split(":", 1)
        prop = prop.strip().lower()
        value = re.sub(r"\s+", " ", value).strip()
        if prop in CSS_PROPS and value:
            decls[prop] = value[:120]
    return decls


def declaration_summary(decls: dict[str, str]) -> str:
    preferred = ["display", "visibility", "opacity", "position", "float", "z-index", "width", "height", "max-width", "max-height", "top", "right", "bottom", "left", "background-image"]
    parts = []
    for prop in preferred:
        if prop in decls:
            parts.append("%s:%s" % (prop, decls[prop]))
    for prop, value in decls.items():
        if prop not in preferred:
            parts.append("%s:%s" % (prop, value))
    return "; ".join(parts)


def is_hidden_decl(decls: dict[str, str]) -> bool:
    display = decls.get("display", "").lower()
    visibility = decls.get("visibility", "").lower()
    opacity = decls.get("opacity", "").replace(" ", "").lower()
    return display == "none" or visibility in ("hidden", "collapse") or opacity in ("0", "0.0", "0%")


def position_decl(decls: dict[str, str]) -> str:
    position = decls.get("position", "").lower()
    if position in ("fixed", "absolute", "sticky"):
        return position
    return ""


def parse_css_rules(css: str) -> list[dict[str, Any]]:
    css = re.sub(r"/\*.*?\*/", " ", css, flags=re.S)
    rules: list[dict[str, Any]] = []
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        selector = re.sub(r"\s+", " ", match.group(1)).strip()
        if not selector or selector.startswith("@"):
            continue
        decls = parse_declarations(match.group(2))
        if not decls:
            continue
        rules.append({"selector": short(selector, 220), "decls": decls})
    return rules


def css_rule_text(rule: dict[str, Any]) -> str:
    return "%s { %s }" % (short(rule["selector"], 140), short(declaration_summary(rule["decls"]), 240))


def css_rule_priority(rule: dict[str, Any]) -> int:
    decls = rule["decls"]
    score = 0
    if is_hidden_decl(decls):
        score += 100
    if position_decl(decls):
        score += 85
    if "float" in decls or "transform" in decls or "clip-path" in decls:
        score += 60
    if "background-image" in decls:
        score += 50
    if "width" in decls or "height" in decls or "max-width" in decls or "max-height" in decls:
        score += 20
    if "z-index" in decls:
        score += 10
    return score


def selector_tokens(selector: str) -> set[str]:
    return {m.group(1).lower() for m in re.finditer(r"[.#]([A-Za-z_][A-Za-z0-9_-]*)", selector)}


def _part_bytes(part: Message) -> bytes | None:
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


def _header(part: Message, name: str) -> str:
    value = part.get(name)
    return str(value).strip() if value is not None else ""


def add_keys(keys: set[str], value: str, main_location: str) -> None:
    value = str(value or "").strip().strip("<>").strip()
    if not value:
        return
    variants = [value]
    try:
        variants.append(urljoin(main_location, value) if main_location else value)
    except ValueError:
        pass
    for variant in list(variants):
        clean = unquote(variant).strip().strip("<>").split("#", 1)[0].strip().lower()
        if not clean:
            continue
        for key in (variant.lower().split("#", 1)[0].strip(), clean):
            if not key:
                continue
            keys.add(key)
            try:
                path = urlsplit(key).path
            except ValueError:
                path = ""
            if path:
                keys.add(path)
                keys.add(path.lstrip("/"))
                keys.add(path.rstrip("/").rsplit("/", 1)[-1])


def resource_keys(part: Message, main_location: str) -> set[str]:
    keys: set[str] = set()
    cid = _header(part, "Content-ID")
    if cid:
        normalized = unquote(cid).strip().strip("<>").strip().lower()
        keys.update({"cid:" + normalized, normalized, "<" + normalized + ">"})
    for header in ("Content-Location", "Content-Base"):
        value = _header(part, header)
        if value:
            add_keys(keys, value, main_location)
    return keys


def src_keys(src: str, main_location: str) -> set[str]:
    low = src.strip().lower()
    raw = unquote(low)
    keys = {low, raw, raw.strip("<>")}
    if low.startswith("cid:"):
        cid = raw[4:].strip().strip("<>")
        keys.update({"cid:" + cid, cid, "<" + cid + ">"})
        return keys
    add_keys(keys, low, main_location)
    try:
        path = urlsplit(raw).path
        keys.update({path, path.lstrip("/")})
    except ValueError:
        pass
    keys.discard("")
    return keys


def image_dimensions(raw: bytes) -> tuple[int, int] | None:
    try:
        if raw.startswith(b"\x89PNG\r\n\x1a\n") and len(raw) >= 24:
            width, height = struct.unpack(">II", raw[16:24])
            return int(width), int(height)
        if raw[:6] in (b"GIF87a", b"GIF89a") and len(raw) >= 10:
            width, height = struct.unpack("<HH", raw[6:10])
            return int(width), int(height)
        if raw.startswith(b"BM") and len(raw) >= 26:
            width, height = struct.unpack("<ii", raw[18:26])
            return abs(int(width)), abs(int(height))
        if raw.startswith(b"\xff\xd8"):
            pos = 2
            while pos + 9 < len(raw):
                if raw[pos] != 0xFF:
                    pos += 1
                    continue
                while pos < len(raw) and raw[pos] == 0xFF:
                    pos += 1
                if pos >= len(raw):
                    break
                marker = raw[pos]
                pos += 1
                if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                    continue
                if pos + 2 > len(raw):
                    break
                length = struct.unpack(">H", raw[pos:pos + 2])[0]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    if pos + 7 <= len(raw):
                        height, width = struct.unpack(">HH", raw[pos + 3:pos + 7])
                        return int(width), int(height)
                    break
                if length < 2:
                    break
                pos += length
        if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            chunk = raw[12:16]
            if chunk == b"VP8X" and len(raw) >= 30:
                return 1 + int.from_bytes(raw[24:27], "little"), 1 + int.from_bytes(raw[27:30], "little")
            if chunk == b"VP8 " and len(raw) >= 30:
                start = raw.find(b"\x9d\x01\x2a", 20)
                if start >= 0 and start + 7 <= len(raw):
                    width = struct.unpack("<H", raw[start + 3:start + 5])[0] & 0x3FFF
                    height = struct.unpack("<H", raw[start + 5:start + 7])[0] & 0x3FFF
                    return int(width), int(height)
            if chunk == b"VP8L" and len(raw) >= 25:
                bits = int.from_bytes(raw[21:25], "little")
                return 1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF)
    except Exception:
        pass
    return None


def decode_html(raw: bytes, charset_hint: str = "") -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", "replace")
    if raw.startswith(b"\xff\xfe"):
        return raw.decode("utf-16-le", "replace").lstrip("\ufeff")
    if raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16-be", "replace").lstrip("\ufeff")
    hint = charset_hint or ""
    if not hint:
        m = re.search(r"charset\s*=\s*[\"']?([A-Za-z0-9_\-]+)", raw[:8192].decode("ascii", "ignore"), re.I)
        if m:
            hint = m.group(1)
    for enc in (hint, "utf-8", "gb18030", "big5"):
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            pass
    return raw.decode("utf-8", "replace")


def parse_px(value: str) -> int | None:
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*(?:px)?\s*$", str(value or ""), re.I)
    if not m:
        return None
    try:
        number = float(m.group(1))
        if 0 < number <= 100000:
            return int(round(number))
    except ValueError:
        pass
    return None


def src_display(src: str, resolved: dict[str, Any] | None) -> str:
    if not src:
        return "(空 src)"
    low = src.lower()
    if low.startswith("data:"):
        return "data:image base64 (" + str(len(src)) + " chars)"
    if low.startswith("cid:"):
        return "cid:" + short(src[4:], 80)
    try:
        parts = urlsplit(src)
        path = parts.path or src
        display = (parts.netloc + path) if parts.netloc else path
        return short(display, 110)
    except ValueError:
        return short(src, 110)


def resolve_image(src: str, main_location: str, resource_index: dict[str, dict[str, Any]],
                  image_parts: list[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {"resolved": False, "kind": "unresolved", "key": "src:" + short(src, 160)}
    if not src:
        result["kind"] = "empty"
        return result
    low = src.strip().lower()
    if low.startswith("data:"):
        match = re.match(r"^data:(image/[a-z0-9.+-]+);base64,(.*)$", src, re.I | re.S)
        if not match:
            result.update({"kind": "data_uri_unsupported"})
            return result
        try:
            raw = base64.b64decode(match.group(2), validate=False)
        except Exception:
            result.update({"kind": "data_uri_broken"})
            return result
        digest = hashlib.sha256(raw).hexdigest()
        mime = match.group(1).lower().replace("image/jpg", "image/jpeg")
        result.update({
            "resolved": True, "kind": "data_uri", "mime": mime, "size": len(raw),
            "sha256": digest, "dims": image_dimensions(raw), "key": "sha:" + digest,
        })
        return result
    for key in src_keys(src, main_location):
        resource = resource_index.get(key)
        if resource:
            result.update({
                "resolved": True, "kind": "embedded", "mime": resource["mime"], "size": resource["size"],
                "sha256": resource["sha256"], "dims": resource["dims"], "key": "sha:" + resource["sha256"],
                "content_location": resource.get("content_location", ""),
            })
            if resource["mime"] not in RASTER_MIME:
                result["kind"] = "embedded_unsupported"
            return result
    if low.startswith("http://") or low.startswith("https://") or low.startswith("//"):
        result["kind"] = "remote_not_embedded"
        result["key"] = "url:" + short(unquote(low).split("?", 1)[0].split("#", 1)[0], 180)
    elif low.startswith("cid:"):
        result["kind"] = "cid_missing"
        result["key"] = "cid:" + short(unquote(low[4:]), 120)
    else:
        result["kind"] = "relative_missing"
        result["key"] = "rel:" + short(unquote(low).split("?", 1)[0], 120)
    return result


def resource_summary_for_part(part: Message, html_location: str) -> dict[str, Any]:
    raw = _part_bytes(part) or b""
    sha = hashlib.sha256(raw).hexdigest()
    mime = part.get_content_type().lower()
    mime = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg", "image/x-png": "image/png", "image/x-ms-bmp": "image/bmp"}.get(mime, mime)
    return {
        "mime": mime, "size": len(raw), "sha256": sha, "dims": image_dimensions(raw),
        "content_location": _header(part, "Content-Location"), "content_id": _header(part, "Content-ID"),
    }


def build_groups(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: "OrderedDict[Any, dict[str, Any]]" = OrderedDict()
    for rec in records:
        key = (
            rec["verdict"], rec.get("alt", ""), rec.get("title", ""), rec.get("class", ""),
            rec.get("id", ""), rec.get("display_w"), rec.get("display_h"), rec.get("display_size_source", ""),
            rec.get("mime", ""), rec.get("landmark", ""), rec.get("parent_path", ""),
            rec.get("inside_link", False), rec.get("link_kind", ""), tuple(sorted(rec.get("codes", []))),
        )
        if key not in groups:
            groups[key] = {"count": 0, "records": []}
        groups[key]["count"] += 1
        groups[key]["records"].append(rec)
    return list(groups.values())


def verdict_order(verdict: str) -> int:
    return {"LIKELY_DECORATIVE": 0, "UNCERTAIN": 1, "LIKELY_CONTENT": 2}.get(verdict, 3)


def label_verdict(verdict: str) -> str:
    return {
        "LIKELY_DECORATIVE": "大概率装饰（方案A默认隐藏）",
        "LIKELY_CONTENT": "大概率正文（默认保留）",
        "UNCERTAIN": "不确定（需细看）",
    }.get(verdict, verdict)


def verdict_for(decor_score: int, content_score: int) -> str:
    margin = decor_score - content_score
    if decor_score >= 3 and margin >= 2:
        return "LIKELY_DECORATIVE"
    if content_score >= 3 and -margin >= 2:
        return "LIKELY_CONTENT"
    if decor_score >= 4 and content_score <= 1:
        return "LIKELY_DECORATIVE"
    if content_score >= 2 and decor_score <= 1:
        return "LIKELY_CONTENT"
    return "UNCERTAIN"


def probe_one(input_path: Path, max_groups: int = 60) -> tuple[str, dict[str, Any]]:
    data_bytes = input_path.read_bytes()
    file_size = len(data_bytes)
    file_sha = hashlib.sha256(data_bytes).hexdigest()
    errors: list[str] = []
    message = BytesParser(policy=policy.default).parsebytes(data_bytes)
    parts = list(message.walk())
    type_counts = Counter(p.get_content_type().lower() for p in parts if not p.is_multipart())
    html_parts: list[Message] = []
    for part in parts:
        if part.is_multipart():
            continue
        if part.get_content_type() != "text/html":
            continue
        try:
            disposition = (part.get_content_disposition() or "").lower()
        except Exception:
            disposition = ""
        if disposition != "attachment":
            html_parts.append(part)
    html_part = html_parts[0] if html_parts else None
    if html_part is None and message.get_content_type() == "text/html":
        html_part = message
    if html_part is None:
        errors.append("没有 text/html 主文档")
        summary = {"errors": errors, "mime_types": dict(type_counts), "images_total": 0}
        return "MHTML 结构探测失败：" + errors[0], {"probe_version": PROBE_VERSION, "file": {"path": str(input_path), "size": file_size, "sha256": file_sha}, "summary": summary, "images": []}

    main_location = (_header(html_part, "Content-Location") or _header(message, "Content-Location")
                     or _header(html_part, "Content-Base") or _header(message, "Content-Base"))
    charset = html_part.get_content_charset() or ""
    html_bytes = _part_bytes(html_part) or b""
    html_text = decode_html(html_bytes, charset)
    parser = TreeBuilder()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception as exc:
        errors.append("HTML 结构解析异常：" + str(exc)[:120])
    root = parser.root
    title = ""
    for n in iter_nodes(root):
        if n.tag == "title":
            title = short(raw_text(n), 100)
            break

    image_parts: list[dict[str, Any]] = []
    resource_index: dict[str, dict[str, Any]] = {}
    css_parts: list[str] = []
    for part in parts:
        if part is html_part or part.is_multipart():
            continue
        mime = part.get_content_type().lower()
        if mime.startswith("image/"):
            resource = resource_summary_for_part(part, main_location)
            for key in resource_keys(part, main_location):
                resource_index.setdefault(key, resource)
            image_parts.append(resource)
        elif mime == "text/css":
            raw_css = _part_bytes(part) or b""
            css_parts.append(decode_html(raw_css, part.get_content_charset() or ""))

    style_texts: list[str] = []
    stylesheet_links: list[str] = []
    for n in iter_nodes(root):
        if n.tag == "style":
            style_texts.append(raw_text(n, 500000))
        elif n.tag == "link":
            rel = (n.attrs.get("rel") or "").lower()
            if "stylesheet" in rel.split() and n.attrs.get("href"):
                stylesheet_links.append(n.attrs["href"])
    css_rules: list[dict[str, Any]] = []
    for css_text in style_texts + css_parts:
        css_rules.extend(parse_css_rules(css_text))
    # De-duplicate identical selector + declarations.
    unique_rules: "OrderedDict[Any, dict[str, Any]]" = OrderedDict()
    for rule in css_rules:
        key = (rule["selector"], tuple(sorted(rule["decls"].items())))
        unique_rules.setdefault(key, rule)
    css_rules = list(unique_rules.values())
    rules_by_token: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rule in css_rules:
        for token in selector_tokens(rule["selector"]):
            rules_by_token[token].append(rule)
    css_rules_sorted = sorted(
        enumerate(css_rules), key=lambda pair: (-css_rule_priority(pair[1]), pair[0])
    )
    top_css_rules = [rule for _, rule in css_rules_sorted[:12]]

    all_nodes = list(iter_nodes(root))
    tags_count = Counter(n.tag for n in all_nodes)
    img_nodes = [n for n in all_nodes if n.tag == "img"]
    skipped_imgs = 0
    records: list[dict[str, Any]] = []
    for node in img_nodes:
        chain = ancestors(node)
        chain_tags = [n.tag for n in chain]
        if any(tag in SKIP_CONTAINERS for tag in chain_tags + [node.tag]):
            skipped_imgs += 1
            continue
        attrs = node.attrs
        src = (attrs.get("src") or "").strip()
        resolved = resolve_image(src, main_location, resource_index, image_parts)
        alt_text = (attrs.get("alt") or "").strip()
        own_text = " ".join(attrs.get(k) or "" for k in ("class", "id", "alt", "title", "aria-label"))
        own_decor = keyword_hits(own_text, DECOR_IMAGE_WORDS)
        own_content = keyword_hits(own_text, CONTENT_WORDS)
        ancestor_text = " ".join(" ".join((n.attrs.get("class") or "", n.attrs.get("id") or "")) for n in chain)
        ancestor_decor = keyword_hits(ancestor_text, DECOR_ANCESTOR_WORDS)
        # Landmark and whether it is inside article/main content scope.
        landmark = ""
        landmark_node: Node | None = None
        for n in reversed(chain):
            tag = n.tag
            role = (n.attrs.get("role") or "").strip().lower()
            mapped = ROLE_LANDMARK.get(role, "")
            if tag in LANDMARK_TAGS or mapped:
                landmark = mapped or tag
                landmark_node = n
                break
        content_scope = any(
            n.tag in ("article", "main") or (n.attrs.get("role") or "").strip().lower() in ("article", "main")
            for n in chain
        )
        landmark_inside_content = False
        if landmark_node is not None:
            landmark_inside_content = any(
                n.tag in ("article", "main") or (n.attrs.get("role") or "").strip().lower() in ("article", "main")
                for n in ancestors(landmark_node)
            )
        figure_context = any(n.tag in ("figure", "figcaption") for n in chain)
        # Anchor / link context.
        anchor: Node | None = None
        for n in reversed(chain):
            if n.tag == "a":
                anchor = n
                break
        inside_link = anchor is not None
        link_kind = ""
        link_href = ""
        if anchor is not None:
            href = (anchor.attrs.get("href") or "").strip()
            link_href = href
            low_href = href.lower()
            try:
                link_path = urlsplit(href).path.lower()
            except ValueError:
                link_path = low_href
            base_path = ""
            if main_location:
                try:
                    base_path = urlsplit(main_location).path.lower()
                except ValueError:
                    pass
            if not href:
                link_kind = "empty"
            elif low_href.startswith("#"):
                link_kind = "anchor"
            elif low_href.startswith("javascript:"):
                link_kind = "javascript"
            elif link_path in ("", "/", "/index.html", "/index.htm", "/home", "/home/", "/index.php") or link_path == base_path:
                link_kind = "home"
            elif any(word in link_path for word in ("profile", "user", "account", "member", "avatar", "passport", "login", "logout", "personal")):
                link_kind = "profile"
            elif any(word in link_path for word in ("nav", "menu", "home", "index", "about", "contact", "help", "search", "category", "login", "logout", "register")):
                link_kind = "nav"
            else:
                link_kind = "other"
        # Displayed dimensions (HTML attr / inline CSS / actual pixels).
        attr_w = parse_px(attrs.get("width") or "")
        attr_h = parse_px(attrs.get("height") or "")
        img_inline = parse_declarations(attrs.get("style") or "")
        inline_w = parse_px(img_inline.get("width", ""))
        inline_h = parse_px(img_inline.get("height", ""))
        dims = resolved.get("dims") or (None, None)
        display_w = attr_w or inline_w or dims[0]
        display_h = attr_h or inline_h or dims[1]
        display_source = "attr" if attr_w and attr_h else ("inline" if inline_w and inline_h else ("actual" if dims[0] and dims[1] else "unknown"))
        # CSS matches for class/id tokens on the image and its ancestors.
        tokens = class_id_tokens(chain + [node])
        css_hit_rules: list[dict[str, Any]] = []
        seen_rules: set[str] = set()
        for token in tokens:
            for rule in rules_by_token.get(token, []):
                text = css_rule_text(rule)
                if text not in seen_rules:
                    seen_rules.add(text)
                    css_hit_rules.append(rule)
        css_hit_rules.sort(key=lambda r: -css_rule_priority(r))
        css_hits = [css_rule_text(rule) for rule in css_hit_rules[:5]]
        # Inline hide/position declarations on the image and ancestors.
        inline_hits: list[dict[str, Any]] = []
        for n in chain + [node]:
            decls = parse_declarations(n.attrs.get("style") or "")
            if decls and (is_hidden_decl(decls) or position_decl(decls) or "float" in decls):
                inline_hits.append({"node": path_label(n, 4), "decls": decls, "text": declaration_summary(decls)})

        decor_score = 0
        content_score = 0
        reasons: list[str] = []
        codes: set[str] = set()
        if landmark in ("header", "nav", "footer", "aside"):
            if landmark_inside_content:
                decor_score += 1
                codes.add("article_sub_" + landmark)
                reasons.append("位于 article/main 内的 " + landmark + " [+1]")
            else:
                decor_score += 3
                codes.add("landmark_" + landmark)
                reasons.append("位于 " + landmark + " [+3]")
        if own_decor:
            decor_score += 3
            codes.add("image_keyword")
            reasons.append("图片语义关键词: " + ",".join(own_decor[:4]) + " [+3]")
        if ancestor_decor:
            decor_score += 2
            codes.add("ancestor_keyword")
            reasons.append("祖先 class/id 关键词: " + ",".join(ancestor_decor[:4]) + " [+2]")
        if inside_link and link_kind in ("home", "profile", "nav"):
            decor_score += 2
            codes.add("inside_link_" + link_kind)
            reasons.append("包在 " + link_kind + " 链接内 [+2]")
        if dims[0] and dims[1]:
            protected_visual = bool(own_content or figure_context)
            descriptive_alt = bool(alt_text and len(alt_text) >= 4 and not own_decor)
            if display_w and display_h and display_w <= 2 and display_h <= 2:
                if protected_visual or descriptive_alt:
                    decor_score += 1
                    codes.add("tiny_weak")
                    reasons.append("极小图但带语义/描述性 alt（仅弱证据 +1）")
                else:
                    decor_score += 4
                    codes.add("pixel")
                    reasons.append("1-2px 像素/占位图 [+4]")
            elif display_w and display_h and max(display_w, display_h) <= 32:
                if protected_visual or descriptive_alt:
                    decor_score += 2
                    codes.add("tiny_weak")
                    reasons.append("小图 %dx%d，但在正文语境中（仅弱证据 +2）" % (display_w, display_h))
                else:
                    decor_score += 3
                    codes.add("tiny")
                    reasons.append("小图 %dx%d [+3]" % (display_w, display_h))
            elif display_w and display_h and max(display_w, display_h) <= 64:
                decor_score += 2
                codes.add("tiny")
                reasons.append("小图 %dx%d [+2]" % (display_w, display_h))
            elif display_w and display_h and min(display_w, display_h) <= 24 and max(display_w, display_h) <= 128:
                decor_score += 2
                codes.add("narrow")
                reasons.append("窄图 %dx%d [+2]" % (display_w, display_h))
            if max(display_w or 0, display_h or 0) >= 240:
                content_score += 1
                codes.add("large")
                reasons.append("大图 %dx%d [内容 +1]" % (display_w, display_h))
        if attrs.get("aria-hidden", "").strip().lower() == "true" or (attrs.get("role") or "").strip().lower() in ("presentation", "none"):
            decor_score += 3
            codes.add("aria_hidden")
            reasons.append("aria-hidden/role=presentation [+3]")
        inline_hidden = False
        inline_positioned = False
        inline_floated = False
        for item in inline_hits:
            decls = item["decls"]
            if is_hidden_decl(decls):
                inline_hidden = True
                reasons.append("内联样式隐藏: " + item["node"] + " {" + item["text"] + "} [+4]")
            if position_decl(decls):
                inline_positioned = True
                reasons.append("内联定位: " + item["node"] + " {" + item["text"] + "} [+2]")
            if "float" in decls:
                inline_floated = True
                reasons.append("内联浮动: " + item["node"] + " {" + item["text"] + "} [+1]")
        if inline_hidden:
            decor_score += 4
            codes.add("inline_hidden")
        if inline_positioned:
            decor_score += 2
            codes.add("inline_positioned")
        if inline_floated:
            decor_score += 1
            codes.add("inline_floated")
        css_hidden = False
        css_positioned = False
        css_floated = False
        for rule in css_hit_rules:
            decls = rule["decls"]
            if is_hidden_decl(decls):
                css_hidden = True
                reasons.append("CSS 隐藏: " + css_rule_text(rule) + " [+4]")
            if position_decl(decls):
                css_positioned = True
                reasons.append("CSS 定位: " + css_rule_text(rule) + " [+2]")
            if "float" in decls:
                css_floated = True
                reasons.append("CSS 浮动: " + css_rule_text(rule) + " [+1]")
        if css_hidden:
            decor_score += 4
            codes.add("css_hidden")
        if css_positioned:
            decor_score += 2
            codes.add("css_positioned")
        if css_floated:
            decor_score += 1
            codes.add("css_floated")
        if figure_context:
            content_score += 3
            codes.add("figure_context")
            reasons.append("位于 figure 内 [内容 +3]")
        elif content_scope:
            content_score += 2
            codes.add("article_main")
            reasons.append("位于 article/main 内 [内容 +2]")
        if own_content:
            content_score += 2
            codes.add("content_keyword")
            reasons.append("正文语义关键词: " + ",".join(own_content[:4]) + " [内容 +2]")
        if not inside_link:
            content_score += 1
            codes.add("not_in_link")
            reasons.append("不在链接内 [内容 +1]")
        if alt_text and len(alt_text) >= 4 and not own_decor:
            content_score += 1
            codes.add("descriptive_alt")
            reasons.append("有描述性 alt [内容 +1]")

        verdict = verdict_for(decor_score, content_score)

        record: dict[str, Any] = {
            "verdict": verdict,
            "decor_score": decor_score,
            "content_score": content_score,
            "alt": short(alt_text, 120),
            "title": short(attrs.get("title") or "", 100),
            "class": short(attrs.get("class") or "", 160),
            "id": short(attrs.get("id") or "", 100),
            "aria_hidden": attrs.get("aria-hidden") or "",
            "role": attrs.get("role") or "",
            "src": src_display(src, resolved if resolved.get("resolved") else None),
            "src_kind": resolved.get("kind"),
            "resolved": bool(resolved.get("resolved")),
            "mime": resolved.get("mime") or "",
            "resource_bytes": resolved.get("size"),
            "dims": list(dims) if dims[0] and dims[1] else None,
            "attr_w": attr_w, "attr_h": attr_h,
            "inline_w": inline_w, "inline_h": inline_h,
            "display_w": display_w, "display_h": display_h,
            "display_size_source": display_source,
            "ancestors": [node_label(n) for n in chain],
            "parent_path": " > ".join(node_label(n, 3) for n in chain[-4:]),
            "path": path_label(node),
            "landmark": landmark,
            "landmark_inside_content": landmark_inside_content,
            "inside_link": inside_link,
            "link_kind": link_kind,
            "link_href": short(urlsplit(link_href).path if link_href and not link_href.lower().startswith("javascript:") else link_href, 100) if link_href else "",
            "link_text": short(raw_text(anchor, 80), 50) if anchor is not None else "",
            "figure_context": figure_context,
            "content_scope": content_scope,
            "inline_hits": [{"node": i["node"], "text": i["text"]} for i in inline_hits],
            "css_hits": css_hits,
            "reasons": reasons,
            "codes": sorted(codes),
            "source_key": resolved.get("key", ""),
            "source_repeat": 1,
            "binary_repeat": 1,
        }
        records.append(record)

    # Repetition counts across all img occurrences.
    source_counts = Counter(r["source_key"] for r in records if r.get("source_key"))
    by_sha: Counter[str] = Counter()
    # resolved source_key for embedded/data is sha:<hex>
    for r in records:
        key = r.get("source_key") or ""
        if key.startswith("sha:"):
            by_sha[key] += 1
    for r in records:
        key = r.get("source_key") or ""
        r["source_repeat"] = source_counts.get(key, 1)
        r["binary_repeat"] = by_sha.get(key, 1) if key.startswith("sha:") else 1
        if r["source_repeat"] >= 2:
            r["codes"].append("repeated")
            r["codes"] = sorted(set(r["codes"]))
            if r["source_repeat"] >= 4:
                r["decor_score"] += 2
                r["reasons"].append("同来源重复出现 x%d [+2]" % r["source_repeat"])
            else:
                r["decor_score"] += 1
                r["reasons"].append("同来源重复出现 x%d [+1]" % r["source_repeat"])
            # Recompute verdict after repetition evidence.
            r["verdict"] = verdict_for(r["decor_score"], r["content_score"])

    verdict_counts = Counter(r["verdict"] for r in records)
    kind_counts = Counter(r["src_kind"] for r in records)
    code_counts = Counter(code for r in records for code in set(r["codes"]))
    groups = build_groups(records)
    groups.sort(key=lambda g: (verdict_order(g["records"][0]["verdict"]), -g["count"], g["records"][0]["path"]))
    summary = {
        "images_total": len(records),
        "images_skipped": skipped_imgs,
        "verdicts": dict(verdict_counts),
        "src_kinds": dict(kind_counts),
        "evidence_counts": dict(code_counts.most_common()),
        "image_parts": len(image_parts),
        "unique_binary_images": len(by_sha),
        "repeated_source_groups": sum(1 for n in source_counts.values() if n >= 2),
        "nominal_landmarks": {k: tags_count.get(k, 0) for k in sorted(LANDMARK_TAGS)},
    }
    # Text report.
    lines: list[str] = []
    lines.append("MHTML 图片结构探测报告  v%s" % PROBE_VERSION)
    lines.append("生成时间: %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    lines.append("文件: %s" % input_path)
    lines.append("大小: %d 字节 | SHA-256: %s" % (file_size, file_sha[:16] + "..."))
    lines.append("")
    lines.append("[1] MIME / 文档概况")
    lines.append("MIME: %s | HTML charset=%s | HTML 文本约 %d 字符" % (message.get_content_type(), charset or "(未声明)", len(html_text)))
    lines.append("部件类型: " + ", ".join("%s=%d" % (k, v) for k, v in type_counts.most_common(14)))
    lines.append("标题: %s" % (title or "(无 title)"))
    lines.append("DOM 标签: img=%d, picture=%d, source=%d, 已跳过(script/style/noscript/template 内)=%d" % (
        tags_count.get("img", 0), tags_count.get("picture", 0), tags_count.get("source", 0), skipped_imgs))
    lines.append("结构位置统计: " + ", ".join("%s=%d" % (k, v) for k, v in summary["nominal_landmarks"].items()))
    lines.append("")
    lines.append("[2] CSS 线索（用于判断是否被样式隐藏或定位）")
    lines.append("style 块=%d | stylesheet link=%d | MHTML CSS 资源=%d | 解析到相关规则=%d" % (
        len(style_texts), len(stylesheet_links), len(css_parts), len(css_rules)))
    if top_css_rules:
        lines.append("优先展示的布局/尺寸/隐藏规则（最多 12 条）:")
        for rule in top_css_rules:
            lines.append("  - " + css_rule_text(rule))
    else:
        lines.append("没有解析到带布局/定位/尺寸声明的 CSS 规则（可能是外链样式未随 MHTML 保存，或规则由脚本生成）。")
    lines.append("")
    lines.append("[3] 图片统计与方案A启发式预览")
    lines.append("img 标签实际分析=%d | 嵌入/MIME 图片部件=%d | 不同图片二进制=%d | 重复来源组=%d" % (
        len(records), len(image_parts), len(by_sha), summary["repeated_source_groups"]))
    lines.append("图片来源: " + (", ".join("%s=%d" % (k, v) for k, v in kind_counts.most_common()) or "(无)"))
    lines.append("启发式判定: LIKELY_DECORATIVE(大概率装饰)=%d | LIKELY_CONTENT(大概率正文)=%d | UNCERTAIN(不确定)=%d" % (
        verdict_counts.get("LIKELY_DECORATIVE", 0), verdict_counts.get("LIKELY_CONTENT", 0), verdict_counts.get("UNCERTAIN", 0)))
    if code_counts:
        lines.append("证据计数: " + ", ".join("%s=%d" % (k, v) for k, v in code_counts.most_common(18)))
    if errors:
        lines.append("探测备注: " + "; ".join(errors))
    lines.append("图例: LIKELY_DECORATIVE=方案A大概率默认隐藏; LIKELY_CONTENT=大概率保留; UNCERTAIN=需要你看图判断")
    lines.append("")
    lines.append("[4] 按结构分组的图片（每组只展示代表；同类重复只计一次）")
    shown = groups[:max_groups]
    for index, group in enumerate(shown, 1):
        rec = group["records"][0]
        count = group["count"]
        lines.append("-" * 96)
        lines.append("[G%02d] %s | 同结构 x%d | 得分 装饰=%d 正文=%d" % (
            index, label_verdict(rec["verdict"]), count, rec["decor_score"], rec["content_score"]))
        dims_text = ("%dx%d" % (rec["display_w"], rec["display_h"])) if rec["display_w"] and rec["display_h"] else "未知"
        actual_text = ("%dx%d" % tuple(rec["dims"])) if rec.get("dims") else "未知"
        mime_text = rec.get("mime") or "未知"
        lines.append("    显示尺寸=%s (%s) | 原图像素=%s | 类型=%s | 大小=%s | 来源=%s | 重复=来源x%d/二进制x%d" % (
            dims_text, rec.get("display_size_source"), actual_text, mime_text,
            str(rec.get("resource_bytes")) + "B" if rec.get("resource_bytes") is not None else "-",
            rec.get("src_kind"), rec.get("source_repeat", 1), rec.get("binary_repeat", 1)))
        lines.append("    alt=%r | title=%r | class=%r | id=%r | aria-hidden=%r" % (
            rec.get("alt") or "", rec.get("title") or "", rec.get("class") or "", rec.get("id") or "", rec.get("aria_hidden") or ""))
        lines.append("    来源: " + str(rec.get("src") or "(空)"))
        lines.append("    位置: " + str(rec.get("path") or ""))
        if rec.get("landmark"):
            lines.append("    位置语义: landmark=%s%s%s" % (
                rec["landmark"], " (位于article/main内)" if rec.get("landmark_inside_content") else "",
                " | figure上下文" if rec.get("figure_context") else ""))
        if rec.get("inside_link"):
            lines.append("    链接: kind=%s | href=%s | link_text=%r" % (
                rec.get("link_kind"), rec.get("link_href") or "", rec.get("link_text") or ""))
        if rec.get("inline_hits"):
            lines.append("    内联样式: " + " ; ".join("%s{%s}" % (i["node"], i["text"]) for i in rec["inline_hits"][:4]))
        if rec.get("css_hits"):
            lines.append("    命中的CSS: " + " ; ".join(rec["css_hits"][:4]))
        if rec.get("reasons"):
            lines.append("    证据: " + " ; ".join(rec["reasons"][:12]))
    if len(groups) > len(shown):
        lines.append("-" * 96)
        lines.append("... 还有 %d 个结构组未在屏幕展开；请查看同名 .json 的 images 全部记录。" % (len(groups) - len(shown)))
    lines.append("")
    lines.append("说明：这是校准用启发式预览，不是最终分类；脚本不修改文件、不执行脚本、不访问网络，也不输出 HTML 正文或图片原始数据。")
    report_text = "\n".join(lines) + "\n"
    report_json = {
        "probe_version": PROBE_VERSION,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "file": {"path": str(input_path), "name": input_path.name, "size": file_size, "sha256": file_sha},
        "mime": {"type": message.get_content_type(), "html_charset": charset, "part_types": dict(type_counts)},
        "dom": {
            "title": title, "tag_counts": {k: tags_count.get(k, 0) for k in ("img", "picture", "source", "a", "header", "nav", "footer", "aside", "main", "article", "figure", "style", "link")},
            "img_nodes_skipped": skipped_imgs, "nominal_landmarks": summary["nominal_landmarks"],
        },
        "css": {
            "style_blocks": len(style_texts), "stylesheet_links": len(stylesheet_links), "css_parts": len(css_parts),
            "rules_parsed": len(css_rules), "top_rules": [css_rule_text(r) for r in top_css_rules],
        },
        "summary": summary,
        "images": records,
    }
    return report_text, report_json


def write_report(out_dir: Path, input_path: Path, text: str, data: dict[str, Any]) -> tuple[Path, Path]:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    stem = re.sub(r"[^A-Za-z0-9_.\-\u4e00-\u9fff]+", "_", input_path.stem)[:60] or "mhtml"
    base = "mhtml_probe_%s_%s" % (stem, stamp)
    out_dir.mkdir(parents=True, exist_ok=True)
    txt_path = out_dir / (base + ".txt")
    json_path = out_dir / (base + ".json")
    txt_path.write_text(text, encoding="utf-8-sig", newline="\n")
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return txt_path, json_path


def choose_out_dir(explicit: str, input_path: Path) -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    else:
        candidates += [Path.cwd(), input_path.parent, Path.home() / "Desktop", Path(tempfile.gettempdir())]
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / (".mhtml_probe_write_test_%d" % os.getpid())
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return candidate
        except OSError:
            continue
    return Path(tempfile.gettempdir())


def configure_console() -> None:
    """Use UTF-8 in Windows conhost/cmd as well as in redirected output/log files."""
    if os.name == "nt":
        try:
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
        except Exception:
            pass
    for stream_name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    configure_console()
    ap = argparse.ArgumentParser(prog="MhtmlProbe", description="MHTML 图片结构探测器（只读、只输出结构线索）")
    ap.add_argument("paths", nargs="*", help="一个或多个 .mhtml/.mht 文件，或含这些文件的目录")
    ap.add_argument("--out-dir", default="", help="日志输出目录（默认当前目录或可写的回退目录）")
    ap.add_argument("--max-groups", type=int, default=60, help="屏幕上最多展示多少组（JSON 始终包含全部）")
    ap.add_argument("--no-pause", action="store_true", help="结束后不等待按 Enter")
    ap.add_argument("--version", action="store_true", help="显示版本")
    args = ap.parse_args(argv)
    if args.version:
        print("MhtmlProbe %s" % PROBE_VERSION)
        return 0
    paths = list(args.paths)
    inputs: list[Path] = []
    if not paths:
        if not sys.stdin.isatty():
            print("没有提供 MHTML 文件路径。用法: MhtmlProbe.exe <文件.mhtml>")
            return 2
        raw = input("请输入或拖入 MHTML 文件路径（.mhtml/.mht）后按 Enter: ").strip().strip('"').strip("'")
        if raw:
            paths = [raw]
    for raw in paths:
        p = Path(raw.strip().strip('"').strip("'")).expanduser()
        if p.is_dir():
            found = sorted(list(p.glob("*.mht")) + list(p.glob("*.mhtml")) + list(p.glob("*.MHT")) + list(p.glob("*.MHTML")))
            if not found:
                found = sorted(set(list(p.rglob("*.mht")) + list(p.rglob("*.mhtml")) + list(p.rglob("*.MHT")) + list(p.rglob("*.MHTML"))))
            inputs.extend(found)
        elif p.is_file():
            inputs.append(p)
        else:
            print("找不到文件或目录:", raw)
    if not inputs:
        print("没有可探测的 .mhtml/.mht 文件。")
        if not args.no_pause and sys.stdin.isatty():
            input("按 Enter 退出...")
        return 2
    exit_code = 0
    for input_path in inputs:
        print("=" * 96)
        try:
            text, data = probe_one(input_path, max_groups=max(1, int(args.max_groups)))
            print(text)
            out_dir = choose_out_dir(args.out_dir, input_path)
            try:
                txt_path, json_path = write_report(out_dir, input_path, text, data)
                print("日志已保存:")
                print("  " + str(txt_path))
                print("  " + str(json_path))
            except OSError as exc:
                print("日志写盘失败（报告仍已显示在屏幕）:", exc)
        except Exception as exc:
            exit_code = 1
            print("探测失败:", exc)
            print("请把这一段错误信息和文件类型发给开发人员。")
    if not args.no_pause and sys.stdin.isatty():
        try:
            input("\n探测完成。按 Enter 键关闭...")
        except EOFError:
            pass
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
