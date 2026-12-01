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

import json
import logging
from typing import Any, Callable

from unihome.core.types import Event, PropKey, PropValue, TransportKind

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
    0x1007: (4, 1, lambda b: _u(b)),          # illuminance  lux
    0x1008: (5, 1, lambda b: _u(b)),          # moisture     %
    0x1009: (5, 2, lambda b: _u(b)),          # conductivity uS/cm
    0x100A: (3, 1, lambda b: _u(b)),          # battery      %
    0x1018: (6, 1, lambda b: bool(_u(b))),    # light on/off
    0x1019: (7, 1, lambda b: _u(b)),          # contact: 0 open, 1 closed
}

_EVENT: dict[int, tuple[int, int, Callable[[bytes], list[dict[str, Any]]]]] = {
    0x1001: (8, 1, lambda b: [{"id": "button", "value": _u(b)}]),  # button press
    0x0003: (8, 2, lambda b: [{"id": "motion", "value": _u(b) or 1}]),  # motion
    0x000F: (8, 2, lambda b: [{"id": "motion", "value": 1}]),       # motion w/ light
}


def decode_ble_event(payload: bytes | str | dict) -> tuple[list[PropValue], list[Event]]:
    """Decode one ``miio/report`` ble_event frame.

    Returns ``(props, events)``. Unknown object ids are skipped (logged at
    debug), never guessed.
    """
    data = _as_dict(payload)
    if data.get("method") != "_async.ble_event":
        return [], []
    params = data.get("params") or {}
    dev = params.get("dev") or {}
    did = dev.get("did")
    if not isinstance(did, str) or not did:
        return [], []

    props: list[PropValue] = []
    events: list[Event] = []
    for entry in params.get("evt", []) or []:
        eid = entry.get("eid")
        raw = _hex(entry.get("edata"))
        if not isinstance(eid, int) or raw is None:
            continue
        if eid in _PROP:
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
        elif eid in _EVENT:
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


# -- helpers ---------------------------------------------------------------
def _hex(s: Any) -> bytes | None:
    if not isinstance(s, str):
        return None
    try:
        return bytes.fromhex(s)
    except ValueError:
        return None


def _as_dict(payload: bytes | str | dict) -> dict:
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", "replace")
    try:
        obj = json.loads(payload)
    except (json.JSONDecodeError, TypeError):
        return {}
    return obj if isinstance(obj, dict) else {}
