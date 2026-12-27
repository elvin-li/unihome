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

import logging
import math
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Any

from unihome.core.native import get_native_core
from unihome.core.types import ActionCall, Event, PropKey, PropValue, TransportKind

from unihome.net.jsonwire import dumps_bytes, loads_object
from unihome.transports._common import coerce_int

from . import catalog as _catalog
from . import semantics as _sem

_NATIVE_PARSE_REPORT = getattr(get_native_core(), "parse_zigbee_report_py", None)

_LOG = logging.getLogger(__name__)

ResMap = Mapping[str, tuple[int, int]]  # res_name -> (siid, piid)


def _decode_single_report(did: str, data: dict, *, res_map: ResMap | None = None,
                          model: str | None = None) -> list[PropValue]:
    out: list[PropValue] = []
    for item in _dicts(data, "mi_spec"):
        if "eiid" in item:
            continue
        siid = coerce_int(item.get("siid"))
        piid = coerce_int(item.get("piid"))
        raw_code = item.get("code", 0)
        code = 0 if raw_code is None else coerce_int(raw_code)
        if siid is None or piid is None or code is None:
            continue
        key = PropKey(did=did, siid=siid, piid=piid)
        val = item.get("value")
        if isinstance(val, str):
            val = val.rstrip("\x00\x08")
        out.append(PropValue(key=key, value=val, code=code,
                             source=TransportKind.GATEWAY_ROOT))

    if res_map:
        for k in ("params", "res_list"):
            for item in _dicts(data, k):
                res_name = item.get("res_name")
                mapped = res_map.get(res_name) if isinstance(res_name, str) else None
                if mapped is None:
                    _LOG.debug("zigbee: unmapped res_name %r on %s", res_name, did)
                    continue
                siid, piid = mapped
                val = item.get("value")
                if isinstance(val, str):
                    val = val.rstrip("\x00\x08")
                out.append(
                    PropValue(key=PropKey(did=did, siid=siid, piid=piid),
                              value=val, source=TransportKind.GATEWAY_ROOT)
                )
    elif model:
        prof = _catalog.profile(model)
        if prof is not None:
            out.extend(_lumi_props(did, prof, _lumi_items(data)))
    return out


def decode_parsed_device_props(
    did: str,
    dev_entry: Mapping[str, Any],
    *,
    res_map: ResMap | None = None,
    model: str | None = None,
) -> list[PropValue]:
    """Decode a pre-parsed Rust ``parse_zigbee_report_py`` device entry into PropValues."""
    out: list[PropValue] = []
    for siid, piid, val, code in dev_entry.get("mi_spec_props") or ():
        siid_i = coerce_int(siid)
        piid_i = coerce_int(piid)
        code_i = 0 if code is None else coerce_int(code)
        if siid_i is None or piid_i is None or code_i is None:
            continue
        out.append(
            PropValue(
                key=PropKey(did=did, siid=siid_i, piid=piid_i),
                value=val,
                code=code_i,
                source=TransportKind.GATEWAY_ROOT,
            )
        )
    lumi_items = dev_entry.get("lumi_items") or ()
    if not lumi_items:
        return out
    if res_map:
        for res_name, _lk, val in lumi_items:
            mapped = res_map.get(res_name)
            if mapped is None:
                continue
            out.append(
                PropValue(
                    key=PropKey(did=did, siid=mapped[0], piid=mapped[1]),
                    value=val,
                    source=TransportKind.GATEWAY_ROOT,
                )
            )
    elif model:
        prof = _catalog.profile(model)
        if prof is not None:
            for res_name, lk, raw_val in lumi_items:
                key = lk if lk is not None else _catalog.lumi_key(res_name)
                if key is None:
                    continue
                for conv in prof.by_mi(res_name):
                    if _sem.is_action(conv):
                        continue
                    attrs = _sem.decode(conv, raw_val)
                    if conv.attr not in attrs:
                        continue
                    cval = attrs[conv.attr]
                    if isinstance(cval, str):
                        cval = cval.rstrip("\x00\x08")
                    out.append(
                        PropValue(
                            key=PropKey(did=did, siid=int(key[0]), piid=int(key[1])),
                            value=cval,
                            source=TransportKind.GATEWAY_ROOT,
                        )
                    )
    return out


