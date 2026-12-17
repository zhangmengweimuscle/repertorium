from __future__ import annotations

import hmac
import json
import logging
import mimetypes
import os
import re
import secrets
import threading
import time
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import paths as pathmod
from .ingest import IngestService
from .links import public_content, public_outline
from .paths import API_VERSION, APP_NAME, CONTENT_CONTRACT, DataPaths, READING_SPEC, VERSION, now_iso
from .render import render_markdown, render_preview_html
from .selftest import SelfTestManager
from .store import NotFound, Store, VersionRemoved
from .util import decode_cursor, encode_cursor

LOG = logging.getLogger("repertorium.server")
MAX_JSON_BODY = 1024 * 1024
STATUS_VALUES = {"ready", "partial"}
ASSET_RE = re.compile(r"^ast_[0-9a-f]{24}$")
STAGING_UNSET = object()
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' blob: data:; connect-src 'self'; font-src 'self'; object-src 'none'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


def _version_public(v: dict[str, Any]) -> dict[str, Any]:
    return {
        "version_id": v.get("id"),
        "document_id": v.get("document_id"),
        "content_sha256": v.get("content_sha256"),
        "source_format": v.get("source_format"),
        "actual_format": v.get("actual_format"),
        "size": v.get("size"),
        "original_name": v.get("original_name"),
        "status": v.get("status"),
        "warnings": v.get("warnings") or [],
        "converter": v.get("converter") or "",
        "created_at": v.get("created_at"),
        "completed_at": v.get("completed_at"),
        "content_hash": v.get("content_hash"),
        "stats": v.get("stats") or {},
    }


def _doc_summary(item: dict[str, Any]) -> dict[str, Any]:
    latest = item.get("latest") or {}
    return {
        "document_id": item["id"],
        "title": item["title"],
        "format": item.get("format") or "",
        "source_name": item.get("source_name") or "",
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
        "status": latest.get("status"),
        "version_id": latest.get("id"),
        "warnings_count": len(latest.get("warnings") or []),
        "stats": latest.get("stats") or {},
    }


def _table_public(t: dict[str, Any], store: Store) -> dict[str, Any]:
    out = {
        "table_id": t["id"], "document_id": t.get("document_id"), "version_id": t.get("version_id"),
        "name": t.get("name") or "", "kind": t.get("kind") or "", "caption": t.get("caption") or "",
        "row_count": t.get("row_count", 0), "col_count": t.get("col_count", 0),
        "origin_row": t.get("origin_row", 1), "origin_col": t.get("origin_col", 1),
        "hidden": bool(t.get("hidden")), "header_row_indices": t.get("headers") or [],
        "columns": t.get("columns") or [], "merges": t.get("merges") or [],
        "warnings": t.get("warnings") or [], "anchor": (t.get("meta") or {}).get("anchor"),
        "parent_table_id": (t.get("meta") or {}).get("parent_table_id"),
        "parent_row": (t.get("meta") or {}).get("parent_row_original"),
        "parent_col": (t.get("meta") or {}).get("parent_col_original"),
    }
    return out


class AppContext:
    def __init__(self, paths: DataPaths, token: str, port: int = 0, *, start_worker: bool = True):
        self.paths = paths
        self.token = token
        self.port = port
        self.store = Store(paths)
        self.ingest = IngestService(paths, self.store, start_worker=start_worker)
        self.selftest = SelfTestManager(paths, self.store)
        self.started_at = now_iso()
        self.started_monotonic = time.monotonic()

    def origin(self) -> str:
        return "http://127.0.0.1:%d" % self.port

    def bootstrap(self) -> dict[str, Any]:
        counts = self.store.summary_counts()
        jobs = [self._job_public(j) for j in self.store.list_jobs(12)]
        st = self.selftest.public_status()
        return {
            "app": APP_NAME, "app_id": pathmod.APP_ID, "version": VERSION, "api_version": API_VERSION,
            "content_contract": CONTENT_CONTRACT, "reading_spec": READING_SPEC,
            "origin": self.origin(), "api_base": self.origin() + "/api/v1",
            "runtime_file": str(self.paths.runtime_file), "data_dir": str(self.paths.root),
            "inbox_dir": str(self.paths.inbox), "size_limit": pathmod.SIZE_LIMIT,
            "counts": counts, "jobs": jobs, "selftest": st,
            "converter": self._converter_status(),
            "pending_external": ["Tabularium 最终阅读界面需在其接入后验收"],
        }

    def _converter_status(self) -> dict[str, Any]:
        script = pathmod.resource_path("tools", "convert_office.ps1")
        ps = shutil_which_powershell()
        return {"script_present": script.is_file(), "powershell_present": bool(ps),
                "local_converter_expected": bool(ps and script.is_file()),
                "message": "已发现本机转换脚本；实际可用性以“自检”中的旧格式样例为准" if ps and script.is_file()
                else "未发现 PowerShell 或转换脚本，旧格式无法转换"}

    @staticmethod
    def _job_public(job: dict[str, Any]) -> dict[str, Any]:
        payload = job.get("payload") or {}
        return {
            "job_id": job["id"], "kind": job.get("kind"), "filename": job.get("filename"),
            "status": job.get("status"), "progress": job.get("progress", 0), "message": job.get("message") or "",
            "error_code": job.get("error_code") or "", "error_detail": job.get("error_detail") or "",
            "created_at": job.get("created_at"), "updated_at": job.get("updated_at"),
            "result": job.get("result") or {},
        }


