from __future__ import annotations

import os
import sys
import time
from pathlib import Path

APP_NAME = "Repertorium 分析台"
APP_ID = "Repertorium"
VERSION = "0.2.2"
API_VERSION = "v1"
CONTENT_CONTRACT = "1.0"
READING_SPEC = "1.0"
RELEASE = "2026.12.17.4"
SIZE_LIMIT = 10_000_000

PACKAGE_DIR = Path(__file__).resolve().parent


def resource_base() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS")) / "repertorium"
    return PACKAGE_DIR


def resource_path(*parts: str) -> Path:
    return resource_base().joinpath(*parts)


class DataPaths:
    """All mutable state lives under one data root, never inside the program."""

    def __init__(self, root: str | os.PathLike[str]):
        self.root = Path(root).resolve()
        self.db = self.root / "ingest.db"
        self.originals = self.root / "originals"
        self.assets = self.root / "assets"
        self.inbox = self.root / "inbox"
        self.cache = self.root / "cache"
        self.office_cache = self.cache / "office"
        self.staging = self.root / "staging"
        self.logs = self.root / "logs"
        self.selftest = self.root / "selftest"
        self.runtime_file = self.root / "runtime.json"
        self.ensure()

    def ensure(self) -> None:
        for directory in (
            self.root, self.originals, self.assets, self.inbox, self.cache,
            self.office_cache, self.staging, self.logs, self.selftest,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def as_dict(self) -> dict[str, str]:
        return {
            "root": str(self.root),
            "inbox": str(self.inbox),
            "originals": str(self.originals),
            "logs": str(self.logs),
            "db": str(self.db),
        }


def default_data_root(explicit: str = "") -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = (os.environ.get("REPERTORIUM_DATA_DIR") or os.environ.get("INGESTARIUM_DATA_DIR") or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return (Path(sys.executable).resolve().parent / "repertorium-data").resolve()
    return (Path.cwd() / "repertorium-data").resolve()


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())


def now_stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.localtime())