def decode_parsed_device_events(
    did: str,
    dev_entry: Mapping[str, Any],
    *,
    res_map: ResMap | None = None,
    model: str | None = None,
) -> list[Event]:
    """Decode a pre-parsed Rust ``parse_zigbee_report_py`` device entry into Events."""
    out: list[Event] = []
    prof = _catalog.profile(model) if model else None
    for siid, eiid, raw_args in dev_entry.get("mi_spec_events") or ():
        siid_i = coerce_int(siid)
        eiid_i = coerce_int(eiid)
        if siid_i is None or eiid_i is None:
            continue
        args: list[dict[str, Any]] = [
            {"piid": a["piid"], "value": a.get("value")}
            for a in (raw_args or ())
            if isinstance(a, dict) and "piid" in a
        ]
        action = _miot_action(prof, siid_i, eiid_i)
        if action is not None:
            args.append({"action": action})
        out.append(Event(did=did, siid=siid_i, eiid=eiid_i, args=args, source=TransportKind.GATEWAY_ROOT))
    lumi_items = dev_entry.get("lumi_items") or ()
    if prof is not None and not res_map and lumi_items:
        for res_name, lk, raw_val in lumi_items:
            key = lk if lk is not None else _catalog.lumi_key(res_name)
            if key is None:
                continue
            for conv in prof.by_mi(res_name):
                if not _sem.is_action(conv):
                    continue
                attrs = _sem.decode(conv, raw_val)
                act_name = attrs.pop("action", None)
                if act_name is None:
                    continue
                attrs.pop(conv.attr, None)
                out.append(
                    Event(
                        did=did,
                        siid=int(key[0]),
                        eiid=int(key[1]),
                        args=[{"action": act_name, "value": raw_val, **attrs}],
                        source=TransportKind.GATEWAY_ROOT,
                    )
                )
    return out


def decode_report(payload: bytes | str | dict, *, res_map: ResMap | None = None,
                  model: str | None = None) -> list[PropValue]:
    """Decode a ``zigbee/send`` report into PropValues.

    Returns an empty list for non-report payloads or unmapped legacy resources. An explicit
    ``res_map`` wins over the catalog of ``model``.
    """
    if _NATIVE_PARSE_REPORT is not None and isinstance(payload, (bytes, bytearray, str)):
        raw_b = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
        try:
            env = _NATIVE_PARSE_REPORT(raw_b)
        except ValueError:
            env = _BAD_INT  # sentinel: fall through to Python json.loads for Infinity/NaN
        if env is not _BAD_INT:
            if env is None or env.get("cmd") not in ("report", "heartbeat", "read_rsp", "write_rsp"):
                return []
            out_fast: list[PropValue] = []
            for dev_entry in env.get("devices") or ():
                sub_did = dev_entry.get("did")
                if isinstance(sub_did, str) and sub_did:
                    out_fast.extend(
                        decode_parsed_device_props(sub_did, dev_entry, res_map=res_map, model=model)
                    )
            return out_fast
    data = _as_dict(payload)
    if not data:
        return []
    cmd = data.get("cmd")
    if cmd not in ("report", "heartbeat", "read_rsp", "write_rsp"):
        return []
    did = data.get("did")
    if isinstance(did, str) and did:
        return _decode_single_report(did, data, res_map=res_map, model=model)
    if cmd == "heartbeat":
        out: list[PropValue] = []
        for entry in _dicts(data, "params"):
            sub_did = entry.get("did")
            if isinstance(sub_did, str) and sub_did:
                out.extend(_decode_single_report(sub_did, entry, res_map=res_map, model=model))
        return out
    return []


def _lumi_items(data: dict) -> list[dict]:
    items: list[dict] = []
    for k in ("params", "results", "res_list"):
        items.extend(
            item for item in _dicts(data, k)
            if isinstance(item.get("res_name"), str) and not item.get("error_code")
        )
    return items


def _lumi_props(did: str, prof: _catalog.Profile, items: list[dict]) -> list[PropValue]:
    out: list[PropValue] = []
    for item in items:
        res_name = item["res_name"]
        key = _catalog.lumi_key(res_name)
        if key is None:
            continue
        matched = False
        for conv in prof.by_mi(res_name):
            if _sem.is_action(conv):
                continue
            raw_val = item.get("value")
            if isinstance(raw_val, str):
                raw_val = raw_val.rstrip("\x00\x08")
            attrs = _sem.decode(conv, raw_val)
            if conv.attr not in attrs:
                continue
            val = attrs[conv.attr]
            if isinstance(val, str):
                val = val.rstrip("\x00\x08")
            out.append(PropValue(key=PropKey(did=did, siid=key[0], piid=key[1]),
                                 value=val, source=TransportKind.GATEWAY_ROOT))
            matched = True
        if not matched:
            _LOG.debug("zigbee: no catalog converter for %r on %s", res_name, did)
    return out


