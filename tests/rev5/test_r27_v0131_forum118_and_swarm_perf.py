"""Regression tests for v0.1.31 (Hassbian #118 fixes & 5-lane swarm perf optimizations)."""
from __future__ import annotations

import gzip
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.core.cloud import CloudAccountManager  # noqa: E402
from custom_components.unihome.const import DOMAIN  # noqa: E402
from custom_components.unihome.bridges.esphome import EspHomeHaBridge, _clean_hex_mac  # noqa: E402
from custom_components.unihome.core.latency_store import async_load_seeds  # noqa: E402
from tests.ha.conftest import hass  # noqa: E402, F401
from unihome.core.bus import PROP, EventBus  # noqa: E402
from unihome.core.hub import Hub  # noqa: E402
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind  # noqa: E402
from unihome.platforms.esphome import EspHomeManager  # noqa: E402
from unihome.router import TransportRouter  # noqa: E402
from unihome.transports.gateway_root.mqtt_bridge import (  # noqa: E402
    CODE_NO_VALUE,
    GatewayRootConfig,
    GatewayRootTransport,
)


def test_clean_hex_mac_rejects_partial_non_mac_strings() -> None:
    """Partial hex substrings like 'noritzcontroller' ('ce') must not match as a 12-hex MAC."""
    assert _clean_hex_mac("noritzcontroller") == ""
    assert _clean_hex_mac("AA:BB:CC:DD:EE:FF") == "aabbccddeeff"
    assert _clean_hex_mac("aabb-ccdd-ee11") == "aabbccddee11"


def test_esphome_reclaims_suffixed_entities_across_disabled_backup_deleted_and_collision(hass) -> None:
    """Hassbian 118#1: reclaim *_2 UniHome ESPHome IDs safely without overwriting active UniHome siblings."""
    from homeassistant.helpers import entity_registry as er

    ent_reg = er.async_get(hass)
    unihome_entry = SimpleNamespace(entry_id="unihome_entry_118")
    official_entry = SimpleNamespace(
        entry_id="official_noritz",
        domain="esphome",
        title="NoritzController",
        unique_id="11:22:33:44:55:66",
        data={"host": "noritzcontroller.local", "port": 6053},
        disabled_by="user",
        source="user",
    )
    hass.config_entries.entries[official_entry.entry_id] = official_entry

    # 1) Disabled official entity still holding base entity_id + UniHome _2 pre-connect
    old_ent = ent_reg.async_get_or_create(
        "binary_sensor",
        "esphome",
        "11:22:33:44:55:66/0/binary_sensor/Burning State",
        config_entry=official_entry,
        suggested_object_id="noritzcontroller_burning_state",
        original_name="Burning State",
        disabled_by="user",
    )
    ent_reg.async_update_entity(old_ent.entity_id, name="燃烧状态")
    uh_uid_1 = "esphome:11:22:33:44:55:66:binary_sensor:Burning State"
    ent_reg.async_get_or_create(
        "binary_sensor",
        DOMAIN,
        uh_uid_1,
        config_entry=unihome_entry,
        suggested_object_id="noritzcontroller_burning_state_2",
        original_name="Burning State",
    )

    # 2) Already-parked *_esphome_backup from v0.1.28 + stranded *_2
    bak_ent = ent_reg.async_get_or_create(
        "sensor",
        "esphome",
        "11:22:33:44:55:66/0/sensor/Water Flow",
        config_entry=official_entry,
        suggested_object_id="noritzcontroller_water_flow_esphome_backup",
        original_name="Water Flow",
        disabled_by="user",
    )
    ent_reg.async_update_entity(bak_ent.entity_id, icon="mdi:water")
    uh_uid_2 = "esphome:11:22:33:44:55:66:sensor:Water Flow"
    ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        uh_uid_2,
        config_entry=unihome_entry,
        suggested_object_id="noritzcontroller_water_flow_2",
        original_name="Water Flow",
    )

    # 3) Deleted official entry (holder is None) + stranded *_2
    uh_uid_3 = "esphome:11:22:33:44:55:66:switch:Power"
    ent_reg.async_get_or_create(
        "switch",
        DOMAIN,
        uh_uid_3,
        config_entry=unihome_entry,
        suggested_object_id="noritzcontroller_power_2",
        original_name="Power",
    )

    # 4) Two active UniHome nodes sharing sensor.strip_voltage -> *_2 MUST stay untouched
    ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        "esphome:AA:AA:AA:AA:AA:01:sensor:Voltage",
        config_entry=unihome_entry,
        suggested_object_id="strip_voltage",
        original_name="Voltage",
    )
    ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        "esphome:AA:AA:AA:AA:AA:02:sensor:Voltage",
        config_entry=unihome_entry,
        suggested_object_id="strip_voltage_2",
        original_name="Voltage",
    )

    mgr = EspHomeManager(persistent=False)
    rt = SimpleNamespace(hass=hass, esphome=mgr, entry=unihome_entry)
    bridge = EspHomeHaBridge(rt)
    for dom in ("binary_sensor", "sensor", "switch"):
        bridge.register_platform(dom, lambda _ents: None)

    reclaimed_bin = ent_reg.async_get("binary_sensor.noritzcontroller_burning_state")
    assert reclaimed_bin is not None and reclaimed_bin.unique_id == uh_uid_1
    assert reclaimed_bin.name == "燃烧状态"
    assert ent_reg.async_get("binary_sensor.noritzcontroller_burning_state_2") is None
    assert ent_reg.async_get("binary_sensor.noritzcontroller_burning_state_esphome_backup") is None
    assert ("binary_sensor", "esphome", "11:22:33:44:55:66/0/binary_sensor/Burning State") in ent_reg.deleted_entities

    reclaimed_flow = ent_reg.async_get("sensor.noritzcontroller_water_flow")
    assert reclaimed_flow is not None and reclaimed_flow.unique_id == uh_uid_2
    assert reclaimed_flow.icon == "mdi:water"
    assert ent_reg.async_get("sensor.noritzcontroller_water_flow_2") is None

    reclaimed_sw = ent_reg.async_get("switch.noritzcontroller_power")
    assert reclaimed_sw is not None and reclaimed_sw.unique_id == uh_uid_3
    assert ent_reg.async_get("switch.noritzcontroller_power_2") is None

    assert ent_reg.async_get("sensor.strip_voltage") is not None
    assert ent_reg.async_get("sensor.strip_voltage_2") is not None


