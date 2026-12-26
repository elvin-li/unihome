"""Shared atomic file I/O helpers."""
from __future__ import annotations

import contextlib
import json
import os
import secrets
import stat
from pathlib import Path
from typing import Any


def _close_quietly(fd: int | None) -> None:
    if fd is not None and fd >= 0:
        with contextlib.suppress(OSError):
            os.close(fd)


def _matches_existing_nofollow(
    path: Path,
    raw: bytes,
    *,
    mode: int,
) -> bool:
    """Return True if regular non-symlink *path* already has identical bytes."""
    expected_len = len(raw)
    if expected_len > 4 * 1024 * 1024:
        return False
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    fd: int | None = None
    try:
        fd = os.open(path, flags)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size != expected_len:
            return False
        if expected_len == 0:
            existing = b""
        else:
            chunks: list[bytes] = []
            rem = expected_len
            while rem > 0:
                part = os.read(fd, rem)
                if not part:
                    break
                chunks.append(part)
                rem -= len(part)
            if rem != 0:
                return False
            existing = chunks[0] if len(chunks) == 1 else b"".join(chunks)
        if os.read(fd, 1):
            return False
        if existing != raw:
            return False
        if (st.st_mode & 0o777) != (mode & 0o777):
            with contextlib.suppress(OSError, AttributeError):
                os.fchmod(fd, mode)
        return True
    except OSError:
        return False
    finally:
        _close_quietly(fd)


def atomic_write_bytes(
    path: str | os.PathLike[str],
    raw: bytes,
    *,
    mode: int = 0o600,
    fsync: bool = True,
) -> Path:
    """Atomically write *raw* bytes to *path* (no-follow, temp file + replace), skipping unchanged files."""
    target = Path(path)
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        st = None
    if st is not None and stat.S_ISLNK(st.st_mode):
        raise OSError(f"refusing to overwrite symlink: {target}")
    if st is not None and stat.S_ISREG(st.st_mode) and st.st_size == len(raw):
        if _matches_existing_nofollow(target, raw, mode=mode):
            return target
    if st is None:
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
    try:
        with contextlib.suppress(OSError, AttributeError):
            os.fchmod(fd, mode)
        mv = memoryview(raw)
        try:
            written = 0
            total = len(raw)
            while written < total:
                n = os.write(fd, mv[written:])
                if n <= 0:
                    raise OSError(f"short write on {tmp}")
                written += n
        finally:
            mv.release()
        if fsync:
            os.fsync(fd)
        _close_quietly(fd)
        fd = None
        os.replace(tmp, target)
    except BaseException:
        _close_quietly(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return target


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
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        st = None
    if st is not None and stat.S_ISLNK(st.st_mode):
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
    return atomic_write_bytes(target, text.encode("utf-8"), mode=mode, fsync=fsync)
