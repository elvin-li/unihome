"""Tests for persistent ESPHome manager, updater, HA bridge, and >255 sensor guard."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

_STUBS = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
if _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

from custom_components.unihome.bridges.esphome import (  # noqa: E402
    EspHomeHaBridge,
    esphome_kind_for_info,
    esphome_unique_id,
)
from custom_components.unihome.sensor import UniHomeSensor  # noqa: E402
from unihome.platforms.esphome import (  # noqa: E402
    EspHomeManager,
    EspHomeNodeSpec,
    compare_version,
    get_esphome_versions,
    merge_esphome_specs,
    ota_update_node,
    upgrade_esphome_core,
)


class SensorInfo:
    def __init__(self, key: int, name: str, **kw) -> None:
        self.key = key
        self.name = name
        self.object_id = name.lower().replace(" ", "_")
        self.unit_of_measurement = kw.get("unit", "")
        self.accuracy_decimals = kw.get("decimals", 1)
        self.device_class = kw.get("device_class", "")
        self.state_class = kw.get("state_class", 1)
        self.entity_category = kw.get("entity_category", 0)
        self.disabled_by_default = kw.get("disabled_by_default", False)
        self.icon = kw.get("icon", "")


class TextSensorInfo(SensorInfo):
    pass


class BinarySensorInfo(SensorInfo):
    pass


class SwitchInfo(SensorInfo):
    def __init__(self, key: int, name: str, **kw) -> None:
        super().__init__(key, name, **kw)
        self.assumed_state = False


class NumberInfo(SensorInfo):
    def __init__(self, key: int, name: str, **kw) -> None:
        super().__init__(key, name, **kw)
        self.min_value = 0.0
        self.max_value = 100.0
        self.step = 1.0
        self.mode = 1


class ButtonInfo(SensorInfo):
    pass


class LightInfo(SensorInfo):
    def __init__(self, key: int, name: str, **kw) -> None:
        super().__init__(key, name, **kw)
        self.supported_color_modes = [3]
        self.min_mireds = 153.0
        self.max_mireds = 500.0
        self.effects = ["None", "Pulse"]


class SelectInfo(SensorInfo):
    def __init__(self, key: int, name: str, **kw) -> None:
        super().__init__(key, name, **kw)
        self.options = ["auto", "manual"]


class _PersistentFakeClient:
    def __init__(self, spec: EspHomeNodeSpec, *, fail_first: bool = False) -> None:
        self.spec = spec
        self.fail_first = fail_first
        self.attempts = 0
        self.connected = False
        self.cmds: list[tuple] = []
        self._cb = None
        self.infos = [
            SensorInfo(1, "B1.功率", unit="W", device_class="power", decimals=1),
            TextSensorInfo(2, "InfoLog"),
            BinarySensorInfo(3, "Status", device_class="connectivity", entity_category=2),
            SwitchInfo(4, "A1.开关"),
            NumberInfo(5, "Delay"),
            ButtonInfo(6, "Restart", entity_category=1),
            LightInfo(7, "LED"),
            SelectInfo(8, "Mode"),
        ]
        self.initial_states = [
            SimpleNamespace(key=1, state=42.5, missing_state=False),
            SimpleNamespace(key=2, state="x" * 300, missing_state=False),
            SimpleNamespace(key=3, state=True, missing_state=False),
            SimpleNamespace(key=4, state=True, missing_state=False),
            SimpleNamespace(key=5, state=15.0, missing_state=False),
            SimpleNamespace(key=7, state=True, brightness=0.5, color_mode=3, effect="Pulse"),
            SimpleNamespace(key=8, state="auto", missing_state=False),
        ]

    async def connect(self, login: bool = True) -> None:
        self.attempts += 1
        if self.fail_first and self.attempts == 1:
            raise OSError("temporary timeout")
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    async def device_info(self):
        return SimpleNamespace(
            name=self.spec.name,
            friendly_name=self.spec.friendly_name,
            mac_address=self.spec.mac or "AA:BB:CC:DD:EE:01",
            esphome_version="2026.10.1",
            compilation_time="2026-12-01",
            model="ESP32",
            manufacturer="Espressif",
            project_name="strip",
            project_version="1.0",
            suggested_area="Study",
        )

    async def list_entities_services(self):
        return self.infos, []

    def subscribe_states(self, cb) -> None:
        self._cb = cb
        for s in self.initial_states:
            cb(s)

    def push_state(self, st) -> None:
        if self._cb:
            self._cb(st)

    def switch_command(self, key: int, state: bool) -> None:
        self.cmds.append(("switch", key, state))
        self.push_state(SimpleNamespace(key=key, state=state, missing_state=False))

    def number_command(self, key: int, value: float) -> None:
        self.cmds.append(("number", key, value))
        self.push_state(SimpleNamespace(key=key, state=value, missing_state=False))

    def button_command(self, key: int) -> None:
        self.cmds.append(("button", key))

    def light_command(self, key: int, **kw) -> None:
        self.cmds.append(("light", key, kw))

    def select_command(self, key: int, option: str) -> None:
        self.cmds.append(("select", key, option))
        self.push_state(SimpleNamespace(key=key, state=option, missing_state=False))


def test_merge_esphome_specs_prefers_configured_and_dedups(tmp_path: Path) -> None:
    yml = tmp_path / "cmpower-w2.yaml"
    yml.write_text("esphome:\n  name: cmpower-w2\n", encoding="utf-8")
    yaml_specs = [
        EspHomeNodeSpec(
            node_id="cmpower-w2",
            name="cmpower-w2",
            friendly_name="YAML Strip",
            host="10.0.0.175",
            yaml_path=str(yml),
            noise_psk="oldpsk",
        ),
        EspHomeNodeSpec(
            node_id="extra-yaml",
            name="extra-yaml",
            friendly_name="Extra",
            host="10.0.0.99",
            yaml_path=str(tmp_path / "extra.yaml"),
        ),
    ]
    options = {
        "esphome": {
            "nodes": [
                {
                    "node_id": "study-printer",
                    "name": "study-printer",
                    "friendly_name": "Study Printer",
                    "host": "10.0.0.195",
                    "mac": "dc:4f:22:27:14:c2",
                    "noise_psk": "livepsk",
                    "yaml_path": str(yml),
                }
            ]
        }
    }
    merged = merge_esphome_specs(options, yaml_specs)
    assert len(merged) == 2
    by_id = {s.node_id: s for s in merged}
    assert "cmpower-w2" not in by_id  # deduplicated by yaml_path
    assert by_id["study-printer"].host == "10.0.0.195"
    assert by_id["study-printer"].mac == "DC:4F:22:27:14:C2"
    assert by_id["study-printer"].noise_psk == "livepsk"
    assert by_id["extra-yaml"].host == "10.0.0.99"


@pytest.mark.asyncio
async def test_persistent_manager_reconnects_skips_reaper_and_dispatches_cmds() -> None:
    clients: dict[str, _PersistentFakeClient] = {}

    def factory(spec: EspHomeNodeSpec):
        c = _PersistentFakeClient(spec, fail_first=True)
        clients[spec.node_id] = c
        return c

    mgr = EspHomeManager(idle_ttl_s=10.0, persistent=True, client_factory=factory, reconnect_retry_s=0.05)
    mgr.set_specs([
        EspHomeNodeSpec(
            node_id="study-printer",
            name="study-printer",
            friendly_name="Study Printer",
            host="10.0.0.195",
            mac="DC:4F:22:27:14:C2",
        )
    ])
    started = await mgr.start_persistent()
    assert started == ["study-printer"]

    for _ in range(40):
        if mgr.snapshot_node("study-printer")["connected"]:
            break
        await asyncio.sleep(0.02)

    snap = mgr.snapshot_node("study-printer")
    assert snap["connected"] is True
    assert snap["persistent"] is True
    assert snap["esphome_version"] == "2026.10.1"
    assert snap["entity_count"] == 8
    assert clients["study-printer"].attempts >= 2

    # Persistent nodes are never reaped by sweep_idle
    assert await mgr.sweep_idle(now=999999999.0) == []
    assert mgr.snapshot_node("study-printer")["connected"] is True

    # Dispatch commands across all interactive domains
    await mgr.send_switch("study-printer", 4, False)
    await mgr.send_number("study-printer", 5, 22.0)
    await mgr.send_button("study-printer", 6)
    await mgr.send_light("study-printer", 7, state=True, brightness=0.8)
    await mgr.send_select("study-printer", 8, "manual")

    cmds = clients["study-printer"].cmds
    assert ("switch", 4, False) in cmds
    assert ("number", 5, 22.0) in cmds
    assert ("button", 6) in cmds
    assert ("light", 7, {"state": True, "brightness": 0.8}) in cmds
    assert ("select", 8, "manual") in cmds

    await mgr.async_close()
    assert mgr.snapshot_node("study-printer")["connected"] is False


@pytest.mark.asyncio
async def test_esphome_ha_bridge_entities_unique_ids_and_nan_truncation() -> None:
    clients: dict[str, _PersistentFakeClient] = {}
    mgr = EspHomeManager(
        persistent=True,
        client_factory=lambda spec: clients.setdefault(spec.node_id, _PersistentFakeClient(spec)),
        reconnect_retry_s=0.05,
    )
    mgr.set_specs([
        EspHomeNodeSpec(
            node_id="n1",
            name="n1",
            friendly_name="Node 1",
            host="10.0.0.20",
            mac="dc:4f:22:27:14:c2",
        )
    ])
    rt = SimpleNamespace(esphome=mgr)
    bridge = EspHomeHaBridge(rt)

    added: dict[str, list] = {}
    for dom in ("sensor", "binary_sensor", "switch", "number", "button", "light", "select", "update"):
        bridge.register_platform(dom, lambda ents, d=dom: added.setdefault(d, []).extend(ents))

    await mgr.start_persistent()
    for _ in range(30):
        if mgr.snapshot_node("n1")["connected"]:
            break
        await asyncio.sleep(0.02)

    assert len(added["sensor"]) == 2
    by_uid = {e.unique_id: e for ents in added.values() for e in ents}

    assert esphome_kind_for_info(TextSensorInfo(2, "InfoLog")) == ("sensor", "text_sensor")
    assert esphome_unique_id("dc:4f:22:27:14:c2", "text_sensor", "InfoLog") in by_uid
    assert "esphome:DC:4F:22:27:14:C2:sensor:B1.功率" in by_uid
    assert "esphome:DC:4F:22:27:14:C2:binary_sensor:Status" in by_uid
    assert "esphome:DC:4F:22:27:14:C2:switch:A1.开关" in by_uid
    assert "esphome:DC:4F:22:27:14:C2:number:Delay" in by_uid
    assert "esphome:DC:4F:22:27:14:C2:button:Restart" in by_uid
    assert "esphome:DC:4F:22:27:14:C2:light:LED" in by_uid
    assert "esphome:DC:4F:22:27:14:C2:select:Mode" in by_uid
    assert "esphome:DC:4F:22:27:14:C2:update:firmware" in by_uid

    text_ent = by_uid["esphome:DC:4F:22:27:14:C2:text_sensor:InfoLog"]
    assert len(text_ent.native_value) == 255
    assert text_ent.native_value.endswith("...")
    assert text_ent.extra_state_attributes == {"full_value": "x" * 300}

    # NaN sensor value -> None (safe for HA recorder)
    num_sensor = by_uid["esphome:DC:4F:22:27:14:C2:sensor:B1.功率"]
    assert num_sensor.native_value == 42.5
    clients["n1"].push_state(SimpleNamespace(key=1, state=float("nan"), missing_state=False))
    assert num_sensor.native_value is None

    # Light entity properties + commands
    light_ent = by_uid["esphome:DC:4F:22:27:14:C2:light:LED"]
    assert light_ent.is_on is True
    assert light_ent.brightness == 128
    assert light_ent.effect == "Pulse"
    await light_ent.async_turn_off()
    assert ("light", 7, {"state": False}) in clients["n1"].cmds

    # Update entity reports live firmware version
    upd = by_uid["esphome:DC:4F:22:27:14:C2:update:firmware"]
    assert upd.installed_version == "2026.10.1"

    await mgr.disconnect("n1")
    assert num_sensor.available is False
    bridge.close()
    await mgr.async_close()


def test_unihome_sensor_truncates_over_255_chars() -> None:
    s = UniHomeSensor.__new__(UniHomeSensor)
    s._enum = False
    long_str = "[" + ",".join(f'"AA:BB:CC:00:00:{i:02X}"' for i in range(30)) + "]"
    assert len(long_str) > 255
    s.pv = lambda *_a, **_kw: long_str
    val = s.native_value
    assert isinstance(val, str) and len(val) == 255
    assert val.endswith("...")
    assert s.extra_state_attributes == {"full_value": long_str}


def test_compare_version_ordering() -> None:
    assert compare_version("2025.2.1", "2026.10.1") == -1
    assert compare_version("2026.10.1", "2026.10.1") == 0
    assert compare_version("2026.10.2", "2026.10.1") == 1
    assert compare_version("2026.10.1b1", "2026.10.1") == -1


@pytest.mark.asyncio
async def test_updater_ota_versions_and_upgrade_core(tmp_path: Path) -> None:
    yml = tmp_path / "node.yaml"
    yml.write_text("esphome:\n  name: node1\n", encoding="utf-8")
    calls: list[tuple[str, ...]] = []

    class _FakeProc:
        returncode = 0

        async def communicate(self):
            return b"Version: 2026.10.1\n", b""

        def kill(self) -> None:
            pass

        async def wait(self) -> int:
            return 0

    async def fake_exec(*args, **_kw):
        calls.append(tuple(str(a) for a in args))
        return _FakeProc()

    with (
        patch("unihome.platforms.esphome.updater.find_esphome_cli", return_value="/opt/homebrew/bin/esphome"),
        patch("unihome.platforms.esphome.updater.asyncio.create_subprocess_exec", side_effect=fake_exec),
        patch("unihome.platforms.esphome.updater._read_api_version", return_value="46.6.0"),
        patch("unihome.platforms.esphome.updater.shutil.which", return_value="/opt/homebrew/bin/brew"),
    ):
        vers = await get_esphome_versions(force=True)
        assert vers["cli_version"] == "2026.10.1"
        assert vers["api_version"] == "46.6.0"
        assert vers["homebrew"] is False

        # Cached hit doesn't re-run CLI
        count_before = len(calls)
        await get_esphome_versions(force=False)
        assert len(calls) == count_before

        # Fake IP host (198.18.x.x) must be omitted from --device flag
        res_fake = await ota_update_node(str(yml), host="10.0.0.10", cli_path="/opt/homebrew/bin/esphome")
        res_real = await ota_update_node(str(yml), host="198.18.0.10", cli_path="/opt/homebrew/bin/esphome")
        assert res_fake["ok"] and res_real["ok"]
        assert "--device" in calls[-2]
        assert "--device" not in calls[-1]

    # Case 1: True Homebrew Cellar CLI -> brew upgrade esphome + pip aioesphomeapi
    cellar_cli = tmp_path / "Cellar" / "esphome" / "2026.10.1" / "bin" / "esphome"
    cellar_cli.parent.mkdir(parents=True)
    cellar_cli.write_text("#!/opt/homebrew/Cellar/esphome/2026.10.1/libexec/bin/python\n", encoding="utf-8")
    with (
        patch("unihome.platforms.esphome.updater.find_esphome_cli", return_value=str(cellar_cli)),
        patch("unihome.platforms.esphome.updater.asyncio.create_subprocess_exec", side_effect=fake_exec),
        patch("unihome.platforms.esphome.updater._read_api_version", return_value="46.6.0"),
        patch("unihome.platforms.esphome.updater.shutil.which", return_value="/opt/homebrew/bin/brew"),
    ):
        calls.clear()
        vers_cellar = await get_esphome_versions(force=True)
        assert vers_cellar["homebrew"] is True
        up_cellar = await upgrade_esphome_core(cli_path=str(cellar_cli))
        assert up_cellar["ok"] is True
        assert any("brew" in c[0] and "upgrade" in c and "esphome" in c for c in calls)
        assert any("aioesphomeapi" in c for c in calls)

    # Case 2: Pip-installed CLI under /opt/homebrew/bin with EXTERNALLY-MANAGED marker
    py_root = tmp_path / "hb_py"
    fake_py = py_root / "bin" / "python3.14"
    fake_py.parent.mkdir(parents=True)
    fake_py.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_py.chmod(0o755)
    marker = py_root / "lib" / "python3.14" / "EXTERNALLY-MANAGED"
    marker.parent.mkdir(parents=True)
    marker.write_text("[externally-managed]\n", encoding="utf-8")
    pip_cli = py_root / "bin" / "esphome"
    pip_cli.write_text(f"#!{fake_py}\nimport sys\n", encoding="utf-8")
    pip_cli.chmod(0o755)
    with (
        patch("unihome.platforms.esphome.updater.find_esphome_cli", return_value=str(pip_cli)),
        patch("unihome.platforms.esphome.updater.asyncio.create_subprocess_exec", side_effect=fake_exec),
        patch("unihome.platforms.esphome.updater._read_api_version", return_value="46.6.0"),
        patch("unihome.platforms.esphome.updater.shutil.which", return_value="/opt/homebrew/bin/brew"),
    ):
        calls.clear()
        vers_pip = await get_esphome_versions(force=True)
        assert vers_pip["homebrew"] is False
        up_pip = await upgrade_esphome_core(cli_path=str(pip_cli))
        assert up_pip["ok"] is True
        assert any(
            c[0] == str(fake_py) and "--break-system-packages" in c and "esphome" in c
            for c in calls
        )
        assert any("aioesphomeapi" in c for c in calls)
        assert not any("brew" in c[0] for c in calls)


@pytest.mark.asyncio
async def test_setup_esphome_entities_uses_entry_runtime_data() -> None:
    from custom_components.unihome.bridges.esphome import async_setup_esphome_entities

    mgr = EspHomeManager(persistent=True)
    mgr.set_specs([
        EspHomeNodeSpec(
            node_id="n1",
            name="n1",
            friendly_name="Strip 1",
            host="10.0.0.21",
            mac="aa:bb:cc:dd:ee:02",
            yaml_path="/tmp/fake.yaml",
        )
    ])
    rt = SimpleNamespace(esphome=mgr)
    bridge = EspHomeHaBridge(rt)
    rt.esphome_bridge = bridge

    added: list = []
    hass = SimpleNamespace(data={})
    entry = SimpleNamespace(entry_id="e1", runtime_data=rt)
    await async_setup_esphome_entities(hass, entry, added.extend, "update")

    assert len(added) == 1
    assert added[0].unique_id == "esphome:AA:BB:CC:DD:EE:02:update:firmware"
    assert int(added[0].supported_features) != 0
    bridge.close()
    await mgr.async_close()


@pytest.mark.asyncio
async def test_restore_entity_fallback_and_cloud_blt_availability() -> None:
    from custom_components.unihome.binary_sensor import UniHomeBinarySensor
    from unihome.core.bus import AVAILABILITY, EventBus
    from unihome.core.types import DeviceInfo, TransportKind
    from unihome.transports.cloud.http_transport import CloudHttpTransport

    # Binary sensor restores "on" while live pv() is None, and clears once live pv() arrives
    bs = UniHomeBinarySensor.__new__(UniHomeBinarySensor)
    bs._invert = False
    bs._restored = None
    live_vals = [None]
    bs.pv = lambda *_a, **_kw: live_vals[0]
    bs.async_get_last_state = lambda: _coro(SimpleNamespace(state="on"))
    from custom_components.unihome.entity import UniHomeEntity

    orig_added = UniHomeEntity.async_added_to_hass
    UniHomeEntity.async_added_to_hass = lambda self: _coro(None)
    try:
        await bs.async_added_to_hass()
    finally:
        UniHomeEntity.async_added_to_hass = orig_added
    assert bs.is_on is True
    live_vals[0] = False
    assert bs.is_on is False
    assert bs._restored is None

    # cloud_http keeps emitting raw availability; UniHomeRuntime keeps passive blt.* available
    bus = EventBus()
    avail: list = []
    bus.subscribe(AVAILABILITY, avail.append)

    class _Api:
        async def device_list(self):
            return [
                DeviceInfo(did="blt.3.abc", model="lumi.flood.bmcn01", online=False),
                DeviceInfo(did="1001", model="lumi.switch", online=False),
            ]

    tr = CloudHttpTransport(bus, _Api())
    devs = await tr.list_devices()
    assert devs[0].online is False
    assert avail == [
        ("blt.3.abc", False, TransportKind.CLOUD_HTTP),
        ("1001", False, TransportKind.CLOUD_HTTP),
    ]

    from custom_components.unihome.runtime import UniHomeRuntime

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    by_did = {d.did: d for d in devs}
    rt.hub = SimpleNamespace(device=by_did.get)
    assert rt.available("blt.3.abc") is True
    assert rt.available("1001") is False


async def _coro(val):
    return val
