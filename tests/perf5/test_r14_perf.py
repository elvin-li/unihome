"""R14 Lane 3 backend hotspot & registry tests:
- O(1) HA device/area registry index in ``UniHomeRuntime`` + safe fallback for custom/mock registries
- Entity ``area_id`` inheritance onto ``device_registry`` when ``dev.area_id`` and ``room`` are empty
- Custom ``extra["manufacturer"]`` in ``device_info()`` / ``async_register_device()``
- ``zhonghong_hub_row`` auto-wiring hook in ``hubs_payload()``
- ``TransportRouter.snapshot()`` / ``path_summary()`` equivalence with ``explain()`` & ``metrics()``
- ``Hub.cached_value()`` / ``_store()`` & ``UniHomeEntity._on_push()`` zero-churn invariants
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from custom_components.unihome.ecosystems import aqara as aqara_mod
from custom_components.unihome.const import DOMAIN
from tests.ha.conftest import light_info, plug_info
from tests.helpers import add_numbered_lights_plugs, light_plug_harness
from tests.router.fakes import FakeTransport
from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.hub import Hub
from unihome.core.types import DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.router import RouterConfig, TransportRouter


class _PushFake(FakeTransport):
    @property
    def supports_push(self) -> bool:
        return True


async def test_registry_index_zero_scans_invalidation_and_mock_fallback(tmp_path, monkeypatch):
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr

    hass, h = light_plug_harness(str(tmp_path / "reg_idx"))
    devs = add_numbered_lights_plugs(h, 60)
    for i, d in enumerate(devs):
        if i % 3 == 0:
            d.extra["room"] = f"Floor_{i % 4}"

    # Attach a fake HA event bus before setup so registry invalidation listeners subscribe
    bus_listeners: dict[str, list] = {}

    def _async_listen(event_type: str, cb):
        bus_listeners.setdefault(event_type, []).append(cb)
        return lambda: bus_listeners[event_type].remove(cb)

    hass.bus = SimpleNamespace(async_listen=_async_listen)

    entry = await h.setup()
    rt = entry.runtime_data
    dev_reg = dr.async_get(hass)
    area_reg = ar.async_get(hass)

    assert "device_registry_updated" in bus_listeners
    assert "area_registry_updated" in bus_listeners

    # Warm index once
    first = rt.devices_payload()
    assert len(first["devices"]) == 60
    assert first["rooms"] == ["Floor_0", "Floor_1", "Floor_2", "Floor_3"]

    # Count DeviceRegistry.async_get_device calls across repeated devices_payload() and rooms()
    scan_calls = 0
    orig_get_dev = dr.DeviceRegistry.async_get_device

    def _counted_get_dev(self_reg, identifiers):
        nonlocal scan_calls
        scan_calls += 1
        return orig_get_dev(self_reg, identifiers)

    monkeypatch.setattr(dr.DeviceRegistry, "async_get_device", _counted_get_dev)
    for _ in range(5):
        dp = rt.devices_payload()
        rm = rt.rooms()
    assert scan_calls == 0
    assert dp["rooms"] == rm

    # 1) In-place stub DeviceRegistry rename + new area assignment reflects immediately
    target_did = "900001"
    ha_dev = rt._lookup_ha_device(dev_reg, target_did)
    assert ha_dev is not None
    loft = area_reg.async_get_or_create("Loft")
    dev_reg.async_update_device(ha_dev.id, name_by_user="Loft Chandelier", area_id=loft.id)
    row = rt.device_payload(target_did)
    assert row["name"] == "Loft Chandelier"
    assert row["room"] == "Loft"
    assert "Loft" in rt.rooms()
    assert "Loft" in rt.devices_payload()["rooms"]

    # 2) Real-HA style frozen DeviceEntry replacement + bus event invalidation
    replaced = dr.DeviceEntry(
        id=ha_dev.id,
        identifiers=set(ha_dev.identifiers),
        area_id=loft.id,
        name=ha_dev.name,
        model=ha_dev.model,
        manufacturer=ha_dev.manufacturer,
    )
    replaced.name_by_user = " Penthouse Lamp "
    dev_reg.devices[ha_dev.id] = replaced
    for cb in bus_listeners["device_registry_updated"]:
        cb(SimpleNamespace(data={"action": "update", "device_id": ha_dev.id}))
    assert rt._did_to_dev_id is None
    row2 = rt.device_payload(target_did)
    assert row2["name"] == "Penthouse Lamp"
    assert scan_calls == 0  # rebuilt via O(N) pass, still 0 per-device async_get_device scans

    # 3) Area rename reflects immediately
    loft.name = "SkyLoft"
    for cb in bus_listeners["area_registry_updated"]:
        cb(SimpleNamespace(data={"action": "update", "area_id": loft.id}))
    assert rt.device_payload(target_did)["room"] == "SkyLoft"
    assert "SkyLoft" in rt.rooms()

    # 4) Dropping a device invalidates cleanly
    await rt.async_drop_device("900002")
    assert rt._lookup_ha_device(dev_reg, "900002") is None

    # 5) Safe fallback for mock registry without .devices mapping
    stub_calls = []
    mock_dev_reg = SimpleNamespace(
        async_get_device=lambda identifiers: (
            stub_calls.append(identifiers)
            or SimpleNamespace(name_by_user="StubName", area_id="a1")
        )
    )
    mock_area_reg = SimpleNamespace(async_get_area=lambda aid: SimpleNamespace(name="StubArea") if aid == "a1" else None)
    name, room = rt._reg_name_and_room(target_did, rt.hub.device(target_did), _dev_reg=mock_dev_reg, _area_reg=mock_area_reg)
    assert name == "StubName" and room == "StubArea"
    assert stub_calls == [{(DOMAIN, target_did)}]

    await hass.config_entries.async_unload(entry.entry_id)


async def test_entity_area_id_inheritance_and_custom_manufacturer(tmp_path, monkeypatch):
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    hass, h = light_plug_harness(str(tmp_path / "area_mfg"))
    zh_dev = DeviceInfo(
        did="zh_ac_01",
        model="zhonghong.ac.vrf",
        name="VRF Master",
        urn="urn:miot-spec-v2:device:light:0000A001:fake-light:1",
        extra={"manufacturer": "ZhongHong"},
    )
    plain_dev = light_info(did="1001", name="Plain Light", extra={})
    room_dev = plug_info(did="1002", name="Room Plug", extra={"room": "Kitchen", "manufacturer": "  "})
    h.add(TransportKind.XIAOMIHUB, [zh_dev, plain_dev, room_dev])
    h.probe_open.add(("127.0.0.1", 1883))

    entry = await h.setup()
    rt = entry.runtime_data
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    area_reg = ar.async_get(hass)

    # Custom extra["manufacturer"] used instead of hardcoded "Xiaomi"
    assert rt.device_info(zh_dev)["manufacturer"] == "ZhongHong"
    ha_zh = dev_reg.async_get_device({(DOMAIN, "zh_ac_01")})
    assert ha_zh is not None and ha_zh.manufacturer == "ZhongHong"

    # Blank extra["manufacturer"] falls back to model-based manufacturer()
    assert rt.device_info(room_dev)["manufacturer"] == "Xiaomi"
    ha_room = dev_reg.async_get_device({(DOMAIN, "1002")})
    assert area_reg.areas[ha_room.area_id].name == "Kitchen"

    # Entity area_id inheritance when dev.area_id is None and room is empty:
    # Prefer enabled entity over disabled entity
    ha_plain = dev_reg.async_get_device({(DOMAIN, "1001")})
    assert ha_plain.area_id is None
    den_area = area_reg.async_get_or_create("Den")
    attic_area = area_reg.async_get_or_create("Attic")

    e_dis = ent_reg.async_get_or_create(
        "sensor", DOMAIN, "1001_diag", device_id=ha_plain.id, disabled_by=er.RegistryEntryDisabler.USER
    )
    ent_reg.async_update_entity(e_dis.entity_id, area_id=attic_area.id)
    e_en = ent_reg.async_get_or_create("light", DOMAIN, "1001_light_2", device_id=ha_plain.id)
    ent_reg.async_update_entity(e_en.entity_id, area_id=den_area.id)

    rt.async_register_device(rt.hub.device("1001"))
    assert ha_plain.area_id == den_area.id
    assert rt.device_payload("1001")["room"] == "Den"

    # User-assigned device area_id is never overwritten by entity area_id
    office_area = area_reg.async_get_or_create("Office")
    dev_reg.async_update_device(ha_plain.id, area_id=office_area.id)
    rt.async_register_device(rt.hub.device("1001"))
    assert ha_plain.area_id == office_area.id

    # Disabled-only entity fallback + 2-arg async_entries_for_device compatibility
    dev_reg.async_update_device(ha_zh.id, area_id=None)
    monkeypatch.setattr(
        er,
        "async_entries_for_device",
        lambda _reg, dev_id: [SimpleNamespace(area_id=attic_area.id, disabled_by="user")] if dev_id == ha_zh.id else [],
    )
    rt.async_register_device(rt.hub.device("zh_ac_01"))
    assert ha_zh.area_id == attic_area.id

    await hass.config_entries.async_unload(entry.entry_id)


async def test_hubs_payload_wires_zhonghong_hub_row_when_present(tmp_path, monkeypatch):
    hass, h = light_plug_harness(str(tmp_path / "zh_hub"))
    add_numbered_lights_plugs(h, 2)
    entry = await h.setup()
    rt = entry.runtime_data

    rows = rt.transport_rows()
    assert isinstance(rt.hubs_payload(rows).get("zhonghong"), dict)

    monkeypatch.delattr(aqara_mod, "zhonghong_hub_row", raising=False)
    assert "zhonghong" not in rt.hubs_payload(rows)

    captured = {}

    def _fake_zh_row(opts, platforms, transports):
        captured["has_opts"] = isinstance(opts, dict)
        captured["platforms"] = platforms
        captured["transports_len"] = len(list(transports))
        return {"configured": True, "state": "connected", "devices": 4}

    monkeypatch.setattr(aqara_mod, "zhonghong_hub_row", _fake_zh_row, raising=False)
    hubs = rt.hubs_payload(rows)
    assert hubs["zhonghong"] == {"configured": True, "state": "connected", "devices": 4}
    assert captured["has_opts"] is True
    assert isinstance(captured["platforms"], list)
    assert captured["transports_len"] >= 1

    await hass.config_entries.async_unload(entry.entry_id)


def test_router_snapshot_matches_explain_across_all_states():
    bus = EventBus()
    now = [1000.0]
    cfg = RouterConfig(min_samples=2, demote_min_attempts=2, faster_ratio=2.0)

    xh = _PushFake(TransportKind.XIAOMIHUB, bus, reach=["d_local", "d_fast", "d_push", "d_pin", "d_cloud_fb", "d_open"])
    miio = FakeTransport(TransportKind.MIIO_LAN, bus, reach=["d_local", "d_fast", "d_push", "d_pin", "d_cloud_fb"])
    cloud = _PushFake(TransportKind.CLOUD_HTTP, bus, reach=["d_local", "d_fast", "d_push", "d_pin", "d_cloud_fb"])
    r = TransportRouter([xh, miio, cloud], bus, config=cfg, clock=lambda: now[0])

    # 1) d_fast: miio 10x faster than xiaomihub
    for _ in range(3):
        r._ostats("xiaomihub", "d_fast", "write").add_latency(40.0)
        r._ostats("miio_lan", "d_fast", "write").add_latency(2.0)
        r._ostats("xiaomihub", "d_fast", "read").add_latency(40.0)
        r._ostats("miio_lan", "d_fast", "read").add_latency(2.0)

    # 2) d_push: fresh push on xiaomihub
    bus.publish(topics.PROP, PropValue(PropKey("d_push", 2, 1), True, ts=now[0], source=TransportKind.XIAOMIHUB))

    # 3) d_pin: pinned to cloud_http
    r.pin("d_pin", "cloud_http")

    # 4) d_cloud_fb: local paths demoted / open -> falls back to cloud with local_down note
    r._breaker(xh, "d_cloud_fb").force_open()
    for _ in range(3):
        r._ostats("miio_lan", "d_cloud_fb", "write").add_outcome(False, now[0])
        r._ostats("miio_lan", "d_cloud_fb", "read").add_outcome(False, now[0])

    # 5) d_open: only path has open circuit
    r._breaker(xh, "d_open").force_open()

    # 6) d_push_only: unreachable by transports, seen via BLE + CLOUD_MQTT events
    bus.publish(topics.PROP, PropValue(PropKey("d_push_only", 2, 1), 1, ts=now[0], source=TransportKind.BLE))
    bus.publish(topics.EVENT, Event("d_push_only", 4, 1, ts=now[0], source=TransportKind.CLOUD_MQTT))
    now[0] += 0.2
    bus.publish(topics.EVENT, Event("d_push_only", 4, 1, ts=now[0], source=TransportKind.BLE))

    # 7) Multi-channel stats indexing check
    r._stats("xiaomihub@mqtt", "d_local").add_latency(3.5)
    assert "mqtt" in r.metrics("d_local")["xiaomihub"]["channels"]

    all_dids = ["d_local", "d_fast", "d_push", "d_pin", "d_cloud_fb", "d_open", "d_push_only", "d_none"]
    snap = r.snapshot(all_dids)
    for did in all_dids:
        ex = r.explain(did)
        cands = r.candidates(did, "read")
        assert snap[did]["badge"] == ex["badge"], did
        assert snap[did]["reason"] == ex["reason"], did
        expected_order = [r.name_of(t) for t in cands]
        got_order = ([snap[did]["path"], *snap[did]["fallbacks"]] if snap[did]["path"] else [])
        assert got_order == expected_order, did
        assert ex["ops"]["read"]["order"] == expected_order, did


async def test_hub_cached_value_and_entity_unchanged_push_short_circuit(tmp_path):
    hass, h = light_plug_harness(str(tmp_path / "push_fast"))
    add_numbered_lights_plugs(h, 4)
    entry = await h.setup()
    rt = entry.runtime_data
    bus = rt.bus
    hub: Hub = rt.hub

    did = "900001"  # light device (multi-ref light entity + action button entity)
    k_on = PropKey(did, 2, 1)
    k_bri = PropKey(did, 2, 2)

    t0 = time.monotonic()
    bus.publish(topics.PROP, PropValue(k_on, True, 0, ts=t0, source=TransportKind.XIAOMIHUB))
    bus.publish(topics.PROP, PropValue(k_bri, 45, 0, ts=t0, source=TransportKind.XIAOMIHUB))
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert hub.cached_value(did, 2, 1) is True
    assert hub.cached_value(did, 2, 2) == 45
    assert hub.state(did)[(2, 1)] is True and hub.state(did)[(2, 2)] == 45

    # Out-of-order older timestamp and non-zero error code must not overwrite cached_value
    bus.publish(topics.PROP, PropValue(k_bri, 99, 0, ts=t0 - 5.0, source=TransportKind.XIAOMIHUB))
    bus.publish(topics.PROP, PropValue(k_bri, 88, -4004, ts=t0 + 5.0, source=TransportKind.XIAOMIHUB))
    assert hub.cached_value(did, 2, 2) == 45

    light_ent = rt.manager.objects[f"{did}_light_2"]
    snap_before = light_ent._last_snap
    writes_before = light_ent.writes

    # 1,000 unchanged prop pushes -> 0 HA state writes and _last_snap tuple is not reallocated
    for i in range(1000):
        bus.publish(topics.PROP, PropValue(k_bri, 45, 0, ts=t0 + 10.0 + i * 0.001, source=TransportKind.XIAOMIHUB))
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert light_ent.writes == writes_before
    assert light_ent._last_snap is snap_before

    # Real value change -> writes once and updates snapshot
    bus.publish(topics.PROP, PropValue(k_bri, 80, 0, ts=t0 + 20.0, source=TransportKind.XIAOMIHUB))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert light_ent.writes == writes_before + 1
    assert light_ent._last_snap is not snap_before
    assert rt.value(did, 2, 2) == 80

    # devices_payload() avoids redundant router.explain() calls while matching uncached badge output
    explain_calls = 0
    orig_rt_explain = rt.explain

    def _counted_rt_explain(d):
        nonlocal explain_calls
        explain_calls += 1
        return orig_rt_explain(d)

    rt.explain = _counted_rt_explain
    dp = rt.devices_payload()
    assert explain_calls == 0
    for row in dp["devices"]:
        full_ex = orig_rt_explain(row["did"])
        from custom_components.unihome.core import badge as bdg

        assert row["badge"] == bdg.route_badge(row, full_ex, lang=rt.language)

    await hass.config_entries.async_unload(entry.entry_id)
