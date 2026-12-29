"""Central hub local MIPS topics and payloads (original code; protocol facts only).

Facts are cross-checked against the hub behaviour that ha_xiaomi_home relies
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

import codecs
import struct
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from unihome.core.native import get_native_core
from unihome.net.jsonwire import dumps_bytes, loads, loads_object
from unihome.transports._common import is_strict_int

_NATIVE = get_native_core()
_MIPS_PACK = _NATIVE.mips_pack
_MIPS_UNPACK = _NATIVE.mips_unpack

# Hub protocol fact (docs/central-protocol.md): method names, topics and frame layout
M_GET = "proxy/get"
M_RPC = "proxy/rpcReq"
M_SET = M_RPC  # set_properties travels as an rpc; there is no proxy/set
M_DEVLIST = "proxy/getDevList"
M_SCENES = "proxy/getMijiaActionGroupList"
M_SCENE_RUN = "proxy/execMijiaActionGroup"

REQUEST_PREFIX = "master/"
LOCAL_PREFIX = "local/"
NOTIFY = "appMsg/notify/iot"
DEVLIST_CHANGE = "appMsg/devListChange"

_LOCAL_METHODS = {
    M_GET: "appMsg/get",
    M_RPC: "appMsg/rpcReq",
    M_DEVLIST: "appMsg/getDevList",
    M_SCENES: "automation/getMijiaActionGroupList",
    M_SCENE_RUN: "automation/execMijiaActionGroup",
}

MQTT_VERSION = 5
QOS = 2
KEEPALIVE = 60
REQUEST_TIMEOUT = 10.0
RECONNECT_MIN = 6.0
RECONNECT_MAX = 60.0
SENDER = "local"

# fields asked for in a device-list request; the hub returns only these
DEVLIST_INFO = ("name", "model", "urn", "online", "specV2Access", "pushAvailable")

CODE_HUB_TIMEOUT = -10006  # hub code for a request that receives no answer

# frame record types
F_ID, F_RET_TOPIC, F_PAYLOAD, F_FROM = 0, 1, 2, 3
U32_MAX = 0xFFFFFFFF


_HDR_ID = struct.Struct("<IBI")
_HDR_STR = struct.Struct("<IB")
_U32_LE = struct.Struct("<I")
_utf8_decode = codecs.utf_8_decode
_SENDER_LOCAL_BYTES = SENDER.encode("utf-8")
_SENDER_LOCAL_TLV = _HDR_STR.pack(len(_SENDER_LOCAL_BYTES) + 1, F_FROM) + _SENDER_LOCAL_BYTES + b"\x00"
_LOCAL_NOTIFY_PREFIX = f"{LOCAL_PREFIX}{NOTIFY}/"
_LOCAL_DEVLIST_TOPIC = f"{LOCAL_PREFIX}{DEVLIST_CHANGE}"
_REQ_DEVLIST_TOPIC = f"{REQUEST_PREFIX}{DEVLIST_CHANGE}"


@dataclass(slots=True)
class Frame:
    mid: int = 0
    payload: str | None = None
    ret_topic: str | None = None
    sender: str | None = None


def pack_frame(mid: int, payload: str, *, sender: str | None = SENDER,
               ret_topic: str | None = None) -> bytes:
    if not 0 <= mid <= U32_MAX:
        raise ValueError("frame id out of range")
    raw_nul = payload.encode("utf-8") + b"\x00"
    return _MIPS_PACK(mid, raw_nul, ret_topic or None, sender or "")


_MAX_FRAME_BYTES = 2 * 1024 * 1024
_MAX_RET_TOPIC_LEN = 512


def unpack_frame(raw: bytes | bytearray | memoryview) -> Frame | None:
    """Decode a MIPS frame; None when the bytes are malformed or non-UTF-8."""
    rlen = len(raw)
    if not rlen or rlen > _MAX_FRAME_BYTES:
        return None
    if isinstance(raw, (bytes, bytearray)):
        res = _MIPS_UNPACK(raw)
        if res is not None:
            mid, version, ret_topic, payload_b = res
            if "\ufffd" not in version and (ret_topic is None or (ret_topic != "" and "\ufffd" not in ret_topic)):
                if payload_b:
                    try:
                        payload_s: str | None = _utf8_decode(payload_b.rstrip(b"\x00"), "strict", True)[0]
                    except UnicodeDecodeError:
                        return None
                else:
                    payload_s = None
                return Frame(
                    mid=mid,
                    payload=payload_s,
                    ret_topic=ret_topic,
                    sender=version or None,
                )
    fr = Frame()
    off, seen = 0, False
    mv = memoryview(raw)
    unpack_hdr = _HDR_STR.unpack_from
    try:
        while off < rlen:
            if off + 5 > rlen:
                return None
            ln, rtype = unpack_hdr(mv, off)
            off += 5
            if off + ln > rlen:
                return None
            if rtype == F_ID:
                fr.mid = (
                    _U32_LE.unpack_from(mv, off)[0]
                    if ln == 4
                    else int.from_bytes(mv[off:off + ln], "little")
                )
            elif rtype in (F_RET_TOPIC, F_PAYLOAD, F_FROM):
                if rtype == F_RET_TOPIC and ln > _MAX_RET_TOPIC_LEN and mv[off + _MAX_RET_TOPIC_LEN] != 0:
                    return None
                end = off + ln
                if end > off and mv[end - 1] == 0:
                    end -= 1
                    while end > off and mv[end - 1] == 0:
                        end -= 1
                if rtype == F_RET_TOPIC and end - off > _MAX_RET_TOPIC_LEN:
                    return None
                try:
                    text = _utf8_decode(mv[off:end], "strict", True)[0]
                except UnicodeDecodeError:
                    return None
                if rtype == F_PAYLOAD:
                    fr.payload = text
                elif rtype == F_RET_TOPIC:
                    fr.ret_topic = text
                else:
                    fr.sender = text
            off += ln
            seen = True
        return fr if seen else None
    finally:
        mv.release()


def _unpack_payload_bytes(raw: bytes | bytearray | memoryview) -> tuple[int, bytes | None] | None:
    """Fast-path MIPS decoder returning ``(mid, payload_bytes)`` without UTF-8 decode copy."""
    rlen = len(raw)
    if not rlen or rlen > _MAX_FRAME_BYTES:
        return None
    if isinstance(raw, (bytes, bytearray)):
        res = _MIPS_UNPACK(raw)
        if res is not None:
            mid, _ver, _rt, payload_b = res
            return (mid, payload_b.rstrip(b"\x00")) if payload_b else (mid, None)
    mid = 0
    payload: bytes | None = None
    off, seen = 0, False
    mv = memoryview(raw)
    unpack_hdr = _HDR_STR.unpack_from
    try:
        while off < rlen:
            if off + 5 > rlen:
                return None
            ln, rtype = unpack_hdr(mv, off)
            off += 5
            if off + ln > rlen:
                return None
            if rtype == F_ID:
                mid = (
                    _U32_LE.unpack_from(mv, off)[0]
                    if ln == 4
                    else int.from_bytes(mv[off:off + ln], "little")
                )
            elif rtype == F_PAYLOAD:
                end = off + ln
                if end > off and mv[end - 1] == 0:
                    end -= 1
                    while end > off and mv[end - 1] == 0:
                        end -= 1
                payload = raw[off:end] if type(raw) is bytes else bytes(mv[off:end])
            off += ln
            seen = True
        return (mid, payload) if seen else None
    finally:
        mv.release()


@lru_cache(maxsize=64)
def request_topic(method: str, *, local_bus: bool = False) -> str:
    if local_bus:
        return LOCAL_PREFIX + _LOCAL_METHODS.get(method, method)
    return REQUEST_PREFIX + method


@lru_cache(maxsize=64)
def reply_topic(client_id: str) -> str:
    return f"{client_id}/reply"


@lru_cache(maxsize=64)
def devlist_change_topic(client_id: str, *, local_bus: bool = False) -> str:
    """Topic the hub delivers device-list changes on."""
    if local_bus:
        return _LOCAL_DEVLIST_TOPIC
    return f"{client_id}/{DEVLIST_CHANGE}"


def base_filters(client_id: str, *, local_bus: bool = False) -> list[str]:
    """Subscribed once per connection."""
    return [f"{client_id}/#", _LOCAL_DEVLIST_TOPIC if local_bus else _REQ_DEVLIST_TOPIC]


def prop_filter(did: str, *, local_bus: bool = False) -> str:
    """Subscription that turns on property push for one device."""
    prefix = LOCAL_PREFIX if local_bus else REQUEST_PREFIX
    return f"{prefix}{NOTIFY}/{did}/property/#"


def event_filter(did: str, *, local_bus: bool = False) -> str:
    prefix = LOCAL_PREFIX if local_bus else REQUEST_PREFIX
    return f"{prefix}{NOTIFY}/{did}/event/#"


@lru_cache(maxsize=64)
def _reply_topic_tlv(client_id: str) -> bytes:
    raw = reply_topic(client_id).encode("utf-8")
    return _HDR_STR.pack(len(raw) + 1, F_RET_TOPIC) + raw + b"\x00"


def encode_request(req_id: int, client_id: str, payload: dict[str, Any] | str) -> bytes:
    if not 0 <= req_id <= U32_MAX:
        raise ValueError("frame id out of range")
    raw = payload.encode("utf-8") if isinstance(payload, str) else dumps_bytes(payload)
    return _MIPS_PACK(req_id, raw + b"\x00", reply_topic(client_id), SENDER)


def decode_reply(raw: bytes) -> tuple[int, Any] | None:
    unpacked = _unpack_payload_bytes(raw)
    if unpacked is None:
        return None
    mid, payload_b = unpacked
    if not payload_b:
        return mid, {}
    try:
        return mid, loads(payload_b)
    except UnicodeDecodeError:
        return None
    except ValueError:
        return mid, {"error": {"code": -1, "message": "reply is not JSON"}}


def devlist_payload(dids: list[str] | None = None) -> dict[str, Any]:
    p: dict[str, Any] = {"info": list(DEVLIST_INFO)}
    if dids:
        p["filter"] = {"did": list(dids)}
    return p


def get_payload(did: str, siid: int, piid: int, *, local_bus: bool = False) -> dict[str, Any]:
    if local_bus:
        return {"type": "iot", "params": {"did": did, "siid": siid, "piid": piid}}
    return {"did": did, "siid": siid, "piid": piid}


def set_payload(did: str, siid: int, piid: int, value: Any, rpc_id: int,
                *, local_bus: bool = False) -> dict[str, Any]:
    """One property per request: the hub's reply carries one result per call."""
    rpc = {"id": rpc_id, "method": "set_properties",
           "params": [{"did": did, "siid": siid, "piid": piid, "value": value}]}
    if local_bus:
        return {"type": "iot", "params": {"did": did, "RPC": rpc}}
    return {"did": did, "rpc": rpc}


