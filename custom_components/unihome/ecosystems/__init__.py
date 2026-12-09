"""Multi-ecosystem & zero-overhead protocol hub aggregator for UniHome."""

from __future__ import annotations

import asyncio
import contextlib
import json
import ssl
import time
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from unihome.platforms.esphome import EspHomeManager, EspHomeNodeSpec, scan_yaml_dir
    from unihome.platforms.esphome.updater import get_esphome_versions

    from .. import _util
    from .aqara import known_hubs
    from .collect import _collect_ha_ecosystem_data
    from .config import (
        PROTOCOL_IDS,
        _clean_host,
        is_protocol_enabled,
        normalize_ecosystems_config,
        split_host_list,
    )
    from .lan_brands import async_discover_aqara_whois
    from .payload import build_ecosystems_payload, is_esphome_enabled, sync_esphome_specs

_DEFAULT_PROBE_TIMEOUT_S = 2.5

_LAZY_MODS: dict[str, tuple[str, ...]] = {
    "..core.redact": ("MASK",),
    ".._util": ("_util",),
    "unihome.platforms.esphome": (
        "EspHomeManager",
        "EspHomeNodeSpec",
        "is_fake_ip",
        "merge_esphome_specs",
        "scan_yaml_dir",
    ),
    "unihome.platforms.esphome.updater": ("get_esphome_versions",),
    ".aqara": ("hub_rows", "known_hubs"),
    ".lan_brands": (
        "async_discover_aqara_whois",
        "async_handle_lan_brands_action",
        "async_scan_lan_brands",
        "build_lan_brands_summary",
        "redact_lan_brand_options",
    ),
    ".collect": (
        "_collect_ha_ecosystem_data",
        "_dev_mac",
        "_dev_record",
        "_deviceless_cam_record",
        "_entity_entry_to_summary",
        "_entity_summary",
        "_is_z2m_device",
        "_iter_pairs",
    ),
    ".config": (
        "_CAMERA_BRANDS",
        "_clean_host",
        "_clean_url",
        "_DOMAIN_LABELS",
        "_HOSTNAME_RE",
        "_MAX_PROTO_DEVICES",
        "_PROBE_TIMEOUT_S",
        "_tri_name",
        "_tri_value",
        "_ZIGBEE_BACKENDS",
        "apply_aqara_update",
        "ECOSYSTEM_DOMAINS",
        "is_protocol_enabled",
        "normalize_ecosystems_config",
        "PROTOCOL_DEFAULTS",
        "PROTOCOL_ENTRY_DOMAINS",
        "PROTOCOL_IDS",
        "split_host_list",
        "validate_protocol_config",
    ),
    ".payload": (
        "_match_spec_id",
        "build_ecosystems_payload",
        "is_esphome_enabled",
        "redact_haier_devices",
        "sync_esphome_specs",
    ),
}
_LAZY_EXPORT_TO_MOD: dict[str, str] = {
    sym: mod for mod, syms in _LAZY_MODS.items() for sym in syms
}


def __getattr__(name: str) -> Any:
    mod_key = _LAZY_EXPORT_TO_MOD.get(name)
    if mod_key is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    if mod_key == "..core.redact":
        from ..core import redact as mod_obj
    elif mod_key == ".._util":
        from .. import _util as val

        globals()["_util"] = val
        return val
    elif mod_key == "unihome.platforms.esphome":
        from unihome.platforms import esphome as mod_obj
    elif mod_key == "unihome.platforms.esphome.updater":
        from unihome.platforms.esphome import updater as mod_obj
    elif mod_key == ".aqara":
        from . import aqara as mod_obj
    elif mod_key == ".lan_brands":
        from . import lan_brands as mod_obj
    elif mod_key == ".collect":
        from . import collect as mod_obj
    elif mod_key == ".config":
        from . import config as mod_obj
    elif mod_key == ".payload":
        from . import payload as mod_obj
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    val = getattr(mod_obj, name)
    globals()[name] = val
    return val


def _ensure(*names: str) -> None:
    g = globals()
    for name in names:
        if name not in g:
            __getattr__(name)

