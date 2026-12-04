"""Home Assistant integration and device diagnostics with secret redaction.

Uses :func:`homeassistant.components.diagnostics.async_redact_data` for key-based
redaction (with an offline fallback for stubbed test environments), masks IPv4/IPv6
addresses to their network prefix, strips MAC addresses, and scrubs inline tokens
from free text and recent log lines.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant

from . import stack_adapter as sa
from .redact import REDACTED, scrub

if TYPE_CHECKING:  # pragma: no cover - typing only
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.helpers.device_registry import DeviceEntry

try:  # pragma: no cover - real HA
    from homeassistant.components.diagnostics import (
        async_redact_data as _ha_async_redact_data,
    )
except ImportError:  # offline stubs
    _ha_async_redact_data = None

SECRET_KEYS = frozenset({
    "token", "password", "bindkey", "bindkeys", "ble_bindkeys", "beaconkey", "key", "secret",
    "access_token", "refresh_token", "service_token", "servicetoken", "ssecurity",
    "passtoken", "pass_token", "cookie", "cookies", "cert", "certificate", "client_cert", "private_key",
    "ca", "ca_pem", "cert_pem", "key_pem", "psk", "mac", "user_id", "userid", "session", "api",
    "stok", "oauth", "oauth_state", "key_path", "ssh_key", "passphrase", "client_secret",
    "authorization", "lan_password", "pincode", "passcode", "api_key", "apikey", "ai_api_key",
    "noise_psk", "encryption_key",
})
TO_REDACT: frozenset[str] = SECRET_KEYS

_SECRET_RE = re.compile(
    r"(?i)(token|secret|passw|passphrase|bindkey|beaconkey|cookie|ssecurity|_pem$|private|(?:^|_)certs?\b"
    r"|psk|encryption[_-]?key|api[_-]?key)"
)
_IP_KEYS = frozenset({"ip", "host", "localip", "local_ip", "mqtt_host"})
_IP_LIST_KEYS = frozenset({"hosts", "ips"})
_ENDPOINT_KEYS = frozenset({
    "instance_id", "broker", "endpoint", "base_url", "hub_http", "otbr_url", "z2m_url", "server_url",
})
_IPV4_INLINE_RE = re.compile(r"(?<![0-9.])(?:\d{1,3}\.){3}\d{1,3}(?![0-9.])")
_IPV6_BRACKET_RE = re.compile(r"\[([0-9A-Fa-f:]+)\]")
_MAC_RE = re.compile(r"\b[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}\b")


def async_redact_data(
    data: Mapping[Any, Any],
    to_redact: Iterable[Any] = TO_REDACT,
) -> dict[Any, Any]:
    """Redact ``to_redact`` keys via HA's diagnostics helper (or offline fallback)."""
    if _ha_async_redact_data is not None:
        return dict(_ha_async_redact_data(data, to_redact))
    redact_set = {str(k).lower() for k in to_redact}
    return {
        k: (REDACTED if str(k).lower() in redact_set else v)
        for k, v in data.items()
    }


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
    if not _has_nonempty(v):
        return False
    lk = k.lower()
    if lk in SECRET_KEYS:
        return True
    # Protect string account identifiers (e.g. sgcc.account) while keeping status["account"] summary dicts.
    if lk == "account" and isinstance(v, str):
        return True
    # Redact secret-named text/bytes and non-empty collections (e.g. passwords/tokens dicts),
    # while keeping numeric/bool counters and flags (e.g. with_token: 3, central_cert: True).
    if isinstance(v, (str, bytes)):
        return bool(_SECRET_RE.search(lk))
    if isinstance(v, (dict, list, tuple)):
        return bool(_SECRET_RE.search(lk))
    return False


def _mask_endpoint(v: str) -> str:
    masked = _IPV4_INLINE_RE.sub(lambda m: _mask_ip(m.group(0)), v)
    return _IPV6_BRACKET_RE.sub(
        lambda m: f"[{_mask_ip(m.group(1))}]" if _mask_ip(m.group(1)) != m.group(1) else m.group(0),
        masked,
    )


