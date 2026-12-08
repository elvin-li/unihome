"""MiBeacon BLE event decoding for a rooted gateway.

A rooted gateway forwards BLE on ``miio/report`` as ``_async.ble_event`` frames
that the firmware has already decrypted, so no bindkey is needed here::

    {"method": "_async.ble_event", "params": {
        "dev": {"did": "blt.3.xxx", "mac": "AA:BB:CC:DD:EE:FF"},
        "evt": [{"eid": 4100, "edata": "e400"}],
        "gwts": 1700000000}}

Each ``evt`` entry carries a MiBeacon object id (``eid``) and little-endian hex
``edata``. Sensor objects become :class:`PropValue`; button/motion objects
become :class:`Event`. Object ids are the documented MiBeacon set (protocol
facts); the (siid, piid) targets below are UniHome's stable internal mapping and
may be remapped by the core spec engine per model.
"""
from __future__ import annotations

import logging
from typing import Any
from collections.abc import Callable

from unihome.core.types import Event, PropKey, PropValue, TransportKind
from unihome.net.jsonwire import loads_object

_LOG = logging.getLogger(__name__)


def _u(data: bytes) -> int:
    return int.from_bytes(data, "little", signed=False)


def _s(data: bytes) -> int:
    return int.from_bytes(data, "little", signed=True)


# object id -> spec. kind "prop": (siid, piid, decode); kind "event": (siid, eiid, decode)
# decode(bytes) -> value (prop) or args list (event).
_PROP: dict[int, tuple[int, int, Callable[[bytes], Any]]] = {
    0x1004: (2, 1, lambda b: _s(b) / 10.0),   # temperature  C
    0x1006: (2, 2, lambda b: _u(b) / 10.0),   # humidity     %
    0x1007: (4, 1, _u),                       # illuminance  lux
    0x1008: (5, 1, _u),                       # moisture     %
    0x1009: (5, 2, _u),                       # conductivity uS/cm
    0x100A: (3, 1, _u),                       # battery      %
    0x1018: (6, 1, lambda b: bool(_u(b))),    # light on/off
    0x1019: (7, 1, _u),                       # contact: 0 open, 1 closed
}

SENSOR_SIID = 90
_SENSOR_PIID: dict[int, int] = {
    0x1004: 1,   # temperature
    0x1006: 2,   # humidity
    0x100A: 3,   # battery
    0x1007: 4,   # illuminance
    0x1019: 5,   # contact / opening (0/2 -> open True, 1 -> closed False)
}

_EVENT: dict[int, tuple[int, int, Callable[[bytes], list[dict[str, Any]]]]] = {
    0x1001: (8, 1, lambda b: [{"id": "button", "value": _u(b)}]),  # button press
    0x0003: (8, 2, lambda b: [{"id": "motion", "value": _u(b) or 1}]),  # motion
    0x000F: (8, 2, lambda b: [{"id": "motion", "value": 1}]),       # motion w/ light
}


def decode_ble_event(
    payload: bytes | str | dict,
    *,
    model: str | int | None = None,
    _parsed: tuple[str, list[dict]] | None = None,
) -> tuple[list[PropValue], list[Event]]:
    """Decode one ``miio/report`` ble_event frame.

    Returns ``(props, events)``. Unknown object ids are skipped (logged at
    debug), never guessed.

    With ``model`` (MIoT model or BLE product id) the frame is decoded through the per-model
    catalog (:mod:`unihome.ble.catalog`) onto the same virtual BLE spec the passive BLE adapter
    uses (:mod:`unihome.ble.objects`), so one device has one set of keys regardless of which
    path receives it. Objects the catalog does not cover then use the generic MiBeacon decoder.
    """
    if model is not None and model != "":
        return _decode_virtual(payload, model, _parsed=_parsed)
    did, entries = _parsed if _parsed is not None else _frame(payload)
    if did is None:
        return [], []

    props: list[PropValue] = []
    events: list[Event] = []
    for entry in entries:
        eid = entry.get("eid")
        raw = _hex(entry.get("edata"))
        if isinstance(eid, bool) or not isinstance(eid, int) or raw is None:
            continue
        if eid in _PROP:
            if not raw:
                continue
            siid, piid, decode = _PROP[eid]
            try:
                value = decode(raw)
            except Exception:
                _LOG.debug("ble: bad edata for eid %#06x on %s", eid, did)
                continue
            props.append(
                PropValue(key=PropKey(did=did, siid=siid, piid=piid), value=value,
                          source=TransportKind.GATEWAY_ROOT)
            )
            if eid in _SENSOR_PIID:
                v_val = (value in (0, 2)) if eid == 0x1019 else value
                props.append(
                    PropValue(key=PropKey(did=did, siid=SENSOR_SIID, piid=_SENSOR_PIID[eid]),
                              value=v_val, source=TransportKind.GATEWAY_ROOT)
                )
        elif eid in _EVENT:
            if eid == 0x1001 and not raw:
                continue
            siid, eiid, decode = _EVENT[eid]
            try:
                args = decode(raw)
            except Exception:
                _LOG.debug("ble: bad edata for event eid %#06x on %s", eid, did)
                continue
            events.append(
                Event(did=did, siid=siid, eiid=eiid, args=args,
                      source=TransportKind.GATEWAY_ROOT)
            )
        else:
            _LOG.debug("ble: unmapped object id %#06x on %s", eid, did)
    return props, events


def _decode_virtual(
    payload: bytes | str | dict,
    model: str | int,
    *,
    _parsed: tuple[str, list[dict]] | None = None,
) -> tuple[list[PropValue], list[Event]]:
    from unihome.ble.catalog import decode_for_model
    from unihome.ble.objects import decode_object, event_args

    did, entries = _parsed if _parsed is not None else _frame(payload)
    if did is None:
        return [], []
    props: list[PropValue] = []
    events: list[Event] = []
    for entry in entries:
        eid = entry.get("eid")
        raw = _hex(entry.get("edata"))
        if isinstance(eid, bool) or not isinstance(eid, int) or raw is None:
            continue
        readings = decode_for_model(model, eid, raw)
        if readings is None:
            readings = decode_object(eid, raw)
        for r in readings:
            s, i = r.spec_id
            if r.kind == "prop":
                props.append(PropValue(key=PropKey(did=did, siid=s, piid=i), value=r.value,
                                       source=TransportKind.GATEWAY_ROOT))
            else:
                events.append(Event(did=did, siid=s, eiid=i, args=event_args(r.value, r.key),
                                    source=TransportKind.GATEWAY_ROOT))
    return props, events


# -- helpers ---------------------------------------------------------------
def _hex(s: Any) -> bytes | None:
    if not isinstance(s, str):
        return None
    try:
        return bytes.fromhex(s)
    except ValueError:
        return None


def _as_dict(payload: bytes | str | dict) -> dict:
    return loads_object(payload, {})


def _frame(payload: bytes | str | dict) -> tuple[str | None, list[dict]]:
    """``(did, evt entries)`` of a ble_event frame; ``(None, [])`` for anything else.

    Wrong JSON types (``params``/``dev`` not objects, ``evt`` not a list, entries not
    objects) are treated as absent, never raised.
    """
    data = _as_dict(payload)
    if data.get("method") != "_async.ble_event":
        return None, []
    params = data.get("params")
    dev = params.get("dev") if isinstance(params, dict) else None
    did = dev.get("did") if isinstance(dev, dict) else None
    if not isinstance(did, str) or not did:
        return None, []
    evt = params.get("evt")
    return did, [e for e in evt if isinstance(e, dict)] if isinstance(evt, list) else []
