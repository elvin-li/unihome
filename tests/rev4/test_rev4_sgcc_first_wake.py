"""R9 C2: the SGCC background loop wakes when the stored last sync goes stale.

Before the fix every start slept a full ``fresh_hours`` first, so an HA that restarts more often
than ``fresh_hours`` (updates, add-on restarts, power cuts) never synced on its own.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.unihome.ecosystems import sgcc_hub
from custom_components.unihome.ecosystems.sgcc_hub import SgccHub

CFG = {"enabled": True, "account": "13800009999", "password": "fake", "daily_budget": 1, "fresh_hours": 8}


class _Stop(Exception):
    pass


class _SleepSpy:
    """Stands in for ``asyncio`` inside sgcc_hub only; records the first sleep and stops."""

    def __init__(self) -> None:
        self.requested: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.requested.append(seconds)
        raise _Stop

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)


def _hub(tmp_path: Path, last_sync_at: float | None) -> SgccHub:
    hub = SgccHub(SimpleNamespace(config=None), SimpleNamespace(option=lambda k: CFG if k == "sgcc" else {}),
                  data_dir=tmp_path, api_factory=lambda **k: None)
    if last_sync_at is not None:
        hub._store.put_meta("last_sync_at", last_sync_at)
    return hub


async def _first_sleep(hub: SgccHub, monkeypatch: pytest.MonkeyPatch) -> float:
    spy = _SleepSpy()
    monkeypatch.setattr(sgcc_hub, "asyncio", spy)
    with pytest.raises(_Stop):
        await hub._loop()
    return spy.requested[0]


async def test_stale_last_sync_wakes_soon_after_start(tmp_path, monkeypatch):
    hub = _hub(tmp_path, time.time() - 3 * 86400)            # last sync three days ago
    assert await _first_sleep(hub, monkeypatch) == sgcc_hub.FIRST_WAKE_MIN_S


async def test_recent_last_sync_waits_only_for_the_rest_of_the_interval(tmp_path, monkeypatch):
    hub = _hub(tmp_path, time.time() - 6 * 3600)              # 2 of 8 hours left
    delay = await _first_sleep(hub, monkeypatch)
    assert 2 * 3600 - 60 <= delay <= 2 * 3600


async def test_never_synced_keeps_the_full_interval(tmp_path, monkeypatch):
    assert await _first_sleep(_hub(tmp_path, None), monkeypatch) == 8 * 3600
