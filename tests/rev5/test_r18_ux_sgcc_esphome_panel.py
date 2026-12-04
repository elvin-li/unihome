"""Regression tests for v0.1.24 (Issue #61 DeviceInfo dataclass, SGCC sensors, ESPHome dedup, panel errors)."""
from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from homeassistant.helpers import device_registry as dr  # noqa: E402

from custom_components.unihome import scene as scene_mod  # noqa: E402
from custom_components.unihome.const import DOMAIN  # noqa: E402
from custom_components.unihome.esphome_bridge import EspHomeHaBridge  # noqa: E402
from custom_components.unihome.runtime import UniHomeRuntime  # noqa: E402
from custom_components.unihome.sgcc_hub import SgccHub  # noqa: E402
from custom_components.unihome.sgcc_sensor import async_setup_sgcc_sensors  # noqa: E402
from tests.ha.conftest import harness, hass, light_info, spec_loader  # noqa: E402,F401
from unihome.core.types import DeviceInfo, TransportKind  # noqa: E402


async def test_sgcc_sensors_expose_all_six_metrics_and_refresh_on_sync(hass, tmp_path) -> None:
    yday = dt.date.today() - dt.timedelta(days=1)
    month_ym = yday.strftime("%Y%m")
    day_str = yday.strftime("%Y-%m-%d")

    class _FakeSgccApi:
        cooldown_until = 0.0

        def __init__(self, **_kw: Any) -> None:
            self.calls = 0

        def connect(self) -> None:
            return None

        def accounts(self) -> list[dict[str, Any]]:
            return [{"consNo_dst": "1234567890", "orgName": "State Grid Demo", "proNo": "330000"}]

        def balance(self, _acct: Any) -> dict[str, Any]:
            self.calls += 1
            return {
                "sumMoney": "128.45" if self.calls <= 1 else "140.00",
                "amtTime": "2026-12-04 12:00:00",
                "prepayBal": "128.45",
                "estiAmt": "96.20",
                "historyOwe": "0.00",
                "penalty": "0.00",
            }

        def month_bills(self, _acct: Any, _year: int) -> dict[str, Any]:
            return {"mothEleList": [{"month": month_ym, "monthEleNum": "120", "monthEleCost": "80.00"}]}

        def daily(self, _acct: Any, _s: str, _e: str) -> list[dict[str, Any]]:
            return [{"day": day_str, "dayElePq": "8.5", "thisTPq": "5.0", "thisVPq": "3.5"}]

        def close(self) -> None:
            return None

    cfg = {"enabled": True, "account": "13800001111", "password": "secret"}
    hub = SgccHub(
        hass,
        SimpleNamespace(option=lambda k: cfg if k == "sgcc" else {}),
        data_dir=tmp_path,
        api_factory=_FakeSgccApi,
        stats_importer=lambda _h, _m, _r: None,
    )
    entry = SimpleNamespace(entry_id="e_sgcc", runtime_data=SimpleNamespace(sgcc=hub, hass=hass))
    added: list[Any] = []
    written: list[str] = []

    def _add(ents: list[Any]) -> None:
        for ent in ents:
            ent.hass = hass
            ent.async_write_ha_state = lambda uid=ent.unique_id: written.append(uid)  # type: ignore[method-assign]
        added.extend(ents)

    # Before first sync, 0 SGCC sensors exist.
    bridge = await async_setup_sgcc_sensors(hass, entry, _add)
    assert bridge is not None and added == []

    # After syncing an account, all 6 regular HA sensor entities are registered dynamically.
    res = await hub.async_sync(force=True)
    assert res["accounts"] == 1
    await hass.async_block_till_done()

    by_uid = {e.unique_id: e for e in added}
    assert set(by_uid) == {
        "sgcc_1234567890_balance",
        "sgcc_1234567890_last_day_usage",
        "sgcc_1234567890_month_usage",
        "sgcc_1234567890_month_cost",
        "sgcc_1234567890_month_estimate",
        "sgcc_1234567890_tier",
    }
    assert by_uid["sgcc_1234567890_balance"].native_value == 128.45
    assert by_uid["sgcc_1234567890_balance"].native_unit_of_measurement == "CNY"
    assert by_uid["sgcc_1234567890_balance"].device_info["identifiers"] == {(DOMAIN, "sgcc:1234567890")}
    assert by_uid["sgcc_1234567890_last_day_usage"].native_value == 8.5
    assert by_uid["sgcc_1234567890_last_day_usage"].native_unit_of_measurement == "kWh"
    assert by_uid["sgcc_1234567890_month_usage"].native_value > 0
    assert by_uid["sgcc_1234567890_month_cost"].native_value > 0
    assert by_uid["sgcc_1234567890_month_estimate"].native_value == 96.2
    assert isinstance(by_uid["sgcc_1234567890_tier"].native_value, str)
    # Redacted status_payload keeps account uid masked via tag while exposing statistics ids.
    acct_summary = hub.status_payload()["accounts"][0]
    assert "uid" not in acct_summary
    assert acct_summary["tag"].endswith("7890")
    assert len(written) == 6
    await hub.async_close()


