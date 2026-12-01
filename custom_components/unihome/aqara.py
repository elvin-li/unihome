"""Aqara hubs: entry options -> ``build_stack`` ``platforms`` option, plus zeroconf detection.

Stored options (edited in the panel, ``settings.py``; detection fills ``aqara_hubs``)::

    "aqara":      {"enabled": None | True | False,   # None = on when a hub is known
                   "hosts": ["10.0.0.6"],            # hubs the user typed in
                   "lan_password": ""},              # lumi LAN key (secret, never echoed)
    "aqara_hubs": [{"host", "port", "model", "did", "name", "source", "transports"}],
    "platforms":  {}                                  # raw platform options for plugins

Detection is HA's own zeroconf browser (manifest ``zeroconf``), browse only: nothing here
sends a packet. A hub becomes a transport only through a path it offers: the lumi LAN
protocol (``lan``) or, once the user rooted it, its own broker (``rooted``). Hubs that only
offer the Aqara cloud are listed in the panel but build nothing.
"""
from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

#: service types HA browses for us (also in manifest.json). ``_hap`` is left to HomeKit.
AQARA_SERVICES = ("_aqara._tcp.local.", "_aqara-setup._tcp.local.")
MAX_HUBS = 32


def _catalog() -> Any:
    from unihome.platforms.aqara.catalog import build_catalog

    return build_catalog()


def hub_from_zeroconf(service_type: str, name: str, host: str, port: int | None,
                      properties: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """One stored ``aqara_hubs`` row from a zeroconf record, or None when it is not Aqara."""
    if not host or service_type not in AQARA_SERVICES:
        return None
    props = {str(k): str(v) for k, v in (properties or {}).items() if v is not None}
    model = props.get("model") or props.get("md") or ""
    entry = _catalog().get(model) if model else None
    return {"host": str(host), "port": int(port) if port else None,
            "model": entry.model if entry else model, "did": props.get("did") or None,
            "name": str(name or ""), "source": f"zeroconf:{service_type}",
            "transports": list(entry.transports) if entry else ["cloud"]}


def merge_hub(hubs: list[Mapping[str, Any]], new: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """``hubs`` with ``new`` added or updated (matched by did, else host); None if unchanged."""
    out = [dict(h) for h in hubs if isinstance(h, Mapping)]
    for i, h in enumerate(out):
        same = (new.get("did") and h.get("did") == new.get("did")) or h.get("host") == new.get("host")
        if same:
            merged = {**h, **{k: v for k, v in new.items() if v not in (None, "")}}
            if merged == h:
                return None
            out[i] = merged
            return out
    if len(out) >= MAX_HUBS:
        return None
    out.append(dict(new))
    return out


def _caps(hub: Mapping[str, Any], manual: bool, catalog: Any) -> list[str]:
    entry = catalog.get(str(hub.get("model") or "")) if hub.get("model") else None
    caps = list(hub.get("transports") or (entry.transports if entry else ()))
    if not caps and manual:
        caps = ["lan"]           # a typed-in host with no known model: the classic LAN hub
    return caps


def _paths(hub: Mapping[str, Any], caps: list[str]) -> list[str]:
    paths = [p for p in ("lan",) if p in caps]
    if hub.get("rooted") and "rooted" in caps:
        paths.insert(0, "rooted")
    return paths


def known_hubs(options: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Manual + detected hubs, one row each, with the paths UniHome will build for them."""
    aq = options.get("aqara") if isinstance(options.get("aqara"), Mapping) else {}
    catalog = _catalog()
    rows: dict[str, dict[str, Any]] = {}
    for h in options.get("aqara_hubs") or ():
        if isinstance(h, Mapping) and h.get("host"):
            rows[str(h["host"])] = {**dict(h), "manual": False}
    for host in aq.get("hosts") or ():
        if isinstance(host, str) and host:
            rows[host] = {**rows.get(host, {"host": host, "model": "", "name": ""}), "manual": True}
    for r in rows.values():
        r["caps"] = _caps(r, r["manual"], catalog)
        r["paths"] = _paths(r, r["caps"])
    return list(rows.values())


def platform_options(options: Mapping[str, Any]) -> dict[str, Any]:
    """The stack's ``platforms`` option: raw plugin options plus Aqara & Haier settings."""
    raw = options.get("platforms")
    out = copy.deepcopy(dict(raw)) if isinstance(raw, Mapping) else {}
    if "aqara" not in out:                      # hand-written raw options win
        aq = options.get("aqara") if isinstance(options.get("aqara"), Mapping) else {}
        enabled = aq.get("enabled")
        if enabled is not False:
            transports: dict[str, list[dict[str, Any]]] = {}
            for h in known_hubs(options):
                for p in h["paths"]:
                    t = {"host": h["host"], "model": str(h.get("model") or "")}
                    if p == "rooted" and h.get("did"):
                        t["did"] = str(h["did"])
                    transports.setdefault(p, []).append(t)
            if transports or enabled is True:
                out["aqara"] = {"enabled": True, "transports": transports}
    if "haier" not in out:
        hr = options.get("haier") if isinstance(options.get("haier"), Mapping) else {}
        if hr.get("enabled") is not False:
            devs = [
                {
                    "host": str(d.get("host") or ""),
                    "port": int(d.get("port") or 56800),
                    "mac": str(d.get("mac") or ""),
                    "key": str(d.get("key") or ""),
                    "model": str(d.get("model") or "LHPA200-1.0HU1"),
                    "name": str(d.get("name") or ""),
                }
                for d in (hr.get("devices") or ())
                if isinstance(d, Mapping) and d.get("enabled", True) and d.get("host")
            ]
            if devs:
                out["haier"] = {"enabled": True, "transports": {"lan": devs}}
    return out


def lan_password(options: Mapping[str, Any]) -> Any:
    """``Providers.aqara_lan_passwords``: one key for every LAN hub, or None when unset."""
    aq = options.get("aqara") if isinstance(options.get("aqara"), Mapping) else {}
    pw = str(aq.get("lan_password") or "")
    return (lambda _host: pw) if pw else None


def hub_rows(options: Mapping[str, Any], built: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Panel ``hubs.aqara``: every known hub, its paths and whether a transport runs for it."""
    running = {str(b.get("host") or "") for b in built if b.get("platform") == "aqara"}
    return [{"host": h["host"], "name": h.get("name") or "", "model": h.get("model") or "",
             "source": "manual" if h["manual"] else (h.get("source") or "zeroconf"),
             "paths": h["paths"], "running": h["host"] in running,
             "needs": "" if h["paths"] else ("root" if "rooted" in h["caps"] else "cloud")}
            for h in known_hubs(options)]
