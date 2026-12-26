"""SmartCore Matter 1.3 Dynamic Bridge Manager (Native HA Host + HAMH Migration + Google Home)."""
from __future__ import annotations



import asyncio
import secrets as _secrets
from collections.abc import Iterable, Mapping
from contextlib import suppress
import ipaddress
import logging
import os
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from unihome.net.jsonwire import dumps_compact as _json_dumps

from .._util import run_blocking
from ..native import get_native_core
from ._common import async_register_mdns_service
from .hamh_migrator import (
    _probe_tcp_listening,
    check_matter_port_conflict,
    compile_hamh_filter,
    scan_hamh_installations,
)
from .hap_storage import resolve_storage_dir
from .base import ManagedBridge

_LOG = logging.getLogger(__name__)
_STORE_VERSION = 1
_STORE_KEY = "unihome.smartcore_matter"


def _safe_int_in_range(val: Any, lo: int, hi: int, default: int) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        iv = int(val)
    except (TypeError, ValueError, OverflowError):
        return default
    return iv if lo <= iv <= hi else default


_WEAK_MATTER_PASSCODES = frozenset({
    20202021, 12345678, 87654321,
    11111111, 22222222, 33333333, 44444444, 55555555,
    66666666, 77777777, 88888888, 99999999,
})


def _generate_random_matter_credentials() -> tuple[int, int]:
    with suppress(Exception):
        nat = get_native_core()
        fn = getattr(nat, "matter_generate_random_credentials_py", None)
        if callable(fn):
            disc, pc = fn()
            return int(disc), int(pc)
    disc = _secrets.randbelow(4096)
    while True:
        pc = 1 + _secrets.randbelow(99_999_998)
        if pc not in _WEAK_MATTER_PASSCODES:
            return disc, pc


def _resolve_matter_country(hass: Any) -> str:
    raw = str(getattr(getattr(hass, "config", None), "country", "") or "").strip().upper()
    return raw if len(raw) == 2 and raw.isalpha() and raw.isascii() else "US"


def _default_matter_cfg(hass: HomeAssistant, *, storage_dir: Path | None = None) -> dict[str, Any]:
    resolved_dir = storage_dir if storage_dir is not None else resolve_storage_dir(hass)
    fabrics_path = resolved_dir / "unihome_smartcore_matter_fabrics.json"
    _disc, _pc = _generate_random_matter_credentials()
    return {
        "enabled": False,
        "listen_port": 5540,
        "vendor_id": 0xFFF1,
        "product_id": 0x8000,
        "vendor_name": "UniHome",
        "product_name": "UniHome SmartCore Matter Bridge",
        "node_label": "UniHome SmartCore Bridge",
        "location": _resolve_matter_country(hass),
        "discriminator": _disc,
        "passcode": _pc,
        "pbkdf2_iterations": 1000,
        "storage_path": str(fabrics_path),
        "unique_id": "unihome-smartcore-matter",
        "hardware_version": 1,
        "hardware_version_string": "1.0",
        "software_version": 1,
        "software_version_string": "1.3.0",
        "auto_open_commissioning": True,
        "strip_global_ipv6": True,
        "mdns_interface": "",
        "filter": {
            "mode": "include",
            "domains": ["light", "switch", "climate", "cover", "fan"],
            "areas": [],
            "labels": [],
            "platforms": [],
            "include_entities": [],
            "include_patterns": [],
            "exclude_domains": [],
            "exclude_areas": [],
            "exclude_labels": [],
            "exclude_platforms": [],
            "exclude_entities": [],
            "exclude_patterns": [],
        },
        "feature_flags": {},
        "imported_from_hamh": None,
    }




