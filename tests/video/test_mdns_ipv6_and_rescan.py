"""Regression tests for U22 P1: IPv6-only mDNS adverts and mDNS rescan after a failed port recheck."""
from __future__ import annotations

import asyncio
import socket
import sys
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.unihome.video import g2h as g2h_mod
from custom_components.unihome.video import manager as vm_mod
from custom_components.unihome.video.manager import VideoManager
from unihome.transports.cloud import MemoryTokenStore

ServiceInfo = pytest.importorskip("zeroconf").ServiceInfo

_MAC = "54:EF:44:C8:F3:0A"
_SID = "aqara_rtsp_54_ef_44_c8_f3_0a"


def _v6_info() -> ServiceInfo:
    return ServiceInfo(
        "_hap._tcp.local.",
        "Camera Hub G2H Pro-F30A._hap._tcp.local.",
        port=51827,
        addresses=[
            socket.inet_pton(socket.AF_INET6, "fe80::1"),
            socket.inet_pton(socket.AF_INET6, "2001:db8::5"),
        ],
        properties={"md": "lumi.camera.agl001", "ci": "17", "mac": "54:EF:44:C8:F3:0A"},
        server="g2hpro.local.",
    )


def test_info_to_mdns_row_keeps_ipv6_only_advert() -> None:
    row = g2h_mod._info_to_mdns_row("_hap._tcp.local.", "Camera Hub G2H Pro-F30A._hap._tcp.local.", _v6_info())
    assert row is not None
    assert row["ipv6_only"] is True
    assert row["host"] == "2001:db8::5"


def test_info_to_mdns_row_ipv4_unchanged() -> None:
    info = ServiceInfo(
        "_hap._tcp.local.",
        "Cam._hap._tcp.local.",
        port=51827,
        addresses=[socket.inet_aton("10.0.0.76"), socket.inet_pton(socket.AF_INET6, "2001:db8::5")],
        properties={"ci": "17"},
        server="cam.local.",
    )
    row = g2h_mod._info_to_mdns_row("_hap._tcp.local.", "Cam._hap._tcp.local.", info)
    assert row is not None
    assert row["host"] == "10.0.0.76"
    assert "ipv6_only" not in row


async def test_scan_keeps_ipv6_only_camera_and_drops_duplicate_when_ipv4_seen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    v6_row = g2h_mod._info_to_mdns_row("_hap._tcp.local.", "Camera Hub G2H Pro-F30A._hap._tcp.local.", _v6_info())
    records: list[dict[str, Any]] = [v6_row]

    async def _probe(_h: str, _ports: tuple[int, ...], *, timeout: float = 0.8) -> set[int]:
        return set()

    monkeypatch.setattr(g2h_mod, "_collect_mdns_sync", lambda *_a, **_k: list(records))
    monkeypatch.setattr(g2h_mod, "async_probe_host_ports", _probe)
    fake_zc = SimpleNamespace()

    async def _get_instance(_hass: Any) -> Any:
        return fake_zc

    import homeassistant.components as ha_components

    fake_ha_zc = SimpleNamespace(async_get_instance=_get_instance)
    monkeypatch.setitem(sys.modules, "homeassistant.components.zeroconf", fake_ha_zc)
    monkeypatch.setattr(ha_components, "zeroconf", fake_ha_zc, raising=False)
    out = await g2h_mod.async_scan_lan_video_candidates(SimpleNamespace(), timeout=0.4)
    assert len(out) == 1
    assert out[0]["ipv6_only"] is True
    assert out[0]["mac"].upper() == _MAC

    v4_row = dict(v6_row, host="10.0.0.76")
    v4_row.pop("ipv6_only")
    records.append(v4_row)
    out = await g2h_mod.async_scan_lan_video_candidates(SimpleNamespace(), timeout=0.4)
    assert [c["host"] for c in out] == ["10.0.0.76"]
    assert "ipv6_only" not in out[0]


