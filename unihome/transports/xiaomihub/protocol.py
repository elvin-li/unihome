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
import json
import re
from dataclasses import dataclass, field
from typing import Any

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


def node_id_for_did(did: str) -> str:
    return "xh_" + hashlib.sha1(did.strip().encode("utf-8")).hexdigest()[:10]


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


def parse_discovery(topic: Topics, mqtt_topic: str, payload: bytes) -> DiscoveryEntry | None:
    """Parse one discovery config; None when it is not one of the hub's entities."""
    parsed = topic.parse_discovery_topic(mqtt_topic)
    if parsed is None:
        return None
    comp, nid, key = parsed
    try:
        doc = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    dev = doc.get("device")
    if not isinstance(dev, dict) or dev.get("via_device") != BRIDGE_DEVICE_ID:
        return None
    if nid not in (dev.get("identifiers") or ()) or doc.get("unique_id") != f"{nid}_{key}":
        return None
    model = str(dev.get("model") or "")
    m = _PDID_RE.search(model)
    return DiscoveryEntry(
        component=comp, nid=nid, key=key, pdid=int(m.group(1)) if m else 0,
        name=str(dev.get("name") or "")[:128], model=model[:128],
        writable=bool(doc.get("command_topic")),
    )


@dataclass(slots=True)
class StateUpdate:
    props: list[tuple[int, int, Any]] = field(default_factory=list)
    events: list[tuple[int, int]] = field(default_factory=list)
    mesh: bool = False          # carried sX_pY keys -> a mesh device


def _onoff(v: Any) -> Any:
    if isinstance(v, str):
        t = v.strip().upper()
        if t == "ON":
            return True
        if t == "OFF":
            return False
    return v


def parse_state(payload: bytes) -> StateUpdate | None:
    try:
        doc = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    upd = StateUpdate()
    for key, val in doc.items():
        m = _PROP_KEY_RE.match(key)
        if m:
            upd.props.append((int(m.group(1)), int(m.group(2)), val))
            upd.mesh = True
            continue
        if key == "event" and isinstance(val, str):
            em = _EVENT_RE.match(val)
            if em:
                upd.events.append((int(em.group(1)), int(em.group(2))))
            continue
        if key == "switch":
            continue  # handled below, only when s2_p1 is absent
        piid = SENSOR_PIIDS.get(key)
        if piid is not None:
            upd.props.append((SENSOR_SIID, piid, _onoff(val) if key in BOOL_KEYS else val))
    if "switch" in doc and "s2_p1" not in doc:
        upd.props.append((2, 1, _onoff(doc["switch"])))
        upd.mesh = True
    return upd


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 0xFFFF_FFFF


def build_set_command(*, nid: str, did: str | None, siid: int, piid: int, value: Any) -> bytes:
    """JSON the hub's ``_handle_incoming_publish`` routes to ``set_properties``.

    Always an object: bare ``1``/``0``/``true`` would be read as ON/OFF on 2/1.
    """
    if not (_is_int(siid) and _is_int(piid)):
        raise ValueError("siid/piid must be non-negative ints")
    doc: dict[str, Any] = {"method": "set_properties", "node_id": nid, "siid": siid, "piid": piid, "value": value}
    if did:
        doc["did"] = did
    return json.dumps(doc, separators=(",", ":"), allow_nan=False).encode("utf-8")


def build_action_command(*, nid: str, did: str | None, siid: int, aiid: int, params: tuple[Any, ...]) -> bytes:
    if not (_is_int(siid) and _is_int(aiid)):
        raise ValueError("siid/aiid must be non-negative ints")
    doc: dict[str, Any] = {"method": "action", "node_id": nid, "siid": siid, "aiid": aiid, "in": list(params)[:16]}
    if did:
        doc["did"] = did
    return json.dumps(doc, separators=(",", ":"), allow_nan=False).encode("utf-8")
