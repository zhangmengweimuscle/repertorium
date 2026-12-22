from __future__ import annotations

import logging
import os
import queue
import secrets
import shutil
import threading
import time
import traceback
from pathlib import Path
from typing import Any

from .indexing import build_search_segments, build_stats, compute_content_hash
from .parse_any import SUPPORTED_FORMATS, detect_format, normalized_format, parse_file
from .parser_common import ParseContext, ParseError, warning
from .paths import DataPaths
from .store import Store
from .util import atomic_write_bytes, extension_of, safe_filename, sha256_file

LOG = logging.getLogger("repertorium.ingest")
TERMINAL_JOB_STATES = {"completed", "partial", "failed", "cancelled"}
ACTIVE_JOB_STATES = {"queued", "converting", "indexing", "cancelling"}


def new_doc_id() -> str:
    return "doc_" + secrets.token_hex(8)


def new_version_id() -> str:
    return "ver_" + secrets.token_hex(10)


def new_job_id() -> str:
    return time.strftime("job_%Y%m%d_%H%M%S_") + secrets.token_hex(3)


class IngestService:
    def __init__(self, paths: DataPaths, store: Store | None = None, *, start_worker: bool = True):
        self.paths = paths
        self.store = store or Store(paths)
        self._q: "queue.Queue[str | None]" = queue.Queue()
        self._stop = threading.Event()
        self._cancel_requests: set[str] = set()
        self._lock = threading.RLock()
        self._worker: threading.Thread | None = None
        self.store.recover_jobs()
        if start_worker:
            self._worker = threading.Thread(target=self._worker_loop, name="ingest-worker", daemon=True)
            self._worker.start()

    # --------------------------------------------------------------- queueing
    def _enqueue(self, job_id: str) -> None:
        self._q.put(job_id)

    def enqueue_import(self, filename: str, staging_path: str, *,
                       source_rel_path: str | None = None, source_abs_path: str | None = None,
                       target_document_id: str | None = None, replace: bool = False) -> dict[str, Any]:
        original_name = safe_filename(filename)
        job_id = new_job_id()
        owned_dir = self.paths.staging.resolve()
        staging = Path(staging_path).resolve()
        if staging.parent != owned_dir:
            raise ValueError("staging path must be inside the application's staging directory")
        payload = {
            "original_name": original_name,
            "source_rel_path": source_rel_path,
            "source_abs_path": source_abs_path,
            "target_document_id": target_document_id if replace else None,
        }
        self.store.create_job(job_id, "import", original_name, str(staging), payload)
        self._enqueue(job_id)
        return {"job_id": job_id, "filename": original_name}

    def scan_inbox(self) -> dict[str, Any]:
        jobs: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        root = self.paths.inbox
        files = sorted((p for p in root.rglob("*") if p.is_file()), key=lambda p: p.as_posix().lower())
        for path in files:
            rel = path.relative_to(root).as_posix()
            if path.name.startswith("~$") or path.name.startswith("."):
                continue
            ext = normalized_format(extension_of(path.name))
            if ext not in SUPPORTED_FORMATS:
                skipped.append({"name": rel, "reason": "不支持的扩展名"})
                continue
            try:
                # Snapshot at scan time so a later edit in the inbox cannot change this job.
                job_id = new_job_id()
                staging = self.paths.staging / (job_id + ".bin")
                shutil.copyfile(path, staging)
                original_name = safe_filename(path.name)
                payload = {
                    "original_name": original_name, "source_rel_path": rel,
                    "source_abs_path": str(path.resolve()), "target_document_id": None,
                }
                self.store.create_job(job_id, "import", original_name, str(staging), payload)
                self._enqueue(job_id)
                jobs.append({"job_id": job_id, "filename": rel})
            except OSError as exc:
                skipped.append({"name": rel, "reason": "无法读取或暂存：" + str(exc)})
        return {"queued": len(jobs), "jobs": jobs, "skipped": skipped}

    def enqueue_rebuild(self, doc_id: str, version_id: str | None = None) -> dict[str, Any] | None:
        detail = self.store.get_doc_detail(doc_id, include_archived=True)
        if not detail:
            return None
        vid = version_id or detail.get("latest_version_id")
        version = next((v for v in detail.get("versions", []) if v["id"] == vid), None)
        if not version:
            return None
        full = self.store.get_version(str(vid))
        if not full:
            return None
        stored = str(full.get("stored_original") or "")
        original_path = (self.paths.root / stored).resolve()
        try:
            original_path.relative_to(self.paths.originals.resolve())
        except ValueError:
            return None
        if not original_path.is_file():
            return None
        job_id = new_job_id()
        payload = {
            "version_id": vid, "original_name": full.get("original_name") or detail.get("source_name") or "",
            "source_rel_path": detail.get("source_rel_path"),
        }
        self.store.create_job(job_id, "rebuild", str(payload["original_name"]), str(original_path), payload,
                              message="排队等待重建")
        self._enqueue(job_id)
        return {"job_id": job_id, "document_id": doc_id, "version_id": vid}

    def retry_job(self, job_id: str) -> bool:
        job = self.store.get_job(job_id)
        if not job or job.get("status") not in ("failed", "cancelled"):
            return False
        staging = str(job.get("staging_path") or "")
        if not staging or not os.path.isfile(staging):
            self.store.update_job(job_id, status="failed", message="无法重试：暂存文件已不存在",
                                  error_code="staging_missing", error_detail="暂存文件不存在")
            return False
        with self._lock:
            self._cancel_requests.discard(job_id)
        self.store.update_job(job_id, status="queued", progress=0, message="重新排队",
                              error_code="", error_detail="", result_json={})
        self._enqueue(job_id)
        return True

    def cancel_job(self, job_id: str) -> bool:
        job = self.store.get_job(job_id)
        if not job:
            return False
        status = job.get("status")
        if status in TERMINAL_JOB_STATES:
            return False
        with self._lock:
            self._cancel_requests.add(job_id)
        if status == "queued":
            self.store.update_job(job_id, status="cancelled", message="已取消", progress=0,
                                  error_code="cancelled", error_detail="用户取消")
        elif status in ("converting", "indexing"):
            self.store.update_job(job_id, status="cancelling", message="正在取消，当前步骤完成后停止")
        return True

    def wait_job(self, job_id: str, timeout: float = 180.0) -> dict[str, Any] | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            job = self.store.get_job(job_id)
            if job and job.get("status") in TERMINAL_JOB_STATES:
                return job
            time.sleep(0.1)
        return self.store.get_job(job_id)

    def shutdown(self) -> None:
        self._stop.set()
        self._q.put(None)
        worker = self._worker
        if worker and worker.is_alive():
            worker.join(timeout=2.0)

    def _cancel_requested(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._cancel_requests

    def _finish_cancelled(self, job_id: str) -> None:
        with self._lock:
            self._cancel_requests.discard(job_id)
        self.store.update_job(job_id, status="cancelled", progress=0, message="已取消",
                              error_code="cancelled", error_detail="用户取消")

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                job_id = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            if job_id is None:
                break
            try:
                job = self.store.get_job(job_id)
                if not job or job.get("status") != "queued":
                    continue
                if self._cancel_requested(job_id):
                    self._finish_cancelled(job_id)
                    continue
                self._process_job(job)
            except Exception:
                LOG.exception("unexpected worker error for %s", job_id)
                try:
                    self.store.update_job(job_id, status="failed", message="内部错误，已记录到本机日志",
                                          error_code="internal_error", error_detail="处理任务时发生未预期的内部错误")
                except Exception:
                    pass
            finally:
                self._q.task_done()

    def _process_job(self, job: dict[str, Any]) -> None:
        job_id = str(job["id"])
        kind = str(job.get("kind") or "import")
        payload = job.get("payload") or {}
        original_name = str(payload.get("original_name") or job.get("filename") or "未命名文件")
        staging = str(job.get("staging_path") or "")
        if not os.path.isfile(staging):
            self._fail_job(job_id, "file_missing", "待处理的文件已不存在，无法继续")
            return
        try:
            digest = sha256_file(staging)
            size = os.path.getsize(staging)
            if size == 0:
                raise ParseError("empty", "文件为空，没有可提取的内容")
            if kind != "rebuild":
                existing = self.store.find_by_sha(digest)
                if existing:
                    self._success_job(job_id, {
                        "deduplicated": True, "document_id": existing["document_id"],
                        "version_id": existing["version_id"], "title": existing["title"],
                    }, message="资料库中已有相同内容，未重复转换", remove_staging=True)
                    return
            rebuild_old: dict[str, Any] | None = None
            if kind == "rebuild":
                old_vid = str(payload.get("version_id") or "")
                rebuild_old = self.store.get_version(old_vid)
                if not rebuild_old:
                    raise ParseError("not_found", "要重建的版本不存在")
                doc_id = str(rebuild_old["document_id"])
                version_id = old_vid
                source_rel = payload.get("source_rel_path")
                doc_meta = self.store.get_doc(doc_id, include_removed=True) or {}
                source_rel = source_rel if source_rel is not None else doc_meta.get("source_rel_path")
                source_abs = None
                original_name = str(payload.get("original_name") or rebuild_old.get("original_name") or original_name)
                staged_for_output = staging
                stored_original = str(rebuild_old.get("stored_original") or "")
            else:
                source_rel = payload.get("source_rel_path")
                target_doc = payload.get("target_document_id")
                if target_doc:
                    doc_meta = self.store.get_doc(str(target_doc))
                    if doc_meta and not doc_meta.get("removed_at"):
                        doc_id = str(doc_meta["id"])
                        if not source_rel:
                            source_rel = doc_meta.get("source_rel_path")
                    else:
                        target_doc = None
                if not target_doc:
                    if source_rel:
                        existing_doc = self.store.find_doc_by_source(str(source_rel))
                        doc_id = str(existing_doc["id"]) if existing_doc else new_doc_id()
                    else:
                        doc_id = new_doc_id()
                version_id = new_version_id()
                source_abs = payload.get("source_abs_path")
                stored_original = ""
                staged_for_output = staging

            self.store.update_job(job_id, status="converting", progress=15, message="正在识别并解析文件")
            declared, actual_kind, detect_warnings = detect_format(staging, original_name)
            pre_warnings = list(detect_warnings)
            # A mismatch notice never hides the formats actually used.
            family = {
                "docx": {"docx", "doc", "wps"}, "xlsx": {"xlsx", "xls", "et"},
                "html": {"html", "htm"}, "mhtml": {"mhtml", "mht", "html", "htm"}, "md": {"md"}, "csv": {"csv"}, "txt": {"txt"},
                "legacy_word": {"doc", "wps", "docx"}, "legacy_excel": {"xls", "et", "xlsx"},
            }
            if actual_kind != "encrypted" and declared and declared not in family.get(actual_kind, {declared}):
                pre_warnings.append(warning(
                    "extension_mismatch", "扩展名是 .%s，但实际按 %s 格式解析" % (declared, actual_kind),
                    completeness=False,
                ))
            ctx = ParseContext(
                version_id, source_rel_path=str(source_rel) if source_rel else None,
                inbox_root=str(self.paths.inbox) if source_rel and source_abs else None,
                source_abs_path=str(source_abs) if source_rel and source_abs else None,
            )
            parsed = parse_file(staging, original_name, ctx, self.paths, source_format=declared,
                                actual_kind=actual_kind, pre_warnings=pre_warnings)
            if self._cancel_requested(job_id):
                self._finish_cancelled(job_id)
                return
            self.store.update_job(job_id, status="indexing", progress=70, message="正在建立目录和检索索引")
            self._publish_parsed(job_id, kind, doc_id, version_id, original_name, declared,
                                 size, digest, source_rel, stored_original, staged_for_output,
                                 parsed, rebuild_old)
        except ParseError as exc:
            if self._cancel_requested(job_id):
                self._finish_cancelled(job_id)
            else:
                self._fail_job(job_id, exc.code, exc.message)
        except Exception as exc:
            LOG.error("job %s failed: %s\n%s", job_id, exc, traceback.format_exc())
            if self._cancel_requested(job_id):
                self._finish_cancelled(job_id)
            else:
                self._fail_job(job_id, "internal_error", "解析这个文件时发生内部错误；已记录到本机日志，请先检查文件是否异常")

    def _publish_parsed(self, job_id: str, kind: str, doc_id: str, version_id: str,
                        original_name: str, declared: str, size: int, digest: str,
                        source_rel: str | None, stored_original: str, staged_for_output: str,
                        parsed: dict[str, Any], rebuild_old: dict[str, Any] | None) -> None:
        if kind != "rebuild":
            rel_original = "originals/%s/%s/%s" % (doc_id, version_id, safe_filename(original_name))
            target_original = self.paths.root / rel_original
            target_original.parent.mkdir(parents=True, exist_ok=True)
            tmp_original = target_original.with_suffix(target_original.suffix + ".tmp")
            shutil.copyfile(staged_for_output, tmp_original)
            os.replace(tmp_original, target_original)
            stored_original = rel_original
        assets_meta: list[dict[str, Any]] = []
        for asset in parsed.get("assets") or []:
            data = asset.get("data")
            if data is not None:
                atomic_write_bytes(self.paths.assets / asset["id"], data)
            assets_meta.append({"id": asset["id"], "media_type": asset["media_type"],
                                "size": int(asset["size"]), "sha256": asset["sha256"]})
        tables = parsed.get("tables") or []
        blocks = parsed.get("content", {}).get("blocks") or []
        warnings = parsed.get("warnings") or []
        status = "partial" if any(w.get("severity") == "completeness" for w in warnings) else "ready"
        segments = build_search_segments(parsed["title"], blocks, tables)
        stats = build_stats(blocks, tables)
        meta = parsed.get("meta") or {}
        omitted = meta.get("decorative_images_omitted")
        if omitted is not None:
            stats["decorative_images"] = int(omitted)
        content_hash = compute_content_hash(parsed["content"], tables, assets_meta)
        result = self.store.publish_version(
            doc_id if kind != "rebuild" else None, version_id,
            title=parsed["title"], source_name=original_name, format=declared,
            actual_format=parsed.get("actual_format") or declared, source_rel_path=source_rel,
            content_sha256=digest, size=size, stored_original=stored_original,
            original_name=original_name, status=status, warnings=warnings,
            converter=parsed.get("converter") or "", content=parsed["content"],
            content_hash=content_hash, stats=stats, meta=meta,
            tables=tables, assets=assets_meta, segments=segments,
            rebuild_version_id=version_id if kind == "rebuild" else None,
        )
        if self._cancel_requested(job_id):
            # Publication is already atomic and useful; report success rather than pretending it was cancelled.
            with self._lock:
                self._cancel_requests.discard(job_id)
        result.update({"deduplicated": False, "title": parsed["title"], "status": status,
                       "warnings_count": len(warnings), "format": declared})
        self._success_job(job_id, result, message="部分可用：有内容未转换" if status == "partial" else "处理完成，可查询",
                          remove_staging=True)

    def _remove_owned_staging(self, staging: str) -> None:
        try:
            p = Path(staging).resolve()
            if p.parent == self.paths.staging.resolve() and p.is_file():
                p.unlink()
        except OSError:
            pass

    def _success_job(self, job_id: str, result: dict[str, Any], *, message: str, remove_staging: bool) -> None:
        job = self.store.get_job(job_id) or {}
        status = "partial" if result.get("status") == "partial" else "completed"
        self.store.update_job(job_id, status=status, progress=100, message=message,
                              error_code="", error_detail="", result_json=result)
        if remove_staging and job.get("kind") != "rebuild":
            self._remove_owned_staging(str(job.get("staging_path") or ""))
        with self._lock:
            self._cancel_requests.discard(job_id)

    def _fail_job(self, job_id: str, code: str, message: str) -> None:
        self.store.update_job(job_id, status="failed", message=message, error_code=code,
                              error_detail=message, result_json={})
        with self._lock:
            self._cancel_requests.discard(job_id)