@pytest.mark.asyncio
async def test_gateway_root_linp_hb01_mesh_protocol_and_latency_seed_cleanup(hass) -> None:
    """Hassbian 118#2: catalog-based Mesh fast path, cloud snapshot protocol inference, seed cleanup."""
    published: list[tuple[str, bytes]] = []

    class _NoPubMqtt:
        def on_message(self, _cb) -> None:
            pass

        def on_close(self, _cb) -> None:
            pass

        async def connect(self) -> None:
            pass

        async def subscribe(self, _topics) -> None:
            pass

        async def publish(self, topic: str, payload: bytes, *, qos: int = 0) -> None:
            published.append((topic, payload))

        async def disconnect(self) -> None:
            pass

    bus = EventBus()
    hb01 = DeviceInfo(
        did="1161972700",
        model="linp.sensor_occupy.hb01",
        protocol="",
        urn="",
        parent_did="gw1",
    )
    gw = DeviceInfo(did="gw1", model="lumi.gateway.mgl03", protocol="zigbee")
    tr = GatewayRootTransport(
        bus,
        GatewayRootConfig(
            host="192.0.2.50",
            gateway_did="gw1",
            devices=[gw, hb01],
            get_timeout=3.0,
        ),
        mqtt_client=_NoPubMqtt(),
    )
    await tr.start()
    try:
        assert tr._is_mesh_subdevice("1161972700") is True  # noqa: SLF001
        res = await tr.get_props([PropKey("1161972700", 2, 1)])
        assert res[0].code == CODE_NO_VALUE
        assert published == []
        assert tr.pop_op_rtt_ms("1161972700") == pytest.approx(0.2)
    finally:
        await tr.stop()

    mgr = CloudAccountManager(hass)
    mgr.data = {
        "devices": [
            {"did": "1161972700", "model": "linp.sensor_occupy.hb01", "name": "Occupy", "protocol": "", "urn": ""},
            {"did": "1161972701", "model": "linp.sensor_occupy.es2", "name": "ES2", "protocol": "", "urn": ""},
            {"did": "1161972702", "model": "zimi.plug.zncz01", "name": "Plug", "protocol": "", "urn": "urn:miot-spec-v2:device:outlet:0000A002:zimi-zncz01:2:0000C816"},
        ]
    }
    by_did = {d.did: d for d in mgr.devices()}
    assert by_did["1161972700"].protocol == "mesh"
    assert by_did["1161972701"].protocol == "ble"
    assert by_did["1161972702"].protocol == "mesh"

    # Strip poisoned gateway_root >= 2500ms latency seeds on load while keeping valid ones
    from homeassistant.helpers.storage import Store

    await Store(hass, 1, f"{DOMAIN}.latency_seeds").async_save({
        "seeds": {
            "1161972700": {"gateway_root": 3001.2, "cloud_http": 62.5},
            "lumi.ok": {"gateway_root": 12.4},
        }
    })
    router = TransportRouter([], bus)
    count = await async_load_seeds(hass, router)
    assert count == 2
    assert router._path_stats.get(("gateway_root", "1161972700")) is None  # noqa: SLF001
    assert router._path_stats[("cloud_http", "1161972700")].p50() == pytest.approx(62.5)  # noqa: SLF001
    assert router._path_stats[("gateway_root", "lumi.ok")].p50() == pytest.approx(12.4)  # noqa: SLF001


