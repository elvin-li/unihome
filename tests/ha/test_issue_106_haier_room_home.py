"""Regression tests for GitHub #106: multi-ecosystem devices must appear in assigned rooms/homes."""
from __future__ import annotations

from types import SimpleNamespace

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers import area_registry as ar, device_registry as dr

from custom_components.unihome.const import DEFAULT_OPTIONS, LIVE_KEYS
from unihome.core.types import DeviceInfo, TransportKind


async def _seed_cloud_homes(harness, homes: list[dict]) -> None:
    acct = harness.account
    assert acct is not None
    await acct.async_load()
    acct.data = {
        "region": "cn",
        "auth_style": "oauth",
        "user_id": "100",
        "homes": homes,
        "devices": [],
        "miio_tokens": {},
        "ble_bindkeys": {},
    }


async def test_issue_106_haier_room_infers_unambiguous_home_and_allows_explicit_override(hass, harness, ws):
    """Assigning a room to a Haier AC infers an unambiguous home and supports explicit device_homes override."""
    assert "device_homes" in DEFAULT_OPTIONS
    assert "device_homes" in LIVE_KEYS

    haier_dev = DeviceInfo(
        did="haier:aabbccddeeff",
        model="haier.ac.kfr35",
        name="海尔空调",
        mac="aa:bb:cc:dd:ee:ff",
        protocol="haier",
        extra={},
    )
    harness.add(
        TransportKind.XIAOMIHUB,
        [
            DeviceInfo(
                did="mi_1",
                model="fake.light.v1",
                name="客厅灯",
                protocol="cloud_http",
                extra={"home": "HomeA", "room": "LivingRoom"},
            ),
            DeviceInfo(
                did="mi_2",
                model="fake.light.v1",
                name="主卧灯",
                protocol="cloud_http",
                extra={"home": "HomeA", "room": "MasterBedroom"},
            ),
            DeviceInfo(
                did="mi_3",
                model="fake.light.v1",
                name="次家客厅灯",
                protocol="cloud_http",
                extra={"home": "HomeB", "room": "LivingRoom"},
            ),
            DeviceInfo(
                did="mi_4",
                model="fake.light.v1",
                name="书房灯",
                protocol="cloud_http",
                extra={"home": "HomeB", "room": "Study"},
            ),
            haier_dev,
        ],
    )
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    await _seed_cloud_homes(
        harness,
        [
            {"id": "h1", "name": "HomeA", "rooms": [{"id": "r1", "name": "LivingRoom"}, {"id": "r2", "name": "MasterBedroom"}]},
            {"id": "h2", "name": "HomeB", "rooms": [{"id": "r3", "name": "LivingRoom"}, {"id": "r4", "name": "Study"}]},
        ],
    )
    rt = entry.runtime_data

    # 1. Initially Haier has neither room nor home.
    _, _, payload0 = await ws("unihome/devices")
    row0 = next(d for d in payload0["devices"] if d["did"] == haier_dev.did)
    assert row0["room"] is None
    assert "home" not in row0

    # 2. User assigns HA area MasterBedroom -> unambiguously belongs to HomeA.
    area_reg = ar.async_get(hass)
    dev_reg = dr.async_get(hass)
    area_master = area_reg.async_get_or_create("MasterBedroom")
    ha_haier = rt._lookup_ha_device(dev_reg, haier_dev.did)
    assert ha_haier is not None
    dev_reg.async_update_device(ha_haier.id, area_id=area_master.id)

    _, _, payload1 = await ws("unihome/devices")
    row1 = next(d for d in payload1["devices"] if d["did"] == haier_dev.did)
    assert row1["room"] == "MasterBedroom"
    assert row1.get("home") == "HomeA"
    single1 = rt.device_payload(haier_dev.did)
    assert single1["room"] == "MasterBedroom"
    assert single1.get("home") == "HomeA"

    # 3. Moving to ambiguous LivingRoom (exists in both HomeA and HomeB) does NOT guess a home.
    area_living = area_reg.async_get_or_create("LivingRoom")
    dev_reg.async_update_device(ha_haier.id, area_id=area_living.id)
    _, _, payload2 = await ws("unihome/devices")
    row2 = next(d for d in payload2["devices"] if d["did"] == haier_dev.did)
    assert row2["room"] == "LivingRoom"
    assert "home" not in row2

    # 4. Explicit home selection persists in live key `device_homes` without stack rebuild.
    reloads_before = hass.config_entries.reloads
    _, _, set_res = await ws("unihome/device_home_set", did=haier_dev.did, home="HomeB", room="LivingRoom")
    assert set_res == {"ok": True, "did": haier_dev.did, "home": "HomeB"}
    assert entry.options["device_homes"] == {haier_dev.did: "HomeB"}
    assert hass.config_entries.reloads == reloads_before

    _, _, payload3 = await ws("unihome/devices")
    row3 = next(d for d in payload3["devices"] if d["did"] == haier_dev.did)
    assert row3["room"] == "LivingRoom"
    assert row3.get("home") == "HomeB"

    # 5. Clearing explicit override falls back to unambiguous room inference.
    dev_reg.async_update_device(ha_haier.id, area_id=area_master.id)
    _, _, clr_res = await ws("unihome/device_home_set", did=haier_dev.did, home="")
    assert clr_res == {"ok": True, "did": haier_dev.did, "home": "HomeA"}
    assert haier_dev.did not in entry.options.get("device_homes", {})


