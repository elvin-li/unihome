"""Regression tests for upstream banto6/haier v1.5.0 features absorbed into UniHome."""

from __future__ import annotations

import struct
from typing import Any
from unittest.mock import AsyncMock

import pytest

from unihome.platforms.haier.codecs import (
    decode_casarte645_status,
    decode_compact12_ac_status,
    decode_kfr35g_laa81u1_status,
    decode_model_epp_status,
    encode_compact12_ac_group_payload,
    encode_kfr35g_laa81u1_group_payload,
)
from unihome.core.bus import EventBus
from unihome.core.types import PropKey
from unihome.platforms.haier.profiles import (
    encode_cloud_value,
    profile_from_digital_model,
)
from unihome.platforms.haier.transport import HaierLanConfig, HaierLanTransport


def _ac_digital_model_string_bool() -> list[dict[str, Any]]:
    return [
        {
            "name": "onOffStatus",
            "desc": "开关机",
            "readable": True,
            "writable": True,
            "valueRange": {
                "type": "LIST",
                "dataList": [
                    {"data": "true", "desc": "开"},
                    {"data": "false", "desc": "关"},
                ],
            },
        },
        {
            "name": "operationMode",
            "desc": "运行模式",
            "readable": True,
            "writable": True,
            "valueRange": {
                "type": "LIST",
                "dataList": [
                    {"data": 0, "desc": "自动"},
                    {"data": 1, "desc": "制冷"},
                    {"data": 4, "desc": "制热"},
                ],
            },
        },
        {
            "name": "windSpeed",
            "desc": "风速",
            "readable": True,
            "writable": True,
            "valueRange": {
                "type": "LIST",
                "dataList": [
                    {"data": "1", "desc": "高风"},
                    {"data": "2", "desc": "中风"},
                    {"data": "3", "desc": "低风"},
                ],
            },
        },
        {
            "name": "targetTemperature",
            "desc": "目标温度",
            "readable": True,
            "writable": True,
            "valueRange": {
                "type": "STEP",
                "dataStep": {
                    "minValue": "16",
                    "maxValue": "30",
                    "step": "1",
                    "dataType": "Integer",
                },
            },
        },
        {
            "name": "indoorTemperature",
            "desc": "室内温度",
            "readable": True,
            "writable": False,
            "valueRange": {
                "type": "STEP",
                "dataStep": {
                    "minValue": "0",
                    "maxValue": "50",
                    "step": "0.5",
                    "dataType": "Double",
                },
            },
        },
        {
            "name": "ecoMode",
            "desc": "节能",
            "readable": True,
            "writable": True,
            "valueRange": {"type": "BOOLEAN"},
        },
    ]


def test_wire_type_inference_and_cloud_encoding() -> None:
    prof = profile_from_digital_model(
        "KFR-35G/TEST", "海尔空调", _ac_digital_model_string_bool()
    )
    by_cloud = {a.cloud_key: a for a in prof.attrs}

    assert by_cloud["onOffStatus"].wire_type == "bool_string"
    assert encode_cloud_value(by_cloud["onOffStatus"], True) == "true"
    assert encode_cloud_value(by_cloud["onOffStatus"], False) == "false"

    assert by_cloud["operationMode"].wire_type == "int"
    assert encode_cloud_value(by_cloud["operationMode"], "cool") == 1
    assert isinstance(encode_cloud_value(by_cloud["operationMode"], "cool"), int)

    assert by_cloud["windSpeed"].wire_type == "int_string"
    assert encode_cloud_value(by_cloud["windSpeed"], "高风") == "1"
    assert isinstance(encode_cloud_value(by_cloud["windSpeed"], "高风"), str)

    assert by_cloud["targetTemperature"].wire_type == "int"
    assert encode_cloud_value(by_cloud["targetTemperature"], 26.0) == 26
    assert isinstance(encode_cloud_value(by_cloud["targetTemperature"], 26.0), int)

    assert by_cloud["ecoMode"].wire_type == "bool"
    assert encode_cloud_value(by_cloud["ecoMode"], True) is True


