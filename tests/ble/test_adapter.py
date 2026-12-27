import json
import struct

import pytest

from unihome.ble import (
    BleAdapter, BleakSource, BleKeyInfo, BleSettings, CachedKeyProvider, MeshNode, SourceUnavailable,
)
from unihome.ble import ad, mesh as m
from unihome.ble.mibeacon import build_frame
from unihome.ble.sources import hub_node_id, parse_xiaomihub_datagram, parse_xiaomihub_state
from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.types import Event, PropValue, TransportKind

MAC = "A4:C1:38:11:22:33"
KEY = bytes(range(16))   # fake
TH = struct.pack("<HBhH", 0x100D, 4, 254, 482)
BTN = struct.pack("<HB", 0x1001, 3) + bytes([0, 0, 2])


class Rec:
    def __init__(self, bus):
        self.props: list[PropValue] = []
        self.events: list[Event] = []
        bus.subscribe(busmod.PROP, self.props.append)
        bus.subscribe(busmod.EVENT, self.events.append)

    def values(self):
        return {(p.key.siid, p.key.piid): p.value for p in self.props}


@pytest.fixture
def bus():
    return EventBus()


def make(bus, *, key=KEY, **kw):
    prov = CachedKeyProvider([BleKeyInfo.from_hex(MAC, key.hex() if key else "", model="lywsd03mmc",
                                                  name="Bedroom")])
    return BleAdapter(bus, prov, **kw), Rec(bus)


def enc(cnt, objects=TH, version=5, key=KEY, **kw):
    return build_frame(version=version, product_id=0x055B, frame_cnt=cnt, mac=MAC,
                       objects=objects, bindkey=key, ext_cnt=cnt, **kw)


def test_zero_config_constructs_and_ignores_unknown(bus):
    a = BleAdapter(bus)
    rec = Rec(bus)
    assert a.ingest_mibeacon(enc(1), -60) == 0
    assert a.stats["unknown_device"] == 1 and rec.props == []
    assert a.settings == BleSettings()


def test_encrypted_publish_with_provider_key(bus):
    a, rec = make(bus)
    assert a.ingest_mibeacon(enc(1), -60) == 2
    assert rec.values() == {(2, 1): 25.4, (2, 2): 48.2}
    assert {p.key.did for p in rec.props} == {"ble_a4c138112233"}
    assert all(p.source is TransportKind.BLE for p in rec.props)   # R6 t-e2e: was None


def test_dedup_across_sources_and_new_counter(bus):
    a, rec = make(bus)
    f = enc(1)
    assert a.ingest_mibeacon(f) == 2
    assert a.ingest_mibeacon(f) == 0 and a.stats["duplicate"] == 1
    assert a.ingest_mibeacon(enc(2)) == 2


def test_missing_key_and_wrong_key(bus):
    a, rec = make(bus, key=None)
    assert a.ingest_mibeacon(enc(1)) == 0 and a.stats["no_key"] == 1
    b, rec2 = make(bus, key=bytes(16))
    assert b.ingest_mibeacon(enc(2)) == 0 and b.stats["decrypt_failed"] == 1
    assert rec.props == [] and rec2.props == []


def test_key_arrives_later_from_cloud_sync(bus):
    prov = CachedKeyProvider()
    a = BleAdapter(bus, prov)
    rec = Rec(bus)
    assert a.ingest_mibeacon(enc(1)) == 0
    prov.replace([BleKeyInfo(mac=MAC, bindkey=KEY, did="blt.3.abc", model="x")])
    a.forget_cache()
    assert a.ingest_mibeacon(enc(2)) == 2
    assert rec.props[0].key.did == "blt.3.abc"


def test_plain_unknown_only_when_enabled(bus):
    plain = build_frame(version=3, product_id=1, frame_cnt=1, mac=MAC, objects=TH)
    a = BleAdapter(bus)
    assert a.ingest_mibeacon(plain) == 0
    b = BleAdapter(bus, settings=BleSettings.from_dict({"accept_unknown_plain": True, "bogus": 1}))
    assert b.ingest_mibeacon(plain) == 2
    # encrypted frames of unknown devices are still never published
    assert b.ingest_mibeacon(enc(5)) == 0


def test_disabled_and_garbage(bus):
    a, rec = make(bus, settings=BleSettings(enabled=False))
    assert a.ingest_mibeacon(enc(1)) == 0 and a.stats["frames"] == 0
    b, _ = make(bus)
    assert b.ingest_mibeacon(b"\x00\x01") == 0 and b.stats["bad_frame"] == 1


