"""Diagnostics download with secret redaction."""
from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from . import stack_adapter as sa
from .runtime import scrub

REDACTED = "**REDACTED**"
SECRET_KEYS = frozenset({
    "token", "password", "bindkey", "bindkeys", "beaconkey", "key", "secret",
    "access_token", "refresh_token", "service_token", "servicetoken", "ssecurity",
    "passtoken", "cookie", "cookies", "cert", "certificate", "client_cert", "private_key",
    "ca", "ca_pem", "cert_pem", "key_pem", "psk", "mac", "user_id", "userid", "session", "api",
    "stok", "serviceToken".lower(),
})


def redact(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: (REDACTED if str(k).lower() in SECRET_KEYS and v not in (None, "", {}, [])
                    else redact(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    if isinstance(obj, str):
        return scrub(obj)
    return obj


def _device_row(rt: Any, did: str) -> dict[str, Any]:
    info = rt.hub.device(did)
    row = {
        "did": did, "model": info.model, "name": info.name, "urn": info.urn,
        "protocol": info.protocol, "online": info.online, "parent_did": info.parent_did,
        "ip": info.ip, "mac": info.mac, "token": info.token, "extra": dict(info.extra or {}),
        "sources": sorted(sa.kind_str(s) for s in rt.hub.sources(did)),
        "has_spec": rt.hub.spec_for(did) is not None,
        "entities": rt.manager.by_device.get(did, 0),
    }
    return row


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: Any) -> dict[str, Any]:
    rt = getattr(entry, "runtime_data", None)
    out: dict[str, Any] = {
        "entry": {"data": dict(entry.data), "options": dict(entry.options)},
    }
    if rt is not None:
        out["status"] = rt.status()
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
            row = _device_row(rt, did)
            row["state"] = {f"{s}.{p}": v for (s, p), v in rt.hub.state(did).items()}
            return redact(row)
    return {}