@pytest.mark.asyncio
async def test_cloud_mode_write_merges_power_on_when_off() -> None:
    prof = profile_from_digital_model(
        "KFR-35G/TEST", "海尔空调", _ac_digital_model_string_bool()
    )
    tr = HaierLanTransport(
        EventBus(),
        [HaierLanConfig(host="127.0.0.1", mac="001122334455", model="KFR-35G/TEST")],
    )
    did = "haier:001122334455"
    dev = tr._devs[did]
    tr._profiles[did] = prof
    dev.attrs["on_off_status"] = False
    cloud = AsyncMock()
    cloud.connected = True
    cloud.send_command = AsyncMock(return_value=True)
    tr._cloud_ws = cloud

    mode_idx, mode_spec = next(
        (idx, a) for idx, a in enumerate(prof.attrs, 1) if a.cloud_key == "operationMode"
    )
    await tr._send_cloud_prop_locked(dev, PropKey(did, 2, mode_idx), mode_spec, "cool", "001122334455")

    cloud.send_command.assert_awaited_once()
    args, _kwargs = cloud.send_command.call_args
    assert args[0] == "001122334455"
    assert args[1] == {"onOffStatus": "true", "operationMode": 1}
    assert dev.attrs["on_off_status"] is True


def test_casarte645_status_codec() -> None:
    raw = bytearray(54)
    raw[0] = 43  # 43 - 38 = 5°C fridge
    raw[1] = 20  # 20 - 38 = -18°C freezer
    raw[2] = 38  # 38 - 38 = 0°C vt_room
    raw[6] = 5
    raw[7] = 10
    raw[8] = 20
    raw[9] = 33
    raw[13] = 0x0A  # quick_freezing + intelligence
    raw[14] = 0x80  # human_sensing_result = "1"
    raw[15] = 0x45  # fridge door + vt door + human sensing
    raw[18] = 0x10  # travel_mode
    decoded = decode_casarte645_status(0x06, b"\x6d\x01", bytes(raw))
    assert decoded is not None
    assert decoded["refrigerator_temperature_c"] == 5.0
    assert decoded["freezer_temperature_c"] == -18.0
    assert decoded["vt_room_temperature"] == 0.0
    assert decoded["refrigerator_door_status"] is True
    assert decoded["freezer_door_status"] is False
    assert decoded["vt_room_door_status"] is True
    assert decoded["quick_freezing_mode"] is True
    assert decoded["intelligence_mode"] is True
    assert decoded["travel_mode"] is True
    assert decoded["human_sensing_result"] == "1"

    via_dispatch = decode_model_epp_status("BCD-645WGCTDM7Y9U1", 0x06, b"\x6d\x01", bytes(raw))
    assert via_dispatch == decoded


def test_compact12_ac_status_and_group_write_roundtrip() -> None:
    words = [0] * 12
    words[0] = 25  # indoor 25°C
    words[5] = 1  # cool
    words[6] = 2  # low fan
    words[7] = 0x0001  # vertical swing on
    words[8] = 0x0001  # power on
    words[9] = 0x0002  # rapid_mode on, screen_display on (bit5=0)
    words[10] = 55 << 8  # target humidity 55%
    words[11] = 26 - 16  # target 26°C
    baseline = struct.pack(">12H", *words)

    decoded = decode_compact12_ac_status(0x06, b"\x6d\x01", baseline)
    assert decoded is not None
    assert decoded["power"] is True
    assert decoded["mode"] == "cool"
    assert decoded["fan_speed"] == "low"
    assert decoded["current_temp"] == 25.0
    assert decoded["target_temp"] == 26.0
    assert decoded["vertical_swing"] is True
    assert decoded["horizontal_swing"] is False
    assert decoded["rapid_mode"] is True
    assert decoded["screen_display_status"] is True
    assert decoded["target_humidity"] == 55.0

    updated = encode_compact12_ac_group_payload(
        {"mode": "heat", "target_temp": 22, "fan_speed": "high", "horizontal_swing": True},
        baseline,
    )
    decoded2 = decode_compact12_ac_status(0x02, b"\x6d\x5f", updated)
    assert decoded2 is not None
    assert decoded2["mode"] == "heat"
    assert decoded2["target_temp"] == 22.0
    assert decoded2["fan_speed"] == "high"
    assert decoded2["horizontal_swing"] is True
    assert decoded2["power"] is True

    via_dispatch = decode_model_epp_status("KFR-35G/XAB13TU1", 0x06, b"\x6d\x01", baseline)
    assert via_dispatch == decoded