# Re-export helpers from config, collect, and payload.
__all__ = [
    "ECOSYSTEM_DOMAINS",
    "MASK",
    "PROTOCOL_DEFAULTS",
    "PROTOCOL_ENTRY_DOMAINS",
    "PROTOCOL_IDS",
    "_CAMERA_BRANDS",
    "_DOMAIN_LABELS",
    "_HOSTNAME_RE",
    "_MAX_PROTO_DEVICES",
    "_PROBE_TIMEOUT_S",
    "_ZIGBEE_BACKENDS",
    "EspHomeManager",
    "EspHomeNodeSpec",
    "_aqara_udp_whois",
    "_clean_host",
    "_clean_url",
    "_collect_ha_ecosystem_data",
    "_dev_mac",
    "_dev_record",
    "_deviceless_cam_record",
    "_entity_entry_to_summary",
    "_entity_summary",
    "_http_get_probe",
    "_is_z2m_device",
    "_iter_pairs",
    "_match_spec_id",
    "_scan_yaml_offload",
    "_tcp_probe",
    "_tri_name",
    "_tri_value",
    "apply_aqara_update",
    "async_build_ecosystems_payload",
    "async_discover_aqara_whois",
    "async_handle_lan_brands_action",
    "async_probe_protocol",
    "async_scan_lan_brands",
    "async_sync_esphome_specs",
    "build_ecosystems_payload",
    "build_lan_brands_summary",
    "get_esphome_versions",
    "hub_rows",
    "is_esphome_enabled",
    "is_fake_ip",
    "known_hubs",
    "merge_esphome_specs",
    "normalize_ecosystems_config",
    "redact_haier_devices",
    "redact_lan_brand_options",
    "scan_yaml_dir",
    "sync_esphome_specs",
    "validate_protocol_config",
]


def _elapsed_ms(t0: float) -> float:
    return round((time.monotonic() - t0) * 1000.0, 1)


async def _tcp_probe(host: str, port: int, timeout: float = _DEFAULT_PROBE_TIMEOUT_S) -> tuple[bool, float, str]:
    from unihome.net.engine import tcp_probe as _engine_tcp_probe

    _ensure("_clean_host")
    _clean_host(host, "probe host")
    t0 = time.monotonic()
    try:
        rtt_ms = await _engine_tcp_probe(host, port, timeout=timeout)
    except Exception as exc:
        return False, _elapsed_ms(t0), str(exc) or type(exc).__name__
    if rtt_ms is None:
        return False, _elapsed_ms(t0), "unreachable"
    return True, round(float(rtt_ms), 1), ""


async def _default_ssl_context() -> ssl.SSLContext:
    try:
        from homeassistant.util import ssl as ssl_util

        return ssl_util.get_default_context()
    except ImportError:
        return await asyncio.to_thread(ssl.create_default_context)


async def _http_get_probe(url: str, path_suffix: str = "", timeout: float = _DEFAULT_PROBE_TIMEOUT_S) -> dict[str, Any]:
    from unihome.net.engine import safe_close_writer

    _ensure("_clean_host")
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    host = _clean_host(parsed.hostname, "probe url host")
    port = parsed.port or (443 if scheme == "https" else 80)
    base_path = parsed.path.rstrip("/")
    path = f"{base_path}{path_suffix}" or "/"
    if parsed.query and not path_suffix:
        path = f"{path}?{parsed.query}"
    host_hdr = f"{host}:{port}" if parsed.port else host

    use_tls = scheme == "https"
    t0 = time.monotonic()
    writer: asyncio.StreamWriter | None = None
    try:
        ssl_ctx = await _default_ssl_context() if use_tls else None
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, ssl=ssl_ctx),
            timeout=timeout,
        )
        req = f"GET {path} HTTP/1.1\r\nHost: {host_hdr}\r\nConnection: close\r\nUser-Agent: UniHome/1.0\r\n\r\n"
        writer.write(req.encode("ascii"))
        await asyncio.wait_for(writer.drain(), timeout=timeout)
        raw = await asyncio.wait_for(reader.read(4096), timeout=timeout)
        rtt = _elapsed_ms(t0)
        head, _, body = raw.decode("utf-8", errors="replace").partition("\r\n\r\n")
        parts = (head.splitlines()[0] if head else "").split()
        status = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
        return {
            "reachable": 200 <= status < 500,
            "status": status,
            "body": body.strip(),
            "rtt_ms": rtt,
            "error": "" if 200 <= status < 400 else f"HTTP {status or 'invalid'}",
        }
    except Exception as exc:
        return {
            "reachable": False,
            "status": 0,
            "body": "",
            "rtt_ms": _elapsed_ms(t0),
            "error": str(exc) or type(exc).__name__,
        }
    finally:
        await safe_close_writer(writer, timeout=0.5)


