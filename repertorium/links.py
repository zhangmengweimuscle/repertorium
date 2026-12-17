from __future__ import annotations

import copy
from typing import Any
from urllib.parse import unquote

from .store import Store


def resolve_target(target: dict[str, Any] | None, store: Store) -> dict[str, Any]:
    """Turn an internal stored target into its safe public, live-resolved representation."""
    if not isinstance(target, dict):
        return {"kind": "unresolved", "status": "unresolved", "reason": "链接目标无法识别"}
    kind = str(target.get("kind") or "unresolved")
    if kind == "local_document":
        lookup = target.get("_lookup")
        if isinstance(lookup, dict) and target.get("status") == "pending":
            rel = str(lookup.get("rel_path") or "")
            found = store.find_doc_by_source_target(rel) if rel else None
            if found:
                anchor_hint = str(lookup.get("anchor_hint") or "")
                canonical_anchor = None
                anchor_resolved = False
                if anchor_hint:
                    tv = store.get_version(found["version_id"])
                    tv = tv or {}
                    bookmarks = (tv.get("content") or {}).get("bookmarks") or (tv.get("meta") or {}).get("bookmarks") or {}
                    canonical_anchor = bookmarks.get(anchor_hint) or bookmarks.get(unquote(anchor_hint))
                    anchor_resolved = bool(canonical_anchor)
                return {
                    "kind": "local_document",
                    "status": "resolved",
                    "document_id": found["document_id"],
                    "target_version_id": found["version_id"],
                    "target_anchor": canonical_anchor,
                    "anchor_resolved": anchor_resolved,
                    "anchor_requested": bool(anchor_hint),
                }
            return {
                "kind": "local_document", "status": "unresolved",
                "reason": "目标尚未入库或已不可用",
            }
        return {k: v for k, v in target.items() if not str(k).startswith("_")}
    if kind == "local_asset":
        return {"kind": "local_asset", "status": "unresolved", "reason": "本地附件或非文档目标不可直接打开"}
    return {k: v for k, v in target.items() if not str(k).startswith("_")}


def public_inlines(inlines: list[dict[str, Any]], store: Store) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for inline in inlines or []:
        if not isinstance(inline, dict):
            continue
        typ = inline.get("type")
        if typ == "text":
            out.append({"type": "text", "text": str(inline.get("text") or ""),
                        "marks": list(inline.get("marks") or [])})
        elif typ == "link":
            out.append({
                "type": "link", "children": public_inlines(inline.get("children") or [], store),
                "target": resolve_target(inline.get("target"), store),
            })
        elif typ == "image":
            node = {"type": "image", "alt": str(inline.get("alt") or ""), "status": inline.get("status") or "resolved"}
            if inline.get("asset_id"):
                node["asset_id"] = inline["asset_id"]
            if inline.get("reason"):
                node["reason"] = inline["reason"]
            out.append(node)
        elif typ == "footnote_ref":
            out.append({"type": "footnote_ref", "id": inline.get("id"), "label": inline.get("label") or "注"})
        else:
            node = {k: v for k, v in inline.items() if not str(k).startswith("_")}
            out.append(node)
    return out


def public_blocks(version: dict[str, Any], store: Store) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for block in version.get("content", {}).get("blocks", []):
        out: dict[str, Any] = {}
        for key, value in block.items():
            if str(key).startswith("_"):
                continue
            if key == "inlines":
                out[key] = public_inlines(value or [], store)
            else:
                out[key] = copy.deepcopy(value)
        blocks.append(out)
    return blocks


def public_outline(version: dict[str, Any]) -> dict[str, Any]:
    content = version.get("content", {})
    return {"items": copy.deepcopy(content.get("outline") or [])}


def public_content(doc: dict[str, Any], version: dict[str, Any], store: Store) -> dict[str, Any]:
    return {
        "document_id": doc["id"],
        "version_id": version["id"],
        "content_contract": version.get("content", {}).get("contract", "1.0"),
        "title": version.get("content", {}).get("title") or doc.get("title") or "",
        "format": doc.get("format") or "",
        "status": version.get("status"),
        "content_hash": version.get("content_hash"),
        "warnings": version.get("warnings") or [],
        "blocks": public_blocks(version, store),
    }
