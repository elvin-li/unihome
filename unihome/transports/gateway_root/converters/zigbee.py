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

Pass ``model=`` (the device's model, e.g. ``"lumi.sensor_switch.aq2"``) to use the XG3 device
catalog (:mod:`.catalog`): legacy resources then land on the synthetic lumi keys
(:func:`.catalog.lumi_key`) with their values decoded per converter (``BoolConv`` -> bool,
``BatVoltConv`` -> percent, ...), and button / cube / vibration resources become
:class:`Event` objects whose args carry ``{"action": "double", ...}``. MIoT events reported
inside ``mi_spec`` (``{"siid": 4, "eiid": 1, "arguments": [...]}``) are decoded with or without
a model; with one, the catalog's action name is added.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from typing import Any

from unihome.core.types import ActionCall, Event, PropKey, PropValue, TransportKind

from . import catalog as _catalog
from . import semantics as _sem

_LOG = logging.getLogger(__name__)

ResMap = Mapping[str, tuple[int, int]]  # res_name -> (siid, piid)


def decode_report(payload: bytes | str | dict, *, res_map: ResMap | None = None,
                  model: str | None = None) -> list[PropValue]:
    """Decode a ``zigbee/recv`` report into PropValues.

    Returns an empty list for non-report payloads or unmapped legacy resources. An explicit
    ``res_map`` wins over the catalog of ``model``.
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
        if not isinstance(item, dict) or "eiid" in item:
            continue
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
    elif model:
        prof = _catalog.profile(model)
        if prof is not None:
            out.extend(_lumi_props(did, prof, _lumi_items(data)))
    return out


def _lumi_items(data: dict) -> list[dict]:
    items: list[dict] = []
    for k in ("params", "results"):
        for item in data.get(k, []) or []:
            if isinstance(item, dict) and isinstance(item.get("res_name"), str) \
                    and not item.get("error_code"):
                items.append(item)
    return items


def _lumi_convs(prof: _catalog.Profile, res_name: str) -> list[_catalog.Conv]:
    return [c for c in prof.spec if _sem.effective_mi(c) == res_name]


def _lumi_props(did: str, prof: _catalog.Profile, items: list[dict]) -> list[PropValue]:
    out: list[PropValue] = []
    for item in items:
        res_name = item["res_name"]
        key = _catalog.lumi_key(res_name)
        if key is None:
            continue
        for conv in _lumi_convs(prof, res_name):
            if _sem.is_action(conv):
                continue
            attrs = _sem.decode(conv, item.get("value"))
            if conv.attr not in attrs:
                continue
            out.append(PropValue(key=PropKey(did=did, siid=key[0], piid=key[1]),
                                 value=attrs[conv.attr], source=TransportKind.GATEWAY_ROOT))
            break
        else:
            _LOG.debug("zigbee: no catalog converter for %r on %s", res_name, did)
    return out


def _lumi_events(did: str, prof: _catalog.Profile, items: list[dict]) -> list[Event]:
    out: list[Event] = []
    for item in items:
        res_name = item["res_name"]
        key = _catalog.lumi_key(res_name)
        if key is None:
            continue
        for conv in _lumi_convs(prof, res_name):
            if not _sem.is_action(conv):
                continue
            attrs = _sem.decode(conv, item.get("value"))
            action = attrs.pop("action", None)
            if action is None:
                continue
            attrs.pop(conv.attr, None)
            out.append(Event(did=did, siid=key[0], eiid=key[1],
                             args=[{"action": action, "value": item.get("value"), **attrs}],
                             source=TransportKind.GATEWAY_ROOT))
    return out


def _miot_action(prof: _catalog.Profile | None, siid: int, eiid: int) -> str | None:
    if prof is None:
        return None
    for conv in prof.by_mi(f"{siid}.e.{eiid}"):
        name = _sem.event_action(conv)
        if name is not None:
            return name
    return None


def decode_event(payload: bytes | str | dict, *, res_map: ResMap | None = None,
                 model: str | None = None) -> list[Event]:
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
    prof = _catalog.profile(model) if model else None
    for item in data.get("mi_spec", []) or []:
        if not isinstance(item, dict) or "eiid" not in item:
            continue
        try:
            siid, eiid = int(item["siid"]), int(item["eiid"])
        except (KeyError, TypeError, ValueError):
            continue
        if item.get("code", 0):
            continue
        args: list[dict[str, Any]] = [
            {"piid": a["piid"], "value": a.get("value")}
            for a in item.get("arguments", []) or [] if isinstance(a, dict) and "piid" in a
        ]
        action = _miot_action(prof, siid, eiid)
        if action is not None:
            args.append({"action": action})
        out.append(Event(did=did, siid=siid, eiid=eiid, args=args, source=TransportKind.GATEWAY_ROOT))
    if prof is not None and not res_map:
        out.extend(_lumi_events(did, prof, _lumi_items(data)))
    return out


def encode_set(did: str, values: Iterable[PropValue], *, model: str | None = None) -> bytes:
    """Build a ``zigbee/send`` write command for one or more properties.

    Synthetic lumi keys (see :func:`.catalog.lumi_key`) are written as ``res_name`` params,
    with the value encoded back through the model's catalog converter when ``model`` is known.
    """
    prof = _catalog.profile(model) if model else None
    mi_spec: list[dict[str, Any]] = []
    params: list[dict[str, Any]] = []
    for v in values:
        res_name = _catalog.lumi_res_name(v.key.siid, v.key.piid)
        if res_name is None:
            mi_spec.append({"siid": v.key.siid, "piid": v.key.piid, "value": v.value})
            continue
        value = v.value
        convs = _lumi_convs(prof, res_name) if prof is not None else []
        if convs:
            value = _sem.encode(convs[0], value)
        elif isinstance(value, bool):
            value = int(value)
        params.append({"res_name": res_name, "value": value})
    body: dict[str, Any] = {"cmd": "write", "did": did}
    if mi_spec or not params:
        body["mi_spec"] = mi_spec
    if params:
        body["params"] = params
    return _dump(body)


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
    mi_spec: list[dict[str, Any]] = []
    params: list[dict[str, Any]] = []
    for k in keys:
        res_name = _catalog.lumi_res_name(k.siid, k.piid)
        if res_name is None:
            mi_spec.append({"siid": k.siid, "piid": k.piid})
        else:
            params.append({"res_name": res_name})
    body: dict[str, Any] = {"cmd": "read", "did": did}
    if mi_spec or not params:
        body["mi_spec"] = mi_spec
    if params:
        body["params"] = params
    return _dump(body)


def res_map_for(model: str) -> dict[str, tuple[int, int]]:
    """``res_name -> synthetic (siid, piid)`` for every lumi resource of ``model``."""
    prof = _catalog.profile(model)
    out: dict[str, tuple[int, int]] = {}
    for conv in prof.spec if prof is not None else ():
        mi = _sem.effective_mi(conv)
        key = _catalog.lumi_key(mi) if isinstance(mi, str) else None
        if key is not None:
            out.setdefault(mi, key)
    return out


def entities_for(model: str) -> list:
    """HA entity descriptions (:class:`unihome.core.entities.EntityDesc`) for a catalog model;
    ``[]`` for unknown models."""
    prof = _catalog.profile(model)
    return _sem.build_entities(prof) if prof is not None else []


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
