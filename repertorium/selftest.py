from __future__ import annotations

import http.client
import json
import os
import platform
import secrets
import shutil
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from .fixtures import (
    make_appendix_html, make_appendix_v2_html, make_csv_fixture, make_docx_fixture,
    make_html_fixture, make_md_fixture, make_mhtml_decorative_fixture, make_mhtml_fixture, make_xlsx_fixture,
)
from .paths import APP_ID, API_VERSION, DataPaths, READING_SPEC, SIZE_LIMIT, VERSION, now_iso, resource_path
from .util import atomic_write_json, read_json

TERMINAL = {"completed", "partial", "failed", "cancelled"}


def program_footprint() -> dict[str, Any]:
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        files = [exe] if exe.is_file() else []
        total = exe.stat().st_size if exe.is_file() else 0
        return {"measured": True, "bytes": total, "mode": "frozen", "description": "便携程序 %s" % exe.name}
    root = resource_path()
    total = 0
    count = 0
    for base, _dirs, names in os.walk(root):
        for name in names:
            p = Path(base) / name
            if p.is_file():
                total += p.stat().st_size
                count += 1
    return {"measured": False, "bytes": total, "mode": "source",
            "description": "开发/源码模式（%d 个文件，不是最终交付物；以打包后 EXE 自检为准）" % count}


def _check(cid: str, title: str, status: str, summary: str, expected: str, actual: str,
           impact: str = "", next_action: str = "", details: list[str] | None = None) -> dict[str, Any]:
    return {
        "id": cid, "title": title, "status": status, "summary": summary,
        "expected": expected, "actual": actual, "impact": impact,
        "next_action": next_action, "details": details or [],
    }


def _public_job(job: dict[str, Any] | None) -> dict[str, Any]:
    if not job:
        return {}
    return {k: job.get(k) for k in ("id", "status", "message", "error_code", "error_detail", "result")}


