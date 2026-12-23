"""Regression tests for v0.4.0 runtime, WS API, entity recorder hygiene, AI & migration optimizations."""
from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.unihome import _apply_live_options, const as C
from custom_components.unihome.binary_sensor import UniHomeBinarySensor, UniHomeGatewayConnectivity
from custom_components.unihome.core import filters as flt
from custom_components.unihome.entity import UniHomeEntity
from custom_components.unihome.event import UniHomeEvent
from custom_components.unihome.runtime import UniHomeRuntime
from custom_components.unihome.sensor import _LINK_STAT_COALESCE_S, UniHomeLinkStat
from custom_components.unihome.ws import cloud as ws_cloud
from tests.ha.conftest import FakeConnection, light_info, plug_info
from tests.tha2.conftest import FakeRt
from unihome.ai.client import MAX_IMAGE_BYTES, ChatClient
from unihome.cli.migrate_backup import (
    build_backup_payload,
    compute_backup_sha256,
    list_backup_files,
    save_backup_file,
)
from unihome.cli.migrate_model import EntitySnapshot
from unihome.cli.migrate_refs import scan_references
from unihome.core.entities import EntityDesc, Platform, PropRef
from unihome.core.types import DeviceInfo, TransportKind


# ---------------------------------------------------------------------------
# 1. AI Client: generate_image b64_json > 64KB cap
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ai_generate_image_large_b64_json_over_64kb(monkeypatch: pytest.MonkeyPatch) -> None:
    client = ChatClient(None, "http://127.0.0.1:11434/v1", api_key="k", model="img-model")
    raw_img = b"\x89PNG\r\n\x1a\n" + b"A" * 120_000
    assert len(raw_img) <= MAX_IMAGE_BYTES
    b64 = base64.b64encode(raw_img).decode("ascii")
    payload = json.dumps({"data": [{"b64_json": b64, "revised_prompt": "hi"}]}).encode("utf-8")
    assert len(payload) > 65_536

    recorded_caps: list[int] = []

    async def fake_once_bytes(self, method: str, url: str, body: dict, timeout: float, max_bytes: int):
        recorded_caps.append(max_bytes)
        return payload[:max_bytes], "application/json"

    monkeypatch.setattr(ChatClient, "_once_bytes", fake_once_bytes)
    img_bytes, mime, revised = await client.generate_image("draw cat")
    assert mime == "image/png"
    assert revised == "hi"
    assert img_bytes == raw_img
    assert recorded_caps == [(MAX_IMAGE_BYTES * 4) // 3 + 65_536]


# ---------------------------------------------------------------------------
# 2. Cloud WS: logout & import_xh trigger single reload / write
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ws_cloud_logout_single_reload_and_import_xh_single_write(
    hass, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = SimpleNamespace(
        entry_id="ce_cloud",
        domain=C.DOMAIN,
        options={"auto_import_xh": True, C.CONF_MODE: "local"},
        data={},
    )
    account = SimpleNamespace(
        async_logout=AsyncMock(),
        async_import_xiaomi_home=AsyncMock(return_value=True),
        credentials=None,
        user_id="",
        region="cn",
        client_id="cid1",
    )
    rt = SimpleNamespace(
        entry=entry,
        account=account,
        applied_mode="local",
        applied_options=dict(entry.options),
        cloud_payload=lambda: {"logged_in": False},
        panel_push=lambda *_a: None,
        push=lambda *_a: None,
    )
    hass.data.setdefault(C.DOMAIN, {})["ce_cloud"] = rt

    updates: list[tuple[dict, dict]] = []

    def fake_update_entry(ent, *, data=None, options=None):
        updates.append((dict(data or {}), dict(options or {})))
        if options is not None:
            ent.options = options
        if data is not None:
            ent.data = data

    reloads: list[str] = []

    async def fake_locked_reload(_hass, eid: str) -> None:
        reloads.append(eid)

    monkeypatch.setattr(hass.config_entries, "async_update_entry", fake_update_entry, raising=False)
    monkeypatch.setattr("custom_components.unihome.async_locked_reload", fake_locked_reload)
    monkeypatch.setattr(ws_cloud, "_need_cloud_rt", lambda *_a: rt)

    conn = FakeConnection()
    ws_cloud.ws_cloud_logout(hass, conn, {"id": 1, "type": "unihome/cloud_logout"})
    await hass.async_block_till_done()
    assert len(reloads) == 1
    assert len(updates) == 1
    assert rt.applied_options["auto_import_xh"] is False

    # Now test ws_cloud_import_xh does single update + single reload
    updates.clear()
    reloads.clear()
    entry.options = {"auto_import_xh": False}
    entry.data = {C.CONF_MODE: "local"}
    rt.applied_options = dict(entry.options)
    rt.applied_mode = "local"

    conn2 = FakeConnection()
    ws_cloud.ws_cloud_import_xh(
        hass, conn2, {"id": 2, "type": "unihome/cloud_import_xh", "user_id": "12345", "region": "cn"}
    )
    await hass.async_block_till_done()
    assert len(updates) == 1
    assert len(reloads) == 0  # async_update_entry handles the single reload via options/data listener
    assert updates[0][1]["auto_import_xh"] is True
    assert updates[0][0][C.CONF_MODE] == C.MODE_CLOUD


# ---------------------------------------------------------------------------
# 3. Live-options diffing: unchanged subsystems are untouched
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_apply_live_options_diffs_changed_keys_only(hass) -> None:
    calls: list[str] = []

    class _RecorderMgr:
        async def apply_options_if_needed(self, *_a):
            calls.append("lg")

    class _RecorderVideo:
        async def apply_options_if_needed(self, *_a):
            calls.append("video")

    class _RecorderAi:
        async def apply_options(self, *_a):
            calls.append("ai")

    class _RecorderSgcc:
        async def start(self):
            calls.append("sgcc")

    rt = SimpleNamespace(
        entry=SimpleNamespace(entry_id="ce1"),
        applied_mode="hybrid",
        applied_options={
            "filters": {"include": []},
            "pins": {},
            "display": {},
            "ai": {"enabled": False},
            "light_groups": [],
            "ble_discovery": {},
            "ble_ssh_proxies": [],
            "sgcc": {"enabled": False},
            "video": {"enabled": False},
            "log_level": "warning",
        },
        pins={},
        stack=SimpleNamespace(set_pins=lambda *_a: calls.append("stack.set_pins")),
        router=SimpleNamespace(apply_pins=lambda *_a: calls.append("router.apply_pins")),
        apply_pins=lambda: calls.append("apply_pins"),
        async_apply_filters=AsyncMock(side_effect=lambda *_a: calls.append("async_apply_filters")),
        async_apply_display=AsyncMock(side_effect=lambda *_a: calls.append("async_apply_display")),
        apply_ble_discovery_options=lambda *_a: calls.append("apply_ble_discovery"),
        async_reload_router_ble_proxies=AsyncMock(side_effect=lambda: calls.append("ble_ssh_proxies")),
        lg_mgr=_RecorderMgr(),
        video=_RecorderVideo(),
        ai=_RecorderAi(),
        sgcc=_RecorderSgcc(),
        push=lambda *_a: None,
        status_payload=lambda: {},
    )

    new_opts = dict(rt.applied_options)
    new_opts["filters"] = {"exclude": ["1001"]}
    entry = SimpleNamespace(entry_id="ce1", options=new_opts, data={C.CONF_MODE: "hybrid"}, runtime_data=rt)
    await _apply_live_options(hass, entry)

    assert calls == ["async_apply_filters"]


# ---------------------------------------------------------------------------
# 4. UniHomeBinarySensor: zero event-loop load_customizes & Gateway _unrecorded_attributes
# ---------------------------------------------------------------------------


def test_binary_sensor_uses_desc_options_motion_timeout_and_gateway_unrecorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(*_a, **_kw):
        raise AssertionError("load_customizes must not be called when motion_timeout is in desc.options")

    monkeypatch.setattr("unihome.core.customizes.store.load_customizes", _boom)

    d = EntityDesc(
        key="motion",
        name="Motion",
        platform=Platform.BINARY_SENSOR,
        siid=2,
        device_class="motion",
        props={"on": PropRef(2, 1)},
        options={"motion_timeout": 90},
    )
    bs = UniHomeBinarySensor(FakeRt(), DeviceInfo(did="m1", model="lumi.sensor_motion.v2"), d, False)
    assert bs._motion_timeout == 90

    assert UniHomeGatewayConnectivity._unrecorded_attributes == (
        UniHomeEntity._unrecorded_attributes
        | frozenset({"host", "port", "state", "devices", "reconnects"})
    )


# ---------------------------------------------------------------------------
# 5. UniHomeLinkStat: 60s coalesce + RSSI (3 dBm) & latency deadbands
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_link_stat_60s_coalesce_and_deadband(hass) -> None:
    assert _LINK_STAT_COALESCE_S == 60.0
    rt = FakeRt()
    rt.hass = hass
    cur_extra = {"rssi": -60}
    cur_route = {"p50_ms": 50.0, "path": "xiaomihub"}
    rt.hub.device = lambda _did: SimpleNamespace(extra=cur_extra)
    rt.route = lambda _did: dict(cur_route)

    writes: list[tuple] = []
    rssi_desc = EntityDesc(key="link_rssi", name="RSSI", platform=Platform.SENSOR, siid=0, options={"stat": "rssi"})
    rssi = UniHomeLinkStat(rt, DeviceInfo(did="d1", model="m"), rssi_desc, False)
    rssi.hass = hass
    rssi.async_write_ha_state = lambda: writes.append((rssi.available, rssi.native_value))

    # First read sets baseline
    assert rssi.available is True
    assert rssi.native_value == -60
    rssi._last_avail = rssi.available
    rssi._last_val = -60
    rssi._last_write_ts = time.monotonic()

    # Change within 3 dBm deadband -> no coalesce timer scheduled
    cur_extra["rssi"] = -62
    rssi._on_push("device", None)
    assert rssi._coalesce_handle is None

    # Change >= 3 dBm -> schedules timer once; second push returns early without cancelling
    cur_extra["rssi"] = -65
    rssi._on_push("device", None)
    h1 = rssi._coalesce_handle
    assert h1 is not None
    cur_extra["rssi"] = -70
    rssi._on_push("device", None)
    assert rssi._coalesce_handle is h1
    rssi._flush_coalesced_write()
    assert writes == [(True, -70)]

    # Latency deadband: max(1.0, 10%)
    lat_desc = EntityDesc(key="link_latency", name="Latency", platform=Platform.SENSOR, siid=0, options={"stat": "latency"})
    lat = UniHomeLinkStat(rt, DeviceInfo(did="d1", model="m"), lat_desc, False)
    lat.hass = hass
    lat.async_write_ha_state = lambda: None
    assert lat.available is True
    assert lat.native_value == 50.0
    lat._last_avail = lat.available
    lat._last_val = 50.0
    lat._last_write_ts = time.monotonic()
    cur_route["p50_ms"] = 53.0  # < 5.0 (10%)
    lat._on_push("device", None)
    assert lat._coalesce_handle is None
    cur_route["p50_ms"] = 56.0  # >= 5.0
    lat._on_push("device", None)
    assert lat._coalesce_handle is not None
    lat._coalesce_handle.cancel()


# ---------------------------------------------------------------------------
# 6. UniHomeEvent: volatile payload keys unrecorded without MATCH_ALL
# ---------------------------------------------------------------------------


def test_event_unrecorded_attributes() -> None:
    unrec = UniHomeEvent._unrecorded_attributes
    for k in ("received_at", "arguments", "source", "source_name", "angle", "side", "key_id", "arg_1", "arg_32"):
        assert k in unrec
    assert "event_type" not in unrec


# ---------------------------------------------------------------------------
# 7. Compiled filter parity in UniHomeRuntime._judge
# ---------------------------------------------------------------------------


def test_runtime_judge_compiled_filter_parity() -> None:
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.filters = flt.normalize(
        {
            "homes": ["home_a"],
            "models": {"mode": "include", "items": ["yeelink.light.lamp1"]},
            "devices": {"mode": "exclude", "items": ["1002"]},
        }
    )
    rt._compiled_filters = None
    rt.excluded = set()
    devs = {
        "1001": SimpleNamespace(did="1001", model="yeelink.light.lamp1", name="Lamp", room="Study", extra={"home": "home_a"}),
        "1002": SimpleNamespace(did="1002", model="yeelink.light.lamp1", name="Excluded", room="Study", extra={"home": "home_a"}),
        "1003": SimpleNamespace(did="1003", model="lumi.plug.v1", name="Plug", room="Study", extra={"home": "home_a"}),
        "1004": SimpleNamespace(did="1004", model="yeelink.light.lamp1", name="OtherHome", room="Study", extra={"home": "home_b"}),
    }
    rt.hub = SimpleNamespace(device=lambda did: devs.get(did))
    for did, info in devs.items():
        # _judge returns True when filters DROP the device (inverse of flt.included)
        assert rt._judge(did) is (did not in flt.included([info], rt.filters))
    assert rt._judge("1001") is False
    assert rt._judge("1002") is True
    assert rt._judge("1003") is True
    assert rt._judge("1004") is True


# ---------------------------------------------------------------------------
# 8. migrate_refs hex32 device_id fast match & backup retention
# ---------------------------------------------------------------------------


def test_migrate_refs_hex32_fast_match_and_backup_retention(tmp_path: Path) -> None:
    hex_did = "0123456789abcdef0123456789abcdef"
    reg_id = "fedcba9876543210fedcba9876543210"
    nonhex_did = "custom-dev-id-1"
    (tmp_path / "automations.yaml").write_text(
        f"- alias: t\n  trigger:\n    - platform: device\n      device_id: {hex_did}\n"
        f"    - entity_id: {reg_id}\n    - device_id: {nonhex_did}\n",
        encoding="utf-8",
    )
    se = EntitySnapshot(
        entity_id="light.test_lamp",
        unique_id="u1",
        platform="xiaomi_home",
        registry_id=reg_id,
    )
    refs = scan_references(
        tmp_path,
        ["light.test_lamp"],
        source_entities=[se],
        device_matches={
            hex_did: {"target_device_id": "target_hex"},
            nonhex_did: {"target_device_id": "target_nonhex"},
        },
    )
    by_type = {(r["ref_type"], r.get("device_id") or r.get("registry_id")): r for r in refs}
    assert by_type[("device_id", hex_did)]["locations"][0]["count"] == 1
    assert by_type[("device_id", nonhex_did)]["locations"][0]["count"] == 1
    assert by_type[("entity_registry_id", reg_id)]["locations"][0]["count"] == 1

    # Verify auto-backup retention prunes untagged backups > 10 while keeping tagged ones
    tagged = build_backup_payload(
        sources=["xiaomi_home"], entity_snapshots=[], device_snapshots=[], entry_snapshots=[], tag="keep_me"
    )
    save_backup_file(tmp_path, tagged)
    for i in range(12):
        b = build_backup_payload(
            sources=["xiaomi_home"], entity_snapshots=[], device_snapshots=[], entry_snapshots=[], tag=None
        )
        b["backup_id"] = f"mig_20260101T0000{i:02d}Z_abcdef"
        b["created_at"] = f"2026-01-01T00:00:{i:02d}Z"
        b["sha256"] = compute_backup_sha256(b)
        save_backup_file(tmp_path, b)
    rows = list_backup_files(tmp_path)
    assert any(r["tag"] == "keep_me" for r in rows)
    assert sum(1 for r in rows if not r.get("tag")) == 10


# ---------------------------------------------------------------------------
# 9. async_poll_once: CloudMqttTransport.has_push & sleepy skip & batching
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_async_poll_once_cloud_mqtt_has_push_sleepy_skip_and_batch(hass) -> None:
    batched_calls: list[list[tuple[str, int, int]]] = []

    class _FakeCloudMqttTransport:
        kind = TransportKind.CLOUD_MQTT
        supports_push = True
        health = SimpleNamespace(connected=True)

        def has_push(self, did: str) -> bool:
            return did == "mqtt_push_did"

    class _FakeHub:
        def __init__(self, infos):
            self.devices = infos

        def sources_view(self, did: str) -> dict:
            return {"cloud_http": object()} if did != "mqtt_push_did" else {"cloud_mqtt": object(), "cloud_http": object()}

        def is_sleepy_or_passive_device(self, did: str) -> bool:
            return did == "sleepy_did"

        def spec_for(self, _did: str):
            return SimpleNamespace(
                iter_props=lambda: [SimpleNamespace(siid=2, piid=1, readable=True, urn=SimpleNamespace(name="on"))]
            )

        def get_props(self, keys):
            batched_calls.append([(k.did, k.siid, k.piid) for k in keys])
            return {k: SimpleNamespace(value=1) for k in keys}

    class _FakeRouter:
        def has_recent_push(self, did: str, window_s: float | None = None) -> bool:
            return False

        def preferred(self, _did: str):
            return "cloud_http", False

        def snapshot(self, _did: str) -> dict:
            return {"path": "cloud_http"}

    infos = {
        "mqtt_push_did": light_info(did="mqtt_push_did"),
        "sleepy_did": plug_info(did="sleepy_did", protocol="ble"),
        "cloud_did_1": light_info(did="cloud_did_1"),
        "cloud_did_2": plug_info(did="cloud_did_2"),
    }

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = hass
    rt.entry = SimpleNamespace(options={})
    rt.hub = _FakeHub(infos)
    rt.router = _FakeRouter()
    rt.stack = SimpleNamespace(transports=[_FakeCloudMqttTransport()])
    rt._poll_every = 30.0
    rt._poll_interval = 60.0
    rt._last_poll = {}
    rt._meter_last_poll = {}
    rt._meter_cooldown = 300.0
    rt.filters = {}
    rt._compiled_filters = None
    rt.excluded = set()
    rt._energy_meter = None
    rt.view = lambda _did: {"online": True}
    rt._pollable_keys = lambda did: [(2, 1), (2, 2)]
    rt._meter_props_for = lambda _did: []
    rt.notify = lambda *_a, **_kw: None
    rt.manager = SimpleNamespace(infos=infos)

    await rt.async_poll_once()
    assert len(batched_calls) == 1
    polled_dids = {did for did, _s, _p in batched_calls[0]}
    assert polled_dids == {"cloud_did_1", "cloud_did_2"}