def test_button_event_and_rssi_option(bus):
    a, rec = make(bus, settings=BleSettings(publish_rssi=True))
    a.ingest_mibeacon(enc(1, BTN), -58)
    (ev,) = rec.events
    assert (ev.did, ev.siid, ev.eiid) == ("ble_a4c138112233", 6, 1)
    assert ev.args[2] == {"piid": 3, "value": "long"}
    assert rec.values() == {(5, 4): -58}


def test_unprovisioned_mesh_frame_skipped(bus):
    a, rec = make(bus)
    f = build_frame(version=5, product_id=3, frame_cnt=1, mac=MAC, objects=TH,
                    bindkey=KEY, mesh_info=0)
    assert a.ingest_mibeacon(f) == 0


def test_raw_adv_and_esphome_message(bus):
    a, rec = make(bus)
    raw = ad.build_service_data_ad(0xFE95, enc(1))
    assert a.ingest_raw_adv("11:22:33:44:55:66", -70, raw) == 2
    payload = ad.build_esphome_raw_advs([("00:11:22:33:44:55", -80, b""), (MAC, -60, ad.build_service_data_ad(0xFE95, enc(2)))])
    assert a.ingest_esphome_message(ad.ESPHOME_MSG_LE_RAW_ADVS, payload) == 2
    assert a.ingest_esphome_message(ad.ESPHOME_MSG_LE_RAW_ADVS, b"junk\xff") == 0


def test_xiaomihub_state_and_datagram(bus):
    a, rec = make(bus)
    a.ingest_mibeacon(enc(1))      # resolves the device, builds hub node map
    rec.props.clear()
    node = hub_node_id("ble_a4c138112233")
    doc = {"rssi": -64, "eid_100d": struct.pack("<hH", 301, 555).hex(), "temperature": 30.1}
    assert a.ingest_xiaomihub_state(f"xiaomihub/{node}/state", json.dumps(doc)) == 2
    assert rec.values() == {(2, 1): 30.1, (2, 2): 55.5}
    assert all(p.source is TransportKind.XIAOMIHUB for p in rec.props)
    assert a.ingest_xiaomihub_state("xiaomihub/xh_unknown00/state", json.dumps(doc)) == 0
    assert a.ingest_xiaomihub_state(f"other/{node}/state", json.dumps(doc)) == 0
    assert a.ingest_xiaomihub_state(f"xiaomihub/{node}/state", b"not json") == 0
    dg = json.dumps({"m": MAC, "p": 0x055B, "r": -61, "d": enc(9).hex()})
    assert a.ingest_xiaomihub_datagram(dg) == 2
    assert a.ingest_xiaomihub_datagram("{bad") == 0


def test_hub_did_override_for_node_map(bus):
    prov = CachedKeyProvider([BleKeyInfo(mac=MAC, bindkey=KEY, did="mydev", hub_did="blt.3.hubside")])
    a = BleAdapter(bus, prov)
    a.ingest_mibeacon(enc(1))
    node = hub_node_id("blt.3.hubside")
    assert a.ingest_xiaomihub_state(f"xiaomihub/{node}/state",
                                    json.dumps({"eid_100a": "50"})) == 1


def test_parse_helpers_reject_bad_input():
    assert parse_xiaomihub_state("a/b", "{}") is None
    assert parse_xiaomihub_state("xiaomihub/xh_1/state", "[1]") is None
    assert parse_xiaomihub_datagram(b'{"m":"zz","d":"00"}') is None


async def test_list_devices(bus):
    a, _ = make(bus)
    a.ingest_mibeacon(enc(1))
    (d,) = await a.list_devices()
    assert (d.did, d.mac, d.protocol, d.name, d.model) == ("ble_a4c138112233", MAC, "ble", "Bedroom", "lywsd03mmc")
    assert a.can_reach("ble_a4c138112233") and not a.can_reach("nope")


# ---- bleak source ------------------------------------------------------------

class FakeScanner:
    last = None

    def __init__(self, detection_callback):
        self.cb = detection_callback
        self.started = self.stopped = False
        FakeScanner.last = self

    async def start(self):
        self.started = True

    async def stop(self):
        self.stopped = True


class Dev:
    def __init__(self, address):
        self.address = address


class AdvData:
    def __init__(self, service_data, rssi=-66):
        self.service_data, self.rssi = service_data, rssi


