"""Tests for LHPA200 true hardware modes, dual_heater_lock guard/watchdog/persistence, and all Haier appliance categories."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import struct
import sys
import time
from types import SimpleNamespace
from typing import Any

import aiohttp
from aiohttp import web
import pytest

_STUBS = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
if _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

from custom_components.unihome.climate import UniHomeClimate  # noqa: E402
from custom_components.unihome.core.stack_adapter import (  # noqa: E402
    make_providers,
    to_stack_options,
)
from custom_components.unihome.cover import UniHomeCover  # noqa: E402
from custom_components.unihome.water_heater import UniHomeWaterHeater  # noqa: E402
from homeassistant.components.climate import HVACMode  # noqa: E402
from homeassistant.components.cover import CoverEntityFeature  # noqa: E402
from unihome.core.bus import DEVICES, PROP, EventBus  # noqa: E402
from unihome.core.entities import Platform, build_entities  # noqa: E402
from unihome.core.spec import parse_spec  # noqa: E402
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue  # noqa: E402
from unihome.platforms.haier import HaierPlatform  # noqa: E402
from unihome.platforms.haier.cloud import HaierCloudClient, HaierCredentials  # noqa: E402
from unihome.platforms.haier.profiles import (  # noqa: E402
    HAIER_PROFILES,
    LHPA200_PROFILE,
    HaierAttrSpec,
    HaierProfile,
    decode_cloud_value,
    encode_cloud_value,
    profile_descriptors,
    profile_from_digital_model,
    profile_spec_doc,
)
from unihome.platforms.haier.transport import (  # noqa: E402
    HaierLanConfig,
    HaierLanTransport,
)
from unihome.platforms.haier.uss import (  # noqa: E402
    EPP_CMD_GET_ALL,
    EPP_FRAME_TYPE_CTRL,
    FLAG_BIZ_ENCRYPTED,
    INFO_BIZ,
    INFO_HELLO_DONE,
    INFO_HELLO_DONE_RESP,
    INFO_HELLO_RESP,
    TYPE_BYTE_V2,
    biz_decrypt,
    biz_encrypt,
    build_epp_frame,
    decode_lhpa200_status,
    decode_uss,
    encode_lhpa200_command,
    encode_uss,
)

_TEST_KEY = "00112233445566778899aabbccddeeff"


def _make_6d01_blob(*, dual_heater: bool = False) -> bytes:
    w23 = 0x0043 if dual_heater else 0x0003
    words = (
        "3114"
        + "021e"
        + "0003"
        + "03e8"
        + "0000"
        + "0000"
        + "0000"
        + "0800"
        + "1914"
        + "0019"
        + "0000" * 8
        + "4bc5"
        + "00002279"
        + "0000"
        + f"{w23:04x}"
        + "0000"
    )
    prefix = "00002715000000004e56010000030200000401" + "00" * 59 + "003d"
    epp_hdr = "ffff3a000000000000066d01"
    return bytes.fromhex(prefix + epp_hdr + words + "41")


class _StubRuntime:
    def __init__(self, spec_obj: Any) -> None:
        self._spec = spec_obj
        self._values: dict[tuple[int, int], Any] = {}
        self.hub = SimpleNamespace(spec_for=lambda _did: spec_obj)

    def value(self, _did: str, siid: int, piid: int) -> Any:
        return self._values.get((siid, piid))

    def value_list(self, _did: str, siid: int, piid: int) -> list[tuple[Any, str]]:
        svc = self._spec.services.get(siid)
        prop = svc.properties.get(piid) if svc is not None else None
        if prop is None:
            return []
        return [(i.value, i.description) for i in prop.value_list]

    def display(self, _uid: str, _plat: str) -> dict[str, Any]:
        return {}

    def device_info(self, info: Any) -> dict[str, Any]:
        return {"identifiers": {("unihome", info.did)}, "name": info.name}

    def subscribe(self, *_a: Any, **_kw: Any):
        return lambda: None


async def _wait_until(pred: Any, *, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() >= deadline:
            raise TimeoutError("condition not met before timeout")
        await asyncio.sleep(0.01)


def test_lhpa200_true_hardware_modes_and_water_heater_entity() -> None:
    mode_spec = next(a for a in LHPA200_PROFILE.attrs if a.key == "mode")
    assert mode_spec.options == ("heat_pump", "dual_heat")
    assert mode_spec.cloud_key == "dualHeaterMode"
    assert mode_spec.writable is True
    assert decode_cloud_value(mode_spec, False) == "heat_pump"
    assert decode_cloud_value(mode_spec, "false") == "heat_pump"
    assert decode_cloud_value(mode_spec, True) == "dual_heat"
    assert decode_cloud_value(mode_spec, "true") == "dual_heat"
    assert encode_cloud_value(mode_spec, "heat_pump") is False
    assert encode_cloud_value(mode_spec, "dual_heat") is True
    assert encode_cloud_value(mode_spec, "fast_heat") is True
    assert encode_cloud_value(mode_spec, "smart") is False

    # Hardware status derives mode directly from w23 bit 6 (dual_heater).
    st_hp = decode_lhpa200_status(_make_6d01_blob(dual_heater=False))
    st_dh = decode_lhpa200_status(_make_6d01_blob(dual_heater=True))
    assert st_hp is not None and st_hp["dual_heater"] is False and st_hp["mode"] == "heat_pump"
    assert st_dh is not None and st_dh["dual_heater"] is True and st_dh["mode"] == "dual_heat"

    # Mode encoding maps heat-pump aliases to 5D05 0000 and dual-heat aliases to 5D05 0001.
    for m in ("heat_pump", "normal", "eco", "smart"):
        assert encode_lhpa200_command("mode", m) == build_epp_frame(0x01, b"\x5d\x05", b"\x00\x00")
    for m in ("dual_heat", "fast_heat", "performance"):
        assert encode_lhpa200_command("mode", m) == build_epp_frame(0x01, b"\x5d\x05", b"\x00\x01")

    # Spec and HA WaterHeaterEntity expose ["off", "heat_pump", "dual_heat"].
    doc = profile_spec_doc("LHPA200-1.0HU1")
    spec = parse_spec(doc)
    descs = build_entities(spec, "LHPA200-1.0HU1", hide_non_standard=False)
    wh_desc = next(d for d in descs if d.platform is Platform.WATER_HEATER)
    lock_desc = next(
        d
        for d in descs
        if d.platform is Platform.SWITCH and d.props["value"].piid == 32
    )
    assert lock_desc.name.endswith("锁定禁止双源速热")

    rt = _StubRuntime(spec)
    info = DeviceInfo(did="haier:04E229A94F38", model="LHPA200-1.0HU1", name="HPWH")
    wh = UniHomeWaterHeater(rt, info, wh_desc)
    assert wh.operation_list == ["off", "heat_pump", "dual_heat"]


async def _start_lhpa200_uss_server(*, initial_dual_heater: bool = False):
    words = bytearray(_make_6d01_blob(dual_heater=initial_dual_heater)[92:-1])
    commands: list[tuple[bytes, int]] = []
    server_writers: list[asyncio.StreamWriter] = []

    def make_status_blob(frame_type: int = 0x02) -> bytes:
        epp = build_epp_frame(frame_type, b"\x6d\x01", bytes(words))
        prefix = bytes.fromhex("00002715000000004e56010000030200000401" + "00" * 59)
        return prefix + struct.pack(">H", len(epp)) + epp

    async def push_dual_heater(on: bool) -> None:
        if on:
            words[45] |= 1 << 6
        else:
            words[45] &= ~(1 << 6)
        ct = biz_encrypt(1, make_status_blob(0x06), _TEST_KEY)
        pkt = encode_uss(INFO_BIZ, 0, ct, type_byte=TYPE_BYTE_V2, flag=FLAG_BIZ_ENCRYPTED, session=4321)
        for w in list(server_writers):
            w.write(pkt)
            await w.drain()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        server_writers.append(writer)
        buf = bytearray()
        sess = 4321
        biz_sn = 784
        try:
            while True:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                while buf:
                    try:
                        msg, consumed = decode_uss(bytes(buf))
                    except Exception:
                        break
                    del buf[:consumed]
                    if msg.info_type == 0:
                        writer.write(
                            encode_uss(INFO_HELLO_RESP, msg.sn, struct.pack(">II", 1, 5132), type_byte=TYPE_BYTE_V2, session=sess)
                        )
                        await writer.drain()
                    elif msg.info_type == INFO_HELLO_DONE:
                        done_ct = biz_encrypt(1, struct.pack(">I", biz_sn), _TEST_KEY)
                        writer.write(
                            encode_uss(INFO_HELLO_DONE_RESP, msg.sn, done_ct, type_byte=TYPE_BYTE_V2, session=sess)
                        )
                        await writer.drain()
                    elif msg.info_type == INFO_BIZ:
                        _, body = biz_decrypt(msg.payload, _TEST_KEY)
                        at = body.find(b"\xff\xff")
                        ft = body[at + 9]
                        cmd = body[at + 10 : at + 12]
                        arg = struct.unpack_from(">H", body, at + 12)[0] if len(body) >= at + 15 else 0
                        if cmd != EPP_CMD_GET_ALL:
                            commands.append((cmd, arg))
                        if ft == EPP_FRAME_TYPE_CTRL and cmd == b"\x5d\x05":
                            if arg:
                                words[45] |= 1 << 6
                            else:
                                words[45] &= ~(1 << 6)
                        ct = biz_encrypt(1, make_status_blob(0x02), _TEST_KEY)
                        writer.write(
                            encode_uss(INFO_BIZ, 0, ct, type_byte=TYPE_BYTE_V2, flag=FLAG_BIZ_ENCRYPTED, session=sess)
                        )
                        await writer.drain()
        finally:
            if writer in server_writers:
                server_writers.remove(writer)
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1], commands, push_dual_heater


@pytest.mark.asyncio
async def test_dual_heater_lock_outbound_guard_inbound_watchdog_and_sync() -> None:
    server, port, commands, push_dual_heater = await _start_lhpa200_uss_server(initial_dual_heater=True)
    did = "haier:04E229A94F38"
    now_t = [100.0]
    persisted: list[tuple[str, Any]] = []
    bus = EventBus()
    published: list[PropValue] = []
    bus.subscribe(PROP, lambda pv: published.append(pv))

    cfg = HaierLanConfig(
        host="127.0.0.1",
        port=port,
        mac="04E229A94F38",
        key=_TEST_KEY,
        protocol="uss",
        dual_heater_lock=False,
    )
    tr = HaierLanTransport(
        bus,
        [cfg],
        persist=lambda k, v: persisted.append((k, v)),
        clock=lambda: now_t[0],
    )
    try:
        await tr.start()
        dev = tr._devs[did]
        await _wait_until(lambda: dev.attrs.get("dual_heater") is True)
        assert dev.attrs["mode"] == "dual_heat"

        # 1. Turning dual_heater_lock ON while dual_heater is True immediately sends dual_heater=False.
        commands.clear()
        published.clear()
        await tr.set_props([PropValue(PropKey(did, 2, 32), True)])
        assert dev.cfg.dual_heater_lock is True
        assert dev.attrs["dual_heater_lock"] is True
        assert dev.attrs["dual_heater"] is False
        assert dev.attrs["mode"] == "heat_pump"
        assert (b"\x5d\x05", 0) in commands
        assert persisted[-1] == ("haier_locks", {did: True})
        assert any(pv.key == PropKey(did, 2, 12) and pv.value is False for pv in published)
        assert any(pv.key == PropKey(did, 2, 2) and pv.value == "heat_pump" for pv in published)

        # 2. Outbound guard coerces dual_heater=True and mode="dual_heat" without sending 5D05 0001.
        commands.clear()
        published.clear()
        res_sw = await tr.set_props([PropValue(PropKey(did, 2, 12), True)])
        res_mode = await tr.set_props([PropValue(PropKey(did, 2, 2), "dual_heat")])
        assert res_sw[0].value is False
        assert res_mode[0].value == "heat_pump"
        assert (b"\x5d\x05", 1) not in commands
        assert dev.attrs["dual_heater"] is False
        assert dev.attrs["mode"] == "heat_pump"
        assert any(pv.key == PropKey(did, 2, 12) and pv.value is False for pv in published)
        assert any(pv.key == PropKey(did, 2, 2) and pv.value == "heat_pump" for pv in published)

        # 3. Inbound real-time watchdog reverses panel tap (dual_heater=True) and debounces within 5s.
        commands.clear()
        await push_dual_heater(True)
        await _wait_until(lambda: (b"\x5d\x05", 0) in commands)
        assert dev.attrs["dual_heater"] is False
        assert dev.attrs["mode"] == "heat_pump"

        # Within 5s window (now + 2s), another inbound push is debounced.
        commands.clear()
        now_t[0] += 2.0
        await push_dual_heater(True)
        await asyncio.sleep(0.05)
        assert commands == []

        # After >=5s window (now + 5s), inbound push triggers corrective write again.
        now_t[0] += 5.0
        await push_dual_heater(True)
        await _wait_until(lambda: (b"\x5d\x05", 0) in commands)
        assert dev.attrs["dual_heater"] is False

        # 4. Turning dual_heater_lock OFF allows mode="dual_heat" and syncs dual_heater=True.
        commands.clear()
        await tr.set_props([PropValue(PropKey(did, 2, 32), False)])
        assert persisted[-1] == ("haier_locks", {did: False})
        res_on = await tr.set_props([PropValue(PropKey(did, 2, 2), "dual_heat")])
        assert res_on[0].value == "dual_heat"
        assert (b"\x5d\x05", 1) in commands
        assert dev.attrs["dual_heater"] is True
        assert dev.attrs["mode"] == "dual_heat"
    finally:
        await tr.stop()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_dual_heater_lock_cloud_wss_watchdog_and_ha_persistence() -> None:
    # 1. Test stack_adapter persistence & reload wiring for haier_locks.
    did1 = "haier:04E229A94F38"
    did2 = "haier:AABBCCDDEEFF"
    updated_opts: list[dict[str, Any]] = []
    rt = SimpleNamespace(applied_options={})
    entry = SimpleNamespace(
        entry_id="e1",
        options={
            "haier": {
                "enabled": True,
                "devices": [
                    {"host": "192.0.2.10", "mac": "04E229A94F38", "model": "LHPA200-1.0HU1"},
                    {"host": "192.0.2.11", "mac": "AABBCCDDEEFF", "model": "LHPA200-1.0HU1"},
                ],
            },
            "haier_locks": {did2: True},
        },
        runtime_data=rt,
    )
    hass_obj = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(
            async_update_entry=lambda ent, options=None: (
                setattr(ent, "options", dict(options or {})),
                updated_opts.append(dict(options or {})),
            )
        ),
    )
    providers = make_providers(account=None, options=entry.options, spec_loader=None, hass=hass_obj, entry=entry)
    assert callable(providers.persist)
    providers.persist("haier_locks", {did1: True})
    assert entry.options["haier_locks"] == {did2: True, did1: True}
    assert rt.applied_options["haier_locks"] == {did2: True, did1: True}

    stack_opts = to_stack_options(entry.options)
    lan_cfgs = stack_opts["platforms"]["haier"]["transports"]["lan"]
    assert lan_cfgs[0]["dual_heater_lock"] is True
    assert lan_cfgs[1]["dual_heater_lock"] is True

    plat = HaierPlatform()
    bus = EventBus()
    built_tr = plat._make_lan(bus, lan_cfgs[0], providers)
    assert isinstance(built_tr, HaierLanTransport)
    assert built_tr._devs[did1].cfg.dual_heater_lock is True
    assert built_tr._devs[did1].attrs["dual_heater_lock"] is True

    # 2. Test Cloud WSS inbound watchdog when LAN is absent.
    sent_cloud: list[tuple[str, dict[str, Any]]] = []

    class _FakeCloudWs:
        connected = True

        async def send_command(self, cloud_did: str, cmd_args: dict[str, Any]) -> bool:
            sent_cloud.append((cloud_did, dict(cmd_args)))
            return True

    now_t = [500.0]
    tr = HaierLanTransport(
        bus,
        [HaierLanConfig(host="192.0.2.10", mac="04E229A94F38", key="", dual_heater_lock=True)],
        clock=lambda: now_t[0],
    )
    tr._started = True
    tr._cloud_ws = _FakeCloudWs()
    tr._on_cloud_attrs("04E229A94F38", {"dualHeaterMode": "true"})
    await _wait_until(lambda: ("04E229A94F38", {"dualHeaterMode": False}) in sent_cloud)
    assert tr._devs[did1].attrs["dual_heater"] is False
    assert tr._devs[did1].attrs["mode"] == "heat_pump"
    await tr.stop()


def test_all_appliance_category_urns_and_digital_model_detection() -> None:
    expected_urns = {
        "water_heater": ("water-heater", "0000A02A", "0000783E"),
        "climate": ("air-conditioner", "0000A004", "00007818"),
        "cover": ("curtain", "0000A00C", "00007810"),
        "washer": ("washer", "0000A01F", "00007833"),
        "dryer": ("dryer", "0000A020", "00007834"),
        "fridge": ("fridge", "0000A00F", "00007819"),
        "humidifier": ("humidifier", "0000A00E", "00007816"),
        "fan": ("fan", "0000A005", "00007815"),
        "air_purifier": ("air-purifier", "0000A007", "0000781D"),
        "dishwasher": ("dishwasher", "0000A034", "0000784D"),
        "range_hood": ("hood", "0000A01B", "0000782B"),
    }
    for cat, (dev_n, dev_c, svc_c) in expected_urns.items():
        prof = HaierProfile(
            model=f"MODEL-{cat.upper()}",
            title=cat,
            category=cat,
            attrs=(HaierAttrSpec("power", "电源", "switch", writable=True),),
        )
        doc = profile_spec_doc(prof)
        assert f"urn:miot-spec-v2:device:{dev_n}:{dev_c}:haier-" in doc["type"]
        assert f"urn:miot-spec-v2:service:{dev_n}:{svc_c}:haier-" in doc["services"][1]["type"]

    # 1. Air Conditioner -> climate entity + switches.
    ac_raw = [
        {"name": "onOffStatus", "desc": "开关", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        {"name": "operationMode", "desc": "运行模式", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "0", "desc": "智能"}, {"data": "1", "desc": "制冷"}, {"data": "2", "desc": "除湿"}, {"data": "4", "desc": "制热"}, {"data": "6", "desc": "送风"}]}},
        {"name": "targetTemperature", "desc": "目标温度", "readable": True, "writable": True, "valueRange": {"type": "STEP", "dataStep": {"minValue": 16, "maxValue": 30, "step": 1, "dataType": "int"}}},
        {"name": "indoorTemperature", "desc": "室内温度", "readable": True, "writable": False, "valueRange": {"type": "STEP", "dataStep": {"minValue": -20, "maxValue": 50, "step": 0.5, "dataType": "float"}}},
        {"name": "windSpeed", "desc": "风速", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "1", "desc": "低风"}, {"data": "2", "desc": "中风"}, {"data": "3", "desc": "高风"}, {"data": "5", "desc": "自动"}]}},
        {"name": "windDirectionVertical", "desc": "上下摆风", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "0", "desc": "关闭"}, {"data": "1", "desc": "上下摆风"}]}},
        {"name": "windDirectionHorizontal", "desc": "左右摆风", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "0", "desc": "关闭"}, {"data": "1", "desc": "左右摆风"}]}},
        {"name": "ecoMode", "desc": "ECO节能", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        {"name": "sleepMode", "desc": "睡眠模式", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        {"name": "electricHeatingStatus", "desc": "电辅热", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        {"name": "healthMode", "desc": "健康模式", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        {"name": "selfCleaningStatus", "desc": "自清洁", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        {"name": "muteStatus", "desc": "静音", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
    ]
    ac_prof = profile_from_digital_model("KFR-35GW", "客厅空调", ac_raw)
    assert ac_prof.category == "climate"
    ac_spec = parse_spec(profile_spec_doc(ac_prof))
    ac_ents = build_entities(ac_spec, ac_prof.model, hide_non_standard=False)
    ac_primary = next(e for e in ac_ents if e.platform is Platform.CLIMATE)
    ac_rt = _StubRuntime(ac_spec)
    ac_ent = UniHomeClimate(ac_rt, DeviceInfo(did="haier:ac1", model=ac_prof.model, name="AC"), ac_primary)
    assert set(ac_ent.hvac_modes) == {
        HVACMode.OFF, HVACMode.AUTO, HVACMode.COOL, HVACMode.DRY, HVACMode.HEAT, HVACMode.FAN_ONLY,
    }
    assert ac_ent.fan_modes == ["低风", "中风", "高风", "自动"]
    assert ac_ent.swing_modes == ["关闭", "上下摆风"]
    switch_names = {e.name for e in ac_ents if e.platform is Platform.SWITCH}
    assert all(any(w in n for n in switch_names) for w in ("ECO", "睡眠", "电辅热", "健康", "自清洁", "静音"))

    # 2. Gas Water Heater -> water_heater + gas sensor.
    gas_raw = [
        {"name": "onOffStatus", "desc": "电源", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        {"name": "outWaterTemp", "desc": "出水温度", "readable": True, "writable": False, "valueRange": {"type": "STEP", "dataStep": {"minValue": 0, "maxValue": 99, "step": 1, "dataType": "int"}}},
        {"name": "targetTemp", "desc": "目标温度", "readable": True, "writable": True, "valueRange": {"type": "STEP", "dataStep": {"minValue": 35, "maxValue": 65, "step": 1, "dataType": "int"}}},
        {"name": "totalUseGasL", "desc": "累计用气量", "readable": True, "writable": False, "valueRange": {"type": "STEP", "dataStep": {"minValue": 0, "maxValue": 999999, "step": 1, "dataType": "int"}}},
    ]
    gas_prof = profile_from_digital_model("JSQ31-16", "燃气热水器", gas_raw)
    assert gas_prof.category == "water_heater"
    gas_attr = next(a for a in gas_prof.attrs if a.key == "total_use_gas_l")
    assert (gas_attr.unit, gas_attr.device_class) == ("L", "gas")
    gas_ents = build_entities(parse_spec(profile_spec_doc(gas_prof)), gas_prof.model, hide_non_standard=False)
    assert any(e.platform is Platform.WATER_HEATER for e in gas_ents)

    # 3. Electric Storage Water Heater -> water_heater + scourTargetTemp.
    elec_raw = [
        {"name": "onOffStatus", "desc": "电源", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        {"name": "targetTemperature", "desc": "目标温度", "readable": True, "writable": True, "valueRange": {"type": "STEP", "dataStep": {"minValue": 35, "maxValue": 75, "step": 1, "dataType": "int"}}},
        {"name": "currentTemperature", "desc": "当前水温", "readable": True, "writable": False, "valueRange": {"type": "STEP", "dataStep": {"minValue": 0, "maxValue": 99, "step": 1, "dataType": "int"}}},
        {"name": "heatingMode", "desc": "加热模式", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "1", "desc": "半胆速热"}, {"data": "2", "desc": "整胆速热"}]}},
        {"name": "scourTargetTemp", "desc": "抑菌目标温度", "readable": True, "writable": True, "valueRange": {"type": "STEP", "dataStep": {"minValue": 65, "maxValue": 80, "step": 1, "dataType": "int"}}},
    ]
    elec_prof = profile_from_digital_model("EC6001", "电热水器", elec_raw)
    assert elec_prof.category == "water_heater"
    elec_ents = build_entities(parse_spec(profile_spec_doc(elec_prof)), elec_prof.model, hide_non_standard=False)
    assert any(e.platform is Platform.WATER_HEATER for e in elec_ents)
    assert any(e.platform is Platform.NUMBER and "抑菌" in e.name for e in elec_ents)

    # 4. Cover / Curtain -> cover entity with position control.
    cover_raw = [
        {"name": "openDegree", "desc": "开合度", "readable": True, "writable": True, "valueRange": {"type": "STEP", "dataStep": {"minValue": 0, "maxValue": 100, "step": 1, "dataType": "int"}}},
    ]
    cover_prof = profile_from_digital_model("HC-CURTAIN", "卧室窗帘", cover_raw)
    assert cover_prof.category == "cover"
    cover_spec = parse_spec(profile_spec_doc(cover_prof))
    cover_ents = build_entities(cover_spec, cover_prof.model, hide_non_standard=False)
    cover_desc = next(e for e in cover_ents if e.platform is Platform.COVER)
    cover_ent = UniHomeCover(_StubRuntime(cover_spec), DeviceInfo(did="haier:c1", model=cover_prof.model, name="Curtain"), cover_desc)
    assert CoverEntityFeature.SET_POSITION in cover_ent.supported_features

    # 5. Washer / Dryer / Dishwasher -> *_sel select controls + sensors + duration/rpm/temp + actions.
    washer_raw = [
        {"name": "onOffStatus", "desc": "电源", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        {"name": "washProg", "desc": "洗涤程序", "readable": True, "writable": False, "valueRange": {"type": "LIST", "dataList": [{"data": "1", "desc": "混合"}, {"data": "2", "desc": "快洗"}]}},
        {"name": "partitionWashStatus", "desc": "分区洗模式", "readable": True, "writable": False, "valueRange": {"type": "LIST", "dataList": [{"data": "0", "desc": "单筒"}, {"data": "1", "desc": "双筒"}]}},
        {"name": "remainTimeMM", "desc": "剩余时间", "readable": True, "writable": False, "valueRange": {"type": "STEP", "dataStep": {"minValue": 0, "maxValue": 600, "step": 1, "dataType": "int"}}},
        {"name": "spinSpeed", "desc": "脱水转速", "readable": True, "writable": True, "valueRange": {"type": "STEP", "dataStep": {"minValue": 0, "maxValue": 1400, "step": 100, "dataType": "int"}}},
        {"name": "washTemp", "desc": "洗涤温度", "readable": True, "writable": True, "valueRange": {"type": "STEP", "dataStep": {"minValue": 20, "maxValue": 90, "step": 10, "dataType": "int"}}},
        {"name": "childLockStatus", "desc": "童锁", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        {"name": "start", "desc": "启动", "readable": False, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}]}},
        {"name": "pause", "desc": "暂停", "readable": False, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}]}},
        {"name": "uvSterilize", "desc": "紫外线除菌", "readable": False, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
    ]
    washer_prof = profile_from_digital_model("EG100", "洗衣机", washer_raw)
    assert washer_prof.category == "washer"
    w_by_key = {a.key: a for a in washer_prof.attrs}
    assert w_by_key["wash_prog"].platform == "sensor"
    assert w_by_key["wash_prog_sel"].platform == "select" and w_by_key["wash_prog_sel"].writable is True
    assert w_by_key["partition_wash_status_sel"].platform == "select"
    assert (w_by_key["remain_time_mm"].unit, w_by_key["remain_time_mm"].device_class) == ("min", "duration")
    assert w_by_key["spin_speed"].unit == "rpm"
    assert (w_by_key["wash_temp"].unit, w_by_key["wash_temp"].device_class) == ("°C", "temperature")
    assert {act[0] for act in washer_prof.actions} >= {"start", "pause", "uv_sterilize"}
    washer_ents = build_entities(parse_spec(profile_spec_doc(washer_prof)), washer_prof.model, hide_non_standard=False)
    assert sum(1 for e in washer_ents if e.platform is Platform.BUTTON) >= 3
    assert any(e.platform is Platform.SELECT for e in washer_ents)

    dryer_prof = profile_from_digital_model(
        "GDNE9",
        "干衣机",
        [{"name": "dryCycle", "desc": "烘干程序", "readable": True, "writable": False, "valueRange": {"type": "LIST", "dataList": [{"data": "1", "desc": "棉麻"}, {"data": "2", "desc": "羽绒"}]}}],
    )
    assert dryer_prof.category == "dryer"
    assert any(a.key == "dry_cycle_sel" and a.platform == "select" for a in dryer_prof.attrs)

    dish_prof = profile_from_digital_model(
        "WQP12",
        "洗碗机",
        [
            {"name": "runningMode", "desc": "洗涤程序", "readable": True, "writable": False, "valueRange": {"type": "LIST", "dataList": [{"data": "1", "desc": "智能洗"}, {"data": "2", "desc": "强力洗"}]}},
            {"name": "rinseAidStatus", "desc": "缺漂洗剂", "readable": True, "writable": False, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        ],
    )
    assert dish_prof.category == "dishwasher"
    assert any(a.key == "running_mode_sel" and a.platform == "select" for a in dish_prof.attrs)

    # 6. Refrigerator -> multi-zone setpoints + mode switches.
    fridge_raw = [
        {"name": "refrigeratorTemperature", "desc": "冷藏室温度", "readable": True, "writable": True, "valueRange": {"type": "STEP", "dataStep": {"minValue": 2, "maxValue": 9, "step": 1, "dataType": "int"}}},
        {"name": "freezerTemperature", "desc": "冷冻室温度", "readable": True, "writable": True, "valueRange": {"type": "STEP", "dataStep": {"minValue": -24, "maxValue": -15, "step": 1, "dataType": "int"}}},
        {"name": "freshRoomTemperature", "desc": "变温室温度", "readable": True, "writable": True, "valueRange": {"type": "STEP", "dataStep": {"minValue": -18, "maxValue": 5, "step": 1, "dataType": "int"}}},
        {"name": "quickCoolMode", "desc": "速冷", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        {"name": "quickFreezeMode", "desc": "速冻", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        {"name": "holidayMode", "desc": "假日模式", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        {"name": "smartMode", "desc": "智能模式", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
    ]
    fridge_prof = profile_from_digital_model("BCD-501", "海尔冰箱", fridge_raw)
    assert fridge_prof.category == "fridge"
    fridge_ents = build_entities(parse_spec(profile_spec_doc(fridge_prof)), fridge_prof.model, hide_non_standard=False)
    assert sum(1 for e in fridge_ents if e.platform is Platform.NUMBER) == 3
    assert sum(1 for e in fridge_ents if e.platform is Platform.SWITCH) == 4

    # 7. Humidifier, Fan, Air Purifier & Unit/device_class inference.
    hum_prof = profile_from_digital_model(
        "JSQ-H1",
        "加湿器",
        [
            {"name": "onOffStatus", "desc": "开关", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
            {"name": "targetHumidity", "desc": "目标湿度", "readable": True, "writable": True, "valueRange": {"type": "STEP", "dataStep": {"minValue": 40, "maxValue": 80, "step": 5, "dataType": "int"}}},
            {"name": "humidity", "desc": "当前湿度", "readable": True, "writable": False, "valueRange": {"type": "STEP", "dataStep": {"minValue": 0, "maxValue": 100, "step": 1, "dataType": "int"}}},
            {"name": "powerConsumption", "desc": "累计用电量", "readable": True, "writable": False, "valueRange": {"type": "STEP", "dataStep": {"minValue": 0, "maxValue": 1000, "step": 0.1, "dataType": "float"}}},
            {"name": "instantPower", "desc": "实时功率", "readable": True, "writable": False, "valueRange": {"type": "STEP", "dataStep": {"minValue": 0, "maxValue": 2000, "step": 1, "dataType": "int"}}},
            {"name": "gasUsage", "desc": "累计燃气用量", "readable": True, "writable": False, "valueRange": {"type": "STEP", "dataStep": {"minValue": 0, "maxValue": 1000, "step": 0.1, "dataType": "float"}}},
            {"name": "delaySec", "desc": "倒计时秒", "readable": True, "writable": False, "valueRange": {"type": "STEP", "dataStep": {"minValue": 0, "maxValue": 3600, "step": 1, "dataType": "int"}}},
        ],
    )
    assert hum_prof.category == "humidifier"
    h_by_key = {a.key: a for a in hum_prof.attrs}
    assert (h_by_key["target_humidity"].unit, h_by_key["target_humidity"].device_class) == ("%", "humidity")
    assert (h_by_key["power_consumption"].unit, h_by_key["power_consumption"].device_class) == ("kWh", "energy")
    assert (h_by_key["instant_power"].unit, h_by_key["instant_power"].device_class) == ("W", "power")
    assert (h_by_key["gas_usage"].unit, h_by_key["gas_usage"].device_class) == ("m³", "gas")
    assert (h_by_key["delay_sec"].unit, h_by_key["delay_sec"].device_class) == ("s", "duration")
    hum_ents = build_entities(parse_spec(profile_spec_doc(hum_prof)), hum_prof.model, hide_non_standard=False)
    assert any(e.platform is Platform.HUMIDIFIER for e in hum_ents)

    fan_prof = profile_from_digital_model(
        "FZY-FAN",
        "落地扇",
        [
            {"name": "onOffStatus", "desc": "开关", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
            {"name": "fanSpeed", "desc": "风速档位", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "1", "desc": "低"}, {"data": "2", "desc": "高"}]}},
        ],
    )
    assert fan_prof.category == "fan"
    fan_ents = build_entities(parse_spec(profile_spec_doc(fan_prof)), fan_prof.model, hide_non_standard=False)
    assert any(e.platform is Platform.FAN for e in fan_ents)
    assert profile_descriptors("LHPA200-1.0HU1")[-1]["key"] == "dual_heater_lock"


@pytest.mark.asyncio
async def test_cloud_ws_dynamic_schema_registration_and_washer_select_action() -> None:
    dm_attrs = [
        {"name": "onOffStatus", "desc": "电源", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}, "value": "true"},
        {"name": "washProg", "desc": "洗涤程序", "readable": True, "writable": False, "valueRange": {"type": "LIST", "dataList": [{"data": "1", "desc": "标准"}, {"data": "2", "desc": "快洗"}]}, "value": "1"},
        {"name": "start", "desc": "启动", "readable": False, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}]}},
    ]
    ws_received: list[dict[str, Any]] = []
    ws_ready = asyncio.Event()

    async def handle_dm(request: web.Request) -> web.Response:
        body = await request.json()
        did = body["deviceInfoList"][0]["deviceId"]
        return web.json_response(
            {"retCode": "00000", "data": {"detailInfo": {did: json.dumps({"attributes": dm_attrs})}}}
        )

    async def handle_ws_assign(request: web.Request) -> web.Response:
        return web.json_response({"retCode": "00000", "data": {"agAddr": f"ws://127.0.0.1:{request.url.port}"}})

    async def handle_ws(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        ws_ready.set()
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                ws_received.append(json.loads(msg.data))
        return ws

    app = web.Application()
    app.router.add_post("/shadow/v1/devdigitalmodels", handle_dm)
    app.router.add_post("/gmsWS/wsag/assign", handle_ws_assign)
    app.router.add_get("/userag", handle_ws)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    creds = HaierCredentials(
        access_token="tok-1",
        refresh_token="rtok-1",
        expires_at=time.time() + 3600,
        client_id="cid-washer",
    )
    model_name = "EG100-DYNAMIC-TEST"
    HAIER_PROFILES.pop(model_name, None)
    try:
        async with aiohttp.ClientSession() as http_sess:
            client = HaierCloudClient(http_sess, uws_host=f"http://127.0.0.1:{port}")
            bus = EventBus()
            dev_events: list[Any] = []
            prop_events: list[PropValue] = []
            bus.subscribe(DEVICES, lambda ev: dev_events.append(ev))
            bus.subscribe(PROP, lambda pv: prop_events.append(pv))

            async def _creds():
                return client, creds

            tr = HaierLanTransport(
                bus,
                [HaierLanConfig(host="192.0.2.88", mac="112233445566", key="", model=model_name, name="Washer")],
                cloud_bridge=_creds,
            )
            await tr.start()
            try:
                await asyncio.wait_for(ws_ready.wait(), timeout=2.0)
                await _wait_until(lambda: model_name in HAIER_PROFILES)
                assert HAIER_PROFILES[model_name].category == "washer"
                assert any(
                    d.urn.startswith("urn:miot-spec-v2:device:washer:0000A01F:")
                    for ev in dev_events
                    for d in ev[1]
                )
                did = "haier:112233445566"
                await _wait_until(lambda: tr._devs[did].attrs.get("wash_prog_sel") == "标准")
                # Write wash_prog_sel (piid 3) -> dispatches washProg BatchCmdReq and syncs wash_prog sensor (piid 2).
                await tr.set_props([PropValue(PropKey(did, 2, 3), "快洗")])
                assert tr._devs[did].attrs["wash_prog"] == "快洗"
                await _wait_until(lambda: any(m.get("topic") == "BatchCmdReq" for m in ws_received))
                cmd_msg = next(m for m in ws_received if m.get("topic") == "BatchCmdReq")
                assert cmd_msg["content"]["data"][0]["cmdArgs"] == {"washProg": "2"}

                # Call action start (aiid 1) -> dispatches {"start": True}.
                res = await tr.call_action(ActionCall(did, 2, 1, ()))
                assert res == {"ok": True}
                await _wait_until(
                    lambda: sum(1 for m in ws_received if m.get("topic") == "BatchCmdReq") >= 2
                )
                act_msg = [m for m in ws_received if m.get("topic") == "BatchCmdReq"][1]
                assert act_msg["content"]["data"][0]["cmdArgs"] == {"start": True}
            finally:
                await tr.stop()
    finally:
        HAIER_PROFILES.pop(model_name, None)
        await runner.cleanup()
