"""Tests for ESPHome on-demand manager and multi-ecosystem aggregator."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from unihome.platforms.esphome import (
    EspHomeManager,
    EspHomeNodeSpec,
    is_fake_ip,
    parse_esphome_yaml,
    scan_yaml_dir,
)


class _FakeInfo:
    def __init__(self, key: int, name: str, object_id: str = "") -> None:
        self.key = key
        self.name = name
        self.object_id = object_id or name


class _FakeState:
    def __init__(self, key: int, state) -> None:
        self.key = key
        self.state = state


class _FakeClient:
    def __init__(self, infos, initial_states) -> None:
        self._infos = infos
        self._initial = initial_states
        self.connected = False
        self.disconnected = False
        self.commands: list[tuple[int, bool]] = []
        self._cb = None

    async def connect(self, login: bool = True) -> None:
        assert login is True
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False
        self.disconnected = True

    async def list_entities_services(self):
        return self._infos, []

    def subscribe_states(self, cb) -> None:
        self._cb = cb
        for st in self._initial:
            cb(st)

    def switch_command(self, key: int, state: bool) -> None:
        self.commands.append((key, state))
        if self._cb:
            self._cb(_FakeState(key, state))


def test_fake_ip_detection() -> None:
    assert is_fake_ip("198.18.0.12") is True
    assert is_fake_ip("fdfe:dcba:9876::5") is True
    assert is_fake_ip("10.0.0.25") is False
    assert is_fake_ip("plug.local") is False


def test_parse_and_scan_esphome_yaml(tmp_path: Path) -> None:
    (tmp_path / "secrets.yaml").write_text("wifi_ssid: foo\n", encoding="utf-8")
    (tmp_path / ".hidden.yaml").write_text("esphome:\n", encoding="utf-8")
    cfg = tmp_path / "desk-strip.yaml"
    cfg.write_text(
        """substitutions:
  node_name: desk-strip
  node_name_friendly: "书桌插线板"
  device_address: "10.0.0.44"
  node_project_name: "cuco.plug.v2"

api:
  port: 6053
  encryption:
    key: "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