def _make_mgr(host: str = "10.0.0.76") -> tuple[VideoManager, list[dict[str, Any]], dict[str, Any]]:
    opts: dict[str, Any] = {
        "video": {
            "enabled": True,
            "sources": {
                _SID: {
                    "id": _SID,
                    "kind": "aqara_rtsp",
                    "name": "客厅G2H Pro",
                    "host": host,
                    "port": 8554,
                    "path": "/1080p",
                    "mac": _MAC,
                    "enabled": True,
                }
            },
            "lock_cameras": {},
        }
    }
    saved: list[dict[str, Any]] = []
    rt = SimpleNamespace(
        options=opts,
        option=lambda k, d=None: opts.get(k, d),
        excluded=set(),
        _bridged_ha_cache={},
        panel_push=lambda *_a: None,
    )
    hass = SimpleNamespace(data={}, async_create_task=lambda c: asyncio.create_task(c))
    mgr = VideoManager(hass, SimpleNamespace(entry_id="e1", options=opts), rt, token_store=MemoryTokenStore())

    def _save(cfg: dict[str, Any]) -> None:
        saved.append(cfg)
        opts["video"] = cfg

    mgr._save_config = _save  # type: ignore[method-assign]
    mgr._sync_direct_registries = lambda: None  # type: ignore[method-assign]
    return mgr, saved, opts


def _v6_cand() -> dict[str, Any]:
    return {
        "id": _SID,
        "kind": "aqara_rtsp",
        "name": "客厅G2H Pro",
        "host": "2001:db8::5",
        "port": 8554,
        "path": "/1080p",
        "mac": _MAC,
        "discovery": "mdns",
        "ipv6_only": True,
    }


async def test_ipv6_only_mdns_counts_as_online_but_never_rewrites_saved_host() -> None:
    mgr, saved, opts = _make_mgr()
    mgr._mdns_cache = [_v6_cand()]
    mgr._host_open_ports["10.0.0.76"] = set()
    mgr._host_alive["10.0.0.76"] = False
    assert mgr.is_camera_lan_online(host="10.0.0.76") is True
    mgr._reconcile_saved_sources()
    assert all(c["sources"][_SID]["host"] == "10.0.0.76" for c in saved)
    assert opts["video"]["sources"][_SID]["host"] == "10.0.0.76"


async def test_failed_recheck_triggers_cooldown_limited_mdns_rescan_that_heals_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr, saved, opts = _make_mgr()
    scans: list[int] = []

    async def _scan(_hass: Any, *, timeout: float = 1.6) -> list[dict[str, Any]]:
        scans.append(1)
        return [dict(_v6_cand(), host="10.0.0.99", ipv6_only=False, rtsp_open=True)]

    async def _probe(_h: str, _ports: tuple[int, ...], *, timeout: float = 0.65) -> set[int]:
        return set()

    monkeypatch.setattr(vm_mod, "async_scan_lan_video_candidates", _scan)
    monkeypatch.setattr(vm_mod, "async_probe_host_ports", _probe)

    mgr._port_recheck_inflight.add("10.0.0.76")
    await mgr._async_recheck_host_ports("10.0.0.76", 8554)
    assert mgr._mdns_rescan_task is not None
    await mgr._mdns_rescan_task
    assert scans == [1]
    assert opts["video"]["sources"][_SID]["host"] == "10.0.0.99"
    assert saved

    await mgr.async_stop()


async def test_mdns_rescan_cooldown_per_host(monkeypatch: pytest.MonkeyPatch) -> None:
    mgr, _saved, _opts = _make_mgr()
    scans: list[int] = []

    async def _scan(_hass: Any, *, timeout: float = 1.6) -> list[dict[str, Any]]:
        scans.append(1)
        return []

    async def _probe(_h: str, _ports: tuple[int, ...], *, timeout: float = 0.65) -> set[int]:
        return set()

    monkeypatch.setattr(vm_mod, "async_scan_lan_video_candidates", _scan)
    monkeypatch.setattr(vm_mod, "async_probe_host_ports", _probe)
    for _ in range(3):
        await mgr._async_recheck_host_ports("10.0.0.76", 8554)
        if mgr._mdns_rescan_task is not None:
            await mgr._mdns_rescan_task
    assert scans == [1]
    wait_s = mgr._mdns_rescan_next_ts["10.0.0.76"] - vm_mod.time.monotonic()
    assert 290.0 <= wait_s <= 360.0
    await mgr.async_stop()


async def test_mdns_rescan_skips_unknown_hosts_and_respects_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    mgr, _saved, _opts = _make_mgr()
    scans: list[int] = []

    async def _scan(_hass: Any, *, timeout: float = 1.6) -> list[dict[str, Any]]:
        scans.append(1)
        return []

    monkeypatch.setattr(vm_mod, "async_scan_lan_video_candidates", _scan)
    mgr._maybe_schedule_mdns_rescan("10.0.0.200")
    assert mgr._mdns_rescan_task is None
    await mgr.async_stop()
    mgr._maybe_schedule_mdns_rescan("10.0.0.76")
    assert mgr._mdns_rescan_task is None
    assert scans == []
