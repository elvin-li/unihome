"""miio LAN push: subscribe to a device's property/event uplink (P1-4).

Protocol facts (cross-checked against the LAN code ha_xiaomi_home relies on;
the implementation here is our own):

* Probe: a 32-byte header `21 31 00 20`, twelve `ff`, `MDID`, the subscriber id
  (u64 big-endian), four zero bytes. Plain hello replies still arrive; the
  MDID form lets the device answer with its subscription state.
* Probe reply bytes: `[16:20] == b"MSUB"` and `[24:27] == b"PUB"` mark a
  subscription report; `[20:24]` = u32 update_ts of the current subscription,
  `[27]` = state, `[28] == 0xfe` = the device accepts a wildcard subscription.
  A device that accepts wildcards and reports state 0, 1 or 4 with an
  update_ts other than ours needs (re)subscribing.
* Subscribe RPC: `miIO.sub` with params {"version": "2.0", "did": <subscriber
  id as text>, "update_ts": <unix s>, "sub_method": "."}; success is
  `result.code == 0`. `miIO.unsub` takes the same params with the old ts.
* Uplink: encrypted requests from the device with `method`
  `properties_changed` (params: list of {did, siid, piid, value}) or
  `event_occured` [sic] (params: {did, siid, eiid, arguments}). Each must be
  answered with {"id": <same id>, "result": {"code": 0}}. The same (did, id)
  seen again within 5 s is a resend: answer it, do not deliver it twice.
* Keepalive while subscribed: re-probe after 20 s, then 40 s, then every 50 s
  (±10 %) while the device answers; on silence probe 3 more times 5 s apart, then
  the device is offline and the subscription has lapsed.
"""
from __future__ import annotations

import random
import struct
from dataclasses import dataclass
from typing import Any

from unihome.core.types import Event, PropKey, PropValue, TransportKind

from .protocol import HEADER_LEN, MAGIC, SHORT_PREFIX, header16

# Backlog P1-4: constants of the LAN subscription protocol
PROBE_LEN = HEADER_LEN
MDID, MSUB, PUB = b"MDID", b"MSUB", b"PUB"
WILDCARD = 0xFE
RESUB_STATES = (0, 1, 4)
KA_MIN, KA_MAX = 10.0, 50.0
FAST_PING, FAST_PINGS = 5.0, 3
DUP_WINDOW = 5.0
SUB_TIMEOUT = 5.0

M_SUB, M_UNSUB = "miIO.sub", "miIO.unsub"
M_PROPS, M_EVENT = "properties_changed", "event_occured"
_EVENT_ALIASES = (M_EVENT, "event_occurred")


def new_subscriber_id() -> int:
    return random.SystemRandom().getrandbits(64)


def subscriber_id(client_id: object = None) -> int:
    """The install id as a number when it is one, else a fresh random 64-bit id."""
    if client_id not in (None, ""):
        try:
            return int(client_id)  # type: ignore[call-overload]
        except (TypeError, ValueError):
            pass
    return new_subscriber_id()


def build_probe(subscriber: int) -> bytes:
    return (SHORT_PREFIX + b"\xff" * 12 + MDID
            + struct.pack(">Q", subscriber & 0xFFFFFFFFFFFFFFFF) + b"\x00" * 4)


def is_probe(data: bytes) -> bool:
    """A plain hello or an MDID probe (what a device answers to)."""
    if len(data) != PROBE_LEN or bytes(data[:4]) != SHORT_PREFIX:
        return False
    return bytes(data[4:16]) == b"\xff" * 12 and (bytes(data[16:20]) in (MDID, b"\xff" * 4))


@dataclass(frozen=True, slots=True)
class SubStatus:
    update_ts: int
    state: int
    wildcard: bool

    def needs_subscribe(self, our_ts: int, subscribed: bool = True) -> bool:
        """Reference rule: wildcard + state 0/1/4 + a foreign update_ts. We also
        subscribe when we hold no subscription yet (a fresh device may report ts 0)."""
        if not self.wildcard or self.state not in RESUB_STATES:
            return False
        return self.update_ts != our_ts or not subscribed


def parse_sub_status(data: bytes) -> SubStatus | None:
    if len(data) != PROBE_LEN or bytes(data[:2]) != MAGIC:
        return None
    if bytes(data[16:20]) != MSUB or bytes(data[24:27]) != PUB:
        return None
    return SubStatus(update_ts=struct.unpack(">I", data[20:24])[0], state=data[27],
                     wildcard=data[28] == WILDCARD)


def build_probe_reply(did: int, stamp: int, sub: SubStatus | None = None) -> bytes:
    """What a push-capable device answers to a probe (used by fakes and tests)."""
    head = header16(did, stamp)
    if sub is None:
        return head + b"\xff" * 16
    tail = (MSUB + struct.pack(">I", sub.update_ts) + PUB + bytes((sub.state,))
            + bytes((WILDCARD if sub.wildcard else 0,)) + b"\x00" * 3)
    return head + tail


def sub_params(subscriber: int | str, update_ts: int) -> dict[str, Any]:
    return {"version": "2.0", "did": str(subscriber), "update_ts": int(update_ts), "sub_method": "."}


def sub_ok(result: Any) -> bool:
    return isinstance(result, dict) and result.get("code") == 0


def ack(msg_id: int) -> dict[str, Any]:
    return {"id": msg_id, "result": {"code": 0}}


def is_uplink(msg: dict) -> bool:
    return isinstance(msg.get("method"), str) and "params" in msg


def _strict_int(v: Any) -> int | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v) if v.is_integer() else None
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return None


def parse_uplink(did: str, msg: dict, kind: TransportKind) -> tuple[list[PropValue], list[Event]]:
    """Props and events carried by one uplink message from ``did``."""
    method, params = msg.get("method"), msg.get("params")
    props: list[PropValue] = []
    events: list[Event] = []
    if method == M_PROPS and isinstance(params, (list, dict)):
        items = [params] if isinstance(params, dict) else params
        for p in items:
            if not isinstance(p, dict) or "siid" not in p or "piid" not in p or "value" not in p:
                continue
            siid = _strict_int(p["siid"])
            piid = _strict_int(p["piid"])
            if siid is None or piid is None:
                continue
            raw_code = p.get("code")
            p_code = _strict_int(raw_code) if raw_code is not None else 0
            if p_code is None:
                p_code = -1
            item_did = str(p.get("did") or did)
            key = PropKey(item_did, siid, piid)
            props.append(PropValue(key=key, value=p["value"], code=p_code, source=kind))
    elif method in _EVENT_ALIASES:
        ev_obj = params[0] if isinstance(params, list) and len(params) == 1 else params
        if not isinstance(ev_obj, dict):
            return props, events
        siid = _strict_int(ev_obj.get("siid"))
        eiid = _strict_int(ev_obj.get("eiid"))
        if siid is None or eiid is None:
            return props, events
        ev_did = str(ev_obj.get("did") or did)
        args = ev_obj.get("arguments")
        events.append(Event(did=ev_did, siid=siid, eiid=eiid,
                            args=args if isinstance(args, list) else [], source=kind))
    return props, events


def next_keepalive(current: float) -> float:
    """Doubling keepalive interval, capped, with ±10 % jitter."""
    nxt = min(max(current, KA_MIN / 2) * 2, KA_MAX)
    return nxt * (0.9 + 0.2 * random.random())


__all__ = [
    "SubStatus", "ack", "build_probe", "build_probe_reply", "is_probe", "is_uplink",
    "new_subscriber_id", "next_keepalive", "subscriber_id", "parse_sub_status", "parse_uplink", "sub_ok", "sub_params",
]
