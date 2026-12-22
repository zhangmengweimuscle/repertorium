from __future__ import annotations

import base64
import binascii
import os
import posixpath
import re
from html.parser import HTMLParser as _StdHTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from .parser_common import (
    ParseContext, ParseError, finalize_document, inline_text, make_table, text_cell,
    trim_inlines as _trim_inlines, warning,
)
from .util import decode_bytes, normalize_ws

RASTER_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".bmp": "image/bmp", ".webp": "image/webp",
}
SUPPORTED_IMAGE_MIME = set(RASTER_MIME.values())
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
SKIP_TAGS = {"script", "style", "noscript", "template", "head", "title", "meta", "link", "base"}
BLOCK_TAGS = {
    "html", "body", "div", "section", "article", "main", "aside", "header", "footer", "nav",
    "form", "fieldset", "details", "summary", "figure", "figcaption", "dl", "dt", "dd", "address",
}
INLINE_TAGS = {"a", "abbr", "b", "bdi", "bdo", "cite", "code", "data", "dfn", "em", "font", "i", "kbd", "mark", "q", "s", "samp", "small", "span", "strong", "sub", "sup", "time", "u", "var"}


class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict[str, str] | None = None, parent: "Node | None" = None):
        self.tag = tag
        self.attrs = attrs or {}
        self.children: list[Node | str] = []
        self.parent = parent


