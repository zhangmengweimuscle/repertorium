"""Archive the prepared sample corpus through a running Repertorium HTTP API.

Usage: python -X utf8 tests/archive_sample_data.py [data_dir]
The inbox must already contain the sample files. This script only uses the public
HTTP API with the runtime discovery file; it does not touch the SQLite database.
"""
from __future__ import annotations

import datetime
import http.client
import json
import pathlib
import sys
import time
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = pathlib.Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "repertorium-sample-data"


def main() -> None:
    rt = json.loads((DATA / "runtime.json").read_text(encoding="utf-8"))
    port, token = rt["port"], rt["token"]

    def call(method: str, path: str, body=None, timeout: int = 120):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        headers = {"X-Token": token}
        if body is not None:
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception:
            obj = {"raw": raw[:200].decode("utf-8", "replace")}
        if resp.status >= 400:
            raise RuntimeError("%s %s: %s %s" % (method, path, resp.status, obj))
        return obj

    scan = call("POST", "/api/admin/inbox/scan", {})
    print("scan queued", scan["queued"], "skipped", scan["skipped"])
    ids = {j["job_id"] for j in scan["jobs"]}
    terminal = {"completed", "partial", "failed", "cancelled"}
    deadline = time.time() + 260
    mine = []
    while time.time() < deadline:
        jobs = call("GET", "/api/admin/jobs?limit=100")["items"]
        mine = [j for j in jobs if j["job_id"] in ids]
        active = [j for j in mine if j["status"] not in terminal]
        if not active:
            break
        print("waiting", len(active), "active; statuses", sorted(set(j["status"] for j in active)), flush=True)
        time.sleep(1)
    else:
        raise RuntimeError("timeout waiting for sample jobs")
    print("JOB RESULTS")
    for j in sorted(mine, key=lambda j: j["filename"]):
        print(" ", j["filename"], j["status"], j["message"], j.get("error_code", ""))
    docs = call("GET", "/api/v1/documents?limit=100")["items"]
    print("documents", len(docs))
    manifest = {
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "runtime_file": str(DATA / "runtime.json"), "origin": rt["origin"],
        "app_version": rt["version"], "api_version": rt["api_version"], "documents": [],
    }
    for d in sorted(docs, key=lambda d: d["source_name"]):
        detail = call("GET", "/api/v1/documents/" + d["document_id"])
        tables = call("GET", "/api/v1/documents/%s/tables?version=%s" % (d["document_id"], d["version_id"]))
        manifest["documents"].append({
            "document_id": d["document_id"], "version_id": d["version_id"], "title": d["title"],
            "filename": d["source_name"], "format": d["format"], "status": d["status"],
            "warnings_count": d["warnings_count"], "stats": d["stats"],
            "tables": [{"table_id": t["table_id"], "name": t["name"], "row_count": t["row_count"],
                        "col_count": t["col_count"], "hidden": t["hidden"]} for t in tables["items"]],
        })
        print("  %s | %s | %s | warnings=%s | %s | tables=%s" % (
            d["source_name"], d["format"], d["status"], d["warnings_count"], d["title"], len(tables["items"])))
    manifest["sample_search"] = {}
    for q in ["结算", "结算金额", "字段", "附录"]:
        p = urllib.parse.quote(q)
        g = call("GET", "/api/v1/search?q=%s&group_by=document&per_document=3&limit=50" % p)
        manifest["sample_search"][q] = {
            "total_files": g["total"],
            "groups": [{"filename": x["filename"], "match_count": x["match_count"],
                        "shown": x["shown_match_count"], "has_more_matches": x["has_more_matches"],
                        "kinds": [m["kind"] for m in x["matches"]]} for x in g["groups"]],
        }
        print(" search", q, "files", g["total"], [(x["filename"], x["match_count"], x["shown_match_count"], x["has_more_matches"]) for x in g["groups"][:8]])
    business = next(d for d in manifest["documents"] if d["filename"] == "业务规则样例.docx")
    content = call("GET", "/api/v1/documents/%s/content?version=%s" % (business["document_id"], business["version_id"]))
    links = [i for b in content["blocks"] for i in b.get("inlines", []) if i.get("type") == "link"]
    manifest["local_link_check"] = [
        {"label": "".join(ch.get("text", "") for ch in l.get("children", [])), "target": l.get("target")} for l in links
    ]
    print("links", [(x["label"], x["target"].get("kind"), x["target"].get("status"),
                     x["target"].get("document_id"), x["target"].get("target_anchor")) for x in manifest["local_link_check"]])
    (DATA / "sample-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("manifest saved", DATA / "sample-manifest.json")


if __name__ == "__main__":
    main()
