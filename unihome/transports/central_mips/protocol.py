"""Central hub local MIPS topics and payloads (original code; protocol facts only).

Facts were cross-checked against the hub behaviour that ha_xiaomi_home relies
on; every one is listed in docs/central-protocol.md. Summary:

* MQTT 5, clean start, keepalive 60 s, QoS 2, client id = the integration's
  persistent 64-bit "virtual did" (decimal string), also used in the cert CN.
* Every MQTT payload is a MIPS frame, not JSON: a run of little-endian TLV
  records `u32 len | u8 type | value`, types 0 = id (u32), 1 = reply topic,
  2 = payload (JSON text), 3 = sender. Strings carry a trailing NUL that is
  counted in `len`.
* Requests: PUBLISH `master/<method>` with a frame {id, from="local",
  ret_topic="<cid>/reply", payload}. The hub answers on `<cid>/reply` with a
  frame carrying the same id.
* Subscriptions after connect: `<cid>/#` (replies and every push) and
  `master/appMsg/devListChange`. Per-device push is switched on by
  subscribing `master/appMsg/notify/iot/<did>/property/#` and `.../event/#`;
  the messages then arrive as `<cid>/appMsg/notify/iot/<did>/...`.
* Methods: proxy/getDevList, proxy/get, proxy/rpcReq (set_properties and
  action), proxy/getMijiaActionGroupList, proxy/execMijiaActionGroup.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Any

from unihome.net.jsonwire import dumps_compact, loads, loads_object

# Hub protocol fact (docs/central-protocol.md): method names, topics and frame layout
M_GET = "proxy/get"
M_RPC = "proxy/rpcReq"
M_SET = M_RPC  # set_properties travels as an rpc; there is no proxy/set
M_DEVLIST = "proxy/getDevList"
M_SCENES = "proxy/getMijiaActionGroupList"
M_SCENE_RUN = "proxy/execMijiaActionGroup"

REQUEST_PREFIX = "master/"
NOTIFY = "appMsg/notify/iot"
DEVLIST_CHANGE = "appMsg/devListChange"

MQTT_VERSION = 5
QOS = 2
KEEPALIVE = 60
REQUEST_TIMEOUT = 10.0
RECONNECT_MIN = 6.0
RECONNECT_MAX = 60.0
SENDER = "local"

# fields asked for in a device-list request; the hub returns only these
DEVLIST_INFO = ("name", "model", "urn", "online", "specV2Access", "pushAvailable")

CODE_HUB_TIMEOUT = -10006  # what the hub path reports for a request that never got an answer

# frame record types
F_ID, F_RET_TOPIC, F_PAYLOAD, F_FROM = 0, 1, 2, 3
U32_MAX = 0xFFFFFFFF


@dataclass
class Frame:
    mid: int = 0
    payload: str | None = None
    ret_topic: str | None = None
    sender: str | None = None


def _rec_str(rtype: int, text: str) -> bytes:
    raw = text.encode("utf-8") + b"\x00"
    return struct.pack("<IB", len(raw), rtype) + raw


def pack_frame(mid: int, payload: str, *, sender: str | None = SENDER,
               ret_topic: str | None = None) -> bytes:
    if not 0 <= mid <= U32_MAX:
        raise ValueError("frame id out of range")
    out = struct.pack("<IBI", 4, F_ID, mid)
    if sender:
        out += _rec_str(F_FROM, sender)
    if ret_topic:
        out += _rec_str(F_RET_TOPIC, ret_topic)
    return out + _rec_str(F_PAYLOAD, payload)


def unpack_frame(raw: bytes) -> Frame | None:
    """Decode a MIPS frame; None when the bytes are not one."""
    fr = Frame()
    off, seen = 0, False
    while off < len(raw):
        if off + 5 > len(raw):
            return None
        ln, rtype = struct.unpack_from("<IB", raw, off)
        off += 5
        if off + ln > len(raw):
            return None
        val = raw[off:off + ln]
        off += ln
        seen = True
        if rtype == F_ID:
            fr.mid = int.from_bytes(val, "little")
        elif rtype in (F_RET_TOPIC, F_PAYLOAD, F_FROM):
            text = val.rstrip(b"\x00").decode("utf-8", "replace")
            if rtype == F_PAYLOAD:
                fr.payload = text
            elif rtype == F_RET_TOPIC:
                fr.ret_topic = text
            else:
                fr.sender = text
    return fr if seen else None


def request_topic(method: str) -> str:
    return REQUEST_PREFIX + method


def reply_topic(client_id: str) -> str:
    return f"{client_id}/reply"


def devlist_change_topic(client_id: str) -> str:
    """Topic the hub delivers device-list changes on."""
    return f"{client_id}/{DEVLIST_CHANGE}"


def base_filters(client_id: str) -> list[str]:
    """Subscribed once per connection."""
    return [f"{client_id}/#", REQUEST_PREFIX + DEVLIST_CHANGE]


def prop_filter(did: str) -> str:
    """Subscription that turns on property push for one device."""
    return f"{REQUEST_PREFIX}{NOTIFY}/{did}/property/#"


def event_filter(did: str) -> str:
    return f"{REQUEST_PREFIX}{NOTIFY}/{did}/event/#"


def encode_request(req_id: int, client_id: str, payload: dict[str, Any] | str) -> bytes:
    text = payload if isinstance(payload, str) else dumps_compact(payload)
    return pack_frame(req_id, text, ret_topic=reply_topic(client_id))


def decode_reply(raw: bytes) -> tuple[int, Any] | None:
    fr = unpack_frame(raw)
    if fr is None:
        return None
    text = fr.payload or "{}"
    try:
        return fr.mid, loads(text)
    except ValueError:
        return fr.mid, {"error": {"code": -1, "message": "reply is not JSON"}}


def devlist_payload(dids: list[str] | None = None) -> dict[str, Any]:
    p: dict[str, Any] = {"info": list(DEVLIST_INFO)}
    if dids:
        p["filter"] = {"did": list(dids)}
    return p


def get_payload(did: str, siid: int, piid: int) -> dict[str, Any]:
    return {"did": did, "siid": siid, "piid": piid}


def set_payload(did: str, siid: int, piid: int, value: Any, rpc_id: int) -> dict[str, Any]:
    """One property per request: the hub's reply carries one result per call."""
    return {"did": did, "rpc": {"id": rpc_id, "method": "set_properties",
                                "params": [{"did": did, "siid": siid, "piid": piid, "value": value}]}}