class _TreeBuilder(_StdHTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#document")
        self.stack: list[Node] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        # Light implicit-close handling for common omitted end tags in saved HTML.
        if self.stack[-1].tag == "p" and tag in {
            "address", "article", "aside", "blockquote", "div", "dl", "fieldset", "footer", "form",
            "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "main", "nav", "ol", "p", "pre",
            "section", "table", "ul",
        }:
            self.stack.pop()
        elif tag == "li" and self.stack[-1].tag == "li":
            self.stack.pop()
        elif tag in ("td", "th") and self.stack[-1].tag in ("td", "th"):
            self.stack.pop()
        elif tag == "tr" and self.stack[-1].tag in ("td", "th", "tr"):
            while len(self.stack) > 1 and self.stack[-1].tag in ("td", "th", "tr"):
                self.stack.pop()
        node = Node(tag, {k.lower(): (v or "") for k, v in attrs}, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        node = Node(tag, {k.lower(): (v or "") for k, v in attrs}, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in VOID_TAGS:
            # Self-closing non-void: keep as empty node.
            pass

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        if data:
            self.stack[-1].children.append(data)


def _children(node: Node, tag: str | None = None) -> list[Node]:
    return [c for c in node.children if isinstance(c, Node) and (tag is None or c.tag == tag)]


def _raw_text(node: Node, *, skip: set[str] | None = None) -> str:
    skip = skip or set()
    parts: list[str] = []
    for child in node.children:
        if isinstance(child, str):
            parts.append(child)
        elif child.tag in skip:
            continue
        elif child.tag == "br":
            parts.append("\n")
        else:
            parts.append(_raw_text(child, skip=skip))
    return "".join(parts)


def _cell_text(node: Node) -> str:
    """Text in a table cell; block boundaries become newlines, nested tables remain readable."""
    parts: list[str] = []

    def rec(n: Node) -> None:
        for c in n.children:
            if isinstance(c, str):
                parts.append(c)
            elif c.tag in ("script", "style", "noscript", "template"):
                continue
            elif c.tag == "br":
                parts.append("\n")
            elif c.tag in ("p", "div", "li", "tr", "td", "th", "table", "h1", "h2", "h3", "h4", "h5", "h6"):
                if parts and not parts[-1].endswith("\n"):
                    parts.append("\n")
                rec(c)
                if parts and not parts[-1].endswith("\n"):
                    parts.append("\n")
            else:
                rec(c)
    rec(node)
    text = normalize_ws("".join(parts))
    return text.strip()


class HtmlDocParser:
    def __init__(self, data: bytes, ctx: ParseContext, *, original_title: str, source_format: str,
                 charset_hint: str = "", embedded_resources: dict[str, dict[str, Any]] | None = None,
                 base_url: str = ""):
        self.data = data
        self.ctx = ctx
        self.original_title = original_title
        self.source_format = source_format
        self.charset_hint = charset_hint.lower().strip()
        # MHTML resources keyed by normalized Content-ID (with/without cid:) and
        # Content-Location/URL/path variants. Values are {"mime": str, "data": bytes}.
        self.embedded_resources = embedded_resources or {}
        self.base_url = base_url or ""
        self.blocks: list[dict[str, Any]] = []
        self.tables: list[dict[str, Any]] = []
        self.assets: list[dict[str, Any]] = []
        self.warnings: list[dict[str, Any]] = []
        self._warned_remote_images: set[str] = set()
        self._warned_scripts = False
        self._warned_style = False
        self._warned_embedded = False
        self._mhtml_images: list[dict[str, Any]] = []
        self._mhtml_decorative_count = 0

    def parse(self) -> dict[str, Any]:
        head = self.data[:8192].decode("ascii", "ignore")
        m = re.search(r"charset\s*=\s*[\"']?([A-Za-z0-9_\-]+)", head, re.I)
        prefer = m.group(1).lower() if m else self.charset_hint
        enc_warnings: list[str] = []
        if not self.data.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")):
            try:
                text = self.data.decode("utf-8")
                encoding = "utf-8"
            except UnicodeDecodeError:
                text, encoding, enc_warnings = decode_bytes(self.data, prefer=prefer)
        else:
            text, encoding, enc_warnings = decode_bytes(self.data, prefer=prefer)
        if prefer and encoding.lower() not in (prefer, prefer.replace("_", "-"), "utf-8-sig", "utf-16-le", "utf-16-be"):
            # Browsers often declare a wrong label; only note it if the declaration itself is a known mismatch.
            if encoding.lower().replace("_", "-") != prefer.replace("_", "-"):
                self.warnings.append(warning(
                    "html_encoding_mismatch", "HTML 声明的编码与实际解码不一致，已按可验证文本解码",
                    scope={"declared": prefer, "used": encoding}, completeness=False,
                ))
        for msg in enc_warnings:
            self.warnings.append(warning("encoding_fallback", msg, completeness=False))
        builder = _TreeBuilder()
        try:
            builder.feed(text)
            builder.close()
        except Exception as exc:
            raise ParseError("html_parse_error", "HTML 无法解析：" + str(exc))
        root = builder.root
        title = self.original_title
        title_source = "filename"
        for t in self._iter(root, "title"):
            title_text = normalize_ws(_raw_text(t)).strip()
            if title_text:
                title = title_text
                title_source = "metadata"
            break
        if next(self._iter(root, "script"), None) is not None:
            self._warned_scripts = True
            self.warnings.append(warning(
                "scripts_not_executed", "页面含脚本；本应用不执行脚本，脚本动态生成的内容可能未收录",
                completeness=True,
            ))
        if next(self._iter(root, "style"), None) is not None or next(self._iter(root, "link"), None) is not None:
            self.warnings.append(warning(
                "html_styles_not_converted", "页面的样式表/样式规则未按原样转换，仅保留文字与结构语义",
                completeness=False,
            ))
        bodies = list(self._iter(root, "body"))
        body = bodies[0] if bodies else root
        self._walk(body)
        self._propagate_mhtml_decorative_roles()
        if self.source_format == "mhtml":
            self._prune_mhtml_decorative_blocks()
        parsed = finalize_document(
            self.ctx, title=title, blocks=self.blocks, tables=self.tables, assets=self.assets,
            warnings=self.warnings, source_format=self.source_format, title_source=title_source,
        )
        parsed["meta"] = {"actual_format": "html", "source_encoding": encoding}
        if self.source_format == "mhtml":
            decorative = [image for image in self._mhtml_images if image.get("role") == "decorative"]
            parsed["meta"]["decorative_images_omitted"] = len(decorative)
            parsed["meta"]["decorative_images"] = [
                {"asset_id": image.get("asset_id") or "", "alt": image.get("alt") or "",
                 "reason": image.get("role_reason") or "decorative"}
                for image in decorative
            ]
        return parsed

    def _iter(self, node: Node, tag: str):
        for c in node.children:
            if isinstance(c, Node):
                if c.tag == tag:
                    yield c
                yield from self._iter(c, tag)

    def _collect_marks(self, marks: list[str], tag: str) -> list[str]:
        extra = {"strong": "strong", "b": "strong", "em": "em", "i": "em", "code": "code", "kbd": "code", "samp": "code"}.get(tag)
        return list(dict.fromkeys(marks + ([extra] if extra else [])))

    @staticmethod
    def _push_text(out: list[dict[str, Any]], text: str, marks: list[str]) -> None:
        if not text:
            return
        if out and out[-1].get("type") == "text" and out[-1].get("marks", []) == marks:
            out[-1]["text"] += text
        else:
            out.append({"type": "text", "text": text, "marks": list(marks)})

    def _asset_from_bytes(self, raw: bytes, mime: str, alt: str) -> dict[str, Any] | None:
        if len(raw) > self.ctx.max_asset_bytes:
            self.warnings.append(warning("image_too_large", "HTML 中的图片超过资源大小上限，未转换",
                                         scope={"alt": alt}, completeness=True))
            return None
        asset = self.ctx.new_asset(raw, mime)
        if not any(a["id"] == asset["id"] for a in self.assets):
            self.assets.append(asset)
        return {"type": "image", "asset_id": asset["id"], "alt": alt or "图片", "status": "resolved"}

    def _embedded_resource(self, src: str) -> dict[str, Any] | None:
        if not self.embedded_resources:
            return None
        low = src.strip().lower()
        raw = unquote(low)
        candidates = [low, raw]
        if low.startswith("cid:"):
            cid = raw[4:].strip().strip("<>")
            candidates += ["cid:" + cid, cid, "<" + cid + ">"]
        else:
            joined = ""
            if self.base_url:
                try:
                    joined = urljoin(self.base_url, src).split("#", 1)[0].strip().lower()
                except ValueError:
                    joined = ""
                if joined:
                    candidates += [joined, unquote(joined)]
                    path = urlsplit(joined).path.lower()
                    candidates += [path, path.lstrip("/"), unquote(path), unquote(path).lstrip("/")]
            try:
                path = urlsplit(raw).path.lower()
                candidates += [path, path.lstrip("/")]
            except ValueError:
                pass
        for key in candidates:
            resource = self.embedded_resources.get(key)
            if resource is not None:
                return resource
        return None

    @staticmethod
    def _inline_style_hidden(style: str) -> bool:
        for chunk in str(style or "").split(";"):
            if ":" not in chunk:
                continue
            prop, value = chunk.split(":", 1)
            prop = prop.strip().lower()
            value = value.split("!", 1)[0].strip().lower()
            if prop == "display" and value == "none":
                return True
            if prop == "visibility" and value in ("hidden", "collapse"):
                return True
            if prop == "opacity" and value in ("0", "0.0", "0%"):
                return True
        return False

    @staticmethod
    def _node_tokens(node: Node) -> set[str]:
        tokens: set[str] = set()
        for value in (node.attrs.get("class") or "", node.attrs.get("id") or ""):
            tokens.update(token.lower() for token in value.split() if token)
        return tokens

    def _mhtml_decorative_reason(self, node: Node) -> str:
        """Structural signatures confirmed on the two supported MHTML page templates."""
        chain: list[Node] = [node]
        current = node.parent
        while current is not None and current.tag != "#document":
            chain.append(current)
            current = current.parent
        for item in chain:
            if self._inline_style_hidden(item.attrs.get("style") or ""):
                return "image_inline_hidden" if item is node else "ancestor_inline_hidden"
        tokens: set[str] = set()
        for item in chain:
            tokens.update(self._node_tokens(item))
        if tokens & {"globalheader", "indexheader", "site-header", "page-header", "masthead"}:
            return "global_header_container"
        if tokens & {"ant-avatar", "ant-avatar-image", "ant-avatar-square", "avatarpopover",
                     "avatar-image", "avatarimage", "user-avatar", "profile-picture"}:
            return "avatar_container"
        alt = (node.attrs.get("alt") or "").strip().lower()
        own_class = (node.attrs.get("class") or "").lower()
        own_id = (node.attrs.get("id") or "").lower()
        if "avatar" in alt or "头像" in alt or "avatar" in own_class or "avatar" in own_id:
            return "avatar_semantics"
        # Template B: comment-info > p.author > … > span > img (avatars, including data URIs).
        # HTML's parser may implicitly close <p> before nested <div>s, so use the
        # stable comment-info ancestor rather than requiring p.author to remain a parent.
        if any(token in ("comment-info", "commentinfo") for token in tokens):
            return "comment_author_avatar"
        if any("answer_all_question_header" in token or token == "answerquestion_header" for token in tokens):
            return "section_header_icon"
        src = (node.attrs.get("src") or "").strip().lower()
        if src and not src.startswith("data:"):
            try:
                basename = posixpath.basename(urlsplit(src).path).lower()
            except ValueError:
                basename = ""
            has_comment = any("comment" in token or token in ("comment-thread", "discussion-container") for token in tokens)
            if has_comment and basename and re.match(r"^(avatar|official|logo)[._-]", basename):
                return "comment_avatar_or_logo"
        return ""

    def _html_image(self, node: Node) -> dict[str, Any] | None:
        image = self._extract_image(node)
        if image is not None and self.source_format == "mhtml":
            reason = self._mhtml_decorative_reason(node)
            if reason:
                image["role"] = "decorative"
                image["role_reason"] = reason
            self._mhtml_images.append(image)
        return image

    def _propagate_mhtml_decorative_roles(self) -> None:
        """Share semantic avatar/logo findings with all copies of the same asset.

        Hidden copies do NOT propagate: a lightbox copy of a content image is
        normally hidden while a visible copy of the same binary must stay.
        """
        propagate_reasons = {
            "global_header_container", "avatar_container", "avatar_semantics",
            "comment_author_avatar", "comment_avatar_or_logo",
        }
        decorative_assets = {
            image.get("asset_id") for image in self._mhtml_images
            if image.get("role") == "decorative" and image.get("role_reason") in propagate_reasons
            and image.get("asset_id")
        }
        for image in self._mhtml_images:
            if image.get("role") != "decorative" and image.get("asset_id") in decorative_assets:
                image["role"] = "decorative"
                image["role_reason"] = "same_asset_as_decorative"
        self._mhtml_decorative_count = sum(1 for image in self._mhtml_images if image.get("role") == "decorative")

    def _prune_mhtml_decorative_blocks(self) -> None:
        """After same-asset propagation, drop blocks that contain only decorative images."""
        kept: list[dict[str, Any]] = []
        for block in self.blocks:
            typ = block.get("type")
            if typ in ("paragraph", "list_item", "quote", "heading"):
                inlines = block.get("inlines") or []
                text = inline_text(inlines).strip()
                block["text"] = text
                has_visible_image = any(
                    isinstance(n, dict) and n.get("type") == "image" and n.get("role") != "decorative"
                    for n in inlines
                )
                if not text and not has_visible_image:
                    continue
            kept.append(block)
        self.blocks = kept

    def _extract_image(self, node: Node) -> dict[str, Any] | None:
        alt = (node.attrs.get("alt") or "").strip()
        src = (node.attrs.get("src") or "").strip()
        if not src:
            return None
        low = src.lower()
        embedded = self._embedded_resource(src)
        if embedded is not None:
            mime = str(embedded.get("mime") or "").lower()
            raw = embedded.get("data") or b""
            if mime not in SUPPORTED_IMAGE_MIME or not isinstance(raw, (bytes, bytearray)):
                self.warnings.append(warning(
                    "image_not_converted", "归档网页中的嵌入图片类型不受支持或格式不安全，未转换",
                    scope={"alt": alt}, completeness=True,
                ))
                return {"type": "image", "alt": alt, "status": "unavailable", "reason": "不支持的图片数据"}
            return self._asset_from_bytes(bytes(raw), mime, alt)
        if low.startswith("cid:"):
            self.warnings.append(warning(
                "embedded_image_missing", "网页引用的内嵌图片未找到，未转换",
                scope={"alt": alt}, completeness=True,
            ))
            return {"type": "image", "alt": alt or "内嵌图片", "status": "unavailable", "reason": "内嵌图片缺失"}
        if low.startswith("data:image/"):
            m = re.match(r"^data:(image/(?:png|jpeg|jpg|gif|webp|bmp));base64,(.*)$", src, re.I | re.S)
            if not m:
                self.warnings.append(warning("image_not_converted", "HTML 中的内嵌图片类型不受支持或格式不安全，未转换",
                                             scope={"alt": alt}, completeness=True))
                return {"type": "image", "alt": alt, "status": "unavailable", "reason": "不支持的图片数据"}
            try:
                raw = base64.b64decode(m.group(2), validate=True)
            except (binascii.Error, ValueError):
                self.warnings.append(warning("image_not_converted", "HTML 中的内嵌图片数据损坏，未转换",
                                             scope={"alt": alt}, completeness=True))
                return {"type": "image", "alt": alt, "status": "unavailable", "reason": "内嵌图片数据损坏"}
            mime = m.group(1).lower().replace("image/jpg", "image/jpeg")
            return self._asset_from_bytes(raw, mime, alt)
        if low.startswith("http://") or low.startswith("https://") or low.startswith("//"):
            if src not in self._warned_remote_images:
                self._warned_remote_images.add(src)
                self.warnings.append(warning("remote_image_not_fetched", "页面引用远程图片；已保留替代文字/链接，但未联网抓取",
                                             scope={"alt": alt}, completeness=True))
            return {"type": "image", "alt": alt or "远程图片", "status": "unavailable", "reason": "远程图片未抓取",
                    "remote": True}
        # Local relative image: only read files that are inside the managed inbox and were supplied.
        try:
            parts = urlsplit(src)
        except ValueError:
            return None
        if parts.scheme or parts.netloc:
            return None
        if not self.ctx.source_abs_path or not self.ctx.inbox_root:
            self.warnings.append(warning("local_image_not_imported", "HTML 引用的本地图片未随文档投入，未转换",
                                         scope={"alt": alt}, completeness=True))
            return {"type": "image", "alt": alt, "status": "unavailable", "reason": "本地图片未随文档投入"}
        rel = unquote(parts.path or "").replace("\\", "/")
        if not rel or rel.startswith("/"):
            return None
        try:
            root = Path(self.ctx.inbox_root).resolve()
            target = (Path(self.ctx.source_abs_path).resolve().parent / rel).resolve()
            target.relative_to(root)
            if not target.is_file() or target.stat().st_size > self.ctx.max_asset_bytes:
                raise OSError("not available")
            mime = RASTER_MIME.get(target.suffix.lower())
            if not mime:
                raise OSError("unsupported")
            raw = target.read_bytes()
        except (ValueError, OSError):
            self.warnings.append(warning("local_image_not_imported", "HTML 引用的本地图片不存在、超出目录或不支持，未转换",
                                         scope={"alt": alt}, completeness=True))
            return {"type": "image", "alt": alt, "status": "unavailable", "reason": "本地图片不可用"}
        return self._asset_from_bytes(raw, mime, alt)

    def _parse_inlines(self, nodes: list[Node | str], marks: list[str] | None = None) -> list[dict[str, Any]]:
        marks = marks or []
        out: list[dict[str, Any]] = []
        for child in nodes:
            if isinstance(child, str):
                self._push_text(out, re.sub(r"\s+", " ", child), marks)
                continue
            tag = child.tag
            if tag in ("script", "style", "noscript", "template"):
                continue
            if tag == "br":
                self._push_text(out, "\n", marks)
            elif tag == "img":
                img = self._html_image(child)
                if img:
                    out.append(img)
            elif tag == "a":
                kids = self._parse_inlines(child.children, marks)
                href = child.attrs.get("href")
                if href is not None and kids:
                    out.append({
                        "type": "link", "children": kids,
                        "_raw_link": {"href": href.strip(), "anchor": "", "origin": "html"},
                    })
                else:
                    out.extend(kids)
            elif tag in ("iframe", "object", "embed", "canvas", "svg"):
                if not self._warned_embedded:
                    self.warnings.append(warning(
                        "embedded_content_not_converted", "页面含内嵌对象/画布等动态内容，P0 未转换这些对象",
                        completeness=True,
                    ))
                    self._warned_embedded = True
            elif tag in VOID_TAGS:
                continue
            else:
                out.extend(self._parse_inlines(child.children, self._collect_marks(marks, tag)))
        return out

    def _bookmarks(self, node: Node) -> list[str]:
        names: list[str] = []
        for el in [node] + [c for c in node.children if isinstance(c, Node)]:
            for attr in ("id", "name") if el.tag == "a" else ("id",):
                val = el.attrs.get(attr)
                if val and val not in names:
                    names.append(val)
        return names

    def _append_inline_block(self, node: Node, *, block_type: str = "paragraph", extra: dict[str, Any] | None = None) -> None:
        inlines = _trim_inlines(self._parse_inlines(node.children, []))
        if not inlines:
            return
        text = inline_text(inlines).strip()
        if not text and not any(n.get("type") == "image" and n.get("role") != "decorative" for n in inlines):
            return
        block = {"type": block_type, "inlines": inlines, "text": text}
        if extra:
            block.update(extra)
        names = self._bookmarks(node)
        if names:
            block["_bookmarks"] = names
        self.blocks.append(block)

    def _walk_list(self, node: Node, ordered: bool, level: int) -> None:
        for li in _children(node, "li"):
            inline_nodes = [c for c in li.children if not (isinstance(c, Node) and c.tag in ("ul", "ol"))]
            holder = Node("div")
            holder.children = inline_nodes
            inlines = _trim_inlines(self._parse_inlines(holder.children, []))
            if inline_text(inlines).strip() or any(n.get("type") == "image" and n.get("role") != "decorative" for n in inlines):
                block = {"type": "list_item", "ordered": ordered, "level": max(1, level + 1),
                         "inlines": inlines, "text": inline_text(inlines).strip()}
                names = self._bookmarks(li)
                if names:
                    block["_bookmarks"] = names
                self.blocks.append(block)
            for sub in li.children:
                if isinstance(sub, Node) and sub.tag in ("ul", "ol"):
                    self._walk_list(sub, sub.tag == "ol", level + 1)

    def _walk(self, node: Node, *, level: int = 0) -> None:
        pending: list[dict[str, Any]] = []
        pending_bookmarks: list[str] = []

        def flush() -> None:
            nonlocal pending, pending_bookmarks
            nodes = _trim_inlines(pending)
            pending = []
            if not nodes:
                pending_bookmarks = []
                return
            text = inline_text(nodes).strip()
            if not text and not any(n.get("type") == "image" and n.get("role") != "decorative" for n in nodes):
                pending_bookmarks = []
                return
            block: dict[str, Any] = {"type": "paragraph", "inlines": nodes, "text": text}
            if pending_bookmarks:
                block["_bookmarks"] = pending_bookmarks
                pending_bookmarks = []
            self.blocks.append(block)

        for child in node.children:
            if isinstance(child, str):
                self._push_text(pending, re.sub(r"\s+", " ", child), [])
                continue
            tag = child.tag
            if tag in SKIP_TAGS:
                continue
            if re.fullmatch(r"h[1-6]", tag):
                flush()
                nodes = _trim_inlines(self._parse_inlines(child.children, []))
                text = inline_text(nodes).strip()
                if text:
                    block = {"type": "heading", "level": int(tag[1]), "text": text, "inlines": nodes}
                    names = self._bookmarks(child)
                    if names:
                        block["_bookmarks"] = names
                    self.blocks.append(block)
                continue
            if tag == "p":
                flush()
                self._append_inline_block(child, extra={"_bookmarks": self._bookmarks(child)} if self._bookmarks(child) else None)
                continue
            if tag in ("ul", "ol"):
                flush()
                self._walk_list(child, tag == "ol", 0)
                continue
            if tag == "table":
                flush()
                if (child.attrs.get("role") or "").lower() in ("presentation", "none"):
                    # Layout table: render its cells as ordinary containers rather than inventing a data table.
                    for tr in [c for c in self._iter(child, "tr")]:
                        for cell in [c for c in tr.children if isinstance(c, Node) and c.tag in ("td", "th")]:
                            self._walk(cell)
                else:
                    self._handle_table(child)
                continue
            if tag == "pre":
                flush()
                code = _raw_text(child).replace("\r\n", "\n").replace("\r", "\n").strip("\n")
                if code.strip():
                    self.blocks.append({"type": "code", "text": code, "language": ""})
                continue
            if tag == "hr":
                flush()
                self.blocks.append({"type": "separator"})
                continue
            if tag == "blockquote":
                flush()
                # Quote children may contain paragraphs, lists or tables. Recurse structurally;
                # the quotation's meaning is retained by text and indentation-neutral paragraphs.
                self._walk(child)
                continue
            if tag in ("div", "section", "article", "main", "aside", "header", "footer", "nav",
                       "form", "fieldset", "details", "figure", "dl"):
                flush()
                self._walk(child)
                continue
            if tag in ("figcaption", "summary", "dt", "dd", "legend", "label"):
                flush()
                self._append_inline_block(child)
                continue
            if tag in ("iframe", "object", "embed", "canvas", "svg"):
                flush()
                if not self._warned_embedded:
                    self.warnings.append(warning(
                        "embedded_content_not_converted", "页面含内嵌对象/画布等动态内容，P0 未转换这些对象",
                        completeness=True,
                    ))
                    self._warned_embedded = True
                continue
            # Inline content at block level (including links, spans, images and text).
            pending.extend(self._parse_inlines([child], []))
        flush()

    def _handle_table(self, table_node: Node) -> None:
        rows_info: list[tuple[Node, bool]] = []

        def collect(n: Node, in_head: bool) -> None:
            for c in n.children:
                if not isinstance(c, Node):
                    continue
                if c.tag == "tr":
                    rows_info.append((c, in_head))
                elif c.tag in ("thead", "tbody", "tfoot"):
                    collect(c, in_head or c.tag == "thead")
                elif c.tag == "table":
                    continue
                elif c.tag != "caption":
                    collect(c, in_head)
        collect(table_node, False)
        if not rows_info:
            return
        grid: dict[tuple[int, int], dict[str, Any]] = {}
        occupied: set[tuple[int, int]] = set()
        merges: list[dict[str, Any]] = []
        header_rows: list[int] = []
        max_cols = 0
        max_rows = len(rows_info)
        for r, (tr, in_head) in enumerate(rows_info):
            col = 0
            cells = [c for c in tr.children if isinstance(c, Node) and c.tag in ("td", "th")]
            has_th = any(c.tag == "th" for c in cells)
            if in_head or (has_th and len(cells) > 1):
                header_rows.append(r)
            for cell in cells:
                while (r, col) in occupied:
                    col += 1
                try:
                    colspan = max(1, min(1000, int(cell.attrs.get("colspan") or "1")))
                    rowspan = max(1, min(1000, int(cell.attrs.get("rowspan") or "1")))
                except ValueError:
                    colspan = rowspan = 1
                text = _cell_text(cell)
                grid[(r, col)] = text_cell(text)
                for dr in range(rowspan):
                    for dc in range(colspan):
                        if dr == 0 and dc == 0:
                            continue
                        occupied.add((r + dr, col + dc))
                        grid.setdefault((r + dr, col + dc), text_cell(""))
                max_rows = max(max_rows, r + rowspan)
                max_cols = max(max_cols, col + colspan)
                if rowspan > 1 or colspan > 1:
                    merges.append({
                        "row_start": r, "row_end": r + rowspan - 1,
                        "col_start": col, "col_end": col + colspan - 1,
                    })
                col += colspan
        if max_cols <= 0:
            return
        rows: list[dict[str, Any]] = []
        for r in range(max_rows):
            cells = [grid.get((r, c), text_cell("")) for c in range(max_cols)]
            rows.append({"original_row": r + 1, "cells": cells})
        caption = ""
        caps = _children(table_node, "caption")
        if caps:
            caption = normalize_ws(_raw_text(caps[0])).strip()
        name = "表格 %d" % (len(self.tables) + 1)
        tbl = make_table(
            self.ctx, name=name, kind="html_table", rows=rows, col_count=max_cols,
            origin_row=1, origin_col=1, headers=header_rows, merges=merges, caption=caption,
            meta={"header_mode": "explicit" if header_rows else "none"},
        )
        self.tables.append(tbl)
        block: dict[str, Any] = {"type": "table_ref", "table_id": tbl["id"]}
        if caption:
            block["caption"] = caption
        names = self._bookmarks(table_node)
        if names:
            block["_bookmarks"] = names
        self.blocks.append(block)


def parse_html(data: bytes, ctx: ParseContext, *, original_title: str, source_format: str = "html",
               charset_hint: str = "", embedded_resources: dict[str, dict[str, Any]] | None = None,
               base_url: str = "") -> dict[str, Any]:
    return HtmlDocParser(
        data, ctx, original_title=original_title, source_format=source_format,
        charset_hint=charset_hint, embedded_resources=embedded_resources, base_url=base_url,
    ).parse()