def test_swarm_perf_bundle_incremental_cards_and_hub_children_index() -> None:
    """Verify core gzip-9 headroom, O(1) incremental panel card repaints, and Hub.children() index."""
    fe = _ROOT / "custom_components" / "unihome" / "frontend"
    core_gz = sum(len(gzip.compress((fe / f).read_bytes(), 9)) for f in ("unihome-panel.js", "i18n.js", "mdi-icons.js"))
    assert core_gz < 52_850, f"Core bundle gz9 {core_gz} >= 52,850 B"

    from bench import panel as panel_bench

    if panel_bench.available():
        res = panel_bench.run_once(devices=200, rounds=5)
        assert "error" not in res, res
        assert res["push_cards"] <= 2, res
        assert res["hass_change_cards"] <= 2, res

    hub = Hub(EventBus(), router=SimpleNamespace())
    hub.merge_devices(
        TransportKind.CLOUD_HTTP,
        [
            DeviceInfo(did="gw1", model="lumi.gateway.mgl03"),
            DeviceInfo(did="c1", model="lumi.sensor_ht.v1", parent_did="gw1"),
            DeviceInfo(did="c2", model="lumi.sensor_ht.v1", parent_did="gw1"),
        ],
    )
    assert {d.did for d in hub.children("gw1")} == {"c1", "c2"}
    # Reparent c2 -> gw2 via a higher-rank transport source
    hub.merge_devices(
        TransportKind.XIAOMIHUB,
        [DeviceInfo(did="c2", model="lumi.sensor_ht.v1", parent_did="gw2")],
    )
    assert [d.did for d in hub.children("gw1")] == ["c1"]
    assert [d.did for d in hub.children("gw2")] == ["c2"]


def test_mdi_icons_svg_arc_flags_uncorrupted():
    """All packed MDI SVG paths parse cleanly with spec arc flags within 0..24 viewBox."""
    mdi_path = (
        Path(__file__).resolve().parents[2]
        / "custom_components"
        / "unihome"
        / "frontend"
        / "mdi-icons.js"
    )
    entries = re.findall(r'"([a-z0-9-]+)"\s*:\s*"([^"]+)"', mdi_path.read_text("utf-8"))
    assert len(entries) >= 80
    cmd_arity = {"M": 2, "L": 2, "T": 2, "H": 1, "V": 1, "S": 4, "Q": 4, "C": 6, "A": 7, "Z": 0}
    num_re = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
    by_key = dict(entries)
    assert "A2.2 2.2 0 0119.8 22" in by_key["power-socket-eu"]
    assert "0 119.8" not in by_key["power-socket-eu"]

    for key, d in entries:
        i, n = 0, len(d)
        cmd = ""
        while True:
            while i < n and d[i] in " \t\r\n,":
                i += 1
            if i >= n:
                break
            if d[i].isalpha():
                cmd = d[i]
                i += 1
                if cmd.upper() == "Z":
                    continue
            u = cmd.upper()
            assert u in cmd_arity, f"{key}: unknown SVG command {cmd!r}"
            if u == "A":
                vals = []
                for idx in range(7):
                    while i < n and d[i] in " \t\r\n,":
                        i += 1
                    if idx in (3, 4):
                        assert i < n and d[i] in "01", f"{key}: bad arc flag at {i}: {d[i:i+12]!r}"
                        i += 1
                    else:
                        m = num_re.match(d, i)
                        assert m is not None, f"{key}: expected num at {i}: {d[i:i+12]!r}"
                        i = m.end()
                        vals.append(float(m.group(0)))
                for v in vals:
                    assert -30.0 <= v <= 30.0, f"{key}: out-of-range arc value {v}"
            else:
                for _ in range(cmd_arity[u]):
                    while i < n and d[i] in " \t\r\n,":
                        i += 1
                    m = num_re.match(d, i)
                    assert m is not None, f"{key}: expected num at {i}: {d[i:i+12]!r}"
                    i = m.end()
                    v = float(m.group(0))
                    assert -30.0 <= v <= 30.0, f"{key}: out-of-range value {v}"
            if cmd == "M":
                cmd = "L"
            elif cmd == "m":
                cmd = "l"


