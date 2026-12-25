"""Adapter between the integration and the UniHome stack (``unihome.*``).

The whole stack (bus, transports, router, core Hub, BLE adapter) is built by
:func:`unihome.stack.build_stack` and runs in HA's event loop. Every ``unihome`` name the
integration touches is imported here, lazily, so a missing package gives
``ConfigEntryNotReady`` instead of an import error at HA start.
"""
from __future__ import annotations



import asyncio
import contextlib
import importlib
import logging
import os
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from .._util import maybe_await, run_blocking
_LOG = logging.getLogger(__name__)
class StackUnavailable(Exception):
    """``unihome`` package or its stack builder cannot be imported / built."""
def default_stack_factory() -> Callable[..., Any]:
    try:
        from unihome.stack import build_stack
    except ImportError as e:
        raise StackUnavailable(f"unihome.stack not importable: {e}") from e
    return build_stack
def new_bus() -> Any:
    from unihome.core.bus import EventBus

    return EventBus()
def bus_topics() -> tuple[str, str, str, str]:
    from unihome.core import bus as t

    return t.PROP, t.EVENT, t.AVAILABILITY, t.DEVICES
def prop_key(did: str, siid: int, piid: int) -> Any:
    from unihome.core.types import PropKey

    return PropKey(did, siid, piid)
# ------------------------------------------------------------------ options

CENTRAL_SSH_KNOWN_HOSTS = "unihome_central_ssh_known_hosts"
def central_ssh_known_hosts(config_dir: str | None) -> str:
    """UniHome's own SSH host-key file under ``<config>/.storage`` (kept across restarts and
    container updates, unlike ``~/.ssh`` in the HA container). Empty without a config dir."""
    if not config_dir:
        return ""
    import os

    return os.path.join(str(config_dir), ".storage", CENTRAL_SSH_KNOWN_HOSTS)
def _apply_haier_locks_to_platforms(platforms: dict[str, Any], raw_locks: Any) -> None:
    if not isinstance(raw_locks, Mapping) or not raw_locks:
        return
    haier_plat = platforms.get("haier")
    if not isinstance(haier_plat, Mapping):
        return
    trans = haier_plat.get("transports")
    if not isinstance(trans, Mapping):
        return
    lan_list = trans.get("lan")
    if not isinstance(lan_list, list):
        return
    norm_locks: dict[str, bool] = {}
    for k, v in raw_locks.items():
        s = str(k or "").strip()
        if not s:
            continue
        bv = bool(v)
        s_up = s.upper()
        norm_locks[s] = bv
        norm_locks[s_up] = bv
        norm_locks[s_up.replace(":", "").replace("-", "")] = bv
    for dev_opt in lan_list:
        if not isinstance(dev_opt, dict):
            continue
        mac = str(dev_opt.get("mac") or "").strip()
        mac_u = mac.replace(":", "").replace("-", "").upper()
        host = str(dev_opt.get("host") or "").strip()
        did_mac = f"haier:{mac}" if mac else ""
        did_mac_u = f"haier:{mac_u}" if mac_u else ""
        did_host = f"haier:{host}" if host else ""
        for cand in (did_mac, did_mac_u, did_host, mac, mac_u, host):
            if cand and cand in norm_locks:
                dev_opt["dual_heater_lock"] = norm_locks[cand]
                break
            if cand and cand.upper() in norm_locks:
                dev_opt["dual_heater_lock"] = norm_locks[cand.upper()]
                break
_BT_PROXY_YAML_RE = re.compile(r"(?m)^bluetooth_proxy\s*:")
def _scan_yaml_bt_proxies(yaml_dir: str) -> list[dict[str, Any]]:
    """Return proxy dicts for YAML nodes under *yaml_dir* that declare ``bluetooth_proxy:``."""
    if not yaml_dir:
        return []
    try:
        from unihome.platforms.esphome import scan_yaml_dir

        specs = scan_yaml_dir(yaml_dir)
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for spec in specs:
        if getattr(spec, "official_active", False):
            continue
        host = str(getattr(spec, "host", "") or "").strip()
        ypath = str(getattr(spec, "yaml_path", "") or "").strip()
        if not host or not ypath:
            continue
        try:
            content = Path(ypath).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if not _BT_PROXY_YAML_RE.search(content):
            continue
        pid = str(getattr(spec, "node_id", "") or getattr(spec, "name", "") or "").strip()
        row: dict[str, Any] = {"host": host, "port": int(getattr(spec, "port", 6053) or 6053)}
        if pid:
            row["proxy_id"] = pid
            row["name"] = pid
        if getattr(spec, "noise_psk", None):
            row["noise_psk"] = str(spec.noise_psk)
        out.append(row)
    return out
