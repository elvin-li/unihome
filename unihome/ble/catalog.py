"""Per-model BLE (MiBeacon) and Mesh catalogs.

Model data is the XG3 device catalog (:mod:`unihome.transports.gateway_root.converters.catalog`,
MIT data, UniHome code). This module adds the BLE view of it:

* :func:`decode_for_model` decodes one MiBeacon object the way the model's catalog entry says,
  onto UniHome's fixed virtual BLE spec (:mod:`.objects`). Models or object ids the catalog does
  not cover return ``None`` so the caller falls back to the generic decoder.
* :func:`ble_entities` / :func:`mesh_entities` give per-model HA entity sets
  (:class:`unihome.core.entities.EntityDesc`). BLE entities point at the virtual spec; Mesh
  devices and Mesh groups speak MIoT, so their entities use the real ``(siid, piid)``.
* :func:`ble_models` / :func:`mesh_models` list the catalog for the panel.

Lookup accepts the product id (``1371``, ``"1371"``) or the MIoT model
(``"miaomiaoce.sensor_ht.t2"``). Unknown Mesh models use the catalog's default Mesh entry
(one switch on ``2.p.1``).
"""
from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from functools import lru_cache
from typing import Any

from unihome.core.codes import LOCK_ACTIONS
from unihome.core.entities import EntityDesc, EventRef, Platform, PropRef
from unihome.transports.gateway_root.converters import catalog as _cat
from unihome.transports.gateway_root.converters import semantics as _sem

from .objects import DOOR_ALERTS, EVENTS, PROPS, Reading

# catalog attribute -> virtual spec key (see objects.PROPS)
ATTR_KEYS: dict[str, str] = {
    "temperature": "temperature",
    "humidity": "humidity",
    "illuminance": "illuminance",
    "moisture": "soil_moisture",
    "conductivity": "conductivity",
    "battery": "battery",
    "formaldehyde": "formaldehyde",
    "supply": "consumable",
    "water_leak": "moisture_leak",
    "smoke": "smoke",
    "gas": "gas",
    "idle_time": "no_motion_seconds",
    "light": "bright",
    "contact": "door_open",
    "door": "door_open",
    "opening": "door_open",
    "lock": "locked",
    "motion": "motion",
    "occupancy": "motion",
    "rssi": "rssi",
    "power": "switch",
    "sleep": "sleep",
    "co2": "co2",
    "pressure": "pressure",
    "pm25": "pm25",
    "pm10": "pm10",
    "voltage": "voltage",
    "battery_low": "battery_low",
    "occupancy_close_range": "occupancy_close_range",
    "door_left_open": "door_left_open",
    "tamper": "tamper",
    "door_stuck": "door_stuck",
    "knock": "knock",
    "lock_action": "lock_action",
    "lock_method": "lock_method",
    "lock_key_id": "lock_key_id",
    "lock_position": "lock_position",
    "lock_error": "lock_error",
    "no_one_duration": "no_one_minutes",
    "has_someone_duration": "has_someone_minutes",
    "battery_level": "battery",
    "co_two": "co2",
    "no_motion_duration": "no_motion_seconds",
    "no-one-duration": "no_one_minutes",
    "has-someone-duration": "has_someone_minutes",
}
# upstream convention is "on = unlocked"; the virtual spec says "locked"
INVERTED = {"lock"}
BINARY_KEYS = {"battery_low", "moisture_leak", "smoke", "gas", "bright", "door_open", "locked", "motion",
               "switch", "sleep", "armed", "occupancy_close_range", "door_left_open",
               "tamper", "door_stuck", "knock"}
BINARY_CLASS = {"battery_low": "battery", "moisture_leak": "moisture", "smoke": "smoke", "gas": "gas", "bright": "light",
                "door_open": "door", "locked": "lock", "motion": "motion", "switch": "power",
                "sleep": None, "occupancy_close_range": "occupancy", "door_left_open": "problem",
                "tamper": "tamper", "door_stuck": "problem", "knock": "vibration"}
SENSOR_ATTR = {"soil_moisture": "moisture", "consumable": "supply", "no_motion_seconds": "idle_time"}


def lookup(model: str | int | None, *kinds: str) -> _cat.Profile | None:
    hit = _cat.lookup(model)
    if hit is None:
        return None
    prof, info = hit
    if kinds and info.kind not in kinds:
        return None
    return prof