def _lumi_events(did: str, prof: _catalog.Profile, items: list[dict]) -> list[Event]:
    out: list[Event] = []
    for item in items:
        res_name = item["res_name"]
        key = _catalog.lumi_key(res_name)
        if key is None:
            continue
        for conv in prof.by_mi(res_name):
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
    for item in _dicts(data, "mi_spec_event"):
        siid = coerce_int(item.get("siid"))
        eiid = coerce_int(item.get("eiid"))
        if siid is None or eiid is None:
            continue
        raw_args = item.get("args")
        out.append(
            Event(did=did, siid=siid, eiid=eiid,
                  args=list(raw_args) if isinstance(raw_args, list) else [],
                  source=TransportKind.GATEWAY_ROOT)
        )
    prof = _catalog.profile(model) if model else None
    for item in _dicts(data, "mi_spec"):
        if "eiid" not in item:
            continue
        siid = coerce_int(item.get("siid"))
        eiid = coerce_int(item.get("eiid"))
        if siid is None or eiid is None:
            continue
        if item.get("code", 0):
            continue
        args: list[dict[str, Any]] = [
            {"piid": a["piid"], "value": a.get("value")}
            for a in _dicts(item, "arguments") if "piid" in a
        ]
        action = _miot_action(prof, siid, eiid)
        if action is not None:
            args.append({"action": action})
        out.append(Event(did=did, siid=siid, eiid=eiid, args=args, source=TransportKind.GATEWAY_ROOT))
    if prof is not None and not res_map:
        out.extend(_lumi_events(did, prof, _lumi_items(data)))
    return out


_READ_ONLY_MIOT_MODES = frozenset({
    "float",
    "hpa_to_pa",
    "curtain_status",
    "smoke_status",
    "bool_ro",
    "u8_0_100_ro",
})


