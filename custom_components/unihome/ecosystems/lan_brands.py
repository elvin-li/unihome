"""Multi-brand native LAN direct discovery, HA import, probing, and option management."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from unihome.platforms._lan_common import ipv4_broadcast_addrs, norm_mac_colon

from .._util import norm_mac_hex, update_entry_options, valid_port
from ..core.redact import MASK

_MAX_SCAN_CACHE = 64

LAN_BRANDS: tuple[str, ...] = (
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
)
ALL_ECOSYSTEM_BRANDS: tuple[str, ...] = (*LAN_BRANDS, "aqara", "haier")

DEFAULT_PORTS: dict[str, int] = {
    "gree": 7000,
    "midea": 6444,
    "daikin": 80,
    "broadlink": 80,
    "tuya": 6668,
    "homeconnect": 443,
    "tplink": 9999,
    "shelly": 80,
    "yeelight": 55443,
    "wiz": 38899,
    "hue": 443,
    "aqara": 9898,
    "haier": 56800,
}

SECRET_DEVICE_FIELDS: frozenset[str] = frozenset({"key", "token", "local_key", "password", "psk", "iv", "code_verifier"})

_HA_DOMAIN_MAP: dict[str, str] = {
    "gree": "gree",
    "midea_ac_lan": "midea",
    "midea_ac": "midea",
    "daikin": "daikin",
    "broadlink": "broadlink",
    "tuya_local": "tuya",
    "localtuya": "tuya",
    "homeconnect_ws": "homeconnect",
    "homeconnect_local": "homeconnect",
    "tplink": "tplink",
    "kasa": "tplink",
    "tapo": "tplink",
    "shelly": "shelly",
    "yeelight": "yeelight",
    "wiz": "wiz",
    "hue": "hue",
    "aqara_gateway": "aqara",
    "xiaomi_aqara": "aqara",
    "haier": "haier",
}


def _opt_str(val: Any) -> str:
    return str(val or "").strip()


_valid_port = valid_port
_norm_mac_hex = norm_mac_hex


def _is_mdns_local_host(host: str) -> bool:
    return host.strip().lower().rstrip(".").endswith(".local")


def _strong_device_identity(brand: str, item: Mapping[str, Any]) -> tuple[str, str]:
    raw_uid = _opt_str(
        item.get("ha_id")
        or item.get("device_id")
        or item.get("did")
        or item.get("sid")
        or item.get("bridge_id")
    ).lower()
    mac_hex = _norm_mac_hex(item.get("mac"))
    uid_mac_hex = _norm_mac_hex(raw_uid) if (":" in raw_uid or "-" in raw_uid or len(raw_uid) == 12) else ""
    if uid_mac_hex and (not mac_hex or uid_mac_hex == mac_hex):
        mac_hex = mac_hex or uid_mac_hex
        if not _opt_str(item.get("ha_id")) and brand != "tuya":
            raw_uid = ""
    return raw_uid, mac_hex


def _same_brand_device(brand: str, a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    uid_a, mac_a = _strong_device_identity(brand, a)
    uid_b, mac_b = _strong_device_identity(brand, b)
    if uid_a and uid_b:
        return uid_a == uid_b
    if mac_a and mac_b:
        return mac_a == mac_b
    host_a = _opt_str(a.get("host") or a.get("ip")).lower()
    host_b = _opt_str(b.get("host") or b.get("ip")).lower()
    if brand != "tuya" and host_a and host_b and host_a == host_b:
        return True
    return False


def _device_match_key(brand: str, item: Mapping[str, Any]) -> tuple[str, str, str]:
    host = _opt_str(item.get("host") or item.get("ip")).lower()
    uid = _opt_str(item.get("ha_id") or item.get("device_id") or item.get("did") or item.get("sid")).lower()
    mac = norm_mac_colon(_opt_str(item.get("mac"))).lower()
    return (brand, host, uid or mac)


def _needs_key_for(brand: str, item: Mapping[str, Any]) -> str:
    """Return missing credential kind (``""`` if zero-key or key is already stored)."""
    if brand == "tuya":
        return "" if (item.get("has_local_key") or item.get("local_key")) else "local_key"
    if brand == "homeconnect":
        return "" if (item.get("has_key") or item.get("key") or item.get("psk")) else "psk"
    if brand == "hue":
        return "" if (item.get("has_key") or item.get("key") or item.get("api_key") or item.get("username")) else "app_key"
    if brand in ("tplink", "shelly"):
        needs_pw = bool(item.get("auth_required") or item.get("auth_en") or item.get("klap"))
        if needs_pw and not (item.get("has_password") or item.get("password")):
            return "password"
    if brand == "midea":
        ver = str(item.get("version") or "").strip()
        is_v3 = ver in ("3", "v3", "0x8370") or bool(item.get("is_v3"))
        if is_v3 and not (
            (item.get("has_token") or item.get("token"))
            and (item.get("has_key") or item.get("key"))
        ):
            return "token_key"
    return ""


async def async_discover_aqara_whois(
    timeout: float = 1.4,
    *,
    create_datagram_endpoint: Callable[..., Any] | None = None,
) -> list[dict[str, Any]]:
    """Actively probe local network for Aqara/Lumi gateways via UDP 4321 ``whois``."""
    found: dict[str, dict[str, Any]] = {}
    loop = asyncio.get_running_loop()
    endpoint_factory = create_datagram_endpoint or loop.create_datagram_endpoint

    class _WhoisProto(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: tuple[Any, ...]) -> None:
            try:
                msg = json.loads(data.decode("utf-8", errors="replace"))
            except Exception:
                return
            if not isinstance(msg, Mapping):
                return
            cmd = str(msg.get("cmd") or "").lower()
            if cmd not in ("iam", "report", "read_ack"):
                return
            ip = _opt_str(msg.get("ip")) or (str(addr[0]) if addr else "")
            if not ip:
                return
            sid = _opt_str(msg.get("sid"))
            model = _opt_str(msg.get("model"))
            key = sid or ip
            found[key] = {
                "brand": "aqara",
                "host": ip,
                "port": _valid_port(msg.get("port"), 9898),
                "mac": norm_mac_colon(sid) if len(sid) == 12 else "",
                "device_id": sid,
                "model": model,
                "proto_version": _opt_str(msg.get("proto_version")),
                "name": _opt_str(msg.get("name")) or model or f"Aqara Gateway ({ip})",
                "ready_zero_key": True,
                "needs_key": "",
                "source": "udp_whois",
            }

    transport = None
    try:
        transport, _ = await endpoint_factory(_WhoisProto, local_addr=("0.0.0.0", 0), allow_broadcast=True)
        payload = b'{"cmd":"whois"}'
        targets: list[str] = ["224.0.0.50"]
        for bcast in ipv4_broadcast_addrs():
            if bcast not in targets:
                targets.append(bcast)
        for target in targets:
            with contextlib.suppress(OSError):
                transport.sendto(payload, (target, 4321))
        await asyncio.sleep(max(0.05, float(timeout)))
    except OSError:
        return []
    finally:
        if transport is not None:
            transport.close()
    return sorted(
        found.values(),
        key=lambda d: (str(d.get("host") or ""), str(d.get("device_id") or "")),
    )


def _extract_ha_brand_raw(hass: Any) -> list[dict[str, Any]]:
    """Inspect in-memory HA config entries for LAN devices (server-side only)."""
    if hass is None or getattr(hass, "config_entries", None) is None:
        return []

    raw_records: list[dict[str, Any]] = []
    for domain, brand in _HA_DOMAIN_MAP.items():
        try:
            entries = hass.config_entries.async_entries(domain)
        except Exception:
            entries = ()
        for entry in entries:
            if getattr(entry, "source", None) == "ignore":
                continue
            data = dict(getattr(entry, "data", None) or {})
            opts = dict(getattr(entry, "options", None) or {})
            merged = {**data, **opts}
            entry_id = _opt_str(getattr(entry, "entry_id", ""))
            title = _opt_str(getattr(entry, "title", ""))

            # localtuya stores a mapping under data["devices"] or options["devices"]
            nested_devs = merged.get("devices")
            if domain == "localtuya" and isinstance(nested_devs, Mapping):
                for dev_id, cfg in nested_devs.items():
                    if not isinstance(cfg, Mapping):
                        continue
                    host = _opt_str(cfg.get("host") or cfg.get("ip_address"))
                    if not host:
                        continue
                    raw_records.append({
                        "brand": "tuya",
                        "entry_id": entry_id,
                        "ha_domain": domain,
                        "title": title,
                        "host": host,
                        "port": _valid_port(cfg.get("port"), 6668),
                        "device_id": _opt_str(cfg.get("device_id") or dev_id),
                        "local_key": _opt_str(cfg.get("local_key")),
                        "version": _opt_str(cfg.get("protocol_version") or cfg.get("version")) or "3.3",
                        "model": _opt_str(cfg.get("model") or cfg.get("product_name")),
                        "name": _opt_str(cfg.get("friendly_name") or cfg.get("name")) or title or host,
                    })
                continue

            host = _opt_str(
                merged.get("host")
                or merged.get("ip_address")
                or merged.get("ip")
            )
            if not host:
                continue
            raw_mac = _opt_str(merged.get("mac"))
            if not raw_mac:
                uid_hex = _norm_mac_hex(getattr(entry, "unique_id", ""))
                if uid_hex:
                    raw_mac = uid_hex
            rec: dict[str, Any] = {
                "brand": brand,
                "entry_id": entry_id,
                "ha_domain": domain,
                "title": title,
                "host": host,
                "port": _valid_port(merged.get("port"), DEFAULT_PORTS.get(brand, 80)),
                "mac": norm_mac_colon(raw_mac),
                "device_id": _opt_str(
                    merged.get("device_id") or merged.get("gwId") or merged.get("sid")
                ),
                "model": _opt_str(merged.get("model") or merged.get("type")),
                "name": _opt_str(merged.get("name") or merged.get("friendly_name")) or title or host,
                "version": _opt_str(merged.get("protocol_version") or merged.get("version")),
            }
            if brand == "midea":
                tok = _opt_str(merged.get("token"))
                key = _opt_str(merged.get("key"))
                if tok:
                    rec["token"] = tok
                if key:
                    rec["key"] = key
                if merged.get("protocol") is not None:
                    rec["version"] = _opt_str(merged.get("protocol"))
                if merged.get("type") not in (None, ""):
                    rec["device_type"] = merged.get("type")
            elif brand == "tuya":
                lk = _opt_str(merged.get("local_key") or merged.get("key"))
                if lk:
                    rec["local_key"] = lk
            elif brand == "broadlink" and merged.get("type") not in (None, ""):
                rec["devtype"] = merged.get("type")
            elif brand == "haier":
                key = _opt_str(merged.get("key"))
                if key:
                    rec["key"] = key
            elif brand == "daikin":
                key = _opt_str(merged.get("api_key") or merged.get("key"))
                uuid = _opt_str(merged.get("uuid"))
                if key:
                    rec["key"] = key
                if uuid:
                    rec["uuid"] = uuid
            elif brand == "hue":
                key = _opt_str(merged.get("api_key") or merged.get("username") or merged.get("key"))
                if key:
                    rec["key"] = key
                if "use_ssl" in merged:
                    rec["use_ssl"] = bool(merged.get("use_ssl"))
            elif brand in ("tplink", "shelly"):
                user = _opt_str(merged.get("username"))
                pw = _opt_str(merged.get("password"))
                if user:
                    rec["username"] = user
                if pw:
                    rec["password"] = pw
                if brand == "shelly" and merged.get("gen") not in (None, ""):
                    rec["gen"] = int(merged.get("gen"))
            elif brand == "homeconnect":
                psk = _opt_str(merged.get("psk") or merged.get("psk64") or merged.get("key"))
                iv = _opt_str(merged.get("aes_iv") or merged.get("iv") or merged.get("iv64"))
                info = merged.get("info") if isinstance(merged.get("info"), Mapping) else {}
                ha_id = _opt_str(merged.get("ha_id") or info.get("haId") or rec.get("device_id"))
                if psk:
                    rec["key"] = psk
                    rec["psk"] = psk
                if iv:
                    rec["iv"] = iv
                    rec["tls"] = False
                else:
                    rec["tls"] = bool(merged.get("tls", True))
                if ha_id:
                    rec["ha_id"] = ha_id
                    rec["device_id"] = ha_id
                if info.get("brand"):
                    rec["brand_name"] = _opt_str(info.get("brand"))
                if info.get("type"):
                    rec["appliance_type"] = _opt_str(info.get("type"))
                if info.get("vib"):
                    rec["vib"] = _opt_str(info.get("vib"))
            raw_records.append(rec)
    return raw_records


def _strip_device_secrets(item: Mapping[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in item.items() if k not in SECRET_DEVICE_FIELDS and k != "features"}
    if isinstance(item.get("features"), Mapping) and item.get("features"):
        out["features_count"] = len(item["features"])
    if item.get("key") or item.get("psk"):
        out["has_key"] = True
    elif "has_key" not in out:
        out["has_key"] = False
    if item.get("iv"):
        out["has_iv"] = True
    if item.get("token"):
        out["has_token"] = True
    elif "has_token" not in out:
        out["has_token"] = False
    if item.get("local_key"):
        out["has_local_key"] = True
    elif "has_local_key" not in out:
        out["has_local_key"] = False
    if item.get("password"):
        out["has_password"] = True
    elif "has_password" not in out:
        out["has_password"] = False
    return out


def extract_ha_brand_hints(hass: Any) -> list[dict[str, Any]]:
    """Return redacted HA config entry hints for supported LAN brands (zero secrets)."""
    hints: list[dict[str, Any]] = []
    for raw in _extract_ha_brand_raw(hass):
        item = _strip_device_secrets(raw)
        has_creds = bool(item.get("has_key") or item.get("has_token") or item.get("has_local_key"))
        brand = str(item.get("brand") or "")
        item["has_credentials"] = has_creds
        item["needs_key"] = _needs_key_for(brand, item)
        item["ready_zero_key"] = not item["needs_key"]
        hints.append(item)
    return hints


def redact_lan_brand_options(brand: str, raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return a single brand's config with all device secret keys stripped."""
    cfg = raw if isinstance(raw, Mapping) else {}
    default_port = DEFAULT_PORTS.get(brand, 80)
    devs_out: list[dict[str, Any]] = []
    raw_devs = cfg.get("devices")
    if isinstance(raw_devs, Sequence) and not isinstance(raw_devs, (str, bytes)):
        for d in dedup_stored_brand_devices(brand, [x for x in raw_devs if isinstance(x, Mapping)]):
            item = _strip_device_secrets(d)
            item["brand"] = brand
            item["host"] = _opt_str(d.get("host"))
            item["port"] = _valid_port(d.get("port"), default_port)
            item["enabled"] = bool(d.get("enabled", True))
            devs_out.append(item)
    return {
        "enabled": bool(cfg.get("enabled", False)),
        "devices": devs_out,
    }


