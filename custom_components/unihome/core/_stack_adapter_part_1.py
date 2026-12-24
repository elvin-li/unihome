# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import stack_adapter as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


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
