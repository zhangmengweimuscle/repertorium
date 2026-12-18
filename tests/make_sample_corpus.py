"""Build a persistent, business-flavoured sample corpus for Tabularium reading tests.

These files are *input documents*, not a copy of the application's pytest fixtures:
DOCX/XLSX start from the synthetic fixtures and get their visible labels replaced,
HTML/CSV/MD/TXT are written with realistic Chinese content, and the four small
legacy samples are copied from Repertorium's built-in fixtures.
"""
from __future__ import annotations

import io
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "sample-corpus"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from repertorium.fixtures import PNG_1X1, make_docx_fixture, make_xlsx_fixture, make_html_fixture


def transform_ooxml(data: bytes, files: dict[str, list[tuple[str, str]]], out_path: Path) -> None:
    src = zipfile.ZipFile(io.BytesIO(data))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            content = src.read(name)
            replacements = files.get(name)
            if replacements and name.endswith(".xml"):
                text = content.decode("utf-8")
                for old, new in replacements:
                    text = text.replace(old, new)
                content = text.encode("utf-8")
            dst.writestr(name, content)
    src.close()


def main() -> None:
    business = OUT / "业务样例"
    legacy_dir = OUT / "旧格式样例"
    business.mkdir(parents=True, exist_ok=True)
    legacy_dir.mkdir(parents=True, exist_ok=True)

    # 1) DOCX with native parent/nested tables, bookmarks, internal/local links, image, footnote, TOC field.
    doc_repl = [
        ("DOC 结构样例", "结算业务规则（样例）"),
        ("第一章 原生表格", "第一章 结算字段口径"),
        ("1.1 字段说明", "1.1 结算字段说明"),
        ("第二章 结论", "第二章 对账结论"),
        ("本样例包含 ", "本规则包含 "),
        ("原生表格", "结算原生表格"),
        ("附录（另一份本地文档）", "附录：字段与口径"),
        ("合并表头", "结算字段"),
        ("附属说明", "补充说明"),
        ("第二表头", "口径说明"),
        ("字段名称", "字段中文名"),
        ("金额", "结算金额"),
        ("见嵌套表", "见嵌套明细"),
        ("表后说明", "明细之后的口径注记"),
        ("嵌套表", "嵌套明细"),
        ("脚注引用", "脚注引用"),
        ("本文结论", "本章结论"),
        ("结论正文。", "以上字段口径适用于本期结算对账。"),
        ("过期目录项", "过期目录项（应仅作为提示）"),
    ]
    doc_files = {
        "word/document.xml": doc_repl,
        "docProps/core.xml": [("DOC 结构样例", "结算业务规则（样例）")],
        "word/footnotes.xml": [("这是脚注正文。", "口径解释：结算金额以经审批的对账口径为准。")],
    }
    transform_ooxml(make_docx_fixture(), doc_files, business / "业务规则样例.docx")

    # 2) XLSX with dates, percentages, formulas (cached and uncached), hidden sheet and a merged cell.
    sheet_repl = [
        ("数据表", "结算汇总"),
        (">名称<", ">项目<"),
        ("首行", "直营收入"),
        ("次行", "渠道收入"),
        ("另存", "其他收入"),
        ("普通说明", "常规备注"),
        ("结束", "归档"),
        ("隐藏值", "内部复核标记"),
        ("隐藏汇总", "内部复核"),
    ]
    xlsx_files = {
        "xl/workbook.xml": [("数据表", "结算汇总"), ("隐藏汇总", "内部复核")],
        "xl/worksheets/sheet1.xml": sheet_repl,
        "xl/worksheets/sheet2.xml": sheet_repl,
    }
    transform_ooxml(make_xlsx_fixture(), xlsx_files, business / "数据汇总样例.xlsx")

    # 3) HTML page: script/remote image/unsafe link stay in the source to exercise partial & sanitisation.
    html_text = """<!doctype html>
<html><head><meta charset="utf-8"><title>政策网页样例</title>
<style>body { color: #333; } .hide-me { color: gray; }</style>
<script>window.__evil = "SECRET_SCRIPT_MARKER";</script></head>
<body>
<h1>政策摘要</h1>
<p>本网页摘录 <strong>结算政策</strong>、<em>审批口径</em>，并链接到 <a href="appendix.html#sec-appendix">附录：字段与口径</a>。</p>
<p><a href="https://example.invalid/policy">外部制度链接（不抓取）</a> · <a href="javascript:alert(1)">危险链接（应禁用）</a></p>
<img src="https://example.invalid/pixel.png" alt="远程示意图（不加载）">
<h2 id="sec-table">结算额度表</h2>
<table><caption>结算额度样例</caption><thead><tr><th rowspan="2">项目</th><th colspan="2">结算金额</th></tr><tr><th>一季度</th><th>二季度</th></tr></thead>
<tbody><tr><td>直营收入</td><td>100</td><td>200</td></tr><tr><td>渠道收入</td><td>60</td><td>90</td></tr></tbody></table>
<h2>办理清单</h2>
<ul><li>先核对结算金额与对账口径。</li><li>再提交审批材料。<ul><li>材料中写明结算周期。</li></ul></li></ul>
</body></html>"""
    (business / "政策网页样例.html").write_text(html_text, encoding="utf-8", newline="\n")

    # 4) Local target document referenced by DOCX/HTML/MD relative links.
    appendix = """<!doctype html><html><head><meta charset="utf-8"><title>附录：字段与口径</title></head>
<body><h1 id="sec-appendix">附录：字段与口径</h1>
<p>这里是结算字段、单位与取值口径的补充说明，由主文档中的本地文档链接指向。</p>
<h2 id="sec-units">单位与精度</h2><p>结算金额保留两位小数；数量按整数核对；日期按业务发生日登记。</p>
<h2 id="sec-check">对账检查</h2><p>对账时先核对结算金额合计，再核对差异说明。</p></body></html>"""
    (business / "appendix.html").write_text(appendix, encoding="utf-8", newline="\n")

    # 5) CSV: quoted comma, quoted newline, leading zeros, UTF-8.
    csv_text = (
        "客户编号,客户名称,区域,信用额度,备注\n"
        'C0001,"甲、乙联合结算中心",华东,1250000.50,"首行说明"\n'
        'C0002,"丙公司, 结算部",华北,008800,"首行说明\n第二行：按季度对账"\n'
        'C0003,丁渠道,华南,560000,"普通结算客户"\n'
        'C0004,戊直营,西南,90000,\n'
    )
    (business / "客户结算清单.csv").write_text(csv_text, encoding="utf-8", newline="\n")

    # 6) Markdown source with multiple headings and repeated "结算" for grouped-search indentation tests.
    md = """# 阅读样例说明

本文件用于检查 Tabularium 的资料阅读模式：目录应常驻可点，搜索“结算”应把本文件作为一个结果组，本文件内的命中应按章节缩进汇总，而不是一条条平铺。

## 检索与目录

先在资料索引打开本文件，确认目录包含“检索与目录 / 结算口径 / 关联资料”等标题。

### 结算口径

结算金额按审批后的对账口径登记。结算金额出现多次时，应按文件归集并在本文件下缩进展示。

结算周期为自然月；结算完成后仍需保留差异说明。对账时核对结算合计和审批记录。

## 关联资料

参见 [附录：字段与口径](appendix.html#sec-appendix)，以及另两份样例：业务规则样例、政策网页样例。

| 字段 | 说明 | 是否必填 |
|---|---|---|
| 客户编号 | 对账主体编号 | 是 |
| 结算金额 | 两位小数，单位元 | 是 |
| 备注 | 可包含换行与竖线\\|符号 | 否 |
"""
    (business / "阅读样例说明.md").write_text(md, encoding="utf-8", newline="\n")

    # 7) GBK plain text; multiple paragraphs and repeated keywords.
    txt = (
        "结算备注（GBK 样例）\r\n\r\n"
        "本备注用于核对结算金额和结算周期。\r\n"
        "如对账发现差异，请写明差异原因与责任部门。\r\n\r\n"
        "结算复核要求：金额、日期、审批人三项齐全。\r\n"
    )
    (business / "结算备注.txt").write_bytes(txt.encode("gbk"))

    # 8) MHTML saved web page: quoted-printable HTML + two embedded PNG resources
    #    (one addressed by cid:, one by its Content-Location URL).
    from email import charset as email_charset
    from email.mime.image import MIMEImage
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    mhtml_text = """<!doctype html>
<html><head><meta charset="utf-8"><title>报销网页归档样例</title></head>
<body>
<h1>费用报销网页归档</h1>
<p>这是从内网报销系统保存的 <strong>MHTML 单文件网页</strong>，用于验证归档网页也能被解析、检索和阅读。</p>
<p>归档特征词：<em>银杏归档标记</em>。正文、表格和内嵌图片都保存在同一个文件里，不需要联网。</p>
<h2 id="sec-expense">报销类别与限额</h2>
<table><caption>费用报销口径</caption><thead><tr><th rowspan="2">报销类别</th><th colspan="2">限额（元）</th></tr><tr><th>普通员工</th><th>部门负责人</th></tr></thead>
<tbody><tr><td>交通费</td><td>800</td><td>1500</td></tr><tr><td>住宿费</td><td>500</td><td>800</td></tr></tbody></table>
<p>下方为归档时随网页一起保存的示意图：</p>
<img src="cid:reimbursement-chart@example.invalid" alt="报销流程图（内嵌）">
<img src="https://intranet.example.invalid/expense/assets/approval.png" alt="审批节点图（内嵌）">
<p>审批说明请以报销制度原文为准。</p>
</body></html>"""
    root = MIMEMultipart("related", boundary="----=_RepertoriumSampleMHTML")
    root["MIME-Version"] = "1.0"
    root["Content-Location"] = "https://intranet.example.invalid/expense/report.html"
    cs = email_charset.Charset("utf-8")
    cs.body_encoding = email_charset.QP
    html_part = MIMEText(mhtml_text, "html", cs)
    html_part["Content-Location"] = "https://intranet.example.invalid/expense/report.html"
    html_part["Content-ID"] = "<reimbursement-report@example.invalid>"
    root.attach(html_part)
    for cid, location in (
        ("<reimbursement-chart@example.invalid>", "https://intranet.example.invalid/expense/assets/chart.png"),
        ("<reimbursement-approval@example.invalid>", "https://intranet.example.invalid/expense/assets/approval.png"),
    ):
        image = MIMEImage(PNG_1X1, _subtype="png")
        image.add_header("Content-ID", cid)
        image.add_header("Content-Location", location)
        root.attach(image)
    (business / "报销网页归档样例.mhtml").write_bytes(root.as_bytes())

    # 9) The four small legacy fixtures bundled with Repertorium (offline-convertible).
    demo = ROOT / "repertorium" / "fixtures" / "legacy"
    for src_name, dst_name in [
        ("legacy_test.doc", "历史文档样例.doc"),
        ("wps_test.wps", "WPS文档样例.wps"),
        ("legacy_test.xls", "历史表格样例.xls"),
        ("et_test.et", "WPS表格样例.et"),
    ]:
        shutil.copyfile(demo / src_name, legacy_dir / dst_name)

    print("sample corpus written to", OUT)
    for p in sorted(OUT.rglob("*")):
        if p.is_file():
            print(p.relative_to(OUT).as_posix(), p.stat().st_size)


if __name__ == "__main__":
    main()