def _transport_brand_stats(runtime: Any) -> dict[str, dict[str, int]]:
    stats: dict[str, dict[str, int]] = {}
    stack = getattr(runtime, "stack", None) if runtime is not None else None
    transports = getattr(stack, "transports", None)
    t_iter = transports.values() if isinstance(transports, Mapping) else (transports or ())
    brand_map = {
        "GreeTransport": "gree",
        "MideaTransport": "midea",
        "DaikinTransport": "daikin",
        "BroadlinkTransport": "broadlink",
        "TuyaTransport": "tuya",
        "HomeConnectTransport": "homeconnect",
        "TpLinkTransport": "tplink",
        "ShellyTransport": "shelly",
        "YeelightTransport": "yeelight",
        "WizTransport": "wiz",
        "HueTransport": "hue",
        "HaierLanTransport": "haier",
        "AqaraLanTransport": "aqara",
    }
    for tr in t_iter:
        brand = brand_map.get(type(tr).__name__, "")
        if not brand:
            continue
        row = stats.setdefault(brand, {"transports": 0, "online": 0})
        row["transports"] += 1
        health = getattr(tr, "health", None)
        if getattr(tr, "connected", False) or getattr(health, "online", False) or getattr(health, "ok", False):
            row["online"] += 1
    return stats


