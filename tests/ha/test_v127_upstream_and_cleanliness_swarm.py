"""Regression tests for upstream protocol fixes and cross-module logic deduplication."""

from __future__ import annotations

import asyncio
from enum import Enum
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

        # Newer write B succeeds while A is still in flight
        res_b = await tp.set_props([PropValue(PropKey("test:dev1", 2, 1), "latest")])
        assert res_b[0].code == 0
        assert dev.shown((2, 1)) == "latest"

        # Now stale write A fails: it must NOT pop B's pending token or publish stale False
        published.clear()
        gate_a.set()
        res_a = await task_a
        assert res_a[0].code != 0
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