async def test_bleak_source_with_fake_scanner(bus):
    a, rec = make(bus)
    src = BleakSource(a, scanner_factory=FakeScanner)
    await src.start()
    sc = FakeScanner.last
    assert sc.started and src.running
    uuid = "0000fe95-0000-1000-8000-00805f9b34fb"
    sc.cb(Dev("not-a-mac-uuid"), AdvData({uuid: enc(1)}))
    sc.cb(Dev(MAC), AdvData({"other": b"x"}))
    sc.cb(Dev(MAC), AdvData(None))
    sc.cb(Dev(MAC), AdvData({uuid: b"\x00"}))      # junk must not raise
    assert rec.values() == {(2, 1): 25.4, (2, 2): 48.2}
    await src.stop()
    assert sc.stopped and not src.running


async def test_bleak_missing_is_reported(bus, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "bleak", None)
    src = BleakSource(BleAdapter(bus))
    with pytest.raises(SourceUnavailable):
        await src.start()


# ---- mesh through the adapter ------------------------------------------------

NET = bytes.fromhex("7dd7364cd842ad18c17c2b820c84c3d6")
APP = bytes.fromhex("63964771734fbd76e3b40519d1d94a48")


def mesh_pdu(access, seq, src=0x10):
    return m.build_unsegmented_access_pdu(net_key=NET, app_key=APP, iv_index=0, seq=seq,
                                          src=src, dst=0x0001, access=access)


def test_mesh_publishes_props_and_events(bus):
    a = BleAdapter(bus)
    rec = Rec(bus)
    a.set_mesh(m.MeshDecoder(NET, APP, own_address=1),
               [MeshNode("mesh_lamp", 0x10, {(2, 3): "uint16"})])
    assert a.ingest_mesh_pdu(mesh_pdu(m.OP_ONOFF_STATUS + b"\x01", 1)) == 1
    assert a.ingest_mesh_pdu(mesh_pdu(m.OP_CTL_STATUS + struct.pack("<HH", 65535, 4000), 2)) == 2
    assert a.ingest_mesh_pdu(mesh_pdu(m.OP_MIOT_STATUS + bytes([2, 3]) + b"\x10\x27", 3)) == 1
    assert a.ingest_mesh_pdu(mesh_pdu(m.OP_MIOT_EVENT + bytes([5, 1]) + b"\x01", 4)) == 1
    assert rec.props[0].value is True and rec.props[0].key.did == "mesh_lamp"
    assert (rec.props[1].key.piid, rec.props[1].value) == (2, 100)
    assert rec.props[3].value == 10000
    assert rec.events[0].eiid == 1 and rec.events[0].args == [{"raw": "01"}]
    assert a.ingest_mesh_pdu(mesh_pdu(m.OP_ONOFF_STATUS + b"\x01", 5, src=0x99)) == 0
    assert a.stats["unknown_device"] == 1


def test_mesh_via_adv_and_without_decoder(bus):
    a = BleAdapter(bus)
    Rec(bus)
    pdu = mesh_pdu(m.OP_ONOFF_STATUS + b"\x01", 1)
    assert a.ingest_mesh_pdu(pdu) == 0
    a.set_mesh(m.MeshDecoder(NET, APP, own_address=1), [MeshNode("mesh_lamp", 0x10)])
    raw = ad.build_ad_structure(0x2B, pdu) + ad.build_ad_structure(0x2A, m.build_secure_beacon(NET, 1))
    assert a.ingest_raw_adv("AA:BB:CC:DD:EE:FF", -50, raw) == 1
    assert a._mesh.iv_index == 1


def test_adapter_caps_device_cache(bus, monkeypatch):
    from unihome.ble import adapter as adapter_mod

    monkeypatch.setattr(adapter_mod, "_MAX_DEVS", 3)
    a = BleAdapter(bus, settings=BleSettings(accept_unknown_plain=True))
    for i in range(5):
        a._add(BleKeyInfo(mac=f"AA:BB:CC:DD:EE:{i:02X}", did=f"ble_d{i}", hub_did=f"hub_{i}"))
    assert len(a._devs) == 3
    assert "AA:BB:CC:DD:EE:00" not in a._devs
    assert "AA:BB:CC:DD:EE:04" in a._devs