def ble_profile(model: str | int | None) -> _cat.Profile | None:
    return lookup(model, "ble")


def mesh_profile(model: str | int | None, *, default: bool = True) -> _cat.Profile | None:
    prof = lookup(model, "mesh", "mesh_group")
    if prof is None and default:
        prof = _cat.default("mesh")
    return prof


def is_mesh_group(model: str | int | None) -> bool:
    return lookup(model, "mesh_group") is not None


def ble_models() -> Iterator[_cat.ModelInfo]:
    return _cat.models("ble")


def mesh_models(*, groups: bool = True) -> Iterator[_cat.ModelInfo]:
    yield from _cat.models("mesh")
    if groups:
        yield from _cat.models("mesh_group")


# ------------------------------------------------------------------ decoding

# Standalone BLE-only EID index built lazily once from ``_cat.load()``.
# Holds zero ``Profile`` / ``ModelInfo`` references so ``_cat.clear_cache()``
# reclaims non-BLE profiles without triggering catalog reloads on BLE packets.
_BLE_EID_TABLE: dict[str | int, dict[int, tuple[_cat.Conv, ...]]] | None = None
_BYTES_SAFE_CONVS = frozenset({
    "BLEMathConv",
    "BLEFloatConv",
    "BLETempHumi",
    "BLEToothbrush",
    "BLEKettle",
    "BLEDoor",
    "BLEFinger",
    "BLELock",
    "BLELockAction",
    "BLELockError",
    "BLELockDoorbell",
})


def _ble_eid_table() -> dict[str | int, dict[int, tuple[_cat.Conv, ...]]]:
    global _BLE_EID_TABLE
    if _BLE_EID_TABLE is not None:
        return _BLE_EID_TABLE
    cat = _cat.load()
    by_prof: dict[int, dict[int, tuple[_cat.Conv, ...]]] = {}
    table: dict[str | int, dict[int, tuple[_cat.Conv, ...]]] = {}
    for mapping in (cat._by_lower, cat._by_alias, cat._by_model):
        for k, (prof, mi) in mapping.items():
            if mi.kind != "ble":
                table.pop(k, None)
                continue
            pid = id(prof)
            by_eid = by_prof.get(pid)
            if by_eid is None:
                idx: dict[int, list[_cat.Conv]] = {}
                for c in prof.spec:
                    if isinstance(c.mi, int) and not isinstance(c.mi, bool):
                        idx.setdefault(c.mi, []).append(c)
                by_eid = {eid_k: tuple(v) for eid_k, v in idx.items()}
                by_prof[pid] = by_eid
            table[k] = by_eid
    _BLE_EID_TABLE = table
    return table


@lru_cache(maxsize=256, typed=True)
def _rodata_ble_convs_map(model_key: str | int) -> dict[int, tuple[_cat.Conv, ...]] | None:
    prof = ble_profile(model_key)
    if prof is None:
        return None
    idx: dict[int, list[_cat.Conv]] = {}
    for c in prof.spec:
        if isinstance(c.mi, int) and not isinstance(c.mi, bool):
            idx.setdefault(c.mi, []).append(c)
    return {eid_k: tuple(v) for eid_k, v in idx.items()}


def is_ble_catalog_ready() -> bool:
    """Return True when BLE catalog lookups will not trigger synchronous gzip decompression."""
    return _BLE_EID_TABLE is not None or _cat.is_loaded()


def _ble_convs_map(model: str | int | None) -> dict[int, tuple[_cat.Conv, ...]] | None:
    if model is None or model == "":
        return None
    if _BLE_EID_TABLE is None and _cat._use_rodata():
        return _rodata_ble_convs_map(model)
    if _BLE_EID_TABLE is None and not _cat.is_loaded():
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            return None
    table = _ble_eid_table()
    hit = table.get(model)
    if hit is None and isinstance(model, str):
        if model.isascii() and model.isdigit():
            hit = table.get(int(model))
        if hit is None:
            hit = table.get(model.lower())
    return hit


def resolve_ble_convs(model: str | int | None, pdid: int | None, eid: int) -> tuple[_cat.Conv, ...]:
    """Resolve BLE catalog converters for ``(model, pdid, eid)`` without retaining Profile refs."""
    if model:
        m_map = _ble_convs_map(model)
        if m_map is not None:
            convs = m_map.get(eid)
            if convs:
                return convs
    if pdid:
        p_map = _ble_convs_map(pdid)
        if p_map is not None:
            convs = p_map.get(eid)
            if convs:
                return convs
    return ()


