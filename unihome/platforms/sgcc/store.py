"""Atomic JSON store for cached State Grid balances, bills, and daily usage."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from unihome.core._io import atomic_write_json as _atomic_write_json


def atomic_write_json(
    path: Path,
    data: Any,
    *,
    indent: int | None = 2,
    separators: tuple[str, str] | None = None,
) -> None:
    """Atomically write *data* as JSON with 0o600 permissions, cleaning temp files on error."""
    _atomic_write_json(path, data, mode=0o600, indent=indent, trailing_newline=False, separators=separators)


class SgccStore:
    """Persist per-account 95598 history atomically so restarts keep statistics."""

    __slots__ = ("_data", "_last_raw", "_lock", "_path")

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._data: dict[str, Any] | None = None
        self._last_raw: bytes | None = None
        self._lock = threading.RLock()

    def load(self) -> dict[str, Any]:
        with self._lock:
            if self._data is not None:
                return self._data
            try:
                text = self._path.read_text(encoding="utf-8")
                raw = json.loads(text)
                if isinstance(raw, dict):
                    raw.setdefault("accounts", {})
                    raw.setdefault("meta", {})
                    self._data = raw
                    self._last_raw = text.encode("utf-8")
                    return raw
            except (OSError, ValueError):
                pass
            self._data = {"accounts": {}, "meta": {}}
            return self._data

    def save(self) -> None:
        with self._lock:
            data = self.load()
            raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if raw == self._last_raw:
                return
            atomic_write_json(self._path, data, indent=None, separators=(",", ":"))
            self._last_raw = raw

    def upsert_account(
        self,
        user_id: str,
        *,
        meta: dict[str, Any],
        balance: dict[str, Any],
        months: list[dict[str, Any]],
        daily: list[dict[str, Any]],
        synced_at: float,
        save: bool = True,
    ) -> dict[str, Any]:
        """Merge incoming daily and monthly rows by date/month and save."""
        with self._lock:
            root = self.load()
            accts = root.setdefault("accounts", {})
            is_new = user_id not in accts
            cur = accts.setdefault(user_id, {"meta": {}, "balance": {}, "months": {}, "daily": {}})
            changed = is_new or "synced_at" not in cur

            new_meta = dict(meta)
            if cur.get("meta") != new_meta:
                cur["meta"] = new_meta
                changed = True

            new_balance = dict(balance)
            if cur.get("balance") != new_balance:
                cur["balance"] = new_balance
                changed = True

            m_map: dict[str, dict[str, Any]] = cur.setdefault("months", {})
            for row in months:
                key = str(row.get("month") or "")
                if key:
                    val = dict(row)
                    if m_map.get(key) != val:
                        m_map[key] = val
                        changed = True

            d_map: dict[str, dict[str, Any]] = cur.setdefault("daily", {})
            for row in daily:
                key = str(row.get("date") or "")
                if key:
                    val = dict(row)
                    if d_map.get(key) != val:
                        d_map[key] = val
                        changed = True

            if changed:
                cur["synced_at"] = synced_at
            if save:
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

    def put_meta(self, key: str, value: Any, *, save: bool = True) -> None:
        with self._lock:
            meta = self.load().setdefault("meta", {})
            if key not in meta or meta[key] != value:
                meta[key] = value
            if save:
                self.save()