def action_payload(did: str, siid: int, aiid: int, params: list[Any], rpc_id: int) -> dict[str, Any]:
    return {"did": did, "rpc": {"id": rpc_id, "method": "action",
                                "params": {"did": did, "siid": siid, "aiid": aiid, "in": params}}}


def scene_run_payload(scene_id: str) -> dict[str, Any]:
    return {"id": str(scene_id)}


def parse_devlist_change(raw: bytes) -> list[str] | None:
    """Changed dids from a devListChange push; None when malformed."""
    fr = unpack_frame(raw)
    if fr is None or not fr.payload:
        return None
    try:
        obj = loads(fr.payload)
    except ValueError:
        return None
    lst = obj.get("devList") if isinstance(obj, dict) else None
    if not isinstance(lst, list) or not lst:
        return None
    return [str(d) for d in lst]


@dataclass
class Notify:
    kind: str  # "property" | "event"
    did: str
    siid: int
    iid: int
    body: dict[str, Any]


def parse_notify(client_id: str, topic: str, raw: bytes) -> Notify | None:
    prefix = f"{client_id}/{NOTIFY}/"
    if not topic.startswith(prefix):
        return None
    parts = topic[len(prefix):].split("/")
    if len(parts) != 3 or parts[1] not in ("property", "event"):
        return None
    did, kind, ids = parts
    a, _, b = ids.partition(".")
    try:
        siid, iid = int(a), int(b)
    except ValueError:
        return None
    fr = unpack_frame(raw)
    if fr is None or not fr.payload:
        return None
    obj = loads_object(fr.payload)
    if obj is None:
        return None
    # The body repeats did/siid/piid|eiid; trust it over the topic when present.
    try:
        did = str(obj.get("did", did))
        siid = int(obj.get("siid", siid))
        iid = int(obj.get("piid" if kind == "property" else "eiid", iid))
    except (TypeError, ValueError, OverflowError):   # OverflowError: JSON Infinity
        return None
    if kind == "property" and "value" not in obj:
        return None
    if kind == "event" and not isinstance(obj.get("arguments"), list):
        obj = {**obj, "arguments": []}
    return Notify(kind, did, siid, iid, obj)


def result_code(obj: Any) -> int:
    if isinstance(obj, dict):
        for k in ("code", "error_code"):
            if isinstance(obj.get(k), int):
                return obj[k]
        err = obj.get("error")
        if isinstance(err, dict) and isinstance(err.get("code"), int):
            return err["code"]
    return 0