def test_r119_standby_central_discovery_skipped():
    """Backup/standby _miot-central._tcp profiles are ignored during discovery."""
    import base64
    from custom_components.unihome.config_flow import _central_from_discovery

    def _mk_prof(role_byte: int, suite_byte: int) -> str:
        raw = bytearray(23)
        raw[1:9] = (123456789).to_bytes(8, "big")
        raw[9:17] = bytes.fromhex("0102030405060708")
        raw[20] = role_byte
        raw[22] = suite_byte
        return base64.b64encode(bytes(raw)).decode("ascii")

    backup = SimpleNamespace(
        host="192.168.31.222",
        port=18883,
        properties={"profile": _mk_prof(0x04, 0x02)},
    )
    primary = SimpleNamespace(
        host="192.168.31.1",
        port=18883,
        properties={"profile": _mk_prof(0x14, 0x02)},
    )
    assert _central_from_discovery(backup) is None
    assert _central_from_discovery(primary) == {"host": "192.168.31.1", "port": 18883}


def test_r119_runtime_standby_secondary_central_rows():
    """Secondary idle 0-device central_mips becomes standby when primary is connected."""
    from custom_components.unihome.runtime import UniHomeRuntime
    from unihome.core.types import TransportKind

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.excluded = set()
    rt.hub = SimpleNamespace(devices={})
    rt.entry = SimpleNamespace(options={})
    t1 = SimpleNamespace(
        kind=TransportKind.CENTRAL_MIPS,
        health=SimpleNamespace(connected=True, state="connected", rtt_ms_ewma=1.5, errors=0, last_error="", last_error_type=""),
        supports_push=True,
        channel="mtls",
        host="192.168.31.1",
        can_reach=lambda did: False,
        watched=[f"d{i}" for i in range(27)],
    )
    t2 = SimpleNamespace(
        kind=TransportKind.CENTRAL_MIPS,
        health=SimpleNamespace(
            connected=False,
            state="idle",
            rtt_ms_ewma=None,
            errors=6,
            last_error="connect failed: ConnectionRefusedError",
            last_error_type="ConnectionRefusedError",
        ),
        supports_push=True,
        channel="mtls",
        host="192.168.31.222",
        can_reach=lambda did: False,
        watched=[],
    )
    rt.stack = SimpleNamespace(
        transports=[t1, t2],
        status={},
        router=SimpleNamespace(name_of=lambda t: "central_mips" if t is t1 else "central_mips#2"),
        ble=None,
    )
    rows = rt.transport_rows()
    by_name = {r["name"]: r for r in rows}
    assert by_name["central_mips"]["state"] == "connected"
    assert by_name["central_mips#2"]["state"] == "standby"
    assert by_name["central_mips#2"]["errors"] == 0
    assert by_name["central_mips#2"]["last_error"] == ""

    # If NO primary central_mips is connected, preserve the real error so outages are visible.
    t1.health.connected = False
    t1.health.state = "idle"
    rows_down = rt.transport_rows()
    by_name_down = {r["name"]: r for r in rows_down}
    assert by_name_down["central_mips#2"]["state"] == "idle"
    assert by_name_down["central_mips#2"]["errors"] == 6


