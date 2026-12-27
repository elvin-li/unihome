"""Injected token persistence. Auth objects never decide where secrets live."""
from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import os
import stat
import threading
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from unihome.core._io import atomic_write_json


@runtime_checkable
class TokenStore(Protocol):
    async def load(self) -> dict[str, Any] | None: ...
    async def save(self, data: dict[str, Any]) -> None: ...
    async def clear(self) -> None: ...


class MemoryTokenStore:
    __slots__ = ("_data", "saves")

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self._data = dict(data) if data is not None else None
        self.saves = 0

    async def load(self) -> dict[str, Any] | None:
        return dict(self._data) if self._data is not None else None

    async def save(self, data: dict[str, Any]) -> None:
        self._data = dict(data)
        self.saves += 1

    async def clear(self) -> None:
        self._data = None

    def __repr__(self) -> str:
        return f"MemoryTokenStore(has_token={self._data is not None})"


class JsonFileTokenStore:
    """One JSON file, mode 0600, atomic replace. Blocking I/O runs in a thread."""

    __slots__ = ("_io_lock", "_last_doc", "_last_sig", "path")

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self._io_lock = threading.Lock()
        self._last_doc: dict[str, Any] | None = None
        self._last_sig: tuple[int, int] | None = None

    def _load(self) -> dict[str, Any] | None:
        with self._io_lock:
            try:
                doc = json.loads(self.path.read_text("utf-8"))
            except (OSError, ValueError, RecursionError, UnicodeDecodeError):
                return None
            if not isinstance(doc, dict):
                return None
            try:
                st = os.lstat(self.path)
            except OSError:
                st = None
            if st is not None and stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o600:
                self._last_doc = copy.deepcopy(doc)
                self._last_sig = (st.st_mtime_ns, st.st_size)
            else:
                self._last_doc = None
                self._last_sig = None
            return doc

    def _save(self, data: dict[str, Any]) -> None:
        payload = dict(data)
        with self._io_lock:
            if self._last_doc is not None and self._last_sig is not None and payload == self._last_doc:
                try:
                    st = os.lstat(self.path)
                except OSError:
                    st = None
                if (
                    st is not None
                    and stat.S_ISREG(st.st_mode)
                    and stat.S_IMODE(st.st_mode) == 0o600
                    and (st.st_mtime_ns, st.st_size) == self._last_sig
                ):
                    return
            atomic_write_json(self.path, payload, mode=0o600)
            self._last_doc = copy.deepcopy(payload)
            try:
                st = os.lstat(self.path)
                self._last_sig = (st.st_mtime_ns, st.st_size) if stat.S_ISREG(st.st_mode) else None
            except OSError:
                self._last_sig = None

    def _clear(self) -> None:
        with self._io_lock:
            self._last_doc = None
            self._last_sig = None
            with contextlib.suppress(FileNotFoundError):
                self.path.unlink()

    async def load(self) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._load)

    async def save(self, data: dict[str, Any]) -> None:
        await asyncio.to_thread(self._save, data)

    async def clear(self) -> None:
        await asyncio.to_thread(self._clear)

    def __repr__(self) -> str:
        return f"JsonFileTokenStore({str(self.path)!r})"


def redact(secret: str | None) -> str:
    """Safe-for-logs stand-in for a secret: never reveals content."""
    if not secret:
        return "<none>"
    return f"<redacted:{len(secret)}>"