def action_payload(did: str, siid: int, aiid: int, params: list[Any], rpc_id: int,
                   *, local_bus: bool = False) -> dict[str, Any]:
    rpc = {"id": rpc_id, "method": "action",
           "params": {"did": did, "siid": siid, "aiid": aiid, "in": params}}
    if local_bus:
        return {"type": "iot", "params": {"did": did, "RPC": rpc}}
    return {"did": did, "rpc": rpc}


def scene_run_payload(scene_id: str) -> dict[str, Any]:
    return {"id": str(scene_id)}


def parse_devlist_change(raw: bytes) -> list[str] | None:
    """Changed dids from a devListChange push; None when malformed."""
    unpacked = _unpack_payload_bytes(raw)
    if unpacked is None or not unpacked[1]:
        return None
    try:
        obj = loads(unpacked[1])
    except ValueError:
        return None
    lst = obj.get("devList") if isinstance(obj, dict) else None
    if not isinstance(lst, list) or not lst:
        return None
    return [str(d) for d in lst]


@dataclass(slots=True)
class Notify:
    kind: str  # "property" | "event"
    did: str
    siid: int
    iid: int
    body: dict[str, Any]


_PROP_KINDS = ("property", "properties_changed")
_EVENT_KINDS = ("event", "event_occured", "event_occurred")


