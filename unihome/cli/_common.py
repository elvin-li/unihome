"""Shared CLI formatting, JSON output, collection, and safe JSON file I/O helpers."""
from __future__ import annotations

import contextlib
import json
import os
import secrets
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, TypeVar

_T = TypeVar("_T")


def format_table(rows: Sequence[Sequence[str]]) -> str:
    """Format rows (first row is header) into space-aligned fixed-width columns."""
    if not rows:
        return ""
    ncols = len(rows[0])
    widths = [max(len(r[i]) for r in rows) for i in range(ncols)]
    return "\n".join(
        "  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)).rstrip()
        for r in rows
    )


def emit_output(as_json: bool, data: Any, text: str | None = None) -> None:
    """Print *text* in human mode when provided, otherwise pretty UTF-8 JSON of *data*."""
    print(text if (text is not None and not as_json) else json.dumps(data, indent=2, ensure_ascii=False))


def pick_attrs(obj: Any, fields: Sequence[str]) -> dict[str, Any]:
    """Build a ``{field: getattr(obj, field)}`` dict for *fields*."""
    return {name: getattr(obj, name) for name in fields}


def dedup_lookup(ids: Iterable[str], table: Mapping[str, _T]) -> list[_T]:
    """Return values from *table* in first-seen order of non-empty *ids*."""
    seen: set[str] = set()
    out: list[_T] = []
    for item_id in ids:
        if item_id and item_id not in seen and item_id in table:
            seen.add(item_id)
            out.append(table[item_id])
    return out


def merge_unique_sorted(left: Iterable[str] | None, right: Iterable[str] | None) -> list[str]:
    """Return sorted union of two optional string iterables."""
    return sorted(set(left or ()) | set(right or ()))


def str_pairs(items: Any) -> list[tuple[str, str]]:
    """Extract ``(str(a), str(b))`` pairs from registry list/tuple entries."""
    return [
        (str(pair[0]), str(pair[1]))
        for pair in (items or ())
        if isinstance(pair, (list, tuple)) and len(pair) >= 2
    ]


def atomic_write_json(path: Path, data: Any, *, indent: int = 2, mode: int = 0o600) -> None:
    """Atomically write *data* as UTF-8 JSON, fsyncing and cleaning up temp files on error."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    raw = json.dumps(data, indent=indent, ensure_ascii=False).encode("utf-8")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with contextlib.suppress(OSError):
            os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def read_json_file(path: Path, *, error_cls: type[Exception] = ValueError, label: str = "JSON") -> Any:
    """Read and decode a UTF-8 JSON file, raising *error_cls* on OS or parse errors."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise error_cls(f"Invalid {label} in {path}: {exc}") from exc