def _configured_brand_index(
    options: Mapping[str, Any] | None,
    runtime: Any = None,
) -> tuple[set[tuple[str, str, str]], set[tuple[str, str]], set[str], set[str]]:
    opts = options if isinstance(options, Mapping) else {}
    configured_keys: set[tuple[str, str, str]] = set()
    configured_hosts: set[tuple[str, str]] = set()
    configured_macs: set[str] = set()
    any_hosts: set[str] = set()

    def _add_mac(raw: Any) -> None:
        m = _norm_mac_hex(raw)
        if m:
            configured_macs.add(m)

    for b in ALL_ECOSYSTEM_BRANDS:
        bcfg = opts.get(b)
        if isinstance(bcfg, Mapping):
            for dev in bcfg.get("devices") or ():
                if not isinstance(dev, Mapping):
                    continue
                _add_mac(dev.get("mac"))
                host = _opt_str(dev.get("host")).lower()
                uid, _ = _strong_device_identity(b, dev)
                if uid:
                    configured_keys.add((b, "", uid))
                if host:
                    configured_keys.add(_device_match_key(b, dev))
                    configured_hosts.add((b, host))
                    any_hosts.add(host)
    for aq_hub in opts.get("aqara_hubs") or ():
        if isinstance(aq_hub, Mapping):
            _add_mac(aq_hub.get("mac"))
            host = _opt_str(aq_hub.get("host")).lower()
            if host:
                configured_hosts.add(("aqara", host))
                any_hosts.add(host)
    aq_cfg = opts.get("aqara")
    if isinstance(aq_cfg, Mapping):
        for host_raw in aq_cfg.get("hosts") or ():
            host = _opt_str(host_raw).lower()
            if host:
                configured_hosts.add(("aqara", host))
                any_hosts.add(host)
    vid_cfg = opts.get("video")
    if isinstance(vid_cfg, Mapping):
        raw_sources = vid_cfg.get("sources")
        src_iter = raw_sources.values() if isinstance(raw_sources, Mapping) else (raw_sources or ())
        for src in src_iter:
            if not isinstance(src, Mapping):
                continue
            _add_mac(src.get("mac"))
            host = _opt_str(src.get("host")).lower()
            if host:
                any_hosts.add(host)
                kind = _opt_str(src.get("kind")).lower()
                model = _opt_str(src.get("model")).lower()
                if kind in ("g2h_ram", "aqara_rtsp") or "aqara" in model or "g2h" in model:
                    configured_hosts.add(("aqara", host))
                if kind == "tapo" or "tapo" in model or "tplink" in model:
                    configured_hosts.add(("tplink", host))
    for root_rec in opts.get("roots") or ():
        if isinstance(root_rec, Mapping):
            _add_mac(root_rec.get("mac"))
            host = _opt_str(root_rec.get("host")).lower()
            if host:
                any_hosts.add(host)
    if runtime is not None:
        excluded = getattr(runtime, "excluded", ()) or ()
        hub_devs = getattr(getattr(runtime, "hub", None), "devices", None)
        if isinstance(hub_devs, Mapping):
            for did, dev in hub_devs.items():
                if did in excluded:
                    continue
                _add_mac(getattr(dev, "mac", None))
                ip = _opt_str(getattr(dev, "ip", None)).lower()
                if ip:
                    any_hosts.add(ip)
    return configured_keys, configured_hosts, configured_macs, any_hosts


def _is_row_configured(
    item: Mapping[str, Any],
    configured_keys: set[tuple[str, str, str]],
    configured_hosts: set[tuple[str, str]],
    configured_macs: set[str],
    any_hosts: set[str],
) -> bool:
    brand = str(item.get("brand") or "")
    mkey = _device_match_key(brand, item)
    uid, _ = _strong_device_identity(brand, item)
    host = _opt_str(item.get("host")).lower()
    mac = _norm_mac_hex(item.get("mac"))
    return bool(
        mkey in configured_keys
        or (uid and (brand, "", uid) in configured_keys)
        or (host and (brand, host) in configured_hosts)
        or (mac and mac in configured_macs)
        or (brand == "aqara" and host and host in any_hosts)
    )


def _hint_by_host_map(ha_hints: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str], Mapping[str, Any]]:
    return {
        (str(h.get("brand") or ""), _opt_str(h.get("host")).lower()): h
        for h in ha_hints
        if h.get("host")
    }


def _annotate_discovered_rows(
    rows: Sequence[Mapping[str, Any]],
    options: Mapping[str, Any] | None,
    ha_hints: Sequence[Mapping[str, Any]],
    *,
    runtime: Any = None,
    configured_index: tuple[set[tuple[str, str, str]], set[tuple[str, str]], set[str], set[str]] | None = None,
) -> list[dict[str, Any]]:
    configured_keys, configured_hosts, configured_macs, any_hosts = (
        configured_index if configured_index is not None else _configured_brand_index(options, runtime)
    )
    hint_by_host = _hint_by_host_map(ha_hints)
    out: list[dict[str, Any]] = []
    for item in rows:
        row = dict(item)
        brand = str(row.get("brand") or "")
        hk = (brand, _opt_str(row.get("host")).lower())
        row["configured"] = _is_row_configured(
            row, configured_keys, configured_hosts, configured_macs, any_hosts
        )
        hint = hint_by_host.get(hk)
        if hint:
            row["ha_importable"] = True
            if hint.get("has_credentials"):
                row["ha_has_credentials"] = True
            else:
                row.pop("ha_has_credentials", None)
        else:
            row.pop("ha_importable", None)
            row.pop("ha_has_credentials", None)
        out.append(row)
    return out


def build_lan_brands_summary(
    hass: Any,
    options: Mapping[str, Any] | None,
    runtime: Any = None,
) -> dict[str, Any]:
    """Build the redacted multi-brand LAN direct summary for the Ecosystems panel."""
    opts = options if isinstance(options, Mapping) else {}
    tstats = _transport_brand_stats(runtime)
    brands_out: dict[str, Any] = {}
    total_configured = 0
    total_online = 0
    for brand in LAN_BRANDS:
        red = redact_lan_brand_options(brand, opts.get(brand))
        st = tstats.get(brand, {"transports": 0, "online": 0})
        red["transport_count"] = st["transports"]
        red["online_count"] = st["online"]
        brands_out[brand] = red
        total_configured += len(red["devices"])
        total_online += st["online"]

    cached_scan = getattr(runtime, "_lan_scan_cache", None) if runtime is not None else None
    cfg_index = _configured_brand_index(opts, runtime)
    configured_keys, configured_hosts, configured_macs, any_hosts = cfg_index
    raw_ha_hints = extract_ha_brand_hints(hass)
    ha_hints = [
        h
        for h in raw_ha_hints
        if h.get("brand") in (*LAN_BRANDS, "haier")
        and not _is_row_configured(h, configured_keys, configured_hosts, configured_macs, any_hosts)
    ]
    discovered = (
        [
            r
            for r in _annotate_discovered_rows(
                cached_scan, opts, raw_ha_hints, runtime=runtime, configured_index=cfg_index
            )
            if not r.get("configured") and r.get("brand") in LAN_BRANDS
        ]
        if isinstance(cached_scan, list)
        else []
    )
    return {
        "brands": brands_out,
        "ha_hints": ha_hints,
        "discovered": discovered,
        "total_configured": total_configured,
        "total_online": total_online,
    }


def _discovery_row(
    brand: str,
    host: str,
    port: Any,
    default_port: int,
    *,
    mac: str = "",
    device_id: str = "",
    name: str = "",
    model: str = "",
    ready_zero_key: bool = True,
    needs_key: str = "",
    source: str = "lan_discovery",
    **extra: Any,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "brand": brand,
        "host": host,
        "port": _valid_port(port, default_port),
        "mac": mac,
        "device_id": device_id,
        "name": name,
        "model": model,
        "ready_zero_key": ready_zero_key,
        "needs_key": needs_key,
        "source": source,
    }
    row.update(extra)
    return row


def _normalize_gree_discovery(item: Any) -> dict[str, Any]:
    host = _opt_str(getattr(item, "host", ""))
    raw_mac = _opt_str(getattr(item, "mac", ""))
    mid = _opt_str(getattr(item, "mid", ""))
    return _discovery_row(
        "gree",
        host,
        getattr(item, "port", 7000),
        7000,
        mac=norm_mac_colon(raw_mac),
        device_id=raw_mac,
        name=_opt_str(getattr(item, "name", "")) or f"Gree ({host})",
        model=_opt_str(getattr(item, "model", "")) or mid,
        version=f"v{getattr(item, 'cipher_version', 1)}",
        mid=mid,
        sub_cnt=int(getattr(item, "sub_cnt", 0) or 0),
    )