def decode_convs(convs: tuple[_cat.Conv, ...], data: bytes) -> list[Reading]:
    """Decode one MiBeacon object payload using resolved catalog converters."""
    out: list[Reading] = []
    seen: set[str] = set()
    hexdata: str | None = None
    for conv in convs:
        if conv.conv == "BLEBattery2691":
            if data:
                bat = data[0]
                if 0 <= bat <= 100 and "battery" not in seen:
                    seen.add("battery")
                    out.append(Reading("battery", bat, "prop"))
            continue
        if conv.conv == "BLEByteConv":
            attrs = {conv.attr: data[0]} if data else {}
        elif conv.conv in _BYTES_SAFE_CONVS:
            attrs = _sem.decode(conv, data)
        else:
            if hexdata is None:
                hexdata = data.hex()
            attrs = _sem.decode(conv, hexdata)
        action = attrs.pop("action", None)
        if action is not None:
            out.append(Reading("action", {"action": str(action)}, "event"))
        if conv.attr == "action":
            continue
        for attr, value in attrs.items():
            key = ATTR_KEYS.get(attr)
            if key is None or key in seen or value is None:
                continue
            if attr in INVERTED and isinstance(value, bool):
                value = not value
            if key in BINARY_KEYS and not isinstance(value, bool):
                continue
            if conv.conv == "BLEMathConv" and isinstance(value, float) and conv.params.get("round") is None:
                value = round(value, 6)
            if key in ("battery", "consumable") and isinstance(value, int) and not isinstance(value, bool):
                value = min(100, max(0, value))
            seen.add(key)
            out.append(Reading(key, value, "prop"))
            if (
                key == "no_motion_seconds"
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
                and value > 0
                and "motion" not in seen
            ):
                seen.add("motion")
                out.append(Reading("motion", False, "prop"))
            elif key == "no_one_minutes" and isinstance(value, (int, float)) and not isinstance(value, bool) \
                    and value > 0 and "motion" not in seen:
                seen.add("motion")
                out.append(Reading("motion", False, "prop"))
            elif key == "has_someone_minutes" and isinstance(value, (int, float)) and not isinstance(value, bool) \
                    and value > 0 and "motion" not in seen:
                seen.add("motion")
                out.append(Reading("motion", True, "prop"))
    return out


def decode_for_model(model: str | int | None, eid: int, data: bytes) -> list[Reading] | None:
    """Decode one object with the model's catalog entry; ``None`` when the catalog has none."""
    by_eid = _ble_convs_map(model)
    if by_eid is None:
        return None
    convs = by_eid.get(eid)
    if not convs:
        return None
    return decode_convs(convs, data)


# ------------------------------------------------------------------ entities

def _ref(key: str) -> PropRef:
    return PropRef(*PROPS[key])


def _virtual_entities(prof: _cat.Profile) -> tuple[list[EntityDesc], set[str]]:
    out: list[EntityDesc] = []
    attrs: set[str] = set()
    keys: set[str] = set()
    for conv in prof.spec:
        if not isinstance(conv.mi, int) or isinstance(conv.mi, bool):
            continue
        produced = [conv.attr]
        if conv.conv == "BLETempHumi":
            produced = ["temperature", "humidity"]
        elif conv.conv == "BLEKettle":
            produced = ["power", "temperature"]
        elif conv.conv == "BLEDoor":
            produced = ["contact"]
        for attr in produced:
            key = ATTR_KEYS.get(attr)
            if key is None or key in keys or key == "rssi":
                continue
            keys.add(key)
            attrs.add(attr)
            disabled = (conv.entity or {}).get("enabled") is False
            if key in BINARY_KEYS:
                dc = BINARY_CLASS.get(key)
                # HA "lock" on = unlocked, virtual "locked" true = locked; "door_open" true = open
                inv = False if key == "door_open" else (key == "locked")
                out.append(EntityDesc(Platform.BINARY_SENSOR, attr, attr.replace("_", " ").capitalize(),
                                      PROPS[key][0], props={"value": _ref(key)}, device_class=dc,
                                      options={"invert": inv, "xg3": conv.conv}, disabled=disabled))
            else:
                name = SENSOR_ATTR.get(key, attr)
                dc, unit, sc = _sem.SENSOR_CLASSES.get(name, (None, None, None))
                opts: dict[str, Any] = {"xg3": conv.conv}
                if sc:
                    opts["state_class"] = sc
                out.append(EntityDesc(Platform.SENSOR, attr, attr.replace("_", " ").capitalize(),
                                      PROPS[key][0], props={"value": _ref(key)}, device_class=dc,
                                      unit=unit, options=opts, disabled=disabled))
    return out, attrs


