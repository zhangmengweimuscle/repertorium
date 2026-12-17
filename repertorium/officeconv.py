from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .parser_common import ParseError
from .paths import DataPaths, resource_path
from .util import sha256_file


def _powershell() -> str:
    exe = shutil.which("powershell") or shutil.which("powershell.exe")
    if exe:
        return exe
    candidate = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                             "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    if os.path.isfile(candidate):
        return candidate
    raise ParseError("converter_unavailable", "找不到 Windows PowerShell，无法调用本机 WPS/Office 转换器")


def convert_to_ooxml(source_path: str, paths: DataPaths, source_format: str,
                     timeout: int = 150) -> tuple[str, str]:
    """Convert a legacy Word/Spreadsheet file to OOXML with installed WPS/Office.

    Returns (converted_path, converter_label). The source file is only read.
    """
    fmt = source_format.lower().lstrip(".")
    if fmt in ("doc", "wps"):
        kind, ext, label = "docx", ".docx", "local-word-converter"
    elif fmt in ("xls", "et"):
        kind, ext, label = "xlsx", ".xlsx", "local-spreadsheet-converter"
    else:
        raise ParseError("unsupported_format", "不是需要通过本地 Office 转换的旧格式")
    paths.office_cache.mkdir(parents=True, exist_ok=True)
    digest = sha256_file(source_path)
    target = paths.office_cache / (digest + ext)
    if target.is_file() and target.stat().st_size > 0:
        return str(target), label
    script = resource_path("tools", "convert_office.ps1")
    if not script.is_file():
        raise ParseError("converter_unavailable", "缺少本地转换脚本 tools/convert_office.ps1")
    fd, tmp = tempfile.mkstemp(prefix="conv-", suffix=ext, dir=str(paths.office_cache))
    os.close(fd)
    os.unlink(tmp)
    try:
        cmd = [
            _powershell(), "-NoProfile", "-NonInteractive", "-Sta", "-ExecutionPolicy", "Bypass",
            "-File", str(script), "-InputPath", os.path.abspath(source_path),
            "-OutputPath", tmp, "-Kind", kind,
        ]
        creationflags = 0x08000000 if os.name == "nt" else 0
        try:
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=timeout, creationflags=creationflags)
        except subprocess.TimeoutExpired as exc:
            raise ParseError("converter_timeout", "WPS/Office 转换超时；文件可能损坏、加密或转换器未响应") from exc
        except OSError as exc:
            raise ParseError("converter_unavailable", "无法启动本机 WPS/Office 转换器：" + str(exc)) from exc
        if proc.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
            raw = (proc.stderr or proc.stdout or b"").decode("utf-8", "replace").strip()
            raw = " ".join(raw.split())[:500]
            raise ParseError(
                "conversion_failed",
                "本机 WPS/Office 未能转换这个文件；请确认文件未加密、格式正确且转换器可用。" + ((" 原因：" + raw) if raw else ""),
            )
        os.replace(tmp, target)
        return str(target), label
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
