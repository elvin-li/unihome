"""Tests for smart poll suppression (fresh last_seen and poll_only_if_no_local)."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from custom_components.unihome import const as C
from custom_components.unihome import runtime as rt_mod
from custom_components.unihome.core import settings as S
from custom_components.unihome.runtime import LOCAL_KINDS, UniHomeRuntime
from unihome.core.types import TransportKind

from .conftest import light_info, plug_info


class _WallClock:
    """Stand-in for ``runtime.time`` with a fake ``time()`` for the runtime module only.

    Patching ``time.time`` itself would also move the clock for every other module and thread
    (event loop helpers, pytest, background tasks) while the test runs."""

    def __init__(self, now) -> None:
        self._now = now

    def time(self) -> float:
        return self._now() if callable(self._now) else self._now[0]

    def __getattr__(self, name: str):
        return getattr(time, name)


def test_poll_only_if_no_local_default_schema_and_settings_roundtrip():
    assert C.DEFAULT_OPTIONS["poll_only_if_no_local"] is False
    assert C.merged_options(None)["poll_only_if_no_local"] is False

    field = next(f for f in S.schema() if f["key"] == "poll_only_if_no_local")
    assert field["type"] == "bool"
    assert field["default"] is False
    assert field["section"] == "paths"
    assert {"zh", "en"} <= set(field["label"])
    assert {"zh", "en"} <= set(field["help"])

    assert S.flat_options({})["poll_only_if_no_local"] is False
    stored = S.apply_flat({"poll_only_if_no_local": True}, {})
    assert stored["poll_only_if_no_local"] is True
    assert S.flat_options(stored)["poll_only_if_no_local"] is True

    with pytest.raises(S.SettingsError):
        S.apply_flat({"poll_only_if_no_local": "yes"}, {})


async def test_fresh_last_seen_suppresses_poll_and_stale_polls_normally(hass, harness, monkeypatch):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()], push=False)
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    rt._poll_interval = 60

    now_wall = [10_000.0]
    monkeypatch.setattr(rt_mod, "time", _WallClock(now_wall))

    refreshed: list[str] = []

    async def fake_refresh(did: str) -> None:
        refreshed.append(did)

    monkeypatch.setattr(rt.hub, "refresh", fake_refresh)

    # 1001 seen 10s ago (< 60 * 0.85 = 51s): suppressed. 1002 seen 55s ago (>= 51s): polled.
    rt.last_seen["1001"] = now_wall[0] - 10.0
    rt.last_seen["1002"] = now_wall[0] - 55.0
    assert await rt.async_poll_once() == 1
    assert refreshed == ["1002"]

    # Advance wall clock so 1001 is now stale (52s old >= 51s): both poll.
    refreshed.clear()
    now_wall[0] += 42.0
    assert await rt.async_poll_once() == 2
    assert set(refreshed) == {"1001", "1002"}


async def test_fresh_last_seen_uses_30s_floor_and_manual_poll_interval_zero_still_polls(
    hass, harness, monkeypatch
):
    harness.add(TransportKind.XIAOMIHUB, [light_info()], push=False)
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    rt._poll_interval = 10

    now_wall = [20_000.0]
    monkeypatch.setattr(rt_mod, "time", _WallClock(now_wall))

    refreshed: list[str] = []

    async def fake_refresh(did: str) -> None:
        refreshed.append(did)

    monkeypatch.setattr(rt.hub, "refresh", fake_refresh)

    # Floor is max(10, 30) = 30s -> threshold 25.5s. Seen 20s ago is still fresh.
    rt.last_seen["1001"] = now_wall[0] - 20.0
    assert await rt.async_poll_once() == 0
    assert refreshed == []

    # Seen 26s ago (>= 25.5s) is stale -> polls normally.
    now_wall[0] += 6.0
    assert await rt.async_poll_once() == 1
    assert refreshed == ["1001"]

    # When poll_interval == 0 (manual poll), fresh last_seen does not suppress polling.
    refreshed.clear()
    rt._poll_interval = 0
    rt.last_seen["1001"] = now_wall[0] - 1.0
    assert await rt.async_poll_once() == 1
    assert refreshed == ["1001"]


class _StubTransport:
    def __init__(self, kind: TransportKind, reachable: set[str], *, push: bool = False) -> None:
        self.kind = kind
        self._reachable = set(reachable)
        self.supports_push = push

    def can_reach(self, did: str) -> bool:
        return did in self._reachable


def _stub_runtime(
    transports: list[_StubTransport],
    sources_by_did: dict[str, list[TransportKind]],
    *,
    poll_only_if_no_local: bool | None = None,
    poll_interval: int = 60,
    last_seen: dict[str, float] | None = None,
) -> tuple[UniHomeRuntime, list[str]]:
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    refreshed: list[str] = []

    async def fake_refresh(did: str) -> None:
        refreshed.append(did)

    rt.stack = SimpleNamespace(transports=transports, router=None)
    rt.hub = SimpleNamespace(
        devices={did: SimpleNamespace(did=did) for did in sources_by_did},
        sources=lambda did: list(sources_by_did.get(did, ())),
        refresh=fake_refresh,
    )
    rt.excluded = set()
    rt._poll_interval = poll_interval
    if last_seen is not None:
        rt.last_seen = last_seen
    if poll_only_if_no_local is not None:
        rt.entry = SimpleNamespace(options={"poll_only_if_no_local": poll_only_if_no_local})
    return rt, refreshed


async def test_poll_only_if_no_local_skips_local_and_polls_cloud_only(monkeypatch):
    assert {"xiaomihub", "gateway_root", "central_mips", "miio_lan", "ble", "esphome_mesh"} == LOCAL_KINDS
    now_wall = 30_000.0
    monkeypatch.setattr(rt_mod, "time", _WallClock(lambda: now_wall))

    local_lan = _StubTransport(TransportKind.MIIO_LAN, {"d_local"}, push=False)
    cloud = _StubTransport(TransportKind.CLOUD_HTTP, {"d_local", "d_cloud"}, push=False)
    sources = {
        "d_local": [TransportKind.MIIO_LAN, TransportKind.CLOUD_HTTP],
        "d_cloud": [TransportKind.CLOUD_HTTP],
    }

    rt, refreshed = _stub_runtime(
        [local_lan, cloud],
        sources,
        poll_only_if_no_local=True,
        poll_interval=60,
        last_seen={"d_local": now_wall - 120.0, "d_cloud": now_wall - 120.0},
    )

    assert await rt.async_poll_once() == 1
    assert refreshed == ["d_cloud"]

    # If the local transport can no longer reach d_local, polling falls back to polling it.
    refreshed.clear()
    local_lan._reachable.discard("d_local")
    assert await rt.async_poll_once() == 2
    assert set(refreshed) == {"d_local", "d_cloud"}


async def test_poll_only_if_no_local_false_polls_stale_non_push_local_devices(monkeypatch):
    now_wall = 40_000.0
    monkeypatch.setattr(rt_mod, "time", _WallClock(lambda: now_wall))

    local_lan = _StubTransport(TransportKind.MIIO_LAN, {"d_local"}, push=False)
    cloud = _StubTransport(TransportKind.CLOUD_HTTP, {"d_cloud"}, push=False)
    sources = {
        "d_local": [TransportKind.MIIO_LAN],
        "d_cloud": [TransportKind.CLOUD_HTTP],
    }

    rt, refreshed = _stub_runtime(
        [local_lan, cloud],
        sources,
        poll_only_if_no_local=False,
        poll_interval=60,
        last_seen={"d_local": now_wall - 120.0, "d_cloud": now_wall - 120.0},
    )

    assert await rt.async_poll_once() == 2
    assert set(refreshed) == {"d_local", "d_cloud"}


async def test_poll_once_is_safe_on_bare_new_mock():
    local_lan = _StubTransport(TransportKind.MIIO_LAN, {"d_local"}, push=False)
    rt, refreshed = _stub_runtime(
        [local_lan],
        {"d_local": [TransportKind.MIIO_LAN]},
        poll_only_if_no_local=None,
        poll_interval=0,
        last_seen=None,
    )
    assert await rt.async_poll_once() == 1
    assert refreshed == ["d_local"]
