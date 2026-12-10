"""Rooted Xiaomi Multimode Gateway 1 (``lumi.gateway.mgl03``) alarm & buzzer support.

MIoT property ids and arm-state mapping are taken from the MIT-licensed XiaomiGateway3
device catalog (``third_party/xg3/upstream/core/devices.py``, AlexxIT/XiaomiGateway3,
see ``third_party/xg3/LICENSE.md`` and ``third_party/xg3/NOTICE.md``):

* ``3.p.1`` (siid 3, piid 1): alarm arming mode
  (``0`` disarmed, ``1`` armed_home, ``2`` armed_away, ``3`` armed_night)
* ``3.p.22`` (siid 3, piid 22): alarm buzzer / trigger (bool)
* ``6.p.6`` (siid 6, piid 6): gateway indicator LED (bool)

On a rooted ``mgl03``, these gateway-local MIoT properties travel over the gateway's
internal MQTT broker on ``miio/report`` (inbound ``properties_changed`` / ``result``)
and ``miio/command`` (outbound ``set_properties`` / ``get_properties``).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Set as AbstractSet
from typing import Any

from unihome.core.entities import EntityDesc, Platform, PropRef
from unihome.core.types import Event, PropKey, PropValue, TransportKind
from unihome.net.jsonwire import dumps_bytes, loads_object

MGL03_MODELS: tuple[str, ...] = ("lumi.gateway.mgl03",)
GATEWAY_MODEL_PREFIXES: tuple[str, ...] = (
    "lumi.gateway.",
    "xiaomi.gateway.",
    "aqara.hub.",
)

ALARM_MODES: dict[int, str] = {
    0: "disarmed",
    1: "armed_home",
    2: "armed_away",
    3: "armed_night",
}

PROP_ALARM_MODE = (3, 1)
PROP_ALARM_TRIGGER = (3, 22)
PROP_LED = (6, 6)

_BAD_INT = (KeyError, TypeError, ValueError, OverflowError)


def is_mgl03(model: str | None) -> bool:
    """True when ``model`` is the Xiaomi Multimode Gateway 1 (``lumi.gateway.mgl03``)."""
    m = (model or "").strip().lower()
    return any(m == prefix or m.startswith(prefix + ".") for prefix in MGL03_MODELS)


def is_gateway_model(model: str | None) -> bool:
    """True for rooted Xiaomi/Aqara gateway models speaking local miIO/central MQTT."""
    m = (model or "").strip().lower()
    if not m:
        return False
    return is_mgl03(m) or m == "lumi.gateway" or m.startswith(GATEWAY_MODEL_PREFIXES)


def mgl03_entities() -> list[EntityDesc]:
    """Alarm panel, buzzer switch and LED switch for a rooted ``lumi.gateway.mgl03``."""
    return [
        EntityDesc(
            platform=Platform.ALARM_CONTROL_PANEL,
            key="mgl03_alarm",
            name="Gateway Alarm",
            siid=3,
            primary=True,
            props={
                "mode": PropRef(*PROP_ALARM_MODE),
                "trigger": PropRef(*PROP_ALARM_TRIGGER),
            },
            options={"arm_states": dict(ALARM_MODES), "mgl03_alarm": True},
        ),
        EntityDesc(
            platform=Platform.SWITCH,
            key="mgl03_buzzer",
            name="Gateway Buzzer",
            siid=3,
            props={"on": PropRef(*PROP_ALARM_TRIGGER)},
            options={"mgl03_buzzer": True},
        ),
        EntityDesc(
            platform=Platform.SWITCH,
            key="mgl03_led",
            name="Gateway LED",
            siid=6,
            props={"on": PropRef(*PROP_LED)},
        ),
    ]


def decode_miio_props(payload: bytes | str | dict[str, Any], *, default_did: str | None = None) -> list[PropValue]:
    """Decode ``miio/report`` MIoT ``properties_changed`` or ``result`` frames."""
    data = payload if isinstance(payload, dict) else loads_object(payload)
    if not isinstance(data, dict):
        return []

    rows: list[Any] = []
    is_result = False
    if data.get("method") == "properties_changed" and isinstance(data.get("params"), list):
        rows = data["params"]
    elif isinstance(data.get("result"), list):
        rows = data["result"]
        is_result = True
    else:
        return []

    out: list[PropValue] = []
    for item in rows:
        if not isinstance(item, dict) or "siid" not in item or "piid" not in item:
            continue
        did = str(item.get("did") or default_did or "").strip()
        if not did:
            continue
        try:
            siid = int(item["siid"])
            piid = int(item["piid"])
            code = int(item.get("code", 0) or 0)
        except _BAD_INT:
            continue
        # ``set_properties`` acks in ``result`` carry code without value; decode_miio_write_acks handles them.
        if is_result and "value" not in item and code == 0:
            continue
        out.append(PropValue(
            key=PropKey(did=did, siid=siid, piid=piid),
            value=item.get("value"),
            code=code,
            source=TransportKind.GATEWAY_ROOT,
        ))
    return out


def decode_miio_write_acks(
    payload: bytes | str | dict[str, Any], *, default_did: str | None = None
) -> list[tuple[str, int, int, int]]:
    """Decode ``miio/command_ack`` ``set_properties`` acks ``(did, siid, piid, code)``."""
    data = payload if isinstance(payload, dict) else loads_object(payload)
    if not isinstance(data, dict) or not isinstance(data.get("result"), list):
        return []
    out: list[tuple[str, int, int, int]] = []
    for item in data["result"]:
        if not isinstance(item, dict) or "siid" not in item or "piid" not in item or "value" in item:
            continue
        did = str(item.get("did") or default_did or "").strip()
        if not did:
            continue
        try:
            siid = int(item["siid"])
            piid = int(item["piid"])
            code = int(item.get("code", 0) or 0)
        except _BAD_INT:
            continue
        out.append((did, siid, piid, code))
    return out


_LEGACY_EVENT_EIID: dict[str, tuple[int, int, str]] = {
    "event.click": (2, 1, "click"),
    "event.double_click": (2, 2, "double_click"),
    "event.long_click_press": (2, 3, "long_press"),
}


def decode_miio_events(
    payload: bytes | str | dict[str, Any],
    *,
    default_did: str | None = None,
    known_dids: Iterable[str] = (),
) -> list[Event]:
    """Decode ``miio/report`` ``event_occured`` / ``event_occurred`` and legacy button events."""
    data = payload if isinstance(payload, dict) else loads_object(payload)
    if not isinstance(data, dict):
        return []
    method = data.get("method")
    if method in _LEGACY_EVENT_EIID:
        siid, eiid, act = _LEGACY_EVENT_EIID[method]
        raw_did = str(data.get("did") or data.get("sid") or default_did or "").strip()
        if not raw_did:
            return []
        known_set = known_dids if isinstance(known_dids, (AbstractSet, Mapping)) else set(known_dids)
        did = raw_did
        if known_set and did not in known_set and not did.startswith("lumi.") and f"lumi.{did}" in known_set:
            did = f"lumi.{did}"
        return [Event(
            did=did,
            siid=siid,
            eiid=eiid,
            args=[{"button_action": act}],
            source=TransportKind.GATEWAY_ROOT,
        )]
    if method not in ("event_occured", "event_occurred"):
        return []
    raw_params = data.get("params")
    items = raw_params if isinstance(raw_params, list) else ([raw_params] if isinstance(raw_params, dict) else [])
    out: list[Event] = []
    for item in items:
        if not isinstance(item, dict) or "siid" not in item or "eiid" not in item:
            continue
        did = str(item.get("did") or default_did or "").strip()
        if not did:
            continue
        try:
            siid = int(item["siid"])
            eiid = int(item["eiid"])
        except _BAD_INT:
            continue
        args = item.get("arguments")
        out.append(Event(
            did=did,
            siid=siid,
            eiid=eiid,
            args=list(args) if isinstance(args, list) else [],
            source=TransportKind.GATEWAY_ROOT,
        ))
    return out


def encode_miio_set(did: str, values: Iterable[PropValue], *, req_id: int) -> bytes:
    """Build a ``miio/command`` ``set_properties`` payload for the gateway itself."""
    params = [
        {"did": did, "siid": v.key.siid, "piid": v.key.piid, "value": v.value}
        for v in values
    ]
    return dumps_bytes({"id": int(req_id), "method": "set_properties", "params": params})


def encode_miio_get(did: str, keys: Iterable[PropKey], *, req_id: int) -> bytes:
    """Build a ``miio/command`` ``get_properties`` payload for the gateway itself."""
    params = [{"did": did, "siid": k.siid, "piid": k.piid} for k in keys]
    return dumps_bytes({"id": int(req_id), "method": "get_properties", "params": params})
