from __future__ import annotations

import base64
import io
import zipfile
from xml.sax.saxutils import escape

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="
)
PNG_RED_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGM4YWPzHwAFUAJA1CVDXgAAAABJRU5ErkJggg=="
)
PNG_BLUE_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGOw6TnxHwAFKAKQczK95wAAAABJRU5ErkJggg=="
)


def _zip(files: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


def make_docx_fixture() -> bytes:
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    r = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    wp = 'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"'
    a = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
    pic = 'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"'
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="png" ContentType="image/png"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        '<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>'
        '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        '</Relationships>'
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '<Relationship Id="rIdImg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/>'
        '<Relationship Id="rIdLink2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="appendix.html#sec-appendix" TargetMode="External"/>'
        '<Relationship Id="rIdFoot" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>'
        '</Relationships>'
    )
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:styles ' + w + '>'
        '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="TOC1"><w:name w:val="toc 1"/></w:style>'
        '</w:styles>'
    )
    core = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>DOC 结构样例</dc:title></cp:coreProperties>'
    )

    def run(text: str, props: str = "") -> str:
        return '<w:r>' + ('<w:rPr>' + props + '</w:rPr>' if props else '') + '<w:t xml:space="preserve">' + escape(text) + '</w:t></w:r>'

    def tc(text_xml: str, tcpr: str = "") -> str:
        return '<w:tc>' + ('<w:tcPr>' + tcpr + '</w:tcPr>' if tcpr else '') + text_xml + '</w:tc>'

    def para(text: str, style: str = "", before: str = "", after: str = "") -> str:
        ppr = ('<w:pPr>' + ('<w:pStyle w:val="%s"/>' % style if style else '') + '</w:pPr>') if style else ''
        return '<w:p>' + ppr + before + run(text) + after + '</w:p>'

    toc = (
        '<w:sdt><w:sdtPr><w:docPartObj><w:docPartGallery w:val="Table of Contents"/></w:docPartObj></w:sdtPr><w:sdtContent>'
        '<w:p><w:pPr><w:pStyle w:val="TOC1"/></w:pPr><w:hyperlink w:anchor="_Toc1">' + run("第一章 原生表格") + '<w:r><w:tab/></w:r>' + run("1") + '</w:hyperlink></w:p>'
        '<w:p><w:pPr><w:pStyle w:val="TOC1"/></w:pPr><w:hyperlink w:anchor="_Toc_missing">' + run("过期目录项") + '</w:hyperlink></w:p>'
        '</w:sdtContent></w:sdt>'
    )
    h1a = '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:bookmarkStart w:id="1" w:name="_Toc1"/>' + run("第一章 原生表格") + '<w:bookmarkEnd w:id="1"/></w:p>'
    intro = (
        '<w:p>' + run("本样例包含 ") + run("原生表格", "<w:b/>") + run("，并链到 ")
        + '<w:hyperlink r:id="rIdLink2">' + run("附录（另一份本地文档）") + '</w:hyperlink>'
        + run(" 和 ") + '<w:hyperlink w:anchor="_RefConclusion">' + run("本文结论") + '</w:hyperlink>' + run("。") + '</w:p>'
    )
    h2a = '<w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr>' + run("1.1 字段说明") + '</w:p>'

    nested = (
        '<w:tbl><w:tblGrid><w:gridCol/><w:gridCol/></w:tblGrid>'
        '<w:tr>' + tc('<w:p>' + run("代码") + '</w:p>') + tc('<w:p>' + run("含义") + '</w:p>') + '</w:tr>'
        '<w:tr>' + tc('<w:p>' + run("A1") + '</w:p>') + tc('<w:p>' + run("主表") + '</w:p>') + '</w:tr>'
        '</w:tbl>'
    )
    table = (
        '<w:tbl><w:tblGrid><w:gridCol/><w:gridCol/><w:gridCol/></w:tblGrid>'
        '<w:tr><w:trPr><w:tblHeader/></w:trPr>'
        + tc('<w:p>' + run("合并表头") + '</w:p>', '<w:gridSpan w:val="2"/><w:vMerge w:val="restart"/>')
        + tc('<w:p>' + run("附属说明") + '</w:p>') + '</w:tr>'
        '<w:tr><w:trPr><w:tblHeader/></w:trPr>'
        + tc('<w:p/>', '<w:gridSpan w:val="2"/><w:vMerge w:val="continue"/>')
        + tc('<w:p>' + run("第二表头") + '</w:p>') + '</w:tr>'
        '<w:tr>' + tc('<w:p>' + run("name") + '</w:p>') + tc('<w:p>' + run("字段名称") + '</w:p>')
        + tc('<w:p>' + run("竖线|换行\n第二行") + '</w:p>') + '</w:tr>'
        '<w:tr>' + tc('<w:p>' + run("amount") + '</w:p>') + tc('<w:p>' + run("金额") + '</w:p>')
        + tc('<w:p>' + run("见嵌套表") + '</w:p>' + nested + '<w:p>' + run("表后说明") + '</w:p>') + '</w:tr>'
        '</w:tbl>'
    )
    image = (
        '<w:p><w:r><w:drawing><wp:inline><wp:docPr id="1" name="red" descr="红色方块"/>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:pic><pic:blipFill><a:blip r:embed="rIdImg1"/></pic:blipFill></pic:pic>'
        '</a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>'
    )
    foot_para = '<w:p>' + run("脚注引用") + '<w:r><w:footnoteReference w:id="2"/></w:r>' + run("。") + '</w:p>'
    conclusion = (
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:bookmarkStart w:id="2" w:name="_RefConclusion"/>'
        + run("第二章 结论") + '<w:bookmarkEnd w:id="2"/></w:p>'
    )
    final_para = para("结论正文。")
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document ' + ' '.join([w, r, wp, a, pic]) + '><w:body>'
        + toc + h1a + intro + h2a + table + image + foot_para + conclusion + final_para
        + '<w:sectPr/></w:body></w:document>'
    )
    footnotes = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:footnotes ' + w + '><w:footnote w:id="2"><w:p>' + run("这是脚注正文。") + '</w:p></w:footnote></w:footnotes>'
    )
    return _zip({
        "[Content_Types].xml": content_types,
        "_rels/.rels": root_rels,
        "word/document.xml": document,
        "word/styles.xml": styles,
        "word/_rels/document.xml.rels": doc_rels,
        "word/footnotes.xml": footnotes,
        "word/media/image1.png": PNG_1X1,
        "docProps/core.xml": core,
    })


