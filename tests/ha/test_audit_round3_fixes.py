"""Regression tests for Round 3 deep audit fixes (pure offline, zero sockets)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.unihome.ai.control import AiManager
from custom_components.unihome.ecosystems.matter_bridge import _normalize_config
from custom_components.unihome.ecosystems.proactive_diagnostics import (
    async_collect_proactive_diagnostics,
)
from custom_components.unihome.ecosystems.sgcc_sensor import SgccSensorBridge
from custom_components.unihome.ws.panel import ws_device_extended_detail


# ---------------------------------------------------------------------------
# 1. proactive_diagnostics: HAP shard_summary + include_qr=False
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_proactive_diagnostics_reads_shard_summary_and_skips_qr() -> None:
    calls: list[dict[str, Any]] = []

    class _FakeHap:
        def status(self, *, include_qr: bool = True) -> dict[str, Any]:
            calls.append({"include_qr": include_qr})
            return {
                "running": True,
                "bridge_name": "UniHome SmartCore Bridge",
                "room_bridges_enabled": True,
                "metrics": {},
                "shard_summary": {
                    "primary_entities": 0,
                    "sub_bridge_entities": 180,
                },
            }

    hass = SimpleNamespace(states=SimpleNamespace(async_all=lambda: []))
    rt = SimpleNamespace(
        hub=SimpleNamespace(devices={}),
        smartcore=SimpleNamespace(hap=_FakeHap()),
    )
    res = await async_collect_proactive_diagnostics(hass, rt)
    assert calls == [{"include_qr": False}]
    hc = res["hap_capacity"]
    assert hc["accessory_count"] == 180
    assert hc["needs_sharding"] is True
    assert hc["recommended_shards"] == 2
    assert hc["room_bridges_enabled"] is True


@pytest.mark.asyncio
async def test_proactive_diagnostics_hap_status_fallback_no_kwarg() -> None:
    class _LegacyStubHap:
        def status(self) -> dict[str, Any]:
            return {
                "running": True,
                "bridge_name": "Legacy",
                "metrics": {"accessory_count": 42},
                "shard_summary": {},
            }

    hass = SimpleNamespace(states=SimpleNamespace(async_all=lambda: []))
    rt = SimpleNamespace(
        hub=SimpleNamespace(devices={}),
        smartcore=SimpleNamespace(hap=_LegacyStubHap()),
    )
    res = await async_collect_proactive_diagnostics(hass, rt)
    assert res["hap_capacity"]["accessory_count"] == 42
    assert res["hap_capacity"]["needs_sharding"] is False
    assert res["hap_capacity"]["recommended_shards"] == 1


# ---------------------------------------------------------------------------
# 2. SgccSensorBridge: close() cancels in-flight refresh & guards post-close
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_sgcc_sensor_bridge_close_cancels_inflight_refresh() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    added: list[Any] = []
    unsub_calls = 0

    class _FakeHub:
        def __init__(self) -> None:
            self.hass = SimpleNamespace(
                async_create_task=lambda coro: asyncio.create_task(coro)
            )
            self._cb: Any = None

        def add_listener(self, cb: Any) -> Any:
            self._cb = cb

            def _unsub() -> None:
                nonlocal unsub_calls
                unsub_calls += 1

            return _unsub

        async def _run_blocking(self, fn: Any) -> Any:
            started.set()
            await release.wait()
            return fn()

        def account_records(self) -> dict[str, dict[str, Any]]:
            return {"acc_new": {"tag": "0001", "balance": 12.3}}

    hub = _FakeHub()
    bridge = SgccSensorBridge(hub, added.extend, initial_records={})
    assert bridge.is_ecosystem_active is True

    bridge._on_sync()
    await started.wait()
    task = bridge._refresh_task
    assert task is not None and not task.done()

    bridge.close()
    assert bridge.is_ecosystem_active is False
    assert unsub_calls == 1

    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert added == []
    assert bridge.record("acc_new") is None

    # Subsequent sync notifications after close must be ignored.
    bridge._on_sync()
    assert bridge._refresh_task is None


@pytest.mark.asyncio
async def test_sgcc_sensor_bridge_close_atomic_unsub_and_coalesce() -> None:
    calls = 0
    gate = asyncio.Event()

    class _FakeHub:
        def __init__(self) -> None:
            self.hass = SimpleNamespace(
                async_create_task=lambda coro: asyncio.create_task(coro)
            )

        def add_listener(self, _cb: Any) -> Any:
            def _boom() -> None:
                raise RuntimeError("unsub boom")

            return _boom

        async def _run_blocking(self, fn: Any) -> Any:
            nonlocal calls
            calls += 1
            if calls == 1:
                await gate.wait()
            return fn()

        def account_records(self) -> dict[str, dict[str, Any]]:
            return {}

    bridge = SgccSensorBridge(_FakeHub(), lambda _ents: None, initial_records={})
    bridge._on_sync()
    await asyncio.sleep(0)
    # Second sync while first is in-flight should coalesce into _refresh_pending.
    bridge._on_sync()
    assert bridge._refresh_pending is True
    gate.set()
    await asyncio.sleep(0.05)
    assert calls == 2

    with pytest.raises(RuntimeError, match="unsub boom"):
        bridge.close()
    assert bridge._unsub is None
    assert bridge.is_ecosystem_active is False


# ---------------------------------------------------------------------------
# 3. matter_bridge: _normalize_config handles NaN / Inf safely
# ---------------------------------------------------------------------------

def test_matter_bridge_normalize_config_non_finite_floats() -> None:
    cfg = _normalize_config(
        {
            "bridge_port": float("nan"),
            "passcode": float("inf"),
            "discriminator": float("-inf"),
            "vendor_id": float("nan"),
            "product_id": float("inf"),
        }
    )
    assert cfg["bridge_port"] == 5540
    assert cfg["passcode"] == 20202021
    assert cfg["discriminator"] == 3840
    assert cfg["vendor_id"] == 0xFFF1
    assert cfg["product_id"] == 0x8000


# ---------------------------------------------------------------------------
# 4. AiManager.compile_rule preserves pre-existing saved ai_rules
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_ai_manager_compile_rule_preserves_existing_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    existing_rule = {
        "id": "rule_existing",
        "name": "Existing rule",
        "enabled": False,
        "trigger": {"kind": "time", "at": "08:00"},
        "actions": [],
    }
    compiled_rule = {
        "id": "rule_new",
        "name": "New rule",
        "enabled": False,
        "trigger": {"kind": "time", "at": "09:00"},
        "actions": [],
    }
    saved_options: list[dict[str, Any]] = []

    class _FakeEntry:
        def __init__(self) -> None:
            self.options: dict[str, Any] = {
                "ai": {"enabled": True},
                "ai_rules": [existing_rule],
            }

    entry = _FakeEntry()

    class _FakeConfigEntries:
        def async_update_entry(self, ent: Any, *, options: dict[str, Any]) -> None:
            ent.options = dict(options)
            saved_options.append(dict(options))

    hass = SimpleNamespace(
        data={},
        config_entries=_FakeConfigEntries(),
        loop=asyncio.get_running_loop(),
    )
    bus = SimpleNamespace(subscribe=lambda *_a, **_kw: (lambda: None))
    hub = SimpleNamespace(
        devices={},
        spec_for=lambda _did: None,
        cached=lambda _key: None,
    )
    rt = SimpleNamespace(
        entry=entry,
        hub=hub,
        bus=bus,
        language="zh",
        applied_options={},
        option=lambda k, d=None: entry.options.get(k, d),
    )

    mgr = AiManager(hass, rt)
    # Simulate _book not yet instantiated before compile_rule runs.
    assert mgr._book is None

    async def _fake_compile_rule(_svc: Any, _text: str, _lang: str | None) -> dict[str, Any]:
        return dict(compiled_rule)

    async def _fake_ensure_ready() -> None:
        return None

    import unihome.ai.rules as rules_mod

    monkeypatch.setattr(rules_mod, "compile_rule", _fake_compile_rule)
    monkeypatch.setattr(mgr, "ensure_ready", _fake_ensure_ready)

    res = await mgr.compile_rule("每天九点提醒", "zh")
    assert res["id"] == "rule_new"
    assert saved_options
    stored_ids = {r["id"] for r in saved_options[-1]["ai_rules"]}
    assert stored_ids == {"rule_existing", "rule_new"}


# ---------------------------------------------------------------------------
# 5. ws_device_extended_detail: Mapping / None stack.transports
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_ws_device_extended_detail_handles_mapping_and_none_transports() -> None:
    results: list[tuple[int, dict[str, Any]]] = []

    class _Conn:
        def __init__(self) -> None:
            self.user = SimpleNamespace(is_admin=True)
            self.tasks: list[asyncio.Task[Any]] = []

        def send_result(self, mid: int, payload: dict[str, Any]) -> None:
            results.append((mid, payload))

        def send_error(self, mid: int, code: str, msg: str) -> None:
            raise AssertionError(f"unexpected error {code}: {msg}")

    class _BleTr:
        kind = "ble"
        _rust_engine = object()

        def rust_engine_stats(self) -> dict[str, Any]:
            return {"frames": 99}

        def proxy_observations_for(self, mac: str) -> dict[str, Any]:
            return {"proxy_a": {"rssi": -55, "mac": mac}}

    info = SimpleNamespace(model="m.ble.1", urn="urn:test", protocol="ble", mac="AA:BB:CC:DD:EE:FF")
    rt_map = SimpleNamespace(
        hub=SimpleNamespace(device=lambda did: info if did == "blt.1" else None),
        stack=SimpleNamespace(transports={"lan": SimpleNamespace(kind="lan"), "ble": _BleTr()}),
        route=lambda _did: {"kind": "ble"},
    )
    hass_map = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda _d: [SimpleNamespace(runtime_data=rt_map)]
        )
    )
    conn1 = _Conn()
    ws_device_extended_detail(hass_map, conn1, {"id": 1, "did": "blt.1"})
    await asyncio.gather(*conn1.tasks)
    assert len(results) == 1
    assert results[0][1]["ble_engine"] == {"frames": 99}
    assert results[0][1]["proxy_rssi"] == {"proxy_a": {"rssi": -55, "mac": "AA:BB:CC:DD:EE:FF"}}

    rt_none = SimpleNamespace(
        hub=SimpleNamespace(device=lambda _did: None),
        stack=SimpleNamespace(transports=None),
    )
    hass_none = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda _d: [SimpleNamespace(runtime_data=rt_none)]
        )
    )
    conn2 = _Conn()
    ws_device_extended_detail(hass_none, conn2, {"id": 2, "did": "blt.1"})
    await asyncio.gather(*conn2.tasks)
    assert len(results) == 2
    assert results[1][1]["ok"] is True
    assert results[1][1]["ble_engine"] == {}