class SmartCoreMatterManager(ManagedBridge):
    """Native Rust Matter Bridge supporting Google Home (Gemini Home), Apple Home, & HAMH migration."""
    __slots__ = (
        "_bridged_eids",
        "_comm_mdns_handles",
        "_config",
        "_last_port_conflict",
        "_last_saved_json",
        "_mdns_handles",
        "_mdns_watch_task",
        "_op_mdns_by_key",
        "_pairing_cache",
        "_running",
        "_save_lock",
        "_server",
        "_store",
        "hass",
        "omni",
    )
    def __init__(self, hass: HomeAssistant, omni: Any) -> None:
        self.hass = hass
        self.omni = omni
        self._store: Store[dict[str, Any]] = Store(hass, _STORE_VERSION, _STORE_KEY, private=True)
        self._config: dict[str, Any] = {}
        self._server: Any = None
        self._comm_mdns_handles: list[tuple[Any, Any]] = []
        self._op_mdns_by_key: dict[tuple[str, int, int], tuple[Any, Any]] = {}
        self._mdns_handles: list[tuple[Any, Any]] = []
        self._mdns_watch_task: asyncio.Task[None] | None = None
        self._running = False
        self._bridged_eids: frozenset[str] | None = None
        self._last_port_conflict: dict[str, Any] | None = None
        self._pairing_cache: dict[tuple[int, int, int, int], dict[str, Any]] = {}
        self._last_saved_json: str | None = None
        self._save_lock: asyncio.Lock | None = None

    @property
    def bridge_id(self) -> str:
        return "smartcore_matter"
    @property
    def is_bridge_running(self) -> bool:
        return bool(self._running)
    def _get_save_lock(self) -> asyncio.Lock:
        if self._save_lock is None:
            self._save_lock = asyncio.Lock()
        return self._save_lock
    async def _async_load_store(self) -> dict[str, Any]:
        if self._config:
            return self._config
        async with self._get_save_lock():
            if self._config:
                return self._config
            storage_dir = await run_blocking(self.hass, resolve_storage_dir, self.hass)
            defaults = _default_matter_cfg(self.hass, storage_dir=storage_dir)
            loaded = await self._store.async_load()
            if isinstance(loaded, dict):
                self._config = {**defaults, **loaded}
                if not self._config.get("storage_path"):
                    self._config["storage_path"] = defaults["storage_path"]
                # Auto-upgrade uncommissioned legacy well-known test passcode 20202021
                if _safe_int_in_range(self._config.get("passcode"), 0, 99_999_999, 0) in _WEAK_MATTER_PASSCODES:
                    fpath = Path(str(self._config["storage_path"]))
                    if not await run_blocking(self.hass, fpath.is_file):
                        new_d, new_p = _generate_random_matter_credentials()
                        self._config["discriminator"] = new_d
                        self._config["passcode"] = new_p
                self._last_saved_json = _json_dumps(self._config, sort_keys=True, ensure_ascii=False)
            else:
                self._config = defaults
            return self._config
    async def _async_save_store(self) -> None:
        async with self._get_save_lock():
            serialized = _json_dumps(self._config, sort_keys=True, ensure_ascii=False)
            if serialized == self._last_saved_json:
                return
            await self._store.async_save(self._config)
            self._last_saved_json = serialized
    async def async_scan_hamh(self, extra_paths: Iterable[str] = ()) -> list[dict[str, Any]]:
        def _scan() -> list[dict[str, Any]]:
            cfg_dir = resolve_storage_dir(self.hass).parent
            return scan_hamh_installations(cfg_dir, extra_paths=extra_paths)

        return await run_blocking(self.hass, _scan)
    async def async_check_port(
        self,
        *,
        port: int | None = None,
        http_port: int = 8482,
        extra_paths: Iterable[str] = (),
        installations: Iterable[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        await self._async_load_store()
        raw_port = port if port is not None else self._config.get("listen_port")
        target_port = _safe_int_in_range(raw_port, 0, 65535, 5540)
        http_port_i = _safe_int_in_range(http_port, 1, 65535, 8482)
        if self._running and self._server is not None and target_port > 0:
            cur_bound = 0
            with suppress(Exception):
                raw_cur = self._server.metrics().get("listen_port")
                cur_bound = _safe_int_in_range(
                    self._config.get("listen_port") if raw_cur is None else raw_cur, 0, 65535, 0
                )
            if cur_bound == target_port:
                http_alive = await run_blocking(self.hass, _probe_tcp_listening, http_port_i)
                res = {
                    "conflict": False,
                    "owned_by_smartcore": True,
                    "port": target_port,
                    "ipv4_busy": False,
                    "ipv6_busy": False,
                    "http_port": http_port_i,
                    "http_port_alive": http_alive,
                    "pid": os.getpid(),
                    "process_name": "unihome-smartcore-matter",
                    "launchd_label": "",
                    "user": "",
                    "stop_command": "",
                    "message": f"SmartCore Matter Bridge is running on UDP :{target_port}.",
                }
                self._last_port_conflict = res
                return res

        def _probe() -> dict[str, Any]:
            cfg_dir = resolve_storage_dir(self.hass).parent
            installs = (
                list(installations)
                if installations is not None
                else scan_hamh_installations(cfg_dir, extra_paths=extra_paths)
            )
            return check_matter_port_conflict(
                port=target_port, http_port=http_port, installations=installs
            )

        res = await run_blocking(self.hass, _probe)
        self._last_port_conflict = res
        return res
    async def async_import_hamh(
        self,
        *,
        bridge_id: str = "",
        storage_path: str = "",
    ) -> dict[str, Any]:
        """Import bridge name, featureFlags, and filter rules from existing HAMH storage."""
        await self._async_load_store()
        extras = [storage_path] if storage_path.strip() else ()
        installs = await self.async_scan_hamh(extras)

        def _match_installs() -> list[dict[str, Any]]:
            if not storage_path.strip():
                return installs
            target_storage = Path(storage_path).expanduser().resolve()
            matched = [
                inst
                for inst in installs
                if inst.get("storage_path") and Path(str(inst["storage_path"])).resolve() == target_storage
            ]
            return matched or installs

        ordered_installs = await run_blocking(self.hass, _match_installs)
        selected_inst: dict[str, Any] | None = None
        selected_bridge: dict[str, Any] | None = None
        for inst in ordered_installs:
            for b in inst.get("bridges") or ():
                if not bridge_id or b.get("id") == bridge_id:
                    selected_inst = inst
                    selected_bridge = b
                    break
            if selected_bridge is not None:
                break
        if selected_bridge is None or selected_inst is None:
            return {"ok": False, "error": "hamh_bridge_not_found", "installs": installs}

        basic = selected_bridge.get("basic_information") or {}
        self._config["node_label"] = str(selected_bridge.get("name") or self._config["node_label"])
        self._config["product_name"] = str(basic.get("productName") or self._config["product_name"])
        raw_bport = selected_bridge.get("port")
        self._config["listen_port"] = _safe_int_in_range(raw_bport, 1, 65535, 5540)
        if selected_bridge.get("filter"):
            self._config["filter"] = dict(selected_bridge["filter"])
        if selected_bridge.get("feature_flags"):
            self._config["feature_flags"] = dict(selected_bridge["feature_flags"])
        self._config["strip_global_ipv6"] = bool(selected_inst.get("strip_global_ipv6", True))
        self._config["mdns_interface"] = str(selected_inst.get("mdns_interface") or "")
        self._config["imported_from_hamh"] = {
            "bridge_id": selected_bridge.get("id"),
            "bridge_name": selected_bridge.get("name"),
            "storage_path": selected_inst.get("storage_path"),
            "launchd_label": selected_inst.get("launchd_label"),
            "anchored_count": len(selected_bridge.get("anchored_entities") or ()),
        }
        await self._async_save_store()

        port_status = await self.async_check_port(
            port=self._config["listen_port"],
            http_port=_safe_int_in_range(selected_inst.get("http_port"), 1, 65535, 8482),
            extra_paths=extras,
            installations=installs,
        )
        all_snaps = self.omni.build_entity_snapshots()
        matched = self.filter_snapshots(all_snaps)
        if self._server is not None and self._running:
            await self._async_sync_srv_devices(
                self._server, self._config.get("filter"), all_snaps
            )
        self.omni.update_module_options(
            "matter",
            {
                "enabled": bool(self._config.get("enabled", False)),
                "listen_port": self._config["listen_port"],
                "node_label": self._config["node_label"],
                "strip_global_ipv6": bool(self._config.get("strip_global_ipv6", True)),
            },
        )
        return {
            "ok": True,
            "imported_bridge": self._config["imported_from_hamh"],
            "filter": self._config["filter"],
            "matched_entity_count": len(matched),
            "port_conflict": port_status,
        }
    def matches_entity(self, snap: Mapping[str, Any]) -> bool:
        """Return True if *snap* matches the active Matter filter."""
        flt = self._config.get("filter") or {}
        if not flt:
            return True
        return bool(compile_hamh_filter(flt)(snap))
    def filter_snapshots(self, snaps: list[dict[str, Any]]) -> list[dict[str, Any]]:
        flt = self._config.get("filter") or {}
        if not flt:
            return snaps
        matcher = compile_hamh_filter(flt)
        return [s for s in snaps if matcher(s)]
    async def _async_sync_srv_devices(
        self,
        srv: Any,
        flt: Mapping[str, Any] | None,
        snapshots: list[dict[str, Any]] | None = None,
    ) -> int:
        all_snaps = self.omni.build_entity_snapshots() if snapshots is None else snapshots
        if flt:
            matcher = compile_hamh_filter(flt)
            filtered = [s for s in all_snaps if matcher(s)]
            self._bridged_eids = frozenset(str(s["entity_id"]) for s in filtered if s.get("entity_id"))
        else:
            filtered = all_snaps
            self._bridged_eids = None
        self.omni.recompute_tracked_entities()
        if hasattr(srv, "sync_from_switchboard"):
            if snapshots is None and filtered:
                self.omni._push_snapshots_to_switchboard(self.omni.switchboard, filtered, "ha")
            eids = [str(s["entity_id"]) for s in filtered if s.get("entity_id")] if flt else None
            await run_blocking(self.hass, srv.sync_from_switchboard, eids)
            return len(filtered)
        await run_blocking(self.hass, srv.set_devices_json, _json_dumps(filtered, allow_nan=False, ensure_ascii=False))
        return len(filtered)
    async def async_update_filter(self, flt: Mapping[str, Any]) -> dict[str, Any]:
        await self._async_load_store()
        self._config["filter"] = dict(flt)
        await self._async_save_store()
        if self._server is not None:
            await self._async_sync_srv_devices(self._server, self._config.get("filter"))
        return {"ok": True, "filter": self._config["filter"]}
    async def async_refresh_devices(
        self,
        *,
        snapshots: list[dict[str, Any]] | None = None,
    ) -> int:
        """Re-apply Matter device filter against current HA states when running."""
        if self._server is None or not self._running:
            return 0
        return await self._async_sync_srv_devices(
            self._server, self._config.get("filter"), snapshots
        )
    async def async_ensure_started(
        self,
        *,
        snapshots: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        await self._async_load_store()
        if self._running:
            return {"ok": True, "already_running": True, **self.status()}
        return await self.async_start(snapshots=snapshots)
    async def async_start(
        self,
        overrides: Mapping[str, Any] | None = None,
        *,
        snapshots: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        await self._async_load_store()
        candidate_cfg = dict(self._config)
        if overrides:
            for k in (
                "listen_port",
                "node_label",
                "location",
                "discriminator",
                "passcode",
                "strip_global_ipv6",
                "filter",
            ):
                if k in overrides and overrides[k] is not None:
                    candidate_cfg[k] = overrides[k]
        raw_port = candidate_cfg.get("listen_port")
        target_port = _safe_int_in_range(raw_port, 0, 65535, 5540)

        cur_bound = 0
        if self._running and self._server is not None:
            with suppress(Exception):
                raw_cur = self._server.metrics().get("listen_port")
                cur_bound = _safe_int_in_range(
                    self._config.get("listen_port") if raw_cur is None else raw_cur, 0, 65535, 0
                )

        # Pre-flight port conflict check before attempting to bind UDP :5540
        if target_port > 0:
            if self._running and cur_bound == target_port:
                # Release our own socket before checking so we never self-conflict on restart.
                await self.async_stop()
            conflict = await self.async_check_port(port=target_port)
            if conflict.get("conflict"):
                return {
                    "ok": False,
                    "error": "port_in_use",
                    "port_conflict": conflict,
                    **self.status(),
                }

        await self.async_stop()
        nat = self.omni._native or get_native_core()
        self.omni.ensure_active()

        rust_cfg = {
            k: candidate_cfg[k]
            for k in (
                "listen_port",
                "vendor_id",
                "product_id",
                "vendor_name",
                "product_name",
                "node_label",
                "location",
                "discriminator",
                "passcode",
                "pbkdf2_iterations",
                "storage_path",
                "unique_id",
                "hardware_version",
                "hardware_version_string",
                "software_version",
                "software_version_string",
                "auto_open_commissioning",
            )
        }
        srv = await run_blocking(
            self.hass,
            nat.MatterBridgeServer,
            _json_dumps(rust_cfg, ensure_ascii=False),
            self.omni.switchboard,
        )
        bridged_count = await self._async_sync_srv_devices(
            srv, candidate_cfg.get("filter"), snapshots
        )
        bound_port = await run_blocking(self.hass, srv.start)

        # Commit config changes only after srv.start() succeeds.
        self._config = candidate_cfg
        self._config["enabled"] = True
        self._server = srv
        self._running = True
        self.omni.recompute_tracked_entities()
        await self._async_save_store()

        self.omni.update_module_options(
            "matter",
            {
                "enabled": True,
                "listen_port": bound_port,
                "node_label": self._config["node_label"],
                "strip_global_ipv6": bool(self._config.get("strip_global_ipv6", True)),
            },
        )

        pairing_bundle = dict(srv.pairing_info())
        await self._async_advertise_mdns(bound_port, pairing_bundle)
        if pairing_bundle.get("window_open"):
            self._ensure_mdns_watcher()
        return {"ok": True, "port": bound_port, "bridged_count": bridged_count, **self.status()}
    def _filter_announce_addresses(self, raw_addrs: Iterable[Any]) -> list[str]:
        strip_v6 = bool(self._config.get("strip_global_ipv6", True))
        out: list[str] = []
        for raw in raw_addrs:
            s = str(raw or "").strip()
            if not s:
                continue
            try:
                ip = ipaddress.ip_address(s)
            except ValueError:
                continue
            if strip_v6 and ip.version == 6 and ip.is_global:
                continue
            out.append(s)
        return out
    def _rebuild_mdns_handle_union(self) -> None:
        self._mdns_handles[:] = [*self._comm_mdns_handles, *self._op_mdns_by_key.values()]
    async def _async_unregister_commissionable_mdns(self) -> None:
        if not self._comm_mdns_handles:
            return
        handles = list(self._comm_mdns_handles)
        self._comm_mdns_handles.clear()
        self._rebuild_mdns_handle_union()
        for azc, info in handles:
            with suppress(Exception):
                await azc.async_unregister_service(info)
    async def _async_unregister_mdns(self) -> None:
        handles: list[tuple[Any, Any]] = []
        seen_ids: set[int] = set()
        for h in (*self._comm_mdns_handles, *self._op_mdns_by_key.values(), *self._mdns_handles):
            if id(h) not in seen_ids:
                seen_ids.add(id(h))
                handles.append(h)
        self._comm_mdns_handles.clear()
        self._op_mdns_by_key.clear()
        self._mdns_handles.clear()
        for azc, info in handles:
            with suppress(Exception):
                await azc.async_unregister_service(info)
    @staticmethod
    def _parse_operational_fabric_key(
        fab: Mapping[str, Any], port: int
    ) -> tuple[str, int, int] | None:
        raw_cfid = str(
            fab.get("compressed_fabric_id") or fab.get("compressed_fabric_id_hex") or ""
        ).strip()
        if raw_cfid.lower().startswith("0x"):
            raw_cfid = raw_cfid[2:]
        if len(raw_cfid) != 16:
            return None
        raw_node = fab.get("node_id")
        if isinstance(raw_node, bool) or isinstance(port, bool):
            return None
        try:
            int(raw_cfid, 16)
            if isinstance(raw_node, str):
                s_node = raw_node.strip()
                node_id = int(s_node, 0) if s_node else 0
            else:
                node_id = int(raw_node or 0)
            port_i = int(port)
        except (TypeError, ValueError, OverflowError):
            return None
        if node_id <= 0 or node_id > 0xFFFF_FFFF_FFFF_FFFF or not (1 <= port_i <= 65535):
            return None
        return (raw_cfid.upper(), node_id, port_i)
    async def _async_sync_operational_mdns(
        self, port: int, fabrics: Iterable[Mapping[str, Any]] | None = None
    ) -> int:
        active_list = list(self.list_fabrics() if fabrics is None else fabrics)
        desired: set[tuple[str, int, int]] = set()
        for fab in active_list:
            key = self._parse_operational_fabric_key(fab, port)
            if key is not None:
                desired.add(key)

        stale_keys = [k for k in self._op_mdns_by_key if k not in desired]
        for k in stale_keys:
            azc, info = self._op_mdns_by_key.pop(k)
            with suppress(Exception):
                await azc.async_unregister_service(info)

        for key in sorted(desired):
            if key in self._op_mdns_by_key:
                continue
            cfid_hex, node_id, listen_p = key
            inst_id = f"{cfid_hex}-{node_id:016X}"
            op_txt = {
                "SII": "500",
                "SAI": "300",
                "T": "0",
            }
            handle = await async_register_mdns_service(
                self.hass,
                service_type="_matter._tcp.local.",
                service_name=f"{inst_id}._matter._tcp.local.",
                port=listen_p,
                properties=op_txt,
                server=f"{inst_id.lower()}.local.",
                address_filter=self._filter_announce_addresses,
            )
            if handle is not None:
                self._op_mdns_by_key[key] = handle

        self._rebuild_mdns_handle_union()
        return len(desired)
    async def _async_advertise_mdns(
        self,
        port: int,
        pairing: Mapping[str, Any],
        *,
        fabrics: Iterable[Mapping[str, Any]] | None = None,
    ) -> None:
        try:
            await self._async_unregister_commissionable_mdns()
            op_count = await self._async_sync_operational_mdns(port, fabrics)
            window_open = bool(pairing.get("window_open"))
            # Advertise _matterc._udp when commissioning window is open or no fabric is bound yet.
            if window_open or op_count == 0:
                raw_vid = self._config.get("vendor_id")
                vid = int(0xFFF1 if raw_vid is None else raw_vid)
                raw_pid = self._config.get("product_id")
                pid = int(0x8000 if raw_pid is None else raw_pid)
                raw_disc = pairing.get("discriminator")
                if raw_disc is None:
                    raw_disc = self._config.get("discriminator")
                disc = int(3840 if raw_disc is None else raw_disc)
                inst_id = f"{vid:04X}{pid:04X}{disc:04X}".upper()
                txt = {
                    "VP": f"{vid}+{pid}",
                    "D": str(disc),
                    "CM": "1" if window_open else "0",
                    "DT": "14",
                    "DN": str(self._config.get("node_label") or "UniHome"),
                    "PH": "33",
                    "SII": "500",
                    "SAI": "300",
                }
                handle = await async_register_mdns_service(
                    self.hass,
                    service_type="_matterc._udp.local.",
                    service_name=f"{inst_id}._matterc._udp.local.",
                    port=port,
                    properties=txt,
                    server=f"{inst_id.lower()}.local.",
                    address_filter=self._filter_announce_addresses,
                )
                if handle is not None:
                    self._comm_mdns_handles.append(handle)
            self._rebuild_mdns_handle_union()
        except ImportError:
            pass
        except Exception as err:
            _LOG.warning("SmartCore Matter mDNS advertise failed: %s", err)
    def _ensure_mdns_watcher(self) -> None:
        if self._mdns_watch_task is not None and not self._mdns_watch_task.done():
            return

        async def _watch() -> None:
            try:
                while self._running and self._server is not None:
                    await asyncio.sleep(0.5)
                    if not self._running or self._server is None:
                        break
                    port = int(self._server.metrics().get("listen_port") or 0)
                    if port <= 0:
                        continue
                    fabrics = self.list_fabrics()
                    pairing = dict(self._server.pairing_info())
                    await self._async_sync_operational_mdns(port, fabrics)
                    if not pairing.get("window_open"):
                        if fabrics:
                            await self._async_unregister_commissionable_mdns()
                        break
            except asyncio.CancelledError:
                raise
            except Exception as err:
                _LOG.debug("SmartCore Matter mDNS watcher exited: %s", err)

        try:
            self._mdns_watch_task = asyncio.create_task(_watch())
        except RuntimeError:
            self._mdns_watch_task = None
    async def _async_stop_mdns_watcher(self) -> None:
        task, self._mdns_watch_task = self._mdns_watch_task, None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
    async def async_open_commissioning_window(
        self,
        *,
        timeout_secs: int = 300,
        passcode: int | None = None,
        discriminator: int | None = None,
    ) -> dict[str, Any]:
        await self._async_load_store()
        raw_pin = passcode if passcode is not None else self._config.get("passcode")
        raw_disc = discriminator if discriminator is not None else self._config.get("discriminator")
        if raw_pin is None:
            gen_disc, pin = _generate_random_matter_credentials()
            self._config["passcode"] = pin
            if raw_disc is None:
                raw_disc = gen_disc
                self._config["discriminator"] = gen_disc
        else:
            pin = int(raw_pin)
        disc = int(3840 if raw_disc is None else raw_disc)
        if self._server is not None:
            bundle = dict(self._server.open_commissioning_window(int(timeout_secs), pin, disc))
            if self._running:
                await self._async_advertise_mdns(int(self._server.metrics()["listen_port"]), bundle)
                self._ensure_mdns_watcher()
            return {"ok": True, "pairing": bundle}
        raw_vid = self._config.get("vendor_id")
        vid = int(0xFFF1 if raw_vid is None else raw_vid)
        raw_pid = self._config.get("product_id")
        pid = int(0x8000 if raw_pid is None else raw_pid)
        return {"ok": True, "pairing": self._cached_offline_pairing(pin, disc, vid, pid)}
    async def async_revoke_commissioning_window(self) -> dict[str, Any]:
        await self._async_stop_mdns_watcher()
        if self._server is not None:
            self._server.revoke_commissioning_window()
        await self._async_unregister_commissionable_mdns()
        if self._running and self._server is not None:
            port = int(self._server.metrics().get("listen_port") or 0)
            if port > 0:
                with suppress(Exception):
                    await self._async_sync_operational_mdns(port)
        return {"ok": True}
    def list_fabrics(self) -> list[dict[str, Any]]:
        if self._server is None:
            return []
        return [dict(x) for x in self._server.list_fabrics()]
    async def async_remove_fabric(self, fabric_index: int) -> dict[str, Any]:
        if self._server is None:
            return {"ok": False, "error": "not_running"}
        await run_blocking(self.hass, self._server.remove_fabric, int(fabric_index))
        fabrics = self.list_fabrics()
        if self._running and self._server is not None:
            port = int(self._server.metrics().get("listen_port") or 0)
            if port > 0:
                with suppress(Exception):
                    await self._async_sync_operational_mdns(port, fabrics)
        return {"ok": True, "fabrics": fabrics}
    _omni_module_key = "matter"
    async def async_stop(self) -> None:
        await self._async_stop_mdns_watcher()
        await self._async_unregister_mdns()
        if self._server is not None:
            srv, self._server = self._server, None
            with suppress(Exception):
                await run_blocking(self.hass, srv.stop)
        self._running = False
        self._bridged_eids = None
        self.omni.recompute_tracked_entities()

    def _cached_offline_pairing(
        self, passcode: int, discriminator: int, vendor_id: int, product_id: int
    ) -> dict[str, Any]:
        key = (passcode, discriminator, vendor_id, product_id)
        cached = self._pairing_cache.get(key)
        if cached is not None:
            return dict(cached)
        nat = self.omni._native or get_native_core()
        bundle = dict(
            nat.matter_generate_pairing_py(passcode, discriminator, vendor_id, product_id)
        )
        if len(self._pairing_cache) >= 16:
            self._pairing_cache.clear()
        self._pairing_cache[key] = bundle
        return dict(bundle)
    def status(self, *, include_qr: bool = True) -> dict[str, Any]:
        pairing: dict[str, Any] = {}
        fabrics: list[dict[str, Any]] = []
        metrics: dict[str, Any] = {}
        if self._server is not None:
            pairing = dict(self._server.pairing_info())
            fabrics = [dict(x) for x in self._server.list_fabrics()]
            metrics = dict(self._server.metrics())
        else:
            with suppress(Exception):
                cfg = self._config or _default_matter_cfg(self.hass)
                raw_pin = cfg.get("passcode")
                raw_disc = cfg.get("discriminator")
                raw_vid = cfg.get("vendor_id")
                raw_pid = cfg.get("product_id")
                pairing = self._cached_offline_pairing(
                    int(20202021 if raw_pin is None else raw_pin),
                    int(3840 if raw_disc is None else raw_disc),
                    int(0xFFF1 if raw_vid is None else raw_vid),
                    int(0x8000 if raw_pid is None else raw_pid),
                )
        if not include_qr and pairing:
            pairing = {k: v for k, v in pairing.items() if k not in ("qr_svg", "setup_qr_svg")}
        raw_lp = metrics.get("listen_port")
        if raw_lp is None:
            raw_lp = self._config.get("listen_port")
        listen_port = int(5540 if raw_lp is None else raw_lp)
        return {
            "enabled": bool(self._config.get("enabled", False)),
            "running": self._running,
            "listen_port": listen_port,
            "node_label": str(self._config.get("node_label") or "UniHome SmartCore Bridge"),
            "storage_path": str(self._config.get("storage_path") or ""),
            "strip_global_ipv6": bool(self._config.get("strip_global_ipv6", True)),
            "filter": dict(self._config.get("filter") or {}),
            "imported_from_hamh": self._config.get("imported_from_hamh"),
            "port_conflict": self._last_port_conflict,
            "pairing": pairing,
            "fabrics": fabrics,
            "metrics": metrics,
        }


__all__ = ["SmartCoreMatterManager"]
