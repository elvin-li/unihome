"""Atomic JSON store for cached State Grid balances, bills, and daily usage."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


class SgccStore:
    """Persist per-account 95598 history atomically so restarts keep statistics."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._data: dict[str, Any] | None = None

    def load(self) -> dict[str, Any]:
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
        data = self.load()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self._path)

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
        root = self.load()
        cur = (root.get("accounts") or {}).get(user_id) or {}
        months = [cur.get("months", {})[k] for k in sorted(cur.get("months", {}))]
        daily = [cur.get("daily", {})[k] for k in sorted(cur.get("daily", {}))]
        return {
            "user_id": user_id,
            "meta": dict(cur.get("meta") or {}),
            "balance": dict(cur.get("balance") or {}),
            "months": months,
            "daily": daily,
            "synced_at": cur.get("synced_at") or 0.0,
        }

    def list_account_ids(self) -> list[str]:
        return sorted((self.load().get("accounts") or {}).keys())

    def get_meta(self, key: str, default: Any = None) -> Any:
        return (self.load().get("meta") or {}).get(key, default)

    def put_meta(self, key: str, value: Any) -> None:
        self.load().setdefault("meta", {})[key] = value
        self.save()
