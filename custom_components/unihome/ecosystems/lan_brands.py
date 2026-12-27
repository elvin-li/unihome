"""Multi-brand native LAN direct discovery, HA import, probing, and option management."""
from __future__ import annotations



import asyncio
import base64
import contextlib
import json
import math
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from urllib.parse import parse_qs, urlsplit

from unihome.platforms._lan_common import ipv4_broadcast_addrs, norm_mac_colon

from .._util import norm_mac_hex, safe_int, update_entry_options, valid_port
from ..core.redact import MASK
from .config import _clean_host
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
    "panasonic",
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
    "panasonic": 3610,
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
    "panasonic_smart_china": "panasonic",
    "panasonic_cc": "panasonic",
    "echonetlite": "panasonic",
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
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            eff_timeout = 1.4
        else:
            raw_t = float(timeout)
            eff_timeout = min(30.0, max(0.05, raw_t)) if math.isfinite(raw_t) and raw_t > 0.0 else 1.4
        await asyncio.sleep(eff_timeout)
    except OSError:
        return []
    finally:
        if transport is not None:
            transport.close()
    return sorted(
        found.values(),
        key=lambda d: (str(d.get("host") or ""), str(d.get("device_id") or "")),
    )
def _graw(item: Any, *attrs: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        for attr in attrs:
            val = item.get(attr)
            if val not in (None, ""):
                return val
        return default
    for attr in attrs:
        val = getattr(item, attr, None)
        if val not in (None, ""):
            return val
    return default
def _ga(item: Any, *attrs: str, default: Any = "") -> str:
    for attr in attrs:
        raw = item.get(attr) if isinstance(item, Mapping) else getattr(item, attr, None)
        s = _opt_str(raw)
        if s:
            return s
    return _opt_str(default)
def _set_if(rec: dict[str, Any], key: str, val: Any) -> None:
    if val:
        rec[key] = val
def _ha_owned_midea_identities(hass: Any) -> tuple[set[str], set[str]]:
    """Collect lowercase hosts and 12-hex MACs owned by active HA midea config entries."""
    owned_hosts: set[str] = set()
    owned_macs: set[str] = set()
    cfg_entries = getattr(hass, "config_entries", None) if hass is not None else None
    async_entries = getattr(cfg_entries, "async_entries", None)
    if not callable(async_entries):
        return owned_hosts, owned_macs

    for domain in ("midea_ac_lan", "midea_ac"):
        try:
            entries = async_entries(domain)
        except Exception:
            continue
        for entry in entries or ():
            if getattr(entry, "source", None) == "ignore":
                continue
            if getattr(entry, "disabled_by", None) is not None:
                continue
            for src in (getattr(entry, "data", None), getattr(entry, "options", None)):
                if not isinstance(src, Mapping):
                    continue
                for hkey in ("host", "ip_address", "ip"):
                    host = _opt_str(src.get(hkey)).lower()
                    if host:
                        owned_hosts.add(host)
                mac = _norm_mac_hex(src.get("mac"))
                if mac:
                    owned_macs.add(mac)
                raw_did = _opt_str(src.get("device_id")).lower()
                if raw_did and (":" in raw_did or "-" in raw_did or len(raw_did) == 12):
                    did_mac = _norm_mac_hex(raw_did)
                    if did_mac:
                        owned_macs.add(did_mac)
    return owned_hosts, owned_macs
def _is_ha_owned_midea(
    item: Mapping[str, Any],
    owned_hosts: set[str],
    owned_macs: set[str],
) -> bool:
    if not owned_hosts and not owned_macs:
        return False
    for hkey in ("host", "ip_address", "ip"):
        host = _opt_str(item.get(hkey)).lower()
        if host and host in owned_hosts:
            return True
    mac = _norm_mac_hex(item.get("mac"))
    if mac and mac in owned_macs:
        return True
    raw_did = _opt_str(item.get("device_id")).lower()
    if raw_did and (":" in raw_did or "-" in raw_did or len(raw_did) == 12):
        did_mac = _norm_mac_hex(raw_did)
        if did_mac and did_mac in owned_macs:
            return True
    return False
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
                _set_if(rec, "token", _opt_str(merged.get("token")))
                _set_if(rec, "key", _opt_str(merged.get("key")))
                if merged.get("protocol") is not None:
                    rec["version"] = _opt_str(merged.get("protocol"))
                if merged.get("type") not in (None, ""):
                    rec["device_type"] = merged.get("type")
            elif brand == "tuya":
                _set_if(rec, "local_key", _opt_str(merged.get("local_key") or merged.get("key")))
            elif brand == "broadlink" and merged.get("type") not in (None, ""):
                rec["devtype"] = merged.get("type")
            elif brand == "haier":
                _set_if(rec, "key", _opt_str(merged.get("key")))
            elif brand == "daikin":
                _set_if(rec, "key", _opt_str(merged.get("api_key") or merged.get("key")))
                _set_if(rec, "uuid", _opt_str(merged.get("uuid")))
            elif brand == "hue":
                _set_if(rec, "key", _opt_str(merged.get("api_key") or merged.get("username") or merged.get("key")))
                if "use_ssl" in merged:
                    rec["use_ssl"] = bool(merged.get("use_ssl"))
            elif brand in ("tplink", "shelly"):
                _set_if(rec, "username", _opt_str(merged.get("username")))
                _set_if(rec, "password", _opt_str(merged.get("password")))
                if brand == "shelly" and merged.get("gen") not in (None, ""):
                    rec["gen"] = int(merged.get("gen"))
            elif brand == "homeconnect":
                psk = _opt_str(merged.get("psk") or merged.get("psk64") or merged.get("key"))
                iv = _opt_str(merged.get("aes_iv") or merged.get("iv") or merged.get("iv64"))
                info = merged.get("info") if isinstance(merged.get("info"), Mapping) else {}
                ha_id = _opt_str(merged.get("ha_id") or info.get("haId") or rec.get("device_id"))
                if psk:
                    rec["key"] = rec["psk"] = psk
                if iv:
                    rec["iv"] = iv
                    rec["tls"] = False
                else:
                    rec["tls"] = bool(merged.get("tls", True))
                if ha_id:
                    rec["ha_id"] = rec["device_id"] = ha_id
                for ik, rk in (("brand", "brand_name"), ("type", "appliance_type"), ("vib", "vib")):
                    _set_if(rec, rk, _opt_str(info.get(ik)))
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
    out_res: dict[str, Any] = {
        "enabled": bool(cfg.get("enabled", False)),
        "devices": devs_out,
    }
    raw_cloud = cfg.get("cloud_devices")
    if brand == "panasonic" and isinstance(raw_cloud, Sequence) and not isinstance(raw_cloud, (str, bytes)):
        out_res["cloud_devices"] = [_strip_device_secrets(d) for d in raw_cloud if isinstance(d, Mapping)]
    return out_res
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
        "PanasonicLanTransport": "panasonic",
        "PanasonicChinaCloudTransport": "panasonic",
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
def _normalize_midea_discovery(item: Mapping[str, Any]) -> dict[str, Any]:
    ver = int(item.get("version") or 2)
    is_v3 = ver >= 3
    dtype = item.get("device_type") or item.get("type") or 0xAC
    host = _opt_str(item.get("host") or item.get("ip") or item.get("address"))
    return _discovery_row(
        "midea", host, item.get("port"), 6444,
        mac=norm_mac_colon(_opt_str(item.get("mac"))),
        device_id=_opt_str(item.get("device_id") or item.get("id")),
        name=_opt_str(item.get("name")) or f"Midea ({host})",
        model=f"midea.cc.{dtype}" if str(dtype) in ("204", "0xcc", "0xCC") else f"midea.ac.{dtype}",
        version=str(ver), device_type=dtype, sn=_opt_str(item.get("sn")), ssid=_opt_str(item.get("ssid")),
        ready_zero_key=not is_v3, needs_key="token_key" if is_v3 else "",
    )
def _normalize_brand_discovery(brand: str, item: Any) -> dict[str, Any]:
    if brand == "midea":
        return _normalize_midea_discovery(item)
    if brand == "aqara":
        return dict(item) if isinstance(item, Mapping) else {}
    host = _ga(item, "host", "ip", "address")
    raw_mac = _ga(item, "mac")
    mac = norm_mac_colon(raw_mac)
    port = _graw(item, "port")
    if brand == "gree":
        mid = _ga(item, "mid")
        cver_raw = _graw(item, "cipher_version", "cipher_ver", default=1)
        cver_s = str(cver_raw).strip() if not isinstance(cver_raw, bool) and isinstance(cver_raw, (int, float, str)) else ""
        cver = int(cver_s) if cver_s.isascii() and cver_s.isdigit() else 1
        return _discovery_row(
            brand, host, 7000 if port is None else port, 7000, mac=mac, device_id=raw_mac,
            name=_ga(item, "name") or f"Gree ({host})", model=_ga(item, "model") or mid,
            version=_ga(item, "version") or f"v{cver}", cipher_version=cver, mid=mid,
            sub_cnt=safe_int(_graw(item, "sub_cnt", default=0), 0),
        )
    if brand == "daikin":
        return _discovery_row(
            brand, host, 80 if port is None else port, 80, mac=mac, device_id=raw_mac or host,
            name=_ga(item, "name") or f"Daikin ({host})", model=_ga(item, "variant") or "daikin",
            use_ssl=bool(_graw(item, "use_ssl", default=False)),
        )
    if brand == "broadlink":
        devtype = safe_int(_graw(item, "devtype", default=0x4E2A), 0x4E2A) or 0x4E2A
        return _discovery_row(
            brand, host, 80 if port is None else port, 80, mac=mac, device_id=raw_mac or host,
            name=_ga(item, "name") or f"Broadlink/AUX ({host})", model=_ga(item, "model") or f"0x{devtype:04X}",
            devtype=devtype,
        )
    if brand == "tuya":
        gw_id, pk = _ga(item, "gw_id", "id"), _ga(item, "product_key")
        return _discovery_row(
            brand, host, 6668 if port is None else port, 6668, device_id=gw_id,
            name=_ga(item, "name") or f"Tuya ({gw_id or host})", model=pk or "tuya.switch.lan",
            product_key=pk, version=_ga(item, "version") or "3.3", ready_zero_key=False, needs_key="local_key",
        )
    if brand == "homeconnect":
        ha_id, vib = _ga(item, "ha_id"), _ga(item, "vib")
        brand_nm = _ga(item, "brand") or "Bosch"
        app_type = _ga(item, "appliance_type") or "Appliance"
        tls = bool(getattr(item, "tls", True))
        dflt = 443 if tls else 80
        return _discovery_row(
            brand, host, dflt if port is None else port, dflt, mac=mac, device_id=ha_id or mac,
            name=_ga(item, "name") or f"{brand_nm} {vib or app_type} ({host})", model=vib or app_type,
            ha_id=ha_id, brand_name=brand_nm, appliance_type=app_type, vib=vib, tls=tls,
            version="TLS-PSK" if tls else "AES", ready_zero_key=False, needs_key="psk", source="mdns",
        )
    if brand == "tplink":
        proto = _ga(item, "protocol")
        klap = "klap" in proto.lower()
        return _discovery_row(
            brand, host, 9999 if port is None else port, 9999, mac=mac, device_id=_ga(item, "device_id") or mac,
            name=_ga(item, "name") or f"TP-Link ({host})", model=_ga(item, "model") or "Kasa/Tapo",
            protocol=proto, ready_zero_key=not klap, needs_key="password" if klap else "", source="udp_9999",
        )
    if brand == "shelly":
        auth_en, gen = bool(getattr(item, "auth_en", False)), int(getattr(item, "gen", 0) or 0)
        return _discovery_row(
            brand, host, 80 if port is None else port, 80, mac=mac, device_id=_ga(item, "device_id") or mac,
            name=_ga(item, "name") or f"Shelly ({host})", model=_ga(item, "model") or _ga(item, "app") or "Shelly",
            version=f"gen{gen}" if gen else "", gen=gen, auth_en=auth_en,
            ready_zero_key=not auth_en, needs_key="password" if auth_en else "", source="mdns",
        )
    if brand == "yeelight":
        return _discovery_row(
            brand, host, 55443 if port is None else port, 55443, mac=mac, device_id=_ga(item, "device_id") or mac,
            name=_ga(item, "name") or f"Yeelight ({host})", model=_ga(item, "model") or "yeelink.light",
            version=_ga(item, "fw_ver"), source="ssdp",
        )
    if brand == "wiz":
        mod_name = _ga(item, "module_name")
        return _discovery_row(
            brand, host, 38899 if port is None else port, 38899, mac=mac, device_id=mac or host,
            name=mod_name or f"WiZ ({host})", model=_ga(item, "model") or mod_name or "WiZ",
            version=_ga(item, "fw_version"), source="udp_38899",
        )
    if brand == "panasonic":
        proto = _ga(item, "protocol") or "echonet"
        dflt_p = 57223 if proto == "taiseia" else 3610
        eoj_raw = _graw(item, "eoj")
        tid_raw = _graw(item, "type_id")
        return _discovery_row(
            brand, host, dflt_p if port is None else port, dflt_p, mac=mac,
            device_id=_ga(item, "device_id") or mac or host,
            name=_ga(item, "name") or f"Panasonic ({host})",
            model=_ga(item, "model") or "panasonic.ac.lan",
            protocol=proto, eoj=list(eoj_raw) if isinstance(eoj_raw, (list, tuple)) else None,
            type_id=int(tid_raw) if tid_raw not in (None, "") else None,
            ready_zero_key=True, needs_key="", source=proto,
        )
    bid = _ga(item, "bridge_id")
    return _discovery_row(
        brand, host, 443 if port is None else port, 443, mac=mac, bridge_id=bid, device_id=bid or mac,
        name=_ga(item, "name") or f"Philips Hue ({host})", model=_ga(item, "model_id") or "BSB002",
        use_ssl=bool(getattr(item, "use_ssl", True)), ready_zero_key=False, needs_key="app_key", source="mdns",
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
                "panasonic",
                "aqara",
            )
        )
    )
    ipv4_broadcast_addrs()

    def _default_call(brand: str) -> Callable[[], Any] | None:
        if brand == "gree":
            from unihome.platforms.gree import async_discover_gree

            return lambda: async_discover_gree(timeout=timeout)
        if brand == "midea":
            from unihome.platforms.midea import async_discover_midea

            return lambda: async_discover_midea(timeout=timeout)
        if brand == "daikin":
            from unihome.platforms.daikin import async_discover_daikin

            return lambda: async_discover_daikin(timeout=min(timeout, 1.5))
        if brand == "broadlink":
            from unihome.platforms.broadlink import async_discover_broadlink

            return lambda: async_discover_broadlink(timeout=timeout)
        if brand == "tuya":
            from unihome.platforms.tuya import async_discover_tuya

            return lambda: async_discover_tuya(timeout=timeout)
        if brand == "homeconnect":
            from unihome.platforms.homeconnect import async_discover_homeconnect

            return lambda: async_discover_homeconnect(timeout=min(timeout, 1.5))
        if brand == "tplink":
            from unihome.platforms.tplink import async_discover_tplink

            return lambda: async_discover_tplink(timeout=min(timeout, 1.5))
        if brand == "shelly":
            from unihome.platforms.shelly import async_discover_shelly

            return lambda: async_discover_shelly(timeout=min(timeout, 1.5))
        if brand == "yeelight":
            from unihome.platforms.yeelight import async_discover_yeelight

            return lambda: async_discover_yeelight(timeout=min(timeout, 1.5))
        if brand == "wiz":
            from unihome.platforms.wiz import async_discover_wiz

            return lambda: async_discover_wiz(timeout=min(timeout, 1.4))
        if brand == "hue":
            from unihome.platforms.hue import async_discover_hue

            return lambda: async_discover_hue(timeout=min(timeout, 1.5))
        if brand == "panasonic":
            from unihome.platforms.panasonic import async_discover_panasonic

            return lambda: async_discover_panasonic(timeout=min(timeout, 1.5))
        if brand == "aqara":
            return lambda: async_discover_aqara_whois(timeout=min(timeout, 1.4))
        return None

    calls: dict[str, Callable[[], Any]] = {}
    for b in target_brands:
        if discoverers and b in discoverers:
            calls[b] = discoverers[b]
        else:
            fn = _default_call(b)
            if fn is not None:
                calls[b] = fn

    ordered = [b for b in target_brands if b in calls]
    results = await asyncio.gather(*(calls[b]() for b in ordered), return_exceptions=True)

    opts = options if isinstance(options, Mapping) else {}
    configured_keys, configured_hosts, configured_macs, any_hosts = _configured_brand_index(opts)
    ha_midea_hosts, ha_midea_macs = _ha_owned_midea_identities(hass)
    ha_hints = extract_ha_brand_hints(hass)
    hint_by_host = _hint_by_host_map(ha_hints)

    discovered: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    errors: dict[str, str] = {}

    for brand, res in zip(ordered, results, strict=True):
        if isinstance(res, asyncio.CancelledError):
            raise res
        if isinstance(res, BaseException):
            errors[brand] = str(res) or type(res).__name__
            continue
        for raw_item in res or ():
            row = _normalize_brand_discovery(brand, raw_item)
            if not row or not row.get("host"):
                continue
            if brand == "midea" and _is_ha_owned_midea(row, ha_midea_hosts, ha_midea_macs):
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
    host = _clean_host(host, "host", allow_empty=False)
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
        _set_if(rec, "token", _resolve_secret(cfg.get("token"), prev.get("token")))
        _set_if(rec, "key", _resolve_secret(cfg.get("key"), prev.get("key")))
        _set_if(rec, "ble_gateway", _opt_str(cfg.get("ble_gateway") or prev.get("ble_gateway")))
        if (dtype := cfg.get("device_type", prev.get("device_type"))) not in (None, ""):
            rec["device_type"] = dtype
        if "is_fe" in cfg or "is_fe" in prev:
            rec["is_fe"] = bool(cfg.get("is_fe", prev.get("is_fe", False)))
    elif brand in ("gree", "daikin"):
        _set_if(rec, "key", _resolve_secret(cfg.get("key"), prev.get("key")))
        if brand == "gree" and (cv := cfg.get("cipher_version", prev.get("cipher_version"))) not in (None, ""):
            rec["cipher_version"] = int(cv)
        if brand == "daikin" and ("use_ssl" in cfg or "use_ssl" in prev):
            rec["use_ssl"] = bool(cfg.get("use_ssl", prev.get("use_ssl", False)))
    elif brand == "broadlink":
        if (dt := cfg.get("devtype", prev.get("devtype"))) not in (None, ""):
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
        rec["key"] = rec["psk"] = psk
        rec["tls"] = tls
        _set_if(rec, "iv", iv)
        rec["port"] = _valid_port(cfg.get("port") or prev.get("port"), 443 if tls and not iv else 80)
        for hk in ("ha_id", "brand_name", "appliance_type", "vib"):
            _set_if(rec, hk, _opt_str(cfg.get(hk) or prev.get(hk)))
        if rec.get("ha_id") and not rec.get("device_id"):
            rec["device_id"] = rec["ha_id"]
        feats = cfg.get("features") if isinstance(cfg.get("features"), Mapping) else prev.get("features")
        if isinstance(feats, Mapping) and feats:
            rec["features"] = dict(feats)
    elif brand in ("tplink", "shelly"):
        _set_if(rec, "username", _opt_str(cfg.get("username") or prev.get("username")))
        _set_if(rec, "password", _resolve_secret(cfg.get("password"), prev.get("password")))
        if brand == "tplink":
            _set_if(rec, "protocol", _opt_str(cfg.get("protocol") or prev.get("protocol")))
        elif (gen := cfg.get("gen", prev.get("gen"))) not in (None, ""):
            rec["gen"] = int(gen)
    elif brand == "hue":
        key = _resolve_secret(cfg.get("key") or cfg.get("api_key") or cfg.get("username"), prev.get("key"))
        if not key:
            raise ValueError("Hue application key is required (pair bridge first)")
        rec["key"] = key
        _set_if(rec, "bridge_id", _opt_str(cfg.get("bridge_id") or prev.get("bridge_id")))
        if "use_ssl" in cfg or "use_ssl" in prev:
            rec["use_ssl"] = bool(cfg.get("use_ssl", prev.get("use_ssl", True)))
    elif brand == "panasonic":
        proto = _opt_str(cfg.get("protocol") or prev.get("protocol")).lower() or "auto"
        rec["protocol"] = proto
        rec["port"] = _valid_port(cfg.get("port") or prev.get("port"), 57223 if proto == "taiseia" else 3610)
        eoj_v = cfg.get("eoj", prev.get("eoj"))
        if isinstance(eoj_v, (list, tuple)) and len(eoj_v) == 3:
            rec["eoj"] = [int(x) & 0xFF for x in eoj_v]
        tid_v = cfg.get("type_id", prev.get("type_id"))
        if tid_v not in (None, "") and not isinstance(tid_v, bool):
            rec["type_id"] = int(tid_v)
    return rec
