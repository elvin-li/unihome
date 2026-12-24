"""Clean-room tests for Matter 1.3 commissioning, entity mapper, bridge client, and WS actions."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import sys
from typing import Any

import pytest

_STUBS = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
if _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

from tests.ha.conftest import harness, hass, spec_loader, ws  # noqa: E402, F401
from unihome.platforms.matter_bridge import (  # noqa: E402
    BridgeFilter,
    EntitySnapshot,
    MatterBridgeClient,
    MatterBridgeClientError,
    build_export_config,
    build_filter_preview,
    compute_manual_pairing_code,
    detect_local_bridge_servers,
    encode_qr_matrix,
    encode_qr_payload,
    export_google_assistant_yaml,
    export_hamh_bridge_config,
    export_matterbridge_config,
    format_manual_code,
    generate_pairing_info,
    map_entities_to_endpoints,
    map_entity_to_matter,
    normalize_bridge_url,
    render_qr_svg,
    validate_discriminator,
    validate_passcode,
    verhoeff_check_digit,
    verhoeff_validate,
)

BRIDGE_TOKEN = "bridge-secret-bearer-token-999"


@dataclass
class _FakeState:
    entity_id: str
    state: str = "on"
    attributes: dict[str, Any] = field(default_factory=dict)


class _FakeStates:
    def __init__(self) -> None:
        self._items: dict[str, _FakeState] = {}

    def set(self, entity_id: str, state: str = "on", **attrs: Any) -> None:
        self._items[entity_id] = _FakeState(entity_id, state, dict(attrs))

    def async_all(self, domain: str | None = None) -> list[_FakeState]:
        return [
            s
            for s in self._items.values()
            if domain is None or s.entity_id.split(".", 1)[0] == domain
        ]


class _FakeBridgeResp:
    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self._body = body

    async def text(self) -> str:
        if self._body is None:
            return ""
        if isinstance(self._body, str):
            return self._body
        return json.dumps(self._body)

    async def json(self) -> Any:
        return self._body

    async def __aenter__(self) -> _FakeBridgeResp:
        return self

    async def __aexit__(self, *_args: Any) -> None:
        return None


class _FakeBridgeSession:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.requests: list[tuple[str, str, dict[str, str], Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> _FakeBridgeResp:
        raw_data = kwargs.get("data")
        parsed_body = json.loads(raw_data.decode("utf-8")) if raw_data else None
        self.requests.append((method, url, dict(kwargs.get("headers") or {}), parsed_body))
        res = self._handler(method, url, kwargs)
        if isinstance(res, Exception):
            raise res
        return res

    def get(self, url: str, **kwargs: Any) -> _FakeBridgeResp:
        return self.request("GET", url, **kwargs)


def _bch_format_valid(fmt: int) -> bool:
    unmasked = fmt ^ 0x5412
    rem = unmasked
    for bit in range(14, 9, -1):
        if rem & (1 << bit):
            rem ^= 0x537 << (bit - 10)
    return (rem & 0x3FF) == 0


def test_matter_13_commissioning_vectors_validation_and_qr_iso18004() -> None:
    # Official Matter 1.3 specification test vectors.
    manual = compute_manual_pairing_code(20202021, 3840)
    assert manual == "34970112332"
    assert format_manual_code(manual) == "3497-011-2332"
    assert verhoeff_validate(manual) is True
    assert verhoeff_validate(manual[:-1] + "9") is False
    assert verhoeff_validate("1") is False
    assert verhoeff_check_digit("3497011233") == "2"

    # 21-digit manual code with VID/PID present also carries a valid Verhoeff check digit.
    long_code = compute_manual_pairing_code(
        20202021, 3840, vendor_id=0xFFF1, product_id=0x8000, vid_pid_present=True
    )
    assert len(long_code) == 21 and verhoeff_validate(long_code) is True
    assert len(format_manual_code(long_code).split("-")) == 5

    qr = encode_qr_payload(
        20202021,
        3840,
        vendor_id=0xFFF1,
        product_id=0x8000,
        discovery_capabilities=2,
    )
    assert qr == "MT:Y.K9042C00KA0648G00"

    # Invalid passcodes and discriminators raise ValueError.
    for bad_pin in (0, 11111111, 22222222, 12345678, 87654321, 99999999, -1, True):
        with pytest.raises(ValueError):
            validate_passcode(bad_pin)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            compute_manual_pairing_code(bad_pin, 3840)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            encode_qr_payload(bad_pin, 3840)  # type: ignore[arg-type]

    for bad_disc in (-1, 4096, True):
        with pytest.raises(ValueError):
            validate_discriminator(bad_disc)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            encode_qr_payload(20202021, bad_disc)  # type: ignore[arg-type]

    # SVG output is well-formed and crisp-edged.
    svg = render_qr_svg(qr, margin=2, box_size=6)
    assert svg.startswith("<svg ") and svg.endswith("</svg>")
    assert 'viewBox="0 0 29 29"' in svg and 'width="174"' in svg and '<path d="M' in svg

    # ISO 18004 QR matrix checks: Version 2-M (25x25), dark module, and Copy 1 == Copy 2 format bits.
    grid = encode_qr_matrix(qr)
    size = len(grid)
    assert size == 25 and all(len(row) == 25 for row in grid)
    assert grid[size - 8][8] == 1

    copy1 = [
        grid[8][0],
        grid[8][1],
        grid[8][2],
        grid[8][3],
        grid[8][4],
        grid[8][5],
        grid[8][7],
        grid[8][8],
        grid[7][8],
        grid[5][8],
        grid[4][8],
        grid[3][8],
        grid[2][8],
        grid[1][8],
        grid[0][8],
    ]
    copy2 = [
        grid[size - 1][8],
        grid[size - 2][8],
        grid[size - 3][8],
        grid[size - 4][8],
        grid[size - 5][8],
        grid[size - 6][8],
        grid[size - 7][8],
        grid[8][size - 8],
        grid[8][size - 7],
        grid[8][size - 6],
        grid[8][size - 5],
        grid[8][size - 4],
        grid[8][size - 3],
        grid[8][size - 2],
        grid[8][size - 1],
    ]
    assert copy1 == copy2
    fmt = sum(bit << (14 - i) for i, bit in enumerate(copy1))
    assert _bch_format_valid(fmt) is True
    assert ((fmt ^ 0x5412) >> 13) & 0x03 == 0b00  # ECC-M for Version 2

    info = generate_pairing_info(20202021, 3840, discovery_capabilities=2).to_dict()
    assert info["qr_payload"] == qr
    assert info["manual_code"] == "34970112332"
    assert info["manual_code_formatted"] == "3497-011-2332"
    assert "<svg " in info["qr_svg"]


def test_mapper_all_domains_variants_filters_companion_merging_and_exporters() -> None:
    # All 15 supported HA domains (including button/input_button, scene/script, select/input_select).
    domain_samples = {
        "light": ("light.desk", "ExtendedColorLight", {"supported_color_modes": ["rgb"]}),
        "switch": ("switch.plug", "OnOffPluginUnit", {}),
        "climate": ("climate.ac", "Thermostat", {"fan_modes": ["auto"], "current_humidity": 48}),
        "cover": ("cover.blind", "WindowCovering", {}),
        "fan": ("fan.air", "Fan", {}),
        "lock": ("lock.front", "DoorLock", {}),
        "sensor": ("sensor.temp", "TemperatureSensor", {"device_class": "temperature"}),
        "binary_sensor": ("binary_sensor.door", "ContactSensor", {"device_class": "door"}),
        "media_player": ("media_player.speaker", "Speaker", {}),
        "vacuum": ("vacuum.bot", "RoboticVacuumCleaner", {}),
        "humidifier": ("humidifier.mist", "AirPurifier", {}),
        "valve": ("valve.main", "WaterValve", {}),
        "button": ("button.ring", "GenericSwitch", {}),
        "input_button": ("input_button.bell", "GenericSwitch", {}),
        "scene": ("scene.movie", "OnOffLightSwitch", {}),
        "script": ("script.night", "OnOffLightSwitch", {}),
        "select": ("select.mode", "ModeSelect", {}),
        "input_select": ("input_select.preset", "ModeSelect", {}),
    }
    for dom, (eid, expected_type, attrs) in domain_samples.items():
        snap = EntitySnapshot.from_mapping({"entity_id": eid, "attributes": attrs})
        spec = map_entity_to_matter(snap)
        assert spec is not None, dom
        assert spec.device_type_name == expected_type, dom

    # Climate optional clusters when fan_modes / current_humidity are present.
    cl_spec = map_entity_to_matter(
        EntitySnapshot.from_mapping(
            {"entity_id": "climate.ac", "attributes": {"fan_modes": ["low"], "current_humidity": 55}}
        )
    )
    assert cl_spec is not None
    assert {"Thermostat", "TemperatureMeasurement", "FanControl", "RelativeHumidityMeasurement"} <= set(
        cl_spec.clusters
    )

    # All four Matter light variants.
    light_cases = [
        ([], "OnOffLight", 0x0100, ("OnOff",)),
        (["brightness"], "DimmableLight", 0x0101, ("OnOff", "LevelControl")),
        (["color_temp"], "ColorTemperatureLight", 0x010C, ("OnOff", "LevelControl", "ColorControl")),
        (["xy", "color_temp"], "ExtendedColorLight", 0x010D, ("OnOff", "LevelControl", "ColorControl")),
    ]
    for modes, name, dtype, clusters in light_cases:
        spec = map_entity_to_matter(
            EntitySnapshot.from_mapping({"entity_id": "light.x", "attributes": {"supported_color_modes": modes}})
        )
        assert spec is not None
        assert (spec.device_type_name, spec.device_type, spec.clusters) == (name, dtype, clusters)

    # Sensor and binary_sensor device classes.
    assert map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "sensor.h", "device_class": "humidity"})).device_type_name == "HumiditySensor"  # type: ignore[union-attr]
    assert map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "sensor.p", "device_class": "power"})).device_type_name == "ElectricalSensor"  # type: ignore[union-attr]
    assert map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "sensor.pm", "device_class": "pm25"})).device_type_name == "AirQualitySensor"  # type: ignore[union-attr]
    bat_spec = map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "sensor.bat", "device_class": "battery"}))
    assert bat_spec is not None and bat_spec.device_type == 0x0011 and bat_spec.device_type_name == "PowerSource"
    assert map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "binary_sensor.m", "device_class": "motion"})).device_type_name == "OccupancySensor"  # type: ignore[union-attr]
    assert map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "binary_sensor.l", "device_class": "moisture"})).device_type_name == "WaterLeakDetector"  # type: ignore[union-attr]
    assert map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "binary_sensor.s", "device_class": "smoke"})).device_type_name == "SmokeCOAlarm"  # type: ignore[union-attr]
    assert map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "binary_sensor.r", "device_class": "rain"})).device_type_name == "RainSensor"  # type: ignore[union-attr]
    assert map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "binary_sensor.c", "device_class": "cold"})).device_type_name == "WaterFreezeDetector"  # type: ignore[union-attr]
    assert map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "binary_sensor.chg", "device_class": "battery_charging"})) is None
    wall_sw = map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "switch.wall", "device_class": "switch"}))
    assert wall_sw is not None and wall_sw.device_type == 0x010F and wall_sw.device_type_name == "MountedOnOffControl"
    pur_fan = map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "fan.air_purifier_1", "name": "空气净化器"}))
    assert pur_fan is not None and pur_fan.device_type == 0x002D and pur_fan.device_type_name == "AirPurifier"
    pump_sw = map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "switch.re_shui_xun_huan_beng", "name": "热水循环泵"}))
    assert pump_sw is not None and pump_sw.device_type == 0x0303 and pump_sw.device_type_name == "Pump"
    valve_sw = map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "switch.yard_sprinkler", "name": "庭院喷淋阀"}))
    assert valve_sw is not None and valve_sw.device_type == 0x0042 and valve_sw.device_type_name == "WaterValve"
    db_evt = map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "event.front_doorbell", "device_class": "doorbell"}))
    assert db_evt is not None and db_evt.device_type == 0x0148 and db_evt.device_type_name == "Doorbell"
    db_bs = map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "binary_sensor.front_doorbell", "device_class": "doorbell"}))
    assert db_bs is not None and db_bs.device_type == 0x0148 and db_bs.device_type_name == "Doorbell"
    assert map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "media_player.tv", "device_class": "tv"})).device_type_name == "BasicVideoPlayer"  # type: ignore[union-attr]
    assert map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "media_player.proj", "device_class": "projector"})).device_type_name == "BasicVideoPlayer"  # type: ignore[union-attr]
    assert map_entity_to_matter(EntitySnapshot.from_mapping({"entity_id": "automation.a"})) is None

    # Companion sensor merging & BridgeFilter modes.
    entities = [
        EntitySnapshot.from_mapping({
            "entity_id": "switch.kettle",
            "name": "Kettle",
            "state": "on",
            "device_id": "dev-k",
            "area_id": "kitchen",
            "labels": ["google"],
        }),
        EntitySnapshot.from_mapping({
            "entity_id": "sensor.kettle_power",
            "name": "Kettle Power",
            "state": "1200",
            "device_class": "power",
            "device_id": "dev-k",
            "area_id": "kitchen",
            "labels": ["google"],
        }),
        EntitySnapshot.from_mapping({
            "entity_id": "sensor.kettle_temp",
            "name": "Kettle Temp",
            "state": "90",
            "device_class": "temperature",
            "device_id": "dev-k",
            "area_id": "kitchen",
            "labels": ["google"],
        }),
        EntitySnapshot.from_mapping({
            "entity_id": "light.hall",
            "name": "Hall Light",
            "state": "unavailable",
            "area_id": "hall",
            "labels": ["google"],
        }),
        EntitySnapshot.from_mapping({
            "entity_id": "lock.front",
            "name": "Front Lock",
            "state": "locked",
            "area_id": "entry",
        }),
    ]

    flt_inc = BridgeFilter(
        mode="include",
        domains=("switch", "sensor"),
        areas=("kitchen",),
        labels=("google",),
        include_entities=("lock.front",),
        exclude_entities=("sensor.kettle_temp",),
        merge_companion_sensors=True,
        expose_unavailable=False,
    )
    eps = map_entities_to_endpoints(entities, flt_inc)
    by_eid = {ep.entity_id: ep for ep in eps}
    assert set(by_eid) == {"switch.kettle", "lock.front"}
    assert "ElectricalPowerMeasurement" in by_eid["switch.kettle"].clusters
    assert by_eid["switch.kettle"].companion_entities == ["sensor.kettle_power"]

    # Disabling companion merge leaves sensor.kettle_power as a separate endpoint.
    flt_nomerge = BridgeFilter(mode="all", merge_companion_sensors=False, expose_unavailable=True)
    assert len(map_entities_to_endpoints(entities, flt_nomerge)) == 5

    # Exclude mode drops matched scope while keeping others.
    flt_exc = BridgeFilter(mode="exclude", areas=("entry",), expose_unavailable=False)
    exc_ids = {ep.entity_id for ep in map_entities_to_endpoints(entities, flt_exc)}
    assert "lock.front" not in exc_ids and "light.hall" not in exc_ids and "switch.kettle" in exc_ids

    preview = build_filter_preview(entities, flt_inc, sample_limit=1)
    assert preview["total_entities"] == 5
    assert preview["matched_count"] == 3
    assert preview["endpoint_count"] == 2
    assert preview["merged_count"] == 1
    assert preview["truncated"] is True

    # Exporters: HAMH, Matterbridge, Google Assistant YAML.
    hamh_cfg = export_hamh_bridge_config("Kitchen Bridge", 5542, flt_inc, country_code="us")
    assert hamh_cfg["port"] == 5542 and hamh_cfg["countryCode"] == "US"
    assert {"type": "domain", "value": "switch"} in hamh_cfg["filter"]["include"]
    assert {"type": "pattern", "value": "sensor.kettle_temp"} in hamh_cfg["filter"]["exclude"]

    hamh_exc = export_hamh_bridge_config("Exclude Bridge", 5542, flt_exc)
    assert hamh_exc["filter"]["include"] == []
    assert {"type": "area", "value": "entry"} in hamh_exc["filter"]["exclude"]

    mb_cfg = export_matterbridge_config("MB", 5543, 20202021, 3840, flt_inc)
    assert mb_cfg["whiteList"] == ["lock.front"] and mb_cfg["blackList"] == ["sensor.kettle_temp"]
    assert mb_cfg["filterByDomain"] == ["switch", "sensor"]

    ga_yaml = export_google_assistant_yaml(flt_inc, project_id="my-gcp-123", endpoints=eps)
    assert "project_id: my-gcp-123" in ga_yaml
    assert "expose_by_default: false" in ga_yaml
    assert "lock.front:\n      expose: true" in ga_yaml
    assert "sensor.kettle_temp:\n      expose: false" in ga_yaml

    assert build_export_config("hamh", flt=flt_inc)["format"] == "json"
    assert build_export_config("matterbridge", flt=flt_inc)["format"] == "json"
    assert build_export_config("google_assistant", flt=flt_inc, project_id="p1")["format"] == "yaml"


async def test_matter_bridge_client_hamh_matterbridge_and_detector() -> None:
    assert normalize_bridge_url("http://127.0.0.1:8482/") == "http://127.0.0.1:8482"
    for bad_url in ("", "ftp://127.0.0.1:8482", "not-a-url"):
        with pytest.raises(MatterBridgeClientError):
            normalize_bridge_url(bad_url)

    bridges_db: dict[str, dict[str, Any]] = {
        "b1": {
            "id": "b1",
            "name": "Living Bridge",
            "port": 5540,
            "auth_token": BRIDGE_TOKEN,
            "status": {"code": "running"},
            "commissioning": {
                "passcode": 20202021,
                "discriminator": 3840,
                "qrPairingCode": "MT:Y.K9042C00KA0648G00",
                "fabrics": [{"fabricId": 1}],
                "isCommissioned": True,
            },
        }
    }

    def hamh_handler(method: str, url: str, _kw: dict[str, Any]) -> _FakeBridgeResp:
        if url.endswith("/api/health"):
            return _FakeBridgeResp(200, {"version": "3.0.1", "matter": True})
        if url.endswith("/api/matter/bridges") and method == "GET":
            return _FakeBridgeResp(200, {"bridges": list(bridges_db.values())})
        if url.endswith("/api/matter/bridges") and method == "POST":
            bridges_db["b2"] = {"id": "b2", "name": "New Bridge", "port": 5541, "status": "running"}
            return _FakeBridgeResp(200, bridges_db["b2"])
        if url.endswith("/api/matter/bridges/b1") and method == "GET":
            return _FakeBridgeResp(200, bridges_db["b1"])
        if url.endswith("/api/matter/bridges/b1") and method == "PATCH":
            bridges_db["b1"]["name"] = "Updated Bridge"
            return _FakeBridgeResp(200, bridges_db["b1"])
        if url.endswith("/api/matter/bridges/b2") and method == "DELETE":
            bridges_db.pop("b2", None)
            return _FakeBridgeResp(200, {"ok": True})
        if url.endswith("/api/matter/bridges/b1/actions/restart") and method == "POST":
            return _FakeBridgeResp(200, bridges_db["b1"])
        if url.endswith("/api/matter/bridges/b1/devices") and method == "GET":
            return _FakeBridgeResp(
                200,
                [{"endpoints": [{"id": "ep1", "entityId": "light.desk", "name": "Desk", "deviceType": "ExtendedColorLight"}]}],
            )
        if url.endswith("/api/matter/filter-preview") and method == "POST":
            return _FakeBridgeResp(200, {"matched": ["light.desk"]})
        return _FakeBridgeResp(404, {"error": "not found"})

    hamh_sess = _FakeBridgeSession(hamh_handler)
    client = MatterBridgeClient("http://127.0.0.1:8482", auth_token=BRIDGE_TOKEN, session=hamh_sess)
    probe = await client.probe_health()
    assert probe.reachable is True and probe.backend == "hamh" and probe.version == "3.0.1"
    assert probe.bridge_count == 1
    assert probe.bridges[0]["commissioning"]["manual_code"] == "34970112332"
    assert "<svg " in probe.bridges[0]["commissioning"]["qr_svg"]
    assert "auth_token" not in probe.bridges[0]["raw"]
    assert hamh_sess.requests[0][2]["Authorization"] == f"Bearer {BRIDGE_TOKEN}"

    got = await client.get_bridge("b1")
    assert got["commissioned"] is True and got["fabric_count"] == 1
    created = await client.create_bridge({"name": "New Bridge"})
    assert created["id"] == "b2"
    updated = await client.update_bridge("b1", {"name": "Updated Bridge"})
    assert updated["name"] == "Updated Bridge"
    restarted = await client.control_bridge("b1", "restart")
    assert restarted["status"] == "running"
    devs = await client.get_bridge_devices("b1")
    assert devs == [{"id": "ep1", "entity_id": "light.desk", "name": "Desk", "device_type": "ExtendedColorLight", "endpoint": None}]
    assert await client.preview_filter({"mode": "include"}) == {"matched": ["light.desk"]}
    assert await client.delete_bridge("b2") is True

    with pytest.raises(MatterBridgeClientError):
        await client.control_bridge("b1", "invalid_act")

    # Matterbridge API flow.
    def mb_handler(method: str, url: str, _kw: dict[str, Any]) -> _FakeBridgeResp:
        if url.endswith("/api/health") or "/api/matter/bridges" in url:
            return _FakeBridgeResp(404, {"error": "not hamh"})
        if url.endswith("/api/settings"):
            return _FakeBridgeResp(
                200,
                {
                    "matterbridgeInformation": {
                        "matterbridgeVersion": "2.2.0",
                        "name": "Matterbridge",
                        "passcode": 20202021,
                        "discriminator": 3840,
                    }
                },
            )
        if url.endswith("/api/devices"):
            return _FakeBridgeResp(200, [{"id": "mb1", "entityId": "switch.plug", "name": "Plug"}])
        if url.endswith("/api/restart") and method == "POST":
            return _FakeBridgeResp(200, {"restarting": True})
        return _FakeBridgeResp(404, {})

    mb_client = MatterBridgeClient("http://127.0.0.1:8283", session=_FakeBridgeSession(mb_handler))
    mb_probe = await mb_client.probe_health()
    assert mb_probe.reachable is True and mb_probe.backend == "matterbridge" and mb_probe.version == "2.2.0"
    assert (await mb_client.get_bridge("default"))["backend"] == "matterbridge"
    assert (await mb_client.get_bridge_devices("default"))[0]["id"] == "mb1"
    assert await mb_client.control_bridge("default", "restart") == {"restarting": True}
    with pytest.raises(MatterBridgeClientError):
        await mb_client.control_bridge("default", "stop")
    with pytest.raises(MatterBridgeClientError):
        await mb_client.create_bridge({})

    # Concurrent server detector deduplicates URLs and handles unreachable targets gracefully.
    def multi_handler(method: str, url: str, kw: dict[str, Any]) -> _FakeBridgeResp:
        if url.startswith("http://127.0.0.1:8482"):
            return hamh_handler(method, url, kw)
        if url.startswith("http://127.0.0.1:8283"):
            return mb_handler(method, url, kw)
        raise OSError("connection refused")

    probes = await detect_local_bridge_servers(
        ["http://127.0.0.1:8482/", "http://127.0.0.1:8482", "http://127.0.0.1:8283", "http://127.0.0.1:9999", "bad://url"],
        session=_FakeBridgeSession(multi_handler),
    )
    assert [p.url for p in probes] == ["http://127.0.0.1:8482", "http://127.0.0.1:8283", "http://127.0.0.1:9999"]
    assert [p.reachable for p in probes] == [True, True, False]
    assert [p.backend for p in probes[:2]] == ["hamh", "matterbridge"]


async def test_matter_bridge_manager_supervisor_google_sync_and_ws_actions(
    hass: Any,
    harness: Any,
    ws: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.unihome.const import DOMAIN
    from custom_components.unihome.ecosystems.matter_bridge import (
        INJECT_BRIDGE_CLIENT,
        MatterBridgeManager,
    )

    states = _FakeStates()
    states.set("light.living", "on", friendly_name="Living Light", supported_color_modes=["brightness"])
    states.set("switch.fan", "off", friendly_name="Desk Fan")
    hass.states = states

    entry = await harness.setup()
    mgr = MatterBridgeManager(hass, entry.entry_id)

    # Zero-overhead disabled summary makes no network calls and omits QR SVG + plaintext token.
    def fail_request(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("network must not be called when disabled")

    hass.data["_session"] = _FakeBridgeSession(fail_request)
    summary = await mgr.async_summary(include_pairing_svg=True)
    assert summary["config"]["enabled"] is False
    assert summary["pairing"]["qr_svg"] == ""
    assert "auth_token" not in summary["config"]

    # Saving config validates inputs and never echoes auth_token.
    saved = await mgr.async_save_config({
        "enabled": True,
        "auth_token": BRIDGE_TOKEN,
        "bridge_name": "UniHome Bridge",
        "project_id": "gcp-home-1",
    })
    assert saved["config"]["has_auth_token"] is True
    assert saved["config"]["masked_token"] == "••••"
    assert "auth_token" not in saved["config"]
    assert BRIDGE_TOKEN not in json.dumps(saved)
    assert "<svg " in saved["pairing"]["qr_svg"]

    # HAOS Supervisor add-on scan mock + local bridge probe via async_detect_servers.
    monkeypatch.setenv("SUPERVISOR_TOKEN", "sup-secret-token")

    def detect_handler(method: str, url: str, kw: dict[str, Any]) -> _FakeBridgeResp:
        if url == "http://supervisor/addons":
            assert kw["headers"]["Authorization"] == "Bearer sup-secret-token"
            return _FakeBridgeResp(
                200,
                {
                    "data": {
                        "addons": [
                            {"slug": "local_matter_hub", "name": "Home Assistant Matter Hub", "state": "started", "ip_address": "172.30.33.5"},
                            {"slug": "core_mosquitto", "name": "Mosquitto", "state": "started"},
                        ]
                    }
                },
            )
        if url.startswith("http://127.0.0.1:8482/api/health"):
            return _FakeBridgeResp(200, {"version": "3.1.0", "matter": True})
        if url.startswith("http://127.0.0.1:8482/api/matter/bridges"):
            return _FakeBridgeResp(200, {"bridges": [{"id": "b1", "name": "Main", "port": 5540}]})
        raise OSError("unreachable")

    hass.data["_session"] = _FakeBridgeSession(detect_handler)
    detected = await mgr.async_detect_servers()
    assert len(detected["supervisor_addons"]) == 1
    assert detected["supervisor_addons"][0]["candidate_urls"] == [
        "http://172.30.33.5:8482",
        "http://local-matter-hub:8482",
    ]
    assert any(s["url"] == "http://127.0.0.1:8482" and s["reachable"] for s in detected["servers"])

    # google_assistant.request_sync integration (unavailable -> ok=False, registered -> ok=True).
    sync_unavail = await mgr.async_google_sync()
    assert sync_unavail["ok"] is False and sync_unavail["reason"] == "service_unavailable"

    sync_calls: list[dict[str, Any]] = []

    async def fake_request_sync(call: Any) -> None:
        sync_calls.append(dict(call.data))

    hass.services.async_register("google_assistant", "request_sync", fake_request_sync)
    sync_ok = await mgr.async_google_sync()
    assert sync_ok["ok"] is True and sync_calls == [{}]

    # Inject mock MatterBridgeClient for WS ecosystem_action(protocol="matter_bridge", ...) tests.
    def ws_bridge_handler(method: str, url: str, kw: dict[str, Any]) -> _FakeBridgeResp:
        if url.endswith("/api/health"):
            return _FakeBridgeResp(200, {"version": "3.2.0", "matter": True})
        if url.endswith("/api/matter/bridges") and method == "GET":
            return _FakeBridgeResp(200, {"bridges": [{"id": "b1", "name": "Main", "port": 5540}]})
        if url.endswith("/api/matter/bridges") and method == "POST":
            return _FakeBridgeResp(200, {"id": "b-new", "name": "Created", "port": 5540})
        if url.endswith("/api/matter/bridges/b-new") and method == "PATCH":
            return _FakeBridgeResp(200, {"id": "b-new", "name": "Renamed", "port": 5540})
        if url.endswith("/api/matter/bridges/b-new/actions/restart") and method == "POST":
            return _FakeBridgeResp(200, {"id": "b-new", "name": "Renamed", "status": "running"})
        if url.endswith("/api/matter/bridges/b-new") and method == "DELETE":
            return _FakeBridgeResp(200, {"ok": True})
        if url.endswith("/api/matter/bridges/b1/devices"):
            return _FakeBridgeResp(200, [{"id": "e1", "entityId": "light.living", "name": "Living Light"}])
        return _FakeBridgeResp(404, {})

    ws_sess = _FakeBridgeSession(ws_bridge_handler)
    hass.data.setdefault(DOMAIN, {})[INJECT_BRIDGE_CLIENT] = lambda cfg: MatterBridgeClient(
        base_url=str(cfg.get("base_url") or "http://127.0.0.1:8482"),
        backend=str(cfg.get("backend") or "auto"),
        auth_token=str(cfg.get("auth_token") or ""),
        session=ws_sess,
    )

    # All 12 ws_ecosystem_action(protocol="matter_bridge", ...) actions.
    _c, _i, res_status = await ws("unihome/ecosystem_action", protocol="matter_bridge", action="status")
    assert res_status["config"]["has_auth_token"] is True and BRIDGE_TOKEN not in json.dumps(res_status)

    _c, _i, res_toggle = await ws(
        "unihome/ecosystem_action", protocol="matter_bridge", action="toggle", enabled=False
    )
    assert res_toggle["matter_bridge"]["config"]["enabled"] is False

    _c, _i, res_save = await ws(
        "unihome/ecosystem_action",
        protocol="matter_bridge",
        action="save",
        enabled=True,
        config={"auth_token": BRIDGE_TOKEN, "bridge_name": "WS Bridge"},
    )
    assert res_save["matter_bridge"]["config"]["enabled"] is True
    assert res_save["matter_bridge"]["config"]["bridge_name"] == "WS Bridge"
    assert BRIDGE_TOKEN not in json.dumps(res_save)

    _c, _i, res_detect = await ws("unihome/ecosystem_action", protocol="matter_bridge", action="detect")
    assert "servers" in res_detect and "supervisor_addons" in res_detect

    _c, _i, res_probe = await ws("unihome/ecosystem_action", protocol="matter_bridge", action="probe")
    assert res_probe["probe"]["reachable"] is True and res_probe["devices"][0]["entity_id"] == "light.living"

    _c, _i, res_preview = await ws(
        "unihome/ecosystem_action",
        protocol="matter_bridge",
        action="preview",
        config={"filter": {"mode": "include", "domains": ["light", "switch"]}},
    )
    assert res_preview["endpoint_count"] == 2

    _c, _i, res_exp_hamh = await ws(
        "unihome/ecosystem_action", protocol="matter_bridge", action="export", target="hamh"
    )
    assert res_exp_hamh["target"] == "hamh" and res_exp_hamh["format"] == "json"

    _c, _i, res_exp_ga = await ws(
        "unihome/ecosystem_action", protocol="matter_bridge", action="export", target="google_assistant"
    )
    assert res_exp_ga["target"] == "google_assistant" and "project_id: gcp-home-1" in res_exp_ga["yaml"]

    _c, _i, res_create = await ws("unihome/ecosystem_action", protocol="matter_bridge", action="create")
    assert res_create["bridge"]["id"] == "b-new"

    _c, _i, res_update = await ws(
        "unihome/ecosystem_action",
        protocol="matter_bridge",
        action="update",
        bridge_id="b-new",
        config={"payload": {"name": "Renamed"}},
    )
    assert res_update["bridge"]["name"] == "Renamed"

    _c, _i, res_ctrl = await ws(
        "unihome/ecosystem_action",
        protocol="matter_bridge",
        action="control",
        bridge_id="b-new",
        bridge_action="restart",
    )
    assert res_ctrl["result"]["status"] == "running"

    _c, _i, res_del = await ws(
        "unihome/ecosystem_action", protocol="matter_bridge", action="delete", bridge_id="b-new"
    )
    assert res_del["deleted"] is True

    _c, _i, res_gsync = await ws("unihome/ecosystem_action", protocol="matter_bridge", action="google_sync")
    assert res_gsync["ok"] is True

    # Invalid bridge URL returns invalid_args cleanly.
    _c, _i, res_bad = await ws(
        "unihome/ecosystem_action",
        protocol="matter_bridge",
        action="save",
        config={"base_url": "ftp://bad-host"},
    )
    assert res_bad[0] == "invalid_args"


def test_device_view_slider_and_light_eid_regressions() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    src = (root / "custom_components" / "unihome" / "frontend" / "device-view.js").read_text(encoding="utf-8")
    hero_src = (root / "custom_components" / "unihome" / "frontend" / "device-view-hero.js").read_text(encoding="utf-8")
    assert 'data-mode="light_rgb" data-eid="${esc(eid)}"' in hero_src
    assert 'data-mode="light_fx" data-eid="${esc(eid)}"' in hero_src
    assert "background-clip:padding-box" in src
    assert "calc(16px + (100% - 32px) * var(--p,.5))" in src