async def test_issue_106_single_home_and_bridged_ha_device_resolve_home(hass, harness, ws):
    """Single-home setup infers home for brand-new rooms, and bridged HA devices honor room/override."""
    haier_entry = ConfigEntry("haier", data={}, options={}, title="Haier", unique_id="haier_ext_1")
    hass.config_entries.entries[haier_entry.entry_id] = haier_entry

    area_reg = ar.async_get(hass)
    dev_reg = dr.async_get(hass)
    balcony = area_reg.async_get_or_create("BalconyAC")
    ext_dev = SimpleNamespace(
        id="ext_haier_1",
        config_entries={haier_entry.entry_id},
        connections=set(),
        identifiers={("haier", "EXT_AC_1")},
        name="Ext Haier AC",
        name_by_user=None,
        model="KFR-35GW",
        manufacturer="Haier",
        sw_version="",
        area_id=balcony.id,
        disabled_by=None,
    )
    dev_reg.devices[ext_dev.id] = ext_dev

    haier_native = DeviceInfo(
        did="haier:112233445566",
        model="haier.ac.kfr35",
        name="客厅海尔",
        protocol="haier",
        extra={},
    )
    harness.add(
        TransportKind.XIAOMIHUB,
        [
            DeviceInfo(
                did="mi_only",
                model="fake.light.v1",
                name="主灯",
                protocol="cloud_http",
                extra={"home": "OnlyHome", "room": "LivingRoom"},
            ),
            haier_native,
        ],
    )
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    await _seed_cloud_homes(
        harness,
        [{"id": "h1", "name": "OnlyHome", "rooms": [{"id": "r1", "name": "LivingRoom"}]}],
    )
    rt = entry.runtime_data

    # Assign native Haier AC to brand-new HA room not yet in Xiaomi Cloud -> resolves single home.
    native_ha = rt._lookup_ha_device(dev_reg, haier_native.did)
    assert native_ha is not None
    dev_reg.async_update_device(native_ha.id, area_id=balcony.id)

    _, _, payload = await ws("unihome/devices")
    by_did = {d["did"]: d for d in payload["devices"]}
    assert by_did[haier_native.did]["room"] == "BalconyAC"
    assert by_did[haier_native.did].get("home") == "OnlyHome"
    assert by_did["ha_haier:ext_haier_1"]["room"] == "BalconyAC"
    assert by_did["ha_haier:ext_haier_1"].get("home") == "OnlyHome"

    # Non-admin denied and invalid inputs rejected.
    _, _, unauth = await ws("unihome/device_home_set", admin=False, did=haier_native.did, home="OnlyHome")
    assert unauth[0] == "unauthorized"
    _, _, bad = await ws("unihome/device_home_set", did="", home="OnlyHome")
    assert bad[0] == "invalid_format"


async def test_esphome_payload_elects_roles_and_matches_by_host(hass):
    """build_ecosystems_payload refreshes cluster election and maps secondary/follower roles by id or host."""
    from custom_components.unihome.ecosystems.payload import build_ecosystems_payload
    from unihome.platforms.esphome.manager import EspHomeManager, EspHomeNodeSpec

    class _FakePool:
        def __init__(self) -> None:
            self.elected = False
            self._roles: dict[str, str] = {}

        def elect_cluster_roles(self) -> tuple[str, str]:
            self.elected = True
            self._roles = {
                "esp-primary": "primary",
                "esp-backup-1": "secondary",
                "daikin-custom-pid": "follower",
            }
            return ("esp-primary", "esp-backup-1")

        def cluster_snapshot(self) -> dict[str, object]:
            return {"primary": "esp-primary", "secondary": "esp-backup-1", "roles": dict(self._roles)}

        @property
        def proxies(self) -> dict[str, dict[str, object]]:
            return {
                "esp-primary": {"proxy_id": "esp-primary", "host": "10.0.0.41", "role": self._roles.get("esp-primary", "")},
                "esp-backup-1": {"proxy_id": "esp-backup-1", "host": "10.0.0.42", "role": self._roles.get("esp-backup-1", "")},
                "daikin-custom-pid": {"proxy_id": "daikin-custom-pid", "host": "10.0.0.40", "role": self._roles.get("daikin-custom-pid", "")},
            }

    mgr = EspHomeManager(client_factory=lambda _s: None)
    specs = [
        EspHomeNodeSpec(node_id="esp-primary", name="esp-primary", friendly_name="客厅网关", host="10.0.0.41", port=6053),
        EspHomeNodeSpec(node_id="esp-backup-1", name="esp-backup-1", friendly_name="走廊网关", host="10.0.0.42", port=6053),
        EspHomeNodeSpec(node_id="daikin-aq-3", name="daikin-aq-3", friendly_name="大金空气检测仪 3", host="10.0.0.40", port=6053),
    ]
    pool = _FakePool()
    fake_rt = SimpleNamespace(mesh_pool=pool, option=lambda _k, d=None: d)
    out = build_ecosystems_payload(hass, mgr, {"esphome": {"enabled": True}}, yaml_specs=specs, versions={}, runtime=fake_rt)
    assert pool.elected is True
    by_nid = {n["node_id"]: n for n in out["esphome"]["nodes"]}
    assert by_nid["esp-primary"]["mesh_role"] == "primary"
    assert by_nid["esp-backup-1"]["mesh_role"] == "secondary"
    assert by_nid["daikin-aq-3"]["mesh_role"] == "follower"
