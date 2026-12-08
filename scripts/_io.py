"""Shared I/O helpers for repository maintenance scripts."""
from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any


def write_gzip_json(out: Path, doc: Any) -> bytes:
    """Serialize *doc* as compact UTF-8 JSON and write deterministic level-9 gzip bytes."""
    raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(raw, compresslevel=9, mtime=0)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(compressed)
    return compressed