async def test_bleak_source_stop_resets_state_on_error(bus):
    class _FailStopScanner(FakeScanner):
        async def stop(self):
            raise RuntimeError("bleak stop failed")

    a, _ = make(bus)
    src = BleakSource(a, scanner_factory=_FailStopScanner)
    await src.start()
    assert src.running is True and src._scanner is not None
    with pytest.raises(RuntimeError):
        await src.stop()
    assert src.running is False and src._scanner is None


def test_accept_v4_counter_window_wrap_and_reboot(bus):
    from collections import deque
    from unihome.ble.adapter import _REBOOT_SILENCE_S, _Dev

    a = BleAdapter(bus)
    dev = _Dev(mac=MAC, did="ble_x", model="", name="", key=KEY, hub_did="", recent=deque(maxlen=8))
    dev.auth_payloads = deque(maxlen=8)

    # Initial packet
    assert a._accept_v4_counter(dev, 100, 1000.0) is True
    assert (dev.max_cnt, dev.cnt_mask) == (100, 1)

    # Strictly increasing (small and >=64 jump)
    assert a._accept_v4_counter(dev, 105, 1001.0) is True
    assert (dev.max_cnt, dev.cnt_mask) == (105, (1 << 5) | 1)

    # Out-of-order within 64-bit window (bwd = 2 -> cnt=103) accepted once, then replay rejected
    assert a._accept_v4_counter(dev, 103, 1002.0) is True
    assert dev.cnt_mask & (1 << 2)
    assert a._accept_v4_counter(dev, 103, 1003.0) is False
    assert a._accept_v4_counter(dev, 105, 1003.0) is False  # fwd == 0

    # Jump >= 64 resets window to just the new bit
    assert a._accept_v4_counter(dev, 200, 1004.0) is True
    assert (dev.max_cnt, dev.cnt_mask) == (200, 1)
    assert a._accept_v4_counter(dev, 130, 1005.0) is False  # bwd = 70 >= 64 (outside window)

    # 32-bit wraparound: 0xFFFFFFFE -> 0 -> 2, then out-of-order 0xFFFFFFFF & 1
    dev2 = _Dev(mac=MAC, did="ble_y", model="", name="", key=KEY, hub_did="", recent=deque(maxlen=8))
    assert a._accept_v4_counter(dev2, 0xFFFFFFFE, 1000.0) is True
    assert a._accept_v4_counter(dev2, 0, 1001.0) is True
    assert a._accept_v4_counter(dev2, 2, 1002.0) is True
    assert a._accept_v4_counter(dev2, 1, 1003.0) is True  # bwd=1 in window
    assert a._accept_v4_counter(dev2, 0xFFFFFFFF, 1004.0) is True  # bwd=3 across wrap
    assert a._accept_v4_counter(dev2, 0xFFFFFFFF, 1005.0) is False  # replay across wrap rejected

    # Reboot recovery within < _REBOOT_SILENCE_S requires 2 consecutive increasing hits and clears caches
    dev.recent.append(200)
    dev.auth_payloads.append(b"old_payload")
    assert a._accept_v4_counter(dev, 0, 1010.0) is False
    assert (dev.reboot_cnt, dev.reboot_hits) == (0, 1)
    assert a._accept_v4_counter(dev, 1, 1011.0) is True
    assert (dev.max_cnt, dev.cnt_mask, dev.reboot_cnt, dev.reboot_hits) == (1, 1, None, 0)
    assert len(dev.recent) == 0 and len(dev.auth_payloads) == 0

    # Reboot recovery after >= _REBOOT_SILENCE_S resets on first packet
    assert a._accept_v4_counter(dev, 50, 1020.0) is True
    dev.recent.append(50)
    dev.auth_payloads.append(b"p50")
    assert a._accept_v4_counter(dev, 0, 1020.0 + _REBOOT_SILENCE_S) is True
    assert dev.max_cnt == 0 and len(dev.recent) == 0 and len(dev.auth_payloads) == 0