@lru_cache(maxsize=64)
def _notify_prefixes(client_id: str, local_bus: bool) -> tuple[str, ...]:
    base = f"{client_id}/{NOTIFY}/"
    return (base, _LOCAL_NOTIFY_PREFIX) if local_bus else (base,)


def _notify_topic_parts(client_id: str, topic: str, *, local_bus: bool) -> tuple[str, str, str | None] | None:
    prefixes = _notify_prefixes(client_id, local_bus)
    rest: str | None = None
    for pfx in prefixes:
        if topic.startswith(pfx):
            rest = topic[len(pfx):]
            break
    if rest is None:
        return None
    parts = rest.split("/")
    if len(parts) not in (2, 3):
        return None
    raw_kind = parts[1]
    if raw_kind in _PROP_KINDS:
        kind = "property"
    elif raw_kind in _EVENT_KINDS:
        kind = "event"
    else:
        return None
    did = parts[0]
    ids = parts[2] if len(parts) == 3 else None
    return did, kind, ids


def _coerce_notify_item(did: str, kind: str, topic_siid: int | None, topic_iid: int | None,
                        obj: dict[str, Any]) -> Notify | None:
    raw_did = obj.get("did")
    raw_siid = obj.get("siid")
    raw_iid = obj.get("piid" if kind == "property" else "eiid")
    if isinstance(raw_siid, bool) or isinstance(raw_iid, bool):
        return None
    try:
        if raw_did not in (None, ""):
            did = str(raw_did)
        siid = int(raw_siid) if raw_siid is not None else topic_siid
        iid = int(raw_iid) if raw_iid is not None else topic_iid
    except (TypeError, ValueError, OverflowError):   # OverflowError: JSON Infinity
        return None
    if not did or siid is None or iid is None:
        return None
    if kind == "property" and "value" not in obj:
        return None
    if kind == "event" and not isinstance(obj.get("arguments"), list):
        obj = {**obj, "arguments": []}
    return Notify(kind, did, siid, iid, obj)


