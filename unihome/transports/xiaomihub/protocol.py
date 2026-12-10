"""Topic and payload shapes spoken by our local xiaomihub (lib/ha_mqtt.py).

The hub is a *publisher* of Home Assistant style MQTT discovery plus a command
sink. Facts this module encodes (prefix defaults shown):

* ``xiaomihub/bridge/availability``      ``online`` / ``offline`` (retained, LWT)
* ``homeassistant/<comp>/<nid>/<key>/config``   retained discovery JSON,
  ``comp`` in sensor / binary_sensor / switch, device.via_device = xiaomihub_bridge
* ``xiaomihub/<nid>/state``              JSON state doc, not retained
* ``xiaomihub/mesh/<nid>/set``           command in: JSON ``set_properties`` / ``action``

``nid`` = ``xh_`` + first 10 hex of sha1(did): the hub never puts a raw DID on a
topic, so the DID -> node id mapping is one way.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from unihome.net.jsonwire import dumps_bytes, loads_object
from unihome.transports._common import is_strict_int

BRIDGE_DEVICE_ID = "xiaomihub_bridge"
NODE_ID_RE = re.compile(r"^xh_[0-9a-f]{10}$")
_PROP_KEY_RE = re.compile(r"^s([0-9]{1,5})_p([0-9]{1,5})$")
_EVENT_RE = re.compile(r"^s([0-9]{1,5})_e([0-9]{1,5})$")
_PDID_RE = re.compile(r"PDID\s+([0-9]+)")

DISCOVERY_COMPONENTS = ("sensor", "binary_sensor", "switch")

# MiBeacon decoded measurements carry no siid/piid. They are exposed under one
# virtual service so every transport value is still a PropKey.
SENSOR_SIID = 90
SENSOR_PIIDS: dict[str, int] = {
    "temperature": 1, "humidity": 2, "battery": 3, "illuminance": 4, "opening": 5,
    "occupancy": 6, "no_motion_seconds": 7, "moisture": 8, "smoke": 9,
    "action": 10, "rssi": 11,
}
BOOL_KEYS = frozenset({"opening", "occupancy", "moisture", "smoke", "switch"})

# MIoT-style result codes used by this transport
ERR_NO_VALUE = -4001        # known device, no value seen yet
ERR_TIMEOUT = -4002         # command published, no state push within confirm timeout
ERR_INVALID = -4005         # prop/value cannot be encoded as a hub command


@lru_cache(maxsize=2048)
def node_id_for_did(did: str) -> str:
    return "xh_" + hashlib.sha1(did.strip().encode("utf-8")).hexdigest()[:10]


@lru_cache(maxsize=2048)
def nid_for_did(did: str) -> str:
    """Return ``did`` when it is already an ``xh_`` node id, else its derived node id."""
    return did if NODE_ID_RE.fullmatch(did) else node_id_for_did(did)


@dataclass(frozen=True, slots=True)
class Topics:
    prefix: str = "xiaomihub"
    discovery: str = "homeassistant"

    @property
    def availability(self) -> str:
        return f"{self.prefix}/bridge/availability"

    @property
    def state_filter(self) -> str:
        return f"{self.prefix}/+/state"

    @property
    def discovery_filters(self) -> tuple[str, ...]:
        return tuple(f"{self.discovery}/{c}/+/+/config" for c in DISCOVERY_COMPONENTS)

    def set_topic(self, nid: str) -> str:
        return f"{self.prefix}/mesh/{nid}/set"

    def parse_state_topic(self, topic: str) -> str | None:
        parts = topic.split("/")
        if len(parts) == 3 and parts[0] == self.prefix and parts[2] == "state" \
                and NODE_ID_RE.fullmatch(parts[1]):
            return parts[1]
        return None

    def parse_discovery_topic(self, topic: str) -> tuple[str, str, str] | None:
        parts = topic.split("/")
        if len(parts) == 5 and parts[0] == self.discovery and parts[4] == "config" \
                and parts[1] in DISCOVERY_COMPONENTS and NODE_ID_RE.fullmatch(parts[2]) \
                and parts[3]:
            return parts[1], parts[2], parts[3]
        return None


@dataclass(slots=True)
class DiscoveryEntry:
    component: str
    nid: str
    key: str
    pdid: int
    name: str
    model: str
    writable: bool
    suggested_area: str = ""


def _extract_pdid(dev: dict[str, Any], model: str) -> int:
    m = _PDID_RE.search(model)
    if m:
        return int(m.group(1))
    hw = str(dev.get("hw_version") or "")
    m = _PDID_RE.search(hw)
    if m:
        return int(m.group(1))
    for k in ("pdid", "model_id"):
        val = dev.get(k)
        if is_strict_int(val) and val > 0:
            return val
        if isinstance(val, str) and val.strip().isdigit():
            return int(val.strip())
    return 0


def parse_discovery(
    topic: Topics,
    mqtt_topic: str,
    payload: bytes,
    *,
    parsed: tuple[str, str, str] | None = None,
) -> DiscoveryEntry | None:
    """Parse one discovery config; None when it is not one of the hub's entities."""
    if parsed is None:
        parsed = topic.parse_discovery_topic(mqtt_topic)
        if parsed is None:
            return None
    comp, nid, key = parsed
    doc = loads_object(payload, lossy=False)
    if doc is None:
        return None
    dev = doc.get("device")
    if not isinstance(dev, dict) or dev.get("via_device") != BRIDGE_DEVICE_ID:
        return None
    idents = dev.get("identifiers")
    if not isinstance(idents, (list, tuple)) or nid not in idents or doc.get("unique_id") != f"{nid}_{key}":
        return None
    model = str(dev.get("model") or "")
    return DiscoveryEntry(
        component=comp, nid=nid, key=key, pdid=_extract_pdid(dev, model),
        name=str(dev.get("name") or "")[:128], model=model[:128],
        writable=bool(doc.get("command_topic")),
        suggested_area=str(dev.get("suggested_area") or "").strip()[:64],
    )