def test_accept_v4_counter_hypothesis_invariants():
    from collections import deque
    import pytest

    pytest.importorskip("hypothesis")
    from hypothesis import HealthCheck, given, settings as h_settings, strategies as st
    from unihome.ble.adapter import _Dev

    @given(st.lists(st.integers(min_value=1, max_value=200), min_size=1, max_size=40))
    @h_settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
    def _prop(counters: list[int]) -> None:
        a = BleAdapter(EventBus())
        dev = _Dev(mac=MAC, did="ble_h", model="", name="", key=KEY, hub_did="", recent=deque(maxlen=16))
        now = 1000.0
        accepted_set: set[int] = set()
        for c in counters:
            now += 1.0
            prev_max = dev.max_cnt
            ok = a._accept_v4_counter(dev, c, now)
            if ok and prev_max is not None and dev.max_cnt < prev_max:
                # Reboot reset cleared the replay history
                accepted_set = {c}
                assert a._accept_v4_counter(dev, c, now + 0.1) is False
                continue
            if c in accepted_set:
                assert ok is False
            if ok:
                assert dev.max_cnt is not None
                assert c <= dev.max_cnt
                accepted_set.add(c)
                # Immediate replay of any accepted counter must be rejected
                assert a._accept_v4_counter(dev, c, now + 0.1) is False

    _prop()


def test_adapter_and_passive_accept_bytearray_and_writable_memoryview(bus):
    from unihome.ble import bthome as bt, passive

    a, rec = make(bus)
    for idx, wrap in enumerate((bytearray, lambda b: memoryview(bytearray(b))), start=1):
        base = idx * 100
        # ingest_mibeacon
        assert a.ingest_mibeacon(wrap(enc(base + 1))) == 2
        # ingest_raw_adv & ingest_esphome_message
        raw_ad = ad.build_service_data_ad(0xFE95, enc(base + 2))
        assert a.ingest_raw_adv(MAC, -60, wrap(raw_ad)) == 2
        esph = ad.build_esphome_raw_advs([(MAC, -60, ad.build_service_data_ad(0xFE95, enc(base + 3)))])
        assert a.ingest_esphome_message(ad.ESPHOME_MSG_LE_RAW_ADVS, wrap(esph)) == 2

        # ingest_bthome with official v2 dev_info=0x40 and MAC from advertisement metadata
        bth_v2_mac = bytes([0x40, 0x00, 10 + idx, 0x02]) + struct.pack("<h", 2250)
        assert a.ingest_bthome(bt.BTHOME_V2_UUID16, wrap(bth_v2_mac), mac="AA:BB:CC:DD:EE:77") >= 1
        mac_be = bytes.fromhex(MAC.replace(":", ""))

        # passive decoders
        qp_raw = bytes([0x00, 0x01]) + mac_be[::-1] + bytes([0x01, 4]) + struct.pack("<hH", 231, 512)
        qp = passive.decode_qingping(wrap(qp_raw))
        assert qp is not None and qp.mac == MAC

        atc_raw = mac_be + struct.pack(">h", 235) + bytes([50, 90]) + struct.pack(">H", 3000) + bytes([idx])
        atc = passive.decode_atc_pvvx(wrap(atc_raw))
        assert atc is not None and atc.mac == MAC

        pvvx_raw = mac_be[::-1] + struct.pack("<hHH", 2350, 5000, 3000) + bytes([90, idx, 0])
        pvvx = passive.decode_atc_pvvx(wrap(pvvx_raw))
        assert pvvx is not None and pvvx.mac == MAC

        sb = passive.decode_switchbot(wrap(bytes([0x54, 0x00, 85, 0x05, 0x98, 0x30])), mac=MAC)
        assert sb is not None and sb.mac == MAC


def test_ingest_passive_ble_refreshes_delayed_cloud_did(bus):
    from unihome.ble.objects import Reading
    from unihome.ble.passive import PassiveBleFrame

    prov = CachedKeyProvider()
    a = BleAdapter(bus, prov, BleSettings(accept_bthome_plain=True))
    rec = Rec(bus)

    f1 = PassiveBleFrame(
        mac=MAC, brand="Qingping", model="qingping.cgpd_01", protocol="qingping",
        frame_cnt=1, readings=(Reading("temperature", 22.5),),
    )
    assert a.ingest_passive_ble(f1) == 1
    assert rec.props[-1].key.did == "ble_a4c138112233"

    # Cloud sync arrives later with real DID and model
    prov.replace([BleKeyInfo(mac=MAC, did="blt.3.real_qp", model="cgllc.sensor_ht.cgd1", name="Study")])
    f2 = PassiveBleFrame(
        mac=MAC, brand="Qingping", model="qingping.cgpd_01", protocol="qingping",
        frame_cnt=2, readings=(Reading("temperature", 23.0),),
    )
    assert a.ingest_passive_ble(f2) == 1
    assert rec.props[-1].key.did == "blt.3.real_qp"
    assert a.can_reach("blt.3.real_qp")