def test_esphome_bridge_skips_active_official_entry_unless_disabled() -> None:
    try:
        from aioesphomeapi.model import SensorInfo
    except ImportError:
        SensorInfo = type("SensorInfo", (), {})  # fallback stub if aioesphomeapi unavailable

    info = SensorInfo()
    info.key = 1
    info.name = "Power"

    official_entries: dict[str, Any] = {
        "esp_e1": SimpleNamespace(entry_id="esp_e1", domain="esphome", disabled_by=None, source="user")
    }
    spec = SimpleNamespace(
        node_id="plug1",
        name="plug1",
        friendly_name="Smart Plug",
        host="192.0.2.50",
        mac="AA:BB:CC:DD:EE:FF",
        project="plug",
        ha_entry_id="esp_e1",
    )
    opts: dict[str, Any] = {}

    class _FakeMgr:
        def node_ids(self) -> list[str]:
            return ["plug1"]

        def get_spec(self, nid: str) -> Any:
            return spec if nid == "plug1" else None

        def device_info(self, _nid: str) -> dict[str, Any]:
            return {"mac_address": "AA:BB:CC:DD:EE:FF", "friendly_name": "Smart Plug"}

        def snapshot_node(self, _nid: str) -> dict[str, Any]:
            return {"connected": True, "mac": "AA:BB:CC:DD:EE:FF"}

        def raw_infos(self, _nid: str) -> dict[int, Any]:
            return {1: info}

        def raw_states(self, _nid: str) -> dict[int, Any]:
            return {}

        def add_state_listener(self, _cb: Any) -> Any:
            return lambda: None

        def add_node_listener(self, _cb: Any) -> Any:
            return lambda: None

    ce = SimpleNamespace(
        async_get_entry=lambda eid: official_entries.get(eid),
        async_entries=lambda dom: list(official_entries.values()) if dom == "esphome" else [],
    )
    rt = SimpleNamespace(
        esphome=_FakeMgr(),
        hass=SimpleNamespace(config_entries=ce),
        option=lambda k, d=None: opts.get(k, d),
    )
    added: list[Any] = []
    bridge = EspHomeHaBridge(rt)
    bridge.register_platform("sensor", added.extend)
    # While official ESPHome config entry is enabled, UniHome does not create duplicate entities.
    assert added == []
    assert bridge.sync_node_entities("plug1", only_domain="sensor") == 0

    # Once official ESPHome entry is disabled by user, sync_esphome_specs keeps it AND UniHome creates entities cleanly.
    from custom_components.unihome.ecosystems import sync_esphome_specs
    from unihome.platforms.esphome import EspHomeManager

    official_entries["esp_e1"] = SimpleNamespace(
        entry_id="esp_e1",
        domain="esphome",
        disabled_by="user",
        source="user",
        title="Smart Plug",
        data={"host": "192.0.2.50", "device_name": "plug1"},
    )
    synced = sync_esphome_specs(rt.hass, EspHomeManager(), yaml_specs=[], options={})
    assert [s.node_id for s in synced] == ["plug1"]
    assert synced[0].ha_entry_id == "esp_e1"
    created = bridge.sync_node_entities("plug1", only_domain="sensor")
    assert created == len(added) and created >= 0
    if type(info).__name__ == "SensorInfo":
        assert created == 1 and len(added) == 1


