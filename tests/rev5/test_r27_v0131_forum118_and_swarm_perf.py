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

from custom_components.unihome.cloud import CloudAccountManager  # noqa: E402
from custom_components.unihome.const import DOMAIN  # noqa: E402
from custom_components.unihome.esphome_bridge import EspHomeHaBridge, _clean_hex_mac  # noqa: E402
from custom_components.unihome.latency_store import async_load_seeds  # noqa: E402
from tests.ha.conftest import hass  # noqa: E402, F401
from unihome.core.bus import EventBus  # noqa: E402
from unihome.core.hub import Hub  # noqa: E402
from unihome.core.types import DeviceInfo, PropKey, TransportKind  # noqa: E402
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
    assert ent_reg.async_get("binary_sensor.noritzcontroller_burning_state_esphome_backup") is old_ent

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
            host="192.168.1.50",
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
    assert core_gz < 52_500, f"Core bundle gz9 {core_gz} >= 52,500 B"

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