def _virtual_actions(prof: _cat.Profile) -> list[str]:
    types: list[str] = []
    for conv in prof.spec:
        if not isinstance(conv.mi, int) or isinstance(conv.mi, bool):
            continue
        if not (_sem.is_action(conv) or conv.attr == "action"):
            continue
        for t in _sem.event_types(conv):
            if t not in types:
                types.append(t)
    return types


def _passive_sensor_desc(
    key: str,
    name: str,
    device_class: str | None = None,
    unit: str | None = None,
) -> EntityDesc:
    return EntityDesc(
        Platform.SENSOR,
        key,
        name,
        PROPS[key][0],
        props={"value": _ref(key)},
        device_class=device_class,
        unit=unit,
        options={"state_class": "measurement"},
    )


def _passive_binary_desc(
    key: str,
    name: str,
    device_class: str | None = None,
) -> EntityDesc:
    return EntityDesc(
        Platform.BINARY_SENSOR,
        key,
        name,
        PROPS[key][0],
        props={"value": _ref(key)},
        device_class=device_class,
        options={"invert": False},
    )


def _passive_ble_entities(model: str) -> list[EntityDesc]:
    m = model.lower()
    if m.startswith(("atc.", "pvvx.")):
        return [
            _passive_sensor_desc("temperature", "Temperature", "temperature", "°C"),
            _passive_sensor_desc("humidity", "Humidity", "humidity", "%"),
            _passive_sensor_desc("battery", "Battery", "battery", "%"),
            _passive_sensor_desc("voltage", "Voltage", "voltage", "V"),
        ]
    if m.startswith("qingping."):
        return [
            _passive_sensor_desc("temperature", "Temperature", "temperature", "°C"),
            _passive_sensor_desc("humidity", "Humidity", "humidity", "%"),
            _passive_sensor_desc("pressure", "Pressure", "pressure", "hPa"),
            _passive_sensor_desc("pm25", "PM2.5", "pm25", "µg/m³"),
            _passive_sensor_desc("pm10", "PM10", "pm10", "µg/m³"),
            _passive_sensor_desc("co2", "CO2", "carbon_dioxide", "ppm"),
            _passive_sensor_desc("illuminance", "Illuminance", "illuminance", "lx"),
            _passive_sensor_desc("battery", "Battery", "battery", "%"),
            _passive_binary_desc("door_open", "Door", "door"),
            _passive_binary_desc("motion", "Motion", "motion"),
        ]
    if m == "switchbot.contact":
        return [
            _passive_binary_desc("door_open", "Door", "door"),
            _passive_binary_desc("motion", "Motion", "motion"),
            _passive_binary_desc("bright", "Light", "light"),
            _passive_sensor_desc("battery", "Battery", "battery", "%"),
        ]
    if m == "switchbot.motion":
        return [
            _passive_binary_desc("motion", "Motion", "motion"),
            _passive_binary_desc("bright", "Light", "light"),
            _passive_sensor_desc("battery", "Battery", "battery", "%"),
        ]
    if m == "switchbot.water_leak":
        return [
            _passive_binary_desc("moisture_leak", "Moisture", "moisture"),
            _passive_sensor_desc("battery", "Battery", "battery", "%"),
        ]
    if m.startswith("switchbot."):
        ents = [
            _passive_sensor_desc("temperature", "Temperature", "temperature", "°C"),
            _passive_sensor_desc("humidity", "Humidity", "humidity", "%"),
            _passive_sensor_desc("battery", "Battery", "battery", "%"),
        ]
        if "co2" in m:
            ents.append(_passive_sensor_desc("co2", "CO2", "carbon_dioxide", "ppm"))
        return ents
    if m.startswith("bthome."):
        from .bthome import SIID_BINARY, SIID_NUMERIC

        return [
            EntityDesc(Platform.SENSOR, "temperature", "Temperature", SIID_NUMERIC, props={"value": PropRef(SIID_NUMERIC, 0x02)}, device_class="temperature", unit="°C", options={"state_class": "measurement"}),
            EntityDesc(Platform.SENSOR, "humidity", "Humidity", SIID_NUMERIC, props={"value": PropRef(SIID_NUMERIC, 0x03)}, device_class="humidity", unit="%", options={"state_class": "measurement"}),
            EntityDesc(Platform.SENSOR, "pressure", "Pressure", SIID_NUMERIC, props={"value": PropRef(SIID_NUMERIC, 0x04)}, device_class="pressure", unit="hPa", options={"state_class": "measurement"}),
            EntityDesc(Platform.SENSOR, "battery", "Battery", SIID_NUMERIC, props={"value": PropRef(SIID_NUMERIC, 0x01)}, device_class="battery", unit="%", options={"state_class": "measurement"}),
            EntityDesc(Platform.BINARY_SENSOR, "opening", "Opening", SIID_BINARY, props={"value": PropRef(SIID_BINARY, 0x11)}, device_class="opening", options={"invert": False}),
            EntityDesc(Platform.BINARY_SENSOR, "motion", "Motion", SIID_BINARY, props={"value": PropRef(SIID_BINARY, 0x21)}, device_class="motion", options={"invert": False}),
            EntityDesc(Platform.BINARY_SENSOR, "moisture", "Moisture", SIID_BINARY, props={"value": PropRef(SIID_BINARY, 0x20)}, device_class="moisture", options={"invert": False}),
        ]
    return []