def _normalize_midea_discovery(item: Mapping[str, Any]) -> dict[str, Any]:
    ver = int(item.get("version") or 2)
    is_v3 = ver >= 3
    dtype = item.get("device_type") or item.get("type") or 0xAC
    model = f"midea.cc.{dtype}" if str(dtype) in ("204", "0xcc", "0xCC") else f"midea.ac.{dtype}"
    host = _opt_str(item.get("host"))
    return _discovery_row(
        "midea",
        host,
        item.get("port"),
        6444,
        mac=norm_mac_colon(_opt_str(item.get("mac"))),
        device_id=_opt_str(item.get("device_id") or item.get("id")),
        name=_opt_str(item.get("name")) or f"Midea ({host})",
        model=model,
        version=str(ver),
        device_type=dtype,
        sn=_opt_str(item.get("sn")),
        ssid=_opt_str(item.get("ssid")),
        ready_zero_key=not is_v3,
        needs_key="token_key" if is_v3 else "",
    )


def _normalize_daikin_discovery(item: Any) -> dict[str, Any]:
    host = _opt_str(getattr(item, "host", ""))
    raw_mac = _opt_str(getattr(item, "mac", ""))
    return _discovery_row(
        "daikin",
        host,
        getattr(item, "port", 80),
        80,
        mac=norm_mac_colon(raw_mac),
        device_id=raw_mac or host,
        name=_opt_str(getattr(item, "name", "")) or f"Daikin ({host})",
        model=_opt_str(getattr(item, "variant", "")) or "daikin",
        use_ssl=bool(getattr(item, "use_ssl", False)),
    )


def _normalize_broadlink_discovery(item: Any) -> dict[str, Any]:
    host = _opt_str(getattr(item, "host", ""))
    raw_mac = _opt_str(getattr(item, "mac", ""))
    devtype = int(getattr(item, "devtype", 0x4E2A) or 0x4E2A)
    return _discovery_row(
        "broadlink",
        host,
        getattr(item, "port", 80),
        80,
        mac=norm_mac_colon(raw_mac),
        device_id=raw_mac or host,
        name=_opt_str(getattr(item, "name", "")) or f"Broadlink/AUX ({host})",
        model=_opt_str(getattr(item, "model", "")) or f"0x{devtype:04X}",
        devtype=devtype,
    )


def _normalize_tuya_discovery(item: Any) -> dict[str, Any]:
    host = _opt_str(getattr(item, "host", ""))
    gw_id = _opt_str(getattr(item, "gw_id", ""))
    pk = _opt_str(getattr(item, "product_key", ""))
    return _discovery_row(
        "tuya",
        host,
        getattr(item, "port", 6668),
        6668,
        device_id=gw_id,
        name=_opt_str(getattr(item, "name", "")) or f"Tuya ({gw_id or host})",
        model=pk or "tuya.switch.lan",
        product_key=pk,
        version=_opt_str(getattr(item, "version", "")) or "3.3",
        ready_zero_key=False,
        needs_key="local_key",
    )


def _normalize_homeconnect_discovery(item: Any) -> dict[str, Any]:
    host = _opt_str(getattr(item, "host", ""))
    ha_id = _opt_str(getattr(item, "ha_id", ""))
    mac = norm_mac_colon(_opt_str(getattr(item, "mac", "")))
    vib = _opt_str(getattr(item, "vib", ""))
    brand_nm = _opt_str(getattr(item, "brand", "")) or "Bosch"
    app_type = _opt_str(getattr(item, "appliance_type", "")) or "Appliance"
    tls = bool(getattr(item, "tls", True))
    dflt_port = 443 if tls else 80
    return _discovery_row(
        "homeconnect",
        host,
        getattr(item, "port", dflt_port),
        dflt_port,
        mac=mac,
        device_id=ha_id or mac,
        name=_opt_str(getattr(item, "name", "")) or f"{brand_nm} {vib or app_type} ({host})",
        model=vib or app_type,
        ha_id=ha_id,
        brand_name=brand_nm,
        appliance_type=app_type,
        vib=vib,
        tls=tls,
        version="TLS-PSK" if tls else "AES",
        ready_zero_key=False,
        needs_key="psk",
        source="mdns",
    )


def _normalize_tplink_discovery(item: Any) -> dict[str, Any]:
    host = _opt_str(getattr(item, "host", ""))
    mac = norm_mac_colon(_opt_str(getattr(item, "mac", "")))
    proto = _opt_str(getattr(item, "protocol", ""))
    klap = "klap" in proto.lower()
    return _discovery_row(
        "tplink",
        host,
        getattr(item, "port", 9999),
        9999,
        mac=mac,
        device_id=_opt_str(getattr(item, "device_id", "")) or mac,
        name=_opt_str(getattr(item, "name", "")) or f"TP-Link ({host})",
        model=_opt_str(getattr(item, "model", "")) or "Kasa/Tapo",
        protocol=proto,
        ready_zero_key=not klap,
        needs_key="password" if klap else "",
        source="udp_9999",
    )


def _normalize_shelly_discovery(item: Any) -> dict[str, Any]:
    host = _opt_str(getattr(item, "host", ""))
    mac = norm_mac_colon(_opt_str(getattr(item, "mac", "")))
    auth_en = bool(getattr(item, "auth_en", False))
    gen = int(getattr(item, "gen", 0) or 0)
    return _discovery_row(
        "shelly",
        host,
        getattr(item, "port", 80),
        80,
        mac=mac,
        device_id=_opt_str(getattr(item, "device_id", "")) or mac,
        name=_opt_str(getattr(item, "name", "")) or f"Shelly ({host})",
        model=_opt_str(getattr(item, "model", "")) or _opt_str(getattr(item, "app", "")) or "Shelly",
        version=f"gen{gen}" if gen else "",
        gen=gen,
        auth_en=auth_en,
        ready_zero_key=not auth_en,
        needs_key="password" if auth_en else "",
        source="mdns",
    )


def _normalize_yeelight_discovery(item: Any) -> dict[str, Any]:
    host = _opt_str(getattr(item, "host", ""))
    mac = norm_mac_colon(_opt_str(getattr(item, "mac", "")))
    return _discovery_row(
        "yeelight",
        host,
        getattr(item, "port", 55443),
        55443,
        mac=mac,
        device_id=_opt_str(getattr(item, "device_id", "")) or mac,
        name=_opt_str(getattr(item, "name", "")) or f"Yeelight ({host})",
        model=_opt_str(getattr(item, "model", "")) or "yeelink.light",
        version=_opt_str(getattr(item, "fw_ver", "")),
        source="ssdp",
    )


def _normalize_wiz_discovery(item: Any) -> dict[str, Any]:
    host = _opt_str(getattr(item, "host", ""))
    mac = norm_mac_colon(_opt_str(getattr(item, "mac", "")))
    mod_name = _opt_str(getattr(item, "module_name", ""))
    return _discovery_row(
        "wiz",
        host,
        getattr(item, "port", 38899),
        38899,
        mac=mac,
        device_id=mac or host,
        name=mod_name or f"WiZ ({host})",
        model=_opt_str(getattr(item, "model", "")) or mod_name or "WiZ",
        version=_opt_str(getattr(item, "fw_version", "")),
        source="udp_38899",
    )


def _normalize_hue_discovery(item: Any) -> dict[str, Any]:
    host = _opt_str(getattr(item, "host", ""))
    mac = norm_mac_colon(_opt_str(getattr(item, "mac", "")))
    bid = _opt_str(getattr(item, "bridge_id", ""))
    return _discovery_row(
        "hue",
        host,
        getattr(item, "port", 443),
        443,
        mac=mac,
        bridge_id=bid,
        device_id=bid or mac,
        name=_opt_str(getattr(item, "name", "")) or f"Philips Hue ({host})",
        model=_opt_str(getattr(item, "model_id", "")) or "BSB002",
        use_ssl=bool(getattr(item, "use_ssl", True)),
        ready_zero_key=False,
        needs_key="app_key",
        source="mdns",
    )