async def _aqara_udp_whois(host: str, timeout: float = 1.2) -> tuple[bool, float]:
    class _Proto(asyncio.DatagramProtocol):
        def __init__(self, fut: asyncio.Future[bytes]) -> None:
            self._fut = fut

        def datagram_received(self, data: bytes, _addr: Any) -> None:
            if not self._fut.done():
                self._fut.set_result(data)

    loop = asyncio.get_running_loop()
    fut: asyncio.Future[bytes] = loop.create_future()
    transport = None
    t0 = time.monotonic()
    try:
        transport, _ = await loop.create_datagram_endpoint(lambda: _Proto(fut), remote_addr=(host, 9898))
        transport.sendto(b'{"cmd":"whois"}')
        await asyncio.wait_for(fut, timeout=timeout)
        return True, _elapsed_ms(t0)
    except Exception:
        return False, _elapsed_ms(t0)
    finally:
        if transport is not None:
            transport.close()


def _probe_fallback(
    protocol: str,
    entries: Sequence[Any],
    dev_count: int,
    empty_err: str,
    *,
    detail_prefix: str = "HA ",
    include_rtt: bool = False,
) -> dict[str, Any]:
    has_any = bool(entries or dev_count)
    out: dict[str, Any] = {
        "protocol": protocol,
        "reachable": has_any,
        "detail": f"{detail_prefix}entries={len(entries)}, devices={dev_count}",
        "error": "" if has_any else empty_err,
    }
    if include_rtt:
        out["rtt_ms"] = 0.0
    return out


def _probe_tcp_result(
    protocol: str,
    endpoint: str,
    dev_count: int,
    probe: tuple[bool, float, str],
) -> dict[str, Any]:
    ok, rtt, err = probe
    return {
        "protocol": protocol,
        "reachable": ok,
        "rtt_ms": rtt,
        "detail": f"{endpoint} · devices={dev_count}",
        "error": err,
    }