def ble_entities(model: str | int | None) -> list[EntityDesc]:
    """Entity set for a BLE model; ``[]`` when the catalog does not know it."""
    prof = ble_profile(model)
    if prof is None:
        return _passive_ble_entities(model) if isinstance(model, str) else []
    out, attrs = _virtual_entities(prof)
    # MIoT-addressed items (MiBeacon v2 devices that also report spec properties)
    miot = replace(prof, spec=tuple(c for c in prof.spec
                                    if not isinstance(c.mi, int) and c.attr not in attrs))
    keys = {e.key for e in out}
    out.extend(e for e in _sem.build_entities(miot) if e.key not in keys and e.platform is not Platform.EVENT)
    act = _merge_actions(_virtual_actions(prof), _sem.action_entity(miot))
    if act is not None:
        out.append(act)
    return out


def _merge_actions(virtual: list[str], miot: EntityDesc | None) -> EntityDesc | None:
    if not virtual and miot is None:
        return None
    events: dict[str, EventRef] = {}
    event_map: dict[str, list[str]] = {}
    event_arg_maps: dict[str, tuple[int, dict[Any, str]]] = {}
    types: list[str] = []
    if virtual:
        ref = EventRef(*EVENTS["action"])
        events["event"] = ref
        event_map[f"{ref.siid}.{ref.eiid}"] = list(virtual)
        types.extend(virtual)
    if miot is not None:
        for ref in miot.events.values():
            events["event" if not events else f"e{len(events)}"] = ref
        for tag, ts in miot.options.get("event_map", {}).items():
            bucket = event_map.get(tag)
            if bucket is None:
                bucket = []
                event_map[tag] = bucket
            for t in ts:
                if t not in bucket:
                    bucket.append(t)
            for t in ts:
                if t not in types:
                    types.append(t)
        raw_arg_maps = miot.options.get("event_arg_maps")
        if isinstance(raw_arg_maps, dict) and raw_arg_maps:
            event_arg_maps.update(raw_arg_maps)
    first = next(iter(events.values()))
    opts: dict[str, Any] = {"event_types": types, "event_map": event_map, "event_type": types[0]}
    if event_arg_maps:
        opts["event_arg_maps"] = event_arg_maps
    if miot is not None:
        for key in ("directional_event_maps", "translation_key"):
            if key in miot.options:
                opts[key] = miot.options[key]
    if virtual:
        opts["type_arg"] = 1   # (6, 2) args: piid 1 = action name
    return EntityDesc(Platform.EVENT, "action", "Action", first.siid, events=events, options=opts)


def mesh_entities(model: str | int | None, *, default: bool = True) -> list[EntityDesc]:
    """Entity set for a Mesh device or Mesh group (MIoT addressed)."""
    prof = mesh_profile(model, default=default)
    if prof is None:
        return []
    ents = _sem.build_entities(prof)
    if is_mesh_group(model):
        for e in ents:
            e.options.setdefault("group", True)
    return ents


