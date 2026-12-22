from __future__ import annotations

import argparse
import ctypes
import http.client
import json
import logging
import logging.handlers
import os
import secrets
import shutil
import subprocess
import sys
import time
import webbrowser
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from .paths import (
    API_VERSION, APP_ID, APP_NAME, CONTENT_CONTRACT, DataPaths, READING_SPEC, RELEASE, VERSION,
    default_data_root, now_iso, resource_path,
)
from .util import atomic_write_json, read_json

LOG = logging.getLogger("repertorium")
BASE_PORT = 7790


def setup_logging(paths: DataPaths) -> None:
    LOG.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        fh = logging.handlers.RotatingFileHandler(
            os.path.join(paths.logs, "app.log"), maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        fh.setFormatter(fmt)
        LOG.addHandler(fh)
    except OSError:
        pass
    if sys.stderr is not None:
        ch = logging.StreamHandler()
        ch.setFormatter(fmt)
        LOG.addHandler(ch)


def restrict_acl(path: Path, directory: bool = False) -> None:
    if os.name != "nt":
        return
    user = os.environ.get("USERNAME") or ""
    icacls = shutil.which("icacls")
    if not user or not icacls:
        return
    grant = user + (":(OI)(CI)F" if directory else ":F")
    try:
        subprocess.run([icacls, str(path), "/inheritance:r", "/grant:r", grant],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False)
    except Exception:
        LOG.debug("unable to restrict ACL", exc_info=True)


def runtime_info(port: int, token: str, data_paths: DataPaths) -> dict[str, Any]:
    return {
        "runtime_spec": "1",
        "app_id": APP_ID, "app": APP_NAME, "version": VERSION, "release": RELEASE,
        "api_version": API_VERSION, "api_base": "http://127.0.0.1:%d/api/v1" % port,
        "origin": "http://127.0.0.1:%d" % port, "port": port, "pid": os.getpid(),
        "started_at": now_iso(), "token": token, "auth": "X-Token",
        "reading_spec": READING_SPEC, "content_contract": CONTENT_CONTRACT,
        "data_dir": str(data_paths.root),
    }


def health_probe(port: int, timeout: float = 0.8) -> bool:
    try:
        conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=timeout)
        conn.request("GET", "/api/v1/health")
        resp = conn.getresponse()
        data = resp.read()
        if resp.status != 200:
            return False
        payload = json.loads(data.decode("utf-8"))
        return payload.get("app_id") == APP_ID and payload.get("ok") is True
    except Exception:
        return False


def request_quit(port: int, token: str) -> bool:
    try:
        conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=2)
        conn.request("POST", "/api/admin/quit", body=b"{}",
                     headers={"X-Token": token, "Content-Type": "application/json"})
        resp = conn.getresponse()
        resp.read()
        return resp.status == 200
    except Exception:
        return False


def instance_registry_file() -> Path:
    """Per-user list of runtime descriptors, used only for launcher reuse.

    It stores runtime file paths, not tokens. Tokens stay in each data dir's
    access-restricted runtime.json and are re-read after every health probe.
    """
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "Repertorium" / "instances.json"


def _registry_entries() -> list[str]:
    data = read_json(instance_registry_file(), {})
    entries = data.get("instances") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return []
    return [s for s in entries if isinstance(s, str) and s.strip()][:64]


def _write_registry(entries: list[str]) -> None:
    try:
        registry = instance_registry_file()
        registry.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(registry, {"schema_version": 1, "instances": entries})
    except OSError:
        LOG.debug("unable to update the launcher instance registry", exc_info=True)


def register_instance(runtime_file: Path) -> None:
    path = str(runtime_file.resolve())
    entries = [s for s in _registry_entries() if s != path]
    entries.append(path)
    _write_registry(entries[-32:])


def unregister_instance(runtime_file: Path) -> None:
    path = str(runtime_file.resolve())
    entries = _registry_entries()
    kept = [s for s in entries if s != path]
    if kept != entries:
        _write_registry(kept)


def find_registered_instance(exclude_runtime: str) -> dict[str, Any] | None:
    """Return a healthy running instance from the per-user launcher registry."""
    excluded = str(Path(exclude_runtime).resolve())
    entries = _registry_entries()
    if not entries:
        return None
    alive: set[str] = set()
    found: dict[str, Any] | None = None
    for raw in reversed(entries):
        runtime_file = Path(raw)
        runtime = read_json(runtime_file, {}) if runtime_file.is_file() else {}
        port = 0
        try:
            port = int(runtime.get("port") or 0) if isinstance(runtime, dict) else 0
        except (TypeError, ValueError):
            port = 0
        if port and health_probe(port):
            alive.add(raw)
            if found is None and raw != excluded:
                found = runtime
    kept = [s for s in entries if s == excluded or s in alive]
    if kept != entries:
        _write_registry(kept)
    return found


