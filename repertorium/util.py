from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path
from typing import Any, Iterable


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | os.PathLike[str], chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_bytes(path: str | os.PathLike[str], data: bytes) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def atomic_write_json(path: str | os.PathLike[str], obj: Any) -> None:
    data = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
    atomic_write_bytes(path, data)


def read_json(path: str | os.PathLike[str], default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def decode_bytes(data: bytes, prefer: str = "") -> tuple[str, str, list[str]]:
    """Decode common Chinese legacy web encodings. Returns text, encoding, warnings."""
    warnings: list[str] = []
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig", "replace"), "utf-8-sig", warnings
    if data.startswith(b"\xff\xfe"):
        return data.decode("utf-16-le", "replace").lstrip("\ufeff"), "utf-16-le", warnings
    if data.startswith(b"\xfe\xff"):
        return data.decode("utf-16-be", "replace").lstrip("\ufeff"), "utf-16-be", warnings
    tried: list[str] = []
    order = [prefer] if prefer else []
    order += ["utf-8", "gb18030", "big5"]
    for encoding in order:
        if not encoding:
            continue
        try:
            return data.decode(encoding), encoding, warnings
        except (UnicodeDecodeError, LookupError):
            tried.append(encoding)
    warnings.append("无法可靠识别文本编码，已用 UTF-8 替换无法解码的字节")
    return data.decode("utf-8", "replace"), "utf-8-replace", warnings


_ILLEGAL_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def safe_filename(name: str, fallback: str = "未命名文件") -> str:
    name = re.split(r"[\\/]", str(name or ""))[-1]
    name = _ILLEGAL_FILENAME.sub("_", name).strip().rstrip(". ")
    if not name:
        name = fallback
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    if stem.upper() in _WIN_RESERVED:
        stem = "_" + stem
    max_stem = max(1, 140 - len(ext))
    stem = stem[:max_stem].rstrip(". ") or fallback
    return stem + ("." + ext if ext else "")


def extension_of(name: str) -> str:
    return os.path.splitext(str(name or ""))[1].lower()


def normalize_search_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return re.sub(r"\s+", " ", text)


def normalize_ws(text: str) -> str:
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    lines = [re.sub(r"[ \t\f\v]+", " ", line).strip() for line in text.split("\n")]
    # collapse blank runs but keep a single explicit newline in cells
    return "\n".join(lines).strip()


def split_terms(query: str) -> list[str]:
    """Whitespace-separated terms; quoted spans are phrases. Everything is normalised."""
    terms: list[str] = []
    i = 0
    text = str(query or "").strip()
    while i < len(text):
        if text[i].isspace():
            i += 1
            continue
        if text[i] in ('"', "“", "”"):
            quote = '"' if text[i] in ('"', "”") else "“"
            j = i + 1
            buf = []
            while j < len(text):
                if text[j] in ('"', "”"):
                    break
                buf.append(text[j])
                j += 1
            value = "".join(buf).strip()
            if value:
                terms.append(value)
            i = j + 1 if j < len(text) else j
        else:
            j = i
            while j < len(text) and not text[j].isspace():
                j += 1
            terms.append(text[i:j])
            i = j
    seen: set[str] = set()
    result: list[str] = []
    for term in terms:
        norm = normalize_search_text(term)
        if norm and norm not in seen:
            seen.add(norm)
            result.append(norm)
    return result


def make_snippet(text: str, terms: Iterable[str], radius: int = 56) -> str:
    text = str(text or "").replace("\n", " ")
    folded = normalize_search_text(text)
    positions: list[int] = []
    for term in terms:
        pos = folded.find(term)
        if pos >= 0:
            # NFKC/casefold length can differ for rare characters. Fall back to a
            # direct search when offsets do not line up with the original text.
            if len(folded) == len(text):
                positions.append(pos)
            else:
                pos2 = text.casefold().find(term)
                positions.append(pos2 if pos2 >= 0 else 0)
    start = min(positions) if positions else 0
    left = max(0, start - radius)
    right = min(len(text), start + max(len(t) for t in terms) + radius) if positions else min(len(text), radius * 2)
    snippet = text[left:right].strip()
    return ("…" if left > 0 else "") + snippet + ("…" if right < len(text) else "")


def encode_cursor(offset: int) -> str:
    raw = json.dumps({"o": max(0, int(offset))}, separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        pad = "=" * ((4 - len(cursor) % 4) % 4)
        obj = json.loads(base64.urlsafe_b64decode(cursor + pad).decode("utf-8"))
        value = int(obj.get("o", 0))
        if value < 0:
            raise ValueError
        return value
    except Exception as exc:
        raise ValueError("游标无效") from exc


def html_escape_text(text: str) -> str:
    return html.escape(str(text or ""), quote=False)


def compact_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def column_letter(index_zero_based: int) -> str:
    n = int(index_zero_based) + 1
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def column_index(ref: str) -> int:
    letters = re.match(r"([A-Za-z]+)", ref or "")
    if not letters:
        return 0
    value = 0
    for ch in letters.group(1).upper():
        value = value * 26 + ord(ch) - 64
    return value - 1


def parse_a1(ref: str) -> tuple[int, int] | None:
    match = re.fullmatch(r"\$?([A-Za-z]{1,4})\$?(\d+)", str(ref or "").strip())
    if not match:
        return None
    return int(match.group(2)) - 1, column_index(match.group(1))


def public_url_path_quote(value: str) -> str:
    from urllib.parse import quote
    return quote(str(value), safe="")