async def async_probe_protocol(
    hass: Any,
    protocol: str,
    config: Mapping[str, Any] | None = None,
    options: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run an explicit, single-shot on-demand probe for *protocol* (no background tasks)."""
    _ensure(
        "PROTOCOL_IDS",
        "normalize_ecosystems_config",
        "is_protocol_enabled",
        "_collect_ha_ecosystem_data",
        "_clean_host",
        "split_host_list",
        "known_hubs",
        "async_discover_aqara_whois",
    )
    if protocol not in PROTOCOL_IDS:
        raise ValueError(f"unsupported protocol {protocol!r}")
    eco_cfg = normalize_ecosystems_config(options)
    cur = dict(eco_cfg.get(protocol) or {})
    if isinstance(config, Mapping):
        cur.update({k: v for k, v in config.items() if v not in (None, "")})

    if not is_protocol_enabled(protocol, cur):
        return {"protocol": protocol, "reachable": False, "error": "protocol_disabled"}

    collected = _collect_ha_ecosystem_data(hass, eco_cfg)
    hints = collected["hints"][protocol]
    entries = collected["ha_entries"][protocol]
    dev_count = len(collected["proto_devices"][protocol])

    if protocol == "thread":
        url = str(cur.get("otbr_url") or hints.get("otbr_url") or "").strip()
        if not url:
            return _probe_fallback("thread", entries, dev_count, "no_otbr_url")
        res = await _http_get_probe(url, "/node/state")
        state_val = res["body"].strip().strip('"')
        if res["body"].startswith("{"):
            with contextlib.suppress(Exception):
                parsed_json = json.loads(res["body"])
                if isinstance(parsed_json, dict):
                    state_val = str(parsed_json.get("State") or parsed_json.get("state") or state_val)
        return {
            "protocol": "thread",
            "reachable": res["reachable"],
            "rtt_ms": res["rtt_ms"],
            "state": state_val or ("online" if res["reachable"] else ""),
            "detail": f"OTBR {url}" + (f" ({state_val})" if state_val else ""),
            "error": res["error"],
        }

    if protocol == "zigbee":
        url = str(cur.get("z2m_url") or "").strip()
        if url:
            res = await _http_get_probe(url)
            return _probe_tcp_result(
                "zigbee", f"Zigbee2MQTT {url}", dev_count, (res["reachable"], res["rtt_ms"], res["error"])
            )
        return _probe_fallback(
            "zigbee", entries, dev_count, "no_zigbee_detected",
            detail_prefix=f"HA backend={cur.get('backend', 'auto')} · ",
        )

    if protocol == "aqara":
        raw_hosts = config["hosts"] if isinstance(config, Mapping) and isinstance(config.get("hosts"), str) else (cur.get("hosts") or [])
        hosts = split_host_list(raw_hosts) or [str(h["host"]) for h in known_hubs(options or {}) if h.get("host")]
        if not hosts:
            whois_found = await async_discover_aqara_whois(timeout=1.2)
            if whois_found:
                hosts = [str(w["host"]) for w in whois_found if w.get("host")]
        if not hosts:
            return _probe_fallback("aqara", entries, dev_count, "no_aqara_hub")
        target = _clean_host(hosts[0], "aqara host")
        (ok_mqtt, rtt_mqtt, _), (ok_miio, rtt_miio, _), (ok_udp, rtt_udp) = await asyncio.gather(
            _tcp_probe(target, 1883, 1.5),
            _tcp_probe(target, 54321, 1.5),
            _aqara_udp_whois(target, 1.2),
        )
        checks = (("mqtt:1883", ok_mqtt, rtt_mqtt), ("miio:54321", ok_miio, rtt_miio), ("lumi:9898", ok_udp, rtt_udp))
        open_ports = [label for label, ok, _ in checks if ok]
        rtts = [rtt for _, ok, rtt in checks if ok]
        return {
            "protocol": "aqara",
            "reachable": bool(open_ports),
            "rtt_ms": min(rtts) if rtts else 0.0,
            "ports": open_ports,
            "detail": f"{target} ({', '.join(open_ports)})" if open_ports else target,
            "error": "" if open_ports else "hub_unreachable",
        }

    if protocol == "matter":
        url = str(cur.get("server_url") or hints.get("server_url") or "").strip()
        if not url:
            return _probe_fallback("matter", entries, dev_count, "no_matter_server")
        parsed = urlsplit(url)
        host = _clean_host(parsed.hostname, "matter server_url")
        port = parsed.port or (443 if parsed.scheme.lower() == "wss" else 5580)
        return _probe_tcp_result("matter", f"{host}:{port}", dev_count, await _tcp_probe(host, port))

    if protocol in {"homekit", "ble"}:
        return _probe_fallback(protocol, entries, dev_count, f"no_{protocol}_detected", include_rtt=True)

    mqtt_host = str(cur.get("mqtt_host") or hints.get("mqtt_host") or "").strip()
    mqtt_port = int(cur.get("mqtt_port") or hints.get("mqtt_port") or 1883)
    if mqtt_host:
        return _probe_tcp_result(
            "lan_iot", f"MQTT {mqtt_host}:{mqtt_port}", dev_count, await _tcp_probe(mqtt_host, mqtt_port)
        )
    return _probe_fallback("lan_iot", entries, dev_count, "no_lan_iot_detected")


async def _scan_yaml_offload(hass: Any, yaml_dir: str) -> list[EspHomeNodeSpec]:
    if not yaml_dir:
        return []
    _ensure("_util", "scan_yaml_dir")
    return await _util.run_blocking(hass, scan_yaml_dir, yaml_dir)


async def async_sync_esphome_specs(
    hass: Any,
    manager: EspHomeManager,
    yaml_dir: str = "",
    *,
    options: dict[str, Any] | None = None,
) -> list[EspHomeNodeSpec]:
    """Non-blocking wrapper that scans YAML files in executor before reading HA registries."""
    _ensure("sync_esphome_specs")
    yaml_specs = await _scan_yaml_offload(hass, yaml_dir)
    return sync_esphome_specs(hass, manager, yaml_dir=yaml_dir, yaml_specs=yaml_specs, options=options)


async def _async_enrich_ha_translations(hass: Any, payload: dict[str, Any]) -> None:
    """Attach HA integration option_labels / state_label to ecosystem entities when available."""
    if hass is None or not isinstance(payload, Mapping):
        return
    devs: list[dict[str, Any]] = []
    for key in ("appliances", "ble", "cameras"):
        devs.extend(d for d in (payload.get(key) or ()) if isinstance(d, dict))
    for pdata in (payload.get("protocols") or {}).values():
        if isinstance(pdata, Mapping):
            devs.extend(d for d in (pdata.get("devices") or ()) if isinstance(d, dict))

    targets: list[tuple[dict[str, Any], dict[str, Any], str, str, str]] = []
    integs: set[str] = set()
    for dev in devs:
        dev_dom = str(dev.get("domain") or "").strip()
        for e in dev.get("entities") or ():
            if not isinstance(e, dict):
                continue
            tk = str(e.get("translation_key") or "").strip()
            if not tk:
                continue
            has_opts = isinstance(e.get("options"), list) and bool(e["options"])
            st_s = str(e.get("state") or "").strip()
            has_ascii_st = bool(st_s and st_s.lower() not in ("unknown", "unavailable") and any("a" <= c.lower() <= "z" for c in st_s))
            if not has_opts and not has_ascii_st:
                continue
            integ = str(e.get("platform") or dev_dom).strip()
            ed = str(e.get("domain") or "").strip()
            if integ and ed:
                integs.add(integ)
                targets.append((dev, e, integ, ed, tk))

    if not integs:
        return

    try:
        from homeassistant.helpers.translation import async_get_translations

        lang = str(getattr(getattr(hass, "config", None), "language", None) or "zh-Hans")
        tr = await async_get_translations(hass, lang, "entity", integrations=integs)
    except Exception:
        return
    if not isinstance(tr, Mapping) or not tr:
        return

    hero_updates: dict[int, dict[str, str]] = {}
    for dev, e, integ, ed, tk in targets:
        prefix = f"component.{integ}.entity.{ed}.{tk}.state."
        opts = e.get("options")
        if isinstance(opts, list) and opts:
            lbls: dict[str, str] = {}
            for opt in opts:
                raw_opt = str(opt)
                lbl = tr.get(f"{prefix}{raw_opt}")
                if isinstance(lbl, str) and lbl and lbl != raw_opt:
                    lbls[raw_opt] = lbl
                    hero_updates.setdefault(id(dev), {})[raw_opt] = lbl
            if lbls:
                e["option_labels"] = lbls
        st_raw = e.get("state")
        if st_raw is not None:
            st_key = str(st_raw)
            st_lbl = tr.get(f"{prefix}{st_key}")
            if isinstance(st_lbl, str) and st_lbl and st_lbl != st_key:
                e["state_label"] = st_lbl
                hero_updates.setdefault(id(dev), {})[st_key] = st_lbl

    for dev in devs:
        hero = dev.get("hero")
        if not isinstance(hero, dict):
            continue
        umap = hero_updates.get(id(dev))
        if not umap:
            continue
        for k_raw, k_val in (("state_raw", "state"), ("program_raw", "program"), ("door_raw", "door")):
            raw_v = str(hero.get(k_raw) or "")
            cur_v = str(hero.get(k_val) or "")
            if raw_v and raw_v in umap and (not cur_v or cur_v == raw_v or "_" in cur_v):
                hero[k_val] = umap[raw_v]


async def async_build_ecosystems_payload(
    hass: Any,
    esphome_manager: EspHomeManager,
    options: dict[str, Any] | None = None,
    *,
    built_platforms: Iterable[Mapping[str, Any]] | None = None,
    entry: Any = None,
    runtime: Any = None,
) -> dict[str, Any]:
    """Non-blocking wrapper that scans YAML files off the event loop."""
    _ensure("is_esphome_enabled", "build_ecosystems_payload", "get_esphome_versions")
    haier_account: dict[str, Any] = {"logged_in": False}
    matter_bridge: dict[str, Any] = {"enabled": False}
    if hass is not None:
        from .haier_cloud import haier_manager
        from .matter_bridge import matter_bridge_manager

        if entry is None:
            try:
                u_entries = hass.config_entries.async_entries("unihome")
                entry = u_entries[0] if u_entries else None
            except Exception:
                entry = None
        try:
            mb_mgr = matter_bridge_manager(hass, entry)
            if entry is not None:
                haier_account, matter_bridge = await asyncio.gather(
                    haier_manager(hass, entry).async_status(),
                    mb_mgr.async_summary(),
                )
            else:
                matter_bridge = await mb_mgr.async_summary()
        except Exception:
            pass

    if not is_esphome_enabled(options):
        payload = build_ecosystems_payload(
            hass,
            esphome_manager,
            options,
            yaml_specs=[],
            versions={},
            built_platforms=built_platforms,
            haier_account=haier_account,
            matter_bridge=matter_bridge,
            runtime=runtime,
        )
        video = getattr(runtime, "video", None)
        if video is not None:
            with contextlib.suppress(Exception):
                payload["video"] = await video.async_build_panel_summary()
        await _async_enrich_ha_translations(hass, payload)
        return payload
    yaml_dir = str(((options or {}).get("esphome") or {}).get("yaml_dir") or "")
    yaml_specs, versions = await asyncio.gather(
        _scan_yaml_offload(hass, yaml_dir),
        get_esphome_versions(),
    )
    payload = build_ecosystems_payload(
        hass,
        esphome_manager,
        options,
        yaml_specs=yaml_specs,
        versions=versions,
        built_platforms=built_platforms,
        haier_account=haier_account,
        matter_bridge=matter_bridge,
        runtime=runtime,
    )
    video = getattr(runtime, "video", None)
    if video is not None:
        with contextlib.suppress(Exception):
            payload["video"] = await video.async_build_panel_summary()
    await _async_enrich_ha_translations(hass, payload)
    return payload