async def async_scan_lan_brands(
    hass: Any,
    options: Mapping[str, Any] | None = None,
    *,
    brands: Sequence[str] | None = None,
    timeout: float = 1.6,
    discoverers: Mapping[str, Callable[[], Any]] | None = None,
) -> dict[str, Any]:
    """Concurrently discover LAN devices across supported ecosystems without raising."""
    t0 = time.monotonic()
    target_brands = tuple(
        b
        for b in (
            brands
            or (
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
                "aqara",
            )
        )
    )

    from unihome.platforms.broadlink import async_discover_broadlink
    from unihome.platforms.daikin import async_discover_daikin
    from unihome.platforms.gree import async_discover_gree
    from unihome.platforms.homeconnect import async_discover_homeconnect
    from unihome.platforms.hue import async_discover_hue
    from unihome.platforms.midea import async_discover_midea
    from unihome.platforms.shelly import async_discover_shelly
    from unihome.platforms.tplink import async_discover_tplink
    from unihome.platforms.tuya import async_discover_tuya
    from unihome.platforms.wiz import async_discover_wiz
    from unihome.platforms.yeelight import async_discover_yeelight

    default_calls: dict[str, Callable[[], Any]] = {
        "gree": lambda: async_discover_gree(timeout=timeout),
        "midea": lambda: async_discover_midea(timeout=timeout),
        "daikin": lambda: async_discover_daikin(timeout=min(timeout, 1.5)),
        "broadlink": lambda: async_discover_broadlink(timeout=timeout),
        "tuya": lambda: async_discover_tuya(timeout=timeout),
        "homeconnect": lambda: async_discover_homeconnect(timeout=min(timeout, 1.5)),
        "tplink": lambda: async_discover_tplink(timeout=min(timeout, 1.5)),
        "shelly": lambda: async_discover_shelly(timeout=min(timeout, 1.5)),
        "yeelight": lambda: async_discover_yeelight(timeout=min(timeout, 1.5)),
        "wiz": lambda: async_discover_wiz(timeout=min(timeout, 1.4)),
        "hue": lambda: async_discover_hue(timeout=min(timeout, 1.5)),
        "aqara": lambda: async_discover_aqara_whois(timeout=min(timeout, 1.4)),
    }
    if discoverers:
        default_calls.update(discoverers)

    ordered = [b for b in target_brands if b in default_calls]
    results = await asyncio.gather(*(default_calls[b]() for b in ordered), return_exceptions=True)

    normalizers: dict[str, Callable[[Any], dict[str, Any]]] = {
        "gree": _normalize_gree_discovery,
        "midea": _normalize_midea_discovery,
        "daikin": _normalize_daikin_discovery,
        "broadlink": _normalize_broadlink_discovery,
        "tuya": _normalize_tuya_discovery,
        "homeconnect": _normalize_homeconnect_discovery,
        "tplink": _normalize_tplink_discovery,
        "shelly": _normalize_shelly_discovery,
        "yeelight": _normalize_yeelight_discovery,
        "wiz": _normalize_wiz_discovery,
        "hue": _normalize_hue_discovery,
        "aqara": lambda d: dict(d) if isinstance(d, Mapping) else {},
    }

    opts = options if isinstance(options, Mapping) else {}
    configured_keys, configured_hosts, configured_macs, any_hosts = _configured_brand_index(opts)
    ha_hints = extract_ha_brand_hints(hass)
    hint_by_host = _hint_by_host_map(ha_hints)

    discovered: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    errors: dict[str, str] = {}

    for brand, res in zip(ordered, results, strict=True):
        if isinstance(res, BaseException):
            errors[brand] = str(res) or type(res).__name__
            continue
        norm_fn = normalizers[brand]
        for raw_item in res or ():
            row = norm_fn(raw_item)
            if not row or not row.get("host"):
                continue
            mkey = _device_match_key(brand, row)
            if mkey in seen:
                continue
            seen.add(mkey)
            hk = (brand, _opt_str(row.get("host")).lower())
            row["configured"] = _is_row_configured(
                row, configured_keys, configured_hosts, configured_macs, any_hosts
            )
            hint = hint_by_host.get(hk)
            if hint:
                row["ha_importable"] = True
                if hint.get("has_credentials"):
                    row["ha_has_credentials"] = True
            discovered.append(_strip_device_secrets(row))

    discovered.sort(
        key=lambda r: (
            str(r.get("brand") or ""),
            str(r.get("host") or ""),
            str(r.get("device_id") or r.get("mac") or ""),
        )
    )

    return {
        "discovered": discovered,
        "ha_hints": ha_hints,
        "errors": errors,
        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
    }


def _find_existing_device(
    devices: Sequence[Mapping[str, Any]],
    brand: str,
    cfg: Mapping[str, Any],
) -> Mapping[str, Any] | None:
    for dev in devices:
        if _same_brand_device(brand, dev, cfg):
            return dev
    return None


def _resolve_secret(new_val: Any, old_val: Any) -> str:
    s = _opt_str(new_val)
    if not s or s == MASK:
        return _opt_str(old_val)
    return s