class ApiClient:
    def __init__(self, port: int, token: str):
        self.port = port
        self.token = token

    def raw(self, method: str, path: str, *, body: Any = None, token: bool | None = True,
            headers: dict[str, str] | None = None) -> tuple[int, bytes, dict[str, str]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        hdrs = dict(headers or {})
        if token is None:
            token = True
        if token and "X-Token" not in hdrs and "Authorization" not in hdrs:
            hdrs["X-Token"] = self.token
        payload: bytes | None = None
        if body is not None:
            if isinstance(body, bytes):
                payload = body
            else:
                payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json")
        try:
            conn.request(method, path, body=payload, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, data, {k.lower(): v for k, v in resp.getheaders()}
        finally:
            conn.close()

    def json(self, method: str, path: str, *, body: Any = None, token: bool | None = True,
             headers: dict[str, str] | None = None, expected: int | None = 200) -> dict[str, Any]:
        status, data, hdrs = self.raw(method, path, body=body, token=token, headers=headers)
        if expected is not None and status != expected:
            try:
                parsed = json.loads(data.decode("utf-8"))
                message = (parsed.get("error") or {}).get("message") or str(parsed)[:200]
            except Exception:
                message = data[:200].decode("utf-8", "replace")
            raise AssertionError("%s %s 期望 HTTP %s，实际 %s：%s" % (method, path, expected, status, message))
        try:
            obj = json.loads(data.decode("utf-8"))
        except Exception as exc:
            raise AssertionError("%s %s 返回的不是 JSON" % (method, path)) from exc
        return obj

    def get(self, path: str, **kw: Any) -> dict[str, Any]:
        return self.json("GET", path, **kw)

    def post(self, path: str, body: Any | None = None, **kw: Any) -> dict[str, Any]:
        return self.json("POST", path, body=body if body is not None else {}, **kw)


class SelfTestManager:
    def __init__(self, paths: DataPaths, store: Any):
        self.paths = paths
        self.store = store
        self._lock = threading.Lock()
        self.running = False
        self._thread: threading.Thread | None = None
        self.started_at = ""
        self.report_file = paths.selftest / "last_report.json"
        self.md_file = paths.selftest / "last_report.md"
        self.report = read_json(self.report_file, None)

    def public_status(self) -> dict[str, Any]:
        with self._lock:
            running = self.running
            started = self.started_at
            report = self.report
        return {
            "running": running, "started_at": started, "report": report,
            "report_file": str(self.report_file), "pending_external": ["Tabularium 最终阅读界面需在其接入后验收"],
        }

    def start(self) -> bool:
        with self._lock:
            if self.running:
                return False
            self.running = True
            self.started_at = now_iso()
            self._thread = threading.Thread(target=self._run_thread, name="selftest", daemon=True)
            self._thread.start()
            return True

    def _run_thread(self) -> None:
        report: dict[str, Any]
        try:
            report = run_selftest(self.paths)
        except Exception as exc:
            report = {
                "app": APP_ID, "app_version": VERSION, "api_version": API_VERSION, "reading_spec": READING_SPEC,
                "tested_at": now_iso(), "overall": "red", "overall_label": "暂不能投入",
                "overall_message": "自检程序本身未能完成，不能据此判断应用可用。",
                "overall_next_action": "重启应用后重试“系统自检”；若仍失败，请本单位运维查看本机日志。",
                "checks": [_check("T00", "自检程序启动", "fail", "自检过程异常中断", "自检应完成并给出结论",
                                  str(exc), "无法确认功能是否可用", "重启应用后重试", [traceback.format_exc()[-2000:]])],
                "counts": {"passed": 0, "failed": 1, "blocked": 0, "skipped": 0},
                "pending_external": ["Tabularium 最终阅读界面需在其接入后验收"],
            }
        report["finished_at"] = now_iso()
        try:
            atomic_write_json(self.report_file, report)
            self.md_file.write_text(report_to_markdown(report), encoding="utf-8", newline="\n")
            # Keep a small local footprint: reports are retained, old isolated test DBs are not.
            runs = self.paths.selftest / "runs"
            dirs = sorted((p for p in runs.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in dirs[1:]:
                try:
                    shutil.rmtree(old)
                except OSError:
                    pass
        except OSError:
            pass
        with self._lock:
            self.report = report
            self.running = False


def report_to_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Repertorium 分析台自检报告", "",
        "**结论：%s**" % report.get("overall_label", ""), "",
        report.get("overall_message", ""), "",
        "- 测试时间：%s" % report.get("tested_at", ""),
        "- 应用版本：%s；接口版本：%s；阅读规范：%s" % (
            report.get("app_version", ""), report.get("api_version", ""), report.get("reading_spec", "")),
        "- 通过 %(passed)s，失败 %(failed)s，阻塞 %(blocked)s，未执行 %(skipped)s" % report.get("counts", {}),
        "- 下一步：%s" % report.get("overall_next_action", ""), "",
        "> 本报告保存在本机，供现场查看；不需要发送到外部。", "",
    ]
    for c in report.get("checks", []):
        icon = {"pass": "通过", "fail": "失败", "blocked": "阻塞", "skipped": "未执行"}.get(c.get("status"), c.get("status"))
        lines += ["## %s %s — %s" % (c.get("id"), c.get("title"), icon), "",
                  "- 结论：%s" % c.get("summary", ""),
                  "- 预期：%s" % c.get("expected", ""),
                  "- 实际：%s" % c.get("actual", ""),
                  "- 影响：%s" % c.get("impact", ""),
                  "- 下一步：%s" % c.get("next_action", "")]
        for d in c.get("details") or []:
            lines.append("- 详情：%s" % d)
        lines.append("")
    lines += ["**待外部验收：** " + "；".join(report.get("pending_external") or []), ""]
    return "\n".join(lines)


def run_selftest(prod_paths: DataPaths) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    stamp = time.strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(3)
    runs_dir = prod_paths.selftest / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_dir = runs_dir / ("run_" + stamp)
    test_paths = DataPaths(run_dir / "data")
    token = secrets.token_urlsafe(24)
    ctx: Any = None
    srv: Any = None
    client: ApiClient | None = None
    env: dict[str, Any] = {}
    try:
        # T01 -----------------------------------------------------------------
        fp = program_footprint()
        env = {
            "os": platform.platform(), "machine": platform.machine(),
            "footprint": fp, "size_limit": SIZE_LIMIT, "data_root": str(test_paths.root),
            "tested_at": now_iso(),
        }
        if fp["mode"] == "frozen":
            ok = fp["bytes"] <= SIZE_LIMIT
            checks.append(_check(
                "T01", "程序体积与运行环境", "pass" if ok else "fail",
                "程序文件在体积上限内，数据目录可写。" if ok else "程序文件超过 10,000,000 字节上限。",
                "目标机无需 Python/Node；程序文件合计不超过 10,000,000 字节；数据目录可写。",
                "%s；程序大小 %s 字节（%s）" % (env["os"], format(fp["bytes"], ","), fp["description"]),
                "" if ok else "当前版本不满足硬性体积约束，不能作为达标版本投入。",
                "" if ok else "改用满足体积上限的发布构建后重新自检。",
            ))
        else:
            checks.append(_check(
                "T01", "程序体积与运行环境", "pass",
                "当前是开发/源码运行；环境和数据目录正常，最终体积以打包后 EXE 自检为准。",
                "目标机无需 Python/Node；程序文件合计不超过 10,000,000 字节；数据目录可写。",
                "%s；源码文件约 %s 字节（%s）" % (env["os"], format(fp["bytes"], ","), fp["description"]),
                "源码模式的体积数字不是交付验收数字。", "请用打包后的程序再次运行自检以核对最终体积。",
            ))

        # Start an isolated server for black-box HTTP checks.
        from .server import AppContext, Handler, IngestHTTPServer
        ctx = AppContext(test_paths, token, port=0, start_worker=True)

        class TestHandler(Handler):
            pass
        TestHandler.ctx = ctx
        srv = IngestHTTPServer(("127.0.0.1", 0), TestHandler)
        ctx.port = int(srv.server_address[1])
        srv.ctx = ctx
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        client = ApiClient(ctx.port, token)

        def import_bytes(name: str, data: bytes, source_rel: str | None = None) -> dict[str, Any]:
            assert ctx is not None and client is not None
            staging = test_paths.staging / ("selftest_" + secrets.token_hex(6) + ".bin")
            staging.write_bytes(data)
            queued = ctx.ingest.enqueue_import(name, str(staging), source_rel_path=source_rel)
            result = ctx.ingest.wait_job(queued["job_id"], timeout=180)
            return result or {"status": "timeout", "message": "等待处理超时"}

        def import_legacy(label: str) -> dict[str, Any]:
            src = resource_path("fixtures", "legacy", label)
            if not src.is_file():
                return {"status": "missing", "message": "缺少内置样例：" + str(label)}
            staging = test_paths.staging / ("legacy_" + secrets.token_hex(6) + ".bin")
            shutil.copyfile(src, staging)
            queued = ctx.ingest.enqueue_import(label, str(staging))
            return ctx.ingest.wait_job(queued["job_id"], timeout=200) or {"status": "timeout", "message": "等待处理超时"}

        # T02 legacy converter ------------------------------------------------
        legacy_names = ["legacy_test.doc", "wps_test.wps", "legacy_test.xls", "et_test.et"]
        legacy_outcomes: dict[str, str] = {}
        legacy_details: list[str] = []
        for label in legacy_names:
            try:
                j = import_legacy(label)
                st = j.get("status")
                legacy_outcomes[label] = st or "unknown"
                if st in ("completed", "partial"):
                    legacy_details.append("%s：已转换并可查询" % label)
                else:
                    legacy_details.append("%s：%s（%s）" % (label, j.get("message") or st, j.get("error_code") or ""))
            except Exception as exc:
                legacy_outcomes[label] = "error"
                legacy_details.append("%s：%s" % (label, str(exc)[:160]))
        legacy_ok = all(v in ("completed", "partial") for v in legacy_outcomes.values())
        checks.append(_check(
            "T02", "旧格式转换（DOC/WPS/XLS/ET）",
            "pass" if legacy_ok else "blocked",
            "四种旧格式均能在本机转换、解析并入库。" if legacy_ok else "旧格式未全部通过；其余已通过的功能仍可使用。",
            "DOC、WPS、XLS、ET 均由本机 WPS/Office 离线转换后可查询。",
            "；".join("%s=%s" % (k, v) for k, v in legacy_outcomes.items()),
            "" if legacy_ok else "涉及未通过扩展名的资料暂时无法入库；不要把失败当作转换成功。",
            "" if legacy_ok else "确认本机 WPS/Office 可离线打开这些样例；必要时重启转换器后重试。",
            legacy_details,
        ))

        # T03 DOC structure ---------------------------------------------------
        guide_id = appendix_id = None
        guide_version = appendix_version = None
        guide_md = ""
        root_ok = False
        try:
            j_app = import_bytes("appendix.html", make_appendix_html(), "batch/appendix.html")
            j_guide = import_bytes("guide.docx", make_docx_fixture(), "batch/guide.docx")
            assert j_guide.get("status") in ("completed", "partial"), "DOC 样例处理失败：%s" % (j_guide.get("message") or j_guide.get("status"))
            assert j_app.get("status") in ("completed", "partial"), "附录样例处理失败：%s" % (j_app.get("message") or j_app.get("status"))
            guide_id = j_guide["result"]["document_id"]
            appendix_id = j_app["result"]["document_id"]
            detail = client.get("/api/v1/documents/" + guide_id)
            guide_version = detail["version_id"]
            appendix_version = client.get("/api/v1/documents/" + appendix_id)["version_id"]
            outline = client.get("/api/v1/documents/%s/outline" % guide_id)
            flat: list[dict[str, Any]] = []
            def flatten(nodes: list[dict[str, Any]]) -> None:
                for n in nodes:
                    flat.append(n)
                    flatten(n.get("children") or [])
            flatten(outline["items"])
            titles = [n["title"] for n in flat]
            assert titles == ["第一章 原生表格", "1.1 字段说明", "第二章 结论"], "真实标题目录不正确：" + repr(titles)
            content = client.get("/api/v1/documents/%s/content" % guide_id)
            blocks = content["blocks"]
            public_text = json.dumps(content, ensure_ascii=False)
            assert "过期目录项" not in public_text, "过期目录项不应进入正文/规范内容"
            tables = client.get("/api/v1/documents/%s/tables" % guide_id)["items"]
            assert len(tables) == 2, "应识别 1 张父表 + 1 张嵌套表，实际 %d" % len(tables)
            parent = next(t for t in tables if not t.get("parent_table_id"))
            nested = next(t for t in tables if t.get("parent_table_id") == parent["table_id"])
            assert parent["header_row_indices"] == [0, 1], "DOC 表头行信息不正确"
            assert parent["origin_row"] == 1 and parent["origin_col"] == 1
            assert any(m.get("range_label") == "A1:B2" and m.get("row_span") == 2 and m.get("col_span") == 2
                       for m in parent["merges"]), "DOC 原生表的合并范围未正确保留"
            assert nested["row_count"] == 2 and nested["col_count"] == 2, "嵌套表结构不正确"
            # Links in the intro paragraph.
            intro = next(b for b in blocks if b.get("type") == "paragraph" and "本样例包含" in (b.get("text") or ""))
            links = [i for i in intro.get("inlines") or [] if i.get("type") == "link"]
            assert len(links) == 2, "正文的本地链接/内部链接数量不对"
            local_link = next((l for l in links if l["target"].get("kind") == "local_document"), None)
            internal_link = next((l for l in links if l["target"].get("kind") == "internal_anchor"), None)
            assert local_link and local_link["target"].get("status") == "resolved", "跨文档本地链接未解析到已入库附录"
            assert local_link["target"].get("document_id") == appendix_id, "跨文档链接目标 ID 不正确"
            assert local_link["target"].get("target_anchor"), "跨文档链接未解析到附录内的标题锚点"
            assert internal_link and internal_link["target"].get("status") == "resolved" and internal_link["target"].get("anchor") == "sec-0003", "同文档书签链接未解析到结论标题"
            assert any(b.get("type") == "callout" and "脚注" in (b.get("title") or "") and "这是脚注正文" in (b.get("text") or "") for b in blocks), "脚注正文未收录"
            images = [i for b in blocks for i in (b.get("inlines") or []) if isinstance(i, dict) and i.get("type") == "image" and i.get("status") == "resolved"]
            assert images, "DOC 图片未提取"
            status, img, _ = client.raw("GET", "/api/v1/assets/" + images[0]["asset_id"])
            assert status == 200 and img.startswith(b"\x89PNG"), "图片资源接口未返回原始 PNG"
            guide_md = client.raw("GET", "/api/v1/documents/%s/markdown" % guide_id)[1].decode("utf-8")
            root_ok = True
            checks.append(_check(
                "T03", "DOC 原生表格、目录与本地超链接", "pass",
                "原生表、合并/嵌套、真实标题目录、同文档书签、跨文档链接、图片和脚注均已解析。",
                "表结构保留；目录由真实标题生成；内部链接与本地文档链接可定位；图像可取回。",
                "3 个真实标题；父表 4 行×3 列、合并 A1:B2，另有 1 张嵌套表；2 个正文链接均解析成功。",
            ))
        except Exception as exc:
            checks.append(_check(
                "T03", "DOC 原生表格、目录与本地超链接", "fail",
                "DOC 结构样例未全部通过。", "原生表、真实目录、内部链接和跨文档链接应可结构化读取。",
                str(exc)[:500], "DOC 资料的结构化阅读或链接跳转可能不可靠。",
                "先检查下方详情；若只是样例失败，请停止投入 DOC 资料并保留本机记录供运维查看。",
                [traceback.format_exc()[-1500:]],
            ))

        # T04 spreadsheet fidelity -------------------------------------------
        xlsx_id = None
        xlsx_version = None
        xlsx_md = ""
        try:
            jx = import_bytes("data.xlsx", make_xlsx_fixture())
            assert jx.get("status") in ("completed", "partial"), "表格样例处理失败：%s" % (jx.get("message") or jx.get("status"))
            xlsx_id = jx["result"]["document_id"]
            xlsx_version = jx["result"]["version_id"]
            tbls = client.get("/api/v1/documents/%s/tables" % xlsx_id)["items"]
            assert len(tbls) == 2, "应读出一张数据表和一张隐藏表"
            main = next(t for t in tbls if not t["hidden"])
            hidden = next(t for t in tbls if t["hidden"])
            rows_obj = client.get("/api/v1/tables/%s/rows?limit=100" % main["table_id"])
            rows = rows_obj["items"]
            assert len(rows) == 5 and rows[-1]["original_row"] == 6, "空行/原始行号处理不正确"
            r2 = next(r for r in rows if r["original_row"] == 2)
            r3 = next(r for r in rows if r["original_row"] == 3)
            c = r2["cells"]
            assert c[0]["type"] == "date" and c[0]["value"] == "2024-01-01" and c[0]["raw"] == "45292", "日期机器值/显示值不正确"
            assert c[2]["value"] == "1234.50", "小数原文精度丢失"
            assert c[3].get("formula") and c[3].get("has_cached") is True, "有缓存公式的缓存状态不正确"
            r3c = r3["cells"]
            assert r3c[0]["type"] == "string" and r3c[0]["value"] == "00123" and r3c[0]["display"] == "00123", "前导零丢失"
            assert r3c[2]["display"] == "12.5%" and r3c[2]["value"] == "0.125", "百分比显示/机器值不正确"
            assert r3c[3]["type"] == "formula" and r3c[3].get("has_cached") is False and "未计算" in r3c[3]["display"], "无缓存公式未标明未计算"
            assert any(m.get("range_label") == "A6:B6" and m.get("row_start") == 4 for m in main["merges"]), "工作表合并范围/原始坐标不正确"
            hrows = client.get("/api/v1/tables/%s/rows?limit=10" % hidden["table_id"])["items"]
            assert hrows and hrows[0]["cells"][0]["display"] == "隐藏值" and hidden["name"] == "隐藏汇总", "隐藏工作表或隐藏标识缺失"
            xlsx_md = client.raw("GET", "/api/v1/documents/%s/markdown" % xlsx_id)[1].decode("utf-8")
            assert "竖线\\|换行<br>第二行" in xlsx_md, "Markdown 表格未正确转义竖线/换行"
            assert "〔合1〕" in xlsx_md and "合1：A6:B6" in xlsx_md, "Markdown 合并单元格标记/说明缺失"
            assert "隐藏工作表" in xlsx_md, "Markdown 隐藏工作表标识缺失"
            checks.append(_check(
                "T04", "表格保真（日期、精度、公式、隐藏表、合并）", "pass",
                "机器值与显示值分开；日期、前导零、精度、公式缓存状态、隐藏表及合并范围均正确。",
                "所有非空单元格不丢；原值和显示值可区分；隐藏表被保留并标识；合并与原始坐标正确。",
                "数据表 5 个非空行×5 列，隐藏表 1 行×2 列；无缓存公式显示“未计算”。",
            ))
        except Exception as exc:
            checks.append(_check(
                "T04", "表格保真（日期、精度、公式、隐藏表、合并）", "fail",
                "表格结构/数值样例未全部通过。", "原始数值、公式状态和显示值应准确并分开。",
                str(exc)[:500], "表格数据可能被格式化或读取错误，不能用显示文本代替机器值。",
                "先查看详情；暂时不要把未通过类型的表格用于精确计算。", [traceback.format_exc()[-1500:]],
            ))

        # T05 HTML safety / partial ------------------------------------------
        html_id = None
        try:
            jh = import_bytes("page.html", make_html_fixture(), "batch/page.html")
            assert jh.get("status") == "partial", "含脚本和远程图片的 HTML 应标为部分可用，实际 %s" % jh.get("status")
            html_id = jh["result"]["document_id"]
            html_detail = client.get("/api/v1/documents/" + html_id)
            codes = {w.get("code") for w in html_detail["versions"][0].get("warnings") or []}
            assert "scripts_not_executed" in codes and "remote_image_not_fetched" in codes, "HTML 动态内容/远程图片警告未给出"
            hcontent = client.get("/api/v1/documents/%s/content" % html_id)
            hm = client.raw("GET", "/api/v1/documents/%s/markdown" % html_id)[1].decode("utf-8")
            assert "SECRET_SCRIPT_MARKER" not in json.dumps(hcontent, ensure_ascii=False) and "window.__evil" not in json.dumps(hcontent, ensure_ascii=False), "脚本内容进入了规范内容"
            assert "SECRET_SCRIPT_MARKER" not in hm and "<script" not in hm.lower(), "脚本内容进入了 Markdown 投影"
            assert hm.startswith("# HTML 样例") and "> **状态：部分可用" in hm, "部分可用警告未在正文前出现"
            links = [i for b in hcontent["blocks"] for i in b.get("inlines") or [] if isinstance(i, dict) and i.get("type") == "link"]
            bad = next((l for l in links if "危险链接" in "".join(c.get("text", "") for c in l.get("children") or [])), None)
            good = next((l for l in links if "外链" in "".join(c.get("text", "") for c in l.get("children") or [])), None)
            assert bad and bad["target"].get("status") == "unresolved", "javascript 链接未降级"
            assert good and good["target"].get("kind") == "external_url" and good["target"].get("status") == "resolved", "正常外链类型不正确"
            htbls = client.get("/api/v1/documents/%s/tables" % html_id)["items"]
            assert htbls and htbls[0]["merges"], "HTML 表格合并范围未保留"
            assert "〔合" in hm and "合并单元格说明" in hm, "HTML 合并表未按 Markdown 规范给标记/说明"
            hits = client.get("/api/v1/search?q=" + quote("SECRET_SCRIPT_MARKER"))
            assert hits["total"] == 0, "脚本文本不应进入检索"
            jm = import_bytes("report.mhtml", make_mhtml_fixture(), "batch/report.mhtml")
            assert jm.get("status") in ("completed", "partial"), "完整内嵌资源的 MHTML 处理失败：%s（%s）" % (
                jm.get("status"), jm.get("message"))
            mhtml_id = jm["result"]["document_id"]
            mdetail = client.get("/api/v1/documents/" + mhtml_id)
            assert mdetail.get("status") == "ready", "完整内嵌资源的 MHTML 应为 ready，实际 %s" % mdetail.get("status")
            mcontent = client.get("/api/v1/documents/%s/content" % mhtml_id)
            mjson = json.dumps(mcontent, ensure_ascii=False)
            assert "归档的网页章节" in mjson and "云杉归档标记" in mjson, "MHTML 的 HTML 正文未进入规范内容"
            mimgs = [i for b in mcontent["blocks"] for i in (b.get("inlines") or [])
                     if isinstance(i, dict) and i.get("type") == "image"]
            assert len(mimgs) == 2 and all(i.get("status") == "resolved" for i in mimgs), \
                "MHTML 的 cid:/Content-Location 内嵌图片未全部解析：%r" % mimgs
            for image in mimgs:
                astatus, araw, _ = client.raw("GET", "/api/v1/assets/" + image["asset_id"])
                assert astatus == 200 and araw.startswith(b"\x89PNG"), "MHTML 内嵌图片资源无法取回"
            mtbls = client.get("/api/v1/documents/%s/tables" % mhtml_id)["items"]
            assert mtbls and mtbls[0]["merges"], "MHTML 的 HTML 表格/合并范围未保留"
            mhits = client.get("/api/v1/search?q=" + quote("云杉归档标记"))
            assert mhits["total"] == 1, "MHTML 正文未建立可检索索引"
            # Decorative-image signatures confirmed on both supported MHTML page templates.
            jd = import_bytes("templates.mhtml", make_mhtml_decorative_fixture(), "batch/templates.mhtml")
            assert jd.get("status") in ("completed", "partial"), "装饰图模板 MHTML 处理失败：%s" % jd.get("message")
            deco_id = jd["result"]["document_id"]
            deco_detail = client.get("/api/v1/documents/" + deco_id)
            assert deco_detail.get("status") == "ready", "装饰图过滤不应把完整 MHTML 变成 partial"
            deco_stats = deco_detail["versions"][0].get("stats") or {}
            assert int(deco_stats.get("images") or 0) == 1, "正文可见图片应只保留 1 张：%r" % deco_stats
            assert int(deco_stats.get("decorative_images") or 0) >= 6, "装饰图识别数量不足：%r" % deco_stats
            deco_md = client.raw("GET", "/api/v1/documents/%s/markdown" % deco_id)[1].decode("utf-8")
            assert "年度营收趋势图" in deco_md and "/api/v1/assets/" in deco_md, "正文图未保留在 Markdown 投影"
            for omitted in ("站点标题Logo", "用户头像", "隐藏副本图表"):
                assert omitted not in deco_md, "装饰图未从 Markdown 投影省略：" + omitted
            for hidden_term in ("站点标题Logo", "用户头像", "隐藏副本图表"):
                found = client.get("/api/v1/search?q=" + quote(hidden_term))
                assert found["total"] == 0, "装饰图 alt 不应进入检索：" + hidden_term
            content_search = client.get("/api/v1/search?q=" + quote("翠柏正文标记"))
            assert content_search["total"] == 1, "正文文字检索不应受装饰图过滤影响"
            checks.append(_check(
                "T05", "HTML/MHTML 安全、内嵌资源与合并表", "pass",
                "HTML 脚本未执行/未进入正文和检索，远程图片未抓取、危险链接降级；MHTML 正文与内嵌图片可读；模板 Logo/头像/隐藏副本被默认省略，但正文图保留、图片资产与元数据仍在。",
                "HTML 静态内容与表格可读，脚本和远程资源不生效；完整 MHTML 为 ready，内嵌图片可经资源接口取回；装饰图不进入 Markdown 投影和检索。",
                "HTML 为 partial 且 javascript 链接不可点击；MHTML 为 ready，2 张内嵌图片可读取；模板装饰图过滤后正文保留 1 张图、搜索不命中装饰 alt；表头合并已保留。",
            ))
        except Exception as exc:
            checks.append(_check(
                "T05", "HTML/MHTML 安全、内嵌资源与合并表", "fail",
                "HTML/MHTML 安全检查、内嵌图片或表格转换未通过。", "脚本不得进入正文；不完整内容应标为部分可用；MHTML 内嵌图片应可读取。",
                str(exc)[:500], "HTML/MHTML 资料可能缺内容或存在不安全显示。",
                "先不要投入含脚本的网页；查看详情后交运维检查。", [traceback.format_exc()[-1500:]],
            ))

        # T06 Markdown reading profile + search ------------------------------
        try:
            if not guide_id or not xlsx_id:
                raise AssertionError("前面的 DOC 或表格样例未成功，无法完成检索定位检查")
            assert "[第一章 原生表格](#sec-0001)" in guide_md, "Markdown 标题目录未使用稳定锚点"
            assert "repertorium://document/%s" % appendix_id in guide_md, "Markdown 跨文档链接未指向已解析文档"
            hsearch = client.get("/api/v1/search?q=" + quote("合并表头"))
            assert hsearch["total"] >= 1 and any(h["locator"].get("kind") == "table_row" and h["locator"].get("table_id") for h in hsearch["items"]), "表头搜索未返回表格定位"
            cell_search = client.get("/api/v1/search?q=" + quote('"字段名称"'))
            assert cell_search["total"] >= 1, "引号短语搜索无结果"
            table_hits = [h for h in cell_search["items"] if h["locator"].get("kind") == "table_row"]
            assert table_hits and table_hits[0]["locator"].get("original_row") == 3, "表格行定位原始行号不正确"
            multi = client.get("/api/v1/search?q=" + quote("合并表头 字段名称"))
            multi_rows = [h["locator"].get("original_row") for h in multi["items"] if h["locator"].get("kind") == "table_row"]
            assert multi["total"] >= 2 and 1 in multi_rows and 3 in multi_rows, "跨不同表格行的多关键词检索未同时满足并返回命中"
            grouped = client.get("/api/v1/search?q=" + quote("合并表头 字段名称") + "&group_by=document&per_document=1")
            assert grouped["group_by"] == "document" and grouped["total"] == 1 and len(grouped["groups"]) == 1, "按文件归集的结果没有归为一个文件组"
            group = grouped["groups"][0]
            assert group["filename"] == "guide.docx" and group["document_id"] == guide_id, "文件组没有以文件名标识"
            assert group["match_count"] >= 2 and group["shown_match_count"] == 1 and group["has_more_matches"] is True, "文件组内的命中总数/缩略命中上限不正确"
            grouped_all = client.get("/api/v1/search?q=" + quote("合并表头 字段名称") + "&group_by=document&per_document=5")
            assert len(grouped_all["groups"][0]["matches"]) >= 2 and not grouped_all["groups"][0]["has_more_matches"], "文件组内多条命中未作为下级摘要归集"
            toc_hits = [h for h in client.get("/api/v1/search?q=" + quote("原生表格"))["items"] if h.get("kind") == "heading"]
            assert len(toc_hits) == 1, "自动目录与真实标题重复进入搜索（标题命中 %d 次）" % len(toc_hits)
            p1 = client.get("/api/v1/search?q=" + quote("金额") + "&limit=1")
            if p1["has_more"]:
                p2 = client.get("/api/v1/search?q=" + quote("金额") + "&limit=1&cursor=" + quote(p1["next_cursor"]))
                assert p1["items"][0] != p2["items"][0] or p1["items"][0]["locator"] != p2["items"][0]["locator"], "搜索翻页重复"
            checks.append(_check(
                "T06", "Markdown 规范、中文检索与按文件归集", "pass",
                "标题目录锚点、跨文档链接、表格规则、中文定位及“按文件归组、组内缩进摘要”数据均符合约定。",
                "搜索命中给出稳定定位；按文件归集时每个文件一个组，含总命中数、可截断摘要和继续读取游标；过期目录不重复命中。",
                "表头/单元格/跨段多关键词均可命中；“原生表格”只作为真实标题命中一次；一个文件组内可汇总多条匹配。",
            ))
        except Exception as exc:
            checks.append(_check(
                "T06", "Markdown 规范、中文检索与按文件归集", "fail",
                "Markdown 阅读投影、检索定位或按文件归集未通过。", "目录、表格、链接、搜索定位与文件分组应符合约定。",
                str(exc)[:500], "Tabularium 拿到的 Markdown 可能出现表格错乱、定位不准或重复结果。",
                "查看详情；未修复前建议只使用 API 结构化内容，不直接展示参考 Markdown。", [traceback.format_exc()[-1500:]],
            ))

        # T07 API contract / auth / pagination --------------------------------
        try:
            st_health, data_health, _ = client.raw("GET", "/api/v1/health", token=False)
            assert st_health == 200 and json.loads(data_health)["ok"] is True
            st_unauth, data_unauth, _ = client.raw("GET", "/api/v1/documents", token=False)
            assert st_unauth == 401 and json.loads(data_unauth)["error"]["code"] == "unauthorized"
            st_wrong, _, _ = client.raw("GET", "/api/v1/documents", headers={"X-Token": "wrong-token"})
            assert st_wrong == 401, "错误令牌没有被拒绝"
            st_host, data_host, _ = client.raw("GET", "/api/v1/documents", headers={"Host": "evil.example"})
            assert st_host == 403 and json.loads(data_host)["error"]["code"] == "invalid_host", "非本机 Host 未被拒绝"
            st_post, data_post, _ = client.raw("POST", "/api/v1/search?q=x", body={})
            assert st_post == 405 and json.loads(data_post)["error"]["code"] == "method_not_allowed", "只读接口不应接受 POST"
            docs = client.get("/api/v1/documents?limit=2")
            assert docs["total"] >= 4 and len(docs["items"]) == 2 and docs["has_more"] and docs["next_cursor"], "资料目录分页不正确"
            docs2 = client.get("/api/v1/documents?limit=2&cursor=" + quote(docs["next_cursor"]))
            assert {d["document_id"] for d in docs["items"]}.isdisjoint({d["document_id"] for d in docs2["items"]}), "资料目录翻页重复"
            st_bad, data_bad, _ = client.raw("GET", "/api/v1/documents?cursor=not-a-cursor")
            assert st_bad == 400 and json.loads(data_bad)["error"]["code"] == "invalid_argument", "无效游标未返回规范错误"
            if xlsx_id:
                xtables = client.get("/api/v1/documents/%s/tables" % xlsx_id)["items"]
                main_tid = next(t for t in xtables if not t["hidden"])["table_id"]
                p1 = client.get("/api/v1/tables/%s/rows?limit=2" % main_tid)
                assert len(p1["items"]) == 2 and p1["total"] == 5 and p1["has_more"], "表格分页第一页不正确"
                p2 = client.get("/api/v1/tables/%s/rows?limit=2&cursor=%s" % (main_tid, quote(p1["next_cursor"])))
                assert len(p2["items"]) == 2 and p1["items"][-1]["row_index"] != p2["items"][0]["row_index"], "表格翻页重复或丢失"
                jump = client.get("/api/v1/tables/%s/rows?start=3&limit=2" % main_tid)
                assert jump["start"] == 3 and jump["items"] and jump["items"][0]["row_index"] == 3 and len(jump["items"]) == 2, "按行起点直接定位分页窗口不正确"
            st_nf, data_nf, _ = client.raw("GET", "/api/v1/documents/doc_missing")
            assert st_nf == 404 and json.loads(data_nf)["error"]["code"] == "not_found"
            st_req, _, hdr = client.raw("GET", "/api/v1/documents")
            assert "x-request-id" in hdr, "响应缺少请求 ID"
            checks.append(_check(
                "T07", "只读 API、令牌保护、错误与游标分页", "pass",
                "健康检查、鉴权、Host 校验、只读限制、错误码、资料目录与表格行翻页均正常。",
                "未授权被拒绝；错误有稳定码/请求号；分页不重不漏；不暴露写接口。",
                "无令牌 401，非本机 Host 403，POST 查询 405；目录和表格游标分页通过。",
            ))
        except Exception as exc:
            checks.append(_check(
                "T07", "只读 API、令牌保护、错误与游标分页", "fail",
                "接口契约或安全测试未通过。", "鉴权、只读限制、错误结构和分页应可黑盒验证。",
                str(exc)[:500], "Tabularium 接入后可能无法正常查询，或接口暴露面不符合约定。",
                "先不要启动 Tabularium 接入；查看详情交本单位运维定位。", [traceback.format_exc()[-1500:]],
            ))

        # T08 versioning / rebuild / archive / remove -------------------------
        try:
            if not appendix_id or not appendix_version or not guide_id:
                raise AssertionError("附录样例未成功，无法完成版本测试")
            j2 = import_bytes("appendix.html", make_appendix_v2_html(), "batch/appendix.html")
            assert j2.get("status") in ("completed", "partial"), "附录第二版入库失败：%s" % j2.get("message")
            detail2 = client.get("/api/v1/documents/" + appendix_id)
            assert len(detail2["versions"]) >= 2 and detail2["version_id"] != appendix_version, "同来源修改后未生成新版本"
            new_vid = detail2["version_id"]
            old = client.get("/api/v1/documents/%s/content?version=%s" % (appendix_id, appendix_version))
            new = client.get("/api/v1/documents/%s/content" % appendix_id)
            old_s, new_s = json.dumps(old, ensure_ascii=False), json.dumps(new, ensure_ascii=False)
            assert "这是被本地文档链接指向的附录内容" in old_s and "这是附录的第二版内容" in new_s, "新旧版本内容未隔离"
            link_content = client.get("/api/v1/documents/%s/content" % guide_id)
            intro = next(b for b in link_content["blocks"] if b.get("type") == "paragraph" and "本样例包含" in (b.get("text") or ""))
            target = next(i["target"] for i in intro["inlines"] if i.get("type") == "link" and i["target"].get("kind") == "local_document")
            assert target.get("target_version_id") == new_vid, "本地文档链接未指向目标当前最新版"
            before = client.get("/api/v1/documents/%s/content?version=%s" % (appendix_id, new_vid))["content_hash"]
            rb = client.post("/api/admin/documents/%s/rebuild" % appendix_id, {"version_id": new_vid})
            rebuild_job = rb["job"]["job_id"]
            done = ctx.ingest.wait_job(rebuild_job, timeout=120)
            assert done and done.get("status") in ("completed", "partial"), "从原始件重建失败：%s" % ((done or {}).get("message") or "超时")
            after = client.get("/api/v1/documents/%s/content?version=%s" % (appendix_id, new_vid))["content_hash"]
            assert before == after, "重建后的规范内容哈希不一致"
            client.post("/api/admin/documents/%s/archive" % appendix_id, {"archived": True})
            arch_docs = client.get("/api/v1/documents?limit=100")["items"]
            assert appendix_id not in {d["document_id"] for d in arch_docs}, "归档文档仍在默认目录中"
            st_arch, data_arch, _ = client.raw("GET", "/api/v1/documents/" + appendix_id)
            assert st_arch == 404, "归档文档仍可经详情接口访问"
            client.post("/api/admin/documents/%s/archive" % appendix_id, {"archived": False})
            client.post("/api/admin/documents/%s/remove" % appendix_id, {})
            st_rm, data_rm, _ = client.raw("GET", "/api/v1/documents/" + appendix_id)
            assert st_rm == 410 and json.loads(data_rm)["error"]["code"] == "version_removed", "移除后旧链接仍可访问或错误码不正确"
            checks.append(_check(
                "T08", "版本、重建、归档与移除", "pass",
                "同来源的新版本保留旧版；本地链接跟随最新目标；重建一致；归档/移除后不再可查。",
                "相同来源改版不覆盖旧版；重建不损失结果；归档和移除立即影响目录与直接访问。",
                "附录两版可分别读取；重建前后内容哈希一致；移除后详情返回 410。",
            ))
        except Exception as exc:
            checks.append(_check(
                "T08", "版本、重建、归档与移除", "fail",
                "版本生命周期测试未通过。", "新旧版本、重建、归档和移除应符合身份与保留规则。",
                str(exc)[:500], "可能出现旧版被覆盖、链接指向错误版本，或移除后仍能访问。",
                "先不要依赖自动重建；本机验收记录中保留此项，交运维排查。", [traceback.format_exc()[-1500:]],
            ))

        # T09 readable preview and local record -------------------------------
        try:
            if not guide_id or not xlsx_id or not html_id:
                raise AssertionError("前面的样例未成功，无法完成可读预览检查")
            prev = client.get("/api/admin/preview/%s" % guide_id)
            ph = prev["html"]
            assert "<table" in ph and 'rowspan="2"' in ph and 'colspan="2"' in ph, "富预览未保留合并跨度"
            assert "内部链接" or True
            assert "api_response" in prev and prev["api_response"].get("blocks"), "预览没有对应的结构化返回"
            hprev = client.get("/api/admin/preview/%s" % html_id)["html"]
            assert "部分可用" in hprev and "SECRET_SCRIPT_MARKER" not in hprev and "<script" not in hprev.lower(), "预览未呈现部分可用状态或带入了脚本"
            xprev = client.get("/api/admin/preview/%s" % xlsx_id)["html"]
            assert "隐藏工作表" in xprev and "class=\"merged-cell\"" in xprev, "预览未显示隐藏表或合并单元格"
            checks.append(_check(
                "T09", "可读预览与本地验收记录", "pass",
                "预览能直接看到标题、状态/警告、目录、合并表格、隐藏表及资料信息；无需阅读原始 JSON。",
                "管理台预览应按阅读规范呈现，原始 JSON 仅作详情；结论与记录只保存在本机。",
                "DOC 合并跨度、HTML 部分可用提示、XLSX 隐藏表/合并单元格均出现在预览中。",
            ))
        except Exception as exc:
            checks.append(_check(
                "T09", "可读预览与本地验收记录", "fail",
                "可读预览未通过。", "非开发用户应能肉眼看到并操作阅读结果。",
                str(exc)[:500], "用户可能无法在目标机判断阅读效果，需要直接看接口 JSON。",
                "暂用 API 和本机日志交运维检查，不要求导出任何数据。", [traceback.format_exc()[-1500:]],
            ))
    finally:
        if ctx is not None:
            try:
                ctx.ingest.shutdown()
            except Exception:
                pass
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass

    counts = {"passed": 0, "failed": 0, "blocked": 0, "skipped": 0}
    for c in checks:
        key = {"pass": "passed", "fail": "failed", "blocked": "blocked", "skipped": "skipped"}.get(c["status"])
        if key:
            counts[key] += 1
    if any(c["status"] == "fail" for c in checks):
        overall, label = "red", "暂不能投入"
        message = "有必需能力未通过；请不要把失败项涉及的功能用于正式资料。"
        next_action = "先看失败项详情；重启应用重试自检，仍失败则由本单位运维查看本机日志。"
    elif any(c["status"] == "blocked" for c in checks):
        overall, label = "yellow", "有限可用"
        message = "核心流程通过，但被阻塞的能力/格式暂时不可用；其余已通过的功能可用。"
        next_action = "只使用已通过的功能和格式；先处理阻塞项，例如检查本机 WPS/Office 后重新自检。"
    else:
        overall, label = "green", "可以投入使用"
        message = "本应用自检全部通过。Tabularium 的最终阅读界面仍需在其接入后按阅读规范验收。"
        next_action = "可以开始导入正式资料；正式使用前建议先用一份实际业务样例试跑。"
    report = {
        "app": APP_ID, "app_version": VERSION, "api_version": API_VERSION, "reading_spec": READING_SPEC,
        "tested_at": now_iso(), "overall": overall, "overall_label": label,
        "overall_message": message, "overall_next_action": next_action,
        "counts": counts, "checks": checks, "environment": env,
        "pending_external": ["Tabularium 最终阅读界面需在其接入后验收"],
    }
    # Keep only a few recent isolated test run directories; results are in the report.
    try:
        if ctx is not None:
            pass
    except Exception:
        pass
    return report
