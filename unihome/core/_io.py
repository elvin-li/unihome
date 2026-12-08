"""Shared atomic file I/O helpers."""
from __future__ import annotations

import contextlib
import json
import os
import secrets
from pathlib import Path
from typing import Any


def _close_quietly(fd: int | None) -> None:
    if fd is not None and fd >= 0:
        with contextlib.suppress(OSError):
            os.close(fd)


def atomic_write_json(
    path: str | os.PathLike[str],
    data: Any,
    *,
    mode: int = 0o600,
    indent: int | None = 2,
    ensure_ascii: bool = False,
    sort_keys: bool = False,
    trailing_newline: bool = True,
    fsync: bool = True,
    separators: tuple[str, str] | None = None,
) -> Path:
    """Atomically serialize *data* as UTF-8 JSON and replace *path*, cleaning temp files on error."""
    target = Path(path)
    if target.is_symlink():
        raise OSError(f"refusing to overwrite symlink: {target}")
    text = json.dumps(
        data,
        indent=indent,
        ensure_ascii=ensure_ascii,
        sort_keys=sort_keys,
        separators=separators,
    )
    if trailing_newline:
        text += "\n"
    raw = text.encode("utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    fd: int | None = None
    tmp = ""
    for _ in range(16):
        cand = str(target.parent / f".{target.name}-{secrets.token_hex(6)}.tmp")
        try:
            fd = os.open(cand, flags, mode)
            tmp = cand
            break
        except FileExistsError:
            continue
    if fd is None:
        raise FileExistsError(f"could not allocate unique temp file for {target}")
    fd_owned = True
    try:
        with contextlib.suppress(OSError, AttributeError):
            os.fchmod(fd, mode)
        fh = os.fdopen(fd, "wb")
        fd_owned = False
        with fh:
            fh.write(raw)
            fh.flush()
            if fsync:
                os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        if fd_owned:
            _close_quietly(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return target
