"""Diagnostics download (entry and device) with secret redaction and router per-path stats.

Redaction: every key in :data:`SECRET_KEYS`, and every key that looks secret
(:data:`_SECRET_RE`) whose value is text, becomes ``**REDACTED**``. MAC
addresses are dropped, IP addresses keep only their network part, and free text is scrubbed
for token-like strings. The result is meant to be pasted into a public issue.
"""
from __future__ import annotations

import ipaddress
import re
from typing import Any

from homeassistant.core import HomeAssistant

from . import stack_adapter as sa
from .redact import REDACTED, scrub

SECRET_KEYS = frozenset({
    "token", "password", "bindkey", "bindkeys", "ble_bindkeys", "beaconkey", "key", "secret",
    "access_token", "refresh_token", "service_token", "servicetoken", "ssecurity",
    "passtoken", "cookie", "cookies", "cert", "certificate", "client_cert", "private_key",
    "ca", "ca_pem", "cert_pem", "key_pem", "psk", "mac", "user_id", "userid", "session", "api",
    "stok", "oauth", "oauth_state",
})
_SECRET_RE = re.compile(
    r"(?i)(token|secret|passw|bindkey|beaconkey|cookie|ssecurity|_pem$|private|(?:^|_)certs?\b)"
)
_IP_KEYS = frozenset({"ip", "host", "localip", "local_ip"})
_IP_LIST_KEYS = frozenset({"hosts", "ips"})
_MAC_RE = re.compile(r"\b[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}\b")


def _mask_ip(v: str) -> str:
    try:
        ip = ipaddress.ip_address(v)
    except ValueError:
        return v
    if ip.version == 4:
        return ".".join(str(ip).split(".")[:3] + ["x"])
    return str(ipaddress.ip_network(f"{ip}/64", strict=False).network_address) + "x"


def _has_nonempty(v: Any) -> bool:
    if v in (None, "", {}, [], ()):
        return False
    if isinstance(v, dict):
        return any(_has_nonempty(x) for x in v.values())
    if isinstance(v, (list, tuple)):
        return any(_has_nonempty(x) for x in v)
    return True


def _secret_key(k: str, v: Any) -> bool:
    if v in (None, "", {}, [], ()):
        return False
    lk = k.lower()
    if lk in SECRET_KEYS:
        return True
    # Redact secret-named text/bytes and non-empty collections (e.g. passwords/tokens dicts),
    # while keeping numeric/bool counters and flags (e.g. with_token: 3, central_cert: True).
    if isinstance(v, (str, bytes)):
        return bool(_SECRET_RE.search(lk))
    if isinstance(v, (dict, list, tuple)):
        return bool(_SECRET_RE.search(lk)) and _has_nonempty(v)
    return False


def _mask_dict_key(k: Any) -> Any:
    if not isinstance(k, str):
        return k
    if "." in k or ":" in k:
        masked = _mask_ip(k)
        if masked != k:
            return masked
    return _MAC_RE.sub(REDACTED, k)


def redact(obj: Any) -> Any:
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            ks = str(k)
            out_k = _mask_dict_key(k)
            if _secret_key(ks, v):
                out[out_k] = REDACTED
            elif ks.lower() in _IP_KEYS and isinstance(v, str):
                out[out_k] = _mask_ip(v)
            elif ks.lower() in _IP_LIST_KEYS and isinstance(v, (list, tuple)):
                out[out_k] = [_mask_ip(x) if isinstance(x, str) else redact(x) for x in v]
            else:
                out[out_k] = redact(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    if isinstance(obj, str):
        return _MAC_RE.sub(REDACTED, scrub(obj))
    return obj


def _customizes(spec: Any, model: str) -> dict[str, Any] | None:
    if spec is None or not model:
        return None
    try:
        from unihome.core.customizes import Report, build_entities_for_model

        rep = Report(model=model)
        build_entities_for_model(spec, model, report=rep)
        return {"matched": rep.matched, "forced": rep.forced, "excluded": rep.excluded,
                "unmatched": rep.unmatched, "notes": rep.notes[:20]}
    except Exception as e:
        return {"error": type(e).__name__}


def _device_row(rt: Any, did: str, *, detail: bool = False) -> dict[str, Any]:
    info = rt.hub.device(did)
    row: dict[str, Any] = {
        "did": did, "model": info.model, "name": info.name, "urn": info.urn,
        "protocol": info.protocol, "online": info.online, "parent_did": info.parent_did,
        "ip": info.ip, "mac": info.mac, "token": info.token, "extra": dict(info.extra or {}),
        "sources": sorted(sa.kind_str(s) for s in rt.hub.sources(did)),
        "has_spec": rt.hub.spec_for(did) is not None,
        # Reason a device's MIoT spec failed to resolve (for model-support diagnostics).
        "spec_error": (getattr(rt.hub, "spec_errors", None) or {}).get(did),
        "entities": rt.manager.by_device.get(did, 0),
        "route": rt.route(did),
        "path_metrics": rt.path_metrics(did),
    }
    if detail:
        # "key" is a secret name for redact(); entity keys are not secrets
        row["entity_list"] = [{("entity_key" if k == "key" else k): v for k, v in e.items()}
                              for e in rt.manager.entity_rows(did)]
        row["customizes"] = _customizes(rt.hub.spec_for(did), info.model)
    return row


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: Any) -> dict[str, Any]:
    rt = getattr(entry, "runtime_data", None)
    out: dict[str, Any] = {
        "entry": {"data": dict(entry.data), "options": dict(entry.options)},
    }
    if rt is not None:
        out["status"] = rt.status()
        out["paths"] = rt.transport_rows()
        snap = getattr(rt.stack, "snapshot", None)
        if callable(snap):
            try:
                out["stack"] = snap()
            except Exception as e:
                out["stack"] = {"error": type(e).__name__}
        out["devices"] = [_device_row(rt, d) for d in rt.hub.devices]
        out["recent_logs"] = list(rt.logs.records)[-50:]
    return redact(out)


async def async_get_device_diagnostics(hass: HomeAssistant, entry: Any, device: Any) -> dict[str, Any]:
    rt = getattr(entry, "runtime_data", None)
    if rt is None:
        return {}
    from .const import DOMAIN

    for dom, did in getattr(device, "identifiers", set()):
        if dom == DOMAIN and rt.hub.device(did) is not None:
            row = _device_row(rt, did, detail=True)
            row["state"] = {f"{s}.{p}": v for (s, p), v in rt.hub.state(did).items()}
            return redact(row)
    return {}