def to_stack_options(
    options: Mapping[str, Any],
    *,
    config_dir: str | None = None,
    discovered_bt_proxies: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """HA config-entry options (see const.DEFAULT_OPTIONS) -> ``build_stack`` options."""
    from unihome.stack import DEFAULT_XIAOMIHUB_HOST, DEFAULT_XIAOMIHUB_PORT

    from ..ecosystems.aqara import platform_options
    from .settings import router_overrides

    transports: dict[str, Any] = {}
    raw_transports = options.get("transports")
    if isinstance(raw_transports, Mapping):
        for kind, body in raw_transports.items():
            if not isinstance(body, Mapping):
                transports[kind] = {"enabled": None}
                continue
            enabled = body.get("enabled")
            row: dict[str, Any] = {"enabled": enabled if isinstance(enabled, bool) else None}
            if isinstance(body.get("priority"), int) and not isinstance(body.get("priority"), bool):
                row["priority"] = body["priority"]
            if isinstance(body.get("options"), Mapping):
                row["options"] = dict(body["options"])
            transports[kind] = row
    # miio LAN push subscription; subscriber id uses the persistent install id
    lan = transports.setdefault("miio_lan", {"enabled": None})
    lan_opts = dict(lan.get("options") or {})
    lan_opts["subscribe"] = bool(options.get("lan_subscribe", True))
    lan_opts.setdefault("max_inflight", 2)
    if options.get("central_client_id"):
        lan_opts["client_id"] = str(options["central_client_id"])
    lan["options"] = lan_opts
    cssh = options.get("central_ssh")
    if isinstance(cssh, Mapping) and cssh.get("enabled") and cssh.get("host"):
        cm = transports.setdefault("central_mips", {"enabled": None})
        ssh_opts = dict(cssh)
        kh = central_ssh_known_hosts(config_dir)
        if kh:
            ssh_opts["known_hosts"] = kh
        cm.setdefault("options", {})["ssh"] = ssh_opts
    if options.get("central_client_id"):
        cm = transports.setdefault("central_mips", {"enabled": None})
        cm.setdefault("options", {}).setdefault("client_id", str(options["central_client_id"]))
    esp_opt = options.get("esphome")
    if isinstance(esp_opt, Mapping) and bool(esp_opt.get("enabled", True)):
        mesh_tr = transports.get("esphome_mesh")
        mesh_opts = dict(mesh_tr.get("options") or {}) if isinstance(mesh_tr, Mapping) else {}
        if not mesh_opts.get("proxies"):
            yaml_dir = str(esp_opt.get("yaml_dir") or "").strip()
            bt_proxies: Iterable[Mapping[str, Any]]
            if discovered_bt_proxies is not None:
                bt_proxies = discovered_bt_proxies
            elif yaml_dir:
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    bt_proxies = _scan_yaml_bt_proxies(yaml_dir)
                else:
                    bt_proxies = ()
            else:
                bt_proxies = ()
            configured_proxies: list[tuple[Mapping[str, Any], bool]] = [
                (p, True) for p in (esp_opt.get("proxies") or ()) if isinstance(p, Mapping)
            ]
            auto_proxies: list[tuple[Mapping[str, Any], bool]] = [
                (p, False) for p in bt_proxies if isinstance(p, Mapping)
            ]
            if not configured_proxies and not auto_proxies and not yaml_dir:
                auto_proxies = [
                    (p, False) for p in (esp_opt.get("nodes") or ()) if isinstance(p, Mapping)
                ]
            proxies_out: list[dict[str, Any]] = []
            seen_keys: set[str] = set()
            for p, is_user_cfg in configured_proxies + auto_proxies:
                if p.get("enabled") is False:
                    continue
                if not is_user_cfg and bool(p.get("official_active")):
                    continue
                host = str(p.get("host") or "").strip()
                if not host:
                    continue
                p_port = int(p.get("port") or 6053)
                pid = str(p.get("proxy_id") or p.get("node_id") or p.get("name") or "").strip()
                dedupe = pid or f"{host}:{p_port}"
                if dedupe in seen_keys:
                    continue
                seen_keys.add(dedupe)
                row_p: dict[str, Any] = {"host": host, "port": p_port}
                if pid:
                    row_p["proxy_id"] = pid
                    row_p["name"] = str(p.get("name") or pid)
                if p.get("noise_psk"):
                    row_p["noise_psk"] = str(p["noise_psk"])
                if p.get("mac"):
                    row_p["mac"] = str(p["mac"]).strip().upper()
                proxies_out.append(row_p)
            if proxies_out:
                mesh_opts["proxies"] = proxies_out
        if config_dir:
            mesh_opts.setdefault("state_path", os.path.join(str(config_dir), ".storage", "unihome_mesh_state.json"))
        mesh_opts.setdefault("allow_shared_manager", True)
        mesh_tr = transports.setdefault("esphome_mesh", {"enabled": None})
        mesh_tr["options"] = mesh_opts
    raw_xh = options.get("xiaomihub")
    xh = raw_xh if isinstance(raw_xh, Mapping) else {}
    gateways = [dict(g) for g in options.get("gateways") or () if isinstance(g, Mapping) and g.get("host")]
    raw_pins = options.get("central_pins")
    central_pins = (
        {str(k): dict(v) for k, v in raw_pins.items() if isinstance(v, Mapping)}
        if isinstance(raw_pins, Mapping)
        else {}
    )
    raw_ble = options.get("ble")
    ble_opts: dict[str, Any] = dict(raw_ble) if isinstance(raw_ble, Mapping) else {}
    ble_opts.setdefault("enabled", True)
    if "ble_local_radio" in options:
        ble_opts["local_radio"] = bool(options.get("ble_local_radio"))
    else:
        ble_opts.setdefault("local_radio", False)
    for k in (
        "publish_rssi",
        "accept_unknown_plain",
        "accept_bthome_plain",
        "dedup_window",
        "xiaomihub_topic_prefix",
        "catalog",
    ):
        if f"ble_{k}" in options:
            ble_opts[k] = options[f"ble_{k}"]
    if "ble_accept_unknown_plain" not in options and (not isinstance(raw_ble, Mapping) or "accept_unknown_plain" not in raw_ble):
        ble_opts["accept_unknown_plain"] = bool(options.get("ble_auto_discover_join", True))
    platforms = platform_options(options)
    _apply_haier_locks_to_platforms(platforms, options.get("haier_locks"))
    return {
        "transports": transports,
        "xiaomihub": {"host": str(xh.get("host") or DEFAULT_XIAOMIHUB_HOST),
                      "port": int(xh.get("mqtt_port") or DEFAULT_XIAOMIHUB_PORT)},
        "gateways": gateways,
        "central": {"pins": central_pins},
        "ble": ble_opts,
        "router": router_overrides(options),
        "platforms": platforms,
    }
class DiscoveredCentralHubs:
    """:class:`unihome.stack.ZeroconfBrowser` backed by HA's own zeroconf instance + stored hosts.

    Reads ``options["central_hosts"]`` and HA's shared Zeroconf cache for ``_miot-central._tcp``
    (zero extra sockets; never advertises)."""

    def __init__(
        self,
        hosts: list[Mapping[str, Any]],
        *,
        hass: Any = None,
        account: Any = None,
        probe: Callable[[str, int], Awaitable[bool]] | None = None,
    ) -> None:
        self._hosts = [dict(h) for h in hosts if h.get("host")]
        self._hass = hass
        self._account = account
        self._probe = probe
        self._standby_hosts: set[str] = set()

    @staticmethod
    def _load_stack_discovery_symbols() -> tuple[str, Any]:
        from unihome.stack import CENTRAL_SERVICE, ServiceRecord

        return CENTRAL_SERVICE, ServiceRecord

    async def browse(self, service_type: str, timeout: float = 3.0) -> list[Any]:
        CENTRAL_SERVICE, ServiceRecord = await run_blocking(self._hass, self._load_stack_discovery_symbols)

        if service_type != CENTRAL_SERVICE:
            return []
        mdns_recs = await self._from_ha_zeroconf(service_type, timeout)
        mdns_hosts = {str(rec.host).strip() for rec in mdns_recs if getattr(rec, "host", None)}
        out: list[Any] = list(mdns_recs)
        seen_hp = {(str(rec.host).strip(), int(rec.port)) for rec in mdns_recs if getattr(rec, "host", None)}
        for h in self._hosts:
            host = str(h["host"]).strip()
            if not host:
                continue
            if not h.get("manual") and host in self._standby_hosts:
                continue
            port = int(h.get("port") or 18883)
            if port == 18883 and host in mdns_hosts:
                continue
            if (host, port) in seen_hp:
                continue
            seen_hp.add((host, port))
            out.append(ServiceRecord(name=str(h.get("name") or host), host=host, port=port))
        if not out and self._hass is not None and self._account is not None and callable(self._probe):
            out.extend(await self._from_account_central_candidates(seen_hp))
        return out

    async def _from_account_central_candidates(self, seen_hp: set[tuple[str, int]]) -> list[Any]:
        """Fallback TCP probe for cloud-known Xiaomi Central Hubs / built-in router hubs when mDNS is isolated."""
        _central_svc, ServiceRecord = await run_blocking(self._hass, self._load_stack_discovery_symbols)

        devs_fn = getattr(self._account, "devices", None)
        if not callable(devs_fn) or not callable(self._probe):
            return []
        candidates: list[tuple[str, int, str]] = []
        for dev in devs_fn() or ():
            ip = str(getattr(dev, "ip", "") or "").strip()
            if not ip or ip.startswith("127."):
                continue
            model = str(getattr(dev, "model", "") or "").strip().lower()
            name = str(getattr(dev, "name", "") or ip).strip()
            if model.startswith("xiaomi.gateway.hub"):
                ports = (8883, 18883)
            elif ".router." in model or model.startswith(("xiaomi.wifispeaker.", "xiaomi.screen.")):
                ports = (18883,)
            else:
                continue
            for pt in ports:
                if (ip, pt) not in seen_hp:
                    candidates.append((ip, pt, name))
            if len(candidates) >= 8:
                break
        if not candidates:
            return []

        async def _check(ip_s: str, pt_i: int, nm_s: str) -> Any | None:
            try:
                if await asyncio.wait_for(self._probe(ip_s, pt_i), timeout=0.6):
                    return ServiceRecord(name=nm_s, host=ip_s, port=pt_i)
            except Exception:
                return None
            return None

        found = await asyncio.gather(*(_check(ip_s, pt_i, nm_s) for ip_s, pt_i, nm_s in candidates))
        recs: list[Any] = []
        for rec in found:
            if rec is not None and (rec.host, rec.port) not in seen_hp:
                seen_hp.add((rec.host, rec.port))
                recs.append(rec)
        return recs

    @staticmethod
    def _load_zeroconf_deps() -> tuple[Any, ...]:
        import socket
        from homeassistant.components.zeroconf import async_get_async_instance
        from zeroconf import DNSPointer, ServiceStateChange
        from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo
        from unihome.stack import ServiceRecord
        from unihome.transports.central_mips.mdns import decode_profile

        return (
            socket,
            async_get_async_instance,
            DNSPointer,
            ServiceStateChange,
            AsyncServiceBrowser,
            AsyncServiceInfo,
            ServiceRecord,
            decode_profile,
        )

    async def _from_ha_zeroconf(self, service_type: str, timeout: float) -> list[Any]:
        self._standby_hosts = set()
        if self._hass is None:
            return []
        try:
            (
                socket,
                async_get_async_instance,
                DNSPointer,
                ServiceStateChange,
                AsyncServiceBrowser,
                AsyncServiceInfo,
                ServiceRecord,
                decode_profile,
            ) = await run_blocking(self._hass, self._load_zeroconf_deps)
        except Exception:
            return []
        try:
            azc = await async_get_async_instance(self._hass)
            zc = getattr(azc, "zeroconf", azc)
            stype = service_type if service_type.endswith(".") else f"{service_type}."
            names: list[str] = []
            seen_names: set[str] = set()
            for entry in zc.cache.async_entries_with_name(stype):
                if isinstance(entry, DNSPointer) and entry.alias not in seen_names:
                    seen_names.add(entry.alias)
                    names.append(entry.alias)

            async def _resolve_records(target_names: list[str], *, force_request: bool = False) -> tuple[list[Any], set[str]]:
                recs: list[Any] = []
                sb: set[str] = set()
                for name in target_names:
                    info = AsyncServiceInfo(stype, name)
                    if force_request or not info.load_from_cache(zc):
                        await info.async_request(zc, 1500)
                    props = info.properties or {}
                    raw_prof = props.get(b"profile") or props.get("profile")
                    addrs = [
                        ip
                        for a in (info.addresses or ())
                        if len(a) == 4 and not (ip := socket.inet_ntoa(a)).startswith("127.")
                    ]
                    if raw_prof is not None:
                        prof_s = raw_prof.decode("utf-8", "ignore") if isinstance(raw_prof, (bytes, bytearray)) else str(raw_prof)
                        prof = decode_profile(prof_s)
                        if prof is not None and not prof.usable:
                            sb.update(addrs)
                            continue
                    if addrs:
                        ip = addrs[0]
                        port = int(info.port or 8883)
                        label = name.removesuffix(f".{stype}").removesuffix(f".{service_type}")
                        recs.append(ServiceRecord(name=label or ip, host=ip, port=port))
                return recs, sb

            async def _browse_names(existing: list[str]) -> list[str]:
                found_ev = asyncio.Event()
                discovered: list[str] = list(existing)
                seen_disc = set(existing)

                def _on_state(
                    zeroconf: Any,
                    service_type: str,
                    name: str,
                    state_change: Any,
                    **_kwargs: Any,
                ) -> None:
                    if state_change in (ServiceStateChange.Added, ServiceStateChange.Updated):
                        if name not in seen_disc:
                            seen_disc.add(name)
                            discovered.append(name)
                        found_ev.set()

                browser = AsyncServiceBrowser(zc, [stype], handlers=[_on_state])
                try:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(found_ev.wait(), min(max(timeout, 0.3), 1.5))
                        await asyncio.sleep(0.15)
                finally:
                    await browser.async_cancel()
                return discovered

            had_cached = bool(names)
            if not names:
                names = await _browse_names(names)
            records, standby = await _resolve_records(names, force_request=False)
            if not records and had_cached:
                # Cached names produced no usable primary hubs (e.g. standby promotion); force-refresh & browse.
                records, standby = await _resolve_records(names, force_request=True)
                if not records:
                    names = await _browse_names(names)
                    records, standby = await _resolve_records(names, force_request=True)
            self._standby_hosts = standby
            return records
        except Exception as exc:
            self._standby_hosts = set()
            _LOG.debug("HA zeroconf cache lookup for %s failed: %s", service_type, type(exc).__name__)
            return []
def _preload_sync_resources(options: Mapping[str, Any] | None = None) -> None:
    """Warm shipped JSON data files and enabled ecosystem modules off the HA event loop."""
    import importlib

    core_mods = [
        "unihome.router",
        "unihome.core.hub",
        "unihome.ble",
        "unihome.platforms",
        "unihome.core.customizes.apply",
        "unihome.core.customizes.converters",
        "unihome.core.customizes.hints",
        "unihome.core.customizes.spec_patch",
        "unihome.core.customizes.store",
    ]
    if options is None:
        core_mods.extend((
            "unihome.core.customizes.miio2miot",
            "unihome.transports.gateway_root.converters.catalog",
            "unihome.transports.gateway_root",
            "unihome.transports.xiaomihub",
            "unihome.transports.xiaomihub.link",
            "unihome.transports.central_mips",
            "unihome.transports.miio_lan",
            "unihome.transports.cloud",
            "unihome.platforms.aqara",
            "unihome.platforms.esphome",
            "unihome.platforms.haier",
            "unihome.platforms.matter_bridge",
            "unihome.platforms.sgcc",
            "unihome.platforms.zhonghong",
            "unihome.transports.esphome_mesh",
        ))
        load_esphome_api = True
        gw_on = True
        miio_on = True
    else:
        esp = options.get("esphome")
        esp_on = True if esp is None else (isinstance(esp, Mapping) and bool(esp.get("enabled", True)))
        tr = options.get("transports") if isinstance(options.get("transports"), Mapping) else {}

        def _tr_enabled(kind: str) -> Any:
            row = tr.get(kind) if isinstance(tr, Mapping) else None
            return row.get("enabled") if isinstance(row, Mapping) else None

        if _tr_enabled("xiaomihub") is not False:
            core_mods.extend(("unihome.transports.xiaomihub", "unihome.transports.xiaomihub.link"))
        if _tr_enabled("central_mips") is not False:
            core_mods.append("unihome.transports.central_mips")
        miio_exp = _tr_enabled("miio_lan")
        if miio_exp is not False:
            core_mods.append("unihome.transports.miio_lan")
        if not (_tr_enabled("cloud_http") is False and _tr_enabled("cloud_mqtt") is False):
            core_mods.append("unihome.transports.cloud")

        gw_exp = _tr_enabled("gateway_root")
        has_gw = any(isinstance(g, Mapping) and g.get("host") for g in (options.get("gateways") or ()))
        gw_on = (gw_exp is True) or (gw_exp is not False and has_gw)
        miio_on = (miio_exp is True) or (miio_exp is not False and bool(options.get("miio_devices")))
        aq = options.get("aqara")
        aq_on = bool(options.get("aqara_hubs")) or (
            isinstance(aq, Mapping) and (aq.get("enabled") is True or bool(aq.get("hosts") or aq.get("lan_password")))
        )
        haier = options.get("haier")
        haier_on = isinstance(haier, Mapping) and (bool(haier.get("enabled")) or bool(haier.get("devices")))
        pana = options.get("panasonic")
        pana_on = isinstance(pana, Mapping) and (
            bool(pana.get("enabled")) or bool(pana.get("devices")) or bool(pana.get("cloud_devices"))
        )
        zh = options.get("zhonghong")
        zh_on = isinstance(zh, Mapping) and bool(zh.get("enabled") or zh.get("host"))
        sgcc = options.get("sgcc")
        sgcc_on = isinstance(sgcc, Mapping) and bool(sgcc.get("enabled") or sgcc.get("account"))
        eco = options.get("ecosystems")
        mb = eco.get("matter_bridge") if isinstance(eco, Mapping) else None
        mb_on = isinstance(mb, Mapping) and bool(mb.get("enabled"))
        mesh_exp = _tr_enabled("esphome_mesh")
        mesh_on = esp_on and (
            (isinstance(esp, Mapping) and bool(esp.get("proxies") or esp.get("nodes") or esp.get("yaml_dir")))
            or mesh_exp is True
        )
        if miio_on:
            core_mods.append("unihome.core.customizes.miio2miot")
        if gw_on:
            core_mods.extend(("unihome.transports.gateway_root.converters.catalog", "unihome.transports.gateway_root"))
        if aq_on:
            core_mods.append("unihome.platforms.aqara")
        if esp_on:
            core_mods.append("unihome.platforms.esphome")
        if mesh_on:
            core_mods.append("unihome.transports.esphome_mesh")
        if options.get("ble_ssh_proxies"):
            core_mods.append("unihome.ble.router_ssh_proxy")
        if haier_on:
            core_mods.append("unihome.platforms.haier")
        if pana_on:
            core_mods.append("unihome.platforms.panasonic")
        if mb_on:
            core_mods.append("unihome.platforms.matter_bridge")
        if sgcc_on:
            core_mods.append("unihome.platforms.sgcc")
        if zh_on:
            core_mods.append("unihome.platforms.zhonghong")
        lb_cfg = (eco.get("lan_brands") if isinstance(eco, Mapping) else None) or options.get("lan_brands")
        if isinstance(lb_cfg, Mapping):
            for brand_key, item in lb_cfg.items():
                brand = str(item.get("brand") if isinstance(item, Mapping) else brand_key).strip().lower()
                if brand.isidentifier() and (not isinstance(item, Mapping) or item.get("enabled", True)):
                    core_mods.append(f"unihome.platforms.{brand}")
        elif isinstance(lb_cfg, list):
            for item in lb_cfg:
                if isinstance(item, Mapping) and item.get("enabled", True):
                    brand = str(item.get("brand") or "").strip().lower()
                    if brand.isidentifier():
                        core_mods.append(f"unihome.platforms.{brand}")
        load_esphome_api = esp_on

    for mod in core_mods:
        with contextlib.suppress(Exception):
            loaded = importlib.import_module(mod)
            lazy = getattr(loaded, "_LAZY_EXPORTS", None)
            if isinstance(lazy, Mapping):
                seen_subs: set[str] = set()
                for target in lazy.values():
                    sub = target[0] if isinstance(target, tuple) else target
                    if isinstance(sub, str) and sub not in seen_subs:
                        seen_subs.add(sub)
                        with contextlib.suppress(Exception):
                            importlib.import_module(sub, mod)
                for exp_name in lazy:
                    with contextlib.suppress(Exception):
                        getattr(loaded, exp_name)
    if load_esphome_api:
        with contextlib.suppress(ImportError):
            importlib.import_module("unihome.platforms.esphome.native_client")
        with contextlib.suppress(Exception):
            importlib.import_module("custom_components.unihome.bridges.esphome")
    try:
        from unihome.core.spec_store import get_spec_store

        spec_store = get_spec_store()
        if spec_store.available:
            spec_store.stats()
    except Exception:
        pass
    try:
        from unihome.core.customizes.store import _use_rodata as _cust_use_rodata, load_customizes

        if not _cust_use_rodata():
            load_customizes()
    except Exception:
        pass
    if miio_on:
        try:
            from unihome.core.customizes.miio2miot import _use_rodata as _miio_use_rodata, for_model

            if not _miio_use_rodata():
                for_model("_preload_")
        except Exception:
            pass
    try:
        from unihome.core.customizes.product_names import (
            _use_rodata_product_names,
            load_product_names,
        )

        if not _use_rodata_product_names():
            load_product_names()
    except Exception:
        pass
    if gw_on:
        try:
            from unihome.transports.gateway_root.converters import catalog as xg3_catalog

            if not xg3_catalog._use_rodata():
                xg3_catalog.load()
        except Exception:
            pass
    try:
        from ..runtime import integration_version
        integration_version()
    except Exception:
        pass


def default_spec_loader(
    session: Any,
    cache_dir: str | None,
    patch_file: str | None = None,
    *,
    options: Mapping[str, Any] | None = None,
    miio2miot_file: str | None = None,
) -> Any:
    from unihome.core.spec import HttpSpecFetcher, SpecLoader

    _preload_sync_resources(options)
    loader = SpecLoader(HttpSpecFetcher(session) if session is not None else None, cache_dir)
    # Apply shipped MIoT spec patches together with any user-provided patch & miio2miot files.
    loader.patch_paths = (patch_file,) if patch_file else ()
    if miio2miot_file is None and patch_file:
        cand = Path(patch_file).with_name("unihome_miio2miot.json")
        miio2miot_file = str(cand)
    loader.miio2miot_paths = (miio2miot_file,) if miio2miot_file else ()
    reload_spec_patches(loader)
    return loader


def _patches_equal(cur: Any, new: Any) -> bool:
    if cur is None:
        return False
    if cur is new:
        return True
    return (
        getattr(cur, "patches", None) == getattr(new, "patches", None)
        and getattr(cur, "_rodata_shipped", None) == getattr(new, "_rodata_shipped", None)
        and getattr(cur, "errors", None) == getattr(new, "errors", None)
    )


def _apply_patches_preserving_unreloadable(loader: Any, patches: Any) -> None:
    if _patches_equal(getattr(loader, "patches", None), patches):
        return
    specs_map = getattr(loader, "_specs", None)
    preserved: dict[str, Any] = {}
    if (
        isinstance(specs_map, dict)
        and specs_map
        and getattr(loader, "_fetcher", None) is None
        and getattr(loader, "_dir", None) is None
    ):
        # Offline/memory-only loaders (no fetcher or disk cache) cannot re-load specs added via add()/prime().
        preserved = dict(specs_map)
    loader.set_patches(patches)
    if preserved and isinstance(getattr(loader, "_specs", None), dict):
        for urn, spec in preserved.items():
            loader._specs.setdefault(urn, spec)


def _reload_miio2miot_for_loader(loader: Any) -> None:
    m2m_paths = tuple(getattr(loader, "miio2miot_paths", ()) or ())
    if not m2m_paths:
        p_paths = tuple(getattr(loader, "patch_paths", ()) or ())
        if p_paths:
            m2m_paths = tuple(str(Path(p).with_name("unihome_miio2miot.json")) for p in p_paths if p)
    if m2m_paths:
        from unihome.core.customizes.miio2miot import load_overlay_file

        load_overlay_file(*m2m_paths)


def reload_spec_patches(loader: Any) -> int | None:
    """Read the patch & miio2miot files again (setup and "refresh spec"); number of patched urns."""
    _reload_miio2miot_for_loader(loader)
    if not hasattr(loader, "set_patches") or not hasattr(loader, "patch_paths"):
        return None
    from unihome.core.customizes.spec_patch import load_patches

    patches = load_patches(*loader.patch_paths, lazy_shipped=True)
    _apply_patches_preserving_unreloadable(loader, patches)
    return len(patches)


async def async_reload_spec_patches(loader: Any) -> int | None:
    """:func:`reload_spec_patches` with the file reads off the event loop."""
    await asyncio.to_thread(_reload_miio2miot_for_loader, loader)
    if not hasattr(loader, "set_patches") or not hasattr(loader, "patch_paths"):
        return None
    patch_paths = tuple(loader.patch_paths or ())
    from unihome.core.customizes.spec_patch import load_patches

    patches = await asyncio.to_thread(load_patches, *patch_paths, lazy_shipped=True)
    _apply_patches_preserving_unreloadable(loader, patches)
    return len(patches)


def make_providers(*, account: Any, options: Mapping[str, Any], spec_loader: Any,
                   overrides: Any = None, probe: Any = None, config_dir: str | None = None,
                   hass: Any = None, entry: Any = None, aqara_cloud_api: Any = None) -> Any:
    from unihome.account_providers import ha_xiaomi_home_ca_paths

    from ..ecosystems.aqara import lan_password
    from unihome.stack import Providers

    try:
        bindkeys = account.key_provider() if account is not None else None
    except ImportError:
        bindkeys = None

    aqara_cloud = aqara_cloud_api
    if aqara_cloud is None and account is not None:
        cand = getattr(account, "aqara_cloud_api", None)
        if callable(cand):
            aqara_cloud = cand
        else:
            cand2 = getattr(account, "aqara_cloud", None)
            if callable(cand2):
                aqara_cloud = cand2

    def _persist(key: str, value: Any) -> None:
        if hass is None or entry is None:
            return
        rt = getattr(entry, "runtime_data", None)
        cfg = getattr(hass, "config_entries", None)
        upd = getattr(cfg, "async_update_entry", None) if cfg is not None else None
        if key == "central_pins":
            pins_copy = (
                {str(k): dict(v) for k, v in value.items() if isinstance(v, Mapping)}
                if isinstance(value, Mapping)
                else {}
            )
            existing_opts = getattr(entry, "options", None) or {}
            cur_pins = existing_opts.get("central_pins")
            if (isinstance(cur_pins, Mapping) and dict(cur_pins) == pins_copy) or (cur_pins is None and not pins_copy):
                return
            if rt is not None and isinstance(getattr(rt, "applied_options", None), dict):
                rt.applied_options["central_pins"] = dict(pins_copy)
            if callable(upd):
                upd(entry, options={**dict(existing_opts), "central_pins": pins_copy})
        elif key == "haier_locks":
            existing_opts = dict(getattr(entry, "options", None) or {})
            raw_cur = existing_opts.get("haier_locks")
            merged_locks = (
                {str(k): bool(v) for k, v in raw_cur.items()}
                if isinstance(raw_cur, Mapping)
                else {}
            )
            if isinstance(value, Mapping):
                for k, v in value.items():
                    merged_locks[str(k)] = bool(v)
            if (isinstance(raw_cur, Mapping) and dict(raw_cur) == merged_locks) or (not raw_cur and not merged_locks):
                return
            if rt is not None and isinstance(getattr(rt, "applied_options", None), dict):
                rt.applied_options["haier_locks"] = dict(merged_locks)
            if callable(upd):
                upd(entry, options={**existing_opts, "haier_locks": merged_locks})
        elif key == "haier_models" and isinstance(value, Mapping):
            existing_opts = dict(getattr(entry, "options", None) or {})
            raw_haier = existing_opts.get("haier")
            if isinstance(raw_haier, Mapping) and isinstance(raw_haier.get("devices"), list):
                norm_models = {
                    str(k).removeprefix("haier:").replace(":", "").replace("-", "").strip().upper(): str(v).strip()
                    for k, v in value.items()
                    if v
                }
                new_devs = []
                changed_any = False
                for item in raw_haier["devices"]:
                    if not isinstance(item, Mapping):
                        continue
                    d_copy = dict(item)
                    mac_k = str(d_copy.get("mac") or "").replace(":", "").replace("-", "").strip().upper()
                    if mac_k in norm_models and d_copy.get("model") != norm_models[mac_k]:
                        d_copy["model"] = norm_models[mac_k]
                        changed_any = True
                    new_devs.append(d_copy)
                if changed_any:
                    new_haier = {**dict(raw_haier), "devices": new_devs}
                    if rt is not None and isinstance(getattr(rt, "applied_options", None), dict):
                        rt.applied_options["haier"] = dict(new_haier)
                    if callable(upd):
                        upd(entry, options={**existing_opts, "haier": new_haier})
        elif key == "haier_digital_model" and isinstance(value, Mapping):
            from ..ecosystems.haier_cloud import async_apply_live_haier_profile, haier_manager

            model = str(value.get("model") or "").strip()
            title = str(value.get("title") or model).strip()
            attrs = value.get("attrs") or ()
            spawn_fn = getattr(rt, "_spawn", None)
            if not callable(spawn_fn):
                spawn_fn = getattr(hass, "async_create_task", None)
            if model and attrs and callable(spawn_fn):
                spawn_fn(haier_manager(hass, entry).async_save_digital_model(model, title, attrs))
            if value.get("schema_changed") and rt is not None and callable(spawn_fn):
                did = str(value.get("did") or "").strip()
                spawn_fn(
                    async_apply_live_haier_profile(
                        rt,
                        model,
                        did=did,
                        fallback_loader=spec_loader,
                    )
                )

    haier_getter = None
    haier_cloud_ctx = None
    pana_cloud_ctx = None
    if hass is not None and entry is not None:
        from ..ecosystems.haier_cloud import haier_manager
        from ..ecosystems.panasonic_cloud import panasonic_manager

        mgr = haier_manager(hass, entry)
        haier_getter = mgr.async_refresh_local_key
        haier_cloud_ctx = mgr.async_cloud_context
        pana_cloud_ctx = panasonic_manager(hass, entry).async_cloud_session

    return Providers(
        tokens=account,
        cert=account,
        bindkeys=bindkeys,
        zeroconf=DiscoveredCentralHubs(list(options.get("central_hosts") or []), hass=hass, account=account, probe=probe),
        probe=probe,
        spec_loader=spec_loader,
        overrides=overrides,
        persist=_persist if (hass is not None and entry is not None) else None,
        root_ca_paths=tuple(ha_xiaomi_home_ca_paths(config_dir)) if config_dir else (),
        aqara_lan_passwords=lan_password(options),
        aqara_cloud_api=aqara_cloud,
        haier_key=haier_getter,
        haier_cloud=haier_cloud_ctx,
        panasonic_cloud=pana_cloud_ctx,
    )


async def build(factory: Callable[..., Any], options: Mapping[str, Any], bus: Any, providers: Any,
                parts: Any = None, *, config_dir: str | None = None) -> Any:
    kw = {"parts": parts} if parts is not None else {}
    esp_opt = options.get("esphome")
    bt_proxies: Iterable[Mapping[str, Any]] | None = None
    if isinstance(esp_opt, Mapping) and bool(esp_opt.get("enabled", True)):
        yaml_dir = str(esp_opt.get("yaml_dir") or "").strip()
        if yaml_dir:
            bt_proxies = await asyncio.to_thread(_scan_yaml_bt_proxies, yaml_dir)
        await asyncio.to_thread(importlib.import_module, "unihome.transports.esphome_mesh")
    try:
        stack = await maybe_await(
            factory(
                to_stack_options(options, config_dir=config_dir, discovered_bt_proxies=bt_proxies),
                bus,
                providers,
                **kw,
            )
        )
    except (ImportError, RuntimeError) as e:
        raise StackUnavailable(str(e)) from e
    if getattr(stack, "hub", None) is None:
        raise StackUnavailable("stack has no hub")
    return stack


# ------------------------------------------------------------------ status

def kind_str(kind: Any) -> str:
    if type(kind) is str:
        return kind
    return getattr(kind, "value", None) or str(kind)


def health_rows(stack: Any) -> list[dict[str, Any]]:
    """One row per transport kind: decision (enabled/source/reason) + aggregated live health."""
    live: dict[str, dict[str, Any]] = {}
    for t in getattr(stack, "transports", None) or []:
        h = getattr(t, "health", None)
        if h is None:
            continue
        k = kind_str(getattr(t, "kind", getattr(h, "kind", "?")))
        rtt_ms = getattr(h, "rtt_ms_ewma", None)
        if rtt_ms is None:
            pool = getattr(t, "pool", None)
            best_fn = getattr(pool, "best_proxy_rtt_ms", None)
            if callable(best_fn):
                rtt_ms = best_fn()
        item = {
            "connected": bool(getattr(h, "connected", False)),
            "rtt_ms": rtt_ms,
            "errors": int(getattr(h, "errors", 0) or 0),
            "last_error": str(getattr(h, "last_error", "") or "")[:200],
            "last_error_type": str(getattr(h, "last_error_type", "") or "")[:80],
            "state": str(getattr(h, "state", "") or ""),
            "push": bool(getattr(t, "supports_push", False)),
        }
        prev = live.get(k)
        if prev is None:
            live[k] = item
        else:
            prev["connected"] = prev["connected"] or item["connected"]
            p_rtt, i_rtt = prev["rtt_ms"], item["rtt_ms"]
            if p_rtt is None:
                prev["rtt_ms"] = i_rtt
            elif i_rtt is not None and i_rtt < p_rtt:
                prev["rtt_ms"] = i_rtt
            prev["errors"] += item["errors"]
            prev["push"] = prev["push"] or item["push"]
            if not prev["last_error"] and item["last_error"]:
                prev["last_error"] = item["last_error"]
                prev["last_error_type"] = item["last_error_type"]
            if prev["state"] != "connected" and item["state"] == "connected":
                prev["state"] = "connected"
    rows: list[dict[str, Any]] = []
    status_rows = getattr(stack, "status_rows", None)
    seen: set[str] = set()
    base = {"connected": False, "rtt_ms": None, "errors": 0, "last_error": "", "last_error_type": "",
            "state": "", "push": False}
    for row in (status_rows() if callable(status_rows) else []):
        k = row["kind"]
        seen.add(k)
        rows.append({**row, **base, **live.get(k, {})})
    for k, h in live.items():
        if k not in seen:
            rows.append({"kind": k, "enabled": True, "source": "auto", "reason": "", "error": "", **h})
    return rows
