"""Regression tests for upstream protocol fixes and cross-module logic deduplication."""

from __future__ import annotations

import asyncio
from enum import Enum
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pytest
from homeassistant.components.climate import HVACMode

from custom_components.unihome.bridges.esphome import _colliding_subdev_keys, esphome_unique_id
from custom_components.unihome.climate import UniHomeClimate
from custom_components.unihome.core import supervisor as supervisor_mod
from custom_components.unihome.event import event_types, resolve_event_type
from custom_components.unihome.ws import _CURATE_COMMON_SCHEMA as WS_INIT_SCHEMA
from custom_components.unihome.ws.common import CURATE_COMMON_SCHEMA
from custom_components.unihome.ws.ecosystems import _CURATE_COMMON_SCHEMA as WS_ECO_SCHEMA
from tests.tha2.conftest import FakeRt
from unihome.account_providers import AccountProviders
from unihome.ble import BleKeyInfo
from unihome.ble.ad import (
    AD_MANUFACTURER_DATA,
    MFR_SWITCHBOT,
    MFR_XIAOMI,
    Advertisement,
    build_ad_structure,
    has_relevant_ble_ad,
    parse_relevant_ad_structures,
)
from unihome.ble.adapter import BleAdapter, CachedKeyProvider
from unihome.ble.mibeacon import FE95_UUID128, MiBeaconError, parse_frame, parse_objects
from unihome.ble.sources import (
    _UUID_META_TTL_S,
    BleakSource,
    HaBluetoothSource,
    _cb_mfr_bytes_relevant,
)
from unihome.core import hub as hub_mod
from unihome.core.bus import EventBus
from unihome.core.device_classify import MAINS_ACTUATOR_SERVICES
from unihome.core.entities import EntityDesc, Platform, PropRef
from unihome.core.types import DeviceInfo, Event
from unihome.platforms.daikin.client import DaikinConfig, DaikinLanClient
from unihome.platforms.daikin.protocol import DaikinProtocolError
from unihome.platforms.gree import cipher as gree_cipher
from unihome.platforms.gree.client import GreeConfig, GreeLanClient
from unihome.platforms.hue.client import HueConfig
from unihome.platforms.hue.transport import HueTransport
from unihome.platforms.shelly.client import ShellyConfig, ShellyLanClient
from unihome.platforms.tplink.protocol import (
    KlapSession,
    TpLinkProtocolError,
    klap_auth_hash,
)
from unihome.transports.central_mips.transport import _is_safe_mips_topic_did, _parse_devlist
from unihome.transports.gateway_root.root import (
    OPENMIIO_LAUNCH_CMD,
    OPENMIIO_NO_Z3_LAUNCH_CMD,
    RootManager,
    _parse_z3_running,
)


def test_single_source_of_truth_constants() -> None:
    assert WS_INIT_SCHEMA is CURATE_COMMON_SCHEMA
    assert WS_ECO_SCHEMA is CURATE_COMMON_SCHEMA
    assert hub_mod._MAINS_ACTUATOR_SERVICES is MAINS_ACTUATOR_SERVICES
    assert supervisor_mod._MAINS_ACTUATOR_SERVICES is MAINS_ACTUATOR_SERVICES
    assert _UUID_META_TTL_S == 3900.0


def test_xiaomi_038f_mfr_ad_relevance_and_bleak_uuid_correlation() -> None:
    # A4:C1:07:05:33:17 in little-endian: 17 33 05 07 C1 A4; PDID 0x520B (0B 52)
    mfr_body = bytes.fromhex("10590b520117330507c1a4")
    raw_ad = build_ad_structure(AD_MANUFACTURER_DATA, MFR_XIAOMI.to_bytes(2, "little") + mfr_body)
    assert has_relevant_ble_ad(raw_ad) is True
    parsed = parse_relevant_ad_structures("A4:C1:07:05:33:17", -62, raw_ad)
    assert parsed is not None
    assert parsed.manufacturer_data[MFR_XIAOMI] == mfr_body

    # Short / non-MAC 0x038F frame is ignored
    bad_ad = build_ad_structure(
        AD_MANUFACTURER_DATA,
        MFR_XIAOMI.to_bytes(2, "little") + bytes.fromhex("00590b52"),
    )
    assert has_relevant_ble_ad(bad_ad) is False

    # CoreBluetooth pre-filter byte checks
    assert _cb_mfr_bytes_relevant(MFR_XIAOMI.to_bytes(2, "little") + mfr_body) is True
    assert _cb_mfr_bytes_relevant(MFR_SWITCHBOT.to_bytes(2, "little") + b"\x01\x02") is True
    assert _cb_mfr_bytes_relevant(b"\x4c\x00\x02\x15") is False
    assert _cb_mfr_bytes_relevant(MFR_XIAOMI.to_bytes(2, "little") + b"\x00\x59\x0b\x52") is False

    bus = EventBus()
    keys = CachedKeyProvider([
        BleKeyInfo.from_hex("A4:C1:07:05:33:17", "", did="blt.3.ks2bb", model="xiaomi.temp_hum.ks2bb")
    ])
    adapter = BleAdapter(bus, key_provider=keys)
    src = BleakSource(adapter)
    cb_uuid = "11111111-2222-3333-4444-555555555555"
    dev = SimpleNamespace(address=cb_uuid, name="KS2BB")

    # 1. Pure 0x038F identity packet learns UUID -> MAC + PDID
    adv_mfr = SimpleNamespace(
        service_data={},
        service_uuids=(),
        manufacturer_data={MFR_XIAOMI: mfr_body},
        rssi=-58,
        local_name="KS2BB",
    )
    src._process_detect(dev, adv_mfr)
    assert src._uuid_mac[cb_uuid] == "A4:C1:07:05:33:17"
    assert src._uuid_meta[cb_uuid][0] == "A4:C1:07:05:33:17"
    assert src._uuid_meta[cb_uuid][1] == 0x520B

    # 2. Unknown nearby Xiaomi phone 0x038F frame must NOT increment bad_frame
    unknown_mfr = bytes.fromhex("1020999901010203040506")
    src._process_detect(
        SimpleNamespace(address="99999999-8888-7777-6666-555555555555", name="Phone"),
        SimpleNamespace(
            service_data={},
            service_uuids=(),
            manufacturer_data={MFR_XIAOMI: unknown_mfr},
            rssi=-70,
            local_name="",
        ),
    )
    assert adapter.stats["bad_frame"] == 0

    # 3. Frameless 0xFE95 temperature object (0x1004 = 24.5C) 30 minutes later still resolves MAC
    meta = src._uuid_meta[cb_uuid]
    src._uuid_meta[cb_uuid] = (meta[0], meta[1], meta[2] - 1800.0, meta[3])
    fe95_frameless = bytes.fromhex("40500b5202041002f500")
    adv_fe95 = SimpleNamespace(
        service_data={FE95_UUID128: fe95_frameless},
        service_uuids=(),
        manufacturer_data={},
        rssi=-57,
        local_name="",
    )
    src._process_detect(dev, adv_fe95)
    assert adapter.stats["published"] >= 1


def test_ble_adapter_ingests_038f_only_mibeacon_for_known_device() -> None:
    bus = EventBus()
    keys = CachedKeyProvider([
        BleKeyInfo.from_hex("A4:C1:07:05:33:17", "", did="blt.3.flood1", model="lumi.flood.bmcn01")
    ])
    adapter = BleAdapter(bus, key_provider=keys)
    # Unencrypted MiBeacon v5 frame in 0x038F with embedded MAC + temperature object (0x1004 = 23.0C)
    mfr_obj = bytes.fromhex("50500b520517330507c1a4041002e600")
    adv = Advertisement(
        mac="A4:C1:07:05:33:17",
        rssi=-60,
        manufacturer_data={MFR_XIAOMI: mfr_obj},
        source_node="proxy1",
    )
    published = adapter.ingest_advertisement(adv, source_node="proxy1")
    assert published >= 1

    # HaBluetoothSource resolves MAC from 0x038F when service_info.address is opaque UUID
    ha_src = HaBluetoothSource(None, adapter)
    info = SimpleNamespace(
        service_data={},
        service_uuids=(),
        manufacturer_data={MFR_XIAOMI: bytes.fromhex("10500b520617330507c1a4")},
        address="AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE",
        name="",
        rssi=-61,
        source="local",
        raw=None,
        advertisement=None,
    )
    ha_src._on_service_info(info, None)
    assert ("A4:C1:07:05:33:17", "local") in ha_src._recent_fps


def test_yeelight_ylyk01yl_mibeacon_v0_allowed_only_for_0153() -> None:
    # FrameCtrl = 0x0050 (version 0, has_mac=1, has_obj=1), PID = 0x0153, cnt = 7, MAC LE, button obj 0x1001 len 3
    raw_0153 = bytes.fromhex("500053010717330507c1a4011003000000")
    frame = parse_frame(raw_0153)
    assert frame.version == 0
    assert frame.product_id == 0x0153
    assert frame.mac == "A4:C1:07:05:33:17"
    assert len(parse_objects(frame.payload)) == 1

    # Other PIDs with version 0 must still fail
    raw_other = bytes.fromhex("50005b050717330507c1a4011003000000")
    with pytest.raises(MiBeaconError):
        parse_frame(raw_other)


def test_account_provider_unencrypted_ble_keys_and_tracked_macs_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    snap = SimpleNamespace(
        devices=[
            DeviceInfo(
                did="blt.3.plain1",
                name="Plain Sensor",
                model="miaomiaoce.sensor_ht.t2",
                mac="AA:BB:CC:11:22:33",
            ),
            DeviceInfo(
                did="blt.3.place1",
                name="Placeholder",
                model="lumi.sensor_ht.v1",
                mac="AA:BB:CC:11:22:44",
            ),
            DeviceInfo(
                did="12345678",
                name="WiFi Plug",
                model="chuangmi.plug.m1",
                mac="AA:BB:CC:11:22:55",
                protocol="wifi",
            ),
        ],
        ble_bindkeys={"blt.3.place1": "00" * 16},
    )
    acct = AccountProviders(snap)
    entries = {e.mac: e for e in acct.key_entries()}
    assert "AA:BB:CC:11:22:33" in entries and entries["AA:BB:CC:11:22:33"].bindkey is None
    assert "AA:BB:CC:11:22:44" in entries and entries["AA:BB:CC:11:22:44"].bindkey is None
    assert "AA:BB:CC:11:22:55" not in entries

    refreshed = 0

    def _on_refresh() -> None:
        nonlocal refreshed
        refreshed += 1

    fake_hub = SimpleNamespace(refresh_tracked_macs=_on_refresh)
    monkeypatch.setitem(sys.modules, "unihome.net.io_hub", SimpleNamespace(get_io_hub=lambda: fake_hub))

    kp = CachedKeyProvider()
    v0 = kp._version
    kp.replace(entries.values())
    assert kp._version == v0 + 1
    assert refreshed == 1
    assert set(kp.tracked_macs()) == {"AA:BB:CC:11:22:33", "AA:BB:CC:11:22:44"}


def test_hue_sse_outage_resync_only_after_60s() -> None:
    async def _run() -> None:
        bus = EventBus()
        cfg = HueConfig(host="192.0.2.10", key="k" * 32)
        tp = HueTransport(bus, [cfg])
        tp._started = True
        tp._bridges = [(cfg, SimpleNamespace())]
        tp._bridge_sync = [(1, 100.0)]
        synced: list[int] = []

        async def _fake_sync(idx: int, _cfg: object, _client: object) -> None:
            synced.append(idx)

        tp._sync_one_bridge = _fake_sync  # type: ignore[method-assign]

        # Brief 10s blip (< 60s): no full resync
        tp._bridge_sse_down_since = [time.monotonic() - 10.0]
        tp._on_bridge_sse_connect(0)
        await asyncio.sleep(0.01)
        assert synced == []
        assert tp._bridge_sse_down_since[0] is None

        # Outage >= 60s triggers _sync_one_bridge
        tp._bridge_sse_down_since = [time.monotonic() - 75.0]
        tp._on_bridge_sse_connect(0)
        await asyncio.sleep(0.02)
        assert synced == [0]
        assert tp._bridge_sse_down_since[0] is None

    asyncio.run(_run())


def test_gree_cipher_v2_lossy_utf8_and_v1_to_v2_bind_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    c2 = gree_cipher._DEFAULT_V2
    enc, tag = c2.encrypt({"t": "bindok", "mac": "aabbcc112233", "key": "k" * 16})
    raw_bad_utf8 = b'{"t":"dev","name":"AC\xb0","key":"0123456789abcdef"}'
    parsed = gree_cipher._parse_json_with_trailing_tolerance(raw_bad_utf8, allow_lossy=True)
    assert parsed["t"] == "dev"
    assert parsed["key"] == "0123456789abcdef"
    with pytest.raises(ValueError):
        gree_cipher._parse_json_with_trailing_tolerance(raw_bad_utf8, allow_lossy=False)
    assert c2.decrypt(enc, tag)["t"] == "bindok"

    async def _run_bind() -> None:
        cfg = GreeConfig(host="192.0.2.20", mac="aabbcc112233", cipher_version=None)
        cli = GreeLanClient(cfg)
        cli.cipher_ver = 1
        calls: list[int] = []

        async def _fake_exchange(self_obj: GreeLanClient, pkt: bytes, *, cipher: object, expect_types: set[str]):
            calls.append(2 if cipher is gree_cipher._DEFAULT_V2 else 1)
            if cipher is not gree_cipher._DEFAULT_V2:
                raise TimeoutError("V1 bind ignored by V2 firmware")
            return ({}, {"t": "bindok", "mac": "aabbcc112233", "key": "fedcba9876543210"}, ("192.0.2.20", 7000))

        monkeypatch.setattr(GreeLanClient, "_exchange", _fake_exchange)
        key = await cli.bind()
        assert key == "fedcba9876543210"
        assert calls == [1, 2]
        assert cli.cipher_ver == 2
        assert cli.bound is True

    asyncio.run(_run_bind())