def test_r119_panel_renders_standby_without_red_error_or_raw_name():
    """Panel renders standby badge (no red error) and shows IP instead of central_mips#2."""
    import shutil
    import subprocess

    if shutil.which("node") is None:
        pytest.skip("node not installed")
    script = f"""
import assert from "node:assert/strict";
const defs = new Map();
globalThis.HTMLElement = class {{ attachShadow() {{ this.shadowRoot = {{ addEventListener() {{}} }}; return this.shadowRoot; }} }};
globalThis.customElements = {{ get: (k) => defs.get(k), define: (k, v) => defs.set(k, v) }};
await import(new URL("file://{_ROOT}/custom_components/unihome/frontend/unihome-panel.js").href);
const Ctor = defs.get("unihome-panel");
const p = new Ctor();
p._hass = {{ states: {{}}, locale: {{ language: "zh-Hant" }} }};
p._s.langPref = "zh";
p._s.devices = [];
p._s.status = {{
  counts: {{ devices: 27, online: 27, offline: 0, entities: 100 }},
  transports: [
    {{ name: "central_mips", kind: "central_mips", state: "connected", connected: true, rtt_ms: 1.5, errors: 0, devices: 27 }},
    {{ name: "central_mips#2", kind: "central_mips", state: "standby", connected: false, rtt_ms: null, errors: 6, last_error: "ConnectionRefusedError", devices: 0 }},
  ],
  hubs: {{
    central: [
      {{ name: "192.168.31.1", host: "192.168.31.1", state: "connected", channel: "mtls", rtt_ms: 2.2, devices: 27 }},
      {{ name: "central_mips#2", host: "192.168.31.222", state: "standby", channel: "mtls", rtt_ms: null, devices: 0 }},
    ],
  }},
}};
const pathsHtml = p._p_paths();
assert.ok(pathsHtml.includes("备机待命"), pathsHtml);
assert.ok(!pathsHtml.includes("ConnectionRefusedError"), pathsHtml);
const hubsHtml = p._p_hubs();
assert.ok(hubsHtml.includes("192.168.31.222"), hubsHtml);
assert.ok(!hubsHtml.includes(">central_mips#2<"), hubsHtml);
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


@pytest.mark.asyncio
async def test_r126_gateway_root_ignores_foreign_command_ack_zigbee_zero():
    """Foreign miio/command_ack polls (~5 min) must NOT overwrite closed Zigbee door sensors."""
    import json
    from unihome.transports.gateway_root.mqtt_bridge import MqttBridge

    class _FakeMqtt:
        def __init__(self) -> None:
            self.cb = None
            self.published: list[tuple[str, bytes]] = []

        def on_message(self, cb) -> None:
            self.cb = cb

        def on_close(self, _cb) -> None:
            pass

        async def connect(self) -> None:
            pass

        async def subscribe(self, _topics) -> None:
            pass

        async def publish(self, topic: str, payload: bytes, *, qos: int = 0) -> None:
            self.published.append((topic, payload))
            doc = json.loads(payload)
            if topic == "miio/command" and doc.get("method") == "set_properties" and self.cb is not None:
                self.cb(
                    "miio/command_ack",
                    json.dumps({
                        "id": doc["id"],
                        "result": [
                            {"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": 0}
                            for p in doc["params"]
                        ],
                    }).encode(),
                )

        async def disconnect(self) -> None:
            pass

    bus = EventBus()
    props: list[PropValue] = []
    bus.subscribe(PROP, props.append)
    gw = DeviceInfo(did="gw1", model="lumi.gateway.mgl03", protocol="wifi")
    door = DeviceInfo(did="lumi.158d0002", model="lumi.magnet.acn001", protocol="zigbee", parent_did="gw1")
    mqtt = _FakeMqtt()
    cfg = GatewayRootConfig(host="10.0.0.10", gateway_did="gw1", devices=[gw, door], get_timeout=1.0, set_timeout=1.0)
    bridge = MqttBridge(bus, mqtt, cfg)
    tr = GatewayRootTransport(bus, cfg, bridge=bridge)
    await tr.start()
    try:
        # Door closed: True reported via zigbee/send
        mqtt.cb("zigbee/send", json.dumps({
            "cmd": "report",
            "did": "lumi.158d0002",
            "mi_spec": [{"siid": 2, "piid": 1, "value": 1}],
        }).encode())
        cached = bridge.cache.get(("lumi.158d0002", 2, 1))
        assert cached is not None and cached.value == 1

        # Foreign gateway internal poll on miio/command_ack returns value=0 for the sleepy Zigbee sensor
        mqtt.cb("miio/command_ack", json.dumps({
            "id": 99999,
            "result": [{"did": "lumi.158d0002", "siid": 2, "piid": 1, "code": 0, "value": 0}],
        }).encode())
        assert bridge.cache[("lumi.158d0002", 2, 1)].value == 1
        assert not any(pv.key == PropKey("lumi.158d0002", 2, 1) and pv.value == 0 for pv in props)

        # Foreign miio/report RPC result for lumi.* is also ignored, while properties_changed updates normally
        mqtt.cb("miio/report", json.dumps({
            "id": 99998,
            "result": [{"did": "lumi.158d0002", "siid": 2, "piid": 1, "code": 0, "value": 0}],
        }).encode())
        assert bridge.cache[("lumi.158d0002", 2, 1)].value == 1

        # UniHome's own set_props write ack on miio/command_ack still resolves immediately
        res = await tr.set_props([PropValue(PropKey("gw1", 3, 22), True)])
        assert res[0].code == 0 and res[0].value is True
    finally:
        await tr.stop()


def test_sensor_float32_cleanup_and_router_entity_placement():
    """Float32 noise snaps cleanly while tiny energy stays intact; routers demote junk & fold in UI."""
    import shutil
    import subprocess
    from custom_components.unihome.sensor import _clean_sensor_float
    from unihome.core.entities import Platform, build_entities
    from unihome.core.spec import DeviceSpec, SpecAction, SpecEvent, SpecProperty, SpecService, Urn

    assert _clean_sensor_float(24.700001, None, "temperature") == 24.7
    assert _clean_sensor_float(24.299999, None, "temperature") == 24.3
    assert _clean_sensor_float(0.000006, 6, "energy") == 0.000006
    assert _clean_sensor_float(0.000006, None, "energy") == 0.000006

    spec = DeviceSpec(
        urn=Urn.parse("urn:miot-spec-v2:device:router:0000A036:xiaomi-rd08:1"),
        description="Router",
        services={
            2: SpecService(
                siid=2,
                urn=Urn.parse("urn:miot-spec-v2:service:router:0000782B:xiaomi-rd08:1"),
                description="路由器",
                properties={
                    1: SpecProperty(siid=2, piid=1, urn=Urn.parse("urn:miot-spec-v2:property:download-speed:00000001:xiaomi-rd08:1"), description="下载速度", format="uint32", access=("read", "notify"), unit="B/s"),
                    20: SpecProperty(siid=2, piid=20, urn=Urn.parse("urn:miot-spec-v2:property:connected-device-list:00000020:xiaomi-rd08:1"), description="路由器接入设备列表", format="string", access=("read",)),
                    21: SpecProperty(siid=2, piid=21, urn=Urn.parse("urn:miot-spec-v2:property:connect-device-ids:00000232:xiaomi-rd08:1"), description="Connect Device Ids", format="string", access=("read", "notify")),
                },
                events={
                    1: SpecEvent(siid=2, eiid=1, urn=Urn.parse("urn:miot-spec-v2:event:device-connected:00005001:xiaomi-rd08:1"), description="路由器设备接入", arguments=()),
                },
            ),
            5: SpecService(
                siid=5,
                urn=Urn.parse("urn:miot-spec-v2:service:indicator-light:00007803:xiaomi-rd08:1"),
                description="指示灯",
                properties={
                    1: SpecProperty(siid=5, piid=1, urn=Urn.parse("urn:miot-spec-v2:property:on:00000006:xiaomi-rd08:1"), description="开关", format="bool", access=("read", "write", "notify")),
                },
            ),
            7: SpecService(
                siid=7,
                urn=Urn.parse("urn:miot-spec-v2:service:virtual-service:00007899:xiaomi-rd08:1"),
                description="虚拟服务",
                actions={1: SpecAction(siid=7, aiid=1, urn=Urn.parse("urn:miot-spec-v2:action:post-event:00002801:xiaomi-rd08:1"), description="产生虚拟事件", in_=(1,))},
                events={1: SpecEvent(siid=7, eiid=1, urn=Urn.parse("urn:miot-spec-v2:event:virtual-event:00005099:xiaomi-rd08:1"), description="虚拟事件发生", arguments=())},
            ),
        },
    )
    ents = build_entities(spec, "xiaomi.router.rd08")
    keys = {e.key: e for e in ents}
    assert "notify_7_1" not in keys and "event_7_1" not in keys
    assert "sensor_2_20" not in keys and "sensor_2_21" not in keys
    assert keys["light_5"].disabled is True and keys["light_5"].primary is False
    assert keys["event_2_1"].disabled is True and keys["event_2_1"].options.get("entity_category") == "diagnostic"
    assert keys["sensor_2_1"].platform is Platform.SENSOR and keys["sensor_2_1"].options.get("entity_category") == "diagnostic"

    if shutil.which("node") is not None:
        script = f"""
