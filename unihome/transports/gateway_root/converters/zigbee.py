"""Zigbee (lumi) report decoding and command encoding for a rooted gateway.

The in-gateway daemon speaks JSON over MQTT. Two report shapes are common:

* MIoT-spec (newer firmware)::

    {"cmd": "report", "did": "lumi.158d00..", "mi_spec":
        [{"siid": 2, "piid": 1, "value": true}]}

* legacy lumi resources::

    {"cmd": "report", "did": "lumi.158d00..", "params":
        [{"res_name": "4.1.85", "value": 1}]}

MIoT-spec reports decode directly. Legacy ``res_name`` reports need a per-model
resource map (``res_name -> (siid, piid)``); unknown resources are skipped, not
guessed. Commands back to the gateway are built with :func:`encode_set` /
:func:`encode_action` (published on ``zigbee/send``).
"""
from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from typing import Any

from unihome.core.types import ActionCall, Event, PropKey, PropValue, TransportKind

_LOG = logging.getLogger(__name__)

ResMap = Mapping[str, tuple[int, int]]  # res_name -> (siid, piid)


def decode_report(payload: bytes | str | dict, *, res_map: ResMap | None = None) -> list[PropValue]:
    """Decode a ``zigbee/recv`` report into PropValues.

    Returns an empty list for non-report payloads or unmapped legacy resources.
    """
    data = _as_dict(payload)
    if not data:
        return []
    cmd = data.get("cmd")
    if cmd not in ("report", "heartbeat", "read_rsp", "write_rsp"):
        return []
    did = data.get("did")
    if not isinstance(did, str) or not did:
        return []

    out: list[PropValue] = []
    for item in data.get("mi_spec", []) or []:
        try:
            key = PropKey(did=did, siid=int(item["siid"]), piid=int(item["piid"]))
        except (KeyError, TypeError, ValueError):
            continue
        out.append(
            PropValue(key=key, value=item.get("value"), code=int(item.get("code", 0)),
                      source=TransportKind.GATEWAY_ROOT)
        )

    if res_map:
        for item in data.get("params", []) or []:
            res_name = item.get("res_name")
            mapped = res_map.get(res_name) if isinstance(res_name, str) else None
            if mapped is None:
                _LOG.debug("zigbee: unmapped res_name %r on %s", res_name, did)
                continue
            siid, piid = mapped
            out.append(
                PropValue(key=PropKey(did=did, siid=siid, piid=piid),
                          value=item.get("value"), source=TransportKind.GATEWAY_ROOT)
            )
    return out


def decode_event(payload: bytes | str | dict, *, res_map: ResMap | None = None) -> list[Event]:
    """Decode a gateway Zigbee event frame (``cmd == "report"`` with ``eiid``)."""
    data = _as_dict(payload)
    if not data or data.get("cmd") not in ("report", "event"):
        return []
    did = data.get("did")
    if not isinstance(did, str) or not did:
        return []
    out: list[Event] = []
    for item in data.get("mi_spec_event", []) or []:
        try:
            out.append(
                Event(did=did, siid=int(item["siid"]), eiid=int(item["eiid"]),
                      args=list(item.get("args", [])), source=TransportKind.GATEWAY_ROOT)
            )
        except (KeyError, TypeError, ValueError):
            continue
    return out


def encode_set(did: str, values: Iterable[PropValue]) -> bytes:
    """Build a ``zigbee/send`` write command for one or more properties."""
    mi_spec = [
        {"siid": v.key.siid, "piid": v.key.piid, "value": v.value}
        for v in values
    ]
    return _dump({"cmd": "write", "did": did, "mi_spec": mi_spec})


def encode_action(call: ActionCall) -> bytes:
    """Build a ``zigbee/send`` action command."""
    body: dict[str, Any] = {
        "cmd": "action",
        "did": call.did,
        "mi_spec": [{"siid": call.siid, "aiid": call.aiid, "in": list(call.params)}],
    }
    return _dump(body)


def encode_get(did: str, keys: Iterable[PropKey]) -> bytes:
    """Build a ``zigbee/send`` read command."""
    mi_spec = [{"siid": k.siid, "piid": k.piid} for k in keys]
    return _dump({"cmd": "read", "did": did, "mi_spec": mi_spec})


# -- helpers ---------------------------------------------------------------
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


def _dump(obj: dict) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode("utf-8")
