"""Tests for central SSH WS commands, secret redaction, entity dedup, and batch runtime snapshot."""
from __future__ import annotations

import asyncio

import pytest

from custom_components.unihome import diagnostics, panel
from custom_components.unihome.core import stack_adapter
from custom_components.unihome.core.redact import MASK, REDACTED
from unihome.core import bus as topics
from unihome.core.types import TransportKind
from unihome.transports.central_mips.ssh_bridge import CentralSshProbe

from .conftest import light_info, plug_info


@pytest.fixture
async def loaded(hass, harness):
    harness.add(
        TransportKind.XIAOMIHUB,
        [light_info(), plug_info()],
        state={("1001", 2, 1): False, ("1001", 2, 2): 10, ("1002", 2, 1): False, ("1002", 3, 2): 0.0},
    )
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    return entry, harness.entities(entry), harness.transports[TransportKind.XIAOMIHUB]


async def test_entity_deduplicates_unchanged_prop_and_avail_pushes(hass, loaded):
    entry, ents, t = loaded
    power = ents["1002_sensor_3_2"]
    w0 = power.writes
    # First real value change -> 1 HA state write
    t.emit("1002", 3, 2, 42.5)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert power.writes == w0 + 1
    # Repeated identical value -> deduplicated, 0 additional HA state writes
    t.emit("1002", 3, 2, 42.5)
    t.emit("1002", 3, 2, 42.5)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert power.writes == w0 + 1
    # Identical availability True -> deduplicated
    t.bus.publish(topics.AVAILABILITY, ("1002", True, TransportKind.XIAOMIHUB))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert power.writes == w0 + 1
    # Real availability drop False -> writes once
    t.bus.publish(topics.AVAILABILITY, ("1002", False, TransportKind.XIAOMIHUB))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert power.writes == w0 + 2
    # Unchanged "prop" with payload=None is deduplicated; "display" forces a full refresh
    entry.runtime_data._notify("1002", "prop", None)
    assert power.writes == w0 + 2
    entry.runtime_data._notify("1002", "display", None)
    assert power.writes == w0 + 3


async def test_devices_payload_batches_router_snapshot_once(hass, loaded, monkeypatch):
    entry, _ents, _t = loaded
    rt = entry.runtime_data
    calls = {"n": 0}
    orig = rt.stack.router.snapshot

    def counted(dids=None):
        calls["n"] += 1
        return orig(dids)

    monkeypatch.setattr(rt.stack.router, "snapshot", counted)
    payload = rt.devices_payload()
    assert len(payload["devices"]) == 2
    assert calls["n"] == 1


async def test_ws_central_ssh_probe_save_clear_and_diagnostics_redaction(hass, loaded, ws, monkeypatch):
    entry, _ents, _t = loaded
    import unihome.transports.central_mips.ssh_bridge as sb

    async def fake_probe(cfg):
        return CentralSshProbe(
            reachable=True,
            host=cfg.host,
            model="RD08",
            ports=[1883, 18883],
            local_mips_port=1883,
            plaintext_available=True,
            has_socat=True,
            central_running=True,
            recommended_mode="lan_direct",
        )

    monkeypatch.setattr(sb, "probe_central_ssh", fake_probe)

    # 1) Non-admin rejected
    _, _, err_non = await ws("unihome/central_ssh_probe", admin=False, host="10.0.0.2")
    assert err_non[0] == "unauthorized"

    # 2) Injection host rejected
    conn_bad, mid_bad, err_bad = await ws("unihome/central_ssh_probe", host="-oProxyCommand=bad")
    assert mid_bad in conn_bad.errors and err_bad[0] == "invalid_settings"

    # 3) Valid read-only probe succeeds
    conn_pr, mid_pr, res_pr = await ws("unihome/central_ssh_probe", host="10.0.0.2", user="root")
    assert mid_pr in conn_pr.results and res_pr["reachable"] is True and res_pr["recommended_mode"] == "lan_direct"

    # 4) Save config with password -> password stored, never echoed
    secret_pw = "my-router-ssh-secret-123"
    conn_sv, mid_sv, res_sv = await ws(
        "unihome/central_ssh_save",
        enabled=True,
        host="10.0.0.2",
        port=22,
        user="root",
        password=secret_pw,
        mode="lan_direct",
        plaintext=True,
    )
    assert mid_sv in conn_sv.results
    res_ssh = res_sv["central_ssh"]
    assert res_ssh["enabled"] is True and res_ssh["has_password"] is True and "password" not in res_ssh
    assert entry.options["central_ssh"]["password"] == secret_pw
    await hass.async_block_till_done()

    # 5) Re-save with MASK preserves stored password
    conn_kp, mid_kp, res_kp = await ws(
        "unihome/central_ssh_save",
        enabled=True,
        host="10.0.0.2",
        password=MASK,
        mode="ssh_tunnel",
    )
    assert mid_kp in conn_kp.results and res_kp["central_ssh"]["has_password"] is True
    assert entry.options["central_ssh"]["password"] == secret_pw
    await hass.async_block_till_done()
    assert entry.options["central_ssh"]["mode"] == "ssh_tunnel"
    await hass.async_block_till_done()

    # 6) Diagnostics redacts password and masks IP
    diag = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    assert secret_pw not in str(diag)
    assert diag["entry"]["options"]["central_ssh"]["password"] == REDACTED
    assert diag["entry"]["options"]["central_ssh"]["host"] == "10.0.0.x"

    # 7) Status payload exposes secret-free central_ssh
    st = entry.runtime_data.status_payload()
    assert st["hubs"]["central_ssh"]["has_password"] is True
    assert "password" not in st["hubs"]["central_ssh"]

    # 8) Clear wipes password and disables
    conn_cl, mid_cl, res_cl = await ws("unihome/central_ssh_clear")
    assert mid_cl in conn_cl.results and res_cl["ok"] is True
    assert res_cl["central_ssh"]["enabled"] is False
    assert res_cl["central_ssh"]["has_password"] is False
    assert entry.options["central_ssh"]["password"] == ""
    await hass.async_block_till_done()


