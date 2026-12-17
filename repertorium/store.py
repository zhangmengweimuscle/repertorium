from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

from .paths import DataPaths, now_iso
from .util import compact_json, make_snippet, normalize_search_text, split_terms


class VersionRemoved(Exception):
    pass


class NotFound(Exception):
    pass


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS documents (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  source_name TEXT NOT NULL DEFAULT '',
  format TEXT NOT NULL DEFAULT '',
  source_rel_path TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  latest_version_id TEXT,
  archived_at TEXT,
  removed_at TEXT
);
CREATE TABLE IF NOT EXISTS versions (
  id TEXT PRIMARY KEY,
  document_id TEXT NOT NULL REFERENCES documents(id),
  content_sha256 TEXT NOT NULL,
  source_format TEXT NOT NULL DEFAULT '',
  actual_format TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0,
  stored_original TEXT NOT NULL DEFAULT '',
  original_name TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'ready',
  warnings_json TEXT NOT NULL DEFAULT '[]',
  converter TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  completed_at TEXT NOT NULL,
  content_json TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  stats_json TEXT NOT NULL DEFAULT '{}',
  meta_json TEXT NOT NULL DEFAULT '{}',
  UNIQUE(document_id, content_sha256)
);
CREATE INDEX IF NOT EXISTS idx_versions_doc ON versions(document_id);
CREATE TABLE IF NOT EXISTS tables (
  id TEXT PRIMARY KEY,
  document_id TEXT NOT NULL,
  version_id TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  name TEXT NOT NULL,
  kind TEXT NOT NULL,
  caption TEXT NOT NULL DEFAULT '',
  row_count INTEGER NOT NULL DEFAULT 0,
  col_count INTEGER NOT NULL DEFAULT 0,
  origin_row INTEGER NOT NULL DEFAULT 1,
  origin_col INTEGER NOT NULL DEFAULT 1,
  hidden INTEGER NOT NULL DEFAULT 0,
  headers_json TEXT NOT NULL DEFAULT '[]',
  columns_json TEXT NOT NULL DEFAULT '[]',
  merges_json TEXT NOT NULL DEFAULT '[]',
  warnings_json TEXT NOT NULL DEFAULT '[]',
  meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_tables_version ON tables(version_id, ordinal);
CREATE TABLE IF NOT EXISTS table_rows (
  table_id TEXT NOT NULL,
  row_index INTEGER NOT NULL,
  original_row INTEGER NOT NULL,
  cells_json TEXT NOT NULL,
  PRIMARY KEY (table_id, row_index)
);
CREATE TABLE IF NOT EXISTS search_segments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  document_id TEXT NOT NULL,
  version_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  label TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL,
  text_norm TEXT NOT NULL,
  locator_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_search_doc ON search_segments(version_id, document_id);
CREATE INDEX IF NOT EXISTS idx_search_kind ON search_segments(version_id, kind);
CREATE TABLE IF NOT EXISTS assets (
  id TEXT PRIMARY KEY,
  media_type TEXT NOT NULL,
  size INTEGER NOT NULL,
  sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL DEFAULT 'import',
  filename TEXT NOT NULL DEFAULT '',
  staging_path TEXT NOT NULL DEFAULT '',
  payload_json TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'queued',
  progress INTEGER NOT NULL DEFAULT 0,
  message TEXT NOT NULL DEFAULT '',
  error_code TEXT NOT NULL DEFAULT '',
  error_detail TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  result_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at);
"""


class Store:
    def __init__(self, paths: DataPaths):
        self.paths = paths
        self.db_path = str(paths.db)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def _init(self) -> None:
        conn = self._connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(SCHEMA)
            conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('schema_version','1')")
            conn.commit()
        finally:
            conn.close()

    def meta_get(self, key: str, default: str = "") -> str:
        with self.read() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def meta_set(self, key: str, value: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )

    # ------------------------------------------------------------------ jobs
    def create_job(self, job_id: str, kind: str, filename: str, staging_path: str,
                   payload: dict[str, Any], message: str = "排队中") -> None:
        now = now_iso()
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO jobs(id,kind,filename,staging_path,payload_json,status,progress,message,created_at,updated_at)"
                " VALUES(?,?,?,?,?,'queued',0,?,?,?)",
                (job_id, kind, filename, staging_path, compact_json(payload), message, now, now),
            )

    def update_job(self, job_id: str, **fields: Any) -> None:
        if not fields:
            return
        allowed = {"status", "progress", "message", "error_code", "error_detail", "result_json", "staging_path"}
        pairs: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                raise ValueError("unknown job field " + key)
            if key == "result_json" and not isinstance(value, str):
                value = compact_json(value)
            pairs.append(key + "=?")
            values.append(value)
        pairs.append("updated_at=?")
        values.append(now_iso())
        values.append(job_id)
        with self.tx() as conn:
            conn.execute("UPDATE jobs SET " + ",".join(pairs) + " WHERE id=?", values)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return self._job_row(row) if row else None

    def list_jobs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute("SELECT * FROM jobs ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)).fetchall()
            return [self._job_row(row) for row in rows]

    @staticmethod
    def _job_row(row: sqlite3.Row) -> dict[str, Any]:
        obj = dict(row)
        for key in ("payload_json", "result_json"):
            try:
                obj[key[:-5]] = json.loads(obj.get(key) or "{}")
            except ValueError:
                obj[key[:-5]] = {}
            obj.pop(key, None)
        return obj

    def recover_jobs(self) -> int:
        now = now_iso()
        with self.tx() as conn:
            cur = conn.execute(
                "UPDATE jobs SET status='failed', error_code='interrupted', "
                "error_detail='应用上次退出时任务尚未完成，请重试', message='已中断', updated_at=? "
                "WHERE status IN ('queued','converting','indexing','cancelling')",
                (now,),
            )
            return int(cur.rowcount or 0)

    # ------------------------------------------------------------- documents
    def find_by_sha(self, sha256: str, include_removed: bool = False) -> dict[str, Any] | None:
        sql = (
            "SELECT v.id AS version_id, v.document_id, d.title, d.removed_at "
            "FROM versions v JOIN documents d ON d.id=v.document_id "
            "WHERE v.content_sha256=?"
        )
        if not include_removed:
            sql += " AND d.removed_at IS NULL AND d.archived_at IS NULL"
        sql += " ORDER BY d.updated_at DESC LIMIT 1"
        with self.read() as conn:
            row = conn.execute(sql, (sha256,)).fetchone()
            return dict(row) if row else None

    def find_doc_by_source(self, rel_path: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute(
                "SELECT * FROM documents WHERE source_rel_path=? AND removed_at IS NULL AND archived_at IS NULL LIMIT 1",
                (rel_path,),
            ).fetchone()
            return dict(row) if row else None

    def find_doc_by_source_target(self, rel_path: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute(
                "SELECT d.id AS document_id, d.latest_version_id AS version_id, d.title, v.completed_at, v.status "
                "FROM documents d JOIN versions v ON v.id=d.latest_version_id "
                "WHERE d.source_rel_path=? AND d.removed_at IS NULL AND d.archived_at IS NULL "
                "AND v.status IN ('ready','partial') LIMIT 1",
                (rel_path,),
            ).fetchone()
            return dict(row) if row else None

    def get_doc(self, doc_id: str, include_removed: bool = False) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
            if not row:
                return None
            obj = dict(row)
            if obj.get("removed_at") and not include_removed:
                return obj
            return obj

    def create_document(self, doc_id: str, title: str, source_name: str, fmt: str,
                        source_rel_path: str | None, now: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO documents(id,title,source_name,format,source_rel_path,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                (doc_id, title, source_name, fmt, source_rel_path, now, now),
            )

    def publish_version(self, doc_id: str | None, version_id: str, *, title: str, source_name: str,
                        format: str, actual_format: str, source_rel_path: str | None, content_sha256: str,
                        size: int, stored_original: str, original_name: str, status: str,
                        warnings: list[dict[str, Any]], converter: str, content: dict[str, Any],
                        content_hash: str, stats: dict[str, Any], meta: dict[str, Any],
                        tables: list[dict[str, Any]], assets: list[dict[str, Any]],
                        segments: list[dict[str, Any]], rebuild_version_id: str | None = None) -> dict[str, Any]:
        now = now_iso()
        with self.tx() as conn:
            if rebuild_version_id:
                old = conn.execute("SELECT * FROM versions WHERE id=?", (rebuild_version_id,)).fetchone()
                if not old:
                    raise NotFound("版本不存在")
                doc_id = str(old["document_id"])
                version_id = rebuild_version_id
                conn.execute(
                    "UPDATE versions SET source_format=?, actual_format=?, status=?, warnings_json=?, converter=?, "
                    "completed_at=?, content_json=?, content_hash=?, stats_json=?, meta_json=?, "
                    "original_name=?, stored_original=?, size=? WHERE id=?",
                    (
                        format, actual_format, status, compact_json(warnings), converter, now,
                        compact_json(content), content_hash, compact_json(stats), compact_json(meta),
                        original_name, stored_original, size, version_id,
                    ),
                )
                conn.execute("DELETE FROM table_rows WHERE table_id IN (SELECT id FROM tables WHERE version_id=?)", (version_id,))
                conn.execute("DELETE FROM tables WHERE version_id=?", (version_id,))
                conn.execute("DELETE FROM search_segments WHERE version_id=?", (version_id,))
            else:
                if not doc_id:
                    raise ValueError("new version needs doc_id")
                exists = conn.execute("SELECT id FROM documents WHERE id=?", (doc_id,)).fetchone()
                if not exists:
                    conn.execute(
                        "INSERT INTO documents(id,title,source_name,format,source_rel_path,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                        (doc_id, title, source_name, format, source_rel_path, now, now),
                    )
                else:
                    conn.execute(
                        "UPDATE documents SET title=?, source_name=?, format=?, source_rel_path=?, updated_at=? WHERE id=?",
                        (title, source_name, format, source_rel_path, now, doc_id),
                    )
                conn.execute(
                    "INSERT INTO versions(id,document_id,content_sha256,source_format,actual_format,size,stored_original,"
                    "original_name,status,warnings_json,converter,created_at,completed_at,content_json,content_hash,"
                    "stats_json,meta_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        version_id, doc_id, content_sha256, format, actual_format, size, stored_original,
                        original_name, status, compact_json(warnings), converter, now, now,
                        compact_json(content), content_hash, compact_json(stats), compact_json(meta),
                    ),
                )
                conn.execute(
                    "UPDATE documents SET latest_version_id=?, title=?, source_name=?, format=?, updated_at=? WHERE id=?",
                    (version_id, title, source_name, format, now, doc_id),
                )

            for asset in assets:
                conn.execute(
                    "INSERT INTO assets(id,media_type,size,sha256) VALUES(?,?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET media_type=excluded.media_type,size=excluded.size,sha256=excluded.sha256",
                    (asset["id"], asset["media_type"], asset["size"], asset["sha256"]),
                )
            for ordinal, tbl in enumerate(tables):
                conn.execute(
                    "INSERT INTO tables(id,document_id,version_id,ordinal,name,kind,caption,row_count,col_count,"
                    "origin_row,origin_col,hidden,headers_json,columns_json,merges_json,warnings_json,meta_json) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        tbl["id"], doc_id, version_id, ordinal, tbl["name"], tbl["kind"],
                        tbl.get("caption", ""), int(tbl["row_count"]), int(tbl["col_count"]),
                        int(tbl.get("origin_row", 1)), int(tbl.get("origin_col", 1)),
                        1 if tbl.get("hidden") else 0, compact_json(tbl.get("headers", [])),
                        compact_json(tbl.get("columns", [])), compact_json(tbl.get("merges", [])),
                        compact_json(tbl.get("warnings", [])), compact_json(tbl.get("meta", {})),
                    ),
                )
                conn.executemany(
                    "INSERT INTO table_rows(table_id,row_index,original_row,cells_json) VALUES(?,?,?,?)",
                    [
                        (tbl["id"], int(row["row_index"]), int(row["original_row"]), compact_json(row["cells"]))
                        for row in tbl["rows"]
                    ],
                )
            conn.executemany(
                "INSERT INTO search_segments(document_id,version_id,kind,label,text,text_norm,locator_json) VALUES(?,?,?,?,?,?,?)",
                [
                    (
                        doc_id, version_id, seg["kind"], seg.get("label", ""), seg["text"],
                        normalize_search_text(seg["text"]), compact_json(seg.get("locator", {})),
                    )
                    for seg in segments
                ],
            )
            return {"document_id": doc_id, "version_id": version_id, "completed_at": now}

    def set_archived(self, doc_id: str, archived: bool) -> bool:
        with self.tx() as conn:
            row = conn.execute("SELECT id FROM documents WHERE id=? AND removed_at IS NULL", (doc_id,)).fetchone()
            if not row:
                return False
            conn.execute("UPDATE documents SET archived_at=?, updated_at=? WHERE id=?",
                         (now_iso() if archived else None, now_iso(), doc_id))
            return True

    def remove_document(self, doc_id: str) -> bool:
        with self.tx() as conn:
            row = conn.execute("SELECT id FROM documents WHERE id=? AND removed_at IS NULL", (doc_id,)).fetchone()
            if not row:
                return False
            now = now_iso()
            conn.execute("UPDATE documents SET removed_at=?, updated_at=? WHERE id=?", (now, now, doc_id))
            return True

    def restore_document(self, doc_id: str) -> bool:
        with self.tx() as conn:
            row = conn.execute("SELECT id FROM documents WHERE id=? AND removed_at IS NOT NULL", (doc_id,)).fetchone()
            if not row:
                return False
            conn.execute("UPDATE documents SET removed_at=NULL, updated_at=? WHERE id=?", (now_iso(), doc_id))
            return True

    @staticmethod
    def _version_brief(row: sqlite3.Row) -> dict[str, Any]:
        obj = dict(row)
        for key in ("warnings_json", "stats_json", "meta_json"):
            try:
                obj[key[:-5]] = json.loads(obj.get(key) or "null")
            except ValueError:
                obj[key[:-5]] = [] if key == "warnings_json" else {}
            obj.pop(key, None)
        # never expose stored filesystem path or content/meta internals in briefs
        for key in ("stored_original", "content_json", "content_hash"):
            obj.pop(key, None)
        return obj

    def _doc_with_latest(self, conn: sqlite3.Connection, doc_row: sqlite3.Row) -> dict[str, Any]:
        doc = dict(doc_row)
        vid = doc.get("latest_version_id")
        if vid:
            row = conn.execute("SELECT * FROM versions WHERE id=?", (vid,)).fetchone()
            doc["latest"] = self._version_brief(row) if row else None
        else:
            doc["latest"] = None
        return doc

    def get_doc_detail(self, doc_id: str, include_archived: bool = False,
                       include_removed: bool = False) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
            if not row:
                return None
            doc = dict(row)
            if doc.get("removed_at") and not include_removed:
                raise VersionRemoved("文档已移除")
            if doc.get("archived_at") and not include_archived:
                raise NotFound("文档不存在")
            out = self._doc_with_latest(conn, row)
            versions = conn.execute(
                "SELECT * FROM versions WHERE document_id=? ORDER BY completed_at DESC, id DESC", (doc_id,)
            ).fetchall()
            out["versions"] = [self._version_brief(v) for v in versions]
            return out

    def get_version(self, version_id: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute("SELECT * FROM versions WHERE id=?", (version_id,)).fetchone()
            if not row:
                return None
            obj = dict(row)
            for key in ("warnings_json", "stats_json", "meta_json", "content_json"):
                try:
                    obj[key[:-5]] = json.loads(obj.get(key) or "null")
                except ValueError:
                    obj[key[:-5]] = [] if key == "warnings_json" else {}
            return obj

    def resolve_version(self, doc_id: str, version_param: str | None = None,
                        include_archived: bool = False, include_removed: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
        doc = self.get_doc_detail(doc_id, include_archived=include_archived, include_removed=include_removed)
        if not doc:
            raise NotFound("文档不存在")
        version_id = version_param or doc.get("latest_version_id")
        if not version_id:
            raise NotFound("版本不存在")
        if version_param and not any(v["id"] == version_param for v in doc.get("versions", [])):
            raise NotFound("版本不存在")
        version = self.get_version(version_id)
        if not version or version["document_id"] != doc_id:
            raise NotFound("版本不存在")
        return doc, version

    def list_catalog(self, *, offset: int = 0, limit: int = 20, fmt: str | None = None,
                     status: str | None = None, include_archived: bool = False,
                     include_removed: bool = False, admin: bool = False) -> tuple[list[dict[str, Any]], int]:
        where = ["1=1"]
        params: list[Any] = []
        if not include_removed:
            where.append("d.removed_at IS NULL")
        if not include_archived:
            where.append("d.archived_at IS NULL")
        if fmt:
            where.append("d.format=?")
            params.append(fmt)
        if status:
            where.append("v.status=?")
            params.append(status)
        base = " FROM documents d JOIN versions v ON v.id=d.latest_version_id WHERE " + " AND ".join(where)
        with self.read() as conn:
            total = int(conn.execute("SELECT COUNT(*) " + base, params).fetchone()[0])
            rows = conn.execute(
                "SELECT d.*, v.id AS v_id, v.content_sha256, v.source_format, v.actual_format, v.size, "
                "v.original_name, v.status AS v_status, v.warnings_json, v.converter, v.created_at AS v_created_at, "
                "v.completed_at AS v_completed_at, v.stats_json, v.meta_json, v.content_hash "
                + base + " ORDER BY d.updated_at DESC, d.id DESC LIMIT ? OFFSET ?",
                params + [limit, offset],
            ).fetchall()
            items: list[dict[str, Any]] = []
            for row in rows:
                obj = dict(row)
                latest = {
                    "id": obj.pop("v_id"),
                    "content_sha256": obj.pop("content_sha256"),
                    "source_format": obj.pop("source_format"),
                    "actual_format": obj.pop("actual_format"),
                    "size": obj.pop("size"),
                    "original_name": obj.pop("original_name"),
                    "status": obj.pop("v_status"),
                    "converter": obj.pop("converter"),
                    "created_at": obj.pop("v_created_at"),
                    "completed_at": obj.pop("v_completed_at"),
                    "content_hash": obj.pop("content_hash"),
                }
                for key in ("warnings_json", "stats_json", "meta_json"):
                    latest[key[:-5]] = json.loads(obj.pop(key) or ("[]" if key == "warnings_json" else "{}"))
                obj["latest"] = latest
                items.append(obj)
            return items, total

    # ---------------------------------------------------------------- tables
    @staticmethod
    def _table_meta(row: sqlite3.Row) -> dict[str, Any]:
        obj = dict(row)
        for key in ("headers_json", "columns_json", "merges_json", "warnings_json", "meta_json"):
            name = key[:-5]
            try:
                obj[name] = json.loads(obj.pop(key) or "null")
            except ValueError:
                obj[name] = {} if name == "meta" else []
            if obj.get(name) is None:
                obj[name] = {} if name == "meta" else []
        obj["hidden"] = bool(obj.get("hidden"))
        return obj

    def list_tables(self, version_id: str) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute("SELECT * FROM tables WHERE version_id=? ORDER BY ordinal", (version_id,)).fetchall()
            return [self._table_meta(row) for row in rows]

    def get_table(self, table_id: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute("SELECT * FROM tables WHERE id=?", (table_id,)).fetchone()
            return self._table_meta(row) if row else None

    def child_tables(self, parent_table_id: str) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute("SELECT * FROM tables WHERE json_extract(meta_json,'$.parent_table_id')=? ORDER BY ordinal",
                                (parent_table_id,)).fetchall()
            return [self._table_meta(row) for row in rows]

    def count_rows(self, table_id: str) -> int:
        with self.read() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM table_rows WHERE table_id=?", (table_id,)).fetchone()[0])

    def get_rows(self, table_id: str, offset: int = 0, limit: int = 100) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute(
                "SELECT row_index,original_row,cells_json FROM table_rows WHERE table_id=? ORDER BY row_index LIMIT ? OFFSET ?",
                (table_id, limit, offset),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                try:
                    cells = json.loads(row["cells_json"])
                except ValueError:
                    cells = []
                out.append({"row_index": row["row_index"], "original_row": row["original_row"], "cells": cells})
            return out

    def iter_rows(self, table_id: str) -> Iterator[dict[str, Any]]:
        conn = self._connect()
        try:
            cur = conn.execute(
                "SELECT row_index,original_row,cells_json FROM table_rows WHERE table_id=? ORDER BY row_index",
                (table_id,),
            )
            for row in cur:
                yield {"row_index": row["row_index"], "original_row": row["original_row"], "cells": json.loads(row["cells_json"])}
        finally:
            conn.close()

    # ---------------------------------------------------------------- assets
    def asset_meta(self, asset_id: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
            return dict(row) if row else None

    def asset_is_active(self, asset_id: str) -> bool:
        with self.read() as conn:
            row = conn.execute(
                "SELECT 1 FROM versions v JOIN documents d ON d.id=v.document_id "
                "WHERE d.removed_at IS NULL AND d.archived_at IS NULL AND instr(v.content_json, ?)>0 LIMIT 1",
                (asset_id,),
            ).fetchone()
            return row is not None

    def summary_counts(self) -> dict[str, Any]:
        with self.read() as conn:
            docs = conn.execute(
                "SELECT COUNT(*) FROM documents WHERE removed_at IS NULL AND archived_at IS NULL"
            ).fetchone()[0]
            archived = conn.execute(
                "SELECT COUNT(*) FROM documents WHERE removed_at IS NULL AND archived_at IS NOT NULL"
            ).fetchone()[0]
            by_status = {r["status"]: int(r["n"]) for r in conn.execute(
                "SELECT v.status, COUNT(*) AS n FROM documents d JOIN versions v ON v.id=d.latest_version_id "
                "WHERE d.removed_at IS NULL AND d.archived_at IS NULL GROUP BY v.status"
            ).fetchall()}
            jobs_active = conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status IN ('queued','converting','indexing','cancelling')"
            ).fetchone()[0]
            jobs_failed = conn.execute("SELECT COUNT(*) FROM jobs WHERE status='failed'").fetchone()[0]
            return {"documents": int(docs), "archived": int(archived), "by_status": by_status,
                    "jobs_active": int(jobs_active), "jobs_failed": int(jobs_failed)}

    # ---------------------------------------------------------------- search
    def search(self, query: str, *, offset: int = 0, limit: int = 20, fmt: str | None = None,
               status: str | None = None) -> tuple[list[dict[str, Any]], int]:
        terms = split_terms(query)
        if not terms:
            raise ValueError("搜索内容不能为空")
        where = [
            "d.latest_version_id=s.version_id", "d.removed_at IS NULL", "d.archived_at IS NULL",
            "v.status IN ('ready','partial')",
        ]
        params: list[Any] = []
        if fmt:
            where.append("d.format=?")
            params.append(fmt)
        if status:
            where.append("v.status=?")
            params.append(status)
        # Match documents in one pass. Correlated EXISTS subqueries rescan every
        # segment per outer row and become quadratic on 100k-row tables.
        having_parts: list[str] = []
        for term in terms:
            having_parts.append("MAX(instr(s.text_norm,?)>0)=1")
            params.append(term)
        base_where = " AND ".join(where)
        matched = (
            "SELECT s.document_id,s.version_id FROM search_segments s "
            "JOIN documents d ON d.id=s.document_id JOIN versions v ON v.id=s.version_id "
            "WHERE " + base_where + " GROUP BY s.document_id,s.version_id "
            "HAVING " + " AND ".join(having_parts)
        )
        # The document-level HAVING clause has already required every term to
        # occur somewhere in the version. A hit is any segment containing at
        # least one requested term, even when the terms live in different blocks.
        hit_where = " OR ".join("instr(s.text_norm,?)>0" for _ in terms)
        from_sql = (
            " FROM search_segments s JOIN (" + matched + ") m "
            "ON m.document_id=s.document_id AND m.version_id=s.version_id "
            "JOIN documents d ON d.id=s.document_id JOIN versions v ON v.id=s.version_id "
            "WHERE (" + hit_where + ")"
        )
        hit_params = params + terms
        with self.read() as conn:
            total = int(conn.execute("SELECT COUNT(*) " + from_sql, hit_params).fetchone()[0])
            rows = conn.execute(
                "SELECT s.*, d.title AS doc_title, d.format AS doc_format, d.updated_at AS doc_updated, "
                "v.status AS version_status, v.warnings_json AS warnings_json, d.source_name AS source_name "
                + from_sql +
                " ORDER BY CASE s.kind WHEN 'heading' THEN 0 WHEN 'table_header' THEN 1 "
                "WHEN 'table_row' THEN 2 ELSE 3 END, d.updated_at DESC, s.id ASC LIMIT ? OFFSET ?",
                hit_params + [limit, offset],
            ).fetchall()
            hits: list[dict[str, Any]] = []
            for row in rows:
                try:
                    locator = json.loads(row["locator_json"])
                except ValueError:
                    locator = {}
                try:
                    warning_count = len(json.loads(row["warnings_json"] or "[]"))
                except ValueError:
                    warning_count = 0
                hits.append({
                    "document_id": row["document_id"],
                    "version_id": row["version_id"],
                    "title": row["doc_title"],
                    "format": row["doc_format"],
                    "status": row["version_status"],
                    "warnings_count": warning_count,
                    "updated_at": row["doc_updated"],
                    "kind": row["kind"],
                    "label": row["label"],
                    "locator": locator,
                    "snippet": make_snippet(row["text"], terms),
                    "matched_terms": [t for t in terms if t in row["text_norm"]],
                })
            return hits, total

    def search_grouped(self, query: str, *, offset: int = 0, limit: int = 20,
                       per_document: int = 5, fmt: str | None = None,
                       status: str | None = None) -> tuple[list[dict[str, Any]], int]:
        """Search and aggregate matches by file for the reading client.

        Pagination is by document group, not by individual snippet. Each group
        carries the total match count and a bounded, useful preview of its
        matches; Tabularium renders a file as one item with indented child
        sections instead of a flat list of hits.
        """
        terms = split_terms(query)
        if not terms:
            raise ValueError("搜索内容不能为空")
        where = [
            "d.latest_version_id=s.version_id", "d.removed_at IS NULL", "d.archived_at IS NULL",
            "v.status IN ('ready','partial')",
        ]
        params: list[Any] = []
        if fmt:
            where.append("d.format=?")
            params.append(fmt)
        if status:
            where.append("v.status=?")
            params.append(status)
        having_parts: list[str] = []
        for term in terms:
            having_parts.append("MAX(instr(s.text_norm,?)>0)=1")
            params.append(term)
        base_where = " AND ".join(where)
        matched = (
            "SELECT s.document_id,s.version_id FROM search_segments s "
            "JOIN documents d ON d.id=s.document_id JOIN versions v ON v.id=s.version_id "
            "WHERE " + base_where + " GROUP BY s.document_id,s.version_id "
            "HAVING " + " AND ".join(having_parts)
        )
        or_where = " OR ".join("instr(s.text_norm,?)>0" for _ in terms)
        with self.read() as conn:
            total_docs = int(conn.execute("SELECT COUNT(*) FROM (" + matched + ")", params).fetchone()[0])
            group_rows = conn.execute(
                "SELECT m.document_id,m.version_id,d.title,d.source_name,d.format,d.updated_at,"
                "v.status,v.warnings_json FROM (" + matched + ") m "
                "JOIN documents d ON d.id=m.document_id JOIN versions v ON v.id=m.version_id "
                "ORDER BY d.updated_at DESC,d.id DESC LIMIT ? OFFSET ?",
                params + [limit, offset],
            ).fetchall()
            groups: list[dict[str, Any]] = []
            for gr in group_rows:
                seg_params = [gr["document_id"], gr["version_id"]] + terms
                match_count = int(conn.execute(
                    "SELECT COUNT(*) FROM search_segments s WHERE s.document_id=? AND s.version_id=? "
                    "AND (" + or_where + ")", seg_params,
                ).fetchone()[0])
                text_rows = conn.execute(
                    "SELECT s.id,s.kind,s.label,s.text,s.text_norm,s.locator_json FROM search_segments s "
                    "WHERE s.document_id=? AND s.version_id=? AND (" + or_where + ") "
                    "ORDER BY CASE s.kind WHEN 'heading' THEN 0 WHEN 'table_header' THEN 1 "
                    "WHEN 'table_row' THEN 2 ELSE 3 END,s.id LIMIT ?",
                    seg_params + [per_document],
                ).fetchall()
                matches: list[dict[str, Any]] = []
                for row in text_rows:
                    try:
                        locator = json.loads(row["locator_json"])
                    except ValueError:
                        locator = {}
                    matches.append({
                        "kind": row["kind"], "label": row["label"], "locator": locator,
                        "snippet": make_snippet(row["text"], terms),
                        "matched_terms": [t for t in terms if t in row["text_norm"]],
                    })
                try:
                    warning_count = len(json.loads(gr["warnings_json"] or "[]"))
                except ValueError:
                    warning_count = 0
                groups.append({
                    "document_id": gr["document_id"], "version_id": gr["version_id"],
                    "title": gr["title"], "filename": gr["source_name"],
                    "format": gr["format"], "status": gr["status"],
                    "warnings_count": warning_count, "updated_at": gr["updated_at"],
                    "match_count": match_count, "shown_match_count": len(matches),
                    "has_more_matches": match_count > len(matches), "matches": matches,
                })
            return groups, total_docs