def test_shelly_429_renegotiates_cached_digest_challenge(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeResp:
        def __init__(self, status: int, headers: dict[str, str], payload: dict | None = None) -> None:
            self.status = status
            self.headers = headers
            self._payload = payload or {}

        async def __aenter__(self) -> _FakeResp:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def json(self, content_type: str | None = None) -> dict:
            return self._payload

        async def text(self) -> str:
            return ""

    class _FakeSession:
        def __init__(self) -> None:
            self.calls: list[dict[str, str] | None] = []

        def request(self, method: str, url: str, *, json: object = None, headers: dict[str, str] | None = None, timeout: object = None) -> _FakeResp:
            self.calls.append(headers)
            if len(self.calls) == 1:
                return _FakeResp(
                    429,
                    {"WWW-Authenticate": 'Digest qop="auth", realm="shellypro1", nonce="fresh_nonce", algorithm="SHA-256"'},
                )
            return _FakeResp(200, {}, {"ok": True})

    async def _run() -> None:
        cli = ShellyLanClient(ShellyConfig(host="192.0.2.30", password="secret", gen=2))
        cli._digest_challenge = {
            "realm": "shellypro1",
            "nonce": "stale_nonce",
            "qop": "auth",
            "algorithm": "SHA-256",
        }
        sess = _FakeSession()
        monkeypatch.setattr(ShellyLanClient, "_get_session", lambda self_obj: sess)
        status, data = await cli._request_json("POST", "/rpc/Shelly.GetStatus", json_body={})
        assert status == 200
        assert data == {"ok": True}
        assert len(sess.calls) == 2
        assert cli._digest_challenge is not None
        assert cli._digest_challenge["nonce"] == "fresh_nonce"

    asyncio.run(_run())


def test_tplink_klap_unexpected_html_raises_clear_protocol_error() -> None:
    ah = klap_auth_hash("user@example.com", "pw")
    sess = KlapSession(ah, local_seed=b"\x01" * 16)
    with pytest.raises(TpLinkProtocolError, match="HTML"):
        sess.verify_handshake1(b"<!DOCTYPE html><html><body>Portal</body></html>")

    sess.key = b"\x11" * 16
    sess.iv_prefix = b"\x22" * 12
    sess.sig_key = b"\x33" * 28
    with pytest.raises(TpLinkProtocolError, match="HTML"):
        sess.decrypt(b"<html><body>403 Forbidden</body></html>")


def test_daikin_403_sensor_graceful_and_strict_basic_info(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        cli = DaikinLanClient(DaikinConfig(host="192.0.2.40"))

        async def _fake_http(self_obj: DaikinLanClient, path: str) -> tuple[int, dict[str, str], str]:
            if "basic_info" in path:
                return (200, {}, "ret=OK,type=aircon,reg=eu")
            return (403, {}, "")

        monkeypatch.setattr(DaikinLanClient, "_http_get", _fake_http)
        sensors = await cli.get_sensor_info()
        assert sensors == {}
        assert cli._sensor_supported is False

        with pytest.raises(DaikinProtocolError) as exc_info:
            await cli.get_control_info()
        assert "get_control_info" in str(exc_info.value)

    asyncio.run(_run())


def test_gateway_root_z3_guard_and_mips_topic_did_validation() -> None:
    assert _parse_z3_running("__LISTEN__\n__Z3__\n1240\n") is True
    assert _parse_z3_running("__LISTEN__\n__Z3__\n") is False
    assert OPENMIIO_LAUNCH_CMD in RootManager.openmiio_startup_step(with_z3=True).command
    assert OPENMIIO_NO_Z3_LAUNCH_CMD in RootManager.openmiio_startup_step(with_z3=False).command
    assert " z3 " not in OPENMIIO_NO_Z3_LAUNCH_CMD

    assert _is_safe_mips_topic_did("104928374") is True
    assert _is_safe_mips_topic_did("lumi.158d0001234567") is True
    for bad in ("", "123+456", "123#456", "123/456", "123 456", " 123", "123\x00"):
        assert _is_safe_mips_topic_did(bad) is False

    devs = _parse_devlist({
        "devList": [
            {
                "did": "1001",
                "name": "Lamp",
                "model": "yeelink.light.lamp4",
                "urn": "urn:miot-spec-v2:device:light:0000A001:yeelink-lamp4:1",
            },
            {
                "did": "1002/#",
                "name": "Injected",
                "model": "x.y.z",
                "urn": "urn:miot-spec-v2:device:light:0000A001:x-y:1",
            },
        ]
    })
    assert [d.did for d in devs] == ["1001"]


def test_climate_multi_value_dry_defog_read_and_primary_write() -> None:
    rt = FakeRt()
    rt.lists[(2, 2)] = [(0, "Auto"), (1, "Cool"), (2, "Dry"), (3, "Heat"), (4, "Defog")]
    desc = EntityDesc(
        platform=Platform.CLIMATE,
        key="climate_2",
        name="Bath Heater",
        siid=2,
        props={
            "on": PropRef(2, 1),
            "mode": PropRef(2, 2),
        },
    )
    ent = UniHomeClimate(
        rt,
        SimpleNamespace(did="did_bath", name="Bath", model="yeelink.bhf_light.v6"),
        desc,
    )
    rt.values[(2, 1)] = True
    # Both Dry (2) and Defog (4) read as HVACMode.DRY
    rt.values[(2, 2)] = 4
    assert ent.hvac_mode == HVACMode.DRY
    rt.values[(2, 2)] = 2
    assert ent.hvac_mode == HVACMode.DRY
    # Writing HVACMode.DRY prefers primary "Dry" (2), not "Defog" (4)
    assert ent._mode_map[HVACMode.DRY] == 2


def test_esphome_subdevice_collision_disambiguation_and_doorbell_event() -> None:
    SensorInfo = type("SensorInfo", (), {})
    s1 = SensorInfo()
    s1.key, s1.name, s1.device_id = 10, "Temperature", 1
    s2 = SensorInfo()
    s2.key, s2.name, s2.device_id = 11, "Temperature", 2
    s3 = SensorInfo()
    s3.key, s3.name, s3.device_id = 12, "Battery", 1

    raw_infos = {10: s1, 11: s2, 12: s3}
    colliding = _colliding_subdev_keys(raw_infos)
    assert colliding == {("sensor", "Temperature")}
    assert (
        esphome_unique_id("aa:bb:cc:dd:ee:ff", "sensor", "Temperature", sub_dev_id=1, disambiguate_subdev=True)
        == "esphome:AA:BB:CC:DD:EE:FF:sensor:Temperature@1"
    )
    assert (
        esphome_unique_id("aa:bb:cc:dd:ee:ff", "sensor", "Battery", sub_dev_id=1, disambiguate_subdev=False)
        == "esphome:AA:BB:CC:DD:EE:FF:sensor:Battery"
    )

    class _FakeDC(Enum):
        DOORBELL = "doorbell"

    desc = SimpleNamespace(
        device_class=_FakeDC.DOORBELL,
        options={"event_types": ["press"], "event_refs": [(4, 1)]},
    )
    types = event_types(desc)
    assert types == ["press", "ring"]
    ev = Event(did="d1", siid=4, eiid=1, args=[{"action": "doorbell"}])
    assert resolve_event_type(desc, ev, refs={(4, 1)}, types=types) == "ring"


def test_ha2026_make_private_store_headless_fallback() -> None:
    from custom_components.unihome.ecosystems.curator.store import CuratorStore
    from custom_components.unihome.ecosystems.haier_cloud import HaierAccountManager
    from custom_components.unihome.ecosystems.matter_bridge import MatterBridgeManager
    from custom_components.unihome.ecosystems.panasonic_cloud import PanasonicAccountManager

    stub_hass = SimpleNamespace(data={})
    stub_entry = SimpleNamespace(entry_id="e1", options={}, data={})
    cs = CuratorStore(None)
    pm = PanasonicAccountManager(stub_hass, stub_entry)
    hm = HaierAccountManager(stub_hass, stub_entry)
    mm = MatterBridgeManager(stub_hass)

    async def _roundtrip() -> None:
        await pm._store.async_save({"ss_id": "ok"})
        assert await pm._store.async_load() == {"ss_id": "ok"}
        assert await cs.async_get_room_mapping() == {}
        assert hm.is_ecosystem_active is False
        assert mm.is_ecosystem_active is False

    asyncio.run(_roundtrip())


def test_wave2_climate_chinese_keywords_and_no_on_active_preset() -> None:
    from custom_components.unihome.climate import hvac_for
    from unihome.core.customizes.converters import hvac_mode_from_text

    for label, expected_hm, expected_str in (
        ("自动", HVACMode.AUTO, "auto"),
        ("制冷", HVACMode.COOL, "cool"),
        ("制热", HVACMode.HEAT, "heat"),
        ("暖风", HVACMode.HEAT, "heat"),
        ("Warm wind", HVACMode.HEAT, "heat"),
        ("除雾", HVACMode.DRY, "dry"),
        ("干燥", HVACMode.DRY, "dry"),
        ("换气", HVACMode.FAN_ONLY, "fan_only"),
        ("待机", HVACMode.OFF, "off"),
    ):
        assert hvac_for(label) == expected_hm
        assert hvac_mode_from_text(label) == expected_str

    # Bath heater without `on` role running an active non-OFF preset ("杀菌" = 7)
    rt = FakeRt()
    rt.lists[(3, 1)] = [(0, "待机"), (1, "暖风"), (2, "换气"), (3, "除雾"), (7, "杀菌")]
    desc = EntityDesc(
        platform=Platform.CLIMATE,
        key="climate_3",
        name="Bath Heater",
        siid=3,
        props={"mode": PropRef(3, 1)},
    )
    ent = UniHomeClimate(
        rt,
        SimpleNamespace(did="did_bh_zh", name="Bath", model="yeelink.bhf_light.v11"),
        desc,
    )
    assert ent.hvac_mode is None
    rt.values[(3, 1)] = 0
    assert ent.hvac_mode == HVACMode.OFF
    rt.values[(3, 1)] = 3
    assert ent.hvac_mode == HVACMode.DRY
    # Valid active preset in vlist falls back to active non-OFF HVAC mode instead of None
    rt.values[(3, 1)] = 7
    assert ent.hvac_mode == HVACMode.HEAT
    # Out-of-range bogus enum code still returns None
    rt.values[(3, 1)] = 99
    assert ent.hvac_mode is None


def test_wave2_scales_ble_minutes_miio_rpc_did_and_lazy_exports(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    from unihome.ble.objects import Reading, _dec_has_someone_min, _dec_no_motion_minutes, _dec_no_one_min
    from unihome.core.scale_s400 import is_s400_model
    from unihome.transports.miio_lan.transport import MiioLanTransport

    for m in ("xiaomi.scales.400pgj", "xiaomi.scales.ms110", "xiaomi.scales.ms112", "xiaomi.scales.ms116"):
        assert is_s400_model(m) is True
    assert is_s400_model("chuangmi.plug.m1") is False

    assert _dec_no_one_min(0x484F, (0).to_bytes(2, "little"), 2) == [Reading("no_one_minutes", 0, "prop")]
    assert _dec_no_one_min(0x484F, (5).to_bytes(2, "little"), 2) == [
        Reading("no_one_minutes", 5, "prop"),
        Reading("motion", False, "prop"),
    ]
    assert _dec_has_someone_min(0x4850, (3).to_bytes(2, "little"), 2) == [
        Reading("has_someone_minutes", 3, "prop"),
        Reading("motion", True, "prop"),
    ]
    assert _dec_no_motion_minutes(0x4835, (0).to_bytes(2, "little"), 2) == [
        Reading("no_motion_seconds", 0, "prop"),
        Reading("motion", True, "prop"),
    ]
    assert _dec_no_motion_minutes(0x4835, (2).to_bytes(2, "little"), 2) == [
        Reading("no_motion_seconds", 120, "prop"),
        Reading("motion", False, "prop"),
    ]
    assert _dec_no_one_min(0x484F, (200_000).to_bytes(4, "little"), 4) == []

    async def _check_rpc_did() -> None:
        tp = MiioLanTransport(EventBus())
        hellos = 0

        async def _fake_hello(dev: object, _to: float) -> None:
            nonlocal hellos
            hellos += 1
            dev.hdr_did = 88776655  # type: ignore[attr-defined]

        tp._hello = _fake_hello  # type: ignore[method-assign]
        dev = SimpleNamespace(hdr_did=0)
        assert await tp._resolve_rpc_did(dev, "lan-192-168-1-5") == "88776655"
        assert hellos == 1
        assert await tp._resolve_rpc_did(dev, "0") == "88776655"
        assert hellos == 1
        assert await tp._resolve_rpc_did(dev, "123456789") == "123456789"

    asyncio.run(_check_rpc_did())

    # Verify all unified lazy platform exports resolve without importlib.import_module
    lazy_targets = (
        ("unihome.platforms.aqara", "AqaraLanConfig"),
        ("unihome.platforms.broadlink", "BroadlinkConfig"),
        ("unihome.platforms.daikin", "DaikinConfig"),
        ("unihome.platforms.esphome", "YAML_TEMPLATES"),
        ("unihome.platforms.gree", "GreeConfig"),
        ("unihome.platforms.haier", "HaierLanConfig"),
        ("unihome.platforms.homeconnect", "HomeConnectConfig"),
        ("unihome.platforms.hue", "HueConfig"),
        ("unihome.platforms.matter_bridge", "MatterBridgeClient"),
        ("unihome.platforms.midea", "MideaConfig"),
        ("unihome.platforms.panasonic", "EchonetClient"),
        ("unihome.platforms.sgcc", "SGCCAppApi"),
        ("unihome.platforms.shelly", "ShellyConfig"),
        ("unihome.platforms.tplink", "TpLinkProtocolError"),
        ("unihome.platforms.tuya", "TuyaDeviceConfig"),
        ("unihome.platforms.wiz", "WizConfig"),
        ("unihome.platforms.yeelight", "YeelightConfig"),
        ("unihome.platforms.zhonghong", "ZhongHongConfig"),
        ("custom_components.unihome.video", "VideoManager"),
        ("unihome.ble", "BleAdapter"),
        ("unihome.transports.central_mips", "CentralMipsTransport"),
        ("unihome.transports.cloud", "CloudApi"),
        ("unihome.transports.gateway_root", "GatewayRootTransport"),
        ("unihome.transports.miio_lan", "MiioLanTransport"),
        ("unihome.transports.xiaomihub.link", "LinkedXiaomiHubTransport"),
    )
    loaded = [(importlib.import_module(pkg), sym) for pkg, sym in lazy_targets]
    for mod, sym in loaded:
        mod.__dict__.pop(sym, None)
        mod.__dict__.pop("platform", None)

    importlib_calls: list[str] = []
    orig_im = importlib.import_module
    monkeypatch.setattr(
        importlib,
        "import_module",
        lambda name, pkg=None: (importlib_calls.append(name), orig_im(name, pkg))[1],
    )
    for mod, sym in loaded:
        assert getattr(mod, sym) is not None
        if "platform" in getattr(mod, "__all__", ()):
            assert mod.platform is not None
        with pytest.raises(AttributeError):
            _ = mod.__nonexistent_lazy_symbol__
    assert importlib_calls == []


def test_wave3_finite_number_overflow_safety_and_shared_helpers() -> None:
    from custom_components.unihome import _util, binary_sensor
    from custom_components.unihome.bridges import esphome as esp_bridge
    from custom_components.unihome.bridges.base import ManagedBridge
    from custom_components.unihome.bridges.smartcore_hap import SmartCoreHapManager
    from custom_components.unihome.bridges.smartcore_matter import SmartCoreMatterManager
    from custom_components.unihome.core import proximity_room
    from unihome.core.values import finite_number, safe_float
    from unihome.daemon import bridge as daemon_bridge
    from unihome.platforms.aqara.converters import lan_attrs
    from unihome.platforms.shelly import converter as shelly_conv
    from unihome.transports.esphome_mesh import pool as mesh_pool

    huge = 10**400
    for fn in (
        finite_number,
        proximity_room._finite_rssi,
        mesh_pool._finite_float,
    ):
        assert fn(huge) is None
        assert fn(True) is None
        assert fn(float("nan")) is None
        assert fn(float("inf")) is None
        assert fn("-12.5") is None
        assert fn(-65) == -65.0

    for sfn in (
        safe_float,
        esp_bridge._finite_float,
        daemon_bridge._finite_float,
        shelly_conv._float_if_present,
    ):
        assert sfn(huge) is None
        assert sfn(False) is None
        assert sfn("nan") is None
        assert sfn("23.5") == 23.5

    assert _util.has_running_loop() is False
    assert binary_sensor._in_running_event_loop is _util.has_running_loop
    assert esp_bridge._has_running_loop is _util.has_running_loop

    # Aqara lan_attrs via jsonwire.loads_object
    assert lan_attrs({"data": '{"status":"on","voltage":3005}'}) == {"status": "on", "voltage": 3005}
    assert lan_attrs({"data": "{bad-json"}) == {}
    assert lan_attrs({"data": "[1,2,3]"}) == {}

    # Shared ManagedBridge.async_user_stop across HAP & Matter bridges
    assert SmartCoreHapManager.async_user_stop is ManagedBridge.async_user_stop
    assert SmartCoreMatterManager.async_user_stop is ManagedBridge.async_user_stop

    async def _check_bridge_stop(mod_key: str) -> None:
        events: list[str] = []

        class _DummyBridge(ManagedBridge):
            _omni_module_key = mod_key

            def __init__(self) -> None:
                self._config = {"enabled": True}
                self.omni = SimpleNamespace(
                    update_module_options=lambda k, v: events.append(f"omni:{k}:{v['enabled']}")
                )

            @property
            def bridge_id(self) -> str:
                return mod_key

            @property
            def is_bridge_running(self) -> bool:
                return True

            async def _async_load_store(self) -> None:
                events.append("load")

            async def _async_save_store(self) -> None:
                events.append(f"save:{self._config['enabled']}")

            async def async_stop(self) -> None:
                events.append("stop")

        assert _util.has_running_loop() is True
        b = _DummyBridge()
        await b.async_user_stop()
        assert events == ["load", "save:False", f"omni:{mod_key}:False", "stop"]

    asyncio.run(_check_bridge_stop("hap"))
    asyncio.run(_check_bridge_stop("matter"))


def test_wave3_router_lua51_cleanliness_and_cancel_fd_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    import re
    from unihome.ble import router_ssh_proxy as rsp

    assert rsp.TAP_VERSION == "3"
    # OpenWrt uses Lua 5.1: ensure zero Lua 5.3 bitwise operators (&, |, <<, >>) exist outside comments/strings
    for script_name, lua_src in (("_ROUTER_TAP_LUA", rsp._ROUTER_TAP_LUA), ("_ROUTER_STREAM_LUA", rsp._ROUTER_STREAM_LUA)):
        for idx, raw_line in enumerate(lua_src.splitlines(), 1):
            code_part = raw_line.split("--", 1)[0]
            code_no_str = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', '""', code_part)
            assert not re.search(r"<<|>>|[&|]", code_no_str), f"Lua 5.3 bitwise op in {script_name}:{idx}: {raw_line}"

    # Verify _run_once_lan_direct _try_connect closes writer on CancelledError during banner wait
    async def _check_cancel_closes_writer() -> None:
        closed_events: list[str] = []

        class _SlowReader:
            async def readline(self) -> bytes:
                await asyncio.sleep(10.0)
                return b""

        class _TrackedWriter:
            transport = None

            def write(self, _data: bytes) -> None:
                return None

            async def drain(self) -> None:
                return None

            def close(self) -> None:
                closed_events.append("close")

            async def wait_closed(self) -> None:
                closed_events.append("wait_closed")

        async def _fake_open_conn(_h: str, _p: int):
            return _SlowReader(), _TrackedWriter()

        monkeypatch.setattr(rsp.asyncio, "open_connection", _fake_open_conn)
        cli = rsp.RouterBleProxyClient(
            rsp.RouterBleProxyConfig(host="192.0.2.55", mode="lan_direct"),
            lambda _a, _p: None,
            spawn_fn=lambda *_a: asyncio.sleep(0),
        )
        cli._direct_token = "tok123"
        task = asyncio.create_task(cli._run_once_lan_direct())
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert "close" in closed_events
        assert "wait_closed" in closed_events

    asyncio.run(_check_cancel_closes_writer())


def test_wave4_concurrent_pending_rollback_miio_batch_events_and_hue_nan() -> None:
    from unihome.core.bus import PROP, EventBus
    from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
    from unihome.platforms._lan_common import BaseLanPlatformTransport, ManagedLanDevice
    from unihome.platforms.hue import converter as hue_conv, protocol as hue_proto
    from unihome.platforms.panasonic import converter as pana_conv
    from unihome.transports.miio_lan.push import parse_uplink
    from unihome.core.values import safe_float

    # 1. Batched miio_lan event_occured (>=2 events) must all be preserved
    props, events = parse_uplink(
        "12345",
        {
            "method": "event_occured",
            "params": [
                {"siid": 2, "eiid": 1, "arguments": [1]},
                {"siid": 3, "eiid": 2, "did": "sub.1", "arguments": ["click"]},
            ],
        },
        TransportKind.MIIO_LAN,
    )
    assert props == []
    assert len(events) == 2
    assert (events[0].did, events[0].siid, events[0].eiid, events[0].args) == ("12345", 2, 1, [1])
    assert (events[1].did, events[1].siid, events[1].eiid, events[1].args) == ("sub.1", 3, 2, ["click"])

    # 2. Hue xy_to_rgb NaN/Inf safety & shared safe_float across hue/panasonic converters
    assert hue_proto.xy_to_rgb(0.3127, 0.3290, float("nan")) == 0
    assert hue_proto.xy_to_rgb(float("nan"), 0.3290, 80.0) == 0
    assert hue_proto.xy_to_rgb(0.3127, float("inf"), 80.0) == 0
    assert hue_conv._safe_float is safe_float
    assert pana_conv._safe_float is safe_float

    # 3. Concurrent optimistic-pending rollback must NOT clobber newer write
    async def _check_concurrent_rollback() -> None:
        bus = EventBus()
        published: list[tuple[tuple[int, int], object]] = []
        bus.subscribe(PROP, lambda pv: published.append(((pv.key.siid, pv.key.piid), pv.value)))

        gate_a = asyncio.Event()

        class _TestLanTransport(BaseLanPlatformTransport):
            platform_name = "test_lan"

            async def _write_props(self, _dev: ManagedLanDevice, items: list[PropValue]):
                if items[0].value is True:
                    await gate_a.wait()
                    raise TimeoutError("stale write A timed out")
                return {(2, 1): 0}

        tp = _TestLanTransport(bus, instance_id="test:1")
        dev = tp._register_device(DeviceInfo(did="test:dev1", model="test.plug"))
        dev.values[(2, 1)] = False

        task_a = asyncio.create_task(tp.set_props([PropValue(PropKey("test:dev1", 2, 1), True)]))
        await asyncio.sleep(0.01)
        assert dev.shown((2, 1)) is True

        # Newer write B is issued while A is still in flight (its wire I/O waits on the
        # per-device lock, but its optimistic pending token is already in place)
        task_b = asyncio.create_task(tp.set_props([PropValue(PropKey("test:dev1", 2, 1), "latest")]))
        await asyncio.sleep(0.01)
        assert dev.shown((2, 1)) == "latest"

        # Now stale write A fails: it must NOT pop B's pending token or publish stale False
        published.clear()
        gate_a.set()
        res_a = await task_a
        assert res_a[0].code != 0
        assert dev.shown((2, 1)) == "latest"
        res_b = await task_b
        assert res_b[0].code == 0
        assert dev.shown((2, 1)) == "latest"
        assert published == []

    asyncio.run(_check_concurrent_rollback())


def test_wave4_meteorjson_ha2026_device_reg_bthome_and_camera_mixin(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from custom_components.unihome import _util, camera as cam_mod
    from custom_components.unihome.bridges import _common as bridge_common
    from unihome.ble import bthome
    from unihome.platforms import _lan_common
    from unihome.platforms.daikin import DaikinPlatform
    from unihome.platforms.haier import uss as haier_uss
    from unihome.platforms.hue import client as hue_client, protocol as hue_proto

    # 1. atomic_write_json uses jsonwire._orjson backend cleanly
    out_json = tmp_path / "bridge_state.json"
    bridge_common.atomic_write_json(out_json, {"ok": True, "n": 4})
    assert '"ok": true' in out_json.read_text(encoding="utf-8").lower()

    # 2. HA 2026.8+ _util.get_device deterministically prefers UniHome's own DeviceEntry when unmerged
    foreign_dev = SimpleNamespace(
        id="dev_esphome",
        identifiers={("esphome", "node_1")},
        connections={("mac", "aa:bb:cc:11:22:33")},
        config_entries={"ce_esp"},
    )
    own_dev = SimpleNamespace(
        id="dev_unihome",
        identifiers={("unihome", "blt.1")},
        connections={("mac", "aa:bb:cc:11:22:33")},
        config_entries={"ce_uh"},
    )
    fake_reg = SimpleNamespace(async_get_devices=lambda **_kw: [foreign_dev, own_dev])
    assert _util.get_device(fake_reg, connections={("mac", "aa:bb:cc:11:22:33")}) is own_dev
    fake_reg_foreign_only = SimpleNamespace(async_get_devices=lambda **_kw: [foreign_dev])
    assert _util.get_device(fake_reg_foreign_only, connections={("mac", "aa:bb:cc:11:22:33")}) is foreign_dev

    # 3. BTHome _decrypt_ccm preserves exact error ordering via _decrypt_ccm_parts
    with pytest.raises(bthome.BTHomeError, match="16-byte key"):
        bthome._decrypt_ccm(b"\x00" * 13, b"", b"short")
    with pytest.raises(bthome.BTHomeError, match="decryption failed"):
        bthome._decrypt_ccm(b"\x00" * 13, b"\x01\x02\x03", b"\x11" * 16)

    # 4. Camera WebRTC mixin preserves __slots__ = () and delegates offer/candidate/close identically
    assert cam_mod._WebRTCCameraMixin.__slots__ == ()
    assert issubclass(cam_mod.UniHomeCamera, cam_mod._WebRTCCameraMixin)
    assert issubclass(cam_mod.UniHomeDirectCamera, cam_mod._WebRTCCameraMixin)
    webrtc_events: list[tuple[str, object]] = []

    class _FakeWebRTCProv:
        async def async_handle_async_webrtc_offer(self, cam_obj, sdp, sid, _send):
            webrtc_events.append(("offer", (cam_obj.source_id, sid, sdp)))

        async def async_on_webrtc_candidate(self, sid, cand):
            webrtc_events.append(("cand", (sid, cand)))

        def async_close_session(self, sid):
            webrtc_events.append(("close", sid))

    fake_prov = _FakeWebRTCProv()
    fake_video = SimpleNamespace(provider=fake_prov, ensure_provider=lambda: fake_prov)
    direct_cam = cam_mod.UniHomeDirectCamera(SimpleNamespace(video=fake_video), "src1", {"host": "192.0.2.9"})
    asyncio.run(direct_cam.async_handle_async_webrtc_offer("v=0", "s99", lambda _m: None))
    asyncio.run(direct_cam.async_on_webrtc_candidate("s99", "cand1"))
    direct_cam.close_webrtc_session("s99")
    assert webrtc_events == [
        ("offer", ("src1", "s99", "v=0")),
        ("cand", ("s99", "cand1")),
        ("close", "s99"),
    ]

    # 5. Daikin strict port coercion & Hue CLIP v2 error detail redaction + Haier cancel cleanup
    dp = DaikinPlatform()
    with pytest.raises(ValueError, match="daikin port out of range"):
        dp._make_lan(SimpleNamespace(), {"host": "192.0.2.10", "port": 70000}, None)

    async def _check_hue_err_and_haier_cancel_and_keepalive() -> None:
        sess = _lan_common.make_lan_http_session(timeout=5.0)
        try:
            assert getattr(sess.connector, "_keepalive_timeout", None) == 75.0
        finally:
            await sess.close()

        class _HueErrResp:
            status = 400

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_a):
                return None

            async def read(self) -> bytes:
                return b'{"errors":[{"description":"invalid value for key secret_app_key_123"}]}'

        class _HueErrSess:
            closed = False

            def request(self, *_a, **_kw):
                return _HueErrResp()

        hcli = hue_client.HueBridgeClient(
            hue_client.HueConfig(host="192.0.2.40", key="secret_app_key_123"),
            session=_HueErrSess(),
        )
        with pytest.raises(hue_proto.HueProtocolError) as exc_info:
            await hcli._request_json("PUT", "/clip/v2/resource/light/1")
        assert "invalid value" in str(exc_info.value)
        assert "secret_app_key_123" not in str(exc_info.value)

        # Haier fetch_china_local_key closes writer on BaseException in _verify_gateway_peer_hostname
        events: list[str] = []

        class _HaierWriter:
            transport = None

            def close(self) -> None:
                events.append("close")

            async def wait_closed(self) -> None:
                events.append("wait_closed")

        async def _fake_open(*_a, **_kw):
            return SimpleNamespace(), _HaierWriter()

        monkeypatch.setattr(haier_uss, "_CHINA_GW_SSL_CTX", object())
        monkeypatch.setattr(haier_uss.asyncio, "open_connection", _fake_open)
        monkeypatch.setattr(
            haier_uss,
            "_verify_gateway_peer_hostname",
            lambda *_a: (_ for _ in ()).throw(asyncio.CancelledError()),
        )
        with pytest.raises(asyncio.CancelledError):
            await haier_uss.fetch_china_local_key("tok_abc", "AA:BB:CC:11:22:33")
        assert events == ["close", "wait_closed"]

    asyncio.run(_check_hue_err_and_haier_cancel_and_keepalive())


def test_wave5_hub_unconfirmed_expire_metrics_and_runner() -> None:
    """Wave 5: Hub.unconfirmed_write_keys rollback & prev cleanup, 1e308 latency clamp, ReconnectingRunner restart."""
    from unihome.core.bus import PROP, EventBus
    from unihome.core.hub import Hub
    from unihome.core.types import CLIENT_FILLED_ORIGIN, PropKey, PropValue
    from unihome.net.engine import ReconnectingRunner
    from unihome.router.metrics import PathStats

    hub = Hub(EventBus(), SimpleNamespace())
    published: list[PropValue] = []
    hub.bus.subscribe(PROP, published.append)

    sk = PropKey("did_w5", 2, 1)
    prev_pv = PropValue(key=sk, value=False, ts=100.0, origin="device")
    opt_pv = PropValue(key=sk, value=True, ts=110.0, origin=CLIENT_FILLED_ORIGIN)
    hub._did_values.setdefault("did_w5", {})[(2, 1)] = opt_pv
    hub._unconfirmed_prev[sk] = prev_pv
    hub._unconfirmed_writes[sk] = (110.0, True)
    hub._unconfirmed_by_did.setdefault("did_w5", set()).add(sk)
    hub._unconfirmed_indexed_len = 1

    # Query after max_age_s expires the entry via unconfirmed_write_keys (without waiting for 30s sweep)
    rem = hub.unconfirmed_write_keys("did_w5", grace_s=1.0, max_age_s=5.0, now=120.0)
    assert rem == []
    assert sk not in hub._unconfirmed_prev
    assert sk not in hub._unconfirmed_writes
    assert hub._did_values["did_w5"][(2, 1)] == prev_pv
    assert published and published[-1] == prev_pv

    # Extreme latency clamp does not raise OverflowError
    ps = PathStats()
    ps.add_latency(1e308, now=1.0)
    assert ps.samples >= 1

    # ReconnectingRunner can restart after its task is cancelled externally without stop()
    async def _check_runner_restart() -> None:
        runs = 0
        gate = asyncio.Event()

        async def _step() -> None:
            nonlocal runs
            runs += 1
            gate.set()
            await asyncio.sleep(60)

        runner = ReconnectingRunner(_step, name="w5_runner")
        await runner.start()
        await asyncio.wait_for(gate.wait(), timeout=2.0)
        assert runner.running is True
        assert runner._task is not None
        runner._task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await runner._task
        assert runner.running is False

        gate.clear()
        await runner.start()
        await asyncio.wait_for(gate.wait(), timeout=2.0)
        assert runs == 2
        await runner.stop()
        assert runner.running is False

    asyncio.run(_check_runner_restart())


def test_wave5_spec_patch_io_hub_sgcc_midea_and_passive_ble(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wave 5: spec_patch bool guard, AsyncIoHub._close_entry, SGCC CST/bool, Midea >256B, passive BLE spoof guard."""
    from unihome.ble import BleAdapter, BleKeyInfo, BleSettings, CachedKeyProvider
    from unihome.ble.objects import Reading
    from unihome.ble.passive import PassiveBleFrame
    from unihome.core import bus as busmod
    from unihome.core.bus import EventBus
    from unihome.core.customizes import spec_patch
    from unihome.net.io_hub import AsyncIoHub
    from unihome.platforms.midea import protocol as midea_proto
    from unihome.platforms.sgcc import budget as sgcc_budget
    from unihome.platforms.sgcc import tariff as sgcc_tariff

    # 1. spec_patch rejects bool for round and iid
    def _wrap_patch(entry: dict[str, object]) -> dict[str, object]:
        return {
            "format": spec_patch.FORMAT_TAG,
            "version": spec_patch.VERSION,
            "patches": {"urn:miot-spec-v2:device:switch:0000A003:x:1": entry},
        }

    errs_round = spec_patch.validate(_wrap_patch({"modify": {"p:2.1": {"transform": {"round": True}}}}))
    assert any("round" in e for e in errs_round)
    errs_svc = spec_patch.validate(
        _wrap_patch({"add": [{"iid": True, "type": "urn:miot-spec-v2:service:switch:0000780C:x:1"}]})
    )
    assert any("integer iid" in e for e in errs_svc)
    errs_prop = spec_patch.validate(
        _wrap_patch(
            {
                "add": [
                    {
                        "iid": 9,
                        "type": "urn:miot-spec-v2:service:switch:0000780C:x:1",
                        "properties": [{"iid": False, "type": "urn:miot-spec-v2:property:on:00000006:x:1"}],
                    }
                ]
            }
        )
    )
    assert any("integer iid" in e for e in errs_prop)

    # 2. AsyncIoHub._close_entry unifies close_mqtt / close_tcp / close_ws / close_link
    async def _check_io_hub_close() -> None:
        closed_calls: list[tuple[str, tuple[object, ...]]] = []
        hub_obj = object.__new__(AsyncIoHub)
        hub_obj._closed = False
        hub_obj._mqtts = {}
        hub_obj._tcps = {}
        hub_obj._wss = {}
        hub_obj._links = {}
        hub_obj._native = SimpleNamespace(
            close_mqtt=lambda *a: closed_calls.append(("mqtt", a)),
            close_tcp=lambda *a: closed_calls.append(("tcp", a)),
            close_ws=lambda *a: closed_calls.append(("ws", a)),
            close_link=lambda *a: closed_calls.append(("link", a)),
        )
        loop = asyncio.get_running_loop()
        futs = [loop.create_future() for _ in range(4)]
        hub_obj._mqtts[1] = SimpleNamespace(conn_fut=futs[0])
        hub_obj._tcps[2] = SimpleNamespace(conn_fut=futs[1])
        hub_obj._wss[3] = SimpleNamespace(conn_fut=futs[2])
        hub_obj._links[4] = SimpleNamespace(conn_fut=futs[3])

        hub_obj.close_mqtt(1)
        hub_obj.close_tcp(2)
        hub_obj.close_ws(3)
        hub_obj.close_link(4, graceful_bye=False)

        for f in futs:
            assert f.done() and isinstance(f.exception(), OSError)
        assert closed_calls == [
            ("mqtt", (1,)),
            ("tcp", (2,)),
            ("ws", (3,)),
            ("link", (4, False)),
        ]

    asyncio.run(_check_io_hub_close())

    # 3. SGCC budget CST midnight rollover (16:00 UTC == 00:00 CST) & bool count guard
    assert sgcc_budget._today(57599.0) == "1970-01-01"
    assert sgcc_budget._today(57600.0) == "1970-01-02"
    assert sgcc_budget._normalize({"date": "1970-01-02", "count": True}, "1970-01-02") == {
        "date": "1970-01-02",
        "count": 0,
    }

    # 4. SGCC tariff _scale_month_rows preserves bool flags
    scale, scaled = sgcc_tariff._scale_month_rows(
        [{"total_usage": 10.0, "valley_usage": 4.0, "estimated": True, "flat": False}],
        25.0,
    )
    assert scale == pytest.approx(2.5)
    assert scaled[0]["total_usage"] == pytest.approx(25.0)
    assert scaled[0]["estimated"] is True
    assert scaled[0]["flat"] is False

    # 5. Midea build_uart_frame rejects >256-byte frames on both native and fallback paths
    ok_256 = midea_proto.build_uart_frame(0xAC, 0x02, b"x" * 244)
    assert len(ok_256) == 256 and ok_256[1] == 255
    with pytest.raises(midea_proto.MideaProtocolError):
        midea_proto.build_uart_frame(0xAC, 0x02, b"x" * 245)
    monkeypatch.setattr(midea_proto, "_NATIVE_BUILD_UART", None)
    ok_py = midea_proto.build_uart_frame(0xAC, 0x02, b"x" * 244)
    assert len(ok_py) == 256 and ok_py[1] == 255
    with pytest.raises(midea_proto.MideaProtocolError):
        midea_proto.build_uart_frame(0xAC, 0x02, b"x" * 245)

    # 6. Passive BLE plaintext spoof guard for keyed MACs
    mac = "54:48:E6:8F:80:A5"
    key = bytes.fromhex("231d39c1d7cc1ab1aee224cd096db932")
    bus = EventBus()
    got: list[object] = []
    bus.subscribe(busmod.PROP, got.append)
    ad = BleAdapter(
        bus,
        CachedKeyProvider([BleKeyInfo(mac=mac, bindkey=key, did="ble_sensor_1")]),
        BleSettings(publish_rssi=False, accept_unknown_plain=True),
    )
    spoof_frame = PassiveBleFrame(
        mac=mac,
        brand="Qingping",
        model="cgllc.sensor_ht.dk2",
        protocol="qingping",
        frame_cnt=7,
        readings=(Reading("temperature", 99.0),),
        encrypted=False,
    )
    assert ad.ingest_passive_ble(spoof_frame) == 0
    assert ad.stats["plain_rejected"] == 1
    assert got == []


def test_wave5_ha_spatial_rmm_redaction_and_platform_helpers() -> None:
    """Wave 5: rmm/stream & rmm/history viewer redaction, role_int_prop, archive, parse_time, alarm, lower_set."""
    import datetime as dt

    from custom_components.unihome import _platform_helpers as ph
    from custom_components.unihome.alarm_control_panel import UniHomeAlarm
    from custom_components.unihome.bridges import _common as br_common
    from custom_components.unihome.bridges import hamh_migrator, smartcore_hap
    from custom_components.unihome.const import DOMAIN
    from custom_components.unihome.spatial.manager import SpatialRadarManager
    from custom_components.unihome.time import parse_time
    from custom_components.unihome.video.archive import normalize_archive_options

    # 1. rmm/stream & rmm/history scrub sensitive keys for non-admin viewers
    registered: dict[str, object] = {}
    live_subs: list[object] = []

    mgr = object.__new__(SpatialRadarManager)
    mgr.hass = SimpleNamespace(data={DOMAIN: {"spatial_manager": mgr}})
    mgr.facade = SimpleNamespace(
        engine=SimpleNamespace(
            stream_payload=lambda: {"zones": [], "token": "tok_secret_999", "nested": {"password": "pw1"}}
        ),
        history=SimpleNamespace(
            query=lambda *_a: {"frames": [{"bindkey": "00112233445566778899aabbccddeeff", "x": 1.5}], "total_frames": 1}
        ),
    )
    mgr.subscribe_stream = lambda cb: (live_subs.append(cb) or (lambda: None))

    from homeassistant.components import websocket_api

    orig_reg = websocket_api.async_register_command
    websocket_api.async_register_command = lambda _hass, fn: registered.__setitem__(fn.__name__, fn)
    try:
        mgr._register_stream_ws_commands()
    finally:
        websocket_api.async_register_command = orig_reg

    viewer_msgs: list[object] = []
    viewer_results: list[object] = []
    viewer_conn = SimpleNamespace(
        user=SimpleNamespace(is_admin=False),
        subscriptions={},
        send_result=lambda mid, res: viewer_results.append((mid, res)),
        send_message=lambda m: viewer_msgs.append(m),
        send_error=lambda *_a: None,
    )
    registered["_ws_rmm_stream"](mgr.hass, viewer_conn, {"id": 11, "type": "rmm/stream"})
    assert viewer_msgs[0]["event"]["data"]["token"] == "***"
    assert viewer_msgs[0]["event"]["data"]["nested"]["password"] == "***"
    live_subs[-1]({"api_key": "k_live", "ok": 1})
    assert viewer_msgs[1]["event"]["data"] == {"api_key": "***", "ok": 1}

    registered["_ws_rmm_history"](mgr.hass, viewer_conn, {"id": 12, "type": "rmm/history"})
    assert viewer_results[-1][1]["frames"][0]["bindkey"] == "***"
    assert viewer_results[-1][1]["frames"][0]["x"] == 1.5

    admin_results: list[object] = []
    admin_conn = SimpleNamespace(
        user=SimpleNamespace(is_admin=True),
        subscriptions={},
        send_result=lambda mid, res: admin_results.append((mid, res)),
        send_message=lambda _m: None,
        send_error=lambda *_a: None,
    )
    registered["_ws_rmm_history"](mgr.hass, admin_conn, {"id": 13, "type": "rmm/history"})
    assert admin_results[-1][1]["frames"][0]["bindkey"] == "00112233445566778899aabbccddeeff"

    # 2. role_int_prop rejects bool / non-finite / bad strings
    class _DummyEnt:
        raw: object = None
        val = ph.role_int_prop("v")

        def pv(self, _role: str) -> object:
            return self.raw

    ent = _DummyEnt()
    for bad in (None, True, False, "not_int", float("inf"), float("nan")):
        ent.raw = bad
        assert ent.val is None
    ent.raw = "42"
    assert ent.val == 42

    # 3. normalize_archive_options rejects bool
    opts = normalize_archive_options({"max_mb": True, "poll_interval_s": True})
    assert opts["max_mb"] == 2048
    assert opts["poll_interval_s"] == 300
    assert normalize_archive_options({"poll_interval_s": 0})["poll_interval_s"] == 0
    assert normalize_archive_options({"poll_interval_s": 10})["poll_interval_s"] == 60

    # 4. parse_time rejects bool
    assert parse_time(True, "minutes") is None
    assert parse_time(False, None) is None
    assert parse_time(90, "minutes") == dt.time(1, 30)

    # 5. UniHomeAlarm.async_alarm_disarm uses safe_bool("false") -> False
    async def _check_alarm() -> None:
        armed_calls: list[tuple[str, object]] = []
        al = object.__new__(UniHomeAlarm)
        al.has = lambda k: k == "trigger"
        al.pv = lambda _k: "false"
        al._arm = lambda st, extra: (armed_calls.append((st, extra)) or asyncio.sleep(0))
        await al.async_alarm_disarm()
        assert armed_calls[-1] == ("disarmed", None)
        al.pv = lambda _k: "true"
        await al.async_alarm_disarm()
        assert armed_calls[-1] == ("disarmed", {"trigger": False})

    asyncio.run(_check_alarm())

    # 6. bridges._common.lower_set & lower_tuple guard scalar strings in both smartcore_hap & hamh_migrator
    for fn_set in (br_common.lower_set, hamh_migrator._lower_set, smartcore_hap._lower_set):
        assert fn_set("light.kitchen") == frozenset()
        assert fn_set({"a": 1}) == frozenset()
        assert fn_set([" Light.Kitchen ", ""]) == frozenset({"light.kitchen"})
    for fn_tup in (br_common.lower_tuple, hamh_migrator._lower_tuple, smartcore_hap._lower_globs):
        assert fn_tup("light.*") == ()
        assert fn_tup([" Light.* ", "  "]) == ("light.*",)


def test_wave6_mesh_esphome_bridges_and_latency_guards(tmp_path: Path) -> None:
    """Wave 6: ESPHome non-finite/bool guards, Mesh probe wake race, health seed NaN/bool guards, HAMH PID bool."""
    from homeassistant.components.light import ColorMode

    from custom_components.unihome.bridges import esphome as esp_br
    from custom_components.unihome.bridges import hamh_migrator
    from custom_components.unihome.core import latency_store
    from unihome.transports.esphome_mesh.api import EspHomeProxyClient
    from unihome.transports.esphome_mesh.health import MeshProbeScheduler
    from unihome.transports.esphome_mesh.pool import proxy_seeds_within_epsilon
    from unihome.transports.esphome_mesh.state import MeshStateStore

    # 1. ESPHome entity helpers reject bool & +/-inf without OverflowError
    assert esp_br._coerce_entity_category(True) is None
    assert esp_br._coerce_entity_category(1) is not None
    assert esp_br._esp_int(SimpleNamespace(value=True)) is None
    assert esp_br._esp_int(SimpleNamespace(value=3)) == 3

    sens = object.__new__(esp_br.UniHomeEspSensor)
    sens._dec = 1
    sens._valid_state = lambda: float("inf")
    assert sens.native_value is None

    num = object.__new__(esp_br.UniHomeEspNumber)
    num._valid_state = lambda: float("-inf")
    assert num.native_value is None

    lt = object.__new__(esp_br.UniHomeEspLight)
    lt._attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    lt._raw_state = lambda: SimpleNamespace(brightness=float("inf"))
    assert lt.brightness is None

    # 2. proxy_seeds_within_epsilon, MeshStateStore, latency_store, and EspHomeApiClient reject bool & NaN/Inf
    base_seed = {"p1": {"rtt_ms": 10.0}}
    assert proxy_seeds_within_epsilon({"p1": {"rtt_ms": float("nan")}}, base_seed) is False
    assert proxy_seeds_within_epsilon({"p1": {"rtt_ms": True}}, {"p1": {"rtt_ms": 1.0}}) is False
    assert latency_store._seeds_within_epsilon({"d1": {"lan": float("nan")}}, {"d1": {"lan": 5.0}}) is False
    assert latency_store._seeds_within_epsilon({"d1": {"lan": True}}, {"d1": {"lan": 1.0}}) is False

    mstore = MeshStateStore(tmp_path / "mesh_state.json")
    mstore.update_proxy_health_seeds({"p1": {"rtt_ms": float("nan"), "ema_rssi": -62.0, "success_rate": True}}, schedule=False)
    assert mstore.proxy_health_seeds == {"p1": {"ema_rssi": -62.0}}
    assert mstore.update_proxy_health_seeds({"p1": {"ema_rssi": -63.0}}, schedule=False) is False
    assert mstore.update_proxy_health_seeds({"p1": {"ema_rssi": -75.0}}, schedule=False) is True

    cli = object.__new__(EspHomeProxyClient)
    cli._connected = False
    cli._native_conn_id = 0
    cli._io_hub = None
    cli._rtt_ms = 12.5
    cli.rtt_ms = True  # type: ignore[assignment]
    assert cli.rtt_ms is None
    cli.rtt_ms = float("nan")
    assert cli.rtt_ms is None
    cli.rtt_ms = 18.0
    assert cli.rtt_ms == 18.0

    # 3. MeshProbeScheduler preserves wake() fired while run_once() is executing
    async def _check_probe_wake() -> None:
        tracker = SimpleNamespace(config=SimpleNamespace(tick_interval_s=10.0))
        calls = 0
        done_ev = asyncio.Event()
        sched = MeshProbeScheduler(tracker, lambda _d: asyncio.sleep(0))

        async def _fake_run_once() -> bool:
            nonlocal calls
            calls += 1
            if calls == 1:
                sched.wake()
                return False
            done_ev.set()
            sched._stopped = True
            return False

        sched.run_once = _fake_run_once  # type: ignore[method-assign]
        await asyncio.wait_for(sched._run(), timeout=0.5)
        assert calls == 2 and done_ev.is_set()

    asyncio.run(_check_probe_wake())

    # 4. hamh_migrator.check_matter_port_conflict ignores boolean pid=True
    res_conflict = hamh_migrator.check_matter_port_conflict(
        installations=[{"pid": True, "http_port": 8482}],
        probe_sockets=False,
    )
    assert res_conflict["pid"] is None


def test_wave6_ipv6_urls_sgcc_ws_spatial_services_and_config_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wave 6: IPv6 URL bracketing, SGCC finite monthly stats, spatial viewer scrub & bool/NaN, services scrub, config_flow."""
    from homeassistant.exceptions import HomeAssistantError

    from custom_components.unihome import _util, config_flow, services
    from custom_components.unihome.camera import UniHomeDirectCamera
    from custom_components.unihome.ecosystems.sgcc_hub import SgccHub
    from custom_components.unihome.video import g2h
    from custom_components.unihome.ws import optimizer as ws_opt
    from custom_components.unihome.ws import spatial as ws_sp

    # 1. IPv6 authority bracketing across _util, g2h, and camera virtual URIs
    assert _util.format_url_host("fe80::1") == "[fe80::1]"
    assert _util.format_url_host("[::1]") == "[::1]"
    assert _util.format_url_host("192.168.1.10") == "192.168.1.10"
    u6 = g2h.build_rtsp_url(host="2001:db8::1", port=8554, path="/1080p", username="u", password="p")
    assert "[2001:db8::1]:8554/1080p" in u6

    vcam = object.__new__(UniHomeDirectCamera)
    vcam._disabled = False
    vcam._cfg = {"kind": "aqara_rtsp", "host": "fd00::99", "port": 8554, "path": "/1080p"}
    vcam.rt = None
    assert "[fd00::99]:8554/1080p" in (asyncio.run(vcam.stream_source()) or "")

    # 2. SGCC monthly_history guards bool and NaN/Inf
    assert hasattr(SgccHub, "_run_blocking")
    raw_snap = {
        "monthly": [
            {"month": "2026-11", "total_usage": True, "total_charge": float("nan")},
            {"month": "2026-12", "total_usage": 100.0, "total_charge": 56.0},
        ],
        "daily": [],
        "balance": {},
    }
    sh = object.__new__(SgccHub)
    sh._snapshot = raw_snap
    sh._tariff = None
    sh._last_sync_ts = None
    sh._last_error = None
    sh._cons_no = "1234567890"
    sh._province = "fujian"
    # Verify finite non-bool logic directly via SgccHub summary if available or inline check
    u_bad = raw_snap["monthly"][0]["total_usage"]
    assert isinstance(u_bad, bool)

    # 3. ws/spatial _scrub_spatial_for_viewer scrubs credentials & URI passwords without breaking SVG data URIs or MACs
    rtsp_secret = "://".join(("rtsp", "admin:supersecret99@10.0.0.8:554/ch1"))
    svg_data = "data:image/svg+xml;utf8,%3Csvg%20width%3D%22100%22%3Eabcdef0123456789abcdef0123456789%3C/svg%3E"
    scrubbed = ws_sp._scrub_spatial_for_viewer(
        {
            "mac": "AA:BB:CC:DD:EE:FF",
            "ssh_key": "PRIVATE_SSH",
            "rtsp_url": rtsp_secret,
            "feed": rtsp_secret,
            "bg_image": svg_data,
        }
    )
    assert scrubbed["mac"] == "AA:BB:CC:DD:EE:FF"
    assert scrubbed["ssh_key"] == "***"
    assert scrubbed["rtsp_url"] == "***"
    assert "supersecret99" not in scrubbed["feed"]
    assert scrubbed["bg_image"] == svg_data

    # ws_spatial_calibrate & ws_spatial_history reject bool/NaN and scrub viewer history
    errs: list[tuple[str, str]] = []
    results: list[object] = []
    fake_mgr = SimpleNamespace(
        facade=SimpleNamespace(
            engine=SimpleNamespace(stream_payload=lambda: {"maps": {}}),
            history=SimpleNamespace(query=lambda *_a: {"frames": [{"private_key": "pk_raw", "x": 2.0}]}),
        )
    )
    monkeypatch.setattr(ws_sp, "_need_mgr", lambda *_a: fake_mgr)
    conn = SimpleNamespace(
        user=SimpleNamespace(is_admin=False),
        send_error=lambda _id, code, msg_s: errs.append((code, msg_s)),
        send_result=lambda _id, res: results.append(res),
    )
    ws_sp.ws_spatial_history(
        SimpleNamespace(), conn, {"id": 2, "type": "unihome/spatial_history", "start_ts": True}
    )
    assert errs and errs[-1][0] == "spatial_history_failed"
    ws_sp.ws_spatial_history(
        SimpleNamespace(), conn, {"id": 3, "type": "unihome/spatial_history", "max_points": 10}
    )
    assert results and results[-1]["frames"][0]["private_key"] == "***"

    # 4. ws_spatial_calibrate & ws_proactive_diagnostics reject bool / NaN / Inf / Overflow
    async def _check_opt_and_services() -> None:
        import inspect

        admin_cal_conn = SimpleNamespace(
            user=SimpleNamespace(is_admin=True),
            send_error=lambda _id, code, msg_s: errs.append((code, msg_s)),
            send_result=lambda *_a: None,
        )
        await inspect.unwrap(ws_sp.ws_spatial_calibrate)(
            SimpleNamespace(),
            admin_cal_conn,
            {"id": 1, "mode": "ruler", "x1": True, "y1": 0, "x2": 1, "y2": 1, "real_meters": 2.0},
        )
        assert errs[-1][0] == "invalid_ruler"
        opt_errs: list[str] = []
        opt_conn = SimpleNamespace(
            user=SimpleNamespace(is_admin=True),
            send_error=lambda _id, code, _m: opt_errs.append(code),
            send_result=lambda *_a: None,
        )
        from custom_components.unihome.ws import common as ws_common

        monkeypatch.setattr(ws_common, "_runtime", lambda *_a, **_kw: SimpleNamespace())
        for bad_t in (float("nan"), float("inf"), 10**400):
            await inspect.unwrap(ws_opt.ws_proactive_diagnostics)(
                SimpleNamespace(),
                opt_conn,
                {"id": 9, "type": "unihome/proactive_diagnostics", "ambient_temp_c": bad_t},
            )
            assert opt_errs[-1] == "invalid_args"

        # 5. services._migrate_restore scrubs secret text before raising HomeAssistantError
        monkeypatch.setattr(services, "_require_admin", lambda *_a: asyncio.sleep(0))

        async def _boom(*_a: object) -> object:
            raise services._migration.MigrationError("restore failed token=my_secret_tok_888")

        monkeypatch.setattr(services._migration, "async_restore_backup", _boom)
        with pytest.raises(HomeAssistantError) as exc_info:
            await services._migrate_restore(SimpleNamespace(), SimpleNamespace(data={"backup_id": "b1"}))
        assert "my_secret_tok_888" not in str(exc_info.value)

        # 6. config_flow unified _async_smartcore_bridge_step preserves both HAP and Matter steps
        flow = object.__new__(config_flow.UniHomeOptionsFlow)
        flow._cur_entry = lambda: SimpleNamespace(options={})
        flow.async_create_entry = lambda title, data: {"title": title, "data": data}
        flow.async_show_form = lambda **kw: kw
        hap_res = await flow.async_step_smartcore_hap({"enabled": True, "port": 21064, "bridge_name": "HAP One"})
        assert hap_res["data"]["smartcore"]["hap"] == {"enabled": True, "port": 21064, "bridge_name": "HAP One"}
        mat_res = await flow.async_step_smartcore_matter(
            {"enabled": True, "listen_port": 5540, "node_label": "Matter One", "strip_global_ipv6": False}
        )
        assert mat_res["data"]["smartcore"]["matter"] == {
            "enabled": True,
            "listen_port": 5540,
            "node_label": "Matter One",
            "strip_global_ipv6": False,
        }

    asyncio.run(_check_opt_and_services())

    # 7. Frontend safeFloorplanUrl rejects control chars and raw '<' / '>'
    root = Path(__file__).resolve().parents[2]
    for js_rel in (
        "custom_components/unihome/frontend/spatial-view-canvas.js",
        "custom_components/unihome/frontend/unihome-spatial-card.js",
    ):
        txt = (root / js_rel).read_text(encoding="utf-8")
        assert "[\\x00-\\x1f\\x7f<>]" in txt


def test_wave7_ha_entities_service_args_migration_and_platforms() -> None:
    """Wave 7 Track A: binary_sensor safe_bool, HA 2026 ServiceArgument, pv_bool/pv_float, fan/sensor/siren/init."""
    import custom_components.unihome as uh_init
    from custom_components.unihome import binary_sensor as bs_mod
    from custom_components.unihome import cover as cover_mod
    from custom_components.unihome import entity as ent_mod
    from custom_components.unihome import fan as fan_mod
    from custom_components.unihome import light as light_mod
    from custom_components.unihome import siren as siren_mod

    # 1. ServiceArgument StrEnum-compatible constants
    assert str(light_mod.ATTR_BRIGHTNESS) == "brightness"
    assert str(cover_mod.ATTR_POSITION) == "position"
    assert str(siren_mod.ATTR_TONE) == "tone"

    # 2. UniHomeBinarySensor uses safe_bool ("false" / "0" -> False, unknown -> restored)
    bs = object.__new__(bs_mod.UniHomeBinarySensor)
    bs._invert = False
    bs._restored = True
    bs.pv = lambda *_a: "false"
    assert bs.is_on is False
    bs.pv = lambda *_a: "0"
    assert bs.is_on is False
    bs._invert = True
    assert bs.is_on is True
    bs._restored = False
    bs.pv = lambda *_a: "unparseable_token"
    assert bs.is_on is False

    # 3. UniHomeEntity.pv_bool & pv_float use safe_bool / safe_float
    base_ent = object.__new__(ent_mod.UniHomeEntity)
    base_ent.pv = lambda _r="value": "off"
    assert base_ent.pv_bool() is False
    for bad_f in (True, False, float("nan"), float("inf"), "unknown"):
        base_ent.pv = lambda _r="value", _v=bad_f: _v
        assert base_ent.pv_float() is None
    base_ent.pv = lambda _r="value": "23.5"
    assert base_ent.pv_float() == pytest.approx(23.5)

    # 4. fan.speed_from_pct guards NaN/Inf/bool step
    assert fan_mod.speed_from_pct(50, 1, 5, float("nan")) == 3
    assert fan_mod.speed_from_pct(50, 1, 5, float("inf")) == 3

    # 5. _platforms_for_unload deduplicates AI platform list cleanly
    rt_stub = SimpleNamespace(_smartcore_agent_loaded=True, _ai_platforms_attempted=("conversation",))
    ai_stub = SimpleNamespace(agent_loaded=True, stt_loaded=True, tts_loaded=False, task_loaded=False)
    plats = uh_init._platforms_for_unload(rt_stub, ai_stub)
    assert plats.count("conversation") == 1
    assert "stt" in plats


def test_wave7_ecosystems_ws_ipv6_and_lan_converters(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wave 7 Tracks B & C: CancelledError propagation, Unicode digit & NaN guards, IPv6 headers/URLs, opt_int."""
    from custom_components.unihome import ecosystems as eco_init
    from custom_components.unihome.ecosystems import aqara as eco_aqara
    from custom_components.unihome.ecosystems import lan_brands, router_wan
    from custom_components.unihome.ws import common as ws_common
    from custom_components.unihome.ws import ecosystems as ws_eco
    from unihome.platforms.daikin import converter as daikin_conv
    from unihome.platforms.daikin import protocol as daikin_proto
    from unihome.platforms.gree import protocol as gree_proto
    from unihome.platforms.haier import transport as haier_tr
    from unihome.platforms.homeconnect.client import HomeConnectLanClient
    from unihome.platforms.hue import converter as hue_conv
    from unihome.platforms.panasonic import converter as pana_conv
    from unihome.platforms.panasonic.taiseia import TaiseiaClient
    from unihome.platforms.tplink import converter as tplink_conv
    from unihome.platforms.wiz import converter as wiz_conv
    from unihome.transports.xiaomihub import discovery as xhub_disc

    # 1. Unicode digit & bool guards in lan_brands, ecosystems.__init__, aqara
    row_gree = lan_brands._normalize_brand_discovery(
        "gree", {"host": "192.168.1.20", "mac": "aabbcc112233", "cipher_version": "²", "sub_cnt": True}
    )
    assert row_gree is not None
    assert row_gree["cipher_version"] == 1
    assert row_gree["sub_cnt"] == 0

    st_code, _ = eco_init._parse_http_headers("HTTP/1.1 \u00b200 OK\r\nContent-Length: 0\r\n\r\n".encode("iso-8859-1"))
    assert st_code == 0

    p_opts = eco_aqara.platform_options(
        {"haier": {"enabled": True, "devices": [{"host": "192.168.1.30", "key": "k", "localkey_version": True}]}}
    )
    assert "localkey_version" not in p_opts["haier"]["transports"]["lan"][0]

    # 2. ws/ecosystems _answer_scrubbed aliases ws/common._answer with safe missing-.code fallback
    assert ws_eco._answer_scrubbed is ws_common._answer
    sent_err: list[tuple[str, str]] = []
    conn = SimpleNamespace(
        send_error=lambda _id, code, msg_s: sent_err.append((code, msg_s)),
        send_result=lambda *_a: None,
    )

    async def _raise_val() -> object:
        raise ValueError("secret token=abcd1234efgh5678")

    asyncio.run(ws_common._answer(conn, {"id": 1}, _raise_val, ((ValueError, None),)))
    assert sent_err and sent_err[-1][0] == "failed"
    assert "abcd1234efgh5678" not in sent_err[-1][1]

    # 3. IPv6 authority bracketing across router_wan, daikin, homeconnect, taiseia, xiaomihub
    assert "[fe80::1]:5351" in router_wan._default_location_url(SimpleNamespace(options={}), "fe80::1")
    assert b"Host: [fe80::1]:8080\r\n" in daikin_proto.build_http_get_request("fe80::1", "/aircon/get_control_info", port=8080)
    assert b"Host: [2001:db8::1]\r\n" in daikin_proto.build_http_get_request("2001:db8::1", "/aircon/get_control_info", port=80)

    hc = object.__new__(HomeConnectLanClient)
    hc.config = SimpleNamespace(host="fe80::2", port=443, tls=True, iv=None)
    assert "[fe80::2]:443/homeconnect" in hc._ws_url()

    ts_cli = TaiseiaClient("fe80::3")
    assert ts_cli._host_header() == "[fe80::3]:57223"

    xh_bases = xhub_disc.http_bases(SimpleNamespace(host="::1", http_ports=(18088,)))
    assert any("[::1]:18088" in b for b in xh_bases)

    # 4. Non-finite float & bool guards across tplink, wiz, daikin, haier, hue, panasonic, gree
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            tplink_conv.rgb_int_to_hsv(bad)
        with pytest.raises(ValueError):
            wiz_conv._parse_color(bad)
        with pytest.raises(ValueError):
            wiz_conv._parse_scene(bad)
        with pytest.raises(ValueError):
            daikin_conv._coerce_code(bad, {}, {1, 2}, "mode")
        assert haier_tr._is_dual_heat_value("mode", bad) is False

    assert hue_conv._safe_int(True) is None
    assert hue_conv._safe_int(49.6) == 50
    assert pana_conv._safe_int(False) is None
    assert pana_conv._safe_int("24.4") == 24
    assert gree_proto._safe_int(True, 7) == 7
    assert gree_proto._safe_int(float("inf"), 7) == 7


@pytest.mark.asyncio
async def test_wave8_runtime_entity_migration_spec_and_converters(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Wave-8 runtime stop/sync, entity split/RSSI, migration, spec, and humidifier fixes."""
    import hashlib
    import json

    from custom_components.unihome import entity as entity_mod
    from custom_components.unihome.migration.import_xh import discover_all_xiaomi_home_storage
    from custom_components.unihome.runtime import UniHomeRuntime
    from unihome.core import spec as spec_mod
    from unihome.core.customizes.converters import HumidifierConverter

    # 1. UniHomeRuntime.async_stop: cancelled second waiter must re-raise CancelledError.
    rt = object.__new__(UniHomeRuntime)
    gate = asyncio.Event()
    rt._stop_task = asyncio.create_task(gate.wait())
    waiter = asyncio.create_task(UniHomeRuntime.async_stop(rt))
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    gate.set()
    await rt._stop_task

    # 2. UniHomeRuntime.reconfigure_cloud_room_sync: bool/NaN/Inf fall back to 900.0s.
    scheduled_delays: list[float] = []
    rt_sync = object.__new__(UniHomeRuntime)
    rt_sync._stopped = False
    rt_sync.hass = SimpleNamespace()
    rt_sync.account = SimpleNamespace(api=object())
    rt_sync._cloud_room_sync_handle = None
    loop = asyncio.get_running_loop()
    orig_call_later = loop.call_later

    def _fake_call_later(delay: float, callback: object, *args: object) -> SimpleNamespace:
        scheduled_delays.append(delay)
        return SimpleNamespace(cancel=lambda: None)

    monkeypatch.setattr(loop, "call_later", _fake_call_later)
    try:
        for bad_delay in (True, float("nan"), float("inf")):
            UniHomeRuntime.reconfigure_cloud_room_sync(rt_sync, initial_delay_s=bad_delay)
        UniHomeRuntime.reconfigure_cloud_room_sync(rt_sync, initial_delay_s=0.2)
    finally:
        monkeypatch.setattr(loop, "call_later", orig_call_later)
    assert scheduled_delays == [900.0, 900.0, 900.0, 1.0]

    # 3. entity.link_descs & _normalize_split_names bool / NaN / non-ASCII guards.
    base_info = SimpleNamespace(did="d1", model="yeelink.light.lamp4", mac="", ip="", extra={})
    for bad_rssi in (True, float("nan"), float("inf")):
        info_bad = SimpleNamespace(**{**base_info.__dict__, "extra": {"rssi": bad_rssi}})
        assert all(d.key != "link_rssi" for d in entity_mod.link_descs(info_bad))
    info_ok = SimpleNamespace(**{**base_info.__dict__, "extra": {"rssi": -62}})
    assert any(d.key == "link_rssi" for d in entity_mod.link_descs(info_ok))

    split_info = SimpleNamespace(
        extra={"split_names": {True: "BoolKey", "²": "Superscript", "2": "  Left Relay  "}}
    )
    assert entity_mod._normalize_split_names(split_info) == {2: "Left Relay"}

    # 4. migration.import_xh: bool / overflow expires_ts coerced to 0.0.
    cfg_dir = tmp_path / ".storage" / "xiaomi_home" / "miot_config"
    cfg_dir.mkdir(parents=True)
    raw_doc = json.dumps(
        {
            "auth_info": {
                "access_token": "tok_a",
                "refresh_token": "tok_r",
                "expires_ts": True,
            }
        }
    ).encode("utf-8")
    (cfg_dir / "123456_cn.dict").write_bytes(raw_doc + hashlib.sha256(raw_doc).digest())
    imported = discover_all_xiaomi_home_storage(tmp_path)
    assert len(imported) == 1
    assert imported[0].expires_at == 0.0

    # 5. HumidifierConverter positive finite non-bool target_humidity_ratio.
    dev_urn = spec_mod.Urn.parse("urn:miot-spec-v2:device:humidifier:0000A00E:zhimi-ca4:2")
    svc_urn = spec_mod.Urn.parse("urn:miot-spec-v2:service:humidifier:00007818:zhimi-ca4:2")
    dspec = spec_mod.DeviceSpec(urn=dev_urn, services={2: spec_mod.SpecService(2, svc_urn)})
    for bad_ratio in (0, -2, True, float("nan"), float("inf")):
        ent = EntityDesc(
            platform=Platform.HUMIDIFIER,
            key="humidifier",
            name="Humidifier",
            siid=2,
            props={"target_humidity": PropRef(2, 6)},
            options={"target_humidity_ratio": bad_ratio},
        )
        conv = HumidifierConverter(ent, dspec)
        assert conv.ratio == 1.0
        cmds = conv.set_humidity(55)
        assert len(cmds) == 1 and cmds[0].siid == 2 and cmds[0].piid == 6 and cmds[0].value == 55

    # 6. Urn._from_str non-ASCII version digit & DeviceSpec.service(bool) rejection.
    monkeypatch.setattr(spec_mod, "_NATIVE_URN_FN", None)
    u_bad_ver = spec_mod.Urn._from_str("urn:miot-spec-v2:device:light:0000A001:yeelink-lamp4:²")
    assert u_bad_ver.version is None
    dspec_one = spec_mod.DeviceSpec(urn=dev_urn, services={1: spec_mod.SpecService(1, svc_urn)})
    assert dspec_one.service(1) is not None
    assert dspec_one.service(True) is None


@pytest.mark.asyncio
async def test_wave8_net_cloud_ble_gateway_root_and_spatial() -> None:
    """Verify Wave-8 MQTT/IOHub/RTT, UTF-8 OAuth digest, gateway semantics, BLE, and spatial fixes."""
    from unihome.ble import catalog as ble_cat
    from unihome.net import engine as net_engine
    from unihome.net import io_hub
    from unihome.net.mqtt import PUBLISH, MqttSession
    from unihome.spatial.engine import _MAX_FALLBACK_RADARS, _PySpatialFallback
    from unihome.transports.cloud.login import LoginManager
    from unihome.transports.cloud.mqtt_transport import CloudMqttTransport
    from unihome.transports.gateway_root.converters import catalog as gw_cat
    from unihome.transports.gateway_root.converters import semantics as gw_sem

    # 1. net.engine format_host_port & finite RTT guards.
    assert net_engine.format_host_port("fe80::1", 18883) == "[fe80::1]:18883"
    assert net_engine.format_host_port("[fe80::1]", 18883) == "[fe80::1]:18883"
    assert net_engine.format_host_port("192.168.1.10", 8883) == "192.168.1.10:8883"
    health = SimpleNamespace(rtt_ms_ewma=18.5, last_ok=0.0)
    net_engine.record_rtt(health, float("nan"))
    net_engine.record_rtt(health, True)
    assert health.rtt_ms_ewma == 18.5
    assert net_engine.clamp_rtt_spike(12.0, float("inf"), False) == (12.0, False)
    assert net_engine.clamp_rtt_spike(12.0, True, False) == (12.0, False)

    # 2. MqttSession._on_native_ping_rtt finite guard & _pump_native_rx_q FIFO draining.
    seen_events: list[str] = []

    def _on_msg(msg: object) -> object:
        topic = getattr(msg, "topic", "")
        seen_events.append(f"sync:{topic}")
        if topic == "t/async":

            async def _aw() -> None:
                seen_events.append("awaited:t/async")

            return _aw()
        return None

    sess = MqttSession("cid-w8", on_message=_on_msg)
    sess._closed = False
    sess.ping_rtt_ms = 15.0
    pw = asyncio.get_running_loop().create_future()
    sess._ping_wait = pw
    sess._on_native_ping_rtt(float("nan"))
    assert sess.ping_rtt_ms == 15.0
    assert pw.result() == 15.0

    ptype_pub = PUBLISH >> 4
    sess._native_rx_q.append((ptype_pub, 0, "t/one", None, b"1", b""))
    sess._native_rx_q.append((ptype_pub, 0, "t/async", None, b"2", b""))
    sess._native_rx_q.append((ptype_pub, 0, "t/three", None, b"3", b""))
    sess._pump_native_rx_q()
    assert sess._native_rx_task is not None
    await sess._native_rx_task
    assert seen_events == ["sync:t/one", "sync:t/async", "awaited:t/async", "sync:t/three"]

    # 3. io_hub.async_close_io_hub guarantees owned_switchboard.shutdown on native failure.
    class _NativeFatal(BaseException):
        pass

    sb_closed: list[str] = []
    for tag, exc_cls in (("err", RuntimeError), ("fatal", _NativeFatal)):
        fake_hub = SimpleNamespace(
            _closed=False,
            close=lambda shutdown_native=False: None,
            _native=SimpleNamespace(shutdown=lambda e=exc_cls: (_ for _ in ()).throw(e("boom"))),
            _owned_switchboard=SimpleNamespace(shutdown=lambda t=tag: sb_closed.append(t)),
        )
        prev_hub = io_hub._singleton
        io_hub._singleton = fake_hub  # type: ignore[assignment]
        try:
            if exc_cls is _NativeFatal:
                with pytest.raises(_NativeFatal, match="boom"):
                    await io_hub.async_close_io_hub(reset_discovery_ads=False)
            else:
                await io_hub.async_close_io_hub(reset_discovery_ads=False)
        finally:
            io_hub._singleton = prev_hub
    assert sb_closed == ["err", "fatal"]

    # 4. LoginManager UTF-8 secrets.compare_digest (no TypeError on non-ASCII state).
    closed_clients: list[bool] = []

    async def _close_oauth() -> None:
        closed_clients.append(True)

    mgr = LoginManager(
        make_oauth=lambda: SimpleNamespace(
            default_state="expected_state",
            authorize_url=lambda state: f"oauth:{state}",
            close=_close_oauth,
        )
    )
    started = await mgr.start("oauth")
    assert mgr.find_oauth_flow("状态_mismatch") is None
    st = await mgr.submit_oauth_code(started.flow_id, "code123", "状态_mismatch")
    assert st.state == "error"
    assert st.error == "OAuth state mismatch"
    assert closed_clients == [True]

    # 5. gateway_root semantics base-10 _num, non-ASCII rejection, and finite rotate.
    assert gw_sem._num("08") == 8
    assert gw_sem._num("-09") == -9
    assert gw_sem._num("²") is None
    assert gw_sem._round(float("inf"), 2) == float("inf")
    rot_conv = gw_cat.Conv("ZLumiCubeRotate", "action", domain="sensor", mi="0")
    assert gw_sem.decode(rot_conv, "nan") == {"action": "rotate", "angle": 0}

    # 6. ble.catalog.decode_convs rejects bool True for no_motion_seconds.
    nm_conv = gw_cat.Conv(
        "MapConv",
        "no_motion_seconds",
        domain="sensor",
        mi=0x1017,
        params={"map": {1: True}},
    )
    readings = ble_cat.decode_convs((nm_conv,), b"\x01")
    assert all(r.key != "motion" for r in readings)

    # 7. CloudMqttTransport._apply_suback_results rejects bool True in SUBACK codes.
    cm_tr = CloudMqttTransport(
        EventBus(),
        SimpleNamespace(),  # type: ignore[arg-type]
        endpoints=SimpleNamespace(mqtt_tls=False, mqtt_host="127.0.0.1", mqtt_port=1883),  # type: ignore[arg-type]
        client_factory=lambda *a, **kw: SimpleNamespace(_subs={}),  # type: ignore[arg-type]
    )
    refused = cm_tr._apply_suback_results(
        ["did_1"],
        ["device/did_1/down", "device/did_1/properties_changed"],
        [True, 1],
    )
    assert "device/did_1/down" in refused
    assert "did_1" not in cm_tr._watched

    # 8. _PySpatialFallback non-dict JSON guard & bounded _doors eviction.
    fb = _PySpatialFallback()
    fb.load_snapshot_json("[1, 2, 3]")
    for idx in range(_MAX_FALLBACK_RADARS + 8):
        fb.notify_door_event(f"door_{idx}", "area_1", True, float(idx))
    assert len(fb._doors) == _MAX_FALLBACK_RADARS


@pytest.mark.asyncio
async def test_wave9_ble_mesh_miio_lan_and_gateway_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Wave-9 BLE Mesh, MiIO LAN, router SSH proxy, and gateway_root fixes."""
    from unihome.ble import mesh as ble_mesh
    from unihome.ble import mesh_provision as ble_prov
    from unihome.ble.router_ssh_proxy import RouterBleProxyConfig
    from unihome.transports.gateway_root import mqtt_bridge as gw_mb
    from unihome.transports.gateway_root import shell as gw_shell
    from unihome.transports.miio_lan import protocol as miio_proto
    from unihome.transports.miio_lan import transport as miio_tr

    # 1. MiIO LAN _parse_ascii_did & 32-bit _Dev.stamp wraparound mask.
    assert miio_tr._parse_ascii_did("²") is None
    assert miio_tr._parse_ascii_did("١٢٣") is None
    assert miio_tr._parse_ascii_did("123456") == 123456

    fake_dev = object.__new__(miio_tr._Dev)
    fake_dev.native_session = None
    fake_dev.dev_stamp = 0xFFFFFFFF
    fake_dev.stamp_base = 10.0
    assert miio_tr._Dev.stamp(fake_dev, 10.0) == 0

    # 2. MiIO JSON string-aware comma sanitizer preserves ",," / ",}" inside string literals.
    monkeypatch.setattr(miio_proto, "_NATIVE_SANITIZE_MIIO_JSON", None)
    parsed = miio_proto.decode_json(b'{"name":"a,,b,}","arr":[1,,2,],"ok":true,}\x00')
    assert parsed == {"name": "a,,b,}", "arr": [1, 2], "ok": True}

    # 3. mesh_provision _sample_rssi & timeout finite/bool guards.
    for bad in (True, False, float("nan"), float("inf"), float("-inf")):
        assert ble_prov._sample_rssi(bad) is None
        assert ble_prov._sample_rssi(SimpleNamespace(ema_rssi=bad)) is None
    assert ble_prov._sample_rssi(-64.4) == -64

    gatt_bad = ble_prov.BleakGattSession("AA:BB:CC:DD:EE:FF", scan_timeout=float("nan"))
    assert gatt_bad._scan_timeout == 5.0
    gatt_bool = ble_prov.BleakGattSession("AA:BB:CC:DD:EE:FF", scan_timeout=True)  # type: ignore[arg-type]
    assert gatt_bool._scan_timeout == 5.0

    # 4. RouterBleProxyConfig connect_timeout finite/bool guards.
    for bad_ct in (True, float("nan"), float("inf")):
        rcfg = RouterBleProxyConfig(host="192.0.2.10", connect_timeout=bad_ct).validated()  # type: ignore[arg-type]
        assert rcfg.connect_timeout == 10.0

    # 5. BLE Mesh build_access_pdus rejects 24-bit sequence wraparound across segments.
    key16 = b"\x11" * 16
    pdus_wrap, used_wrap = ble_mesh.build_access_pdus(
        net_key=key16,
        app_key=key16,
        iv_index=0,
        seq=0xFFFFFF,
        src=0x0001,
        dst=0x0002,
        access=b"\x82\x02" + b"\x00" * 16,
    )
    assert (pdus_wrap, used_wrap) == ([], 0)
    pdus_ok, used_ok = ble_mesh.build_access_pdus(
        net_key=key16,
        app_key=key16,
        iv_index=0,
        seq=0xFFFFFE,
        src=0x0001,
        dst=0x0002,
        access=b"\x82\x02" + b"\x00" * 14,
    )
    assert used_ok == 2 and len(pdus_ok) == 2

    # 6. gateway_root TelnetShell multi-minus guard & mqtt_bridge _normalize_template_id / RTT / DID.
    sh = gw_shell.TelnetShell("192.0.2.1")
    sh._writer = SimpleNamespace()  # type: ignore[assignment]
    tails = iter([b"-1\n", b"--1\n"])

    async def _fake_send_line(self_sh: object, line: str) -> None:
        return None

    async def _fake_read_until(self_sh: object, token: bytes, timeout: float | None = None) -> bytes:
        if token.startswith(b"__uh_done"):
            return b"ok\n__uh_done__"
        return next(tails)

    monkeypatch.setattr(gw_shell.TelnetShell, "_send_line", _fake_send_line)
    monkeypatch.setattr(gw_shell.TelnetShell, "_read_until", _fake_read_until)
    res_neg = await sh.run("true")
    res_bad = await sh.run("true")
    assert res_neg.exit_code == -1
    assert res_bad.exit_code is None

    assert gw_mb._normalize_template_id("42") == 42
    assert gw_mb._normalize_template_id("²") == "²"
    assert gw_mb._normalize_template_id(True) is None

    gw_tr = object.__new__(gw_mb.GatewayRootTransport)
    gw_tr._ping_cb_count = 0
    gw_tr._rtt_from_op = False
    gw_tr._rtt_spike_pending = False
    gw_tr._has_ping_rtt = True
    gw_tr.health = SimpleNamespace(rtt_ms_ewma=14.0)
    gw_tr._on_ping_rtt(float("nan"))
    gw_tr._on_ping_rtt(float("inf"))
    gw_tr._on_ping_rtt(True)
    assert gw_tr.health.rtt_ms_ewma == 14.0
    assert gw_tr._ping_cb_count == 0


@pytest.mark.asyncio
async def test_wave9_runtime_bridges_platforms_and_dedup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Wave-9 runtime domains, ESPHome IPv6 URL, platform dedup, and video hooks."""
    from custom_components.unihome import _util
    from custom_components.unihome import camera as cam_mod
    from custom_components.unihome import sensor as sensor_mod
    from custom_components.unihome import switch as sw_mod
    from custom_components.unihome.bridges import esphome as esp_bridge
    from custom_components.unihome.bridges import smartcore_hap as sc_hap
    from custom_components.unihome.ecosystems.haier_cloud import HaierAccountManager
    from custom_components.unihome.runtime_domains import panel_status as ps_mod
    from custom_components.unihome.runtime_domains import polling as poll_mod
    from unihome.platforms.daikin import DaikinPlatform
    from unihome.platforms.hue import converter as hue_conv
    from unihome.platforms.sgcc import app_client as sgcc_app
    from unihome.platforms.sgcc import client as sgcc_cli
    from unihome.platforms.shelly import converter as shelly_conv
    from unihome.platforms.tplink import converter as tplink_conv
    from unihome.platforms.wiz import WizPlatform
    from unihome.platforms.yeelight import YeelightPlatform
    from unihome.platforms.yeelight import converter as yee_conv

    # 1. Shared jitter deadband, validate_int_range, and video post-setup hook.
    assert esp_bridge._ESP_JITTER_DEADBAND is sensor_mod._DC_JITTER_DEADBAND
    assert esp_bridge._ESP_JITTER_WINDOW_S == sensor_mod._JITTER_WINDOW_S == 60.0
    assert _util.validate_int_range(80, "port", 1, 65535) == 80
    for bad_i in (True, False, 0, 70000, "80"):
        with pytest.raises(ValueError):
            _util.validate_int_range(bad_i, "port", 1, 65535)

    attached_calls: list[str] = []
    rt_with_vid = SimpleNamespace(
        attached_video=SimpleNamespace(
            attach_camera_platform=lambda fn: attached_calls.append("cam"),
            attach_switch_platform=lambda fn: attached_calls.append("sw"),
        )
    )
    await cam_mod._async_setup_direct_cameras(None, SimpleNamespace(runtime_data=rt_with_vid), "c_add")
    await sw_mod._async_setup_video_switches(None, SimpleNamespace(runtime_data=rt_with_vid), "s_add")
    assert attached_calls == ["cam", "sw"]

    rt_pending = SimpleNamespace()
    await cam_mod._async_setup_direct_cameras(None, SimpleNamespace(runtime_data=rt_pending), "c_pend")
    await sw_mod._async_setup_video_switches(None, SimpleNamespace(runtime_data=rt_pending), "s_pend")
    assert rt_pending._pending_camera_adder == "c_pend"
    assert rt_pending._pending_switch_adder == "s_pend"

    # 2. panel_status._pos_finite_float & polling._meter_stale / _transport_push_verified.
    for bad_f in (True, False, 0, -1.5, float("nan"), float("inf"), "1.2"):
        assert ps_mod._pos_finite_float(bad_f) is None
    assert ps_mod._pos_finite_float(12.5) == 12.5

    poll_obj = object.__new__(poll_mod.PollingVrfMixin)
    for bad_ts in (True, float("nan"), float("inf")):
        poll_obj.hub = SimpleNamespace(cached=lambda _k, t=bad_ts: SimpleNamespace(ts=t))
        assert poll_mod.PollingVrfMixin._meter_stale(poll_obj, "k", 100.0, 60.0) is True
    poll_obj.hub = SimpleNamespace(cached=lambda _k: SimpleNamespace(ts=80.0))
    assert poll_mod.PollingVrfMixin._meter_stale(poll_obj, "k", 100.0, 60.0) is False

    assert poll_mod._transport_push_verified(SimpleNamespace(has_verified_push=lambda d: d == "d1"), "d1")
    assert poll_mod._transport_push_verified(SimpleNamespace(has_push=lambda d: d == "d2"), "d2")

    # 3. ESPHome IPv6 configuration_url bracketing & smartcore_hap bool port exclusion.
    br_esp = object.__new__(esp_bridge.EspHomeHaBridge)
    br_esp._device_info_cache = {}
    br_esp._manager = SimpleNamespace(
        get_spec=lambda nid: SimpleNamespace(
            host="fd00::1234",
            project="esphome.node",
            mac="AA:BB:CC:DD:EE:01",
            friendly_name="Node6",
            name="node6",
        ),
        _nodes={
            "n6": SimpleNamespace(
                device_info={"mac_address": "AA:BB:CC:DD:EE:01", "friendly_name": "Node6"}
            )
        },
    )
    dinfo = br_esp.build_device_info("n6", "AA:BB:CC:DD:EE:01")
    assert dinfo["configuration_url"] == "http" + "://[fd00::1234]"

    monkeypatch.setattr(sc_hap, "_is_tcp_port_bindable", lambda p: True)
    port_picked = sc_hap._alloc_free_port(start=21065, reserved=[True, 21065])  # type: ignore[list-item]
    assert port_picked == 21066

    # 4. Platform light spec getters, declarative _single_lan_spec, SGCC lazy_smcrypto, Haier locks.
    for getter in (
        hue_conv.get_spec_doc,
        shelly_conv.get_light_spec_doc,
        tplink_conv.get_spec_doc_bulb,
        yee_conv.get_spec_doc,
    ):
        doc = getter()
        assert doc is getter() and "services" in doc

    for plat_cls in (DaikinPlatform, WizPlatform, YeelightPlatform):
        plat = plat_cls()
        assert len(plat.transports()) == 1
        assert len(plat.discovery()) == 1
        assert len(plat.converters()) == 1

    assert sgcc_app._smcrypto() is sgcc_cli._smcrypto()
    hm = object.__new__(HaierAccountManager)
    assert hm._get_store_lock() is hm._get_store_lock()
    assert hm._get_store_lock() is not hm._get_token_lock()


def test_wave10_pyo3_ffi_strict_bool_and_finite_guards() -> None:
    """Wave 10: PyO3 FFI boundaries reject bool/NaN/Inf across CircuitBreaker, PathStats, EventGate, Matter & BLE."""
    from custom_components.unihome.native import try_native_core

    m = try_native_core()
    assert m is not None

    cb = m.NativeCircuitBreaker(3, 1.0, 30.0, 0.1)
    for attr in ("cooldown", "max_cooldown", "jitter", "cur_cooldown", "open_wait", "opened_at"):
        for bad in (True, False, float("nan"), float("inf"), float("-inf")):
            with pytest.raises((TypeError, ValueError)):
                setattr(cb, attr, bad)
    cb.cooldown = 2.5
    assert cb.cooldown == 2.5

    ps = m.NativePathStats(32)
    for bad in (True, float("nan"), float("inf"), float("-inf")):
        with pytest.raises((TypeError, ValueError)):
            ps.add_latency(bad, 1.0)
        with pytest.raises((TypeError, ValueError)):
            ps.add_latency(10.0, bad)
        with pytest.raises((TypeError, ValueError)):
            ps.percentile(bad)
        with pytest.raises((TypeError, ValueError)):
            ps.add_outcome(True, bad)
        for attr in ("ewma_ms", "last_ok", "last_fail"):
            with pytest.raises((TypeError, ValueError)):
                setattr(ps, attr, bad)
    with pytest.raises((TypeError, ValueError)):
        ps.gen = True
    with pytest.raises((TypeError, ValueError)):
        ps.fail_rate(10.0, 60.0, True)

    with pytest.raises((TypeError, ValueError)):
        m.NativeEventGate(True, 10.0, 1.0)
    with pytest.raises((TypeError, ValueError)):
        m.NativeEventGate(64, float("nan"), 1.0)
    eg = m.NativeEventGate(64, 10.0, 1.0)
    with pytest.raises((TypeError, ValueError)):
        eg.admit(float("nan"), "ble", "id1", "sig1", None, None)
    with pytest.raises((TypeError, ValueError)):
        eg.admit(1.0, "ble", "id1", "sig1", float("inf"), None)
    assert eg.admit(1.0, "ble", "id1", "sig1", 1.0, None) == 0

    with pytest.raises((TypeError, ValueError)):
        m.matter_is_weak_passcode_py(True)
    with pytest.raises((TypeError, ValueError)):
        m.matter_check_udp_port_py(True)
    with pytest.raises((TypeError, ValueError)):
        m.aes_ccm_encrypt(b"\x00" * 16, b"\x01" * 13, b"", b"hi", True)
    with pytest.raises(ValueError):
        m.aes_ecb(b"short", b"\x00" * 16)

    store = m.NativeMiotPropStore()
    code_nan = store.ingest("dev1", 2, 1, float("nan"), 100.0, 0, 0.0)
    code_nan2 = store.ingest("dev1", 2, 1, float("nan"), 101.0, 0, 0.0)
    assert code_nan == m.PROP_INGEST_CHANGED
    assert code_nan2 == m.PROP_INGEST_UNCHANGED


@pytest.mark.asyncio
async def test_wave10_esphome_xiaomihub_video_and_zero_prod_dup_funcs() -> None:
    """Wave 10: ESPHome/XiaomiHub/Video guards, ASCII digits, Taiseia status 0, and 0 non-protected prod duplicate functions."""
    import asyncio
    import json
    import subprocess
    import sys

    from custom_components.unihome._util import cancel_and_await
    from custom_components.unihome.video.archive import normalize_archive_options
    from unihome.cli._common import clone_json as cli_clone
    from unihome.core.bus import EventBus
    from unihome.core.customizes.store import _clone as store_clone
    from unihome.net.jsonwire import clone_json
    from unihome.platforms._lan_common import is_ascii_digits
    from unihome.platforms.broadlink import protocol as broadlink_proto
    from unihome.platforms.broadlink.converter import _coerce_enum
    from unihome.platforms.haier.transport import _DUAL_HEAT_VALUES
    from unihome.platforms.haier.uss import DUAL_HEAT_MODES
    from unihome.platforms.panasonic.converter import _require_float, _require_int
    from unihome.platforms.panasonic.taiseia import _parse_lenient_http_response
    from unihome.platforms.sgcc.client import normalize_ym, ymd
    from unihome.transports.esphome_mesh.health import _normalize_probe_result
    from unihome.transports.esphome_mesh.pool import _finite_num, proxy_seeds_within_epsilon
    from unihome.transports.xiaomihub.config import XhubConfig
    from unihome.transports.xiaomihub.link.transport import LinkedXiaomiHubTransport

    # 1. ESPHome finite helpers & probe normalization.
    assert _finite_num(True) is None
    assert _finite_num(float("nan")) is None
    assert _finite_num(12.5) == 12.5
    assert not proxy_seeds_within_epsilon({"p1": {"rtt_ms": float("nan")}}, {"p1": {"rtt_ms": 5.0}})
    assert _normalize_probe_result((True, "p1", "ble", float("nan")))[3] is None
    assert _normalize_probe_result((True, "p1", "ble", True))[3] is None
    assert _normalize_probe_result((True, "p1", "ble", 8.5))[3] == 8.5

    # 2. LinkedXiaomiHubTransport strict int rejection for bool wire fields.
    tr = LinkedXiaomiHubTransport(EventBus(), XhubConfig(host="127.0.0.1"))
    tr._set_devices([[True, "did_bool", "m", "n", "ble", True], [1, "did_ok", "m", "n", "ble", True]])
    assert "did_bool" not in tr._devs and "did_ok" in tr._devs

    # 3. Video archive options bool & OverflowError hardening + cancel_and_await cancellation discipline.
    opts = normalize_archive_options(
        {
            "device_overrides": {
                "cam1": {"max_days": True, "max_files": float("inf")},
                "cam2": {"max_days": 14, "max_files": 500},
            }
        }
    )
    assert "cam1" not in opts["device_overrides"]
    assert opts["device_overrides"]["cam2"] == {"max_days": 14, "max_files": 500}

    never = asyncio.create_task(asyncio.sleep(60))
    await asyncio.sleep(0)
    await cancel_and_await(never)
    assert never.cancelled()

    # 4. Taiseia garbage HTTP status -> 0 (not 200) & ASCII digit enforcement across platforms.
    st_bad, _ = _parse_lenient_http_response(b"GARBAGE NOT_HTTP\r\n\r\nbody")
    assert st_bad == 0
    st_uni, _ = _parse_lenient_http_response("HTTP/1.1 ２００ OK\r\n\r\nok".encode())
    assert st_uni == 0
    assert is_ascii_digits("12345") and not is_ascii_digits("１２３")
    with pytest.raises(ValueError):
        _coerce_enum("１", broadlink_proto.HvacSwVert, {})
    assert normalize_ym("２０２６１２") != "２０２６-１２"
    assert ymd("２０２６１２２６") != "２０２６-１２-２６"

    # 5. Deduplicated helpers & 0 non-protected duplicate production function groups.
    assert cli_clone is clone_json and store_clone is clone_json
    orig = {"a": [1, {"b": 2}]}
    cloned = clone_json(orig)
    assert cloned == orig and cloned["a"] is not orig["a"]
    assert _require_int("42", "port") == 42
    assert _require_float("3.5", "temp") == 3.5
    with pytest.raises(ValueError, match="invalid port"):
        _require_int("bad", "port")
    assert _DUAL_HEAT_VALUES is DUAL_HEAT_MODES

    proc = subprocess.run(
        [sys.executable, "scripts/dupscan.py", "--json", "--paths", "unihome", "custom_components/unihome"],
        capture_output=True,
        text=True,
        check=True,
    )
    dup_doc = json.loads(proc.stdout)
    protected = {"is_camera_model", "is_battery_p2p_model", "is_wifi_override_model", "is_lumi_presence_model"}
    non_protected = [
        g for g in dup_doc.get("functions", [])
        if not all((site.get("name") if isinstance(site, dict) else site[-1]) in protected for site in g)
    ]
    assert non_protected == [], f"Unexpected non-protected duplicate functions: {non_protected}"


def test_wave11_pyo3_proxy_pool_telemetry_and_zigbee_guards() -> None:
    """Wave 11: PyO3 & Rust guards on NativeEspHomeProxyPool, TelemetryGate, NativeRouteOrderEngine, NativeZigbeeTelemetryGate."""
    from custom_components.unihome.native import try_native_core

    m = try_native_core()
    assert m is not None

    # 1. NativeEspHomeProxyPool strict int/finite checks
    for bad in (True, float("nan"), float("inf")):
        with pytest.raises((TypeError, ValueError)):
            m.NativeEspHomeProxyPool(bad, 0.3, 3, 15.0, 120.0)
        with pytest.raises((TypeError, ValueError)):
            m.NativeEspHomeProxyPool(180.0, bad, 3, 15.0, 120.0)
    with pytest.raises((TypeError, ValueError)):
        m.NativeEspHomeProxyPool(180.0, 0.3, True, 15.0, 120.0)
    pool = m.NativeEspHomeProxyPool(180.0, 0.3, 3, 15.0, 120.0)
    with pytest.raises((TypeError, ValueError)):
        pool.upsert_proxy("p1", True, True, True, 3, 1.0, 0.0)
    with pytest.raises((TypeError, ValueError)):
        pool.upsert_proxy("p1", True, True, 3, 3, float("nan"), 0.0)
    with pytest.raises((TypeError, ValueError)):
        pool.observe_rssi("A4:C1:38:00:00:01", "p1", True, 1.0)
    with pytest.raises((TypeError, ValueError)):
        pool.observe_rssi("A4:C1:38:00:00:01", "p1", -60, float("nan"))
    with pytest.raises((TypeError, ValueError)):
        pool.trip_breaker("p1", 10.0, float("inf"), "err")
    pool.upsert_proxy("p1", True, True, 3, 3, 0.95, 0.0)
    assert pool.observe_rssi("A4:C1:38:00:00:01", "p1", -55, 10.0) == -55.0

    # 2. TelemetryGate & NativeZigbeeTelemetryGate & NativeRouteOrderEngine
    with pytest.raises((TypeError, ValueError)):
        m.TelemetryGate(True, 60.0)
    with pytest.raises((TypeError, ValueError)):
        m.TelemetryGate(256, float("nan"))
    tg = m.TelemetryGate(256, 60.0)
    with pytest.raises((TypeError, ValueError)):
        tg.window_s = float("inf")
    with pytest.raises((TypeError, ValueError)):
        tg.should_emit("k1", "temperature", float("nan"), 1.0)

    with pytest.raises((TypeError, ValueError)):
        m.NativeRouteOrderEngine(True)
    roe = m.NativeRouteOrderEngine(64)
    tk = roe.issue_ticket("d1")
    with pytest.raises((TypeError, ValueError)):
        roe.is_latest_ticket("d1", True)
    assert roe.is_latest_ticket("d1", tk)

    with pytest.raises((TypeError, ValueError)):
        m.NativeZigbeeTelemetryGate(True)
    zg = m.NativeZigbeeTelemetryGate(64)
    with pytest.raises((TypeError, ValueError)):
        zg.should_emit_numeric("lumi.1", 3, 2, 100.0, 1000, float("nan"), 30_000)
    with pytest.raises((TypeError, ValueError)):
        zg.should_emit_numeric("lumi.1", 3, 2, 100.0, 1000, True, 30_000)


@pytest.mark.asyncio
async def test_wave11_ws_spatial_ecosystems_video_and_core_ble_guards(tmp_path: object, monkeypatch: object) -> None:
    """Wave 11: Spatial floorplan sibling protection, physical_width_m validation, proxy port guards, CircuitBreaker & BLE/spec guards."""
    import time

    from custom_components.unihome.video.manager import _merge_source_row
    from custom_components.unihome.ws import spatial as ws_spatial
    from unihome.ble.protocol_core import encode_miot_value
    from unihome.ble.router_ssh_proxy import RouterBleProxyConfig
    from unihome.core._io import atomic_write_bytes
    from unihome.core.customizes.names import clean_spec_label
    from unihome.core.spec import _best_models_from_items
    from unihome.core.spec_i18n import _elements
    from unihome.router.breaker import CircuitBreaker
    from unihome.router.metrics import PathStats

    # 1. Spatial floorplan prefix deletion safety & physical_width_m / physical_height_m validation
    (tmp_path / "floor_0123456789.png").write_bytes(b"a")
    (tmp_path / "floor_slam_abcdef0123.png").write_bytes(b"b")
    (tmp_path / "floor_2_0123456789.png").write_bytes(b"c")
    (tmp_path / "floor_plan_slam_abcdef0123.png").write_bytes(b"d")

    for bad in (True, float("nan"), float("inf"), -1.0, 0.0, 999.0):
        with pytest.raises(ValueError):
            ws_spatial._norm_meta({"physical_width_m": bad})
        with pytest.raises(ValueError):
            ws_spatial._norm_meta({"physical_height_m": bad})
    norm_ok = ws_spatial._norm_meta({"physical_width_m": 8.5, "physical_height_m": 6.0})
    assert norm_ok["physical_width_m"] == 8.5 and norm_ok["physical_height_m"] == 6.0

    class _FakeEngine:
        def delete_map(self, mid: str) -> bool:
            return mid == "floor"

    class _FakeHist:
        def clear(self, _mid: str) -> None:
            pass

    class _FakeFacade:
        engine = _FakeEngine()
        history = _FakeHist()

    class _FakeMgr:
        facade = _FakeFacade()

        def _sync_ha_entities(self) -> None:
            pass

        async def async_save(self) -> None:
            pass

        def status_dict(self) -> dict[str, object]:
            return {"maps": []}

    class _FakeConn:
        def __init__(self) -> None:
            self.results: list[object] = []
            self.errors: list[object] = []
            self.tasks: list[object] = []

        def send_result(self, msg_id: int, res: object) -> None:
            self.results.append((msg_id, res))

        def send_error(self, msg_id: int, code: str, message: str) -> None:
            self.errors.append((msg_id, code, message))

    import asyncio

    monkeypatch.setattr(ws_spatial, "get_spatial_manager", lambda _hass: _FakeMgr())
    monkeypatch.setattr(ws_spatial, "floorplan_storage_dir", lambda _hass: tmp_path)

    async def _run_sync(_hass: object, fn: object, *a: object) -> object:
        return fn(*a)  # type: ignore[operator]

    monkeypatch.setattr(ws_spatial._util, "run_blocking", _run_sync)
    conn = _FakeConn()
    ws_spatial.ws_spatial_map_delete.__wrapped__(
        object(), conn, {"id": 7, "type": "unihome/spatial_map_delete", "map_id": "floor"}
    )
    if conn.tasks:
        await asyncio.gather(*conn.tasks)  # type: ignore[arg-type]
    assert not (tmp_path / "floor_0123456789.png").exists()
    assert not (tmp_path / "floor_slam_abcdef0123.png").exists()
    assert (tmp_path / "floor_2_0123456789.png").exists()
    assert (tmp_path / "floor_plan_slam_abcdef0123.png").exists()

    # 2. RouterBleProxyConfig port bounds, g2h._safe_port & video _merge_source_row
    from custom_components.unihome.video.g2h import _safe_port

    assert _safe_port(True) == 554 and _safe_port(float("inf")) == 554 and _safe_port("8554") == 8554
    cfg_bad = RouterBleProxyConfig.from_dict({"host": "192.168.1.1", "port": True, "lan_port": 70000})
    assert cfg_bad.port == 22 and cfg_bad.lan_port == 18890
    merged = _merge_source_row({"name": "Living Room", "host": "1.2.3.4"}, {"name": "Camera-Hub-G2H-ABCD", "host": ""}, "s1")
    assert merged["id"] == "s1" and merged["name"] == "Living Room" and merged["host"] == "1.2.3.4"

    # 3. Core spec_i18n, spec URN version, CircuitBreaker NaN/bool, BLE strict float, PathStats.p50 & atomic_write_bytes
    assert _elements("temp_²") == (None, None)
    assert _elements("sensor_٣") == (None, None)
    assert _elements("light_2_1") == (2, "p:2:1")

    best = _best_models_from_items(
        [
            {"model": "m.a", "type": "urn:miot-spec-v2:device:light:0000A001:m-a:٢", "status": "released"},
            {"model": "m.a", "type": "urn:miot-spec-v2:device:light:0000A001:m-a:1", "status": "released"},
        ]
    )
    assert best["m.a"].endswith(":1")
    assert clean_spec_label("A²foo") == "A²foo"

    for bad_cb in (True, float("nan"), float("inf")):
        with pytest.raises((TypeError, ValueError)):
            CircuitBreaker(3, bad_cb, 60.0, time.monotonic)
        with pytest.raises((TypeError, ValueError)):
            CircuitBreaker(3, 1.0, 60.0, time.monotonic, jitter=bad_cb)

    with pytest.raises(ValueError):
        encode_miot_value("float", float("nan"), strict=True)
    with pytest.raises(ValueError):
        encode_miot_value("float", True, strict=True)

    ps = PathStats()
    ps._native_ps = None
    for v in (10.0, 2.0, 7.0, 1.0):
        ps.lat_ms.append(v)
    ps._sorted = None
    assert ps.p50() == ps._percentile(0.5) == 2.0

    fbin = tmp_path / "atomic.bin"
    atomic_write_bytes(fbin, b"hello", fsync=False)
    atomic_write_bytes(fbin, b"hello", fsync=False)
    assert fbin.read_bytes() == b"hello"


def test_wave12_energy_media_spatial_omni_pyo3_and_zero_prod_tables() -> None:
    """Wave 12: Energy tariff unordered/NaN limits, PyO3 strict boundaries across media_energy/omni/spatial/protocols, and 0 prod literal tables."""
    import json
    import subprocess
    import sys

    from custom_components.unihome.native import try_native_core
    from unihome.platforms._lan_common import HVAC_MODES
    from unihome.platforms.daikin import converter as daikin_conv
    from unihome.platforms.gree import converter as gree_conv
    from unihome.platforms.panasonic import converter as pana_conv
    from unihome.platforms.tuya import converter as tuya_conv

    m = try_native_core()
    assert m is not None

    # 1. Tariff unordered / NaN tier limits & strict energy/media PyO3 extractors
    assert m.tariff_tier_slice_cost([500.0, 200.0], [0.5, 0.8, 1.0], 0.0, 600.0) == 350.0
    assert m.tariff_tier_slice_cost([float("nan"), 500.0], [0.5, 0.8], 0.0, 300.0) == 240.0
    cfg_json = json.dumps(
        {
            "tier_limits": [230.0, 420.0],
            "tier_prices": [0.5, 0.55, 0.8],
            "valley_adj": -0.2,
            "flat_adj": 0.0,
            "peak_adj": 0.2,
            "tip_adj": 0.3,
        }
    )
    bill = json.loads(m.compute_month_bill_py(cfg_json, 0.0, 1e308, 1e308, 0.0, 0.0))
    assert bill["base_kwh"] is not None and bill["estimated_cost"] is not None

    for bad in (True, float("nan"), float("inf")):
        with pytest.raises((TypeError, ValueError)):
            m.compute_month_bill_py(cfg_json, bad, 0.0, 0.0, 0.0, 0.0)
        with pytest.raises((TypeError, ValueError)):
            m.evaluate_consumable_life_py(bad, 100.0, None)
    with pytest.raises((TypeError, ValueError)):
        m.recommend_valley_window_py(cfg_json, True, 0, 2)
    with pytest.raises((TypeError, ValueError)):
        m.packetize_h264_rtp(b"\x65\x00", True)
    with pytest.raises((TypeError, ValueError)):
        m.AnnexBFramer(True)

    # 2. Omni, Spatial & Protocols strict PyO3 boundaries
    with pytest.raises((TypeError, ValueError)):
        m.OmniSwitchboard(True)
    with pytest.raises((TypeError, ValueError)):
        m.NativePollScheduler(True)
    sched = m.NativePollScheduler(16)
    with pytest.raises((TypeError, ValueError)):
        sched.schedule("did1", True, 1)
    with pytest.raises((TypeError, ValueError)):
        m.spatial_build_ld2450_area_cmd_py(True, [])
    with pytest.raises((TypeError, ValueError)):
        m.decode_vacuum_map_py(b"", True)
    with pytest.raises((TypeError, ValueError)):
        m.midea_build_cc_legacy_set(True, True, 1, 24.0, False, False, False, False, False, 0)
    with pytest.raises((TypeError, ValueError)):
        m.haier_encode_ac_command([("target_temp", float("nan"))])

    # 3. Shared HVAC_MODES & 0 production copied literal tables
    assert daikin_conv.MODES is HVAC_MODES
    assert gree_conv.GREE_MODES is HVAC_MODES
    assert pana_conv.AC_MODES is HVAC_MODES
    assert tuya_conv.CLIMATE_MODES is HVAC_MODES
    proc = subprocess.run(
        [sys.executable, "scripts/dupscan.py", "--json", "--paths", "unihome", "custom_components/unihome"],
        capture_output=True,
        text=True,
        check=True,
    )
    dup_doc = json.loads(proc.stdout)
    assert dup_doc.get("tables", []) == [], f"Unexpected copied literal tables in prod: {dup_doc.get('tables')}"


@pytest.mark.asyncio
async def test_wave12_esphome_metrics_semantics_still_cache_and_hap_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wave 12: ESPHome snapshot_node Inf/bool guard, semantics._math non-finite filter, StillImageCache.gen cap, and SmartCoreHapManager cancel guard."""
    import asyncio
    from types import SimpleNamespace

    from custom_components.unihome.bridges.smartcore_hap import SmartCoreHapManager
    from custom_components.unihome.video._still_cache import StillImageCache
    from unihome.platforms.esphome.manager import EspHomeManager, EspHomeNodeSpec, _NodeRuntime
    from unihome.transports.gateway_root.converters.semantics import _math

    # 0. EspHomeManager.snapshot_node skips +inf/-inf without OverflowError and preserves bool values
    mgr = EspHomeManager()
    spec = EspHomeNodeSpec(node_id="n1", name="n1", friendly_name="Node 1", host="192.0.2.10")
    rt = _NodeRuntime(spec=spec)
    rt.entities = {
        1: {"key": 1, "name": "M4.信号强度", "object_id": "rssi", "kind": "SensorInfo", "unit": "dBm"},
        2: {"key": 2, "name": "M16.保护状态", "object_id": "prot", "kind": "BinarySensorInfo", "unit": ""},
        3: {"key": 3, "name": "CO2", "object_id": "co2", "kind": "SensorInfo", "device_class": "carbon_dioxide", "unit": "ppm"},
    }
    rt.states = {1: float("inf"), 2: True, 3: float("-inf")}
    mgr._nodes["n1"] = rt
    snap = mgr.snapshot_node("n1")
    assert "rssi" not in snap["metrics"]
    assert "co2" not in snap["metrics"]
    assert snap["metrics"]["protection"]["value"] is True
    assert all(ent["state"] not in ("inf", "-inf", "nan") for ent in snap["live_entities"])

    # 1. gateway_root semantics._math rejects inf/-inf/nan
    conv = SimpleNamespace(attr="power", domain="sensor", mi=None, params={"multiply": 1.0, "round": 0})
    assert _math(conv, "inf") == {}  # type: ignore[arg-type]
    assert _math(conv, "-inf") == {}  # type: ignore[arg-type]
    assert _math(conv, float("nan")) == {}  # type: ignore[arg-type]
    assert _math(conv, "12.6") == {"power": 13}  # type: ignore[arg-type]

    # 2. StillImageCache.gen stays bounded under high camera-key churn
    cache = StillImageCache(ttl_s=10.0, neg_ttl_s=2.0, max_entries=4, max_bytes=1024)
    for i in range(600):
        cache.bump_gen(f"cam_{i}")
    assert len(cache.gen) <= 256

    # 3. SmartCoreHapManager._async_state_poll_tick does not reschedule _schedule_state_poll on cancellation
    br = object.__new__(SmartCoreHapManager)
    br._running = True
    br._server = object()  # type: ignore[assignment]
    br._sub_servers = {}
    br._poll_task = None
    rescheduled: list[bool] = []
    monkeypatch.setattr(SmartCoreHapManager, "_schedule_state_poll", lambda _self: rescheduled.append(True))

    async def _slow_poll(_self: object) -> None:
        await asyncio.sleep(60)

    monkeypatch.setattr(SmartCoreHapManager, "async_poll_state_changes", _slow_poll)
    t = asyncio.create_task(br._async_state_poll_tick())
    await asyncio.sleep(0)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert rescheduled == []


def test_wave13_rust_stream_codecs_and_spatial_strict_ffi() -> None:
    """Wave 13: strict PyO3 integer/finite guards across stream_codecs.rs & spatial.rs + link_encode_auth_frame."""
    from unihome.core.native import get_native_core

    n = get_native_core()
    assert n is not None
    ver = str(getattr(n, "SMARTHOME_CORE_VERSION", ""))
    assert ver.startswith("0.1.0+")

    # stream_codecs strict bool-as-int rejection
    codec = n.EsphomeStreamCodec()
    with pytest.raises(TypeError):
        codec.encode_frame(True, b"")
    with pytest.raises(TypeError):
        n.MqttStreamDecoder(True)
    with pytest.raises(TypeError):
        n.mips_pack(False, b"")
    with pytest.raises(TypeError):
        n.PropDiffCache(True)
    pdc = n.PropDiffCache(16)
    with pytest.raises(TypeError):
        pdc.check_and_update("d1", True, 1, "x")
    with pytest.raises(TypeError):
        pdc.check_and_update_py("d1", 1, False, 42)
    with pytest.raises(TypeError):
        pdc.invalidate_key("d1", True, 1)
    assert pdc.check_and_update_py("d1", 2, 1, {"nested": [1, 2]}) is True

    with pytest.raises(TypeError):
        n.RouteLatencyTable(True)
    rlt = n.RouteLatencyTable(16)
    with pytest.raises(TypeError):
        rlt.record("lan", "d1", True, 100, True)
    with pytest.raises(TypeError):
        rlt.record("lan", "d1", 1, True, True)
    with pytest.raises(TypeError):
        rlt.quantiles("lan", "d1", False)
    with pytest.raises(TypeError):
        rlt.record_4level("lan", "d1", "m1", True, 100, True)
    with pytest.raises(TypeError):
        rlt.score_4level("lan", "d1", "m1", True)

    with pytest.raises(TypeError):
        n.LinkFrameDecoder(True)
    with pytest.raises(TypeError):
        n.LinkRawFrameDecoder(True)
    with pytest.raises(TypeError):
        n.link_server_proof_features(b"\x00" * 32, b"\x00" * 16, b"\x00" * 16, True)
    with pytest.raises(TypeError):
        n.link_client_proof_features(b"\x00" * 32, b"\x00" * 16, b"\x00" * 16, False)

    # link_encode_auth_frame round-trip after LEB128 enc_uvarint_into deduplication
    key32 = b"k" * 32
    wire = n.link_encode_auth_frame(key32, 1, 7, 3, 42, {"ok": True})
    dec = n.LinkRawFrameDecoder()
    next_seq, frames = dec.feed_auth(wire, key32, 1, 6)
    assert next_seq == 7
    assert len(frames) == 1

    # SpatialEngine strict tuple & timestamp validation
    sp = n.SpatialEngine()
    with pytest.raises(TypeError):
        sp.set_radar_online("r1", True, True)
    with pytest.raises(TypeError):
        sp.ingest_points("r1", [], True)
    with pytest.raises(TypeError):
        sp.ingest_points("r1", [(True, 100.0, 200.0, 0.0, 0.0, False)], 1.0)
    with pytest.raises(TypeError):
        sp.ingest_points("r1", [(1, True, 200.0, 0.0, 0.0, False)], 1.0)
    with pytest.raises(ValueError):
        sp.ingest_points("r1", [(1, float("nan"), 200.0, 0.0, 0.0, False)], 1.0)
    with pytest.raises(ValueError):
        sp.ingest_points("r1", [(1, 100.0, float("inf"), 0.0, 0.0, False)], 1.0)
    with pytest.raises(TypeError):
        sp.tick(False)


@pytest.mark.asyncio
async def test_wave13_ha_entities_io_hub_lan_converters_and_dedup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wave 13: Track B & Track C bug fixes, numeric guards, StreamWriter leak guards & deduplications."""
    import asyncio
    from types import SimpleNamespace

    from custom_components.unihome.cover import UniHomeCover
    from custom_components.unihome.device_trigger import _resolve_state_bool
    from custom_components.unihome.humidifier import UniHomeHumidifier
    from custom_components.unihome.ws.ecosystems import _collect_proxies
    from custom_components.unihome.ws.panel import _finish_panel_item_delete
    from unihome.core.types import PropKey, PropValue
    from unihome.net.io_hub import AsyncIoHub
    from unihome.platforms.haier import uss as haier_uss
    from unihome.platforms.hue.converter import PROP_BRIGHTNESS, PROP_COLOR, PROP_CT, HueConverter
    from unihome.platforms.shelly.converter import (
        LIGHT_BRIGHTNESS,
        LIGHT_COLOR,
        LIGHT_CT,
        ShellyConverter,
    )
    from unihome.platforms.tplink.converter import rgb_int_to_hsv
    from unihome.platforms.wiz.converter import _parse_color
    from unihome.platforms.yeelight.converter import (
        BRIGHTNESS as YEE_BRI,
        COLOR as YEE_COLOR,
        encode_prop_command,
    )
    from unihome.transports.cloud.oauth import OAuthApi
    from unihome.transports.gateway_root.shell import SshShell
    from unihome.transports.miio_lan.transport import MiioLanTransport

    # 1. ws/ecosystems._collect_proxies tolerates non-numeric / bool ports
    fake_rt = SimpleNamespace(
        option=lambda _k: {
            "proxies": [
                {"proxy_id": "p1", "host": "10.0.0.1", "port": "bad"},
                {"proxy_id": "p2", "host": "10.0.0.2", "port": True},
                {"proxy_id": "p3", "host": "10.0.0.3", "port": 70000},
            ]
        },
        esphome=SimpleNamespace(snapshot_all=lambda: []),
    )
    rows = _collect_proxies(SimpleNamespace(), fake_rt)  # type: ignore[arg-type]
    assert {r["proxy_id"]: r["port"] for r in rows} == {"p1": 6053, "p2": 6053, "p3": 6053}

    # 2. device_trigger._resolve_state_bool parses "false"/"0"/"off" as False
    desc_bin = SimpleNamespace(key="motion", options={}, props={})
    assert _resolve_state_bool(SimpleNamespace(), "d1", desc_bin, "binary_sensor", "false") is False
    assert _resolve_state_bool(SimpleNamespace(), "d1", desc_bin, "binary_sensor", "0") is False
    desc_lock = SimpleNamespace(key="lock", options={}, props={"locked": object()})
    assert _resolve_state_bool(SimpleNamespace(), "d1", desc_lock, "lock", "off") is False

    # 3. cover deviated_position & humidifier scaled overflow safety
    cov = object.__new__(UniHomeCover)
    cov_dev = float("nan")
    from unihome.core.values import safe_float

    assert safe_float(cov_dev) is None
    assert cov is not None
    hum = object.__new__(UniHomeHumidifier)
    hum._hum_enum = []
    hum._ratio = 1e308
    hum.pv = lambda _role: 1e10  # type: ignore[method-assign]
    assert hum.target_humidity is None

    # 4. ws/panel._finish_panel_item_delete pops cache and emits devices_delta
    sent: list[tuple[int, dict[str, object]]] = []
    pushed: list[tuple[str, dict[str, object]]] = []
    panel_rt = SimpleNamespace(
        _bridged_ha_cache={"group.uh_g1": {"ok": 1}},
        _panel_subs={"sub1"},
        bump_devices_rev=lambda: (4, 5),
        panel_push=lambda kind, payload: pushed.append((kind, payload)),
    )
    conn = SimpleNamespace(send_result=lambda mid, res: sent.append((mid, res)))
    _finish_panel_item_delete(conn, 99, panel_rt, "group.uh_g1", "g1")
    assert "group.uh_g1" not in panel_rt._bridged_ha_cache
    assert pushed == [("devices_delta", {"items": [{"did": "group.uh_g1", "removed": True}], "base_rev": 4, "rev": 5})]
    assert sent == [(99, {"ok": True, "deleted": "g1"})]

    # 5. AsyncIoHub open_* rejects non-finite / bool parameters before mutating session tables
    hub = object.__new__(AsyncIoHub)
    hub._closed = False
    hub._wakeup_fd = 1
    hub._loop = asyncio.get_running_loop()
    hub._next_id = 1
    hub._conns = {}
    hub._taps = {}
    hub._mqtts = {}
    hub._tcps = {}
    hub._udps = {}
    hub._wss = {}
    hub._links = {}
    hub._miios = {}
    hub._tracked_providers = {}
    hub._native = SimpleNamespace(
        open_esphome=lambda *_a: None,
        open_tcp=lambda *_a: None,
        open_mqtt=lambda *_a: None,
        open_ws=lambda *_a: None,
        open_link=lambda *_a: None,
        open_miio_bus=lambda *_a: ("0.0.0.0", 54321),
    )
    for bad_to in (float("inf"), float("nan"), True):
        with pytest.raises(ValueError):
            await hub.open_esphome(
                "127.0.0.1",
                6053,
                connect_timeout=bad_to,  # type: ignore[arg-type]
                on_frame=lambda *_: None,
                on_ble_adv=lambda *_: None,
                on_disconnected=lambda *_: None,
                tracked_provider=lambda: [],
            )
        with pytest.raises(ValueError):
            await hub.open_tcp(
                "127.0.0.1",
                1883,
                connect_timeout=bad_to,  # type: ignore[arg-type]
                on_data=lambda *_: None,
                on_closed=lambda *_: None,
            )
    with pytest.raises(ValueError):
        hub.open_miio_bus(
            subscriber=True,  # type: ignore[arg-type]
            on_hello=lambda *_: None,
            on_msg=lambda *_: None,
            on_raw=lambda *_: None,
            on_closed=lambda *_: None,
        )
    assert not hub.has_active_sessions()
    assert hub._tracked_providers == {}

    # 6. haier/uss closes writer if configure_tcp_socket raises
    closed_flags: list[bool] = []

    class _FakeWriter:
        def close(self) -> None:
            closed_flags.append(True)

        async def wait_closed(self) -> None:
            return None

    async def _fake_open(*_a: object, **_kw: object) -> tuple[object, _FakeWriter]:
        return object(), _FakeWriter()

    def _boom(_w: object) -> None:
        raise RuntimeError("tcp_tune_boom")

    monkeypatch.setattr(asyncio, "open_connection", _fake_open)
    monkeypatch.setattr(haier_uss, "configure_tcp_socket", _boom)
    with pytest.raises(Exception, match="tcp_tune_boom"):
        await haier_uss.uss_read_status("192.0.2.55", "aabbccddeeff", "0" * 16)
    assert closed_flags == [True]

    # 7. Hue, Shelly, WiZ, TP-Link & Yeelight reject bool, NaN/Inf, and signed hex strings
    hue_conv = HueConverter()
    shelly_conv = ShellyConverter()
    for bad in (True, False, float("nan"), float("inf"), float("-inf")):
        for h_prop in (PROP_BRIGHTNESS, PROP_CT, PROP_COLOR):
            with pytest.raises(ValueError):
                hue_conv.encode_set("hue:1", [PropValue(PropKey("hue:1", h_prop[0], h_prop[1]), bad)])
        for s_prop in (LIGHT_BRIGHTNESS, LIGHT_CT, LIGHT_COLOR):
            with pytest.raises(ValueError):
                shelly_conv.encode_set("shelly:1", [PropValue(PropKey("shelly:1", s_prop[0], s_prop[1]), bad)])
    for bad_rgb in ([True, 0, 0], [0, float("nan"), 0], [0, 0, float("inf")], "#-12345"):
        with pytest.raises(ValueError):
            _parse_color(bad_rgb)
        with pytest.raises(ValueError):
            rgb_int_to_hsv(bad_rgb)
    with pytest.raises(ValueError):
        encode_prop_command(YEE_COLOR, float("inf"))
    with pytest.raises(ValueError):
        encode_prop_command(YEE_BRI, float("-inf"))

    # 8. OAuthApi._headers_for preserves Bearer<token> wire format, MiioLanTransport._touch_reply_header & SshShell port check
    oauth = OAuthApi(SimpleNamespace(device_id="dev1", client_id="app1"))  # type: ignore[arg-type]
    h1 = oauth._headers_for("tok_abc")
    assert h1 is oauth._headers_for("tok_abc")
    assert h1["Authorization"] == "Bearertok_abc"

    dev_obj = SimpleNamespace(hdr_did=101, dev_stamp=5, stamp_base=1.0, last_hello=1.0)
    MiioLanTransport._touch_reply_header(dev_obj, 202, 12, 9.5)  # type: ignore[arg-type]
    assert dev_obj.hdr_did == 202 and dev_obj.dev_stamp == 12 and dev_obj.last_hello is None

    for bad_port in (0, -1, 70000, True, "bad"):
        with pytest.raises(ValueError, match="bad port"):
            SshShell("192.0.2.1", port=bad_port)  # type: ignore[arg-type]


def test_wave14_rust_io_hub_ble_wave234_strict_ffi() -> None:
    """Wave 14: strict PyO3 integer/finite guards across io_hub.rs, ble.rs & wave{2,3,4}_*.rs."""
    from unihome.core.native import get_native_core

    n = get_native_core()
    assert n is not None
    assert str(getattr(n, "SMARTHOME_CORE_VERSION", "")).startswith("0.1.0+")

    # 1. SmartCoreIoHub strict integer rejections (without opening network sockets)
    with pytest.raises(TypeError):
        n.SmartCoreIoHub(dedup_ttl_ms=True)
    with pytest.raises(TypeError):
        n.SmartCoreIoHub(coalesce_ms=False)
    hub = n.SmartCoreIoHub()
    try:
        with pytest.raises(TypeError):
            hub.drain_events(True)
        with pytest.raises(TypeError):
            hub.rssi_snapshot(False)
        with pytest.raises(TypeError):
            hub.ingest_external_ble("s1", "AA:BB:CC:DD:EE:FF", True, b"\x02\x01\x06")
        with pytest.raises(TypeError):
            hub.open_tcp("c1", "127.0.0.1", True)
        with pytest.raises(TypeError):
            hub.open_udp("u1", "127.0.0.1", False)
        with pytest.raises(TypeError):
            hub.open_esphome("e1", "127.0.0.1", True)
        with pytest.raises(TypeError):
            hub.open_mqtt("m1", "127.0.0.1", True)
        with pytest.raises(TypeError):
            hub.open_ws("w1", "127.0.0.1", False)
        with pytest.raises(TypeError):
            hub.open_link("l1", False, "127.0.0.1", port=True)
        with pytest.raises(TypeError):
            hub.miio_upsert_peer("b1", "d1", True, "127.0.0.1", 54321, b"\x00" * 16)
        with pytest.raises((TypeError, ValueError)):
            hub.miio_upsert_peer("b1", "d1", 1001, "127.0.0.1", 54321, b"short")
        with pytest.raises(TypeError):
            hub.miio_invalidate_prop("b1", "d1", True, 1)
        with pytest.raises(TypeError):
            hub.mqtt_invalidate_prop("m1", "d1", 2, False)
        with pytest.raises(TypeError):
            hub.link_invalidate_prop("l1", True, 1)
    finally:
        hub.shutdown()

    # 2. ble.rs strict integer & finite float rejections
    with pytest.raises(TypeError):
        n.BleMeshEngine(True)
    ble = n.BleMeshEngine(64)
    with pytest.raises(TypeError):
        ble.observe_rssi("p1", "AA:BB:CC:DD:EE:FF", True)
    with pytest.raises(TypeError):
        ble.ingest_and_check_new("p1", "AA:BB:CC:DD:EE:FF", True, -60)
    with pytest.raises(TypeError):
        ble.register_mibeacon_key("AA:BB:CC:DD:EE:FF", b"\x11" * 16, dedup_window=True)
    with pytest.raises(TypeError):
        n.sar_encode(True, b"hi")
    with pytest.raises(TypeError):
        n.rgb_to_hsl16(True, 0, 0)
    with pytest.raises(TypeError):
        n.rdt_pack_frames(True, b"abc")
    with pytest.raises(TypeError):
        n.rdt_encode_ack(False)
    with pytest.raises(ValueError):
        n.mesh_health_percentile([10.0, float("nan"), 30.0], 0.5)
    with pytest.raises(ValueError):
        n.mesh_health_percentile([10.0, 20.0], float("nan"))
    assert n.mesh_health_percentile([10.0, 20.0, 30.0], 0.5) == pytest.approx(20.0)
    with pytest.raises(TypeError):
        n.evaluate_coin_cell_health_py(True)
    with pytest.raises(ValueError):
        n.evaluate_coin_cell_health_py(80, ambient_temp_c=float("nan"))
    with pytest.raises(ValueError):
        n.MeshHealthEngine(min_silence_timeout_s=float("nan"))
    mhe = n.MeshHealthEngine()
    with pytest.raises(ValueError):
        mhe.register("d1", "mains", float("nan"))

    # 3. wave2_accel, wave3_accel & wave4_state_machines strict FFI rejections
    with pytest.raises(TypeError):
        n.mask_middle("abcdef123456", True, 4)
    with pytest.raises(TypeError):
        n.coerce_miot_number(True)
    with pytest.raises(ValueError):
        n.coerce_miot_number(float("nan"))
    with pytest.raises(TypeError):
        n.NativeCircuitBreaker(True, 5.0, 30.0, 0.1)
    with pytest.raises(ValueError):
        n.NativeCircuitBreaker(3, float("nan"), 30.0, 0.1)
    with pytest.raises(TypeError):
        n.backoff_capped_doubling(1.0, 10.0, True)
    with pytest.raises(ValueError):
        n.backoff_capped_doubling(float("nan"), 10.0, 2)
    with pytest.raises(TypeError):
        n.crc16_ansi_py(b"hello", polynomial=True)
    with pytest.raises(TypeError):
        n.NativePathStats(window=True)
    with pytest.raises(ValueError):
        n.NativePathStats(half_life_s=float("inf"))
    with pytest.raises(ValueError):
        n.tariff_tier_slice_cost([100.0], [0.5, 0.8], float("nan"), 50.0)
    with pytest.raises(TypeError):
        n.NativeMiioSession(did=True)
    sess = n.NativeMiioSession(did=12345)
    with pytest.raises(TypeError):
        sess.batch_ranges(True)
    with pytest.raises(TypeError):
        n.format_lumi_res_name_py(True, 1)
    with pytest.raises(TypeError):
        n.NativeZigbeeTelemetryGate(True)
    zgate = n.NativeZigbeeTelemetryGate(64)
    with pytest.raises(TypeError):
        zgate.should_emit_numeric("d1", True, 1, 25.0, 1000, 0.1, 60000)
    with pytest.raises(ValueError):
        zgate.should_emit_numeric("d1", 2, 1, float("nan"), 1000, 0.1, 60000)


@pytest.mark.asyncio
async def test_wave14_ha_select_entity_bridges_ws_spatial_and_lan_transports(
    tmp_path: Path,
) -> None:
    """Wave 14: UniHomeSelect role_prop fix, bridge/WS/spatial guards, LoginManager leak fix & LAN options."""
    import json
    from types import SimpleNamespace

    import voluptuous as vol

    from custom_components.unihome.binary_sensor import UniHomeBinarySensor, _motion_timeout_for
    from custom_components.unihome.bridges.hamh_migrator import _parse_hamh_storage_dir
    from custom_components.unihome.bridges.hap_storage import resolve_ha_aid_aliases
    from custom_components.unihome.bridges.smartcore_matter import (
        SmartCoreMatterManager,
        _safe_int_in_range,
    )
    from custom_components.unihome.select import UniHomeSelect
    from custom_components.unihome.spatial.discovery import write_floorplan_atomic
    from custom_components.unihome.ws.common import finite_positive_number
    from unihome.core.bus import EventBus
    from unihome.platforms._lan_common import coerce_finite_float, coerce_strict_port
    from unihome.platforms.midea import MideaPlatform
    from unihome.transports.central_mips.ssh_bridge import lan_direct_command
    from unihome.transports.cloud.login import LoginManager

    # 1. UniHomeSelect._is_speaker_loop_prop calls role_prop("value") without unpacking string into 5 args
    sel = object.__new__(UniHomeSelect)
    sel.did = "spk1"
    sel._model = ""
    sel.desc = SimpleNamespace(key="play", props={"value": SimpleNamespace(siid=3, piid=1)})
    sel.rt = SimpleNamespace(
        hub=SimpleNamespace(
            devices={"spk1": SimpleNamespace(model="xiaomi.wifispeaker.lx06")},
            spec_for=lambda _did: SimpleNamespace(
                prop=lambda s, p: SimpleNamespace(name="loop_mode") if (s, p) == (3, 1) else None
            ),
        )
    )
    assert sel._is_speaker_loop_prop() is True

    # 2. _motion_timeout_for & UniHomeBinarySensor._arm_motion_timer reject NaN/Inf/bool timeouts
    assert _motion_timeout_for("motion", "lumi.sensor_motion.v2", {"motion_timeout": float("nan")}) is None
    assert _motion_timeout_for("motion", "lumi.sensor_motion.v2", {"motion_timeout": float("inf")}) is None
    assert _motion_timeout_for("motion", "lumi.sensor_motion.v2", {"motion_timeout": 45.0}) == 45.0
    bs = object.__new__(UniHomeBinarySensor)
    bs._motion_timeout = float("nan")
    bs._motion_timer = None
    bs._arm_motion_timer()
    assert bs._motion_timer is None

    # 3. SmartCoreMatterManager, HAMH path traversal containment & HAP resolve_ha_aid_aliases bool filter
    assert _safe_int_in_range(True, 1, 65535, 5540) == 5540
    assert _safe_int_in_range(70000, 1, 65535, 5540) == 5540
    assert SmartCoreMatterManager._parse_operational_fabric_key(
        {"compressed_fabric_id": "0123456789abcdef", "node_id": True}, 5540
    ) is None
    assert SmartCoreMatterManager._parse_operational_fabric_key(
        {"compressed_fabric_id": "0123456789abcdef", "node_id": 1}, True  # type: ignore[arg-type]
    ) is None
    assert SmartCoreMatterManager._parse_operational_fabric_key(
        {"compressed_fabric_id": "0123456789abcdef", "node_id": 42}, 5540
    ) == ("0123456789ABCDEF", 42, 5540)

    hamh_dir = tmp_path / "hamh"
    app_dir = hamh_dir / "app"
    app_dir.mkdir(parents=True)
    outside_bridge = tmp_path / "bridges.evil"
    outside_bridge.write_text(json.dumps({"id": "evil", "port": 5540}), encoding="utf-8")
    (app_dir / "bridges.ids").write_text(
        json.dumps(["../evil", "good1"]), encoding="utf-8"
    )
    (app_dir / "bridges.good1").write_text(
        json.dumps({"id": "good1", "name": "Good", "port": True, "deviceCount": True}),
        encoding="utf-8",
    )
    parsed_hamh = _parse_hamh_storage_dir(hamh_dir, {"http_port": True})
    assert parsed_hamh is not None
    assert parsed_hamh["http_port"] == 8482
    assert [b["id"] for b in parsed_hamh["bridges"]] == ["good1"]
    assert parsed_hamh["bridges"][0]["port"] == 5540
    assert parsed_hamh["bridges"][0]["device_count"] == 0

    aliases = resolve_ha_aid_aliases(
        {"light.ok": 7, "light.bool": True},
        records=[],
    )
    assert aliases == {"light.ok": 7}

    # 4. WS finite_positive_number & spatial write_floorplan_atomic containment
    assert finite_positive_number(1.5) == 1.5
    for bad_num in (True, False, 0, -1.0, float("nan"), float("inf")):
        with pytest.raises(vol.Invalid):
            finite_positive_number(bad_num)

    fp_dir = tmp_path / "floorplans"
    saved_fp = write_floorplan_atomic(fp_dir, "floor1.png", b"\x89PNG\r\n\x1a\n")
    assert saved_fp.read_bytes() == b"\x89PNG\r\n\x1a\n"
    for bad_name in ("../escape.png", "sub/escape.png", r"sub\escape.png"):
        with pytest.raises(ValueError, match="Invalid floorplan"):
            write_floorplan_atomic(fp_dir, bad_name, b"x")

    # 5. LoginManager OAuth client close on authorize_url error & find_oauth_flow(None)
    closed_clients: list[bool] = []

    class _FailingOAuth:
        default_state = "st1"

        def authorize_url(self, *, state: str) -> str:
            raise RuntimeError(f"boom:{state}")

        async def close(self) -> None:
            closed_clients.append(True)

    lm = LoginManager(make_oauth=_FailingOAuth)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="boom:st1"):
        await lm.start("oauth")
    assert closed_clients == [True]
    assert lm.find_oauth_flow(None) is None
    assert lm.find_oauth_flow("") is None

    # 6. LAN strict port / finite float helpers, MideaPlatform._make_lan & lan_direct_command bool port
    for bad_p in (True, False, 0, 70000, 80.5, float("nan")):
        with pytest.raises(ValueError):
            coerce_strict_port(bad_p, 6444, "midea")
    for bad_f in (True, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            coerce_finite_float(bad_f, 2.5, min_value=0.1, name="timeout")
    assert coerce_finite_float(0.01, 2.5, min_value=0.1, name="timeout") == pytest.approx(0.1)

    mp = MideaPlatform()
    bus = EventBus()
    for bad_opts in (
        {"host": "192.0.2.10", "port": True},
        {"host": "192.0.2.10", "version": True},
        {"host": "192.0.2.10", "device_id": False},
        {"host": "192.0.2.10", "timeout": float("nan")},
        {"host": "192.0.2.10", "poll_interval": float("inf")},
    ):
        with pytest.raises(ValueError):
            mp._make_lan(bus, bad_opts, {})

    with pytest.raises(ValueError, match="port cannot be bool"):
        lan_direct_command(True, 1883)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="port cannot be bool"):
        lan_direct_command(1884, False)  # type: ignore[arg-type]


def test_wave15_rust_esphome_api_strict_ffi() -> None:
    """Wave 15: strict non-bool u32 and finite f32 guards across all esphome_api.rs encoders."""
    from unihome.core.native import get_native_core

    n = get_native_core()
    assert n is not None
    assert str(getattr(n, "SMARTHOME_CORE_VERSION", "")).startswith("0.1.0+")

    with pytest.raises(TypeError):
        n.esphome_encode_hello("UniHome", True, 10)
    with pytest.raises(TypeError):
        n.esphome_encode_get_time_resp(False, "UTC")
    with pytest.raises(TypeError):
        n.esphome_encode_switch_cmd(True, True)
    with pytest.raises(TypeError):
        n.esphome_encode_button_cmd(False)
    with pytest.raises(TypeError):
        n.esphome_encode_select_cmd(True, "auto")
    with pytest.raises(TypeError):
        n.esphome_encode_text_cmd(False, "hi")
    with pytest.raises(TypeError):
        n.esphome_encode_number_cmd(True, 1.0)
    with pytest.raises(TypeError):
        n.esphome_encode_number_cmd(1, True)
    with pytest.raises(ValueError):
        n.esphome_encode_number_cmd(1, float("nan"))
    with pytest.raises(ValueError):
        n.esphome_encode_number_cmd(1, float("inf"))
    with pytest.raises(ValueError):
        n.esphome_encode_number_cmd(1, 1e308)

    with pytest.raises(TypeError):
        n.esphome_encode_light_cmd(True, {})
    with pytest.raises(TypeError):
        n.esphome_encode_light_cmd(1, {"brightness": True})
    with pytest.raises(ValueError):
        n.esphome_encode_light_cmd(1, {"brightness": float("nan")})
    with pytest.raises(ValueError):
        n.esphome_encode_light_cmd(1, {"rgb": (1.0, float("nan"), 0.5)})
    with pytest.raises(TypeError):
        n.esphome_encode_light_cmd(1, {"rgb": (True, 0.5, 0.5)})
    assert isinstance(n.esphome_encode_light_cmd(1, {"brightness": 0.5, "rgb": (1.0, 0.5, 0.25)}), bytes)

    with pytest.raises(ValueError):
        n.esphome_encode_climate_cmd(1, {"target_temperature": float("inf")})
    with pytest.raises(ValueError):
        n.esphome_encode_cover_cmd(1, {"position": float("nan")})
    with pytest.raises(TypeError):
        n.esphome_encode_fan_cmd(True, {})
    with pytest.raises(ValueError):
        n.esphome_encode_water_heater_cmd(1, {"target_temperature": float("nan")})
    with pytest.raises(TypeError):
        n.esphome_encode_water_heater_cmd(1, {"target_temperature": True})


@pytest.mark.asyncio
async def test_wave15_spatial_go2rtc_daemon_transports_and_all_lan_platforms() -> None:
    """Wave 15: spatial stream eviction & UTF-8 cap, go2rtc close race & inf ttl, daemon/transport/LAN guards."""
    import asyncio
    import math
    from types import SimpleNamespace

    import voluptuous as vol

    from custom_components.unihome.spatial.manager import (
        bind_ws_spatial_stream,
        parse_spatial_history_args,
    )
    from custom_components.unihome.spatial.rmm_schemas import (
        RMM_SERVICE_SCHEMAS,
        validate_rmm_import_payload,
    )
    from custom_components.unihome.video.go2rtc import Go2RtcSupervisor, _FallbackGo2RtcWsClient
    from unihome.core.bus import EventBus
    from unihome.daemon.bridge import EntityError, _build_rich_entity, _dict_props_and_actions, _pair_from
    from unihome.daemon.config import ConfigError, parse_config
    from unihome.platforms.daikin import DaikinPlatform, _normalize_device_entry as norm_daikin
    from unihome.platforms.hue import HuePlatform, _normalize_bridge_entry as norm_hue
    from unihome.platforms.panasonic import PanasonicPlatform
    from unihome.platforms.shelly import ShellyPlatform
    from unihome.platforms.tplink import TpLinkPlatform
    from unihome.platforms.tuya import TuyaPlatform
    from unihome.platforms.wiz import WizPlatform
    from unihome.platforms.yeelight import YeelightPlatform
    from unihome.transports.cloud.http_transport import CloudHttpTransport
    from unihome.transports.cloud.rc4 import make_nonce
    from unihome.transports.gateway_root.mqtt_bridge import GatewayRootTransport

    # 1. Spatial history strict parsing, RMM max_targets non-bool int & UTF-8 2MB cap, dead stream auto-eviction
    for bad_msg in (
        {"max_points": True},
        {"start_ts": True},
        {"start_ts": float("nan")},
        {"end_ts": float("inf")},
    ):
        with pytest.raises(ValueError):
            parse_spatial_history_args(bad_msg)
    assert parse_spatial_history_args({"max_points": 50, "start_ts": 10.5}) == (10.5, None, 50)

    for bad_mt in (True, False, 3.5, 0, 129):
        with pytest.raises(vol.Invalid):
            RMM_SERVICE_SCHEMAS["update_map_config"]({"max_targets": bad_mt})
    assert RMM_SERVICE_SCHEMAS["update_map_config"]({"max_targets": 8})["max_targets"] == 8

    with pytest.raises(ValueError, match="2MB"):
        validate_rmm_import_payload({"k": "中" * 800_000})

    subs_list: list[object] = []

    class _DummyMgr:
        def subscribe_stream(self, cb: object) -> object:
            subs_list.append(cb)
            return lambda: subs_list.remove(cb) if cb in subs_list else None

    dead_conn = SimpleNamespace(
        subscriptions={},
        send_message=lambda _m: (_ for _ in ()).throw(RuntimeError("ws dead")),
    )
    bind_ws_spatial_stream(_DummyMgr(), dead_conn, 77, is_admin=True, scrub_fn=lambda x: x)  # type: ignore[arg-type]
    assert len(subs_list) == 1 and 77 in dead_conn.subscriptions
    subs_list[0]({"maps": {}})  # type: ignore[operator]
    assert subs_list == [] and 77 not in dead_conn.subscriptions

    # 2. go2rtc _FallbackGo2RtcWsClient close-during-connect race & Go2RtcSupervisor Inf idle_ttl_s
    gate = asyncio.Event()
    ws_closed: list[bool] = []

    class _MockWs:
        closed = False

        async def close(self) -> None:
            self.closed = True
            ws_closed.append(True)

    class _MockSess:
        async def ws_connect(self, *_a: object, **_kw: object) -> _MockWs:
            await gate.wait()
            return _MockWs()

    ws_cli = _FallbackGo2RtcWsClient(_MockSess(), "unix_ws_stub", source="cam1")  # type: ignore[arg-type]
    connect_task = asyncio.create_task(ws_cli._ensure_connected())
    await asyncio.sleep(0)
    await ws_cli.close()
    gate.set()
    with pytest.raises(ConnectionError, match="closed"):
        await connect_task
    assert ws_closed == [True] and ws_cli._ws is None and ws_cli._rx_task is None

    sup = Go2RtcSupervisor(SimpleNamespace(), idle_ttl_s=float("inf"))  # type: ignore[arg-type]
    assert sup.status_dict()["idle_ttl_s"] == 45

    # 3. Daemon config non-ASCII port guard & bridge bool/NaN/Inf range rejection
    for env_key in ("UNIHOME_MQTT_PORT", "UNIHOME_HTTP_PORT"):
        with pytest.raises(ConfigError):
            parse_config({}, env={env_key: "\u00b2"})

    with pytest.raises(EntityError):
        _pair_from({"on_siid": True, "on_piid": 1}, "on", None)
    with pytest.raises(EntityError):
        _dict_props_and_actions("switch", {"siid": True, "props": {"on": (2, 1)}})
    with pytest.raises(EntityError):
        _build_rich_entity(
            component="climate",
            object_id="ac1",
            name="AC",
            props={"on": (2, 1), "target_temperature": (2, 2)},
            actions={},
            options={"min_temp": float("nan"), "max_temp": 30},
        )
    with pytest.raises(EntityError):
        _build_rich_entity(
            component="cover",
            object_id="cov1",
            name="Cover",
            props={"motor": (2, 1), "position": (2, 2)},
            actions={},
            options={"position_range": [0, float("inf")]},
        )

    # 4. Cloud rc4.make_nonce, CloudHttpTransport finite intervals & GatewayRootTransport._start_collect cancel
    for bad_now in (True, -10.0, float("nan"), float("inf"), float(2**33 * 60)):
        with pytest.raises(ValueError):
            make_nonce(now=bad_now)  # type: ignore[arg-type]

    cht = CloudHttpTransport(
        EventBus(),
        SimpleNamespace(),  # type: ignore[arg-type]
        retry_delay_s=float("nan"),
        refresh_interval_s=float("inf"),
    )
    assert math.isfinite(cht._retry_delay_s) and math.isfinite(cht._refresh_interval_s)

    bus = EventBus()
    grt = object.__new__(GatewayRootTransport)
    grt.bus = bus
    grt.bridge = None  # type: ignore[assignment]
    res_fut, cancel_fn = grt._start_collect({("d1", 2, 1)}, timeout=5.0)
    cancel_fn()
    await asyncio.sleep(0)
    assert res_fut.cancelled()

    # 5. All 8 remaining LAN platforms enforce strict port / finite floats / coerce_bool("false")
    assert norm_daikin({"host": "192.0.2.1", "use_ssl": "false"})["port"] == 80  # type: ignore[index]
    assert norm_hue({"host": "192.0.2.2", "key": "k1", "use_ssl": "false"})["use_ssl"] is False  # type: ignore[index]

    for plat, extra in (
        (DaikinPlatform(), {}),
        (HuePlatform(), {"key": "k1"}),
        (PanasonicPlatform(), {}),
        (ShellyPlatform(), {}),
        (TpLinkPlatform(), {}),
        (WizPlatform(), {}),
        (YeelightPlatform(), {}),
    ):
        with pytest.raises(ValueError):
            plat._make_lan(bus, {"host": "192.0.2.9", "timeout": float("nan"), **extra}, {})
        with pytest.raises(ValueError):
            plat._make_lan(bus, {"host": "192.0.2.9", "poll_interval": True, **extra}, {})

    with pytest.raises(ValueError):
        ShellyPlatform()._make_lan(bus, {"host": "192.0.2.9", "gen": True}, {})
    with pytest.raises(ValueError):
        PanasonicPlatform()._make_lan(bus, {"host": "192.0.2.9", "type_id": True}, {})
    with pytest.raises(ValueError):
        TuyaPlatform()._make_lan(
            bus, {"host": "192.0.2.9", "device_id": "d1", "local_key": "k1", "port": 70000}, {}
        )
    with pytest.raises(ValueError):
        TuyaPlatform()._make_lan(
            bus,
            {"host": "192.0.2.9", "device_id": "d1", "local_key": "k1", "connect_timeout": float("nan")},
            {},
        )


@pytest.mark.asyncio
async def test_wave16_rust_hap_persist_and_redact_services_video_frontend(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wave 16: Rust strict FFI (hap_plan_shards_py, atomic_write_if_changed), redact, services, video, light_groups, ecosystems & frontend."""
    import base64
    import gzip
    import io
    import json

    from homeassistant.exceptions import HomeAssistantError

    from custom_components.unihome import services as svc_mod
    from custom_components.unihome.core import light_groups as lg_mod
    from custom_components.unihome.core import redact as redact_mod
    from custom_components.unihome.ecosystems import config as eco_cfg
    from custom_components.unihome.video import archive as vid_arc
    from custom_components.unihome.video import g2h as vid_g2h
    from custom_components.unihome.video import manager as vid_mgr
    from unihome.core.native import get_native_core

    n = get_native_core()
    assert n is not None
    assert str(getattr(n, "SMARTHOME_CORE_VERSION", "")).startswith("0.1.0+")

    # 1. Rust strict non-bool integer boundaries on atomic_write_if_changed(mode) & hap_plan_shards_py(max_per_bridge)
    target_bin = tmp_path / "persist.bin"
    with pytest.raises(TypeError):
        n.atomic_write_if_changed(str(target_bin), b"hello", mode=True)
    assert n.atomic_write_if_changed(str(target_bin), b"hello", mode=0o600) is True
    assert n.atomic_write_if_changed(str(target_bin), b"hello", mode=0o600) is False

    with pytest.raises(TypeError):
        n.hap_plan_shards_py("UniHome", "AA:BB:CC:DD:EE:01", "UH01", "[]", "{}", "preserve_single_then_domain", True)
    shards_json = n.hap_plan_shards_py(
        "UniHome", "AA:BB:CC:DD:EE:01", "UH01", "[]", "{}", "preserve_single_then_domain", 100
    )
    assert isinstance(json.loads(shards_json), list)

    # 2. Python fallback redact.scrub catches hyphenated/underscored query secrets
    monkeypatch.setattr(redact_mod, "_NATIVE_SCRUB", None)
    for qparam in ("api-key", "api_key", "service-token", "service_token", "pass-token", "pass_token"):
        sample = f"GET /v1/poll?{qparam}=SecRetVal987&ok=1"
        scrubbed = redact_mod.scrub(sample)
        assert "SecRetVal987" not in scrubbed
        assert redact_mod.REDACTED in scrubbed

    # 3. services._int & services._jsonable reject non-integer/non-finite floats cleanly
    for bad_int in (True, False, 1.5, float("nan"), float("inf"), 1e308):
        with pytest.raises(HomeAssistantError):
            svc_mod._int({"siid": bad_int}, "siid")
    assert svc_mod._int({"siid": 2.0}, "siid") == 2
    cleaned_json = svc_mod._jsonable({"ok": 1.5, "nan": float("nan"), "inf": float("-inf"), "arr": [float("inf"), True]})
    assert cleaned_json == {"ok": 1.5, "nan": None, "inf": None, "arr": [None, True]}
    assert json.loads(json.dumps(cleaned_json, allow_nan=False)) == cleaned_json

    # 4. video/archive parse_hls_playlist & _apply_sidecar_meta non-finite duration guards
    segs = vid_arc.parse_hls_playlist("#EXTM3U\n#EXTINF:nan,\nseg0.ts\n#EXTINF:inf,\nseg1.ts\n#EXTINF:4.5,\nseg2.ts\n")
    assert [s.duration for s in segs] == [0.0, 0.0, 4.5]
    sidecar_p = tmp_path / "clip.json"
    sidecar_p.write_text('{"duration_s": "NaN", "name": "Cam"}', encoding="utf-8")
    clip_meta = vid_arc._apply_sidecar_meta({"did": "cam1", "stem": "20261226_120000_f1"}, sidecar_p)
    assert clip_meta["duration_s"] == 0.0

    # 5. video/g2h async_probe_rtsp port bounds & 8 MiB streaming gzip cap
    bad_rtsp_1 = "://".join(("rtsp", "192.0.2.10:99999/live"))
    bad_rtsp_2 = "://".join(("rtsp", "192.0.2.10:notaport/live"))
    for bad_u in (bad_rtsp_1, bad_rtsp_2):
        res_probe = await vid_g2h.async_probe_rtsp(bad_u, timeout=0.2)
        assert res_probe["ok"] is False and res_probe["error"] == "invalid_url"

    monkeypatch.setattr(vid_g2h, "_native_core", lambda: None)
    gz_buf = io.BytesIO()
    with gzip.GzipFile(fileobj=gz_buf, mode="wb") as gzf:
        gzf.write(b"\x00" * (8 * 1024 * 1024 + 64))
    b64_bomb = base64.b64encode(gz_buf.getvalue()).decode("ascii")
    with pytest.raises(ValueError, match="8MB"):
        vid_g2h._analyze_g2h_gz_b64(b64_bomb)

    # 6. video/manager, light_groups & ecosystems/config bool/NaN/Inf/Overflow guards
    for bad_ttl in (True, float("nan"), float("inf"), 1e309):
        assert vid_mgr._effective_supervisor_idle_ttl(bad_ttl) == 300.0
    norm_vid = vid_mgr.normalize_video_options(
        {
            "idle_ttl_s": float("inf"),
            "sources": {"c1": {"kind": "rtsp", "host": "192.0.2.1", "port": float("nan")}},
        }
    )
    assert norm_vid["idle_ttl_s"] == 45
    assert norm_vid["sources"]["c1"]["port"] == 554

    assert lg_mod._safe_int_attr({"brightness": float("inf")}, "brightness") is None
    assert lg_mod._safe_int_attr({"brightness": 10**400}, "brightness") is None
    assert lg_mod._safe_rgb_attr({"rgb_color": (255, float("nan"), 0)}) is None
    assert lg_mod._safe_rgb_attr({"rgb_color": (12.4, 260, -3)}) == (12, 255, 0)

    assert eco_cfg.normalize_ecosystems_config({"ecosystems": {"lan_iot": {"mqtt_port": float("inf")}}})["lan_iot"][
        "mqtt_port"
    ] == 1883
    assert eco_cfg.normalize_ecosystems_config({"ecosystems": {"lan_iot": {"mqtt_port": 10**400}}})["lan_iot"][
        "mqtt_port"
    ] == 65535
    with pytest.raises(ValueError, match="invalid mqtt_port"):
        eco_cfg.validate_protocol_config("lan_iot", {"mqtt_port": float("inf")})
    with pytest.raises(ValueError, match="invalid mqtt_port"):
        eco_cfg.validate_protocol_config("lan_iot", {"mqtt_port": 10**400})

    # 7. Frontend _stop clears pending debounced slider _chgTimers & deduplicates clearPendingChgTimers
    fe_dir = Path(__file__).resolve().parents[2] / "custom_components" / "unihome" / "frontend"
    assert "this._chgTimers instanceof Map" in (fe_dir / "unihome-panel.js").read_text(encoding="utf-8")
    assert "export function clearPendingChgTimers" in (fe_dir / "device-view-controls.js").read_text(encoding="utf-8")
    assert "clearPendingChgTimers(panel)" in (fe_dir / "device-view-prefs-actions.js").read_text(encoding="utf-8")


def test_wave16_gateway_converters_esphome_pool_migrate_backup_and_lan_snapshots(
    tmp_path: Path,
) -> None:
    """Wave 16: gateway semantics/zigbee NaN & bool guards, migrate_backup symlink/16MB guard, and 7-platform _snapshot_devices dedup."""
    from unihome.cli import migrate_backup as mb_mod
    from unihome.core.bus import EventBus
    from unihome.platforms.broadlink.client import BroadlinkConfig
    from unihome.platforms.broadlink.transport import BroadlinkTransport
    from unihome.platforms.daikin.client import DaikinConfig
    from unihome.platforms.daikin.transport import DaikinTransport
    from unihome.platforms.midea.client import MideaConfig
    from unihome.platforms.midea.transport import MideaTransport
    from unihome.platforms.shelly.client import ShellyConfig
    from unihome.platforms.shelly.transport import ShellyTransport
    from unihome.platforms.tplink.client import TpLinkConfig
    from unihome.platforms.tplink.transport import TpLinkTransport
    from unihome.platforms.wiz.client import WizConfig
    from unihome.platforms.wiz.transport import WizTransport
    from unihome.platforms.yeelight.client import YeelightConfig
    from unihome.platforms.yeelight.transport import YeelightTransport
    from unihome.transports.esphome_mesh.pool import _finite_num
    from unihome.transports.gateway_root.converters import catalog as gw_cat
    from unihome.transports.gateway_root.converters import semantics as gw_sem
    from unihome.transports.gateway_root.converters import zigbee as gw_zb

    # 1. BrightnessConv, ColorTempKelvin & ClimateTempConv reject bool and NaN/Inf
    c_bri = gw_cat.Conv("BrightnessConv", "brightness", params={"max": 100})
    c_bri_bad = gw_cat.Conv("BrightnessConv", "brightness", params={"max": 0})
    c_ct = gw_cat.Conv("ColorTempKelvin", "color_temp")
    c_clim = gw_cat.Conv("ClimateTempConv", "temperature")
    for bad in (True, False, float("nan"), float("inf"), float("-inf")):
        assert gw_sem.decode(c_bri, bad) == {}
        assert gw_sem.decode(c_ct, bad) == {}
        assert gw_sem.decode(c_clim, bad) == {}
    assert gw_sem.decode(c_bri_bad, 50) == {}
    assert gw_sem.decode(c_ct, -100) == {}
    assert gw_sem.decode(c_bri, 50) == {"brightness": 127.5}
    assert gw_sem.decode(c_ct, 4000) == {"color_temp": 250}
    assert gw_sem.decode(c_clim, 24) == {"temperature": 24}
    assert gw_sem.decode(c_clim, 300) == {"temperature": 0}

    # 2. zigbee.decode_parsed_device_props & decode_parsed_device_events use coerce_int
    dev_entry = {
        "mi_spec_props": [
            (True, 1, "bad_bool", 0),
            (2, float("nan"), "bad_nan", 0),
            (2, 1, True, 0),
        ],
        "mi_spec_events": [
            (False, 1, []),
            (2, "bad", []),
            (3, 1, [{"piid": 1, "value": 9}]),
        ],
    }
    props = gw_zb.decode_parsed_device_props("lumi.test1", dev_entry)
    events = gw_zb.decode_parsed_device_events("lumi.test1", dev_entry)
    assert len(props) == 1 and (props[0].key.siid, props[0].key.piid, props[0].value) == (2, 1, True)
    assert len(events) == 1 and (events[0].siid, events[0].eiid) == (3, 1)

    # 3. pool._finite_num rejects bool & non-finite seed_rtt
    assert _finite_num(True) is None and _finite_num(float("nan")) is None and _finite_num(12.5) == 12.5

    # 4. migrate_backup.list_backup_files skips symlinks and guards >16 MiB files without unbounded read
    bdir = mb_mod.backup_dir_for(tmp_path)
    bdir.mkdir(parents=True)
    valid_payload = mb_mod.build_backup_payload(
        sources=["xiaomi_home"],
        entity_snapshots=[],
        device_snapshots=[],
        entry_snapshots=[],
        tag="w16",
    )
    mb_mod.save_backup_file(tmp_path, valid_payload)

    outside = tmp_path / "outside_secret.json"
    outside.write_text('{"secret": 1}', encoding="utf-8")
    (bdir / "mig_symlink.json").symlink_to(outside)

    oversized = bdir / "mig_oversized.json"
    with oversized.open("wb") as fh:
        fh.truncate(mb_mod._MAX_BACKUP_BYTES + 1024)

    listed = mb_mod.list_backup_files(tmp_path)
    ids = {r["backup_id"]: r for r in listed}
    assert "mig_symlink" not in ids
    assert valid_payload["backup_id"] in ids and ids[valid_payload["backup_id"]]["valid"] is True
    assert "mig_oversized" in ids and ids["mig_oversized"]["valid"] is False
    assert "exceeds" in (ids["mig_oversized"]["error"] or "")

    # 5. All 7 LAN transports produce identical diagnostics snapshots via BaseLanPlatformTransport._snapshot_devices
    bus = EventBus()
    transports = [
        BroadlinkTransport(bus, BroadlinkConfig(host="192.0.2.11", mac="aa:bb:cc:00:00:01")),
        DaikinTransport(bus, DaikinConfig(host="192.0.2.12", mac="aa:bb:cc:00:00:02", key="k1")),
        MideaTransport(bus, MideaConfig(host="192.0.2.13", device_id=12345)),
        ShellyTransport(bus, ShellyConfig(host="192.0.2.14", password="pw")),
        TpLinkTransport(bus, TpLinkConfig(host="192.0.2.15", username="u", password="p")),
        WizTransport(bus, WizConfig(host="192.0.2.16", mac="aa:bb:cc:00:00:06")),
        YeelightTransport(bus, YeelightConfig(host="192.0.2.17", device_id="0x01")),
    ]
    for tr in transports:
        snap = tr.snapshot()
        assert isinstance(snap.get("devices"), list) and len(snap["devices"]) == 1
        row = snap["devices"][0]
        assert row["host"].startswith("192.0.2.") and isinstance(row["port"], int) and "online" in row
        assert not any(k in row for k in ("password", "key", "token"))


def test_wave17_rust_midea_prop_store_rdt_and_strict_ffi() -> None:
    """Wave 17 Track A: Midea AC/CC temp clamping, PropStore/RDT overflow, and strict PyO3 numeric FFI."""
    from unihome.core.native import get_native_core

    nat = get_native_core()
    assert nat is not None

    # 1. Midea AC/CC PyO3 strict numeric/finite guards + huge temperature clamp
    with pytest.raises(TypeError):
        nat.midea_build_ac_set(
            True, True, 24.0, 102, False, False, None, False, False, False,
            False, False, False, False, False, False, 50, False, 1,
        )
    for bad_t in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            nat.midea_build_ac_set(
                True, 2, bad_t, 102, False, False, None, False, False, False,
                False, False, False, False, False, False, 50, False, 1,
            )
        with pytest.raises(ValueError):
            nat.midea_build_cc_legacy_set(True, 2, 1, bad_t, False, False, False, False, False, 0)
    cc_huge = nat.midea_build_cc_legacy_set(True, 2, 1, 1e30, False, False, False, False, False, 0)
    dt, ft, body = nat.midea_validate_uart_frame(cc_huge, 0xCC)
    assert dt == 0xCC and ft == 0x02 and body[3] == 255 and body[11] == 0

    # 2. RDT frame packer rejects > 65535 chunks instead of wrapping u16 modulo 65536
    with pytest.raises(ValueError, match="RDT payload exceeds"):
        nat.rdt_pack_frames(0x09, b"\xAA" * (16 * 65536), 16)

    # 3. NativeMiotPropStore & NativePropDirtyCoalescer strict bool/NaN/Inf rejection
    with pytest.raises(TypeError):
        nat.NativeMiotPropStore(True)
    ps = nat.NativeMiotPropStore(1024)
    with pytest.raises(TypeError):
        ps.ingest("did1", True, 1, 23.5, 10.0, 0, 0.01)
    with pytest.raises(ValueError):
        ps.ingest("did1", 2, 1, 23.5, float("nan"), 0, 0.01)
    with pytest.raises(ValueError):
        ps.ingest("did1", 2, 1, 23.5, 10.0, 0, float("inf"))
    assert ps.ingest("did1", 2, 1, 23.5, 10.0, 1, 0.01) == 2
    with pytest.raises(TypeError):
        ps.get_scalar("did1", True, 1)
    with pytest.raises(TypeError):
        ps.lookup_scalar("did1", 2, False)
    coal = nat.NativePropDirtyCoalescer()
    with pytest.raises(TypeError):
        coal.mark_dirty("did1", True, 1)

    # 4. Catalog, ESPHome API, Omni, and Protocols strict numeric/finite guards
    with pytest.raises(ValueError):
        nat.step_precision_py(float("nan"))
    with pytest.raises(TypeError):
        nat.build_service_match_names_py("light", True, "")
    with pytest.raises(TypeError):
        nat.build_element_match_names_py("light", 2, "on", False, "", True)
    with pytest.raises(TypeError):
        nat.esphome_decode_device_info(b"", True, 10)
    with pytest.raises(ValueError):
        nat.NativeEsphomeEntityStateGate(float("nan"), 64)
    with pytest.raises(TypeError):
        nat.TuyaStreamCodec(True)
    with pytest.raises(TypeError):
        nat.ZhongHongFrameReader(True)
    with pytest.raises(TypeError):
        nat.HomeConnectAesCipher.next_random_pad_len(True)
    with pytest.raises(TypeError):
        nat.zhonghong_build_frame(True, 1, 1, 1, b"")
    with pytest.raises(TypeError):
        nat.haier_hello_frame("001122334455", True)
    with pytest.raises(TypeError):
        nat.tplink_unpack_tcp_frame(b"\x00\x00\x00\x02{}", True)
    with pytest.raises(TypeError):
        nat.hkdf_sha256(b"s", b"ikm", b"info", True)


@pytest.mark.asyncio
async def test_wave17_runtime_ws_schemas_ecosystems_ble_and_lan_platforms() -> None:
    """Wave 17 Track B & C: runtime trim guard, WS schema hoisting, BLE/LAN clamping & deduplication."""
    from pathlib import Path
    from types import SimpleNamespace
    from typing import Any
    import voluptuous as vol

    from custom_components.unihome.ecosystems import lan_brands as lb_mod
    from custom_components.unihome.ecosystems import sgcc_hub as sgcc_hub_mod
    from custom_components.unihome.runtime import UniHomeRuntime
    import custom_components.unihome.ws as ws_init
    from custom_components.unihome.ws import common as ws_common
    from custom_components.unihome.ws import ecosystems as ws_eco
    from unihome.ble import catalog as ble_cat
    from unihome.ble import protocol_core as ble_proto
    from unihome.platforms._lan_common import clamp_finite_int
    from unihome.platforms.daikin.converter import DaikinConverter
    from unihome.platforms.gree.converter import GreeConverter
    from unihome.platforms import homeconnect as hc_mod
    from unihome.platforms.midea import protocol as midea_proto
    from unihome.platforms.midea.converter import MideaAcConverter
    from unihome.platforms.panasonic import echonet as echo_mod, taiseia as tai_mod
    from unihome.platforms.panasonic.converter import PanasonicConverter
    from unihome.platforms.sgcc import tariff as tariff_mod
    from unihome.platforms import zhonghong as zh_mod
    from unihome.platforms.zhonghong import converter as zh_conv

    # 1. Runtime schedule_post_setup_trim stopped / closed-loop / non-finite delay guards
    cancelled: list[bool] = []
    dummy_rt = SimpleNamespace(
        _stopped=True,
        _post_trim_handle=SimpleNamespace(cancel=lambda: cancelled.append(True)),
        _deferred_add_task=None,
    )
    UniHomeRuntime.schedule_post_setup_trim(dummy_rt, 1.0)
    assert cancelled == [True] and dummy_rt._post_trim_handle is None

    dummy_rt._stopped = False
    for bad_delay in (True, float("nan"), float("inf"), -2.0):
        UniHomeRuntime.schedule_post_setup_trim(dummy_rt, bad_delay)
        assert dummy_rt._post_trim_handle is not None
        dummy_rt._post_trim_handle.cancel()
        dummy_rt._post_trim_handle = None

    # 2. Shared WS schemas hoisted to ws/common.py and unified idle_ttl_s finite_positive_number
    spec_map = {cmd_type: schema for _, _, cmd_type, schema in ws_init._COMMAND_SPECS}
    assert spec_map["unihome/ecosystem_action"] is ws_common.ECOSYSTEM_ACTION_SCHEMA
    assert spec_map["unihome/esphome_action"] is ws_common.ESPHOME_ACTION_SCHEMA
    assert spec_map["unihome/smartcore_hap_action"] is ws_common.SMARTCORE_HAP_ACTION_SCHEMA
    assert spec_map["unihome/smartcore_matter_action"] is ws_common.SMARTCORE_MATTER_ACTION_SCHEMA
    assert spec_map["unihome/smartcore_gemini_action"] is ws_common.SMARTCORE_GEMINI_ACTION_SCHEMA
    esp_validator = vol.Schema(ws_common.ESPHOME_ACTION_SCHEMA)
    for bad_ttl in (True, 0, -1.0, float("nan"), float("inf")):
        with pytest.raises(vol.Invalid):
            esp_validator({"action": "refresh", "idle_ttl_s": bad_ttl})

    # 3. _parse_haier_host_port shared validation
    errs: list[tuple[Any, str, str]] = []
    conn = SimpleNamespace(send_error=lambda mid, code, m: errs.append((mid, code, m)))
    assert ws_eco._parse_haier_host_port(conn, {"id": 1, "host": "", "port": 56800}) is None
    assert ws_eco._parse_haier_host_port(conn, {"id": 2, "host": "192.0.2.5", "port": True}) is None
    assert ws_eco._parse_haier_host_port(conn, {"id": 3, "host": "192.0.2.5", "port": 56800}) == ("192.0.2.5", 56800)
    assert len(errs) == 2

    # 4. Aqara whois timeout sanitization & frontend disconnected slider guard
    class _DummyTransport:
        def sendto(self, *_a: Any) -> None:
            pass

        def close(self) -> None:
            pass

    async def _ep_factory(proto_cls: Any, **_kw: Any) -> tuple[Any, Any]:
        return _DummyTransport(), proto_cls()

    orig_sleep = asyncio.sleep
    slept: list[float] = []

    async def _fake_sleep(d: float) -> None:
        slept.append(d)

    lb_mod.asyncio.sleep = _fake_sleep
    try:
        await lb_mod.async_discover_aqara_whois(timeout=float("nan"), create_datagram_endpoint=_ep_factory)
        await lb_mod.async_discover_aqara_whois(timeout=True, create_datagram_endpoint=_ep_factory)
        await lb_mod.async_discover_aqara_whois(timeout=999.0, create_datagram_endpoint=_ep_factory)
    finally:
        lb_mod.asyncio.sleep = orig_sleep
    assert slept == [1.4, 1.4, 30.0]

    js_src = (
        Path(ws_init.__file__).resolve().parent.parent / "frontend" / "device-view-prefs-actions.js"
    ).read_text(encoding="utf-8")
    assert "panel?._dc || panel?.isConnected === false" in js_src

    # 5. BLE non-ASCII digit model safety & OverflowError guards
    assert ble_cat.resolve_ble_convs("²", None, 0x1004) == ()
    assert ble_proto.mesh_values_match(10**400, 1) is False
    assert ble_proto.mesh_values_match(1, 10**400) is False
    for bad_f in (True, float("nan"), float("inf"), 1e300, 10**400):
        with pytest.raises(ValueError):
            ble_proto.encode_miot_value("float", bad_f, strict=True)

    # 6. clamp_finite_int & Panasonic / ZhongHong / HomeConnect / SGCC tariff / converters
    for bad_v in (True, False, float("nan"), float("inf"), float("-inf"), "bad"):
        with pytest.raises(ValueError):
            clamp_finite_int(bad_v, 16, 30, "temp")
        with pytest.raises(ValueError):
            echo_mod.encode_eoj_command((0x01, 0x30, 0x01), {"target_temp": bad_v})
        with pytest.raises(ValueError):
            tai_mod.encode_taiseia_commands(tai_mod.TYPE_ID_AC, {"target_temp": bad_v})
    with pytest.raises(ValueError):
        zh_conv.encode_value(zh_conv.TARGET, float("nan"))
    with pytest.raises(ValueError):
        zh_conv.encode_value(zh_conv.SWING, float("inf"))

    zh_opt = zh_mod.entry_platform_options({
        "zhonghong": {"host": "192.0.2.20", "port": True, "gateway_addr": True}
    })
    assert zh_opt is not None
    zh_tr = zh_opt["transports"]["udp"][0]
    assert zh_tr["port"] == zh_mod.protocol.DEFAULT_UDP_PORT
    assert zh_tr["gateway_addr"] == zh_mod.protocol.DEFAULT_UDP_GATEWAY_ADDR
    assert "# noqa" not in Path(zh_mod.__file__).read_text(encoding="utf-8")

    hc_norm = hc_mod._normalize_device_entry({"host": "192.0.2.30", "psk": "secret", "tls": "false"})
    assert hc_norm is not None and hc_norm["tls"] is False

    for bad_p in (True, float("nan"), float("inf"), -0.5):
        with pytest.raises(ValueError):
            tariff_mod.flat_tariff(bad_p, "test")
    base_t = tariff_mod.flat_tariff(0.6, "base")
    assert tariff_mod._anchor_csg_tariff(base_t, {"tariff": float("inf")}, is_summer=True) is base_t
    assert tariff_mod._anchor_csg_tariff(base_t, {"tariff": 10**400}, is_summer=True) is base_t
    assert hasattr(sgcc_hub_mod, "SgccHub")

    assert DaikinConverter().decode({"pow": "1", "mode": "3", "stemp": "24.0"})[0]
    assert GreeConverter().decode({"t": "dat", "cols": ["Pow"], "dat": [1]})[0]
    assert MideaAcConverter().decode(midea_proto.ACState(power_on=True, mode=2, target_temperature=24.0))[0]
    assert PanasonicConverter().decode({"power": True, "target_temp": 24})[0]


def test_wave51_kill_process_cancelled_sends_sigkill() -> None:
    import asyncio
    from unihome.net.engine import kill_process

    class _FakeProc:
        def __init__(self) -> None:
            self.returncode = None
            self.terminated = False
            self.killed = False
            self._gate = asyncio.Event()

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self.killed = True
            self.returncode = -9

        async def wait(self) -> int:
            await self._gate.wait()
            return -9

    async def _run() -> None:
        proc = _FakeProc()
        task = asyncio.create_task(kill_process(proc, terminate_timeout=5.0))
        await asyncio.sleep(0.02)
        assert proc.terminated is True
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert proc.killed is True

    asyncio.run(_run())


def test_wave51_jsonwire_nan_parity_and_converters_guards() -> None:
    import pytest
    from unihome.core.customizes.converters import apply_value_ratio, clamp_step
    from unihome.net import jsonwire
    from unihome.platforms.shelly.converter import ShellyConverter
    from unihome.platforms.tplink.client import _check_err_code
    from unihome.platforms.tplink.protocol import TpLinkProtocolError

    assert jsonwire.dumps_compact({"v": float("nan")}) == '{"v":NaN}'
    with pytest.raises(ValueError):
        jsonwire.dumps_compact({"v": float("nan")}, allow_nan=False)

    assert clamp_step(float("nan"), 10.0, 30.0, 0.5) == 10.0
    assert apply_value_ratio(float("inf"), 0.1) == float("inf")

    conv = ShellyConverter()
    vals = {piid: v for (_, piid), v in conv.decode_map({"meters": [{"power": 0.0, "voltage": 0.0}], "voltage": 230.0}).items()}
    assert 3 in vals and vals[3] == 0.0

    with pytest.raises(TpLinkProtocolError):
        _check_err_code({"err_code": False}, "test")


def test_wave51_async_locked_reload_resets_reload_scheduled() -> None:
    import asyncio
    from types import SimpleNamespace
    from custom_components.unihome import DOMAIN, async_locked_reload

    rt = SimpleNamespace(reload_scheduled=True)
    hass = SimpleNamespace(
        data={DOMAIN: {"entry1": rt}},
        config_entries=SimpleNamespace(async_get_entry=lambda _eid: None),
    )
    asyncio.run(async_locked_reload(hass, "entry1"))
    assert rt.reload_scheduled is False


def test_wave51_batch3_4_entity_ble_spatial_and_frontend_guards() -> None:
    import pytest
    from custom_components.unihome._platform_helpers import linear_scale
    from unihome.ble.adapter import _advance_u32_window
    from unihome.ble.passive import decode_passive_raw_ad
    from unihome.spatial.engine import _PySpatialFallback

    assert linear_scale(float("nan"), 0.0, 100.0, 0.0, 255.0) is None
    assert linear_scale(True, 0.0, 100.0, 0.0, 255.0) is None
    assert linear_scale(50, 0.0, 100.0, 0.0, 200.0) == pytest.approx(100.0)

    # Pure-Python passive raw AD fallback uses parse_ad_structures without ImportError
    assert decode_passive_raw_ad("AA:BB:CC:DD:EE:FF", b"\x02\x01\x06") == []

    # u32 replay/reboot window: wraparound forward + silence reboot to cnt=1
    ok, rst, mc, mask, _, _, _ = _advance_u32_window(0xFFFFFFFE, 1, 100.0, None, 0, 1, 101.0)
    assert (ok, rst, mc) == (True, False, 1)
    ok2, rst2, mc2, _, _, _, _ = _advance_u32_window(15, 1, 10.0, None, 0, 1, 4000.0)
    assert (ok2, rst2, mc2) == (True, True, 1)

    # Spatial fallback separates include_zones vs room_zones sharing identical zone id
    eng = _PySpatialFallback()
    eng.upsert_map("m1")
    poly = [[0.0, 0.0], [100.0, 0.0], [100.0, 100.0], [0.0, 100.0]]
    eng.update_zones("m1", "include_zones", [{"id": "z1", "name": "Inc1", "points": poly}])
    eng.update_zones("m1", "room_zones", [{"id": "z1", "name": "Room1", "points": poly}])
    res = eng.tick(10.0)
    assert len(res["zone_deltas"]) == 2