@dataclass(slots=True)
class StateUpdate:
    props: list[tuple[int, int, Any]] = field(default_factory=list)
    events: list[tuple[int, int]] = field(default_factory=list)
    mesh: bool = False          # carried sX_pY / event keys -> a mesh device
    event_args: dict[tuple[int, int], list[dict[str, Any]]] = field(default_factory=dict)


def _onoff(v: Any) -> Any:
    if isinstance(v, str):
        t = v.strip().upper()
        if t == "ON":
            return True
        if t == "OFF":
            return False
    return v


def clean_event_args(args: Any, *, limit: int = 32) -> list[dict[str, Any]]:
    """Filter event argument list to at most ``limit`` dict entries."""
    if not isinstance(args, list):
        return []
    clean: list[dict[str, Any]] = []
    for item in args:
        if isinstance(item, dict):
            clean.append(item)
            if len(clean) >= limit:
                break
    return clean


def parse_state(payload: bytes) -> StateUpdate | None:
    doc = loads_object(payload, lossy=False)
    if doc is None:
        return None
    upd = StateUpdate()
    raw_events = doc.get("events")
    if isinstance(raw_events, list) and raw_events:
        for ev in raw_events[:32]:
            if not isinstance(ev, dict):
                continue
            siid, eiid = ev.get("siid"), ev.get("eiid")
            if _is_int(siid) and _is_int(eiid):
                upd.events.append((siid, eiid))
                upd.mesh = True
                clean = clean_event_args(ev.get("arguments"))
                if clean:
                    upd.event_args[(siid, eiid)] = clean
    for key, val in doc.items():
        if key.startswith("s") and "_p" in key:
            m = _PROP_KEY_RE.fullmatch(key)
            if m:
                upd.props.append((int(m.group(1)), int(m.group(2)), val))
                upd.mesh = True
                continue
        if key == "event" and isinstance(val, str):
            if not upd.events:
                em = _EVENT_RE.fullmatch(val)
                if em:
                    siid, eiid = int(em.group(1)), int(em.group(2))
                    upd.events.append((siid, eiid))
                    upd.mesh = True
                    clean = clean_event_args(doc.get("event_args"))
                    if clean:
                        upd.event_args[(siid, eiid)] = clean
            continue
        if key in ("events", "event_args", "switch"):
            continue  # handled above/below
        piid = SENSOR_PIIDS.get(key)
        if piid is not None:
            upd.props.append((SENSOR_SIID, piid, _onoff(val) if key in BOOL_KEYS else val))
    if "switch" in doc and "s2_p1" not in doc:
        upd.props.append((2, 1, _onoff(doc["switch"])))
        upd.mesh = True
    return upd


def _is_int(v: Any) -> bool:
    return is_strict_int(v) and 0 <= v <= 0xFFFF_FFFF


def build_set_command(*, nid: str, did: str | None, siid: int, piid: int, value: Any) -> bytes:
    """JSON the hub's ``_handle_incoming_publish`` routes to ``set_properties``.

    Always an object: bare ``1``/``0``/``true`` would be read as ON/OFF on 2/1.
    """
    if not (_is_int(siid) and _is_int(piid)):
        raise ValueError("siid/piid must be non-negative ints")
    doc: dict[str, Any] = {"method": "set_properties", "node_id": nid, "siid": siid, "piid": piid, "value": value}
    if did:
        doc["did"] = did
    return dumps_bytes(doc, allow_nan=False)


def build_action_command(*, nid: str, did: str | None, siid: int, aiid: int, params: tuple[Any, ...]) -> bytes:
    if not (_is_int(siid) and _is_int(aiid)):
        raise ValueError("siid/aiid must be non-negative ints")
    doc: dict[str, Any] = {"method": "action", "node_id": nid, "siid": siid, "aiid": aiid, "in": list(params)[:16]}
    if did:
        doc["did"] = did
    return dumps_bytes(doc, allow_nan=False)
