"""Focused MHTML parser checks: embedded images, GBK MIME header, missing resources and safety."""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
from email import charset as email_charset
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from repertorium.fixtures import PNG_1X1, make_mhtml_decorative_fixture, make_mhtml_fixture
from repertorium.parse_mhtml import parse_mhtml
from repertorium.parser_common import ParseContext, ParseError
from repertorium.paths import DataPaths


def mhtml_bytes(html_text: str, charset: str = "utf-8") -> bytes:
    root = MIMEMultipart("related", boundary="----=_MhtmlCheck")
    root["MIME-Version"] = "1.0"
    cs = email_charset.Charset(charset)
    cs.body_encoding = email_charset.QP
    root.attach(MIMEText(html_text, "html", cs))
    return root.as_bytes()


def parse(tmp: pathlib.Path, name: str, data: bytes) -> dict:
    file = tmp / name
    file.write_bytes(data)
    return parse_mhtml(str(file), ParseContext("ver_mhtml_check"), original_title=name)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="repertorium-mhtml-") as temp:
        base = pathlib.Path(temp)
        DataPaths(base / "data")
        # 1. Complete synthetic archive: quoted-printable HTML + base64 images via cid and Content-Location.
        parsed = parse(base, "report.mhtml", make_mhtml_fixture())
        assert parsed["title"] == "MHTML 网页归档样例" and parsed["source_format"] == "mhtml"
        assert not parsed["warnings"], parsed["warnings"]
        assert parsed["meta"]["actual_format"] == "mhtml" and parsed["meta"]["mhtml_image_parts"] == 2
        assert "云杉归档标记" in json.dumps(parsed["blocks"], ensure_ascii=False)
        images = [i for b in parsed["blocks"] for i in b.get("inlines", []) if i.get("type") == "image"]
        assert len(images) == 2 and all(i["status"] == "resolved" and i.get("asset_id") for i in images), images
        assert any(t.get("merges") for t in parsed["tables"]), "merged table must survive MHTML wrapping"
        print("OK complete archive: title, text, 2 embedded images, merged table, no warnings", flush=True)

        # 1b. Actual Chrome Page.captureSnapshot MHTML (quoted-printable HTML with a file/HTTP Content-Location image).
        chrome_fixture = ROOT / "tests" / "fixtures" / "chrome-saved.mhtml"
        chrome = parse_mhtml(str(chrome_fixture), ParseContext("ver_mhtml_chrome"), original_title=chrome_fixture.name)
        chrome_images = [i for b in chrome["blocks"] for i in b.get("inlines", []) if i.get("type") == "image"]
        assert chrome["title"] == "Chrome MHTML 实测" and not chrome["warnings"], chrome["warnings"]
        assert "青鸟单文件" in json.dumps(chrome["blocks"], ensure_ascii=False)
        assert len(chrome_images) == 1 and chrome_images[0]["status"] == "resolved", chrome_images
        assert any(t.get("merges") for t in chrome["tables"])
        print("OK real Chrome captureSnapshot MHTML: title, text, image, merged table, no warnings", flush=True)

        # 1c. Confirmed template signatures: header/avatar/comment/official/section icon/hidden copy.
        deco = parse(base, "templates.mhtml", make_mhtml_decorative_fixture())
        reasons = {item["reason"] for item in deco["meta"]["decorative_images"]}
        assert deco["meta"]["decorative_images_omitted"] == 7, deco["meta"]["decorative_images"]
        assert {"global_header_container", "comment_author_avatar", "section_header_icon",
                "comment_avatar_or_logo", "ancestor_inline_hidden", "same_asset_as_decorative"} <= reasons, reasons

        def collect_images(nodes):
            result = []
            for node in nodes or []:
                if node.get("type") == "image":
                    result.append(node)
                elif node.get("type") == "link":
                    result.extend(collect_images(node.get("children") or []))
            return result

        visible_images = [image for block in deco["blocks"] for image in collect_images(block.get("inlines") or [])
                          if image.get("role") != "decorative"]
        assert [image.get("alt") for image in visible_images] == ["年度营收趋势图"], visible_images
        assert "翠柏正文标记" in json.dumps(deco["blocks"], ensure_ascii=False)
        assert "隐藏副本图表" not in json.dumps([b for b in deco["blocks"] if b.get("role") != "decorative"], ensure_ascii=False)
        print("OK template decorative filter: 7 decorative signatures, hidden copy does not hide visible content image", flush=True)

        # 2. Charset comes only from the MIME Content-Type header (HTML has no meta charset).
        gbk_html = '<!doctype html><html><head><title>内网 GBK 归档</title></head><body><p>青松编码标记：中文应正确解码。</p></body></html>'
        gbk = parse(base, "gbk.mhtml", mhtml_bytes(gbk_html, "gb18030"))
        assert "青松编码标记" in json.dumps(gbk["blocks"], ensure_ascii=False), gbk["meta"]
        assert gbk["meta"]["source_encoding"].lower() in ("gb18030", "gbk"), gbk["meta"]
        print("OK GB18030 header-only charset:", gbk["meta"]["source_encoding"], flush=True)

        # 3. Missing cid image: readable text remains, but the image is explicitly unavailable + completeness warning.
        missing_html = ('<!doctype html><html><head><meta charset="utf-8"><title>缺图归档</title></head>'
                        '<body><p>正文仍然可读</p><img src="cid:missing@example.invalid" alt="缺失图"></body></html>')
        missing = parse(base, "missing.mhtml", mhtml_bytes(missing_html))
        assert "正文仍然可读" in json.dumps(missing["blocks"], ensure_ascii=False)
        assert any(w["code"] == "embedded_image_missing" for w in missing["warnings"]), missing["warnings"]
        missing_images = [i for b in missing["blocks"] for i in b.get("inlines", []) if i.get("type") == "image"]
        assert missing_images and missing_images[0]["status"] == "unavailable", missing_images
        print("OK missing cid: text kept, image unavailable, warning emitted", flush=True)

        # 4. SVG/script-bearing image is never turned into an asset.
        root = MIMEMultipart("related", boundary="----=_MhtmlSvg")
        root["MIME-Version"] = "1.0"
        root.attach(MIMEText('<!doctype html><html><head><meta charset="utf-8"><title>SVG</title></head>'
                             '<body><p>安全降级标记</p><img src="cid:vector@example.invalid" alt="矢量图"></body></html>', "html", "utf-8"))
        svg = MIMEImage(b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', _subtype="svg+xml")
        svg.add_header("Content-ID", "<vector@example.invalid>")
        root.attach(svg)
        unsafe = parse(base, "vector.mhtml", root.as_bytes())
        assert any(w["code"] == "image_not_converted" for w in unsafe["warnings"]), unsafe["warnings"]
        svg_images = [i for b in unsafe["blocks"] for i in b.get("inlines", []) if i.get("type") == "image"]
        assert svg_images and svg_images[0]["status"] == "unavailable", svg_images
        assert not unsafe["assets"], unsafe["assets"]
        print("OK unsupported SVG embedded image rejected with warning and no asset", flush=True)

        # 5. Archive without an HTML root is a clear failure, not an empty fake success.
        no_html = MIMEMultipart("related", boundary="----=_MhtmlImageOnly")
        no_html["MIME-Version"] = "1.0"
        no_html.attach(MIMEImage(PNG_1X1, _subtype="png"))
        try:
            parse(base, "image-only.mhtml", no_html.as_bytes())
        except ParseError as exc:
            assert exc.code == "mhtml_no_html", exc.code
        else:
            raise AssertionError("image-only MHTML should fail clearly")
        print("OK image-only MHTML fails clearly with mhtml_no_html", flush=True)
    print("MHTML_CHECK_PASS", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