def default_ble_lock_entities() -> list[EntityDesc]:
    """Default virtual HA entity descriptions for MiBeacon BLE door locks."""
    lock_types = list(dict.fromkeys(LOCK_ACTIONS.values()))
    alert_types = list(DOOR_ALERTS.values())
    all_event_types = list(dict.fromkeys([*lock_types, *alert_types]))
    lock_ref = EventRef(*EVENTS["lock"])
    alert_ref = EventRef(*EVENTS["door_alert"])
    return [
        EntityDesc(
            Platform.BINARY_SENSOR,
            "locked",
            "Lock",
            PROPS["locked"][0],
            props={"value": _ref("locked")},
            device_class="lock",
            options={"invert": True},
        ),
        EntityDesc(
            Platform.BINARY_SENSOR,
            "door_open",
            "Door",
            PROPS["door_open"][0],
            props={"value": _ref("door_open")},
            device_class="door",
            options={"invert": False},
        ),
        EntityDesc(
            Platform.BINARY_SENSOR,
            "door_left_open",
            "Door left open",
            PROPS["door_left_open"][0],
            props={"value": _ref("door_left_open")},
            device_class="problem",
            options={"invert": False},
        ),
        EntityDesc(
            Platform.BINARY_SENSOR,
            "door_stuck",
            "Door stuck",
            PROPS["door_stuck"][0],
            props={"value": _ref("door_stuck")},
            device_class="problem",
            options={"invert": False},
        ),
        EntityDesc(
            Platform.BINARY_SENSOR,
            "tamper",
            "Tamper",
            PROPS["tamper"][0],
            props={"value": _ref("tamper")},
            device_class="tamper",
            options={"invert": False},
        ),
        EntityDesc(
            Platform.BINARY_SENSOR,
            "knock",
            "Knock",
            PROPS["knock"][0],
            props={"value": _ref("knock")},
            device_class="vibration",
            options={"invert": False},
        ),
        EntityDesc(
            Platform.SENSOR,
            "battery",
            "Battery",
            PROPS["battery"][0],
            props={"value": _ref("battery")},
            device_class="battery",
            unit="%",
            options={"state_class": "measurement"},
        ),
        EntityDesc(
            Platform.SENSOR,
            "lock_action",
            "Lock action",
            PROPS["lock_action"][0],
            props={"value": _ref("lock_action")},
        ),
        EntityDesc(
            Platform.SENSOR,
            "lock_method",
            "Lock method",
            PROPS["lock_method"][0],
            props={"value": _ref("lock_method")},
        ),
        EntityDesc(
            Platform.SENSOR,
            "lock_key_id",
            "Lock key id",
            PROPS["lock_key_id"][0],
            props={"value": _ref("lock_key_id")},
        ),
        EntityDesc(
            Platform.SENSOR,
            "lock_position",
            "Lock position",
            PROPS["lock_position"][0],
            props={"value": _ref("lock_position")},
        ),
        EntityDesc(
            Platform.SENSOR,
            "lock_error",
            "Lock error",
            PROPS["lock_error"][0],
            props={"value": _ref("lock_error")},
        ),
        EntityDesc(
            Platform.BINARY_SENSOR,
            "battery_low",
            "Low battery",
            PROPS["battery_low"][0],
            props={"value": _ref("battery_low")},
            device_class="battery",
            options={"invert": False},
        ),
        EntityDesc(
            Platform.EVENT,
            "action",
            "Action",
            lock_ref.siid,
            events={"event": lock_ref, "door_alert": alert_ref},
            options={
                "event_types": all_event_types,
                "event_map": {
                    f"{lock_ref.siid}.{lock_ref.eiid}": lock_types,
                    f"{alert_ref.siid}.{alert_ref.eiid}": alert_types,
                },
                "event_type": all_event_types[0],
                "type_arg": 1,
            },
        ),
    ]


def entities_for(model: str | int | None, protocol: str = "") -> list[EntityDesc]:
    """Dispatch by protocol (``ble`` / ``mesh``) or, when empty, by the catalog kind."""
    if protocol == "ble":
        return ble_entities(model)
    if protocol == "mesh":
        return mesh_entities(model)
    hit = _cat.lookup(model)
    if hit is None:
        return []
    kind = hit[1].kind
    if kind == "ble":
        return ble_entities(model)
    if kind in ("mesh", "mesh_group"):
        return mesh_entities(model)
    return []