def _cfg_int(cfg: Mapping[str, Any], prev: Mapping[str, Any], key: str, default: int) -> int:
    raw = cfg.get(key)
    if raw in (None, ""):
        raw = prev.get(key, default)
    if isinstance(raw, bool):
        return default
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return default
        try:
            return int(s, 0)
        except ValueError:
            return default
    try:
        return int(raw) if raw not in (None, "") else default
    except (TypeError, ValueError, OverflowError):
        return default
def _scan_timeout(raw_val: Any) -> float:
    if raw_val in (None, ""):
        return 1.6
    if isinstance(raw_val, bool):
        raise ValueError("invalid scan timeout")
    try:
        val = float(raw_val)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid scan timeout") from exc
    if not math.isfinite(val) or val < 0.2 or val > 15.0:
        raise ValueError("scan timeout must be between 0.2 and 15.0 seconds")
    return val
async def _probe_single_brand_device(
    brand: str,
    cfg: Mapping[str, Any],
    stored: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    prev = stored or {}

    def op(k: str, d: str = "") -> str:
        return _opt_str(cfg.get(k) or prev.get(k)) or d

    def sec(k: str) -> str:
        return _resolve_secret(cfg.get(k), prev.get(k))
    host = _clean_host(op("host"), "host", allow_empty=False)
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
        from unihome.platforms.midea import _parse_device_type as _parse_midea_dtype

        try:
            m_dtype = _parse_midea_dtype(cfg.get("device_type", prev.get("device_type")))
        except (TypeError, ValueError):
            m_dtype = _cfg_int(cfg, prev, "device_type", 0xAC)
        res = await probe_midea_lan(
            host=host, port=port, device_id=_cfg_int(cfg, prev, "device_id", 0),
            token=sec("token"), key=sec("key"), device_type=m_dtype, timeout=2.5,
            mac=op("mac"),
        )
    elif brand == "daikin":
        from unihome.platforms.daikin import probe_daikin_lan

        res = await probe_daikin_lan(
            host=host, port=port, timeout=2.5, uuid=op("uuid"), key=sec("key"),
            use_ssl=bool(cfg.get("use_ssl", prev.get("use_ssl", False))),
            variant=_opt_str(cfg.get("variant") or cfg.get("model") or prev.get("variant")) or None,
        )
    elif brand == "broadlink":
        from unihome.platforms.broadlink import probe_broadlink_lan

        res = await probe_broadlink_lan(host=host, port=port, mac=op("mac"), devtype=_cfg_int(cfg, prev, "devtype", 0x4E2A), timeout=2.5)
    elif brand == "tuya":
        from unihome.platforms.tuya import probe_tuya_lan

        dev_id, local_key = op("device_id"), _resolve_secret(cfg.get("local_key") or cfg.get("key"), prev.get("local_key"))
        if not dev_id or not local_key:
            raise ValueError("device_id and local_key are required for tuya probe")
        res = await probe_tuya_lan(host=host, device_id=dev_id, local_key=local_key, version=op("version", "3.3"), port=port, timeout=2.5)
    elif brand == "homeconnect":
        from unihome.platforms.homeconnect import probe_homeconnect_lan

        psk = _resolve_secret(cfg.get("psk") or cfg.get("key"), prev.get("psk") or prev.get("key"))
        iv = sec("iv")
        res = await probe_homeconnect_lan(host=host, port=port, psk=psk, iv=iv, tls=bool(cfg.get("tls", prev.get("tls", not bool(iv)))), timeout=2.5)
    elif brand == "tplink":
        from unihome.platforms.tplink import probe_tplink_lan

        res = await probe_tplink_lan(host=host, port=port, username=op("username"), password=sec("password"), protocol=op("protocol"), timeout=2.5)
    elif brand == "shelly":
        from unihome.platforms.shelly import probe_shelly_lan

        res = await probe_shelly_lan(host=host, port=port, username=op("username", "admin"), password=sec("password"), timeout=2.5)
    elif brand == "hue":
        from unihome.platforms.hue import probe_hue_lan

        res = await probe_hue_lan(
            host=host, port=port,
            key=_resolve_secret(cfg.get("key") or cfg.get("api_key") or cfg.get("username"), prev.get("key")),
            timeout=2.5, use_ssl=cfg.get("use_ssl", prev.get("use_ssl")),
        )
    elif brand == "haier":
        from unihome.platforms.haier import probe_haier_lan

        res = await probe_haier_lan(host=host, port=port, mac=op("mac"), key=sec("key"), model=op("model", "LHPA200-1.0HU1"))
    elif brand == "panasonic":
        from unihome.platforms.panasonic import probe_panasonic_lan

        raw_p = cfg.get("port") if cfg.get("port") not in (None, "") else prev.get("port")
        pana_port = (_valid_port(raw_p, 0) or None) if raw_p not in (None, "") else None
        res = await probe_panasonic_lan(
            host=host,
            port=pana_port,
            protocol=op("protocol", "auto"),
            timeout=2.5,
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
    """Collapse duplicate LAN brand records and prune HA-owned Midea entries in entry.options."""
    opts = getattr(entry, "options", None)
    if not isinstance(opts, Mapping):
        return False
    ha_midea_hosts, ha_midea_macs = _ha_owned_midea_identities(hass)
    updates: dict[str, Any] = {}
    for brand in LAN_BRANDS:
        bcfg = opts.get(brand)
        if not isinstance(bcfg, Mapping):
            continue
        raw_devs = bcfg.get("devices")
        if not isinstance(raw_devs, list) or not raw_devs:
            continue
        devs = [dict(d) for d in raw_devs if isinstance(d, Mapping)]
        if brand == "midea" and (ha_midea_hosts or ha_midea_macs):
            kept = [d for d in devs if not _is_ha_owned_midea(d, ha_midea_hosts, ha_midea_macs)]
        else:
            kept = devs
        deduped = dedup_stored_brand_devices(brand, kept)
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
    next_brand = {"enabled": True, "devices": devs}
    if isinstance(cur.get("cloud_devices"), list) and cur.get("cloud_devices"):
        next_brand["cloud_devices"] = list(cur["cloud_devices"])
    opts[brand] = next_brand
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
    if entry is not None and "homeconnect" in opts:
        update_entry_options(hass, entry, homeconnect=opts.get("homeconnect") or {})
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
                "state": flow["state"],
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
        if isinstance(flow, Mapping) and flow.get("ts") is not None:
            if time.monotonic() - float(flow["ts"]) > 600.0:
                if runtime is not None:
                    runtime._hc_oauth_flow = None
                raise ValueError("OAuth login session expired, please restart OAuth login")
        verifier = _opt_str(raw_cfg.get("code_verifier") or (flow or {}).get("code_verifier"))
        region = _opt_str(raw_cfg.get("region") or (flow or {}).get("region") or _default_hc_region(hass))
        code_or_url = _opt_str(raw_cfg.get("code_or_url") or raw_cfg.get("code") or raw_cfg.get("url"))
        if not verifier or not code_or_url:
            raise ValueError("Please start OAuth login first and paste the redirected code/URL")
        expected_state = _opt_str((flow or {}).get("state") if isinstance(flow, Mapping) else "")
        if expected_state:
            url_state = ""
            if "://" in code_or_url or code_or_url.startswith("?"):
                url_state = _opt_str((parse_qs(urlsplit(code_or_url).query).get("state") or [""])[0])
            cfg_state = _opt_str(raw_cfg.get("state"))
            if url_state and cfg_state and not secrets.compare_digest(url_state, cfg_state):
                raise ValueError("OAuth state mismatch; please restart OAuth login")
            provided_state = url_state or cfg_state
            if not provided_state or not secrets.compare_digest(provided_state, expected_state):
                raise ValueError("OAuth state mismatch; please restart OAuth login")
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

        host = _clean_host(raw_cfg.get("host"), "host", allow_empty=False)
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

    if action == "panasonic_cloud_login":
        from .panasonic_cloud import panasonic_manager

        res = await panasonic_manager(hass, entry).async_login(
            _opt_str(raw_cfg.get("username") or raw_cfg.get("user")),
            str(raw_cfg.get("password") or raw_cfg.get("pass") or ""),
        )
        cur_opts = dict(getattr(entry, "options", None) or opts)
        res["lan_brands"] = build_lan_brands_summary(hass, cur_opts, runtime)
        return res

    if action == "panasonic_cloud_sync":
        from .panasonic_cloud import panasonic_manager

        res = await panasonic_manager(hass, entry).async_sync()
        cur_opts = dict(getattr(entry, "options", None) or opts)
        res["lan_brands"] = build_lan_brands_summary(hass, cur_opts, runtime)
        return res

    if action == "panasonic_cloud_logout":
        from .panasonic_cloud import panasonic_manager

        res = await panasonic_manager(hass, entry).async_logout()
        cur_opts = dict(getattr(entry, "options", None) or opts)
        res["lan_brands"] = build_lan_brands_summary(hass, cur_opts, runtime)
        return res

    if action == "panasonic_cloud_status":
        from .panasonic_cloud import panasonic_manager

        return {"ok": True, "panasonic_account": await panasonic_manager(hass, entry).async_status()}

    if action == "status":
        return {"ok": True, "lan_brands": build_lan_brands_summary(hass, opts, runtime)}

    if action == "scan":
        req_brands = raw_cfg.get("brands")
        if req_brands is not None and (
            isinstance(req_brands, (str, bytes)) or not isinstance(req_brands, Sequence)
        ):
            raise ValueError("brands must be a list of brand identifiers")
        timeout = _scan_timeout(raw_cfg.get("timeout"))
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
            matched = (
                dkey == target_key
                or (bool(target_did) and ddid == target_did)
                or (bool(target_host) and dhost == target_host and (not target_did or not ddid))
            )
            if not matched:
                kept.append(dev)
        if len(kept) != len(devs):
            cloud_devs = list(cur.get("cloud_devices") or ()) if isinstance(cur.get("cloud_devices"), list) else []
            new_bcfg: dict[str, Any] = {
                "enabled": bool(kept or cloud_devs) and bool(cur.get("enabled", True)),
                "devices": kept,
            }
            if cloud_devs:
                new_bcfg["cloud_devices"] = cloud_devs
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
        cloud_devs = list(cur.get("cloud_devices") or ()) if isinstance(cur.get("cloud_devices"), list) else []
        enabled_val = msg.get("enabled") if "enabled" in msg and msg["enabled"] is not None else raw_cfg.get("enabled", True)
        new_bcfg = {"enabled": bool(enabled_val), "devices": devs}
        if cloud_devs:
            new_bcfg["cloud_devices"] = cloud_devs
        if new_bcfg != cur and (cur or devs or cloud_devs or new_bcfg["enabled"]):
            opts[brand] = new_bcfg
            if entry is not None:
                update_entry_options(hass, entry, **{brand: new_bcfg})
        return {"ok": True, "lan_brands": build_lan_brands_summary(hass, opts, runtime)}

    if action == "connect_ready":
        scan = await async_scan_lan_brands(hass, opts, brands=LAN_BRANDS, timeout=_scan_timeout(raw_cfg.get("timeout")))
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
