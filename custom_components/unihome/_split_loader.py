"""Shared PEP-552 bytecode-cached module-part loader for split parent modules in the HA integration."""
from __future__ import annotations

import asyncio
import importlib.util
import marshal
import os
import pathlib
import re
import struct
import sys
import threading
from types import CodeType
from typing import Any

_MAGIC = importlib.util.MAGIC_NUMBER
_CODE_CACHE: dict[str, tuple[int, int, CodeType]] = {}
_PREWARMED_ROOTS: set[str] = set()
_CACHE_LOCK = threading.RLock()
_SPLIT_PART_RE = re.compile(r"^_(?:.+_part_\d+|.+_\d+_\d+)\.py$")
_SKIP_DIRS = frozenset({
    "__pycache__",
    "_native",
    "_lib",
    "frontend",
    "translations",
    "brand",
    "third_party",
    "data",
    ".git",
})


def _in_running_event_loop() -> bool:
    try:
        return asyncio._get_running_loop() is not None
    except Exception:
        return False


def _store_cached_code(path_str: str, entry: tuple[int, int, CodeType]) -> None:
    abs_p = os.path.abspath(path_str)
    with _CACHE_LOCK:
        _CODE_CACHE[abs_p] = entry
        try:
            real_p = os.path.realpath(abs_p)
        except OSError:
            real_p = abs_p
        if real_p != abs_p:
            _CODE_CACHE[real_p] = entry


def _load_code_from_disk(path_str: str) -> CodeType:
    abs_p = os.path.abspath(path_str)
    st = os.stat(abs_p)
    mtime_ns = st.st_mtime_ns
    size = st.st_size
    cached = _CODE_CACHE.get(abs_p)
    if cached is not None and cached[0] == mtime_ns and cached[1] == size:
        return cached[2]

    header = _MAGIC + struct.pack("<III", 0, int(st.st_mtime) & 0xFFFFFFFF, size & 0xFFFFFFFF)
    pyc_path: str | None = None
    try:
        pyc_path = importlib.util.cache_from_source(abs_p)
        pyc_st = os.stat(pyc_path)
        if pyc_st.st_mtime_ns >= mtime_ns and pyc_st.st_size > 16:
            with open(pyc_path, "rb") as fp:
                raw_pyc = fp.read()
            if raw_pyc[:16] == header:
                code = marshal.loads(raw_pyc[16:])
                if isinstance(code, CodeType):
                    _store_cached_code(abs_p, (mtime_ns, size, code))
                    return code
    except Exception:
        pass

    with open(abs_p, "rb") as fp:
        src = fp.read()
    code = compile(src, abs_p, "exec")
    _store_cached_code(abs_p, (mtime_ns, size, code))

    if pyc_path and not sys.dont_write_bytecode:
        tmp_path = f"{pyc_path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            pyc_dir = os.path.dirname(pyc_path)
            os.makedirs(pyc_dir, exist_ok=True)
            with open(tmp_path, "wb") as fp:
                fp.write(header)
                marshal.dump(code, fp)
            os.replace(tmp_path, pyc_path)
        except OSError:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
    return code


def _run_off_event_loop(fn: Any, *args: Any) -> Any:
    """Execute blocking filesystem work off the asyncio event-loop thread."""
    box: list[Any] = [None, None]

    def _worker() -> None:
        try:
            box[0] = fn(*args)
        except BaseException as exc:  # noqa: BLE001
            box[1] = exc

    worker = threading.Thread(target=_worker, name="unihome_split_io", daemon=True)
    worker.start()
    worker.join()
    if box[1] is not None:
        raise box[1]
    return box[0]


def _load_code(part_path: str | os.PathLike[str] | pathlib.Path) -> CodeType:
    path_str = os.path.abspath(os.fspath(part_path))
    if _in_running_event_loop():
        cached = _CODE_CACHE.get(path_str)
        if cached is not None:
            return cached[2]
        return _run_off_event_loop(_load_code_from_disk, path_str)
    return _load_code_from_disk(path_str)


def _prewarm_split_tree_sync(root_dir: str | os.PathLike[str], force: bool = False) -> int:
    abs_root = os.path.abspath(os.fspath(root_dir))
    try:
        real_root = os.path.realpath(abs_root)
    except OSError:
        real_root = abs_root
    if not force and real_root in _PREWARMED_ROOTS:
        return 0
    if not os.path.isdir(abs_root):
        return 0
    count = 0
    for cur_dir, dirs, files in os.walk(abs_root):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for fname in files:
            if _SPLIT_PART_RE.match(fname):
                try:
                    _load_code_from_disk(os.path.join(cur_dir, fname))
                    count += 1
                except Exception:
                    pass
    with _CACHE_LOCK:
        _PREWARMED_ROOTS.add(real_root)
        _PREWARMED_ROOTS.add(abs_root)
    return count


def prewarm_split_tree(
    root_dir: str | os.PathLike[str] | None = None,
    *,
    force: bool = False,
) -> int:
    """Pre-load all split module ``CodeType`` objects under *root_dir* into ``_CODE_CACHE``."""
    target = os.path.dirname(os.path.abspath(__file__)) if root_dir is None else root_dir
    abs_target = os.path.abspath(os.fspath(target))
    if not force and abs_target in _PREWARMED_ROOTS:
        return 0
    if _in_running_event_loop():
        return int(_run_off_event_loop(_prewarm_split_tree_sync, abs_target, force))
    return _prewarm_split_tree_sync(abs_target, force)


def prewarm_all_splits(*, force: bool = False) -> int:
    """Pre-load split ``CodeType`` caches across both HA integration and core ``unihome``."""
    total = prewarm_split_tree(os.path.dirname(os.path.abspath(__file__)), force=force)
    try:
        from unihome import _split_loader as core_loader

        total += core_loader.prewarm_split_tree(
            os.path.dirname(os.path.abspath(core_loader.__file__)),
            force=force,
        )
    except Exception:
        pass
    return total


def _resolve_part_path(part: str, g: dict[str, Any]) -> str:
    mesh_dir = g.get("__xiaomi_mesh_dir__")
    if mesh_dir:
        base_dir = os.fspath(mesh_dir)
    else:
        caller_file = os.fspath(g["__file__"])
        base_dir = os.path.dirname(caller_file) or "."
    return os.path.abspath(os.path.join(base_dir, f"{part}.py"))


def load_split_part(part: str, g: dict[str, Any]) -> None:
    """Execute ``<parent_dir>/<part>.py`` in parent globals ``g`` without event-loop disk I/O."""
    code = _load_code(_resolve_part_path(part, g))
    prev = g.get("__load_split_active__")
    g["__load_split_active__"] = True
    try:
        exec(code, g)
    finally:
        if prev is None:
            g.pop("__load_split_active__", None)
        else:
            g["__load_split_active__"] = prev
