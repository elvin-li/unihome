"""Injected token persistence. Auth objects never decide where secrets live."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class TokenStore(Protocol):
    async def load(self) -> dict[str, Any] | None: ...
    async def save(self, data: dict[str, Any]) -> None: ...
    async def clear(self) -> None: ...


class MemoryTokenStore:
    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self._data = dict(data) if data else None
        self.saves = 0

    async def load(self) -> dict[str, Any] | None:
        return dict(self._data) if self._data else None

    async def save(self, data: dict[str, Any]) -> None:
        self._data = dict(data)
        self.saves += 1

    async def clear(self) -> None:
        self._data = None

    def __repr__(self) -> str:
        return f"MemoryTokenStore(has_token={self._data is not None})"


class JsonFileTokenStore:
    """One JSON file, mode 0600, atomic replace. Blocking I/O runs in a thread."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)

    def _load(self) -> dict[str, Any] | None:
        try:
            doc = json.loads(self.path.read_text("utf-8"))
        except (FileNotFoundError, ValueError, UnicodeDecodeError):
            return None
        return doc if isinstance(doc, dict) else None

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with contextlib.suppress(OSError):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, self.path)

    def _clear(self) -> None:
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