def test_kfr35g_laa81u1_status_and_dac_write_roundtrip() -> None:
    words = [0] * 34
    words[19] = (50 & 0xFF) << 8  # word 20: target_temp = 50 * 0.5 = 25.0°C
    words[20] = (1 << 13) | (4 << 8)  # word 21: cool (1), wind_speed_l = medium (4)
    words[21] = 0x0001 | 0x0008  # word 22: power + rapid_mode
    words[22] = (20 & 0xFF) << 8  # word 23: target_humidity = 20 + 30 = 50%
    words[25] = 2 << 8  # word 26: fan_speed = high (2)
    words[32] = (48 << 8) | 60  # word 33: current_temp = 24.0°C, indoor_humidity = 60%
    words[33] = (90 & 0xFF) << 8  # word 34: outdoor_temperature = 90 - 64 = 26.0°C
    status = struct.pack(">34H", *words)

    decoded = decode_kfr35g_laa81u1_status(0x06, b"\x6d\x01", status)
    assert decoded is not None
    assert decoded["target_temp"] == 25.0
    assert decoded["mode"] == "cool"
    assert decoded["wind_speed_l"] == "medium"
    assert decoded["power"] is True
    assert decoded["rapid_mode"] is True
    assert decoded["target_humidity"] == 50.0
    assert decoded["fan_speed"] == "high"
    assert decoded["current_temp"] == 24.0
    assert decoded["indoor_humidity"] == 60.0
    assert decoded["outdoor_temperature"] == 26.0

    dac = encode_kfr35g_laa81u1_group_payload(
        {"target_temp": 27.5, "mode": "heat", "power": False, "fan_speed": "low"},
        status,
    )
    assert len(dac) == 26
    patched = bytearray(status)
    patched[38 : 38 + 26] = dac
    decoded2 = decode_kfr35g_laa81u1_status(0x06, b"\x6d\x01", bytes(patched))
    assert decoded2 is not None
    assert decoded2["target_temp"] == 27.5
    assert decoded2["mode"] == "heat"
    assert decoded2["power"] is False
    assert decoded2["fan_speed"] == "low"

    via_dispatch = decode_model_epp_status("KFR-35G/LAA81U1", 0x06, b"\x6d\x01", status)
    assert via_dispatch == decoded


def test_model_epp_command_dispatch_and_frame_encoding() -> None:
    from unihome.platforms.haier.codecs import encode_model_epp_command, supports_model_epp_write
    from unihome.platforms.haier.uss import _encode_command_for_target, _epp_frame_parts

    assert supports_model_epp_write("KFR-35G/XAB13TU1", "target_temp") is True
    assert supports_model_epp_write("KFR-35G/XAB13TU1", "unknown_attr") is False
    assert supports_model_epp_write("KFR-35G/LAA81U1", "mode") is True
    assert supports_model_epp_write("BCD-645WGCTDM7Y9U1", "power") is False

    c12_words = [0] * 12
    c12_words[0] = 24
    c12_words[11] = 25 - 16
    c12_base = struct.pack(">12H", *c12_words)
    res = encode_model_epp_command("KFR-35G/XAB13TU1", {"target_temp": 21}, c12_base)
    assert res is not None and res[0] == b"\x4d\x5f" and len(res[1]) == 24
    frame = _encode_command_for_target("target_temp", 21, model="KFR-35G/XAB13TU1", baseline=c12_base)
    parts = _epp_frame_parts(frame)
    assert parts is not None and parts[0] == 0x01 and parts[1] == b"\x4d\x5f" and len(parts[2]) == 24

    laa_words = [0] * 34
    laa_base = struct.pack(">34H", *laa_words)
    frame2 = _encode_command_for_target("mode", "cool", model="KFR-35G/LAA81U1", baseline=laa_base)
    parts2 = _epp_frame_parts(frame2)
    assert parts2 is not None and parts2[0] == 0x01 and parts2[1] == b"\x60\x01" and len(parts2[2]) == 26


@pytest.mark.asyncio
async def test_compact12_ac_routes_local_uss_write_without_cloud() -> None:
    prof = profile_from_digital_model(
        "KFR-35G/XAB13TU1", "海尔空调", _ac_digital_model_string_bool()
    )
    tr = HaierLanTransport(
        EventBus(),
        [HaierLanConfig(host="192.0.2.50", mac="001122334455", key="00" * 16, model="KFR-35G/XAB13TU1")],
    )
    did = "haier:001122334455"
    dev = tr._devs[did]
    tr._profiles[did] = prof
    tr._started = True

    sess = AsyncMock()
    sess.connected = True
    sess.has_raw_baseline = True
    sess.last_rtt_ms = 5.0
    sess.send_command = AsyncMock(return_value={"target_temp": 23.0})
    dev.session = sess
    tr._cloud_ws = None

    temp_idx = next(idx for idx, a in enumerate(prof.attrs, 1) if a.key == "target_temperature")
    out = await tr.set_props([(PropKey(did, 2, temp_idx), 23.0)])
    assert out[0].value == 23.0
    sess.send_command.assert_awaited_once_with("target_temperature", 23.0, timeout=dev.cfg.timeout)
