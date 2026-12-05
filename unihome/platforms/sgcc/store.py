"""Atomic JSON store for cached State Grid balances, bills, and daily usage."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any


def atomic_write_json(path: Path, data: Any, *, indent: int | None = 2) -> None:
    """Atomically write *data* as JSON with 0o600 permissions, cleaning temp files on error."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=indent)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}-", suffix=".tmp", dir=target.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


class SgccStore:
    """Persist per-account 95598 history atomically so restarts keep statistics."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._data: dict[str, Any] | None = None
        self._lock = threading.RLock()

    def load(self) -> dict[str, Any]:
        with self._lock:
            if self._data is not None:
                return self._data
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    raw.setdefault("accounts", {})
                    raw.setdefault("meta", {})
                    self._data = raw
                    return raw
            except (OSError, ValueError):
                pass
            self._data = {"accounts": {}, "meta": {}}
            return self._data

    def save(self) -> None:
        with self._lock:
            atomic_write_json(self._path, self.load(), indent=2)

    def upsert_account(
        self,
        user_id: str,
        *,
        meta: dict[str, Any],
        balance: dict[str, Any],
        months: list[dict[str, Any]],
        daily: list[dict[str, Any]],
        synced_at: float,
    ) -> dict[str, Any]:
        """Merge incoming daily and monthly rows by date/month and save."""
        with self._lock:
            root = self.load()
            accts = root.setdefault("accounts", {})
            cur = accts.setdefault(user_id, {"meta": {}, "balance": {}, "months": {}, "daily": {}})
            cur["meta"] = dict(meta)
            cur["balance"] = dict(balance)
            cur["synced_at"] = synced_at

            m_map: dict[str, dict[str, Any]] = cur.setdefault("months", {})
            for row in months:
                key = str(row.get("month") or "")
                if key:
                    m_map[key] = dict(row)

            d_map: dict[str, dict[str, Any]] = cur.setdefault("daily", {})
            for row in daily:
                key = str(row.get("date") or "")
                if key:
                    d_map[key] = dict(row)

            self.save()
            return self.account_snapshot(user_id)

    def account_snapshot(self, user_id: str) -> dict[str, Any]:
        with self._lock:
            root = self.load()
            cur = (root.get("accounts") or {}).get(user_id) or {}
            months = [dict(cur.get("months", {})[k]) for k in sorted(cur.get("months", {}))]
            daily = [dict(cur.get("daily", {})[k]) for k in sorted(cur.get("daily", {}))]
            return {
                "user_id": user_id,
                "meta": dict(cur.get("meta") or {}),
                "balance": dict(cur.get("balance") or {}),
                "months": months,
                "daily": daily,
                "synced_at": cur.get("synced_at") or 0.0,
            }

    def list_account_ids(self) -> list[str]:
        with self._lock:
            return sorted((self.load().get("accounts") or {}).keys())

    def get_meta(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return (self.load().get("meta") or {}).get(key, default)

    def put_meta(self, key: str, value: Any) -> None:
        with self._lock:
            self.load().setdefault("meta", {})[key] = value
            self.save()