def _mask_dict_key(k: Any) -> Any:
    if not isinstance(k, str):
        return k
    if "." in k or ":" in k:
        masked = _mask_ip(k)
        if masked != k:
            return masked
        if k.startswith("[") and "]:" in k:
            inner, _, port = k[1:].partition("]:")
            if port.isdigit():
                m_inner = _mask_ip(inner)
                if m_inner != inner:
                    return f"[{m_inner}]:{port}"
        else:
            host_part, sep, port_part = k.rpartition(":")
            if sep and port_part.isdigit():
                m_host = _mask_ip(host_part)
                if m_host != host_part:
                    return f"{m_host}:{port_part}"
    return _MAC_RE.sub(REDACTED, k)


def redact(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        out: dict[Any, Any] = {}
        to_redact_bucket: dict[Any, Any] = {}
        to_redact_keys: set[Any] = set()
        for k, v in obj.items():
            ks = str(k)
            out_k = _mask_dict_key(k)
            if _secret_key(ks, v):
                if ks.lower() in TO_REDACT:
                    to_redact_bucket[out_k] = v
                    to_redact_keys.add(out_k)
                else:
                    out[out_k] = REDACTED
            elif ks.lower() in _IP_KEYS and isinstance(v, str):
                out[out_k] = _mask_ip(v)
            elif ks.lower() in _ENDPOINT_KEYS and isinstance(v, str):
                out[out_k] = _MAC_RE.sub(REDACTED, _mask_endpoint(scrub(v)))
            elif ks.lower() in _IP_LIST_KEYS and isinstance(v, (list, tuple)):
                out[out_k] = [_mask_ip(x) if isinstance(x, str) else redact(x) for x in v]
            else:
                out[out_k] = redact(v)
        if to_redact_bucket:
            out.update(async_redact_data(to_redact_bucket, to_redact_keys))
        return out
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    if isinstance(obj, str):
        return _MAC_RE.sub(REDACTED, scrub(obj))
    return obj


_UNSET = object()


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


async def _async_customizes(hass: Any, spec: Any, model: str) -> dict[str, Any] | None:
    if spec is None or not model:
        return None
    from unihome.core.customizes.store import _shipped

    if _shipped.cache_info().currsize == 0:
        exec_job = getattr(hass, "async_add_executor_job", None)
        if callable(exec_job):
            return await exec_job(_customizes, spec, model)
        return await asyncio.to_thread(_customizes, spec, model)
    return _customizes(spec, model)


def _spec_patch_summary(rt: Any) -> dict[str, Any] | None:
    hub = getattr(rt, "hub", None)
    loader = getattr(hub, "specs", None) or getattr(hub, "spec_loader", None)
    patches = getattr(loader, "patches", None)
    if patches is None:
        return None
    fn = getattr(patches, "summary", None)
    if callable(fn):
        return dict(fn())
    entries = getattr(patches, "patches", {}) or {}
    return {
        "entries": len(entries),
        "aliases": sum(1 for v in entries.values() if isinstance(v, str)),
        "errors": list(getattr(patches, "errors", ()) or ())[:20],
    }


def _device_row(
    rt: Any,
    did: str,
    *,
    detail: bool = False,
    _route: Mapping[str, Any] | None = None,
    _customizes_data: Any = _UNSET,
) -> dict[str, Any]:
    from .runtime import sw_version

    info = rt.hub.device(did)
    if info is None:
        return {"did": did, "missing": True}
    last_seen_map = getattr(rt, "last_seen", None) or {}
    pins_map = getattr(rt, "pins", None) or {}
    excluded_set = getattr(rt, "excluded", None) or ()
    row: dict[str, Any] = {
        "did": did,
        "model": info.model,
        "name": info.name,
        "urn": info.urn,
        "protocol": info.protocol,
        "online": info.online,
        "parent_did": info.parent_did,
        "ip": info.ip,
        "mac": info.mac,
        "token": info.token,
        "sw_version": sw_version(info),
        "extra": dict(info.extra or {}),
        "sources": sorted(sa.kind_str(s) for s in rt.hub.sources(did)),
        "has_spec": rt.hub.spec_for(did) is not None,
        # Reason a device's MIoT spec failed to resolve (for model-support diagnostics).
        "spec_error": (getattr(rt.hub, "spec_errors", None) or {}).get(did),
        "entities": rt.manager.by_device.get(did, 0),
        "excluded": did in excluded_set,
        "pinned": pins_map.get(did),
        "last_seen": last_seen_map.get(did),
        "route": dict(_route) if _route is not None else rt.route(did),
        "path_metrics": rt.path_metrics(did),
    }
    if detail:
        # "key" is a secret name for redact(); entity keys are not secrets
        row["entity_list"] = [{("entity_key" if k == "key" else k): v for k, v in e.items()}
                              for e in rt.manager.entity_rows(did)]
        row["customizes"] = (
            _customizes(rt.hub.spec_for(did), info.model)
            if _customizes_data is _UNSET
            else _customizes_data
        )
        explain_fn = getattr(rt, "explain", None)
        if callable(explain_fn):
            row["explain"] = explain_fn(did)
    return row


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
) -> dict[str, Any]:
    """Return redacted diagnostics for a UniHome config entry."""
    from .const import DOMAIN
    from .runtime import integration_version

    rt = getattr(entry, "runtime_data", None)
    out: dict[str, Any] = {
        "integration": {"domain": DOMAIN, "version": integration_version()},
        "entry": {
            "entry_id": getattr(entry, "entry_id", None),
            "title": getattr(entry, "title", None),
            "data": dict(entry.data),
            "options": dict(entry.options),
        },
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
        out["routing"] = {
            "pins": dict(getattr(rt, "pins", {}) or {}),
            "pending_pins": dict(getattr(rt, "pending_pins", {}) or {}),
            "excluded_count": len(getattr(rt, "excluded", ()) or ()),
            "filters": dict(getattr(rt, "filters", {}) or {}),
        }
        patch_summary = _spec_patch_summary(rt)
        if patch_summary is not None:
            out["spec_patches"] = patch_summary
        sgcc = getattr(rt, "sgcc", None)
        if sgcc is not None:
            out["sgcc"] = {
                "last_sync_at": getattr(sgcc, "last_sync_at", 0.0),
                "last_error": getattr(sgcc, "last_error", ""),
                "cooldown_until": getattr(sgcc, "cooldown_until", 0.0),
            }
        ai = getattr(rt, "ai", None)
        if ai is not None:
            # status and audit only: prompts and replies are never kept, the key never shown
            try:
                st = ai.status()
                raw_steward = st.get("steward")
                if isinstance(raw_steward, Mapping):
                    last = raw_steward.get("last")
                    steward_diag: Any = {
                        **raw_steward,
                        "last": ({k: v for k, v in last.items() if k != "answer"}
                                 if isinstance(last, Mapping) else last),
                    }
                else:
                    steward_diag = raw_steward
                out["ai"] = {**{k: st.get(k) for k in ("enabled", "actions_enabled", "model",
                                                       "detected", "key_set", "rules",
                                                       "pending")},
                             "allowed_count": len(st.get("allowed") or ()),
                             "steward": steward_diag,
                             "audit": ai.executor.audit(limit=20)}
            except Exception as e:
                out["ai"] = {"error": type(e).__name__}
        try:
            from .voice_audit import audit_voice_readiness

            out["voice_audit"] = audit_voice_readiness(rt)
        except Exception as e:
            out["voice_audit"] = {"error": type(e).__name__}
        dids = list(rt.hub.devices)
        batch_fn = getattr(rt, "_routes_batch", None)
        routes = batch_fn(dids) if callable(batch_fn) else {}
        out["devices"] = [_device_row(rt, d, _route=routes.get(d)) for d in dids]
        out["recent_logs"] = list(rt.logs.records)[-50:]
    return redact(out)


async def async_get_device_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry,
    device: DeviceEntry,
) -> dict[str, Any]:
    """Return redacted diagnostics for one UniHome device."""
    rt = getattr(entry, "runtime_data", None)
    if rt is None:
        return {}
    from .const import DOMAIN

    for dom, did in getattr(device, "identifiers", set()):
        if dom == DOMAIN and rt.hub.device(did) is not None:
            info = rt.hub.device(did)
            customizes_data = await _async_customizes(
                hass, rt.hub.spec_for(did), info.model if info is not None else ""
            )
            row = _device_row(rt, did, detail=True, _customizes_data=customizes_data)
            row["state"] = {f"{s}.{p}": v for (s, p), v in rt.hub.state(did).items()}
            return redact(row)
    return {}
