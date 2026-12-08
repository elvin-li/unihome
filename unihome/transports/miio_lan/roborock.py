"""Native Roborock miIO JSON-RPC adapter over UDP 54321.

Translates standard MIoT vacuum properties and actions (e.g.
``urn:miot-spec-v2:device:vacuum:0000A006:roborock-s5:1``) into Roborock legacy
miIO RPCs (``get_status``, ``set_custom_mode``, ``app_start``, ``app_pause``,
``app_charge``, ``find_me``) so Roborock WiFi vacuums operate 100% locally.
"""
from __future__ import annotations

import math
from typing import Any

from unihome.core.types import ActionCall, PropKey, PropValue, TransportKind
from unihome.transports._common import is_strict_int

CODE_UNMAPPED = -4004
_MISSING = object()
_MAPPED_KEYS = frozenset({(2, 1), (2, 2), (3, 1), (3, 2)})

# Roborock get_status `state` code -> MIoT siid=2 piid=1 vacuum status
_ROBOROCK_STATE_MAP: dict[int, int] = {
    1: 1,   # Starting -> Idle
    2: 1,   # Charger disconnected -> Idle
    3: 1,   # Idle
    4: 6,   # Remote control
    5: 2,   # Cleaning -> Sweeping
    6: 5,   # Returning home -> Go Charging
    7: 6,   # Manual mode -> Remote Control
    8: 3,   # Charging
    9: 7,   # Charging problem -> Error
    10: 4,  # Paused
    11: 2,  # Spot cleaning -> Sweeping
    12: 7,  # Error
    13: 1,  # Shutting down -> Idle
    14: 3,  # Updating (docked) -> Charging
    15: 5,  # Docking -> Go Charging
    16: 6,  # Going to target -> Remote Control
    17: 2,  # Zoned cleaning -> Sweeping
    18: 2,  # Segment cleaning -> Sweeping
}

_ROBOROCK_ACTIONS: dict[tuple[int, int], str] = {
    (2, 1): "app_start",
    (2, 2): "app_pause",
    (3, 1): "app_charge",
    (4, 1): "find_me",
}


def is_roborock_miio(model: str | None) -> bool:
    """Return True if *model* uses Roborock's native miIO vacuum RPC dialect."""
    m = (model or "").strip().lower()
    return m.startswith(("roborock.vacuum.", "rockrobo.vacuum."))


def decode_roborock_status(
    status: dict[str, Any],
    keys: list[PropKey],
    *,
    source: TransportKind = TransportKind.MIIO_LAN,
) -> dict[PropKey, PropValue]:
    """Map one Roborock ``get_status`` dict onto requested MIoT PropKeys."""
    raw_state = status.get("state")
    fan_power = status.get("fan_power")
    battery = status.get("battery")

    values: dict[tuple[int, int], Any] = {}
    if is_strict_int(raw_state):
        values[(2, 1)] = _ROBOROCK_STATE_MAP.get(raw_state, 1)
        values[(3, 2)] = 1 if raw_state == 8 else 2
    if isinstance(fan_power, (int, float)) and not isinstance(fan_power, bool) and math.isfinite(fan_power):
        values[(2, 2)] = int(fan_power)
    if isinstance(battery, (int, float)) and not isinstance(battery, bool) and math.isfinite(battery):
        values[(3, 1)] = int(battery)

    out: dict[PropKey, PropValue] = {}
    for k in keys:
        sp = (k.siid, k.piid)
        val = values.get(sp, _MISSING)
        if val is not _MISSING:
            out[k] = PropValue(key=k, value=val, code=0, source=source)
        elif sp in _MAPPED_KEYS:
            out[k] = PropValue(key=k, value=None, code=0, source=source)
        else:
            out[k] = PropValue(key=k, value=None, code=CODE_UNMAPPED, source=source)
    return out


def encode_roborock_set(pv: PropValue) -> tuple[str, list[Any]] | None:
    """Encode a MIoT property write for Roborock into ``(rpc_method, params)``."""
    if (pv.key.siid, pv.key.piid) == (2, 2) and pv.value is not None and not isinstance(pv.value, bool):
        try:
            return ("set_custom_mode", [int(pv.value)])
        except (TypeError, ValueError, OverflowError):
            return None
    return None


def encode_roborock_action(call: ActionCall) -> tuple[str, list[Any]] | None:
    """Encode a MIoT action call for Roborock into ``(rpc_method, params)``."""
    rpc = _ROBOROCK_ACTIONS.get((call.siid, call.aiid))
    if rpc is None:
        return None
    return (rpc, [])
