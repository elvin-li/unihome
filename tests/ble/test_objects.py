import struct

from unihome.ble.objects import EVENTS, PROPS, decode_object, event_args


def props(eid, data):
    return {r.key: r.value for r in decode_object(eid, data) if r.kind == "prop"}


def test_temperature_humidity_battery_lux():
    assert props(0x1004, struct.pack("<h", -35)) == {"temperature": -3.5}
    assert props(0x1006, struct.pack("<H", 655)) == {"humidity": 65.5}
    assert props(0x100D, struct.pack("<hH", 254, 482)) == {"temperature": 25.4, "humidity": 48.2}
    assert props(0x100A, b"\x5d") == {"battery": 93}
    assert props(0x100A, b"\xff") == {"battery": 100}
    assert props(0x1007, (1234).to_bytes(3, "little")) == {"illuminance": 1234}
    assert props(0x4C01, struct.pack("<f", 23.5)) == {"temperature": 23.5}
    assert props(0x4C01, struct.pack("<f", 999.0)) == {}
    assert props(0x4C02, b"\x37") == {"humidity": 55.0}
    assert props(0x4807, struct.pack("<f", 120.5)) == {"illuminance": 120.5}


def test_plant_sensor():
    assert props(0x1008, b"\x2a") == {"soil_moisture": 42}
    assert props(0x1009, struct.pack("<H", 350)) == {"conductivity": 350}
    assert props(0x1010, struct.pack("<H", 8)) == {"formaldehyde": 0.08}


def test_binary_states():
    assert props(0x1019, b"\x00") == {"door_open": True}
    assert props(0x1019, b"\x01") == {"door_open": False, "door_left_open": False}
    assert props(0x1019, b"\x02") == {"door_open": True, "door_left_open": True}
    assert props(0x1019, b"\x03") == {}
    assert props(0x1014, b"\x01") == {"moisture_leak": True}
    assert props(0x1015, b"\x00") == {"smoke": False}
    assert props(0x1016, b"\x01") == {"gas": True}
    assert props(0x1018, b"\x01") == {"bright": True}
    assert props(0x100E, b"\x01") == {"locked": True}
    assert props(0x100E, b"\x00") == {"locked": False}


def test_motion():
    assert props(0x0003, b"\x01") == {"motion": True}
    assert props(0x000F, (100).to_bytes(3, "little")) == {"motion": True, "light_raw": 100}
    assert props(0x1017, struct.pack("<I", 120)) == {"no_motion_seconds": 120, "motion": False}
    assert props(0x1017, struct.pack("<I", 0)) == {"no_motion_seconds": 0}


def test_button_events():
    (r,) = decode_object(0x1001, bytes([0, 0, 1]))
    assert (r.kind, r.key, r.value["press"], r.spec_id) == ("event", "button", "double", (6, 1))
    assert event_args(r.value, "button") == [
        {"piid": 1, "value": 0}, {"piid": 2, "value": 0}, {"piid": 3, "value": "double"}]
    assert decode_object(0x4E0E, b"\x00")[0].value["press"] == "long"
    assert decode_object(0x4A0C, b"\x02")[0].value == {"button": 2, "value": 0, "press": "single"}
    assert decode_object(0x4E02, b"")[0].value["press"] == "double"


def test_lock_event_and_state():
    d = bytes([0x01]) + (7).to_bytes(4, "little") + (1700000000).to_bytes(4, "little")
    rs = decode_object(0x000B, d)
    ev = [r for r in rs if r.kind == "event"][0]
    assert ev.value == {"action": "lock", "method": "bluetooth",
                        "key_id": "7", "device_time": 1700000000}
    assert {r.key: r.value for r in rs if r.kind == "prop"} == {"locked": True}
    # method 1 (password), action 0 (unlock outside), admin key
    d2 = bytes([0x10]) + bytes(4) + bytes(4)
    rs2 = decode_object(0x000B, d2)
    assert rs2[0].value["action"] == "unlock_outside" and rs2[0].value["method"] == "password"
    assert rs2[0].value["key_id"] == "administrator"
    assert rs2[1].value is False
    assert decode_object(0x000B, bytes([0xAB]) + bytes(8)) == []


def test_fingerprint_and_door_alert():
    (r,) = decode_object(0x0006, bytes(4) + b"\x00")
    assert r.key == "fingerprint" and r.value["result"] == "match_successful"
    rs = decode_object(0x0007, b"\x03")
    assert [r.key for r in rs if r.kind == "event"] == ["door_alert"]


def test_malformed_and_unknown_are_ignored():
    for eid in (0x1004, 0x1006, 0x100D, 0x1007, 0x1017, 0x000B, 0x1001, 0x4C01):
        assert decode_object(eid, b"\x01") == []
    assert decode_object(0x7777, b"\x01\x02") == []
    assert decode_object(0x1004, b"") == []


def test_spec_table_is_consistent():
    assert len(set(PROPS.values())) == len(PROPS)
    assert len(set(EVENTS.values())) == len(EVENTS)


def test_2026_mibeacon_radar_co2_and_button_presses():
    # Multi-zone occupancy radar (0x484E) -> motion + zones mask + distance
    r_occ = props(0x484E, b"\x04")  # bit 2 -> zone 3 -> 2.25m
    assert r_occ == {"motion": True, "occupancy_zones_mask": 4, "occupancy_distance_m": 2.25}
    assert props(0x484E, b"\x00") == {"motion": False, "occupancy_zones_mask": 0}
    # Close-range occupancy (0x5413)
    assert props(0x5413, b"\x01") == {"occupancy_close_range": True}
    assert props(0x5413, b"\x00") == {"occupancy_close_range": False}
    # CO2 ppm (0x4C1D)
    assert props(0x4C1D, struct.pack("<H", 850)) == {"co2": 850}
    assert props(0x4C1D, struct.pack("<H", 50)) == {}
    # Extended button presses (rotate=4, hold=5)
    assert decode_object(0x1001, bytes([1, 2, 4]))[0].value["press"] == "rotate"
    assert decode_object(0x1001, bytes([1, 0, 5]))[0].value["press"] == "hold"