def _build_stored_device(
    brand: str,
    cfg: Mapping[str, Any],
    existing: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    prev = existing or {}
    cfg_host = _opt_str(cfg.get("host"))
    prev_host = _opt_str(prev.get("host"))
    if cfg_host and prev_host and _is_mdns_local_host(cfg_host) and not _is_mdns_local_host(prev_host):
        host = prev_host
    else:
        host = cfg_host or prev_host
    if not host:
        raise ValueError("host is required")
    port = _valid_port(cfg.get("port") or prev.get("port"), DEFAULT_PORTS.get(brand, 80))
    rec: dict[str, Any] = {
        "host": host,
        "port": port,
        "enabled": bool(cfg.get("enabled", prev.get("enabled", True))),
    }
    for k in ("name", "model", "device_id", "version", "mid", "sn", "ssid", "uuid", "product_key", "variant"):
        val = _opt_str(cfg.get(k) or prev.get(k))
        if val:
            rec[k] = val
    mac = norm_mac_colon(_opt_str(cfg.get("mac") or prev.get("mac")))
    if mac:
        rec["mac"] = mac
    if brand == "midea":
        tok = _resolve_secret(cfg.get("token"), prev.get("token"))
        key = _resolve_secret(cfg.get("key"), prev.get("key"))
        if tok:
            rec["token"] = tok
        if key:
            rec["key"] = key
        dtype = cfg.get("device_type", prev.get("device_type"))
        if dtype not in (None, ""):
            rec["device_type"] = dtype
        if "is_fe" in cfg or "is_fe" in prev:
            rec["is_fe"] = bool(cfg.get("is_fe", prev.get("is_fe", False)))
    elif brand == "gree":
        key = _resolve_secret(cfg.get("key"), prev.get("key"))
        if key:
            rec["key"] = key
        cv = cfg.get("cipher_version", prev.get("cipher_version"))
        if cv not in (None, ""):
            rec["cipher_version"] = int(cv)
    elif brand == "daikin":
        key = _resolve_secret(cfg.get("key"), prev.get("key"))
        if key:
            rec["key"] = key
        if "use_ssl" in cfg or "use_ssl" in prev:
            rec["use_ssl"] = bool(cfg.get("use_ssl", prev.get("use_ssl", False)))
    elif brand == "broadlink":
        dt = cfg.get("devtype", prev.get("devtype"))
        if dt not in (None, ""):
            rec["devtype"] = dt
    elif brand == "tuya":
        dev_id = _opt_str(cfg.get("device_id") or cfg.get("gw_id") or prev.get("device_id"))
        local_key = _resolve_secret(cfg.get("local_key") or cfg.get("key"), prev.get("local_key"))
        if not dev_id:
            raise ValueError("device_id is required for tuya")
        if not local_key:
            raise ValueError("local_key is required for tuya")
        rec["device_id"] = dev_id
        rec["local_key"] = local_key
        rec["version"] = _opt_str(cfg.get("version") or prev.get("version")) or "3.3"
        rec["model"] = _opt_str(cfg.get("model") or prev.get("model")) or "tuya.switch.lan"
    elif brand == "homeconnect":
        psk = _resolve_secret(cfg.get("psk") or cfg.get("key"), prev.get("psk") or prev.get("key"))
        if not psk:
            raise ValueError("Home Connect PSK/key is required")
        iv = _resolve_secret(cfg.get("iv"), prev.get("iv"))
        tls = bool(cfg.get("tls", prev.get("tls", not bool(iv))))
        rec["key"] = psk
        rec["psk"] = psk
        rec["tls"] = tls
        if iv:
            rec["iv"] = iv
        rec["port"] = _valid_port(cfg.get("port") or prev.get("port"), 443 if tls and not iv else 80)
        for hk in ("ha_id", "brand_name", "appliance_type", "vib"):
            hv = _opt_str(cfg.get(hk) or prev.get(hk))
            if hv:
                rec[hk] = hv
        if rec.get("ha_id") and not rec.get("device_id"):
            rec["device_id"] = rec["ha_id"]
        feats = cfg.get("features") if isinstance(cfg.get("features"), Mapping) else prev.get("features")
        if isinstance(feats, Mapping) and feats:
            rec["features"] = dict(feats)
    elif brand in ("tplink", "shelly"):
        user = _opt_str(cfg.get("username") or prev.get("username"))
        pw = _resolve_secret(cfg.get("password"), prev.get("password"))
        if user:
            rec["username"] = user
        if pw:
            rec["password"] = pw
        if brand == "tplink":
            proto = _opt_str(cfg.get("protocol") or prev.get("protocol"))
            if proto:
                rec["protocol"] = proto
        else:
            gen = cfg.get("gen", prev.get("gen"))
            if gen not in (None, ""):
                rec["gen"] = int(gen)
    elif brand == "hue":
        key = _resolve_secret(cfg.get("key") or cfg.get("api_key") or cfg.get("username"), prev.get("key"))
        if not key:
            raise ValueError("Hue application key is required (pair bridge first)")
        rec["key"] = key
        bid = _opt_str(cfg.get("bridge_id") or prev.get("bridge_id"))
        if bid:
            rec["bridge_id"] = bid
        if "use_ssl" in cfg or "use_ssl" in prev:
            rec["use_ssl"] = bool(cfg.get("use_ssl", prev.get("use_ssl", True)))
    return rec


def _cfg_int(cfg: Mapping[str, Any], prev: Mapping[str, Any], key: str, default: int) -> int:
    raw = cfg.get(key, prev.get(key, default))
    if isinstance(raw, str):
        try:
            return int(raw, 0) if raw else default
        except ValueError:
            return default
    return int(raw or default)


async def _probe_single_brand_device(
    brand: str,
    cfg: Mapping[str, Any],
    stored: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    prev = stored or {}
    host = _opt_str(cfg.get("host") or prev.get("host"))
    if not host:
        raise ValueError("host is required")
    port = _valid_port(cfg.get("port") or prev.get("port"), DEFAULT_PORTS.get(brand, 80))

    if brand in ("gree", "yeelight", "wiz"):
        if brand == "gree":
            from unihome.platforms.gree import probe_gree_lan as _probe_fn
        elif brand == "yeelight":
            from unihome.platforms.yeelight import probe_yeelight_lan as _probe_fn
        else:
            from unihome.platforms.wiz import probe_wiz_lan as _probe_fn
        res = await _probe_fn(host=host, port=port, timeout=2.5)
    elif brand == "midea":
        from unihome.platforms.midea import probe_midea_lan

        res = await probe_midea_lan(
            host=host,
            port=port,
            device_id=_cfg_int(cfg, prev, "device_id", 0),
            token=_resolve_secret(cfg.get("token"), prev.get("token")),
            key=_resolve_secret(cfg.get("key"), prev.get("key")),
            device_type=_cfg_int(cfg, prev, "device_type", 0xAC),
            timeout=2.5,
        )
    elif brand == "daikin":
        from unihome.platforms.daikin import probe_daikin_lan

        res = await probe_daikin_lan(
            host=host,
            port=port,
            timeout=2.5,
            uuid=_opt_str(cfg.get("uuid") or prev.get("uuid")),
            key=_resolve_secret(cfg.get("key"), prev.get("key")),
            use_ssl=bool(cfg.get("use_ssl", prev.get("use_ssl", False))),
            variant=_opt_str(cfg.get("variant") or cfg.get("model") or prev.get("variant")) or None,
        )
    elif brand == "broadlink":
        from unihome.platforms.broadlink import probe_broadlink_lan

        res = await probe_broadlink_lan(
            host=host,
            port=port,
            mac=_opt_str(cfg.get("mac") or prev.get("mac")),
            devtype=_cfg_int(cfg, prev, "devtype", 0x4E2A),
            timeout=2.5,
        )
    elif brand == "tuya":
        from unihome.platforms.tuya import probe_tuya_lan

        dev_id = _opt_str(cfg.get("device_id") or prev.get("device_id"))
        local_key = _resolve_secret(cfg.get("local_key") or cfg.get("key"), prev.get("local_key"))
        if not dev_id or not local_key:
            raise ValueError("device_id and local_key are required for tuya probe")
        res = await probe_tuya_lan(
            host=host,
            device_id=dev_id,
            local_key=local_key,
            version=_opt_str(cfg.get("version") or prev.get("version")) or "3.3",
            port=port,
            timeout=2.5,
        )
    elif brand == "homeconnect":
        from unihome.platforms.homeconnect import probe_homeconnect_lan

        psk = _resolve_secret(cfg.get("psk") or cfg.get("key"), prev.get("psk") or prev.get("key"))
        iv = _resolve_secret(cfg.get("iv"), prev.get("iv"))
        tls = bool(cfg.get("tls", prev.get("tls", not bool(iv))))
        res = await probe_homeconnect_lan(host=host, port=port, psk=psk, iv=iv, tls=tls, timeout=2.5)
    elif brand == "tplink":
        from unihome.platforms.tplink import probe_tplink_lan

        res = await probe_tplink_lan(
            host=host,
            port=port,
            username=_opt_str(cfg.get("username") or prev.get("username")),
            password=_resolve_secret(cfg.get("password"), prev.get("password")),
            protocol=_opt_str(cfg.get("protocol") or prev.get("protocol")),
            timeout=2.5,
        )
    elif brand == "shelly":
        from unihome.platforms.shelly import probe_shelly_lan

        res = await probe_shelly_lan(
            host=host,
            port=port,
            username=_opt_str(cfg.get("username") or prev.get("username")) or "admin",
            password=_resolve_secret(cfg.get("password"), prev.get("password")),
            timeout=2.5,
        )
    elif brand == "hue":
        from unihome.platforms.hue import probe_hue_lan

        res = await probe_hue_lan(
            host=host,
            port=port,
            key=_resolve_secret(cfg.get("key") or cfg.get("api_key") or cfg.get("username"), prev.get("key")),
            timeout=2.5,
            use_ssl=cfg.get("use_ssl", prev.get("use_ssl")),
        )
    elif brand == "haier":
        from unihome.platforms.haier import probe_haier_lan

        res = await probe_haier_lan(
            host=host,
            port=port,
            mac=_opt_str(cfg.get("mac") or prev.get("mac")),
            key=_resolve_secret(cfg.get("key"), prev.get("key")),
            model=_opt_str(cfg.get("model") or prev.get("model")) or "LHPA200-1.0HU1",
        )
    elif brand == "aqara":
        from . import _aqara_udp_whois

        ok, rtt_ms = await _aqara_udp_whois(host, 1.5)
        res = {"reachable": ok, "rtt_ms": rtt_ms, "host": host, "port": 9898}
    else:
        raise ValueError(f"unsupported brand {brand!r}")

    return _strip_device_secrets(res)


def _merge_partial_device(prev: dict[str, Any], raw_dev: Mapping[str, Any]) -> None:
    prev_host = _opt_str(prev.get("host"))
    inc_host = _opt_str(raw_dev.get("host"))
    if inc_host and (not prev_host or (_is_mdns_local_host(prev_host) and not _is_mdns_local_host(inc_host))):
        prev["host"] = inc_host
        if raw_dev.get("port"):
            prev["port"] = raw_dev["port"]
    for k, v in raw_dev.items():
        if k in ("host", "port") or v in (None, "", {}, []):
            continue
        if k == "features" and isinstance(v, Mapping):
            merged_f = dict(prev.get("features") or {}) if isinstance(prev.get("features"), Mapping) else {}
            merged_f.update(v)
            if merged_f:
                prev["features"] = merged_f
        elif k not in prev or prev[k] in (None, "") or k in SECRET_DEVICE_FIELDS | {"ha_id", "vib", "brand_name", "appliance_type"}:
            prev[k] = v


def dedup_stored_brand_devices(
    brand: str,
    devices: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Collapse duplicate device entries for *brand* while preferring concrete LAN IPs."""
    if len(devices) <= 1:
        return [dict(d) for d in devices if isinstance(d, Mapping)]
    deduped: list[dict[str, Any]] = []
    for raw_dev in devices:
        if not isinstance(raw_dev, Mapping):
            continue
        prev = next((d for d in deduped if _same_brand_device(brand, d, raw_dev)), None)
        if prev is None:
            deduped.append(dict(raw_dev))
            continue
        try:
            merged = _build_stored_device(brand, raw_dev, prev)
        except ValueError:
            _merge_partial_device(prev, raw_dev)
        else:
            prev.update(merged)
    return deduped


def sanitize_stored_lan_brands(hass: Any, entry: Any) -> bool:
    """Collapse duplicate stored LAN brand device records in entry.options before stack build."""
    opts = getattr(entry, "options", None)
    if not isinstance(opts, Mapping):
        return False
    updates: dict[str, Any] = {}
    for brand in LAN_BRANDS:
        bcfg = opts.get(brand)
        if not isinstance(bcfg, Mapping):
            continue
        raw_devs = bcfg.get("devices")
        if not isinstance(raw_devs, list) or len(raw_devs) <= 1:
            continue
        devs = [dict(d) for d in raw_devs if isinstance(d, Mapping)]
        deduped = dedup_stored_brand_devices(brand, devs)
        if len(deduped) != len(raw_devs) or deduped != devs:
            updates[brand] = {**bcfg, "devices": deduped}
    if updates:
        update_entry_options(hass, entry, **updates)
        return True
    return False


def _upsert_brand_device(
    opts: dict[str, Any],
    brand: str,
    cfg: Mapping[str, Any],
) -> tuple[bool, dict[str, Any]]:
    cur = dict(opts.get(brand) or {}) if isinstance(opts.get(brand), Mapping) else {}
    devs = [dict(d) for d in (cur.get("devices") or ()) if isinstance(d, Mapping)]
    existing = _find_existing_device(devs, brand, cfg)
    rec = _build_stored_device(brand, cfg, existing)
    added = existing is None
    if existing is not None:
        existing.update(rec)
    else:
        devs.append(rec)
    devs = dedup_stored_brand_devices(brand, devs)
    opts[brand] = {"enabled": True, "devices": devs}
    return added, rec


async def _attach_hc_lan_hosts(
    records: list[dict[str, Any]],
    *,
    fallback_host: str = "",
    discover_fn: Callable[[], Any] | None = None,
) -> list[dict[str, Any]]:
    """Enrich Home Connect profile records with live LAN IP/port from ``_homeconnect._tcp`` mDNS."""
    from unihome.platforms.homeconnect import async_discover_homeconnect

    discovered = await (discover_fn() if discover_fn is not None else async_discover_homeconnect(timeout=1.5))
    by_id = {_opt_str(d.ha_id): d for d in discovered or () if getattr(d, "ha_id", "")}
    by_mac = {norm_mac_colon(_opt_str(d.mac)): d for d in discovered or () if getattr(d, "mac", "")}
    for rec in records:
        hid = _opt_str(rec.get("ha_id"))
        mac = norm_mac_colon(_opt_str(rec.get("mac")))
        match = (hid and by_id.get(hid)) or (mac and by_mac.get(mac))
        if match is not None:
            rec["host"] = match.host
            rec["port"] = int(match.port or (443 if rec.get("tls", True) else 80))
            if match.mac and not rec.get("mac"):
                rec["mac"] = match.mac
        elif fallback_host and len(records) == 1:
            rec["host"] = fallback_host
    return records


def _default_hc_region(hass: Any) -> str:
    entries_fn = getattr(getattr(hass, "config_entries", None), "async_entries", None)
    if callable(entries_fn):
        for ent in entries_fn("home_connect") or ():
            tok = ((getattr(ent, "data", None) or {}).get("token") or {}).get("access_token") or ""
            parts = str(tok).split(".")
            if len(parts) >= 2:
                with contextlib.suppress(Exception):
                    seg = parts[1] + ("=" * (-len(parts[1]) % 4))
                    claims = json.loads(base64.urlsafe_b64decode(seg.encode("ascii")).decode("utf-8"))
                    reg = str(claims.get("region") or "").upper()
                    if reg in ("CN", "EU", "NA"):
                        return reg
    lang = str(getattr(getattr(hass, "config", None), "language", "") or "").lower()
    return "CN" if lang.startswith("zh") else "EU"


async def _finish_hc_import(
    hass: Any,
    entry: Any,
    runtime: Any,
    opts: dict[str, Any],
    raw_cfg: Mapping[str, Any],
    profiles: list[dict[str, Any]],
) -> dict[str, Any]:
    await _attach_hc_lan_hosts(profiles, fallback_host=_opt_str(raw_cfg.get("host")))
    saved_items = [_strip_device_secrets(_upsert_brand_device(opts, "homeconnect", prof)[1]) for prof in profiles]
    if entry is not None:
        update_entry_options(hass, entry, homeconnect=opts["homeconnect"])
    return {
        "ok": True,
        "imported": len(saved_items),
        "devices": saved_items,
        "lan_brands": build_lan_brands_summary(hass, opts, runtime),
    }


async def async_handle_lan_brands_action(
    hass: Any,
    entry: Any,
    runtime: Any,
    action: str,
    msg: Mapping[str, Any],
) -> dict[str, Any]:
    """Handle ``unihome/ecosystem_action`` commands with ``protocol="lan_brands"``."""
    raw_cfg = dict(msg.get("config") or {}) if isinstance(msg.get("config"), Mapping) else {}
    opts = dict(getattr(entry, "options", None) or {})
    if not opts and runtime is not None and isinstance(getattr(runtime, "options", None), Mapping):
        opts = dict(runtime.options)
    brand = _opt_str(msg.get("brand") or raw_cfg.get("brand")).lower()

    if action == "hc_oauth_start":
        from unihome.platforms.homeconnect import start_oauth_pkce

        region = _opt_str(raw_cfg.get("region")) or _default_hc_region(hass)
        flow = start_oauth_pkce(region)
        if runtime is not None:
            runtime._hc_oauth_flow = {
                "code_verifier": flow["code_verifier"],
                "region": flow["region"],
                "ts": time.monotonic(),
            }
        return {
            "ok": True,
            "region": flow["region"],
            "authorize_url": flow["authorize_url"],
            "url": flow["authorize_url"],
            "state": flow["state"],
        }

    if action == "hc_oauth_submit":
        from unihome.platforms.homeconnect import async_fetch_cloud_profiles

        flow = getattr(runtime, "_hc_oauth_flow", None) if runtime is not None else None
        verifier = _opt_str(raw_cfg.get("code_verifier") or (flow or {}).get("code_verifier"))
        region = _opt_str(raw_cfg.get("region") or (flow or {}).get("region") or _default_hc_region(hass))
        code_or_url = _opt_str(raw_cfg.get("code_or_url") or raw_cfg.get("code") or raw_cfg.get("url"))
        if not verifier or not code_or_url:
            raise ValueError("Please start OAuth login first and paste the redirected code/URL")
        profiles = await async_fetch_cloud_profiles(code_or_url, verifier, region=region)
        if runtime is not None:
            runtime._hc_oauth_flow = None
        return await _finish_hc_import(hass, entry, runtime, opts, raw_cfg, profiles)

    if action == "hc_import_profile":
        from unihome.platforms.homeconnect import parse_profile_upload

        raw_payload = _opt_str(raw_cfg.get("content_b64") or raw_cfg.get("content"))
        filename = _opt_str(raw_cfg.get("filename"))
        if not raw_payload:
            raise ValueError("Profile file content is required")
        if raw_payload.startswith(("{", "[")):
            raw_bytes = raw_payload.encode("utf-8")
            if not filename:
                filename = "profile.json"
        else:
            b64_clean = raw_payload.split(",", 1)[1] if raw_payload.startswith("data:") and "," in raw_payload else raw_payload
            try:
                raw_bytes = base64.b64decode("".join(b64_clean.split()).encode("ascii"), validate=True)
            except Exception as exc:
                raise ValueError(f"Invalid base64 profile payload: {exc}") from exc
        profiles = parse_profile_upload(raw_bytes, filename=filename)
        return await _finish_hc_import(hass, entry, runtime, opts, raw_cfg, profiles)

    if action == "hue_pair":
        from unihome.platforms.hue import async_pair_hue_bridge

        host = _opt_str(raw_cfg.get("host"))
        if not host:
            raise ValueError("host is required for hue_pair")
        port = _valid_port(raw_cfg.get("port"), DEFAULT_PORTS["hue"])
        pair_res = await async_pair_hue_bridge(
            host,
            port=port,
            devicetype=_opt_str(raw_cfg.get("devicetype")) or "unihome#ha",
            use_ssl=raw_cfg.get("use_ssl"),
        )
        if not pair_res.get("paired"):
            return {
                "ok": False,
                "paired": False,
                "host": host,
                "port": port,
                "error": str(pair_res.get("error") or "pairing failed"),
            }
        rec_in = {
            "host": host,
            "port": port,
            "key": pair_res["key"],
            "use_ssl": bool(pair_res.get("use_ssl", port == 443)),
            "bridge_id": _opt_str(raw_cfg.get("bridge_id") or pair_res.get("bridge_id")),
            "name": _opt_str(raw_cfg.get("name")) or f"Philips Hue ({host})",
        }
        _, saved_rec = _upsert_brand_device(opts, "hue", rec_in)
        if entry is not None:
            update_entry_options(hass, entry, hue=opts["hue"])
        return {
            "ok": True,
            "paired": True,
            "device": _strip_device_secrets(saved_rec),
            "lan_brands": build_lan_brands_summary(hass, opts, runtime),
        }

    if action == "status":
        return {"ok": True, "lan_brands": build_lan_brands_summary(hass, opts, runtime)}

    if action == "scan":
        req_brands = raw_cfg.get("brands")
        timeout = float(raw_cfg.get("timeout") or 1.6)
        scan = await async_scan_lan_brands(hass, opts, brands=req_brands, timeout=timeout)
        if runtime is not None:
            runtime._lan_scan_cache = list(scan["discovered"])[:_MAX_SCAN_CACHE]
        return {
            "ok": True,
            "scan": scan,
            "lan_brands": build_lan_brands_summary(hass, opts, runtime),
        }

    if action == "probe":
        if brand not in ALL_ECOSYSTEM_BRANDS:
            raise ValueError(f"unsupported brand {brand!r}")
        cur_brand = opts.get(brand) if isinstance(opts.get(brand), Mapping) else {}
        cur_devs = [d for d in (cur_brand.get("devices") or ()) if isinstance(d, Mapping)]
        stored = _find_existing_device(cur_devs, brand, raw_cfg)
        probe = await _probe_single_brand_device(brand, raw_cfg, stored)
        return {
            "ok": bool(probe.get("reachable", True)),
            "brand": brand,
            "probe": probe,
        }

    if action in ("save", "create", "update"):
        if brand not in LAN_BRANDS:
            raise ValueError(f"unsupported brand {brand!r}")
        prev_bcfg = opts.get(brand)
        _upsert_brand_device(opts, brand, raw_cfg)
        if entry is not None and opts[brand] != prev_bcfg:
            update_entry_options(hass, entry, **{brand: opts[brand]})
        return {"ok": True, "lan_brands": build_lan_brands_summary(hass, opts, runtime)}

    if action == "delete":
        if brand not in LAN_BRANDS:
            raise ValueError(f"unsupported brand {brand!r}")
        cur = dict(opts.get(brand) or {}) if isinstance(opts.get(brand), Mapping) else {}
        devs = [dict(d) for d in (cur.get("devices") or ()) if isinstance(d, Mapping)]
        target_key = _device_match_key(brand, raw_cfg)
        target_host = _opt_str(raw_cfg.get("host") or raw_cfg.get("delete_host")).lower()
        target_did = _opt_str(raw_cfg.get("device_id")).lower()
        kept: list[dict[str, Any]] = []
        for dev in devs:
            dkey = _device_match_key(brand, dev)
            dhost = _opt_str(dev.get("host")).lower()
            ddid = _opt_str(dev.get("device_id")).lower()
            matched = dkey == target_key or (
                target_did and ddid == target_did
            ) or (
                not target_did and target_host and dhost == target_host
            )
            if not matched:
                kept.append(dev)
        if len(kept) != len(devs):
            new_bcfg = {
                "enabled": bool(kept) and bool(cur.get("enabled", True)),
                "devices": kept,
            }
            if new_bcfg != cur:
                opts[brand] = new_bcfg
                if entry is not None:
                    update_entry_options(hass, entry, **{brand: new_bcfg})
        return {"ok": True, "lan_brands": build_lan_brands_summary(hass, opts, runtime)}

    if action == "toggle":
        if brand not in LAN_BRANDS:
            raise ValueError(f"unsupported brand {brand!r}")
        cur = dict(opts.get(brand) or {}) if isinstance(opts.get(brand), Mapping) else {}
        devs = [dict(d) for d in (cur.get("devices") or ()) if isinstance(d, Mapping)]
        enabled_val = msg.get("enabled") if "enabled" in msg and msg["enabled"] is not None else raw_cfg.get("enabled", True)
        new_bcfg = {"enabled": bool(enabled_val), "devices": devs}
        if new_bcfg != cur and (cur or devs or new_bcfg["enabled"]):
            opts[brand] = new_bcfg
            if entry is not None:
                update_entry_options(hass, entry, **{brand: new_bcfg})
        return {"ok": True, "lan_brands": build_lan_brands_summary(hass, opts, runtime)}

    if action == "connect_ready":
        scan = await async_scan_lan_brands(hass, opts, brands=LAN_BRANDS, timeout=float(raw_cfg.get("timeout") or 1.6))
        if runtime is not None:
            runtime._lan_scan_cache = list(scan["discovered"])[:_MAX_SCAN_CACHE]
        changed_brands: set[str] = set()
        added = 0
        for item in scan["discovered"]:
            b = str(item.get("brand") or "")
            if b not in LAN_BRANDS or not item.get("ready_zero_key") or item.get("configured"):
                continue
            prev_bcfg = opts.get(b)
            was_added, _ = _upsert_brand_device(opts, b, item)
            if was_added:
                added += 1
            if opts[b] != prev_bcfg:
                changed_brands.add(b)
        if entry is not None and changed_brands:
            update_entry_options(hass, entry, **{b: opts[b] for b in changed_brands})
        summary = build_lan_brands_summary(hass, opts, runtime)
        if runtime is not None:
            runtime._lan_scan_cache = list(summary["discovered"])[:_MAX_SCAN_CACHE]
            scan["discovered"] = list(summary["discovered"])
        else:
            scan["discovered"] = _annotate_discovered_rows(
                scan["discovered"], opts, scan.get("ha_hints") or ()
            )
        return {
            "ok": True,
            "added": added,
            "scan": scan,
            "lan_brands": summary,
        }

    if action == "import_ha":
        raw_hints = _extract_ha_brand_raw(hass)
        imported = 0
        changed_brands: set[str] = set()
        for hint in raw_hints:
            b = str(hint.get("brand") or "")
            if b not in (*LAN_BRANDS, "haier"):
                continue
            if b == "tuya" and not hint.get("local_key"):
                continue
            if b == "haier":
                cur_h = dict(opts.get("haier") or {}) if isinstance(opts.get("haier"), Mapping) else {}
                h_devs = [dict(d) for d in (cur_h.get("devices") or ()) if isinstance(d, Mapping)]
                ex = _find_existing_device(h_devs, "haier", hint)
                h_changed = False
                if ex is None:
                    h_devs.append({
                        "host": _opt_str(hint.get("host")),
                        "port": _valid_port(hint.get("port"), 56800),
                        "mac": _opt_str(hint.get("mac")),
                        "key": _opt_str(hint.get("key")),
                        "model": _opt_str(hint.get("model")) or "LHPA200-1.0HU1",
                        "name": _opt_str(hint.get("name")),
                        "enabled": True,
                    })
                    imported += 1
                    h_changed = True
                elif not ex.get("key") and hint.get("key"):
                    ex["key"] = _opt_str(hint.get("key"))
                    imported += 1
                    h_changed = True
                if h_changed:
                    new_h = {"enabled": True, "devices": h_devs}
                    if new_h != cur_h:
                        opts["haier"] = new_h
                        changed_brands.add("haier")
                continue
            try:
                prev_bcfg = opts.get(b)
                was_added, _ = _upsert_brand_device(opts, b, hint)
                if was_added:
                    imported += 1
                if opts[b] != prev_bcfg:
                    changed_brands.add(b)
            except ValueError:
                continue
        if entry is not None and changed_brands:
            update_entry_options(hass, entry, **{b: opts[b] for b in changed_brands})
        return {
            "ok": True,
            "imported": imported,
            "lan_brands": build_lan_brands_summary(hass, opts, runtime),
        }

    raise ValueError(f"unsupported action {action!r} for lan_brands")
