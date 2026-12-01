"""Central hub local MIPS topics and payloads (original code; protocol facts only).

Requests: PUBLISH to `master/<method>` with
    {"id": <int>, "ret_topic": "<client_id>/reply", "payload": "<json text>"}
Replies arrive on `<client_id>/reply` as {"id": <int>, "payload": "<json text>"}.
Pushes are delivered under the client's own prefix:
    <client_id>/appMsg/notify/iot/<did>/property/<siid>.<piid>
    <client_id>/appMsg/notify/iot/<did>/event/<siid>.<eiid>
    <client_id>/appMsg/devListChange
All topic strings live here so a firmware difference is a one-line change.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

M_GET = "proxy/get"
M_SET = "proxy/set"
M_RPC = "proxy/rpcReq"
M_DEVLIST = "proxy/getDevList"

REQUEST_PREFIX = "master/"
NOTIFY = "appMsg/notify/iot"
DEVLIST_CHANGE = "appMsg/devListChange"


def request_topic(method: str) -> str:
    return REQUEST_PREFIX + method


def reply_topic(client_id: str) -> str:
    return f"{client_id}/reply"


def devlist_change_topic(client_id: str) -> str:
    return f"{client_id}/{DEVLIST_CHANGE}"


def prop_filter(client_id: str, did: str) -> str:
    return f"{client_id}/{NOTIFY}/{did}/property/#"


def event_filter(client_id: str, did: str) -> str:
    return f"{client_id}/{NOTIFY}/{did}/event/#"


def encode_request(req_id: int, client_id: str, payload: dict[str, Any]) -> bytes:
    return json.dumps({"id": req_id, "ret_topic": reply_topic(client_id),
                       "payload": json.dumps(payload, separators=(",", ":"))},
                      separators=(",", ":")).encode()


def _inner(obj: Any) -> Any:
    """Unwrap a `payload` field that is JSON text (or already an object)."""
    if isinstance(obj, dict) and "payload" in obj:
        p = obj["payload"]
        if isinstance(p, (str, bytes)):
            try:
                return json.loads(p)
            except ValueError:
                return p
        return p
    return obj


def decode_reply(raw: bytes) -> tuple[int, Any] | None:
    try:
        obj = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("id"), int):
        return None
    return obj["id"], _inner(obj)


def get_payload(did: str, siid: int, piid: int) -> dict[str, Any]:
    return {"did": did, "siid": siid, "piid": piid}


def set_payload(items: list[tuple[str, int, int, Any]]) -> dict[str, Any]:
    return {"rpc": {"id": 0, "method": "set_properties",
                    "params": [{"did": d, "siid": s, "piid": p, "value": v} for d, s, p, v in items]}}


def action_payload(did: str, siid: int, aiid: int, params: list[Any]) -> dict[str, Any]:
    return {"did": did, "rpc": {"id": 0, "method": "action",
                                "params": {"did": did, "siid": siid, "aiid": aiid, "in": params}}}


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
    try:
        obj = _inner(json.loads(raw))
    except ValueError:
        return None
    if isinstance(obj, dict) and isinstance(obj.get("params"), (dict, list)):
        obj = obj["params"]
    if isinstance(obj, list):
        obj = next((o for o in obj if isinstance(o, dict)), {})
    if not isinstance(obj, dict):
        return None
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
