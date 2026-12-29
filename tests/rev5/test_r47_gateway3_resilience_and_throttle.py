"""R47 tests: Gateway3 resilience, numeric sensor coalescing, and new converter coverage."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.const import DOMAIN  # noqa: E402
from custom_components.unihome.entity import UniHomeEntity  # noqa: E402
from custom_components.unihome.sensor import UniHomeSensor  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from tests.ha.conftest import light_info, plug_info  # noqa: E402
from tests.helpers import light_plug_harness  # noqa: E402
from unihome.ble import catalog as ble_cat  # noqa: E402
from unihome.core.bus import PROP, EventBus  # noqa: E402
from unihome.core.entities import EntityDesc, Platform, PropRef  # noqa: E402
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind  # noqa: E402
from unihome.transports.gateway_root.converters import ble, catalog, semantics, zigbee  # noqa: E402
from unihome.transports.gateway_root.converters.catalog import Conv  # noqa: E402
from unihome.transports.gateway_root.mqtt_bridge import (  # noqa: E402
    GatewayRootConfig,
    GatewayRootTransport,
    MqttBridge,
)
from unihome.transports.gateway_root.root import RootManager, guard_daemon_launch  # noqa: E402
from unihome.transports.gateway_root.shell import TelnetShell  # noqa: E402


# ---------------------------------------------------------------------------
# 1. Numeric sensor WS flood protection & entity label helpers
# ---------------------------------------------------------------------------


class _FakeRt:
    def __init__(self, values: dict[tuple[int, int], Any] | None = None) -> None:
        self.values: dict[tuple[int, int], Any] = dict(values or {})
        self.avail = True
        self.subs: list[Any] = []
        self.hub = SimpleNamespace(spec_for=lambda _did: None)

    def device_info(self, info: Any) -> dict[str, Any]:
        return {"identifiers": {(DOMAIN, info.did)}, "name": info.name}

    def value(self, _did: str, siid: int, piid: int) -> Any:
        return self.values.get((siid, piid))

    def available(self, _did: str) -> bool:
        return self.avail

    def value_list(self, _did: str, _siid: int, _piid: int) -> list[tuple[Any, str]]:
        return [(1, "Mode"), (2, "Mode"), (3, "Silent")]

    def subscribe(self, _did: str, cb: Any) -> Any:
        self.subs.append(cb)
        return lambda: self.subs.remove(cb)

    async def async_set(self, did: str, vals: dict[tuple[int, int], Any]) -> None:
        self.values.update(vals)


@pytest.mark.asyncio
async def test_numeric_sensor_coalesces_rapid_bursts_and_cleans_up_on_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import custom_components.unihome.entity as ent_mod

    monkeypatch.setattr(ent_mod, "_NUMERIC_SENSOR_COALESCE_S", 0.05)
    hass = HomeAssistant(str(tmp_path))

    rt = _FakeRt({(2, 1): 1.0})
    info = DeviceInfo(did="radar1", model="linp.sensor_occupy.hb01", name="Radar")
    desc = EntityDesc(
        platform=Platform.SENSOR,
        key="distance",
        name="Distance",
        siid=2,
        device_class="distance",
        unit="m",
        props={"value": PropRef(2, 1)},
    )
    ent = UniHomeSensor(rt, info, desc)
    ent.hass = hass
    await ent.async_added_to_hass()

    # First real value write fires immediately (0ms).
    rt.values[(2, 1)] = 1.5
    ent._on_push("prop", (2, 1))
    assert ent.__dict__.get("writes", 0) == 1

    # Unchanged snapshots short-circuit immediately without scheduling a timer.
    ent._on_push("prop", (2, 1))
    assert ent.__dict__.get("writes", 0) == 1
    assert ent._coalesce_handle is None

    # Rapid burst of 40 consecutive numeric ticks schedules one trailing timer.
    for i in range(40):
        rt.values[(2, 1)] = 2.0 + i * 0.05
        ent._on_push("prop", (2, 1))
    assert ent.__dict__.get("writes", 0) == 1
    handle = ent._coalesce_handle
    assert handle is not None

    # Trailing timer flushes once with the latest value.
    await asyncio.sleep(0.08)
    assert ent.__dict__.get("writes", 0) == 2
    assert ent._coalesce_handle is None
    assert ent.native_value == pytest.approx(2.0 + 39 * 0.05)

    # Removal cancels any pending coalescing timer cleanly.
    rt.values[(2, 1)] = 4.1
    ent._on_push("prop", (2, 1))
    assert ent._coalesce_handle is not None
    rt.values[(2, 1)] = 4.2
    ent._on_push("prop", (2, 1))
    assert ent.__dict__.get("writes", 0) == 2
    await ent.async_will_remove_from_hass()
    assert ent._coalesce_handle is None
    await asyncio.sleep(0.08)
    assert ent.__dict__.get("writes", 0) == 2


@pytest.mark.asyncio
async def test_instant_writes_preserved_for_controls_avail_and_optimistic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import custom_components.unihome.entity as ent_mod

    monkeypatch.setattr(ent_mod, "_NUMERIC_SENSOR_COALESCE_S", 0.5)
    hass = HomeAssistant(str(tmp_path))

    # Binary sensor / switch platforms write immediately on every toggle.
    rt = _FakeRt({(2, 1): False, (3, 1): 10.0})
    sw_info = DeviceInfo(did="sw1", model="lumi.plug", name="Plug")
    sw_desc = EntityDesc(platform=Platform.SWITCH, key="plug", name="Plug", siid=2, props={"on": PropRef(2, 1)})
    sw_ent = UniHomeEntity(rt, sw_info, sw_desc)
    sw_ent.hass = hass
    await sw_ent.async_added_to_hass()
    for val in (True, False, True, False):
        rt.values[(2, 1)] = val
        sw_ent._on_push("prop", (2, 1))
    assert sw_ent.__dict__.get("writes", 0) == 4
    assert sw_ent._coalesce_handle is None

    # Availability change on a throttled numeric sensor cancels pending coalesce and writes at 0ms.
    num_desc = EntityDesc(
        platform=Platform.SENSOR,
        key="power",
        name="Power",
        siid=3,
        device_class="power",
        unit="W",
        props={"value": PropRef(3, 1)},
    )
    num_ent = UniHomeSensor(rt, sw_info, num_desc)
    num_ent.hass = hass
    await num_ent.async_added_to_hass()
    rt.values[(3, 1)] = 20.0
    num_ent._on_push("prop", (3, 1))
    assert num_ent.__dict__.get("writes", 0) == 1
    rt.values[(3, 1)] = 25.0
    num_ent._on_push("prop", (3, 1))
    assert num_ent._coalesce_handle is not None
    rt.avail = False
    num_ent._on_push("avail", None)
    assert num_ent.__dict__.get("writes", 0) == 2
    assert num_ent._coalesce_handle is None

    # Optimistic write writes immediately even on a numeric entity.
    rt.avail = True
    num_ent._on_push("avail", None)
    w_before = num_ent.__dict__.get("writes", 0)
    await sw_ent.async_set_roles({"on": True})
    assert sw_ent.__dict__.get("writes", 0) >= 5
    await num_ent.async_set_roles({"value": 99.0})
    assert num_ent.__dict__.get("writes", 0) >= w_before + 1
    await num_ent.async_will_remove_from_hass()
    await sw_ent.async_will_remove_from_hass()


def test_entity_label_and_describe_helpers_dedup() -> None:
    rt = _FakeRt()
    info = DeviceInfo(did="d1", model="fake.mode.v1", name="Device")
    desc = EntityDesc(
        platform=Platform.SELECT,
        key="mode",
        name="Mode",
        siid=2,
        props={"value": PropRef(2, 1)},
        options={"value_labels": {1: "Focus", 2: "Focus", 3: "Quiet"}},
    )
    ent = UniHomeEntity(rt, info, desc)
    assert ent.label_of("value", 1) == "Focus (1)"
    assert ent.label_of("value", "2") == "Focus (2)"
    assert ent.label_of("value", 3) == "Quiet"
    assert ent.describe("value", "3") == "Silent"
    assert ent.lookup_label("value", "focus (2)") == 2
    assert ent.lookup_label("value", "silent") == 3
    assert ent.lookup("value", "silent") == 3
    with pytest.raises(ValueError, match="not a valid option"):
        ent.lookup("value", "missing")


# ---------------------------------------------------------------------------
# 2. Zigbee battery voltage normalization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected_mv,expected_pct",
    [
        (2950, 2950, 50),
        (3000, 3000, 60),
        (3050, 3050, 70),
        (3100, 3100, 80),
        (3.0, 3000, 60),
        (3.05, 3050, 70),
        (2.7, 2700, 0),
        (3.2, 3200, 100),
        (30, 3000, 60),
        (30.5, 3050, 70),
        (31, 3100, 80),
    ],
)
def test_bat_volt_normalizes_volts_decivolts_and_millivolts(
    raw: float | int, expected_mv: float | int, expected_pct: int
) -> None:
    conv = Conv("BatVoltConv", "battery", "sensor", "8.0.2008")
    out = semantics.decode(conv, raw)
    assert out["battery_voltage"] == expected_mv
    assert out["battery"] == expected_pct


def test_bat_volt_rejects_non_finite() -> None:
    conv = Conv("BatVoltConv", "battery", "sensor", "8.0.2008")
    assert semantics.decode(conv, float("nan")) == {}
    assert semantics.decode(conv, float("inf")) == {}
    assert semantics.decode(conv, None) == {}


# ---------------------------------------------------------------------------
# 3. Custom telnet username/password support
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_telnet_custom_username_password_and_no_credential_logs(caplog: Any) -> None:
    seen: dict[str, str] = {}

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"Gateway Login: ")
        await writer.drain()
        seen["user"] = (await reader.readline()).decode().strip()
        writer.write(b"Password: ")
        await writer.drain()
        seen["pass"] = (await reader.readline()).decode().strip()
        writer.write(b"admin@gw:~$ ")
        await writer.drain()
        cmd = (await reader.readline()).decode()
        assert "uname" in cmd
        writer.write(b"Linux gw\r\n__uh_done__ 0\r\nadmin@gw:~$ ")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    secret = "sUp3r-s3cr3t!"
    with caplog.at_level(logging.DEBUG):
        async with server:
            sh = TelnetShell("127.0.0.1", port=port, username="gwadmin", password=secret)
            assert secret not in repr(sh)
            assert "gwadmin" not in repr(sh)
            await sh.connect()
            res = await sh.run("uname -a")
            await sh.close()
    assert seen == {"user": "gwadmin", "pass": secret}
    assert res.stdout == "Linux gw" and res.exit_code == 0
    assert secret not in caplog.text and "gwadmin" not in caplog.text


@pytest.mark.asyncio
async def test_telnet_auth_failure_and_input_validation() -> None:
    with pytest.raises(ValueError):
        TelnetShell("127.0.0.1", username="bad\nuser")
    with pytest.raises(ValueError):
        TelnetShell("127.0.0.1", password="bad\rpass")

    async def handle_fail(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"login:")
        await writer.drain()
        await reader.readline()
        writer.write(b"Password:")
        await writer.drain()
        await reader.readline()
        writer.write(b"Login incorrect\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle_fail, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        sh = TelnetShell("127.0.0.1", port=port, username="gwadmin", password="wrong")
        with pytest.raises(PermissionError, match="authentication failed"):
            await sh.connect()


# ---------------------------------------------------------------------------
# 4. Duplicate daemon launch guard
# ---------------------------------------------------------------------------


def test_guard_daemon_launch_prevents_duplicate_processes(tmp_path: Path) -> None:
    cmd = guard_daemon_launch(
        "Z3GatewayHost",
        "touch launched.flag",
        extra_names=("Z3GatewayHost_MQTT",),
    )
    assert "pidof" in cmd and "pgrep" in cmd and "Z3GatewayHost" in cmd

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    flag = tmp_path / "launched.flag"

    def _mk(name: str, exit_code: int) -> None:
        p = bin_dir / name
        p.write_text(f"#!/bin/sh\nexit {exit_code}\n", encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IEXEC)

    # Case 1: already running -> pidof returns 0 -> launch command does NOT run.
    _mk("pidof", 0)
    _mk("pgrep", 1)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}
    import subprocess

    r1 = subprocess.run(["sh", "-c", cmd], cwd=str(tmp_path), env=env, check=False)
    assert r1.returncode == 0
    assert not flag.exists()

    # Case 2: not running -> both pidof & pgrep return 1 -> launch command runs.
    _mk("pidof", 1)
    r2 = subprocess.run(["sh", "-c", cmd], cwd=str(tmp_path), env=env, check=False)
    assert r2.returncode == 0
    assert flag.exists()

    # RootManager attach_plan & ensure_daemons include guarded mosquitto + Z3GatewayHost steps.
    mgr = RootManager()
    dev = DeviceInfo(did="gw1", model="lumi.gateway.mgl03", ip="10.0.0.5", token="0" * 32)
    attach = mgr.attach_plan(dev)
    joined = "\n".join(s.command for s in attach.steps)
    assert "mosquitto" in joined and "Z3GatewayHost" in joined
    assert "pidof" in joined and "pgrep" in joined

    guarded_plan = mgr.plan(dev, ensure_daemons=True)
    assert any("Z3GatewayHost" in s.command and "pidof" in s.command for s in guarded_plan.steps)


# ---------------------------------------------------------------------------
# 5. BLE Mesh group WAN-outage fallback & empty template_id guard
# ---------------------------------------------------------------------------


class _FakeMqtt:
    def __init__(self) -> None:
        self.cb: Any = None
        self.published: list[tuple[str, dict[str, Any]]] = []
        self.auto_ack: Any = None

    def on_message(self, cb: Any) -> None:
        self.cb = cb

    def on_close(self, _cb: Any) -> None:
        pass

    async def connect(self) -> None:
        pass

    async def subscribe(self, _topics: list[str]) -> None:
        pass

    async def publish(self, topic: str, payload: bytes, *, qos: int = 0) -> None:
        obj = json.loads(payload.decode("utf-8"))
        self.published.append((topic, obj))
        if callable(self.auto_ack):
            self.auto_ack(topic, obj)

    async def disconnect(self) -> None:
        pass


@pytest.mark.asyncio
async def test_ble_mesh_group_wan_outage_fallback_and_empty_template_id() -> None:
    bus = EventBus()
    props: list[PropValue] = []
    bus.subscribe(PROP, props.append)

    gw = DeviceInfo(did="gw1", model="lumi.gateway.mcn001", protocol="wifi")
    grp = DeviceInfo(did="group.77", model="1054", protocol="mesh_group")
    m1 = DeviceInfo(did="10001", model="2076", protocol="mesh")
    m2 = DeviceInfo(did="10002", model="2076", protocol="mesh")
    zdev = DeviceInfo(did="lumi.z1", model="lumi.sensor_ht", protocol="zigbee", parent_did="gw1")

    mqtt = _FakeMqtt()
    cfg = GatewayRootConfig(host="10.0.0.21", gateway_did="gw1", devices=[gw, grp, m1, m2, zdev], set_timeout=0.5)
    bridge = MqttBridge(bus, mqtt, cfg)
    tr = GatewayRootTransport(bus, cfg, bridge=bridge)

    def _respond(topic: str, obj: dict[str, Any]) -> None:
        if topic != cfg.miio_send_topic or obj.get("method") != "set_properties":
            return
        rid = obj["id"]
        target_did = obj["params"][0]["did"]
        if target_did == "group.77":
            ack = {"id": rid, "error": {"code": -30013, "message": "wan offline"}}
        else:
            ack = {
                "id": rid,
                "result": [
                    {"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": 0}
                    for p in obj["params"]
                ],
            }
        mqtt.cb("miio/command_ack", json.dumps(ack).encode("utf-8"))

    mqtt.auto_ack = _respond
    await tr.start()
    try:
        # 1) Cache observed mesh group member DIDs from miio/report.
        mqtt.cb(
            "miio/report",
            json.dumps({
                "method": "properties_changed",
                "params": [{"group_did": "group.77", "members": ["10001", "10002"]}],
            }).encode("utf-8"),
        )
        assert bridge.mesh_group_members_for("group.77") == ["10001", "10002"]

        # 2) Group write receives -30013 -> falls back to per-member local commands -> succeeds.
        res = await tr.set_props([PropValue(PropKey("group.77", 2, 1), True)])
        assert len(res) == 1 and res[0].code == 0 and res[0].value is True
        sent_dids = [p["did"] for _topic, obj in mqtt.published for p in obj.get("params", [])]
        assert sent_dids == ["group.77", "10001", "10002"]

        # 3) Empty template_id in Zigbee pairing metadata does not crash or drop device state.
        mqtt.cb(
            "zigbee/send",
            json.dumps({
                "cmd": "report",
                "did": "lumi.z1",
                "template_id": "",
                "params": [{"res_name": "0.1.85", "value": 2410}],
            }).encode("utf-8"),
        )
        assert bridge.devices["lumi.z1"].model == "lumi.sensor_ht"
        assert bridge.devices["lumi.z1"].online is True
        assert "template_id" not in bridge.devices["lumi.z1"].extra
        assert any(p.key.did == "lumi.z1" and p.value == pytest.approx(24.1) for p in props)

        # Valid template_id is saved cleanly.
        mqtt.cb(
            "zigbee/send",
            json.dumps({"cmd": "pair", "did": "lumi.z1", "template_id": "42"}).encode("utf-8"),
        )
        assert bridge.devices["lumi.z1"].extra["template_id"] == 42
    finally:
        await tr.stop()


# ---------------------------------------------------------------------------
# 6. Remove legacy via_device shim in runtime.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runtime_uses_via_device_id_directly_without_shim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from homeassistant.helpers import device_registry as dr

    hass_local, harness = light_plug_harness(str(tmp_path / "via_dev"))
    gw = plug_info(did="900", name="Gateway")
    child = light_info(did="901", parent_did="900", protocol="zigbee")
    harness.add(TransportKind.XIAOMIHUB, [child])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    reg = dr.async_get(hass_local)

    seen_calls: list[tuple[str, str | None]] = []

    def strict_update(device_id: str, *, area_id: str | None = None, via_device_id: str | None = None) -> Any:
        d = reg.devices[device_id]
        if area_id is not None:
            d.area_id = area_id
        if via_device_id is not None:
            d.via_device_id = via_device_id
            seen_calls.append((device_id, via_device_id))
        return d

    monkeypatch.setattr(reg, "async_update_device", strict_update)
    rt.hub.merge_devices(TransportKind.XIAOMIHUB, [gw])
    d_gw = rt.async_register_device(rt.hub.device("900"))
    d_child = reg.async_get_device({(DOMAIN, "901")})
    assert d_child is not None and d_child.via_device_id == d_gw.id
    assert (d_child.id, d_gw.id) in seen_calls


# ---------------------------------------------------------------------------
# 7. New device converter coverage
# ---------------------------------------------------------------------------


def test_new_device_converters_and_catalog_lookups() -> None:
    cat = catalog.load()

    # xiaomi.sensor_smoke.yg2 (alias to pdid 31418)
    assert cat.profile("xiaomi.sensor_smoke.yg2") is cat.profile(31418)
    assert any(e.key == "smoke" for e in ble_cat.entities_for("xiaomi.sensor_smoke.yg2"))

    # Door Lock E30 (pdid 18628 / loock.lock.h01lyk)
    assert cat.profile(18628) is cat.profile("loock.lock.h01lyk")
    p_e30, _ = cat.lookup(18628)  # type: ignore[misc]
    assert {e.key for e in ble_cat.entities_for(18628)} >= {"door", "battery", "action"}
    door_conv = next(c for c in p_e30.spec if c.mi == 19477)
    assert semantics.decode(door_conv, "1000") == {"door": "locked"}

    # Toothbrush T501 (pdid 8179 / xiaomi.toothbrush.t501)
    assert cat.profile(8179) is cat.profile("xiaomi.toothbrush.t501")
    t501_props, t501_events = ble.decode_ble_event(
        {
            "method": "_async.ble_event",
            "params": {
                "dev": {"did": "blt.3.t501"},
                "evt": [
                    {"eid": 4106, "edata": "5a"},
                    {"eid": 4115, "edata": "40"},
                    {"eid": 12291, "edata": "0155"},
                ],
            },
        },
        model=8179,
    )
    assert any(p.value == 90 for p in t501_props)
    assert any(p.value == 64 for p in t501_props)
    assert len(t501_events) == 1 and t501_events[0].args[0]["value"] == "finish"

    # xiaomi.switch.w2b, xiaomi.switch.2wpro2, xiaomi.switch.w3
    w2b = {e.key: e for e in ble_cat.entities_for("xiaomi.switch.w2b")}
    assert {"channel_1", "channel_2", "led", "action"} <= set(w2b)
    # upstream 21504 owns xiaomi.switch.2wpro2 since the 9d98b3a sync (keys migrated in legacy.py)
    w2p2 = {e.key: e for e in ble_cat.entities_for("xiaomi.switch.2wpro2")}
    assert {"switch_1", "switch_2", "power", "indicator_light", "action"} <= set(w2p2)
    w3 = {e.key: e for e in ble_cat.entities_for("xiaomi.switch.w3")}
    assert {"channel_1", "channel_2", "channel_3", "led", "action"} <= set(w3)

    # Yeelight Color Temp Bulb (pdid 28561 / yeelink.light.bulb1)
    assert cat.profile(28561) is cat.profile("yeelink.light.bulb1")
    yl_ents = {e.key: e for e in ble_cat.entities_for("yeelink.light.bulb1")}
    assert yl_ents["light"].platform is Platform.LIGHT
    assert "brightness" in yl_ents["light"].props and "color_temp" in yl_ents["light"].props

    # Aqara P1 Door/Window (lumi.magnet.ac01 / MCCGQ13LM)
    assert cat.profile("MCCGQ13LM") is cat.profile("lumi.magnet.ac01")
    p1_ents = {e.key: e for e in zigbee.entities_for("lumi.magnet.ac01")}
    assert {"contact", "battery", "open_time", "action"} <= set(p1_ents)

    # IKEA VINDSTYRKA E2112 & TRADFRI shortcut button
    vind = {e.key: e for e in zigbee.entities_for("VINDSTYRKA")}
    assert {"temperature", "humidity", "pm25", "voc_index"} <= set(vind)
    assert vind["pm25"].device_class == "pm25" and vind["pm25"].unit == "µg/m³"
    vind_props = zigbee.decode_report(
        {
            "cmd": "report",
            "did": "lumi.ikea1",
            "params": [
                {"res_name": "0.1.85", "value": 23.4},
                {"res_name": "0.2.85", "value": 48.2},
                {"res_name": "0.3.85", "value": 14},
                {"res_name": "0.4.85", "value": 115},
            ],
        },
        model="E2112",
    )
    assert len(vind_props) == 4

    sc = {e.key: e for e in zigbee.entities_for("TRADFRI SHORTCUT Button")}
    assert {"battery", "action"} <= set(sc)
    sc_evs = zigbee.decode_event(
        {"cmd": "report", "did": "lumi.ikea2", "params": [{"res_name": "13.1.85", "value": 1}]},
        model="E1812",
    )
    assert len(sc_evs) == 1 and sc_evs[0].args[0]["action"] == "single"