""",
        encoding="utf-8",
    )
    spec = parse_esphome_yaml(cfg)
    assert spec is not None
    assert spec.node_id == "desk-strip"
    assert spec.friendly_name == "书桌插线板"
    assert spec.host == "10.0.0.44"
    assert spec.port == 6053
    assert spec.noise_psk == "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    assert spec.project == "cuco.plug.v2"

    scanned = scan_yaml_dir(tmp_path)
    assert [s.node_id for s in scanned] == ["desk-strip"]


@pytest.mark.asyncio
async def test_esphome_on_demand_connect_switch_and_idle_sweep() -> None:
    clients: list[_FakeClient] = []

    def factory(spec: EspHomeNodeSpec):
        c = _FakeClient(
            infos=[
                _FakeInfo(1, "A1.开关"),
                _FakeInfo(2, "B1.功率"),
                _FakeInfo(3, "B3.电压"),
                _FakeInfo(4, "M4.信号强度"),
            ],
            initial_states=[
                _FakeState(1, False),
                _FakeState(2, 42.35),
                _FakeState(3, 224.8),
                _FakeState(4, -55),
            ],
        )
        clients.append(c)
        return c

    mgr = EspHomeManager(idle_ttl_s=30.0, client_factory=factory)
    spec = EspHomeNodeSpec(node_id="strip1", name="strip1", friendly_name="插线板1", host="10.0.0.51")
    mgr.set_specs([spec])

    # Before connecting, zero clients exist.
    assert len(clients) == 0
    snap0 = mgr.snapshot_node("strip1")
    assert snap0["connected"] is False

    snap1 = await mgr.connect("strip1")
    assert snap1["connected"] is True
    assert snap1["metrics"]["power"]["value"] == 42.4
    assert snap1["metrics"]["voltage"]["value"] == 224.8
    assert snap1["metrics"]["rssi"]["value"] == -55
    assert snap1["switches"] == [{"name": "A1.开关", "state": False}]

    # Only allowlisted switches may be toggled.
    with pytest.raises(PermissionError):
        await mgr.set_switch("strip1", "reboot_unsafe", True)

    snap2 = await mgr.set_switch("strip1", "A1.开关", True)
    assert snap2["switches"] == [{"name": "A1.开关", "state": True}]
    assert clients[0].commands == [(1, True)]

    # Force idle sweep beyond TTL -> disconnects cleanly.
    mgr._nodes["strip1"].last_active -= 60.0
    closed = await mgr.sweep_idle()
    assert closed == ["strip1"]
    assert clients[0].disconnected is True
    assert mgr.snapshot_node("strip1")["connected"] is False
    await mgr.async_close()


@pytest.mark.asyncio
async def test_esphome_rejects_fake_ip_and_builds_ecosystem_payload(tmp_path: Path) -> None:
    from custom_components.unihome.ecosystems import build_ecosystems_payload

    (tmp_path / "node1.yaml").write_text(
        "substitutions:\n  node_name: node1\n  device_address: 198.18.0.10\n",
        encoding="utf-8",
    )
    mgr = EspHomeManager(client_factory=lambda s: _FakeClient([], []))
    hass = SimpleNamespace(config_entries=SimpleNamespace(async_entries=lambda *a: []))
    payload = build_ecosystems_payload(hass, mgr, {"esphome": {"yaml_dir": str(tmp_path)}})
    assert payload["counts"]["esphome"] == 1
    assert payload["esphome"]["nodes"][0]["node_id"] == "node1"

    with pytest.raises(ValueError, match="fake_ip_rejected"):
        await asyncio.wait_for(mgr.connect("node1"), timeout=2.0)
    await mgr.async_close()


def test_collect_ha_devices_handles_3tuple_identifiers_and_bthome(monkeypatch) -> None:
    import sys
    from pathlib import Path
    from custom_components.unihome.ecosystems import build_ecosystems_payload

    stubs = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
    if stubs not in sys.path:
        sys.path.insert(0, stubs)

    class _DevReg:
        def __init__(self) -> None:
            self.devices = {
                "d1": SimpleNamespace(
                    id="d1",
                    disabled_by=None,
                    config_entries=["e_uh"],
                    identifiers={("unihome", "1001"), ("matter", "hub", 123)},
                    connections={("mac", "aa:bb:cc:dd:ee:01", "extra")},
                    name="Switch",
                    name_by_user=None,
                    manufacturer="Xiaomi",
                    model="M1",
                    sw_version="1.0",
                ),
                "d2": SimpleNamespace(
                    id="d2",
                    disabled_by=None,
                    config_entries=["e_bt"],
                    identifiers={("bthome", "bt_1")},
                    connections=set(),
                    name="BTHome Temp",
                    name_by_user=None,
                    manufacturer="Shelly",
                    model="SBBT",
                    sw_version="2.0",
                ),
            }

    from homeassistant.helpers import device_registry as dr_mod
    from homeassistant.helpers import entity_registry as er_mod

    monkeypatch.setattr(dr_mod, "async_get", lambda _h: _DevReg())
    monkeypatch.setattr(er_mod, "async_get", lambda _h: SimpleNamespace(entities={}))
    monkeypatch.setattr(er_mod, "async_entries_for_device", lambda _r, _d: [], raising=False)

    entries = [
        SimpleNamespace(entry_id="e_uh", domain="unihome"),
        SimpleNamespace(entry_id="e_bt", domain="bthome"),
    ]
    hass = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(async_entries=lambda *a: entries),
        states=SimpleNamespace(get=lambda _e: None),
    )
    mgr = EspHomeManager(client_factory=lambda s: _FakeClient([], []))
    payload = build_ecosystems_payload(hass, mgr, {})
    assert payload["counts"]["ble"] == 1
    assert payload["ble"][0]["name"] == "BTHome Temp"
    assert payload["ble"][0]["brand"] == "BTHome"


@pytest.mark.asyncio
async def test_esphome_disabled_skips_sync_versions_and_closes_manager(tmp_path: Path, monkeypatch) -> None:
    from custom_components.unihome import ecosystems as eco_mod
    from custom_components.unihome.const import DOMAIN
    from custom_components.unihome.websocket import ws_esphome_action

    (tmp_path / "node1.yaml").write_text(
        "substitutions:\n  node_name: node1\n  device_address: 10.0.0.55\n",
        encoding="utf-8",
    )

    called_versions = False

    async def _fail_versions(*_a, **_kw):
        nonlocal called_versions
        called_versions = True
        return {"cli_version": "bad", "api_version": "bad"}

    monkeypatch.setattr(eco_mod, "get_esphome_versions", _fail_versions)

    mgr = EspHomeManager(client_factory=lambda s: _FakeClient([], []))
    hass = SimpleNamespace(config_entries=SimpleNamespace(async_entries=lambda *a: []))
    payload = await eco_mod.async_build_ecosystems_payload(
        hass,
        mgr,
        {"esphome": {"enabled": False, "yaml_dir": str(tmp_path)}},
    )
    assert called_versions is False
    assert payload["esphome"]["enabled"] is False
    assert payload["esphome"]["nodes"] == []
    assert payload["esphome"]["versions"] == {}
    assert payload["counts"]["esphome"] == 0

    # Websocket toggle off -> closes manager and rejects node actions while disabled.
    closed_calls = 0

    async def _close():
        nonlocal closed_calls
        closed_calls += 1

    mgr.async_close = _close  # type: ignore[method-assign]
    entry = SimpleNamespace(
        entry_id="e1",
        domain=DOMAIN,
        options={"esphome": {"enabled": True, "yaml_dir": str(tmp_path)}},
    )
    rt = SimpleNamespace(
        entry=entry,
        esphome=mgr,
        options=dict(entry.options),
        option=lambda k, d=None: rt.options.get(k, d),
    )

    def _update_entry(_e, *, options):
        entry.options = dict(options)
        rt.options = dict(options)

    entry.runtime_data = rt
    fake_hass = SimpleNamespace(
        data={DOMAIN: {"e1": rt}},
        config_entries=SimpleNamespace(
            async_entries=lambda dom=None: [entry] if dom in (None, DOMAIN) else [],
            async_update_entry=_update_entry,
        ),
    )
    results: list[tuple[int, dict]] = []
    errors: list[tuple[int, str, str]] = []
    conn = SimpleNamespace(
        send_result=lambda mid, res: results.append((mid, res)),
        send_error=lambda mid, code, msg: errors.append((mid, code, msg)),
    )

    await ws_esphome_action.__wrapped__.__wrapped__(
        fake_hass,
        conn,
        {"id": 1, "type": "unihome/esphome_action", "action": "save_config", "enabled": False, "yaml_dir": ""},
    )
    assert closed_calls == 1
    assert results[0][1]["esphome"]["enabled"] is False

    await ws_esphome_action.__wrapped__.__wrapped__(
        fake_hass,
        conn,
        {"id": 2, "type": "unihome/esphome_action", "action": "connect", "node_id": "node1"},
    )
    assert errors == [(2, "esphome_disabled", "ESPHome integration is disabled")]
    await mgr.async_close()


def test_sync_esphome_specs_skips_ignored_and_hostless_but_keeps_disabled_entries() -> None:
    from custom_components.unihome.ecosystems import sync_esphome_specs

    entries = [
        SimpleNamespace(entry_id="ign1", domain="esphome", source="ignore", disabled_by=None, title="3D打印机插线板 (3d-printer-strip)", data={}),
        SimpleNamespace(entry_id="dis1", domain="esphome", source="user", disabled_by="user", title="Disabled Strip", data={"host": "10.0.0.99", "device_name": "disabled-strip"}),
        SimpleNamespace(entry_id="nohost", domain="esphome", source="zeroconf", disabled_by=None, title="No Host", data={}),
        SimpleNamespace(entry_id="real1", domain="esphome", source="user", disabled_by=None, title="Real Strip", data={"host": "10.0.0.52", "device_name": "real-strip"}),
    ]
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda dom=None: entries if dom == "esphome" else [],
        )
    )
    mgr = EspHomeManager(client_factory=lambda s: _FakeClient([], []))
    specs = sync_esphome_specs(hass, mgr, yaml_specs=[], options={})
    assert [s.node_id for s in specs] == ["disabled-strip", "real-strip"]
    by_id = {s.node_id: s for s in specs}
    assert by_id["real-strip"].host == "10.0.0.52"
    assert by_id["disabled-strip"].host == "10.0.0.99"
    assert by_id["disabled-strip"].ha_entry_id == "dis1"
