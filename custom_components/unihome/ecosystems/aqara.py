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

from collections.abc import Iterable, Mapping
import functools
import math
from typing import Any

from .._util import safe_int
from ..const import fast_copy

#: service types HA browses for us (also in manifest.json). ``_hap`` is left to HomeKit.
AQARA_SERVICES = ("_aqara._tcp.local.", "_aqara-setup._tcp.local.")
MAX_HUBS = 32


@functools.lru_cache(maxsize=1)
def _catalog() -> Any:
    from unihome.platforms.aqara.catalog import build_catalog

    return build_catalog()


def hub_from_zeroconf(service_type: str, name: str, host: str, port: int | None,
                      properties: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """One stored ``aqara_hubs`` row from a zeroconf record, or None when it is not Aqara."""
    if not host or service_type not in AQARA_SERVICES:
        return None
    props = {
        str(k): (v.decode("utf-8", "replace") if isinstance(v, (bytes, bytearray)) else str(v))
        for k, v in (properties or {}).items()
        if v is not None
    }
    model = props.get("model") or props.get("md") or ""
    if not model:
        low_name = str(name or "").strip().lower()
        if low_name.startswith("camera-hub-g2hpro-") or low_name == "camera-hub-g2hpro":
            from unihome.core.device_classify import G2H_PRO_DEFAULT_MODEL

            model = G2H_PRO_DEFAULT_MODEL
        elif low_name.startswith("camera-hub-g2h-") or low_name == "camera-hub-g2h":
            from unihome.core.device_classify import G2H_DEFAULT_MODEL

            model = G2H_DEFAULT_MODEL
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
    raw_hosts = aq.get("hosts")
    if isinstance(raw_hosts, str):
        from .config import split_host_list

        host_iter: Iterable[Any] = split_host_list(raw_hosts)
    elif isinstance(raw_hosts, Iterable):
        host_iter = raw_hosts
    else:
        host_iter = ()
    for host in host_iter:
        if isinstance(host, str) and host:
            rows[host] = {**rows.get(host, {"host": host, "model": "", "name": ""}), "manual": True}
    for r in rows.values():
        r["caps"] = _caps(r, r["manual"], catalog)
        r["paths"] = _paths(r, r["caps"])
    return list(rows.values())


def _haier_port(raw: Any) -> int:
    if isinstance(raw, bool) or raw in (None, ""):
        return 56800
    try:
        p = int(raw)
        return p if 1 <= p <= 65535 else 56800
    except (TypeError, ValueError, OverflowError):
        return 56800


def platform_options(options: Mapping[str, Any]) -> dict[str, Any]:
    """The stack's ``platforms`` option: raw plugin options plus Aqara, Haier & ZhongHong settings."""
    raw = options.get("platforms")
    out = fast_copy(dict(raw)) if isinstance(raw, Mapping) else {}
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
        from .haier_cloud import resolve_haier_local_key

        hr = options.get("haier") if isinstance(options.get("haier"), Mapping) else {}
        if hr.get("enabled") is not False:
            devs = [
                {
                    "host": str(d.get("host") or ""),
                    "port": _haier_port(d.get("port")),
                    "mac": str(d.get("mac") or ""),
                    "key": resolve_haier_local_key(mac=d.get("mac"), host=d.get("host"), fallback=d.get("key")),
                    "model": str(d.get("model") or "LHPA200-1.0HU1"),
                    "name": str(d.get("name") or ""),
                    **(
                        {"localkey_version": lv}
                        if (lv := safe_int(d.get("localkey_version"), -999999)) != -999999
                        else {}
                    ),
                }
                for d in (hr.get("devices") or ())
                if isinstance(d, Mapping) and d.get("enabled", True) and d.get("host")
            ]
            if devs:
                out["haier"] = {"enabled": True, "transports": {"lan": devs}}
    zopt = options.get("zhonghong")
    if "zhonghong" not in out and isinstance(zopt, Mapping) and zopt.get("host"):
        from unihome.platforms.zhonghong import entry_platform_options

        zh = entry_platform_options(options)
        if zh:
            out["zhonghong"] = zh

    for brand in (
        "gree",
        "midea",
        "daikin",
        "broadlink",
        "tuya",
        "homeconnect",
        "tplink",
        "shelly",
        "yeelight",
        "wiz",
        "hue",
        "panasonic",
    ):
        brand_opt = options.get(brand)
        if brand in out or not isinstance(brand_opt, Mapping) or brand_opt.get("enabled") is False:
            continue
        if brand == "gree":
            from unihome.platforms.gree import entry_platform_options as _entry_opts
        elif brand == "midea":
            from unihome.platforms.midea import entry_platform_options as _entry_opts
        elif brand == "daikin":
            from unihome.platforms.daikin import entry_platform_options as _entry_opts
        elif brand == "broadlink":
            from unihome.platforms.broadlink import entry_platform_options as _entry_opts
        elif brand == "tuya":
            from unihome.platforms.tuya import entry_platform_options as _entry_opts
        elif brand == "homeconnect":
            from unihome.platforms.homeconnect import entry_platform_options as _entry_opts
        elif brand == "tplink":
            from unihome.platforms.tplink import entry_platform_options as _entry_opts
        elif brand == "shelly":
            from unihome.platforms.shelly import entry_platform_options as _entry_opts
        elif brand == "yeelight":
            from unihome.platforms.yeelight import entry_platform_options as _entry_opts
        elif brand == "wiz":
            from unihome.platforms.wiz import entry_platform_options as _entry_opts
        elif brand == "panasonic":
            from unihome.platforms.panasonic import entry_platform_options as _entry_opts
        else:
            from unihome.platforms.hue import entry_platform_options as _entry_opts
        res = _entry_opts(options)
        if res:
            out[brand] = res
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


def zhonghong_hub_row(
    options: Mapping[str, Any],
    built: list[Mapping[str, Any]],
    transports: Iterable[Any] = (),
) -> dict[str, Any]:
    """Panel ``hubs.zhonghong``: configured VRF gateway options merged with any live transport."""
    zh = options.get("zhonghong") if isinstance(options.get("zhonghong"), Mapping) else {}
    enabled = zh.get("enabled") is not False
    b_row = next(
        (b for b in (built or ()) if isinstance(b, Mapping) and b.get("platform") == "zhonghong"),
        None,
    )
    live: Any = None
    snap: dict[str, Any] = {}
    for item in transports or ():
        if isinstance(item, tuple) and len(item) == 2:
            key_iid, t = str(item[0] or ""), item[1]
        else:
            key_iid, t = "", item
        iid = str(getattr(getattr(t, "health", None), "instance_id", "") or key_iid or "")
        snap_fn = getattr(t, "snapshot", None)
        if iid.startswith("zhonghong:") or type(t).__name__ == "ZhongHongTransport":
            if callable(snap_fn):
                try:
                    res = snap_fn()
                    if isinstance(res, Mapping):
                        snap = dict(res)
                except Exception:
                    snap = {}
            live = t
            break
    host = str(
        zh.get("host")
        or snap.get("host")
        or (b_row.get("host") if b_row else "")
        or ""
    ).strip()
    mode = str(
        zh.get("transport")
        or snap.get("transport")
        or (b_row.get("transport") if b_row else "")
        or "udp"
    ).strip().lower()
    if mode not in ("udp", "tcp"):
        mode = "udp"
    raw_port = zh.get("port")
    try:
        port = 0 if raw_port is None or isinstance(raw_port, bool) else int(raw_port)
        if not 0 <= port <= 65535:
            port = 0
    except (TypeError, ValueError, OverflowError):
        port = 0
    default_port = 43708 if mode == "udp" else 9999
    snap_port = snap.get("port")
    eff_port = port or (
        int(snap_port)
        if isinstance(snap_port, int) and not isinstance(snap_port, bool) and snap_port > 0
        else default_port
    )
    gw_raw = zh.get("gateway_addr")
    try:
        gateway_addr = 0 if gw_raw is None or isinstance(gw_raw, bool) else int(gw_raw)
        if not 0 <= gateway_addr <= 255:
            gateway_addr = 0
    except (TypeError, ValueError, OverflowError):
        gateway_addr = 0
    health = getattr(live, "health", None) if live is not None else None
    connected = bool(
        enabled and (getattr(health, "connected", False) or snap.get("connected", False))
    )
    if not enabled:
        state = "disabled"
    elif not host:
        state = "idle"
    elif live is not None:
        state = str(getattr(health, "state", "") or ("connected" if connected else "idle"))
    elif b_row is not None:
        state = str(b_row.get("state") or "connecting")
    else:
        state = "idle"
    rtt_raw = getattr(health, "rtt_ms_ewma", None) if health is not None else None
    if rtt_raw is None and live is not None:
        rtt_raw = getattr(getattr(live, "client", None), "last_probe_rtt_ms", None)
    if rtt_raw is None:
        rtt_raw = snap.get("rtt_ms")
    rtt_ms = (
        round(float(rtt_raw), 2)
        if isinstance(rtt_raw, (int, float)) and not isinstance(rtt_raw, bool) and math.isfinite(float(rtt_raw))
        else None
    )
    snap_units = snap.get("units")
    if isinstance(snap_units, int) and not isinstance(snap_units, bool):
        units = snap_units
    elif live is not None and isinstance(getattr(live, "_units", None), Mapping):
        units = len(live._units)
    elif isinstance(zh.get("units"), (list, tuple)):
        from unihome.platforms.zhonghong import _units

        units = len(_units(zh.get("units")))
    else:
        units = 0
    return {
        "enabled": enabled,
        "host": host,
        "transport": mode,
        "port": port,
        "eff_port": eff_port,
        "gateway_addr": gateway_addr,
        "state": state,
        "connected": connected,
        "rtt_ms": rtt_ms,
        "units": units,
    }