import assert from "node:assert/strict";
const defs = new Map();
globalThis.HTMLElement = class {{ attachShadow() {{ this.shadowRoot = {{ addEventListener() {{}} }}; return this.shadowRoot; }} }};
globalThis.customElements = {{ get: (k) => defs.get(k), define: (k, v) => defs.set(k, v) }};
await import(new URL("file://{_ROOT}/custom_components/unihome/frontend/unihome-panel.js").href);
const Ctor = defs.get("unihome-panel");
const p = new Ctor();
p._hass = {{ states: {{
  "sensor.temp1": {{ state: "24.700001", attributes: {{ unit_of_measurement: "°C" }} }},
  "sensor.r1": {{ state: "12", attributes: {{}} }},
}}, locale: {{ language: "zh" }} }};
p._s.langPref = "zh";
p._s.status = {{ counts: {{ devices: 2, online: 2, offline: 0, entities: 2 }}, transports: [], hubs: {{}} }};
p._s.devices = [
  {{ did: "d1", name: "厨房温湿度", model: "linp.sensor_ht.ks2bb", room: "厨房", online: true, category: "sensor", ip: "", path: "xiaomihub", entities: [{{ platform: "sensor", entity_id: "sensor.temp1", primary: true, device_class: "temperature", unit: "°C" }}] }},
  {{ did: "r1", name: "客厅路由", model: "xiaomi.router.rd08", room: "客厅", online: true, category: "gateway", ip: "192.168.31.1", path: "central_mips", entities: [{{ platform: "sensor", entity_id: "sensor.r1", name: "路由器连接设备数", entity_category: "diagnostic" }}] }},
];
const devHtml = p._p_devices();
assert.ok(devHtml.includes("24.7"), devHtml);
assert.ok(!devHtml.includes("24.700001"), devHtml);
assert.ok(devHtml.includes("网络与路由"), devHtml);
assert.ok(!devHtml.includes('<h2>客厅<span class="pill num">'), devHtml);
const hubsHtml = p._p_hubs();
assert.ok(hubsHtml.includes("路由器节点") && hubsHtml.includes("192.168.31.1"), hubsHtml);
"""
        res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
        assert res.returncode == 0, res.stderr


@pytest.mark.asyncio
async def test_router_entity_registry_cleanup_on_add_device(hass) -> None:
    """Router migration prunes removed legacy entities and disables newly-demoted light_5 once."""
    from homeassistant.helpers import entity_registry as er

    from custom_components.unihome.entity import EntityManager
    from unihome.core.spec import DeviceSpec, SpecAction, SpecEvent, SpecProperty, SpecService, Urn

    spec = DeviceSpec(
        urn=Urn.parse("urn:miot-spec-v2:device:router:0000A036:xiaomi-rd08:1"),
        description="Router",
        services={
            2: SpecService(
                siid=2,
                urn=Urn.parse("urn:miot-spec-v2:service:router:00007864:xiaomi-rd08:1"),
                description="Router",
                properties={
                    1: SpecProperty(siid=2, piid=1, urn=Urn.parse("urn:miot-spec-v2:property:download-speed:0000009E:xiaomi-rd08:1"), description="Download Speed", format="uint32", access=("read", "notify")),
                    20: SpecProperty(siid=2, piid=20, urn=Urn.parse("urn:miot-spec-v2:property:connect-device-ids:00000232:xiaomi-rd08:1"), description="Connect Device Ids", format="string", access=("read", "notify")),
                },
                events={
                    1: SpecEvent(siid=2, eiid=1, urn=Urn.parse("urn:miot-spec-v2:event:device-connect:00005060:xiaomi-rd08:1"), description="Device Connect", arguments=()),
                },
            ),
            5: SpecService(
                siid=5,
                urn=Urn.parse("urn:miot-spec-v2:service:indicator-light:00007803:xiaomi-rd08:1"),
                description="Indicator Light",
                properties={
                    1: SpecProperty(siid=5, piid=1, urn=Urn.parse("urn:miot-spec-v2:property:on:00000006:xiaomi-rd08:1"), description="Switch Status", format="bool", access=("read", "write", "notify")),
                },
            ),
            7: SpecService(
                siid=7,
                urn=Urn.parse("urn:miot-spec-v2:service:virtual-service:000078E0:xiaomi-rd08:1"),
                description="Virtual Service",
                actions={1: SpecAction(siid=7, aiid=1, urn=Urn.parse("urn:miot-spec-v2:action:emit-virtual-event:000028A1:xiaomi-rd08:1"), description="Emit Virtual Event")},
                events={1: SpecEvent(siid=7, eiid=1, urn=Urn.parse("urn:miot-spec-v2:event:virtual-event:00005069:xiaomi-rd08:1"), description="Virtual Event", arguments=())},
            ),
        },
    )
    did = "729061043"
    bus = EventBus()
    hub = Hub(bus, TransportRouter([], bus))
    info = DeviceInfo(did=did, model="xiaomi.router.rd08", name="客厅路由", online=True)
    hub.merge_devices(TransportKind.CLOUD_HTTP, [info])
    hub._dev_specs[did] = spec  # noqa: SLF001

    ent_reg = er.async_get(hass)
    entry = SimpleNamespace(entry_id="unihome_r27_router", options={"hide_non_standard": True})
    for pf, uid in (
        ("switch", f"{did}_switch_5_1"),
        ("sensor", f"{did}_sensor_2_20"),
        ("notify", f"{did}_notify_7_1"),
        ("light", f"{did}_light_5"),
        ("sensor", f"{did}_sensor_2_1"),
        ("event", f"{did}_event_2_1"),
    ):
        ent_reg.async_get_or_create(pf, DOMAIN, uid, config_entry=entry, suggested_object_id=uid)

    async def _loc(_did, d):
        return d

    rt = SimpleNamespace(
        hass=hass,
        entry=entry,
        hub=hub,
        excluded=set(),
        option=lambda k, default=None: entry.options.get(k, default),
        localize=_loc,
        apply_display=lambda _did, d: d,
        schedule_device_names=lambda *_a, **_kw: None,
    )
    mgr = EntityManager(rt)  # type: ignore[arg-type]
    await mgr.async_add_device(did)

    assert ent_reg.async_get_entity_id("switch", DOMAIN, f"{did}_switch_5_1") is None
    assert ent_reg.async_get_entity_id("sensor", DOMAIN, f"{did}_sensor_2_20") is None
    assert ent_reg.async_get_entity_id("notify", DOMAIN, f"{did}_notify_7_1") is None

    light_eid = ent_reg.async_get_entity_id("light", DOMAIN, f"{did}_light_5")
    evt_eid = ent_reg.async_get_entity_id("event", DOMAIN, f"{did}_event_2_1")
    spd_eid = ent_reg.async_get_entity_id("sensor", DOMAIN, f"{did}_sensor_2_1")
    assert light_eid and ent_reg.async_get(light_eid).disabled_by == er.RegistryEntryDisabler.INTEGRATION
    assert evt_eid and ent_reg.async_get(evt_eid).disabled_by == er.RegistryEntryDisabler.INTEGRATION
    assert spd_eid and ent_reg.async_get(spd_eid).disabled_by is None

    # Subsequent restarts after user manually re-enables light_5 must preserve the user's choice
    ent_reg.async_update_entity(light_eid, disabled_by=None)
    mgr2 = EntityManager(rt)  # type: ignore[arg-type]
    await mgr2.async_add_device(did)
    assert ent_reg.async_get(light_eid).disabled_by is None