def test_stack_adapter_forwards_central_ssh_options():
    opts = stack_adapter.to_stack_options({
        "central_ssh": {"enabled": True, "host": "10.0.0.2", "mode": "ssh_tunnel", "plaintext": True}
    })
    assert opts["transports"]["central_mips"]["options"]["ssh"]["host"] == "10.0.0.2"
    # Disabled SSH is not injected
    opts2 = stack_adapter.to_stack_options({"central_ssh": {"enabled": False, "host": "10.0.0.2"}})
    assert "ssh" not in (opts2["transports"].get("central_mips") or {}).get("options", {})


def test_panel_version_caches():
    v1 = panel._version()
    v2 = panel._version()
    assert v1 == v2 and isinstance(v1, str) and len(v1) > 0


async def test_enum_sensor_returns_none_for_out_of_options_value(hass, harness, monkeypatch):
    from custom_components.unihome.sensor import UniHomeSensor
    from unihome.core.entities import EntityDesc, Platform, PropRef

    harness.add(TransportKind.XIAOMIHUB, [light_info()], state={("1001", 2, 2): 1})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    t = harness.transports[TransportKind.XIAOMIHUB]
    t.emit("1001", 2, 2, 1)
    desc = EntityDesc(
        platform=Platform.SENSOR, key="mode", name="Mode", siid=2,
        device_class="enum", props={"value": PropRef(2, 2)},
    )
    ent = UniHomeSensor(rt, light_info(), desc)
    monkeypatch.setattr(ent, "vlist", lambda role="value": [(0, "Off"), (1, "On")])
    assert ent.native_value == "On"
    t.emit("1001", 2, 2, 99)
    assert ent.native_value is None


async def test_trim_memory_handles_executor_future_without_create_task(hass, harness, monkeypatch):
    harness.add(TransportKind.XIAOMIHUB, [light_info()], state={("1001", 2, 1): False})
    entry = await harness.setup()
    rt = entry.runtime_data
    called = []
    rt.hub.specs = type("_S", (), {"trim_caches": staticmethod(lambda: called.append(1))})()
    loop = asyncio.get_running_loop()

    def fake_exec(fn):
        fn()
        f = loop.create_future()
        f.set_result(None)
        return f

    def strict_create_task(coro):
        if not asyncio.iscoroutine(coro):
            raise TypeError("a coroutine was expected")
        return asyncio.create_task(coro)

    monkeypatch.setattr(hass, "async_add_executor_job", fake_exec, raising=False)
    monkeypatch.setattr(hass, "async_create_task", strict_create_task, raising=False)
    rt._trim_memory()
    assert called == [1]
