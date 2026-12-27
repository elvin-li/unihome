"""miio LAN push: subscribe to a device's property and event uplink.

Protocol summary:

* Probe: 32-byte header ``21 31 00 20``, twelve ``ff``, ``MDID``, u64 subscriber id
  (big-endian), four zero bytes. Devices still emit plain hello replies; ``MDID``
  probes also carry the device's subscription state.
* Probe reply: ``[16:20] == b"MSUB"`` and ``[24:27] == b"PUB"`` mark a subscription
  report; ``[20:24]`` = u32 ``update_ts``, ``[27]`` = state, ``[28] == 0xfe`` =
  wildcard support. Wildcard devices reporting state 0, 1, or 4 with a foreign
  ``update_ts`` require subscription renewal.
* Subscribe RPC: ``miIO.sub`` with params ``{"version": "2.0", "did": <subscriber
  id>, "update_ts": <unix s>, "sub_method": "."}``; success is ``result.code == 0``.
* Uplink: encrypted ``properties_changed`` or ``event_occured`` requests from the
  device. Each request is acknowledged with ``{"id": <same id>, "result": {"code": 0}}``;
  duplicate ``(did, id)`` pairs within 5 s are acknowledged without re-delivery.
* Keepalive: re-probes after 20 s, 40 s, then every 50 s (±10 %) while answered;
  3 fast retries 5 s apart on silence before marking the device offline.
"""
from __future__ import annotations

import random
import secrets
import struct
from dataclasses import dataclass
from typing import Any

from unihome.core.types import Event, PropKey, PropValue, TransportKind
from unihome.transports._common import coerce_int

from .protocol import HEADER_LEN, MAGIC, SHORT_PREFIX, header16

# Constants of the LAN subscription protocol
PROBE_LEN = HEADER_LEN
MDID, MSUB, PUB = b"MDID", b"MSUB", b"PUB"
WILDCARD = 0xFE
RESUB_STATES = (0, 1, 4)
KA_MIN, KA_MAX = 10.0, 50.0
FAST_PING, FAST_PINGS = 5.0, 3
DUP_WINDOW = 5.0

M_SUB, M_UNSUB = "miIO.sub", "miIO.unsub"
M_PROPS, M_EVENT = "properties_changed", "event_occured"
_EVENT_ALIASES = (M_EVENT, "event_occurred")
_U32 = struct.Struct(">I")
_U64 = struct.Struct(">Q")
_FF4 = b"\xff" * 4
_FF12 = b"\xff" * 12
_FF16 = b"\xff" * 16
_ZERO3 = b"\x00" * 3
_ZERO4 = b"\x00" * 4


def new_subscriber_id() -> int:
    return secrets.randbits(64)


def subscriber_id(client_id: object = None) -> int:
    """Return numeric install id when valid, otherwise a fresh random 64-bit id."""
    if client_id not in (None, "") and not isinstance(client_id, bool):
        try:
            return int(client_id)  # type: ignore[call-overload]
        except (TypeError, ValueError, OverflowError):
            pass
    return new_subscriber_id()


def build_probe(subscriber: int) -> bytes:
    return SHORT_PREFIX + _FF12 + MDID + _U64.pack(subscriber & 0xFFFFFFFFFFFFFFFF) + _ZERO4


def is_probe(data: bytes) -> bool:
    """Return True for a plain hello or MDID probe packet."""
    if not isinstance(data, (bytes, bytearray)) or len(data) != PROBE_LEN:
        return False
    return (
        data[:4] == SHORT_PREFIX
        and data[4:16] == _FF12
        and data[16:20] in (MDID, _FF4)
    )


@dataclass(frozen=True, slots=True)
class SubStatus:
    update_ts: int
    state: int
    wildcard: bool

    def needs_subscribe(self, our_ts: int, subscribed: bool = True) -> bool:
        """Return True when wildcard state 0/1/4 has a foreign ``update_ts`` or we are unsubscribed."""
        if not self.wildcard or self.state not in RESUB_STATES:
            return False
        return self.update_ts != our_ts or not subscribed


def parse_sub_status(data: bytes) -> SubStatus | None:
    if not isinstance(data, (bytes, bytearray)) or len(data) != PROBE_LEN or data[:2] != MAGIC:
        return None
    if data[16:20] != MSUB or data[24:27] != PUB:
        return None
    return SubStatus(
        update_ts=_U32.unpack_from(data, 20)[0],
        state=data[27],
        wildcard=data[28] == WILDCARD,
    )


def build_probe_reply(did: int, stamp: int, sub: SubStatus | None = None) -> bytes:
    """Build a probe reply frame for ``did`` and ``stamp``."""
    head = header16(did, stamp)
    if sub is None:
        return head + _FF16
    tail = (
        MSUB + _U32.pack(sub.update_ts) + PUB + bytes((sub.state,))
        + bytes((WILDCARD if sub.wildcard else 0,)) + _ZERO3
    )
    return head + tail


def sub_params(subscriber: int | str, update_ts: int) -> dict[str, Any]:
    return {"version": "2.0", "did": str(subscriber), "update_ts": int(update_ts), "sub_method": "."}


def sub_ok(result: Any) -> bool:
    return isinstance(result, dict) and result.get("code") == 0


def ack(msg_id: int) -> dict[str, Any]:
    return {"id": msg_id, "result": {"code": 0}}


def is_uplink(msg: dict) -> bool:
    return isinstance(msg.get("method"), str) and "params" in msg


def parse_uplink(did: str, msg: dict, kind: TransportKind) -> tuple[list[PropValue], list[Event]]:
    """Props and events carried by one uplink message from ``did``."""
    method, params = msg.get("method"), msg.get("params")
    props: list[PropValue] = []
    events: list[Event] = []
    if method == M_PROPS and isinstance(params, (list, dict)):
        items = (params,) if isinstance(params, dict) else params
        for p in items:
            if not isinstance(p, dict) or "siid" not in p or "piid" not in p or "value" not in p:
                continue
            siid = coerce_int(p["siid"])
            piid = coerce_int(p["piid"])
            if siid is None or piid is None:
                continue
            raw_code = p.get("code")
            p_code = coerce_int(raw_code, -1) if raw_code is not None else 0
            item_did = str(p.get("did") or did)
            props.append(PropValue(key=PropKey(item_did, siid, piid), value=p["value"], code=p_code, source=kind))
    elif method in _EVENT_ALIASES and isinstance(params, (list, dict)):
        items = (params,) if isinstance(params, dict) else params
        for ev_obj in items:
            if not isinstance(ev_obj, dict):
                continue
            siid = coerce_int(ev_obj.get("siid"))
            eiid = coerce_int(ev_obj.get("eiid"))
            if siid is None or eiid is None:
                continue
            ev_did = str(ev_obj.get("did") or did)
            args = ev_obj.get("arguments")
            events.append(
                Event(
                    did=ev_did,
                    siid=siid,
                    eiid=eiid,
                    args=args if isinstance(args, list) else [],
                    source=kind,
                )
            )
    return props, events


def next_keepalive(current: float) -> float:
    """Doubling keepalive interval, capped, with ±10 % jitter."""
    nxt = min(max(current, KA_MIN / 2) * 2, KA_MAX)
    return nxt * (0.9 + 0.2 * random.random())


__all__ = [
    "SubStatus",
    "ack",
    "build_probe",
    "build_probe_reply",
    "is_probe",
    "is_uplink",
    "new_subscriber_id",
    "next_keepalive",
    "parse_sub_status",
    "parse_uplink",
    "sub_ok",
    "sub_params",
    "subscriber_id",
]