def make_xlsx_fixture() -> bytes:
    main_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="' + main_ns + '" xmlns:r="' + rel_ns + '"><sheets>'
        '<sheet name="数据表" sheetId="1" r:id="rId1"/>'
        '<sheet name="隐藏汇总" sheetId="2" state="hidden" r:id="rId2"/>'
        '</sheets></workbook>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>'
    )
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="' + main_ns + '"><numFmts count="1"><numFmt numFmtId="164" formatCode="0.0%"/></numFmts>'
        '<fonts count="1"><font/></fonts><fills count="1"><fill/></fills><borders count="1"><border/></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0"/></cellStyleXfs>'
        '<cellXfs count="3"><xf numFmtId="0"/><xf numFmtId="14" applyNumberFormat="1"/><xf numFmtId="164" applyNumberFormat="1"/></cellXfs>'
        '</styleSheet>'
    )

    def inline(ref: str, text: str, style: str = "") -> str:
        s_attr = (' s="%s"' % style) if style else ""
        return '<c r="%s"%s t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (ref, s_attr, escape(text))

    sheet1 = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="' + main_ns + '"><sheetData>'
        '<row r="1">' + inline("A1", "日期") + inline("B1", "名称") + inline("C1", "金额") + inline("D1", "公式") + inline("E1", "备注") + '</row>'
        '<row r="2"><c r="A2" s="1"><v>45292</v></c>' + inline("B2", "首行")
        + '<c r="C2"><v>1234.50</v></c><c r="D2"><f>B2&amp;"金额"</f><v>2469.00</v></c>'
        + inline("E2", "竖线|换行\n第二行") + '</row>'
        '<row r="3">' + inline("A3", "00123") + inline("B3", "次行")
        + '<c r="C3" s="2"><v>0.125</v></c><c r="D3"><f>SUM(C2:C3)</f></c>' + inline("E3", "无缓存") + '</row>'
        '<row r="4">' + inline("A4", "另存") + inline("B4", "行") + '<c r="C4"><v>0.5</v></c>'
        + inline("D4", "文本结果") + inline("E4", "结束") + '</row>'
        '<row r="6">' + inline("A6", "合并说明") + '</row>'
        '</sheetData><mergeCells count="1"><mergeCell ref="A6:B6"/></mergeCells></worksheet>'
    )
    sheet2 = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="' + main_ns + '"><sheetData><row r="1">'
        + inline("A1", "隐藏值") + '<c r="B1"><v>42</v></c></row></sheetData></worksheet>'
    )
    return _zip({
        "[Content_Types].xml": content_types, "_rels/.rels": root_rels,
        "xl/workbook.xml": workbook, "xl/_rels/workbook.xml.rels": wb_rels,
        "xl/styles.xml": styles, "xl/worksheets/sheet1.xml": sheet1,
        "xl/worksheets/sheet2.xml": sheet2,
    })


