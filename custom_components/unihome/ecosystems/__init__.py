"""Multi-ecosystem & zero-overhead protocol hub aggregator for UniHome."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import re
import ssl
import time
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

_LOG = logging.getLogger(__name__)
_MAX_PROBE_BYTES = 262144

if TYPE_CHECKING:
    from unihome.platforms.esphome import EspHomeManager, EspHomeNodeSpec, scan_yaml_dir
    from unihome.platforms.esphome.updater import get_esphome_versions

    from .. import _util
    from .aqara import known_hubs
    from .collect import _collect_ha_ecosystem_data
    from .config import (
        PROTOCOL_IDS,
        _PROBE_TIMEOUT_S,
        _clean_host,
        _clean_url,
        is_protocol_enabled,
        normalize_ecosystems_config,
        split_host_list,
        validate_protocol_config,
    )
    from .lan_brands import async_discover_aqara_whois
    from .payload import build_ecosystems_payload, is_esphome_enabled, sync_esphome_specs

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


async def _tcp_probe(host: str, port: int, timeout: float | None = None) -> tuple[bool, float, str]:
    from unihome.net.engine import tcp_probe as _engine_tcp_probe

    _ensure("_clean_host", "_PROBE_TIMEOUT_S")
    _clean_host(host, "probe host", allow_empty=False)
    eff_timeout = _PROBE_TIMEOUT_S if timeout is None else timeout
    t0 = time.monotonic()
    try:
        rtt_ms = await _engine_tcp_probe(host, port, timeout=eff_timeout)
    except Exception as exc:
        return False, _elapsed_ms(t0), str(exc) or type(exc).__name__
    if rtt_ms is None:
        return False, _elapsed_ms(t0), "unreachable"
    rtt_f = float(rtt_ms)
    return True, (round(rtt_f, 1) if math.isfinite(rtt_f) else 0.0), ""


async def _default_ssl_context() -> ssl.SSLContext:
    from homeassistant.util import ssl as ssl_util

    return ssl_util.get_default_context()


def _chunked_body_complete(data: bytes) -> bool:
    pos = 0
    n = len(data)
    while True:
        line_end = data.find(b"\r\n", pos)
        if line_end < 0:
            return False
        size_tok = data[pos:line_end].split(b";", 1)[0].strip()
        try:
            size = int(size_tok, 16)
        except ValueError:
            return True
        pos = line_end + 2
        if size == 0:
            return data.find(b"\r\n", pos) >= 0 or data[pos:] == b""
        if pos + size + 2 > n:
            return False
        pos += size + 2


def _decode_chunked_body(data: bytes) -> bytes:
    out = bytearray()
    pos = 0
    n = len(data)
    while pos < n:
        line_end = data.find(b"\r\n", pos)
        if line_end < 0:
            break
        size_tok = data[pos:line_end].split(b";", 1)[0].strip()
        try:
            size = int(size_tok, 16)
        except ValueError:
            return data
        pos = line_end + 2
        if size == 0:
            break
        out.extend(data[pos : pos + size])
        pos += size + 2
    return bytes(out)


def _parse_http_headers(raw_head: bytes) -> tuple[int, dict[str, str]]:
    lines = raw_head.decode("iso-8859-1", errors="replace").split("\r\n")
    status_parts = (lines[0] if lines else "").split()
    status = int(status_parts[1]) if len(status_parts) >= 2 and status_parts[1].isascii() and status_parts[1].isdigit() else 0
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, _, v = line.partition(":")
            headers[k.strip().lower()] = v.strip()
    return status, headers


async def _read_http_response(reader: Any, timeout: float) -> bytes:
    buf = bytearray()
    deadline = time.monotonic() + timeout
    is_stream = isinstance(reader, asyncio.StreamReader) or hasattr(reader, "at_eof")
    while len(buf) < _MAX_PROBE_BYTES:
        rem = deadline - time.monotonic()
        if rem <= 0:
            break
        chunk = await asyncio.wait_for(reader.read(4096), timeout=rem)
        if not chunk:
            break
        buf.extend(chunk)
        sep_idx = buf.find(b"\r\n\r\n")
        if sep_idx < 0:
            continue
        _, hdrs = _parse_http_headers(bytes(buf[:sep_idx]))
        body_bytes = bytes(buf[sep_idx + 4 :])
        if "chunked" in hdrs.get("transfer-encoding", "").lower():
            if _chunked_body_complete(body_bytes):
                break
            continue
        if "content-length" in hdrs:
            try:
                cl = int(hdrs["content-length"])
            except ValueError:
                cl = -1
            if cl >= 0 and len(body_bytes) >= cl:
                break
            continue
        if not is_stream:
            break
    return bytes(buf[:_MAX_PROBE_BYTES])


async def _http_get_probe(url: str, path_suffix: str = "", timeout: float | None = None) -> dict[str, Any]:
    from unihome.net.engine import safe_close_writer

    _ensure("_clean_host", "_PROBE_TIMEOUT_S")
    eff_timeout = _PROBE_TIMEOUT_S if timeout is None else timeout
    raw_url = str(url or "").strip()
    if not raw_url or any(ch.isspace() or ord(ch) < 32 or ch == "\x7f" for ch in raw_url):
        raise ValueError("invalid probe url")
    if any(ch.isspace() or ord(ch) < 32 or ch == "\x7f" for ch in path_suffix):
        raise ValueError("invalid probe url path")
    parsed = urlsplit(raw_url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("invalid probe url scheme")
    host = _clean_host(parsed.hostname, "probe url host", allow_empty=False)
    if parsed.port is not None and not (1 <= parsed.port <= 65535):
        raise ValueError("invalid probe url port")
    port = parsed.port or (443 if scheme == "https" else 80)
    base_path = parsed.path.rstrip("/")
    path = f"{base_path}{path_suffix}" or "/"
    if parsed.query and not path_suffix:
        path = f"{path}?{parsed.query}"
    if any(ch.isspace() or ord(ch) < 32 or ch == "\x7f" for ch in path):
        raise ValueError("invalid probe url path")
    host_fmt = f"[{host}]" if ":" in host and not host.startswith("[") else host
    host_hdr = f"{host_fmt}:{port}" if parsed.port else host_fmt

    use_tls = scheme == "https"
    t0 = time.monotonic()
    writer: asyncio.StreamWriter | None = None
    try:
        ssl_ctx = await _default_ssl_context() if use_tls else None
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, ssl=ssl_ctx),
            timeout=eff_timeout,
        )
        req = f"GET {path} HTTP/1.1\r\nHost: {host_hdr}\r\nConnection: close\r\nUser-Agent: UniHome/1.0\r\n\r\n"
        writer.write(req.encode("ascii"))
        await asyncio.wait_for(writer.drain(), timeout=eff_timeout)
        raw = await _read_http_response(reader, eff_timeout)
        rtt = _elapsed_ms(t0)
        raw_head, _, raw_body = raw.partition(b"\r\n\r\n")
        status, hdrs = _parse_http_headers(raw_head)
        if "chunked" in hdrs.get("transfer-encoding", "").lower():
            raw_body = _decode_chunked_body(raw_body)
        body = raw_body.decode("utf-8", errors="replace").strip()
        return {
            "reachable": 200 <= status < 500,
            "status": status,
            "body": body,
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
        "validate_protocol_config",
        "_collect_ha_ecosystem_data",
        "_clean_host",
        "_clean_url",
        "split_host_list",
        "known_hubs",
        "async_discover_aqara_whois",
    )
    if protocol not in PROTOCOL_IDS:
        raise ValueError(f"unsupported protocol {protocol!r}")
    eco_cfg = normalize_ecosystems_config(options)
    cur = dict(eco_cfg.get(protocol) or {})
    if isinstance(config, Mapping):
        patch = {k: v for k, v in config.items() if v not in (None, "")}
        if protocol != "aqara" and patch:
            cur = validate_protocol_config(protocol, patch, options)
        else:
            cur.update(patch)

    if not is_protocol_enabled(protocol, cur):
        return {"protocol": protocol, "reachable": False, "error": "protocol_disabled"}

    collected = _collect_ha_ecosystem_data(hass, eco_cfg, include_entities=False)
    hints = collected["hints"][protocol]
    entries = collected["ha_entries"][protocol]
    dev_count = len(collected["proto_devices"][protocol])

    if protocol == "thread":
        url = _clean_url(cur.get("otbr_url") or hints.get("otbr_url"), ("http", "https"), "otbr_url")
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
        url = _clean_url(cur.get("z2m_url"), ("http", "https"), "z2m_url")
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
        target = _clean_host(hosts[0], "aqara host", allow_empty=False)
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
        url = _clean_url(
            cur.get("server_url") or hints.get("server_url"),
            ("ws", "wss", "http", "https"),
            "server_url",
        )
        if not url:
            return _probe_fallback("matter", entries, dev_count, "no_matter_server")
        parsed = urlsplit(url)
        host = _clean_host(parsed.hostname, "matter server_url", allow_empty=False)
        port = parsed.port or (443 if parsed.scheme.lower() in ("wss", "https") else 5580)
        return _probe_tcp_result("matter", f"{host}:{port}", dev_count, await _tcp_probe(host, port))

    if protocol in {"homekit", "ble"}:
        return _probe_fallback(protocol, entries, dev_count, f"no_{protocol}_detected", include_rtt=True)

    mqtt_host = _clean_host(cur.get("mqtt_host") or hints.get("mqtt_host"), "mqtt_host")
    raw_mp = cur.get("mqtt_port") if cur.get("mqtt_port") not in (None, "") else hints.get("mqtt_port", 1883)
    if isinstance(raw_mp, bool):
        raise ValueError("invalid mqtt_port")
    try:
        mqtt_port = int(raw_mp)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid mqtt_port") from exc
    if not (1 <= mqtt_port <= 65535):
        raise ValueError("invalid mqtt_port")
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


_ASCII_ALPHA_RE = re.compile(r"[A-Za-z]")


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
            has_ascii_st = bool(
                st_s and st_s.lower() not in ("unknown", "unavailable") and _ASCII_ALPHA_RE.search(st_s)
            )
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

    if not hero_updates:
        return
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
    from .._util import run_blocking

    await run_blocking(hass, _ensure, "is_esphome_enabled", "build_ecosystems_payload", "get_esphome_versions")
    haier_account: dict[str, Any] = {"logged_in": False}
    panasonic_account: dict[str, Any] = {"logged_in": False}
    matter_bridge: dict[str, Any] = {"enabled": False}
    if hass is not None:
        if entry is None and runtime is not None:
            entry = getattr(runtime, "entry", None)
        if entry is None:
            try:
                u_entries = hass.config_entries.async_entries("unihome")
                entry = u_entries[0] if u_entries else None
            except Exception:
                entry = None
        opts_map = options if isinstance(options, Mapping) else {}
        haier_opt = opts_map.get("haier") if isinstance(opts_map.get("haier"), Mapping) else {}
        eco_opt = opts_map.get("ecosystems") if isinstance(opts_map.get("ecosystems"), Mapping) else {}
        matter_opt = eco_opt.get("matter") if isinstance(eco_opt.get("matter"), Mapping) else {}
        hass_data = getattr(hass, "data", None)
        dom_data = hass_data.get("unihome") if isinstance(hass_data, Mapping) else None
        dom_map = dom_data if isinstance(dom_data, Mapping) else {}
        ce = getattr(hass, "config_entries", None)
        has_ha_haier = False
        has_ha_matter = False
        if ce is not None and callable(getattr(ce, "async_entries", None)):
            with contextlib.suppress(Exception):
                has_ha_haier = bool(ce.async_entries("haier"))
                has_ha_matter = bool(ce.async_entries("matter"))
        need_haier = entry is not None and (
            bool(haier_opt.get("devices"))
            or bool(haier_opt.get("enabled"))
            or has_ha_haier
            or "_haier_managers" in dom_map
            or "_haier_account" in dom_map
            or "haier_cloud_client" in dom_map
        )
        pana_opt = opts_map.get("panasonic") if isinstance(opts_map.get("panasonic"), Mapping) else {}
        need_panasonic = entry is not None and (
            bool(pana_opt.get("cloud_devices"))
            or bool(pana_opt.get("enabled"))
            or "_panasonic_managers" in dom_map
            or "_panasonic_account" in dom_map
            or "panasonic_cloud_session" in dom_map
        )
        need_matter = (
            bool(opts_map.get("matter_bridge"))
            or bool(matter_opt.get("enabled"))
            or has_ha_matter
            or "_matter_bridge_managers" in dom_map
            or "_matter_bridge" in dom_map
            or "matter_bridge_client_factory" in dom_map
        )
        try:
            def _load_mgrs() -> dict[str, Any]:
                out: dict[str, Any] = {}
                if need_haier:
                    from .haier_cloud import haier_manager
                    out["haier"] = haier_manager
                if need_panasonic:
                    from .panasonic_cloud import panasonic_manager
                    out["panasonic"] = panasonic_manager
                if need_matter:
                    from .matter_bridge import matter_bridge_manager
                    out["matter"] = matter_bridge_manager
                return out

            mgrs = await run_blocking(hass, _load_mgrs) if (need_haier or need_panasonic or need_matter) else {}
            coros = [mgrs[t](hass, entry).async_summary() if t == "matter" else mgrs[t](hass, entry).async_status() for t in mgrs]
            tags = list(mgrs)
            if coros:
                res_list = await asyncio.gather(*coros, return_exceptions=True)
                for tag, val in zip(tags, res_list, strict=True):
                    if isinstance(val, asyncio.CancelledError):
                        raise val
                    if isinstance(val, BaseException):
                        _LOG.debug("ecosystems %s summary failed: %s", tag, val, exc_info=val)
                        continue
                    if tag == "haier":
                        haier_account = val
                    elif tag == "panasonic":
                        panasonic_account = val
                    else:
                        matter_bridge = val
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOG.debug("ecosystems summary gather failed: %s", err, exc_info=err)

    if is_esphome_enabled(options):
        yaml_dir = str(((options or {}).get("esphome") or {}).get("yaml_dir") or "")
        yaml_specs, versions = await asyncio.gather(
            _scan_yaml_offload(hass, yaml_dir),
            get_esphome_versions(),
        )
    else:
        yaml_specs, versions = [], {}
    payload = build_ecosystems_payload(
        hass,
        esphome_manager,
        options,
        yaml_specs=yaml_specs,
        versions=versions,
        built_platforms=built_platforms,
        haier_account=haier_account,
        panasonic_account=panasonic_account,
        matter_bridge=matter_bridge,
        runtime=runtime,
    )
    video = getattr(runtime, "video", None)
    if video is not None:
        with contextlib.suppress(Exception):
            payload["video"] = await video.async_build_panel_summary()
    await _async_enrich_ha_translations(hass, payload)
    return payload