def shutil_which_powershell() -> str | None:
    import shutil
    exe = shutil.which("powershell") or shutil.which("powershell.exe")
    if exe:
        return exe
    candidate = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                             "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return candidate if os.path.isfile(candidate) else None


class IngestHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR permits two processes to bind the same local
    # port. Keep the port exclusive so a second instance advances to the next
    # free port and never shares a runtime token/port with the first process.
    allow_reuse_address = False
    allow_reuse_port = False
    ctx: AppContext


class Handler(BaseHTTPRequestHandler):
    server_version = "Repertorium/" + VERSION
    protocol_version = "HTTP/1.1"
    ctx: AppContext

    def log_message(self, fmt: str, *args: Any) -> None:
        LOG.debug("%s - %s", self.address_string(), fmt % args)

    # --------------------------------------------------------------- responses
    def _headers(self, status: int, ctype: str, length: int, extra: dict[str, str] | None = None,
                 csp: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        if csp:
            self.send_header("Content-Security-Policy", CSP)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _json(self, status: int, obj: Any, request_id: str, extra: dict[str, str] | None = None) -> None:
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = {"X-Request-Id": request_id}
        if extra:
            headers.update(extra)
        self._headers(status, "application/json; charset=utf-8", len(body), headers)
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _error(self, status: int, code: str, message: str, request_id: str,
               details: Any = None) -> None:
        err: dict[str, Any] = {"code": code, "message": message, "request_id": request_id}
        if details is not None:
            err["details"] = details
        self._json(status, {"error": err}, request_id)

    def _ok(self, obj: Any, request_id: str) -> None:
        self._json(200, obj, request_id)

    # --------------------------------------------------------------- request helpers
    def _host_ok(self) -> bool:
        host = self.headers.get("Host") or ""
        try:
            hostname = (urlsplit("//" + host).hostname or "").lower()
        except ValueError:
            return False
        return hostname in ("127.0.0.1", "localhost", "::1")

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if origin:
            allowed = {"http://127.0.0.1:%d" % self.ctx.port, "http://localhost:%d" % self.ctx.port,
                       "http://[::1]:%d" % self.ctx.port}
            if origin not in allowed:
                return False
        if (self.headers.get("Sec-Fetch-Site") or "").lower() == "cross-site":
            return False
        return True

    def _authorized(self) -> bool:
        supplied = self.headers.get("X-Token") or ""
        if not supplied:
            auth = self.headers.get("Authorization") or ""
            if auth.lower().startswith("bearer "):
                supplied = auth[7:].strip()
        return bool(supplied) and hmac.compare_digest(supplied, self.ctx.token)

    def _body_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            raise ValueError("Content-Length 无效")
        if length < 0 or length > MAX_JSON_BODY:
            raise ValueError("请求体过大或长度无效")
        raw = self.rfile.read(length) if length else b"{}"
        if not raw:
            return {}
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ValueError("请求体不是有效 JSON")
        if not isinstance(obj, dict):
            raise ValueError("请求体应为 JSON 对象")
        return obj

    @staticmethod
    def _q(query: dict[str, list[str]], key: str, default: str = "") -> str:
        vals = query.get(key)
        return vals[0] if vals else default

    @staticmethod
    def _int_param(query: dict[str, list[str]], key: str, default: int, minimum: int, maximum: int) -> int:
        raw = Handler._q(query, key)
        if raw == "":
            return default
        try:
            value = int(raw)
        except ValueError:
            raise ValueError("参数 %s 应为整数" % key)
        if value < minimum or value > maximum:
            raise ValueError("参数 %s 超出范围 %d–%d" % (key, minimum, maximum))
        return value

    @staticmethod
    def _cursor(query: dict[str, list[str]]) -> int:
        try:
            return decode_cursor(Handler._q(query, "cursor") or None)
        except ValueError as exc:
            raise ValueError("游标无效") from exc

    # --------------------------------------------------------------- dispatch
    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def _dispatch(self, method: str) -> None:
        request_id = "req_" + secrets.token_hex(6)
        try:
            if not self._host_ok():
                self._error(403, "invalid_host", "只允许通过本机回环地址访问", request_id)
                return
            if not self._origin_ok():
                self._error(403, "invalid_origin", "不接受来自其他站点的请求", request_id)
                return
            split = urlsplit(self.path)
            path = split.path
            query = parse_qs(split.query, keep_blank_values=True)
            if method == "GET" and path in ("/", "/index.html", "/app.js", "/style.css", "/favicon.ico"):
                self._static(path)
                return
            if path == "/api/v1/health" and method == "GET":
                self._ok({"ok": True, "status": "ready", "app_id": pathmod.APP_ID, "app_version": VERSION,
                          "api_version": API_VERSION, "reading_spec": READING_SPEC, "time": now_iso()}, request_id)
                return
            if not path.startswith("/api/"):
                self._error(404, "not_found", "页面或接口不存在", request_id)
                return
            if not self._authorized():
                self._error(401, "unauthorized", "缺少或无效的访问令牌", request_id)
                return
            if path.startswith("/api/v1/"):
                if method != "GET":
                    self._error(405, "method_not_allowed", "查询接口只读，只接受 GET", request_id)
                    return
                self._api_v1(path, query, request_id)
            elif path.startswith("/api/admin/"):
                self._admin(path, query, method, request_id)
            else:
                self._error(404, "not_found", "接口不存在", request_id)
        except VersionRemoved as exc:
            self._error(410, "version_removed", str(exc) or "资料已移除", request_id)
        except NotFound as exc:
            self._error(404, "not_found", str(exc) or "内容不存在", request_id)
        except ValueError as exc:
            self._error(400, "invalid_argument", str(exc), request_id)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            LOG.error("request error %s %s\n%s", method, self.path.split("?")[0], traceback.format_exc())
            self._error(500, "internal_error", "本机服务处理请求时发生错误", request_id)

    def _static(self, path: str) -> None:
        name = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js",
                "/style.css": "style.css", "/favicon.ico": "favicon.ico"}.get(path)
        if not name:
            self._error(404, "not_found", "页面不存在", "static")
            return
        file_path = pathmod.resource_path("web", name)
        try:
            data = file_path.read_bytes()
        except OSError:
            self._error(404, "not_found", "静态资源不存在", "static")
            return
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if name.endswith(".js"):
            ctype = "application/javascript; charset=utf-8"
        elif name.endswith(".css"):
            ctype = "text/css; charset=utf-8"
        elif name.endswith(".html"):
            ctype = "text/html; charset=utf-8"
        self._headers(200, ctype, len(data), {"X-Request-Id": "static"}, csp=name == "index.html")
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # --------------------------------------------------------------- public API
    def _doc_for_version(self, doc_id: str, version_param: str) -> tuple[dict[str, Any], dict[str, Any]]:
        return self.ctx.store.resolve_version(doc_id, version_param or None)

    def _api_v1(self, path: str, query: dict[str, list[str]], request_id: str) -> None:
        store = self.ctx.store
        if path == "/api/v1/documents":
            limit = self._int_param(query, "limit", 20, 1, 100)
            offset = self._cursor(query)
            status = self._q(query, "status") or None
            if status and status not in STATUS_VALUES:
                raise ValueError("status 只能是 ready 或 partial")
            fmt = self._q(query, "format") or None
            items, total = store.list_catalog(offset=offset, limit=limit, fmt=fmt, status=status)
            has_more = offset + len(items) < total
            self._ok({"api_version": API_VERSION, "items": [_doc_summary(x) for x in items], "total": total,
                      "limit": limit, "has_more": has_more, "next_cursor": encode_cursor(offset + limit) if has_more else None},
                     request_id)
            return
        m = re.fullmatch(r"/api/v1/documents/([^/]+)", path)
        if m:
            doc_id = unquote(m.group(1))
            detail = store.get_doc_detail(doc_id)
            if not detail:
                raise NotFound("文档不存在")
            versions = [_version_public(v) for v in detail.get("versions") or []]
            latest_vid = detail.get("latest_version_id")
            latest = next((v for v in versions if v["version_id"] == latest_vid), None)
            self._ok({"document_id": detail["id"], "title": detail["title"], "format": detail.get("format") or "",
                      "source_name": detail.get("source_name") or "", "created_at": detail.get("created_at"),
                      "updated_at": detail.get("updated_at"), "version_id": latest_vid,
                      "status": (latest or {}).get("status"), "versions": versions}, request_id)
            return
        m = re.fullmatch(r"/api/v1/documents/([^/]+)/(content|markdown|outline|tables)", path)
        if m:
            doc_id = unquote(m.group(1))
            action = m.group(2)
            doc, version = self._doc_for_version(doc_id, self._q(query, "version"))
            if action == "content":
                obj = public_content(doc, version, store)
                obj["api_version"] = API_VERSION
                self._ok(obj, request_id)
            elif action == "outline":
                obj = public_outline(version)
                obj.update({"document_id": doc["id"], "version_id": version["id"], "content_hash": version.get("content_hash")})
                self._ok(obj, request_id)
            elif action == "tables":
                self._ok({"document_id": doc["id"], "version_id": version["id"],
                          "items": [_table_public(t, store) for t in store.list_tables(version["id"])]}, request_id)
            else:
                text = render_markdown(doc, version, store)
                data = text.encode("utf-8")
                etag = '"' + hashlib_sha256(data) + '"'
                headers = {"X-Request-Id": request_id, "X-Repertorium-Version": version["id"],
                           "X-Content-Hash": str(version.get("content_hash") or ""), "ETag": etag}
                self._headers(200, "text/markdown; charset=utf-8", len(data), headers)
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            return
        m = re.fullmatch(r"/api/v1/tables/([^/]+)(/rows)?", path)
        if m:
            table_id = unquote(m.group(1))
            rows_action = bool(m.group(2))
            table = store.get_table(table_id)
            if not table:
                raise NotFound("表格不存在")
            doc = store.get_doc_detail(table["document_id"])
            if not doc:
                raise NotFound("表格所属文档不存在")
            if rows_action:
                limit = self._int_param(query, "limit", 100, 1, 500)
                start_raw = self._q(query, "start")
                if start_raw != "":
                    if self._q(query, "cursor"):
                        raise ValueError("start 与 cursor 不能同时使用")
                    try:
                        offset = int(start_raw)
                    except ValueError:
                        raise ValueError("参数 start 应为整数")
                    if offset < 0 or offset > int(table.get("row_count") or 0):
                        raise ValueError("参数 start 超出表格行范围")
                else:
                    offset = self._cursor(query)
                rows = store.get_rows(table_id, offset, limit)
                total = int(table.get("row_count") or 0)
                has_more = offset + len(rows) < total
                self._ok({"table_id": table_id, "document_id": table["document_id"], "version_id": table["version_id"],
                          "items": rows, "total": total, "limit": limit, "has_more": has_more,
                          "start": offset,
                          "next_cursor": encode_cursor(offset + limit) if has_more else None,
                          "headers": table.get("headers") or [], "columns": table.get("columns") or [],
                          "merges": table.get("merges") or []}, request_id)
            else:
                self._ok(_table_public(table, store), request_id)
            return
        if path == "/api/v1/search":
            q = self._q(query, "q")
            if not q.strip():
                raise ValueError("搜索内容 q 不能为空")
            group_by = self._q(query, "group_by")
            if group_by not in ("", "document", "hit"):
                raise ValueError("group_by 只能是 document（按文件归集）或 hit（逐条命中）")
            status = self._q(query, "status") or None
            if status and status not in STATUS_VALUES:
                raise ValueError("status 只能是 ready 或 partial")
            fmt = self._q(query, "format") or None
            limit = self._int_param(query, "limit", 20, 1, 100)
            offset = self._cursor(query)
            if group_by == "document":
                per_document = self._int_param(query, "per_document", 5, 1, 20)
                groups, total = store.search_grouped(
                    q, offset=offset, limit=limit, per_document=per_document, fmt=fmt, status=status,
                )
                has_more = offset + len(groups) < total
                self._ok({
                    "query": q, "group_by": "document", "groups": groups, "total": total,
                    "limit": limit, "per_document": per_document, "has_more": has_more,
                    "next_cursor": encode_cursor(offset + limit) if has_more else None,
                }, request_id)
                return
            items, total = store.search(q, offset=offset, limit=limit, fmt=fmt, status=status)
            has_more = offset + len(items) < total
            self._ok({"query": q, "items": items, "total": total, "limit": limit, "has_more": has_more,
                      "next_cursor": encode_cursor(offset + limit) if has_more else None}, request_id)
            return
        m = re.fullmatch(r"/api/v1/assets/([^/]+)", path)
        if m:
            asset_id = unquote(m.group(1))
            if not ASSET_RE.fullmatch(asset_id):
                raise NotFound("资源不存在")
            meta = store.asset_meta(asset_id)
            if not meta or not store.asset_is_active(asset_id):
                raise NotFound("资源不存在")
            path_obj = self.ctx.paths.assets / asset_id
            try:
                data = path_obj.read_bytes()
            except OSError:
                raise NotFound("资源文件不存在")
            self._headers(200, meta.get("media_type") or "application/octet-stream", len(data),
                          {"X-Request-Id": request_id, "Content-Disposition": 'inline; filename="%s"' % asset_id})
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        self._error(404, "not_found", "接口不存在", request_id)

    # --------------------------------------------------------------- admin API
    def _admin(self, path: str, query: dict[str, list[str]], method: str, request_id: str) -> None:
        ctx = self.ctx
        store = ctx.store
        if path == "/api/admin/bootstrap" and method == "GET":
            self._ok(ctx.bootstrap(), request_id)
            return
        if path == "/api/admin/documents" and method == "GET":
            limit = self._int_param(query, "limit", 100, 1, 500)
            offset = self._cursor(query)
            items, total = store.list_catalog(offset=offset, limit=limit, include_archived=True, admin=True)
            out = []
            for item in items:
                x = _doc_summary(item)
                x["archived"] = bool(item.get("archived_at"))
                x["archived_at"] = item.get("archived_at")
                out.append(x)
            self._ok({"items": out, "total": total, "has_more": offset + len(out) < total,
                      "next_cursor": encode_cursor(offset + limit) if offset + len(out) < total else None}, request_id)
            return
        if path == "/api/admin/jobs" and method == "GET":
            limit = self._int_param(query, "limit", 100, 1, 500)
            self._ok({"items": [ctx._job_public(j) for j in store.list_jobs(limit)]}, request_id)
            return
        if path == "/api/admin/inbox/scan" and method == "POST":
            self._body_json()
            result = ctx.ingest.scan_inbox()
            self._ok(result, request_id)
            return
        if path == "/api/admin/import/upload" and method == "POST":
            self._admin_upload(query, request_id)
            return
        m = re.fullmatch(r"/api/admin/jobs/([^/]+)/(retry|cancel)", path)
        if m and method == "POST":
            self._body_json()
            job_id = unquote(m.group(1))
            ok = ctx.ingest.retry_job(job_id) if m.group(2) == "retry" else ctx.ingest.cancel_job(job_id)
            if not ok:
                raise ValueError("当前任务状态不允许该操作")
            self._ok({"ok": True, "job_id": job_id, "action": m.group(2)}, request_id)
            return
        m = re.fullmatch(r"/api/admin/documents/([^/]+)/(archive|remove|restore|rebuild)", path)
        if m and method == "POST":
            body = self._body_json()
            doc_id = unquote(m.group(1))
            action = m.group(2)
            if action == "archive":
                ok = store.set_archived(doc_id, bool(body.get("archived", True)))
                if not ok:
                    raise NotFound("文档不存在")
                self._ok({"ok": True, "document_id": doc_id, "archived": bool(body.get("archived", True))}, request_id)
            elif action == "remove":
                ok = store.remove_document(doc_id)
                if not ok:
                    raise NotFound("文档不存在")
                self._ok({"ok": True, "document_id": doc_id, "removed": True}, request_id)
            elif action == "restore":
                ok = store.restore_document(doc_id)
                if not ok:
                    raise NotFound("没有可恢复的已移除文档")
                self._ok({"ok": True, "document_id": doc_id, "restored": True}, request_id)
            else:
                doc = store.get_doc_detail(doc_id, include_archived=True)
                if not doc:
                    raise NotFound("文档不存在")
                vid = str(body.get("version_id") or doc.get("latest_version_id") or "")
                if not vid:
                    raise NotFound("版本不存在")
                job = ctx.ingest.enqueue_rebuild(doc_id, vid)
                if not job:
                    raise NotFound("原始件不存在或版本不存在，无法重建")
                self._ok({"ok": True, "job": job}, request_id)
            return
        m = re.fullmatch(r"/api/admin/original/([^/]+)", path)
        if m and method == "GET":
            doc_id = unquote(m.group(1))
            detail = store.get_doc_detail(doc_id, include_archived=True)
            if not detail:
                raise NotFound("文档不存在")
            vid = self._q(query, "version") or detail.get("latest_version_id") or ""
            if not any(v["id"] == vid for v in detail.get("versions") or []):
                raise NotFound("版本不存在")
            version = store.get_version(vid)
            if not version:
                raise NotFound("版本不存在")
            stored = str(version.get("stored_original") or "")
            file_path = (ctx.paths.root / stored).resolve()
            try:
                file_path.relative_to(ctx.paths.originals.resolve())
            except ValueError:
                raise NotFound("原始件路径无效")
            if not file_path.is_file():
                raise NotFound("原始件不存在")
            data = file_path.read_bytes()
            fname = str(version.get("original_name") or "original.bin")
            headers = {"X-Request-Id": request_id,
                       "Content-Disposition": "attachment; filename*=UTF-8''" + quote(fname)}
            self._headers(200, "application/octet-stream", len(data), headers)
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        m = re.fullmatch(r"/api/admin/preview/([^/]+)", path)
        if m and method == "GET":
            doc_id = unquote(m.group(1))
            doc, version = store.resolve_version(doc_id, self._q(query, "version") or None, include_archived=True)
            max_rows = self._int_param(query, "max_rows", 100, 1, 1000)
            html_text = render_preview_html(doc, version, store, max_rows=max_rows)
            api_obj = public_content(doc, version, store)
            self._ok({"document_id": doc["id"], "version_id": version["id"], "title": doc["title"],
                      "html": html_text, "api_response": api_obj, "reading_spec": READING_SPEC}, request_id)
            return
        if path == "/api/admin/selftest/latest" and method == "GET":
            self._ok(ctx.selftest.public_status(), request_id)
            return
        if path == "/api/admin/selftest/run" and method == "POST":
            self._body_json()
            started = ctx.selftest.start()
            self._ok({"started": started, "status": ctx.selftest.public_status()}, request_id)
            return
        if path == "/api/admin/quit" and method == "POST":
            self._body_json()
            self._ok({"ok": True, "message": "服务将退出"}, request_id)
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        self._error(404, "not_found", "管理接口不存在", request_id)

    def _admin_upload(self, query: dict[str, list[str]], request_id: str) -> None:
        ctx = self.ctx
        name = self._q(query, "name").strip()
        if not name:
            raise ValueError("缺少文件名参数 name")
        replace_id = self._q(query, "replace").strip()
        try:
            length = int(self.headers.get("Content-Length") or "-1")
        except ValueError:
            raise ValueError("Content-Length 无效")
        if length < 0:
            self._error(411, "length_required", "上传请求必须带 Content-Length", request_id)
            return
        # A practical safety ceiling; not tied to the 10 MB program budget.
        if length > 4 * 1024 * 1024 * 1024:
            self._error(413, "payload_too_large", "单个上传超过 4 GB 的安全上限", request_id)
            return
        staging = ctx.paths.staging / ("upload_" + secrets.token_hex(8) + ".part")
        remaining = length
        try:
            with open(staging, "wb") as fh:
                while remaining > 0:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ValueError("上传中断：请求体比声明的短")
                    fh.write(chunk)
                    remaining -= len(chunk)
                fh.flush()
            job = ctx.ingest.enqueue_import(
                name, str(staging), target_document_id=replace_id or None,
                replace=bool(replace_id),
            )
        except Exception:
            try:
                staging.unlink()
            except OSError:
                pass
            raise
        self._json(202, {"job": job}, request_id)


def hashlib_sha256(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()