@lru_cache(maxsize=256)
def lumi_miot_prop_map(model: str | None) -> dict[tuple[int, int], tuple[str, str]]:
    """Map MIoT-Spec-V2 ``(siid, piid)`` -> ``(lumi_res_name, codec_mode)`` for ``zigbee_lumi`` devices."""
    prof = _catalog.profile(model) if model else None
    if prof is None or prof.section != "zigbee_lumi":
        return {}
    res_set = {mi for c in prof.spec if isinstance((mi := _sem.effective_mi(c)), str)}
    m = (model or "").strip().lower()
    out: dict[tuple[int, int], tuple[str, str]] = {}
    if "4.1.85" in res_set:
        out[(2, 1)] = ("4.1.85", "bool")
    if "4.2.85" in res_set:
        out[(3, 1)] = ("4.2.85", "bool")
    if "4.3.85" in res_set:
        out[(4, 1)] = ("4.3.85", "bool")
    if "8.0.2030" in res_set and not m.startswith("lumi.plug.mmeu01"):
        out[(2, 4 if m.startswith("lumi.ctrl_ln2") else 3)] = ("8.0.2030", "u8_power_on")
    if "8.0.2032" in res_set and m.startswith("lumi.ctrl_86plug"):
        out[(3, 1)] = ("8.0.2032", "bool")
    mode_piid = 3 if m.startswith(("lumi.ctrl_neutral2", "lumi.ctrl_ln2")) else 2
    if "4.10.85" in res_set:
        out[(2, mode_piid)] = ("4.10.85", "u8_bool")
    if "4.11.85" in res_set:
        out[(3, mode_piid)] = ("4.11.85", "u8_bool")
    if "4.12.85" in res_set:
        out[(4, mode_piid)] = ("4.12.85", "u8_bool")
    if "0.12.85" in res_set and not m.startswith("lumi.relay.c2acn01"):
        pwr_siid = 5 if "4.3.85" in res_set else (4 if "4.2.85" in res_set else 3)
        out[(pwr_siid, 2)] = ("0.12.85", "float")
    if "0.13.85" in res_set and m.startswith("lumi.relay.c2acn01"):
        out[(4, 1)] = ("0.13.85", "float")
    if "14.1.85" in res_set and m.startswith(("lumi.light.", "ikea.light.")):
        out[(2, 2)] = ("14.1.85", "u8_1_100")
    if m == "lumi.sensor_ht" or m.startswith(("lumi.sensor_ht.", "lumi.weather.")) or m == "lumi.weather":
        if "0.1.85" in res_set:
            out[(2, 1)] = ("0.1.85", "float")
        if "0.2.85" in res_set:
            out[(2, 2)] = ("0.2.85", "float")
        if "0.3.85" in res_set:
            out[(2, 3)] = ("0.3.85", "hpa_to_pa")
        if "8.0.2008" in res_set:
            out[(3, 1)] = ("8.0.2008", "u8_0_100_ro")
    if m.startswith("lumi.sensor_wleak"):
        if "3.1.85" in res_set:
            out[(2, 1)] = ("3.1.85", "bool_ro")
        if "8.0.2008" in res_set:
            out[(3, 1)] = ("8.0.2008", "u8_0_100_ro")
    if m.startswith(("lumi.sensor_smoke", "lumi.sensor_natgas")):
        if "0.1.85" in res_set:
            out[(2, 1)] = ("0.1.85", "float")
        if "13.1.85" in res_set:
            out[(2, 2)] = ("13.1.85", "smoke_status")
        if "8.0.2008" in res_set:
            out[(3, 1)] = ("8.0.2008", "u8_0_100_ro")
    if m == "lumi.curtain" or m.startswith("lumi.curtain."):
        motor_piid, status_piid = (1, 2) if m in ("lumi.curtain", "lumi.curtain.v1") else (2, 1)
        if "14.2.85" in res_set:
            out[(2, motor_piid)] = ("14.2.85", "curtain_motor")
        if "14.4.85" in res_set:
            out[(2, status_piid)] = ("14.4.85", "curtain_status")
        if "1.1.85" in res_set:
            out[(2, 3)] = ("1.1.85", "u8_0_100_ro")
            out[(2, 4)] = ("1.1.85", "u8_0_100")
        if "8.0.2001" in res_set:
            out[(3, 1)] = ("8.0.2001", "u8_0_100_ro")
    return out


@lru_cache(maxsize=256)
def lumi_miot_reverse_map(model: str | None) -> dict[tuple[int, int], tuple[tuple[int, int, str], ...]]:
    """Map synthetic lumi ``(siid, piid)`` -> tuple of ``(miot_siid, miot_piid, codec_mode)``."""
    raw = lumi_miot_prop_map(model)
    if not raw:
        return {}
    out: dict[tuple[int, int], list[tuple[int, int, str]]] = {}
    for (m_siid, m_piid), (res_name, mode) in raw.items():
        lk = _catalog.lumi_key(res_name)
        if lk is not None:
            out.setdefault(lk, []).append((m_siid, m_piid, mode))
    return {k: tuple(v) for k, v in out.items()}


def _finite_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        try:
            f = float(val)
        except OverflowError:
            return None
        return f if math.isfinite(f) else None
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            return None
        return f if math.isfinite(f) else None
    return None


def _encode_u8_power_on(val: Any) -> int:
    if isinstance(val, str):
        return 1 if val.strip().lower() in ("1", "previous", "default", "on") else 0
    if isinstance(val, bool):
        return int(val)
    fv = _finite_float(val)
    return 1 if fv is not None and fv != 0 else 0


def _encode_miot_lumi_val(mode: str, val: Any) -> Any:
    if mode in ("bool", "u8_bool"):
        return int(bool(val))
    if mode == "u8_power_on":
        return _encode_u8_power_on(val)
    if mode == "u8_1_100":
        fv = _finite_float(val)
        return max(1, min(100, round(fv))) if fv is not None else val
    if mode == "u8_0_100":
        fv = _finite_float(val)
        return max(0, min(100, round(fv))) if fv is not None else val
    if mode == "curtain_motor":
        if isinstance(val, str):
            return {"close": 0, "open": 1, "pause": 2, "stop": 2}.get(val.strip().lower(), 2)
        iv = coerce_int(val)
        if iv is None:
            return val
        return {0: 2, 1: 1, 2: 0}.get(iv, iv)
    return val