def make_html_fixture() -> bytes:
    html_text = """<!doctype html>
<html><head><meta charset="utf-8"><title>HTML 样例</title>
<style>body { color: red; }</style><script>window.__evil = "SECRET_SCRIPT_MARKER";</script></head>
<body>
<h1>网页章节</h1>
<p>网页包含 <strong>加粗</strong>、<em>强调</em> 和 <a href="appendix.html#sec-appendix">关联文档</a>。</p>
<p><a href="https://example.invalid/doc">外链</a> · <a href="javascript:alert(1)">危险链接</a></p>
<img src="https://example.invalid/pixel.png" alt="远程示意图">
<h2 id="sec-table">表格</h2>
<table><caption>合并报表样例</caption><thead><tr><th rowspan="2">项目</th><th colspan="2">金额</th></tr><tr><th>一季度</th><th>二季度</th></tr></thead>
<tbody><tr><td>收入</td><td>100</td><td>200</td></tr><tr><td>成本</td><td>60</td><td>90</td></tr></tbody></table>
<ul><li>第一条</li><li>第二条<ul><li>子项</li></ul></li></ul>
</body></html>"""
    return html_text.encode("utf-8")


def make_mhtml_fixture() -> bytes:
    """A self-contained saved web page with QP HTML plus base64 cid/URL images."""
    from email import charset as email_charset
    from email.mime.image import MIMEImage
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    html_text = """<!doctype html>
<html><head><meta charset="utf-8"><title>MHTML 网页归档样例</title></head>
<body>
<h1>归档的网页章节</h1>
<p>这是一份 <strong>MHTML 单文件网页</strong>，正文归档标记：<em>云杉归档标记</em>。</p>
<p>跳转到 <a href="#sec-note">归档表格</a>，或查看 <a href="https://example.invalid/reference">参考页面</a>。</p>
<img src="cid:chart@example.invalid" alt="内嵌图表">
<img src="https://example.invalid/archive/assets/photo.png" alt="地址匹配图片">
<h2 id="sec-note">归档表格</h2>
<table><caption>归档报表</caption><thead><tr><th rowspan="2">科目</th><th colspan="2">金额</th></tr><tr><th>一季度</th><th>二季度</th></tr></thead>
<tbody><tr><td>服务</td><td>100</td><td>200</td></tr><tr><td>维护</td><td>30</td><td>40</td></tr></tbody></table>
<p>页面与图片均存放在同一个 MHTML 文件里。</p>
</body></html>"""
    root = MIMEMultipart("related", boundary="----=_RepertoriumMHTMLFixture")
    root["MIME-Version"] = "1.0"
    root["Content-Location"] = "https://example.invalid/archive/report.html"
    cs = email_charset.Charset("utf-8")
    cs.body_encoding = email_charset.QP
    html_part = MIMEText(html_text, "html", cs)
    html_part["Content-Location"] = "https://example.invalid/archive/report.html"
    html_part["Content-ID"] = "<main@example.invalid>"
    root.attach(html_part)
    for cid, location in (
        ("<chart@example.invalid>", "https://example.invalid/archive/assets/chart.png"),
        ("<photo@example.invalid>", "https://example.invalid/archive/assets/photo.png"),
    ):
        image = MIMEImage(PNG_1X1, _subtype="png")
        image.add_header("Content-ID", cid)
        image.add_header("Content-Location", location)
        root.attach(image)
    return root.as_bytes()