def find_browser() -> str | None:
    candidates = [
        os.path.join(os.environ.get("ProgramFiles", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("ProgramFiles", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return shutil.which("chrome") or shutil.which("msedge")


def open_window(url: str) -> bool:
    browser = find_browser()
    if browser:
        try:
            subprocess.Popen([browser, "--app=" + url, "--window-size=1380,920", "--window-position=100,50"],
                             close_fds=True)
            return True
        except OSError:
            LOG.exception("browser launch failed")
    try:
        webbrowser.open(url)
        return True
    except Exception:
        LOG.exception("webbrowser launch failed")
        return False


def message_box(text: str, title: str) -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)
    except Exception:
        pass


def windows_polish() -> None:
    if os.name != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Repertorium.AnalysisDesk.1")
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog=APP_ID, description="Repertorium 分析台：本地资料的离线分析、入库、检索与只读查询服务")
    ap.add_argument("--port", type=int, default=0, help="首选本机端口（默认 7790，端口被占时自动向后查找）")
    ap.add_argument("--data-dir", default="", help="数据目录（默认：程序旁的 repertorium-data）")
    ap.add_argument("--no-browser", action="store_true", help="不自动打开界面")
    ap.add_argument("--quit", action="store_true", help="请求已运行的本实例退出")
    ap.add_argument("--selftest", action="store_true", help="在当前数据目录运行自检并打印报告后退出")
    ap.add_argument("--version", action="store_true", help="显示版本")
    return ap


def _print_selftest(paths: DataPaths) -> int:
    from .selftest import report_to_markdown, run_selftest
    report = run_selftest(paths)
    try:
        atomic_write_json(paths.selftest / "last_report.json", report)
        (paths.selftest / "last_report.md").write_text(report_to_markdown(report), encoding="utf-8", newline="\n")
    except OSError:
        pass
    print(report_to_markdown(report))
    return 0 if report.get("overall") != "red" else 2


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.version:
        print("%s %s (%s)" % (APP_ID, VERSION, RELEASE))
        return 0
    data_root = default_data_root(args.data_dir)
    windows_polish()
    # Preflight without creating the default data dir: reusing an instance (or
    # quitting one) must not leave an empty repertorium-data folder behind.
    runtime_file = Path(data_root) / "runtime.json"
    old = read_json(runtime_file, {}) if runtime_file.is_file() else {}
    if old and isinstance(old, dict) and old.get("port"):
        if health_probe(int(old["port"])):
            if args.quit:
                request_quit(int(old["port"]), str(old.get("token") or ""))
                return 0
            if not args.no_browser and not args.selftest:
                url = "http://127.0.0.1:%s/#t=%s" % (old["port"], quote(str(old.get("token") or ""), safe=""))
                open_window(url)
            return 0
        try:
            runtime_file.unlink()
        except OSError:
            pass
    if args.quit:
        return 0
    if args.selftest:
        paths = DataPaths(data_root)
        setup_logging(paths)
        restrict_acl(paths.root, directory=True)
        return _print_selftest(paths)
    if not args.data_dir:
        # Double-clicking Repertorium.exe (no explicit data dir) should reuse
        # whichever instance is already serving the user, including one that
        # Tabularium auto-started with a custom --data-dir.
        other = find_registered_instance(str(runtime_file))
        if other:
            if not args.no_browser:
                url = "http://127.0.0.1:%s/#t=%s" % (other.get("port"), quote(str(other.get("token") or ""), safe=""))
                open_window(url)
            return 0

    paths = DataPaths(data_root)
    setup_logging(paths)
    # Runtime descriptor and token are readable only by the current Windows user.
    restrict_acl(paths.root, directory=True)

    from .server import AppContext, Handler, IngestHTTPServer
    token = secrets.token_urlsafe(32)
    ctx = AppContext(paths, token, port=0, start_worker=True)

    class AppHandler(Handler):
        pass
    AppHandler.ctx = ctx
    preferred = args.port or BASE_PORT
    server: IngestHTTPServer | None = None
    last_error: Exception | None = None
    for candidate in range(preferred, preferred + 40):
        try:
            server = IngestHTTPServer(("127.0.0.1", candidate), AppHandler)
            server.ctx = ctx
            break
        except OSError as exc:
            last_error = exc
    if server is None:
        LOG.error("no free local port starting at %s: %s", preferred, last_error)
        message_box("Repertorium 无法启动：本机端口被占用。\n请关闭占用端口的程序后重试。", "Repertorium")
        ctx.ingest.shutdown()
        return 1
    ctx.port = int(server.server_address[1])
    runtime = runtime_info(ctx.port, token, paths)
    atomic_write_json(paths.runtime_file, runtime)
    restrict_acl(paths.runtime_file, directory=False)
    register_instance(paths.runtime_file)
    LOG.info("Repertorium %s (%s) listening on 127.0.0.1:%s", VERSION, RELEASE, ctx.port)
    url = "http://127.0.0.1:%d/#t=%s" % (ctx.port, quote(token, safe=""))
    if not args.no_browser:
        if not open_window(url):
            message_box("Repertorium 已在后台启动，但未能自动打开窗口。\n请手动在 Chrome/Edge 打开：\n" + url, "Repertorium 启动提示")
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        LOG.info("interrupted")
    finally:
        try:
            server.server_close()
        except Exception:
            pass
        try:
            ctx.ingest.shutdown()
        except Exception:
            pass
        try:
            current = read_json(paths.runtime_file, {}) or {}
            if current.get("pid") == os.getpid() and current.get("token") == token:
                paths.runtime_file.unlink()
        except OSError:
            pass
        unregister_instance(paths.runtime_file)
        LOG.info("Repertorium stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