def test_panel_link_health_calms_recovered_errors_and_highlights_active_failures() -> None:
    js_path = _ROOT / "custom_components" / "unihome" / "frontend" / "unihome-panel.js"
    shim_path = _ROOT / "tests" / "panel" / "dom_shim.mjs"
    probe = f"""
import {{ pathToFileURL }} from "node:url";
const {{ UniHomePanel }} = await import(pathToFileURL({json.dumps(str(js_path))}).href);
const p = new UniHomePanel();
p._hass = {{ language: "zh-Hans" }};
p._s.status = {{
  cloud: {{ logged_in: true }},
  devices: [],
  transports: [
    {{ kind: "cloud_mqtt", name: "cloud_mqtt", devices: 73, errors: 27, last_error_type: "gaierror", last_error: "gaierror", connected: true, state: "connected", rtt_ms: null }},
    {{ kind: "cloud_http", name: "cloud_http", devices: 73, errors: 43, last_error_type: "CloudError", last_error: "/v2/miotspec/prop/get: ClientConnectorDNSError", connected: false, state: "connecting", rtt_ms: null }},
  ],
}};
const html = p._p_paths();
console.log(JSON.stringify({{ html }}));
"""
    out = subprocess.run(
        ["node", "--import", str(shim_path), "--input-type=module", "-e", probe],
        check=True,
        capture_output=True,
        text=True,
    )
    rendered = json.loads(out.stdout.strip().splitlines()[-1])["html"]
    first_row, second_row = rendered.split('<div class="row">')[1:3]
    # Connected link: historical errors muted with hover title, no loud red class="err" or inline gaierror
    assert '<span class="err">' not in first_row
    assert 'title="gaierror"' in first_row
    # Disconnected/failing link: bright red class="err" + last_error_type + last_error kept
    assert '<span class="err">43 ' in second_row
    assert '<span class="err">CloudError</span>' in second_row
    assert "ClientConnectorDNSError" in second_row


async def test_issue61_strict_dataclass_device_info_never_uses_dict_access(hass, harness, monkeypatch) -> None:
    @dataclasses.dataclass
    class _StrictDeviceInfo:
        identifiers: set[tuple[str, str]] | None = None
        name: str | None = None
        model: str | None = None
        manufacturer: str | None = None
        configuration_url: str | None = None
        sw_version: str | None = None
        suggested_area: str | None = None
        via_device_id: str | None = None
        via_device: tuple[str, str] | None = None

        @property
        def __optional_keys__(self) -> Any:
            raise AssertionError("deprecated __optional_keys__ access")

        @property
        def __required_keys__(self) -> Any:
            raise AssertionError("deprecated __required_keys__ access")

        def keys(self) -> Any:
            raise AssertionError("deprecated DeviceInfo.keys() access")

        def __iter__(self) -> Any:
            raise AssertionError("deprecated dict(DeviceInfo) unpacking")

        def __getitem__(self, key: str) -> Any:
            return getattr(self, key)

    monkeypatch.setattr(dr, "DeviceInfo", _StrictDeviceInfo)
    monkeypatch.setattr(scene_mod, "DeviceInfo", _StrictDeviceInfo)
    monkeypatch.delattr(dr, "DEVICE_INFO_KEYS", raising=False)
    assert UniHomeRuntime._supports_via_device_id(dr) is True

    parent = DeviceInfo(did="gw1", model="lumi.gateway.v1", name="Gateway", protocol="zigbee")
    child = DeviceInfo(did="child1", model="fake.light.v1", name="Child", parent_did="gw1", protocol="zigbee")
    harness.add(TransportKind.XIAOMIHUB, [parent, child])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    await hass.async_block_till_done()
    rt = entry.runtime_data

    # Registering child with via_device_id on strict dataclass DeviceInfo emits zero dict/keys calls.
    dev_reg = dr.async_get(hass)
    rt.async_register_device(child)
    assert dev_reg.async_get_device({(DOMAIN, "child1")}) is not None

    scene_ent = scene_mod.UniHomeScene(rt, {"id": "sc1", "name": "Goodnight", "home_id": "h1"})
    assert isinstance(scene_ent._attr_device_info, _StrictDeviceInfo)
    assert asyncio.iscoroutinefunction(rt.sgcc.async_sync)