def _decode_notify_frame(
    client_id: str, topic: str, raw: bytes, *, local_bus: bool
) -> tuple[str, str, int | None, int | None, dict[str, Any]] | None:
    parsed = _notify_topic_parts(client_id, topic, local_bus=local_bus)
    if parsed is None:
        return None
    did, kind, ids = parsed
    topic_siid: int | None = None
    topic_iid: int | None = None
    if ids is not None:
        a, _, b = ids.partition(".")
        try:
            topic_siid, topic_iid = int(a), int(b)
        except ValueError:
            return None
    unpacked = _unpack_payload_bytes(raw)
    if unpacked is None or not unpacked[1]:
        return None
    obj = loads_object(unpacked[1], lossy=False)
    if obj is None:
        return None
    return did, kind, topic_siid, topic_iid, obj


def _unwrap_notify_dict(kind: str, obj: dict[str, Any]) -> dict[str, Any]:
    method = obj.get("method")
    params = obj.get("params")
    if (
        isinstance(method, str)
        and isinstance(params, dict)
        and ((kind == "event" and method in _EVENT_KINDS) or (kind == "property" and method in _PROP_KINDS))
    ):
        return params
    return obj


def parse_notify(client_id: str, topic: str, raw: bytes, *, local_bus: bool = False) -> Notify | None:
    decoded = _decode_notify_frame(client_id, topic, raw, local_bus=local_bus)
    if decoded is None:
        return None
    did, kind, topic_siid, topic_iid, obj = decoded
    return _coerce_notify_item(did, kind, topic_siid, topic_iid, _unwrap_notify_dict(kind, obj))


def parse_notifies(client_id: str, topic: str, raw: bytes, *, local_bus: bool = False) -> list[Notify]:
    """Like :func:`parse_notify`, also expanding ``properties_changed`` batch lists."""
    decoded = _decode_notify_frame(client_id, topic, raw, local_bus=local_bus)
    if decoded is None:
        return []
    did, kind, topic_siid, topic_iid, obj = decoded
    method = obj.get("method")
    params = obj.get("params")
    if kind == "property" and method in _PROP_KINDS and isinstance(params, list):
        out: list[Notify] = []
        for item in params:
            if isinstance(item, dict):
                n = _coerce_notify_item(did, kind, topic_siid, topic_iid, item)
                if n is not None:
                    out.append(n)
        return out
    n = _coerce_notify_item(did, kind, topic_siid, topic_iid, _unwrap_notify_dict(kind, obj))
    return [n] if n is not None else []


def result_code(obj: Any) -> int:
    if isinstance(obj, dict):
        for k in ("code", "error_code"):
            v = obj.get(k)
            if is_strict_int(v) and v != 0:
                return v
        err = obj.get("error")
        if isinstance(err, dict):
            ev = err.get("code")
            if is_strict_int(ev) and ev != 0:
                return ev
        res = obj.get("result")
        if isinstance(res, dict):
            return result_code(res)
        if isinstance(res, list) and len(res) == 1 and isinstance(res[0], dict):
            return result_code(res[0])
    return 0
