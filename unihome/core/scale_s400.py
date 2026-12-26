"""Xiaomi S400 body composition scale (``11.1022`` packed event) decoder."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

S400_MODELS: frozenset[str] = frozenset({
    "yunmai.scales.ms103",
    "yunmai.scales.ms104",
    "yunmai.scales.ms107",
    "xiaomi.scales.400pgj",
    "xiaomi.scales.ms110",
    "xiaomi.scales.ms112",
    "xiaomi.scales.ms116",
})

S400_VIRTUAL_SIID = 90
S400_EVENT_SIID = 11
S400_EVENT_EIID = 1022
S400_EVENT_ARG_PIID = 2

S400_WEIGHT_PIID = 31
S400_HEART_RATE_PIID = 32
S400_IMPEDANCE_HIGH_PIID = 33
S400_IMPEDANCE_LOW_PIID = 34

# (piid, name, unit, device_class, state_class, precision)
S400_SENSOR_DEFS: tuple[tuple[int, str, str, str | None, str, int], ...] = (
    (S400_WEIGHT_PIID, "Weight", "kg", "weight", "measurement", 1),
    (S400_HEART_RATE_PIID, "Heart Rate", "bpm", None, "measurement", 0),
    (S400_IMPEDANCE_HIGH_PIID, "Impedance High", "Ω", None, "measurement", 1),
    (S400_IMPEDANCE_LOW_PIID, "Impedance Low", "Ω", None, "measurement", 1),
)


def is_s400_model(model: str | None) -> bool:
    """Return True if *model* is a supported S400 body composition scale."""
    return bool(model and str(model).strip().lower() in S400_MODELS)


def decode_s400_packed(raw: Any) -> dict[int, float | int]:
    """Decode S400 packed ``11.1022`` argument ``piid=2`` into virtual ``siid=90`` piids."""
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        return {}
    weight = raw & 0x7FF
    heart = (raw >> 11) & 0x7F
    imp = raw >> 18
    out: dict[int, float | int] = {}
    if weight:
        out[S400_WEIGHT_PIID] = weight / 10
    if 0 < heart < 127:
        out[S400_HEART_RATE_PIID] = heart + 50
    if imp:
        out[S400_IMPEDANCE_HIGH_PIID if weight else S400_IMPEDANCE_LOW_PIID] = imp / 10
    return out


def extract_s400_event_raw(args: Any) -> Any:
    """Extract the ``piid == 2`` packed value from a MIoT ``11.1022`` event argument list."""
    if isinstance(args, Mapping):
        items: Sequence[Any] = (args,)
    elif isinstance(args, Sequence) and not isinstance(args, (str, bytes, bytearray)):
        items = args
    else:
        return None
    for item in items:
        if not isinstance(item, Mapping):
            continue
        piid = item.get("piid")
        if not isinstance(piid, bool) and piid == S400_EVENT_ARG_PIID:
            return item.get("value")
    return None