def make_mhtml_decorative_fixture() -> bytes:
    """Template A/B decorative images plus a visible content image and its hidden copy."""
    from email import charset as email_charset
    from email.mime.image import MIMEImage
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    avatar_uri = "data:image/png;base64," + base64.b64encode(PNG_BLUE_1X1).decode("ascii")
    html_text = """<!doctype html>
<html><head><meta charset="utf-8"><title>模板装饰图回归</title></head><body>
<div class="globalHeader ant-layout-header"><div class="indexHeader"><div class="ant-row headerRow">
  <div class="ant-col-1"><a href="/"><img class="title" src="cid:brand-logo@example.invalid" alt="站点标题Logo"></a></div>
  <div class="ant-col-12 right"><div class="rightIcon"><span class="ant-avatar ant-avatar-square"><img class="ant-dropdown-trigger" src="cid:header-avatar@example.invalid" alt="用户头像"></span></div></div>
</div></div></div>
<div class="ant-layout-content"><div class="knowledgeContentSubject">
  <h1>年度分析归档</h1>
  <p>正文段落，正文检索标记：翠柏正文标记。</p>
  <img src="cid:content-chart@example.invalid" alt="年度营收趋势图">
  <div class="comment-thread parent"><div class="comment">
    <p class="author">评论作者区域</p>
    <img src="%s" alt="">
    <div class="comment-info"><p class="author"><div><div><span><img src="%s" alt=""></span></div></div></p></div>
    <div id="answer_all_question_header" class="ant-row answerQuestion"><div class="ant-col-8"><img src="data:image/png;base64,%s" alt=""></div></div>
    <img src="https://example.invalid/static/media/official.33fc8484.png" alt="">
  </div></div>
  <div style="display:none"><img src="cid:content-chart@example.invalid" alt="隐藏副本图表"></div>
</div></div>
</body></html>""" % (avatar_uri, avatar_uri, base64.b64encode(PNG_1X1).decode("ascii"))
    root = MIMEMultipart("related", boundary="----=_RepertoriumMHTMLDecorative")
    root["MIME-Version"] = "1.0"
    root["Content-Location"] = "https://intranet.example.invalid/templates/report.html"
    cs = email_charset.Charset("utf-8")
    cs.body_encoding = email_charset.QP
    html_part = MIMEText(html_text, "html", cs)
    html_part["Content-Location"] = "https://intranet.example.invalid/templates/report.html"
    root.attach(html_part)
    for cid, data, location in (
        ("<brand-logo@example.invalid>", PNG_RED_1X1, "https://intranet.example.invalid/assets/logo.png"),
        ("<header-avatar@example.invalid>", PNG_RED_1X1, "https://intranet.example.invalid/assets/avatar.png"),
        ("<content-chart@example.invalid>", PNG_1X1, "https://intranet.example.invalid/assets/content-chart.png"),
    ):
        image = MIMEImage(data, _subtype="png")
        image.add_header("Content-ID", cid)
        image.add_header("Content-Location", location)
        root.attach(image)
    official = MIMEImage(PNG_BLUE_1X1, _subtype="png")
    official.add_header("Content-Location", "https://example.invalid/static/media/official.33fc8484.png")
    root.attach(official)
    return root.as_bytes()


def make_appendix_html() -> bytes:
    return """<!doctype html><html><head><meta charset="utf-8"><title>附录</title></head>
<body><h1 id="sec-appendix">附录</h1><p>这是被本地文档链接指向的附录内容。</p></body></html>""".encode("utf-8")


def make_appendix_v2_html() -> bytes:
    return """<!doctype html><html><head><meta charset="utf-8"><title>附录</title></head>
<body><h1 id="sec-appendix">附录（修订）</h1><p>这是附录的第二版内容。</p></body></html>""".encode("utf-8")


def make_csv_fixture() -> bytes:
    return '名称,编号,备注\n"甲,乙",00123,"第一行\n第二行"\n丙,00456,普通说明\n'.encode("utf-8")


def make_md_fixture() -> bytes:
    return """# 源 Markdown 样例

这是一段 **重要** 的说明，参见 [附录](appendix.html#sec-appendix)。

## 清单

- 第一项
- 第二项

| 字段 | 说明 |
|---|---|
| code | 代码 |
| amount | 金额 |
""".encode("utf-8")