def decode_miot_lumi_val(mode: str, val: Any) -> Any:
    """Decode a catalog-converted ``zigbee_lumi`` value into its MIoT-Spec-V2 equivalent."""
    if mode in ("bool", "bool_ro"):
        return bool(val)
    if mode == "u8_bool":
        return int(bool(val))
    if mode == "u8_power_on":
        return _encode_u8_power_on(val)
    if mode == "u8_1_100":
        fv = _finite_float(val)
        return max(1, min(100, round(fv * 100.0 / 255.0))) if fv is not None else None
    if mode in ("u8_0_100", "u8_0_100_ro"):
        fv = _finite_float(val)
        return max(0, min(100, round(fv))) if fv is not None else None
    if mode == "hpa_to_pa":
        fv = _finite_float(val)
        return round(fv * 100.0, 2) if fv is not None else None
    if mode == "smoke_status":
        return 2 if bool(val) else 1
    if mode == "curtain_motor":
        if isinstance(val, str):
            return {"pause": 0, "stop": 0, "open": 1, "close": 2}.get(val.strip().lower(), val)
        iv = coerce_int(val)
        if iv is None:
            return None
        return {0: 2, 1: 1, 2: 0}.get(iv, iv)
    if mode == "curtain_status":
        if isinstance(val, str):
            return {"opening": 1, "closing": 2, "stop": 4}.get(val.strip().lower(), 4)
        iv = coerce_int(val)
        if iv is None:
            return 4
        return {1: 1, 0: 2, 2: 4}.get(iv, 4)
    return val


def encode_set(did: str, values: Iterable[PropValue], *, model: str | None = None) -> bytes:
    """Build a ``zigbee/send`` write command for one or more properties.

    Synthetic lumi keys (see :func:`.catalog.lumi_key`) are written as ``res_name`` params,
    with the value encoded back through the model's catalog converter when ``model`` is known.
    For legacy ``zigbee_lumi`` devices using cloud MIoT-Spec-V2 keys, write properties are
    translated to their native ``res_name`` params automatically.
    """
    prof = _catalog.profile(model) if model else None
    miot_map = lumi_miot_prop_map(model) if model else {}
    mi_spec: list[dict[str, Any]] = []
    params: list[dict[str, Any]] = []
    for v in values:
        res_name = _catalog.lumi_res_name(v.key.siid, v.key.piid)
        if res_name is None:
            mapped = miot_map.get((v.key.siid, v.key.piid))
            if mapped is not None and mapped[1] not in _READ_ONLY_MIOT_MODES:
                params.append({"res_name": mapped[0], "value": _encode_miot_lumi_val(mapped[1], v.value)})
                continue
            val_out = v.value
            if (
                prof is not None
                and isinstance(val_out, bool)
                and any(c.conv == "BoolConv" for c in prof.by_mi(f"{v.key.siid}.p.{v.key.piid}"))
            ):
                val_out = int(val_out)
            mi_spec.append({"siid": v.key.siid, "piid": v.key.piid, "value": val_out})
            continue
        value = v.value
        convs = prof.by_mi(res_name) if prof is not None else ()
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


def encode_get(did: str, keys: Iterable[PropKey], *, model: str | None = None) -> bytes:
    """Build a ``zigbee/send`` read command."""
    miot_map = lumi_miot_prop_map(model) if model else {}
    mi_spec: list[dict[str, Any]] = []
    params: list[dict[str, Any]] = []
    seen_res: set[str] = set()
    for k in keys:
        res_name = _catalog.lumi_res_name(k.siid, k.piid)
        if res_name is None:
            mapped = miot_map.get((k.siid, k.piid))
            if mapped is None:
                mi_spec.append({"siid": k.siid, "piid": k.piid})
                continue
            res_name = mapped[0]
        if res_name not in seen_res:
            seen_res.add(res_name)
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
# what int() raises on a JSON value: missing key, null/list/dict, "abc"/NaN, +-Infinity
_BAD_INT = (KeyError, TypeError, ValueError, OverflowError)


def _as_dict(payload: bytes | str | dict) -> dict:
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.rstrip(b"\x00\x08")
    elif isinstance(payload, str):
        payload = payload.rstrip("\x00\x08")
    return loads_object(payload, {})


def _dicts(data: dict, key: str) -> list[dict]:
    """The dict entries of ``data[key]`` when it is a list; anything else gives ``[]``."""
    items = data.get(key)
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


_dump = dumps_bytes
