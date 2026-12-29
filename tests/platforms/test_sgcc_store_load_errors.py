"""Regression tests: SgccStore must never clobber history.json after a failed load."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from unihome.platforms.sgcc.store import SgccStore

_OLD = {
    "accounts": {"u1": {"meta": {}, "balance": {}, "months": {}, "daily": {"2026-01-01": {"date": "2026-01-01", "kwh": 5}}}},
    "meta": {},
}


def _upsert(store: SgccStore) -> None:
    store.upsert_account(
        "u2",
        meta={"name": "n"},
        balance={"b": 1},
        months=[],
        daily=[{"date": "2026-02-01", "kwh": 1}],
        synced_at=1.0,
    )


def test_read_error_does_not_overwrite_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "history.json"
    original = json.dumps(_OLD)
    path.write_text(original, encoding="utf-8")
    real_read = Path.read_text
    fail = {"on": True}

    def flaky_read(self: Path, *a, **kw):
        if self == path and fail["on"]:
            raise PermissionError(13, "Permission denied")
        return real_read(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", flaky_read)
    store = SgccStore(path)
    _upsert(store)
    assert real_read(path, encoding="utf-8") == original

    # The failure is not cached: once the file is readable again the history is kept.
    fail["on"] = False
    _upsert(store)
    data = json.loads(real_read(path, encoding="utf-8"))
    assert set(data["accounts"]) == {"u1", "u2"}
    assert data["accounts"]["u1"]["daily"]["2026-01-01"]["kwh"] == 5


def test_corrupt_json_is_preserved(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "history.json"
    path.write_text("{not json", encoding="utf-8")
    store = SgccStore(path)
    with caplog.at_level(logging.WARNING):
        _upsert(store)
    backups = list(tmp_path.glob("history.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{not json"
    assert set(json.loads(path.read_text(encoding="utf-8"))["accounts"]) == {"u2"}
    assert any("corrupt" in r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING)


def test_normal_paths_unchanged(tmp_path: Path) -> None:
    missing = tmp_path / "new" / "history.json"
    store = SgccStore(missing)
    assert store.load() == {"accounts": {}, "meta": {}}
    _upsert(store)
    assert set(json.loads(missing.read_text(encoding="utf-8"))["accounts"]) == {"u2"}

    path = tmp_path / "history.json"
    path.write_text(json.dumps(_OLD), encoding="utf-8")
    store2 = SgccStore(path)
    _upsert(store2)
    assert set(json.loads(path.read_text(encoding="utf-8"))["accounts"]) == {"u1", "u2"}
    assert not list(tmp_path.glob("*.corrupt-*"))
