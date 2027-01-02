"""SmartCore HAP Bridge Manager: zero-re-pairing HA/Homebridge takeover, opt-in multi-bridge, SVG QR & rollback."""
from __future__ import annotations



import asyncio
from collections.abc import Iterable, Mapping
from contextlib import suppress
import fnmatch
import hashlib
import logging
from pathlib import Path
import secrets
import shutil
import socket
import string
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from unihome.net.jsonwire import dumps_compact as _json_dumps, loads as _json_loads

from .._util import run_blocking
from ..native import get_native_core
from ._common import (
    async_register_mdns_service,
    atomic_write_json,
    lower_set as _lower_set,
    lower_tuple as _lower_globs,
    read_json_file,
)
from .hap_storage import (
    collect_ha_entity_registry_records,
    parse_ha_homekit_storage,
    parse_homebridge_persist,
    resolve_ha_aid_aliases,
    resolve_storage_dir,
)
from .base import ManagedBridge

_LOG = logging.getLogger(__name__)
_STORE_VERSION = 1
_STORE_KEY = "unihome.smartcore_hap"
_ROOM_BRIDGE_SAFE_CAP = 149
_HAP_FORBIDDEN_PINS = frozenset({
    "000-00-000",
    "111-11-111",
    "222-22-222",
    "333-33-333",
    "444-44-444",
    "555-55-555",
    "666-66-666",
    "777-77-777",
    "888-88-888",
    "999-99-999",
    "123-45-678",
    "876-54-321",
})


def _random_pincode() -> str:
    while True:
        raw = f"{secrets.randbelow(100_000_000):08d}"
        pin = f"{raw[:3]}-{raw[3:5]}-{raw[5:]}"
        if pin not in _HAP_FORBIDDEN_PINS:
            return pin


def _random_setup_id() -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(4))


def _random_mac() -> str:
    mac_bytes = [0x02, *(secrets.randbits(8) for _ in range(5))]
    return ":".join(f"{b:02X}" for b in mac_bytes)


def _parse_client_permission(val: Any) -> int:
    """Normalize HA ``client_properties`` entries (`int` or ``{\"permissions\": int}``)."""
    if isinstance(val, Mapping):
        val = val.get("permissions", 1)
    if isinstance(val, bool):
        return int(val)
    try:
        return int(val)
    except (TypeError, ValueError, OverflowError):
        return 1



def _sanitize_entity_config(raw: Any) -> dict[str, dict[str, str]]:
    """Keep only HAP-relevant string fields (``name``, ``type``) from ``entity_config``."""
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, dict[str, str]] = {}
    for eid, cfg in raw.items():
        eid_s = str(eid or "").strip()
        if not eid_s or not isinstance(cfg, Mapping):
            continue
        cleaned: dict[str, str] = {}
        for key in ("name", "type"):
            val = cfg.get(key)
            if isinstance(val, str):
                s = val.strip()
                if s:
                    cleaned[key] = s
        if cleaned:
            out[eid_s] = cleaned
    return out


_NATIVE_HAP_FILTER_CLS: Any = False


def _get_compiled_filter_cls() -> Any:
    global _NATIVE_HAP_FILTER_CLS
    if _NATIVE_HAP_FILTER_CLS is False:
        try:
            _NATIVE_HAP_FILTER_CLS = getattr(get_native_core(), "CompiledEntityFilter", None)
        except Exception:
            _NATIVE_HAP_FILTER_CLS = None
        if not callable(_NATIVE_HAP_FILTER_CLS):
            _NATIVE_HAP_FILTER_CLS = None
    return _NATIVE_HAP_FILTER_CLS


def _filter_hap_snapshots(snaps: list[dict[str, Any]], flt: Any) -> list[dict[str, Any]]:
    """Apply an imported HA HomeKit filter (include/exclude domains, entities, globs) via Rust."""
    if not isinstance(flt, Mapping) or not flt:
        return snaps
    flt_cls = _get_compiled_filter_cls()
    if flt_cls is not None:
        with suppress(Exception):
            compiled = flt_cls(flt)
            if compiled.is_passthrough():
                return snaps
            return list(compiled.filter_snapshots(snaps))
    inc_entities = _lower_set(flt.get("include_entities"))
    inc_domains = _lower_set(flt.get("include_domains"))
    inc_globs = _lower_globs(flt.get("include_entity_globs"))
    exc_entities = _lower_set(flt.get("exclude_entities"))
    exc_domains = _lower_set(flt.get("exclude_domains"))
    exc_globs = _lower_globs(flt.get("exclude_entity_globs"))
    has_inc = bool(inc_entities or inc_domains or inc_globs)
    if not (has_inc or exc_entities or exc_domains or exc_globs):
        return snaps

    out: list[dict[str, Any]] = []
    for snap in snaps:
        eid = str(snap.get("entity_id") or "").strip().lower()
        if not eid:
            continue
        dom = str(snap.get("domain") or eid.partition(".")[0]).strip().lower()
        if (
            eid in exc_entities
            or dom in exc_domains
            or any(fnmatch.fnmatchcase(eid, g) for g in exc_globs)
        ):
            continue
        if has_inc and not (
            eid in inc_entities
            or dom in inc_domains
            or any(fnmatch.fnmatchcase(eid, g) for g in inc_globs)
        ):
            continue
        out.append(snap)
    return out


def _room_bridge_id(room_key: str) -> str:
    ascii_part = "".join(c.lower() if c.isalnum() and c.isascii() else "_" for c in room_key).strip("_")
    digest = hashlib.sha1(room_key.encode("utf-8")).hexdigest()[:10]
    return f"room_{ascii_part[:16]}_{digest}" if ascii_part else f"room_{digest}"


def _is_tcp_port_bindable(port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", int(port)))
        return True
    except OSError:
        return False
    finally:
        with suppress(OSError):
            sock.close()


def _alloc_free_port(start: int = 21065, reserved: Iterable[int] = ()) -> int:
    used = {int(p) for p in reserved if isinstance(p, int) and not isinstance(p, bool) and p > 0}
    base = max(21064, int(start))
    for cand in range(base, min(65535, base + 1000)):
        if cand in used:
            continue
        if _is_tcp_port_bindable(cand):
            return cand
    return 0


def _unique_bridge_name(base: str, reserved_names: Iterable[str]) -> str:
    used = {str(n).strip() for n in reserved_names if str(n).strip()}
    clean = base.strip() or "UniHome SmartCore Bridge"
    if clean not in used:
        return clean
    idx = 2
    while f"{clean} ({idx})" in used:
        idx += 1
    return f"{clean} ({idx})"




class SmartCoreHapManager(ManagedBridge):
    """Native Rust HAP R2 bridge & seamless HA HomeKit / Homebridge takeover manager."""
    __slots__ = (
        "_bridged_eids",
        "_bridge_meta",
        "_config",
        "_last_pairing_gen",
        "_last_saved_json",
        "_mdns_handle",
        "_poll_handle",
        "_poll_task",
        "_primary_bridged",
        "_running",
        "_save_lock",
        "_server",
        "_state_persist_path",
        "_store",
        "_sub_bridged",
        "_sub_mdns",
        "_sub_meta",
        "_sub_pairing_gen",
        "_sub_persist",
        "_sub_servers",
        "_trimmed_import_state",
        "hass",
        "omni",
    )
    def __init__(self, hass: HomeAssistant | None, omni: Any) -> None:
        self.hass = hass
        self.omni = omni
        self._store: Store[dict[str, Any]] | None = (
            Store(hass, _STORE_VERSION, _STORE_KEY, private=True) if hass is not None else None
        )
        self._config: dict[str, Any] = {}
        self._server: Any = None
        self._mdns_handle: Any = None
        self._poll_handle: asyncio.TimerHandle | None = None
        self._poll_task: asyncio.Task[Any] | None = None
        self._state_persist_path: Path | None = None
        self._last_pairing_gen: int = 0
        self._running = False
        self._save_lock: asyncio.Lock | None = None
        self._bridged_eids: frozenset[str] | None = None
        self._primary_bridged: frozenset[str] | None = None
        self._bridge_meta: dict[str, Any] = {}
        self._sub_servers: dict[str, Any] = {}
        self._sub_mdns: dict[str, Any] = {}
        self._sub_meta: dict[str, dict[str, Any]] = {}
        self._sub_persist: dict[str, Path | None] = {}
        self._sub_pairing_gen: dict[str, int] = {}
        self._sub_bridged: dict[str, frozenset[str] | None] = {}
        self._last_saved_json: str | None = None
        self._trimmed_import_state = False

    @property
    def bridge_id(self) -> str:
        return "smartcore_hap"
    @property
    def is_bridge_running(self) -> bool:
        return bool(self._running)
    def _get_save_lock(self) -> asyncio.Lock:
        if self._save_lock is None:
            self._save_lock = asyncio.Lock()
        return self._save_lock
    async def _async_load_store(self, *, need_import_state: bool = False) -> dict[str, Any]:
        if self._config and not (need_import_state and self._trimmed_import_state):
            return self._config
        if self._store is None:
            self._config = {
                "enabled": False,
                "bridges": {},
                "backups": {},
                "room_bridges_enabled": False,
                "pause_primary_for_room_bridges": True,
            }
            self._last_saved_json = None
            self._trimmed_import_state = False
            return self._config
        loaded = await self._store.async_load()
        if isinstance(loaded, dict):
            self._config = loaded
            self._config.setdefault("bridges", {})
            self._config.setdefault("backups", {})
            self._config.setdefault("room_bridges_enabled", False)
            self._config.setdefault("pause_primary_for_room_bridges", True)
            self._last_saved_json = _json_dumps(self._config, sort_keys=True, ensure_ascii=False)
        else:
            self._config = {
                "enabled": False,
                "bridges": {},
                "backups": {},
                "room_bridges_enabled": False,
                "pause_primary_for_room_bridges": True,
            }
            self._last_saved_json = None
        self._trimmed_import_state = False
        return self._config
    def _release_heavy_ram(self) -> None:
        active = self._config.get("active")
        if isinstance(active, dict) and active.get("import_state") is not None:
            self._config["active"] = {k: v for k, v in active.items() if k != "import_state"}
            self._trimmed_import_state = True
        self._bridge_meta.pop("setup_qr_svg", None)
        for meta in self._sub_meta.values():
            meta.pop("setup_qr_svg", None)
    async def _async_save_store(self) -> None:
        if self._store is None:
            return
        async with self._get_save_lock():
            to_save = self._config
            if self._trimmed_import_state and isinstance(self._config.get("active"), Mapping):
                disk = await self._store.async_load()
                if isinstance(disk, Mapping) and isinstance(disk.get("active"), Mapping) and "import_state" in disk["active"]:
                    to_save = dict(self._config)
                    active_copy = dict(self._config["active"])
                    active_copy["import_state"] = disk["active"]["import_state"]
                    to_save["active"] = active_copy
            serialized = _json_dumps(to_save, sort_keys=True, ensure_ascii=False)
            if serialized == self._last_saved_json:
                return
            await self._store.async_save(to_save)
            self._last_saved_json = serialized
    def _recompute_bridged_eids(self) -> None:
        self._running = bool(self._server is not None or self._sub_servers)
        sets: list[frozenset[str]] = []
        unbounded = False
        if self._server is not None:
            if self._primary_bridged is None:
                unbounded = True
            else:
                sets.append(self._primary_bridged)
        for bid in self._sub_servers:
            bset = self._sub_bridged.get(bid)
            if bset is None:
                unbounded = True
            else:
                sets.append(bset)
        if not self._running:
            self._bridged_eids = None
        elif unbounded:
            self._bridged_eids = None
        else:
            combined: set[str] = set()
            for s in sets:
                combined.update(s)
            self._bridged_eids = frozenset(combined)
        self.omni.recompute_tracked_entities()
    async def async_scan_legacy(self, homebridge_dir: str | None = None) -> dict[str, Any]:
        def _scan() -> dict[str, Any]:
            ha_bridges = parse_ha_homekit_storage(self.hass, include_secrets=False)
            hb_bridges = parse_homebridge_persist(homebridge_dir, include_secrets=False)
            return {
                "homeassistant_homekit": ha_bridges,
                "homebridge": hb_bridges,
                "total": len(ha_bridges) + len(hb_bridges),
            }

        return await run_blocking(self.hass, _scan)
    async def _wait_port_free(self, port: int, timeout_s: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if await run_blocking(self.hass, _is_tcp_port_bindable, port):
                return True
            await asyncio.sleep(0.15)
        return False
    async def async_takeover(
        self,
        *,
        entry_id: str | None = None,
        source: str = "homeassistant_homekit",
        homebridge_dir: str | None = None,
        port_override: int | None = None,
    ) -> dict[str, Any]:
        """Losslessly import existing HA HomeKit / Homebridge state & start Rust HAP on same port."""
        await self._async_load_store()

        def _load_full() -> dict[str, Any] | None:
            if source == "homebridge":
                items = parse_homebridge_persist(homebridge_dir, include_secrets=True)
            else:
                items = parse_ha_homekit_storage(self.hass, include_secrets=True)
            if not items:
                return None
            if entry_id:
                for it in items:
                    if it.get("entry_id") == entry_id:
                        return it
                return None
            return items[0]

        target = await run_blocking(self.hass, _load_full)
        if target is None:
            if entry_id:
                return {"ok": False, "error": "entry_not_found", "entry_id": entry_id}
            return {"ok": False, "error": "no_legacy_bridge_found"}

        tid = str(target["entry_id"])

        def _backup_files() -> str:
            storage_dir = resolve_storage_dir(self.hass)
            backup_dir = storage_dir / "unihome_hap_backups" / tid
            backup_dir.mkdir(parents=True, exist_ok=True)
            if source == "homeassistant_homekit":
                for suf in ("state", "aids", "iids"):
                    src = storage_dir / f"homekit.{tid}.{suf}"
                    if src.is_file():
                        shutil.copy2(src, backup_dir / src.name)
            else:
                pdir = Path(str(target.get("persist_dir") or ""))
                if pdir.is_dir():
                    for f in pdir.glob("*.json"):
                        shutil.copy2(f, backup_dir / f.name)
            atomic_write_json(
                backup_dir / "takeover_meta.json",
                {"entry_id": tid, "source": source, "port": target.get("port"), "ts": int(time.time())},
                mode=0o600,
            )
            return str(backup_dir)

        bpath = await run_blocking(self.hass, _backup_files)
        self._config.setdefault("backups", {})[tid] = {
            "source": source,
            "backup_dir": bpath,
            "title": target.get("title"),
            "port": target.get("port"),
            "mac": target.get("mac"),
        }

        raw_client_props = target.get("client_properties") or target.get("paired_clients_permission") or {}
        raw_aids = {str(k): int(v) for k, v in (target.get("aid_allocations") or {}).items()}
        if source == "homeassistant_homekit":
            reg_records = collect_ha_entity_registry_records(self.hass)
            if reg_records:
                resolved_aids = resolve_ha_aid_aliases(raw_aids, records=reg_records)
            else:
                resolved_aids = await run_blocking(
                    self.hass,
                    resolve_ha_aid_aliases,
                    raw_aids,
                    storage_dir=target.get("storage_dir"),
                )
        else:
            resolved_aids = raw_aids
        import_state = {
            "mac": target.get("mac") or "02:00:00:00:00:01",
            "config_version": int(target.get("config_version") or 1),
            "private_key_hex": target.get("private_key") or "",
            "public_key_hex": target.get("public_key") or "",
            "paired_clients": target.get("paired_clients") or {},
            "client_properties": {
                str(k): _parse_client_permission(v)
                for k, v in raw_client_props.items()
                if str(k).strip()
            }
            if isinstance(raw_client_props, Mapping)
            else {},
            "setup_id": target.get("setup_id") or _random_setup_id(),
            "pincode": target.get("pincode") or _random_pincode(),
            "aid_allocations": resolved_aids,
            "iid_allocations": {
                str(aid_k): {str(ik): int(iv) for ik, iv in imap.items()}
                for aid_k, imap in (target.get("iid_allocations") or {}).items()
                if isinstance(imap, Mapping)
            },
        }
        bind_port = int(
            port_override if port_override is not None else target.get("port") or 21063
        )
        hap_cfg = {
            "bridge_name": str(target.get("title") or "UniHome SmartCore Bridge"),
            "bind_ip": "0.0.0.0",
            "port": bind_port,
            "mac": import_state["mac"],
            "pincode": import_state["pincode"],
            "setup_id": import_state["setup_id"],
            "category": 2,
            "config_version": import_state["config_version"],
            "import_state": import_state,
            "filter": dict(target.get("filter") or {}) if isinstance(target.get("filter"), Mapping) else {},
            "entity_config": _sanitize_entity_config(target.get("entity_config")),
            "takeover_entry_id": tid,
        }

        disabled_ha_entry = False
        prev_disabled_by: Any = None
        try:
            # Disable HA official homekit config entry cleanly so it releases its TCP port
            if source == "homeassistant_homekit" and getattr(self.hass, "config_entries", None) is not None:
                ce = self.hass.config_entries
                get_entry = getattr(ce, "async_get_entry", None)
                existing = get_entry(tid) if callable(get_entry) else None
                if existing is not None:
                    prev_disabled_by = getattr(existing, "disabled_by", None)
                if prev_disabled_by is None:
                    with suppress(Exception):
                        from homeassistant.config_entries import ConfigEntryDisabler

                        await ce.async_set_disabled_by(tid, ConfigEntryDisabler.USER)
                        disabled_ha_entry = True

            if port_override is None and hap_cfg["port"] > 0:
                await self._wait_port_free(int(hap_cfg["port"]), timeout_s=3.5)

            start_res = await self.async_start(hap_cfg, _prefer_config_import=True)
        except Exception as err:
            _LOG.warning("SmartCore HAP takeover failed for %s: %s: %s", tid, type(err).__name__, err)
            if disabled_ha_entry:
                with suppress(Exception):
                    await self.hass.config_entries.async_set_disabled_by(tid, prev_disabled_by)
            self._config["enabled"] = False
            await self._async_save_store()
            return {
                "ok": False,
                "error": type(err).__name__,
                "detail": str(err),
                "takeover_entry_id": tid,
            }

        if not start_res.get("ok"):
            if disabled_ha_entry:
                with suppress(Exception):
                    await self.hass.config_entries.async_set_disabled_by(tid, prev_disabled_by)
            self._config["enabled"] = False
            await self._async_save_store()
            return {
                "ok": False,
                "takeover_entry_id": tid,
                **start_res,
            }

        self._config["enabled"] = True
        self._config["active"] = hap_cfg
        self._trimmed_import_state = False
        await self._async_save_store()
        self._release_heavy_ram()

        self.omni.update_module_options(
            "hap",
            {
                "enabled": True,
                "port": start_res.get("port", bind_port),
                "takeover_entry_id": tid,
                "bridge_name": hap_cfg["bridge_name"],
                "room_bridges_enabled": bool(self._config.get("room_bridges_enabled", False)),
            },
        )
        return {
            "ok": True,
            "takeover_entry_id": tid,
            "source": source,
            "backup_dir": bpath,
            "imported_paired_clients": len(import_state["paired_clients"]),
            "imported_aids": len(raw_aids),
            "resolved_entity_aids": len(resolved_aids) - len(raw_aids),
            **start_res,
        }
    async def async_rollback(self, entry_id: str | None = None) -> dict[str, Any]:
        """Stop Rust HAP, sync/restore original HA HomeKit files, and re-enable HA HomeKit entry."""
        await self._async_load_store()
        backups = self._config.get("backups") or {}
        tid = entry_id or (next(iter(backups), "") if backups else "")
        binfo = backups.get(tid) if tid else None
        if not tid or not isinstance(binfo, Mapping):
            return {"ok": False, "error": "no_backup_found", "running": self._running}
        bdir_str = str(binfo.get("backup_dir") or "")
        if not bdir_str or not await run_blocking(self.hass, lambda: Path(bdir_str).is_dir()):
            return {"ok": False, "error": "backup_dir_missing", "running": self._running}
        source = str(binfo.get("source") or "homeassistant_homekit")

        exported_raw = ""
        if self._server is not None:
            with suppress(Exception):
                exported_raw = await run_blocking(self.hass, self._server.export_state_json)
        await self.async_stop()

        def _restore_files() -> None:
            storage_dir = resolve_storage_dir(self.hass)
            bdir = Path(bdir_str)
            if source == "homeassistant_homekit":
                for suf in ("state", "aids", "iids"):
                    bak = bdir / f"homekit.{tid}.{suf}"
                    if bak.is_file():
                        shutil.copy2(bak, storage_dir / bak.name)
                st_path = storage_dir / f"homekit.{tid}.state"
                if exported_raw and st_path.is_file():
                    try:
                        exp = _json_loads(exported_raw)
                        cur_st = read_json_file(st_path, dict_only=True)
                        if cur_st and isinstance(exp.get("paired_clients"), dict):
                            target_st = cur_st["data"] if isinstance(cur_st.get("data"), dict) else cur_st
                            target_st["paired_clients"] = exp["paired_clients"]
                            target_st["config_version"] = int(
                                exp.get("config_version") or target_st.get("config_version") or 1
                            )
                            atomic_write_json(st_path, cur_st, mode=0o600)
                    except Exception:
                        pass

        await run_blocking(self.hass, _restore_files)

        ce = getattr(self.hass, "config_entries", None)
        if source != "homebridge" and ce is not None:
            with suppress(Exception):
                await ce.async_set_disabled_by(tid, None)

        self._config["enabled"] = False
        self._config["room_bridges_enabled"] = False
        await self._async_save_store()
        self.omni.update_module_options("hap", {"enabled": False, "room_bridges_enabled": False})

        return {"ok": True, "rolled_back_entry_id": tid, "running": False}
    def _reserved_ports(self, *, exclude_bridge_id: str = "") -> set[int]:
        used: set[int] = set()
        active = self._config.get("active")
        if isinstance(active, Mapping):
            with suppress(TypeError, ValueError):
                p = int(active.get("port") or 0)
                if p > 0:
                    used.add(p)
        for bid, bcfg in (self._config.get("bridges") or {}).items():
            if bid == exclude_bridge_id or not isinstance(bcfg, Mapping):
                continue
            with suppress(TypeError, ValueError):
                p = int(bcfg.get("port") or 0)
                if p > 0:
                    used.add(p)
        for bid, meta in self._sub_meta.items():
            if bid == exclude_bridge_id:
                continue
            with suppress(TypeError, ValueError):
                p = int(meta.get("port") or 0)
                if p > 0:
                    used.add(p)
        return used
    def _reserved_names(self, *, exclude_bridge_id: str = "") -> set[str]:
        used: set[str] = set()
        active = self._config.get("active")
        if isinstance(active, Mapping):
            bn = str(active.get("bridge_name") or "").strip()
            if bn:
                used.add(bn)
        for bid, bcfg in (self._config.get("bridges") or {}).items():
            if bid == exclude_bridge_id or not isinstance(bcfg, Mapping):
                continue
            bn = str(bcfg.get("bridge_name") or "").strip()
            if bn:
                used.add(bn)
        return used
    async def async_create_bridge(
        self,
        *,
        bridge_name: str = "UniHome SmartCore Bridge",
        port: int | None = None,
        pincode: str = "",
        room: str = "",
        filter_cfg: Mapping[str, Any] | None = None,
        entity_config: Mapping[str, Any] | None = None,
        as_sub_bridge: bool = False,
    ) -> dict[str, Any]:
        """Create a primary bridge (if none exists) or add a non-destructive sub-bridge."""
        await self._async_load_store()
        has_active = isinstance(self._config.get("active"), Mapping)
        has_subs = bool(self._config.get("bridges"))

        if not has_active and not has_subs and not as_sub_bridge:
            eff_port = 21065 if port is None else int(port)
            cfg = {
                "bridge_name": bridge_name.strip() or "UniHome SmartCore Bridge",
                "bind_ip": "0.0.0.0",
                "port": eff_port,
                "mac": _random_mac(),
                "pincode": pincode.strip() or _random_pincode(),
                "setup_id": _random_setup_id(),
                "category": 2,
                "config_version": 1,
                "import_state": None,
                "filter": dict(filter_cfg) if isinstance(filter_cfg, Mapping) else {},
                "entity_config": _sanitize_entity_config(entity_config),
            }
            res = await self.async_start(cfg, _fresh_bridge=True)
            if res.get("ok"):
                bound_port = int(res.get("port") or eff_port)
                if bound_port > 0:
                    cfg["port"] = bound_port
                self._config["enabled"] = True
                self._config["active"] = cfg
                self._trimmed_import_state = False
                await self._async_save_store()
                self.omni.update_module_options(
                    "hap",
                    {
                        "enabled": True,
                        "port": cfg["port"],
                        "bridge_name": cfg["bridge_name"],
                    },
                )
            return res

        # Active primary bridge or sub-bridges already exist -> create an independent sub-bridge
        reserved_ports = self._reserved_ports()
        desired_port = 0 if port is None else int(port)
        if desired_port > 0 and (
            desired_port in reserved_ports
            or not await run_blocking(self.hass, _is_tcp_port_bindable, desired_port)
        ):
            return {"ok": False, "error": "port_in_use", "port": desired_port}
        bind_port = desired_port

        bid = f"sub_{secrets.token_hex(4)}"
        clean_name = _unique_bridge_name(
            bridge_name.strip() or (f"UniHome {room}" if room.strip() else "UniHome Sub Bridge"),
            self._reserved_names(),
        )
        sub_cfg: dict[str, Any] = {
            "bridge_id": bid,
            "bridge_name": clean_name,
            "bind_ip": "0.0.0.0",
            "port": bind_port,
            "mac": _random_mac(),
            "pincode": pincode.strip() or _random_pincode(),
            "setup_id": _random_setup_id(),
            "category": 2,
            "config_version": 1,
            "room": room.strip(),
            "enabled": True,
            "managed_by_room_split": False,
            "filter": dict(filter_cfg) if isinstance(filter_cfg, Mapping) else {},
            "entity_config": _sanitize_entity_config(entity_config),
        }
        bridges = self._config.setdefault("bridges", {})
        bridges[bid] = sub_cfg
        res = await self._async_start_sub_bridge(bid, sub_cfg, _fresh_bridge=True)
        if res.get("ok"):
            if res.get("port"):
                sub_cfg["port"] = int(res["port"])
            self._config["enabled"] = True
            await self._async_save_store()
            self._release_heavy_ram()
        else:
            bridges.pop(bid, None)
        return {**self.status(), **res, "ok": bool(res.get("ok")), "bridge_id": bid}
    async def async_remove_bridge(self, bridge_id: str) -> dict[str, Any]:
        """Stop and permanently remove a non-primary HAP sub-bridge."""
        await self._async_load_store()
        bid = str(bridge_id or "").strip()
        bridges = self._config.get("bridges")
        if not bid or not isinstance(bridges, dict) or bid not in bridges:
            return {"ok": False, "error": "bridge_not_found", "bridge_id": bid}
        await self._async_stop_sub_bridge(bid)
        bridges.pop(bid, None)
        await self._async_save_store()
        return {"ok": True, "removed_bridge_id": bid, **self.status()}
    def _active_source_filter_and_ec(self) -> tuple[dict[str, Any], dict[str, dict[str, str]]]:
        active = self._config.get("active")
        flt: dict[str, Any] = {}
        ec: dict[str, dict[str, str]] = {}
        if isinstance(active, Mapping):
            if isinstance(active.get("filter"), Mapping):
                flt = dict(active["filter"])
            ec = _sanitize_entity_config(active.get("entity_config"))
        tid = str((active or {}).get("takeover_entry_id") or "") if isinstance(active, Mapping) else ""
        if tid and self.hass is not None and not flt:
            ce = getattr(self.hass, "config_entries", None)
            hk_entry = ce.async_get_entry(tid) if ce is not None and callable(getattr(ce, "async_get_entry", None)) else None
            if hk_entry is not None and isinstance(getattr(hk_entry, "options", None), Mapping):
                opts = hk_entry.options
                if isinstance(opts.get("filter"), Mapping):
                    flt = dict(opts["filter"])
                if not ec and isinstance(opts.get("entity_config"), Mapping):
                    ec = _sanitize_entity_config(opts["entity_config"])
        return flt, ec
    async def _async_load_curator_hk_rooms(self) -> dict[str, str]:
        if self.hass is None:
            return {}
        try:
            from ..ecosystems.curator.store import CuratorStore

            saved = await CuratorStore(self.hass).async_get_room_mapping()
            out: dict[str, str] = {}
            for area_id, item in (saved or {}).items():
                if isinstance(item, Mapping):
                    hk_rm = str(item.get("homekit_room") or "").strip()
                    if area_id and hk_rm:
                        out[str(area_id)] = hk_rm
            return out
        except Exception:
            return {}
    def _group_snapshots_by_room(
        self,
        snaps: list[dict[str, Any]],
        hk_room_by_area: Mapping[str, str],
    ) -> list[dict[str, Any]]:
        by_room: dict[str, list[str]] = {}
        for snap in snaps:
            eid = str(snap.get("entity_id") or "").strip()
            if not eid:
                continue
            area_id = str(snap.get("area_id") or "").strip()
            room = (
                hk_room_by_area.get(area_id)
                or str(snap.get("room") or snap.get("area_name") or "").strip()
                or "未分区"
            )
            by_room.setdefault(room, []).append(eid)

        groups: list[dict[str, Any]] = []
        for room, eids in sorted(by_room.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            sorted_eids = sorted(set(eids))
            if len(sorted_eids) <= _ROOM_BRIDGE_SAFE_CAP:
                groups.append({
                    "room_key": room,
                    "room": room,
                    "bridge_id": _room_bridge_id(room),
                    "bridge_name": f"UniHome {room}",
                    "entity_ids": sorted_eids,
                })
            else:
                for idx in range(0, len(sorted_eids), _ROOM_BRIDGE_SAFE_CAP):
                    part = (idx // _ROOM_BRIDGE_SAFE_CAP) + 1
                    chunk = sorted_eids[idx : idx + _ROOM_BRIDGE_SAFE_CAP]
                    rkey = f"{room}#{part}"
                    groups.append({
                        "room_key": rkey,
                        "room": room,
                        "bridge_id": _room_bridge_id(rkey),
                        "bridge_name": f"UniHome {room} #{part}",
                        "entity_ids": chunk,
                    })
        return groups

    async def async_set_room_bridges(
        self,
        *,
        enabled: bool,
        pause_primary: bool | None = None,
        start_port: int = 21065,
        snapshots: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Toggle opt-in per-room HAP sub-bridges on/off without losing pairings."""
        await self._async_load_store(need_import_state=True)
        bridges = self._config.setdefault("bridges", {})
        if pause_primary is None:
            pause_primary_eff = bool(self._config.get("pause_primary_for_room_bridges", True))
        else:
            pause_primary_eff = bool(pause_primary)
        self._config["pause_primary_for_room_bridges"] = pause_primary_eff

        if not enabled:
            self._config["room_bridges_enabled"] = False
            for bid, bcfg in list(bridges.items()):
                if isinstance(bcfg, dict) and bcfg.get("managed_by_room_split"):
                    await self._async_stop_sub_bridge(bid)
                    bcfg["enabled"] = False
            if self._config.get("enabled") and isinstance(self._config.get("active"), Mapping) and self._server is None:
                await self.async_start(dict(self._config["active"]), snapshots=snapshots)
            else:
                self._sync_mdns_records()
                self._recompute_bridged_eids()
            await self._async_save_store()
            self._release_heavy_ram()
            self.omni.update_module_options("hap", {"room_bridges_enabled": False})
            return {"ok": True, **self.status()}

        # enabled == True
        src_filter, src_ec = self._active_source_filter_and_ec()
        base_snaps = (
            self.omni.sync_all_to_switchboard("ha")
            if snapshots is None and callable(getattr(self.omni, "sync_all_to_switchboard", None))
            else (self.omni.build_entity_snapshots() if snapshots is None else snapshots)
        )
        filtered_snaps = _filter_hap_snapshots(base_snaps, src_filter)
        hk_room_by_area = await self._async_load_curator_hk_rooms()
        plan = self._group_snapshots_by_room(filtered_snaps, hk_room_by_area)

        if pause_primary_eff and self._server is not None:
            await self._async_stop_primary()

        planned_by_id: dict[str, dict[str, Any]] = {}
        existing_by_rkey = {
            str(bcfg.get("room_key") or ""): bid
            for bid, bcfg in bridges.items()
            if isinstance(bcfg, Mapping) and bcfg.get("managed_by_room_split") and bcfg.get("room_key")
        }

        for grp in plan:
            rkey = grp["room_key"]
            bid = existing_by_rkey.get(rkey) or grp["bridge_id"]
            prev = bridges.get(bid) if isinstance(bridges.get(bid), Mapping) else {}
            prev_port = int(prev.get("port") or 0)
            reserved_ports = self._reserved_ports(exclude_bridge_id=bid)
            if not (prev_port > 0 and prev_port not in reserved_ports):
                prev_port = await run_blocking(self.hass, _alloc_free_port, start_port, reserved_ports)
            if prev_port <= 0:
                _LOG.warning("SmartCore HAP room bridge skipped for %s: no free port", rkey)
                continue
            eid_set = set(grp["entity_ids"])
            sub_ec = {k: v for k, v in src_ec.items() if k in eid_set}
            bname = str(prev.get("bridge_name") or "") or _unique_bridge_name(
                grp["bridge_name"], self._reserved_names(exclude_bridge_id=bid)
            )
            cfg_entry: dict[str, Any] = {
                "bridge_id": bid,
                "bridge_name": bname,
                "bind_ip": "0.0.0.0",
                "port": prev_port,
                "mac": str(prev.get("mac") or _random_mac()),
                "pincode": str(prev.get("pincode") or _random_pincode()),
                "setup_id": str(prev.get("setup_id") or _random_setup_id()),
                "category": 2,
                "config_version": int(prev.get("config_version") or 1),
                "room": grp["room"],
                "room_key": rkey,
                "enabled": True,
                "managed_by_room_split": True,
                "filter": {"include_entities": list(grp["entity_ids"])},
                "entity_config": sub_ec,
            }
            bridges[bid] = cfg_entry
            planned_by_id[bid] = cfg_entry

        # Stop & disable managed room bridges that have no remaining entities
        for bid, bcfg in list(bridges.items()):
            if isinstance(bcfg, dict) and bcfg.get("managed_by_room_split") and bid not in planned_by_id:
                await self._async_stop_sub_bridge(bid)
                bcfg["enabled"] = False
                bcfg["filter"] = {"include_entities": []}

        self._config["room_bridges_enabled"] = True
        self._config["enabled"] = True
        if not pause_primary_eff and isinstance(self._config.get("active"), Mapping) and self._server is None:
            await self.async_start(dict(self._config["active"]), snapshots=base_snaps)

        for bid, bcfg in planned_by_id.items():
            if bid in self._sub_servers:
                srv = self._sub_servers[bid]
                if hasattr(srv, "set_entity_config_json"):
                    with suppress(Exception):
                        await run_blocking(
                            self.hass,
                            srv.set_entity_config_json,
                            _json_dumps(bcfg.get("entity_config") or {}, ensure_ascii=False),
                        )
                await self._async_sync_sub_devices(bid, srv, bcfg.get("filter"), snapshots=base_snaps)
            else:
                await self._async_start_sub_bridge(bid, bcfg, snapshots=base_snaps)

        self._sync_mdns_records()
        self._recompute_bridged_eids()
        await self._async_save_store()
        self._release_heavy_ram()
        self.omni.update_module_options("hap", {"enabled": True, "room_bridges_enabled": True})
        return {"ok": True, **self.status()}
    async def async_apply_config_update(
        self,
        *,
        entry_id: str = "",
        filter_cfg: Mapping[str, Any] | None = None,
        entity_config: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Sync updated HomeKit Curator filter & entity_config into live SmartCore HAP."""
        await self._async_load_store()
        active = self._config.get("active")
        if not isinstance(active, dict):
            return {"synced": False, "reason": "no_active_bridge"}
        tid = str(active.get("takeover_entry_id") or "").strip()
        if entry_id and tid and tid != entry_id:
            return {"synced": False, "reason": "entry_id_mismatch"}

        if filter_cfg is not None:
            active["filter"] = dict(filter_cfg)
        if entity_config is not None:
            active["entity_config"] = _sanitize_entity_config(entity_config)
        await self._async_save_store()
        self._release_heavy_ram()

        if self._config.get("room_bridges_enabled"):
            res = await self.async_set_room_bridges(enabled=True)
            return {
                "synced": bool(res.get("ok")),
                "room_bridges": True,
                "bridged_count": sum(int(b.get("entity_count") or 0) for b in res.get("bridges") or ()),
            }

        srv = self._server
        if srv is not None and self._running:
            if entity_config is not None and hasattr(srv, "set_entity_config_json"):
                with suppress(Exception):
                    await run_blocking(
                        self.hass,
                        srv.set_entity_config_json,
                        _json_dumps(active.get("entity_config") or {}, ensure_ascii=False),
                    )
            count = await self.async_refresh_devices()
            return {"synced": True, "bridged_count": count}

        return {"synced": True, "bridged_count": 0, "running": False}
    def matches_entity(self, snap: Mapping[str, Any]) -> bool:
        """Return True if *snap* matches the active primary or any running sub-bridge filter."""
        if self._server is not None:
            active = self._config.get("active")
            flt = active.get("filter") if isinstance(active, Mapping) else None
            if not isinstance(flt, Mapping) or not flt or _filter_hap_snapshots([dict(snap)], flt):
                return True
        bridges = self._config.get("bridges") or {}
        for bid in self._sub_servers:
            bcfg = bridges.get(bid)
            flt = bcfg.get("filter") if isinstance(bcfg, Mapping) else None
            if not isinstance(flt, Mapping) or not flt or _filter_hap_snapshots([dict(snap)], flt):
                return True
        return self._server is None and not self._sub_servers
    async def _async_sync_srv_core(
        self,
        srv: Any,
        flt: Any,
        snapshots: list[dict[str, Any]] | None,
    ) -> tuple[int, frozenset[str] | None]:
        base_snaps = self.omni.build_entity_snapshots() if snapshots is None else snapshots
        snaps = _filter_hap_snapshots(base_snaps, flt)
        if flt:
            bridged: set[str] = {str(s["entity_id"]) for s in snaps if s.get("entity_id")}
            if isinstance(flt, Mapping):
                bridged |= _lower_set(flt.get("include_entities")) - _lower_set(flt.get("exclude_entities"))
            bridged_frozen: frozenset[str] | None = frozenset(bridged)
        else:
            bridged_frozen = None
        if hasattr(srv, "sync_from_switchboard"):
            if snapshots is None and snaps:
                self.omni._push_snapshots_to_switchboard(self.omni.switchboard, snaps, "ha")
            eids = [str(s["entity_id"]) for s in snaps if s.get("entity_id")] if flt else None
            await run_blocking(self.hass, srv.sync_from_switchboard, eids)
            return len(snaps), bridged_frozen
        await run_blocking(
            self.hass,
            srv.update_devices_json,
            _json_dumps(snaps, allow_nan=False, ensure_ascii=False),
        )
        return len(snaps), bridged_frozen
    async def _async_sync_srv_devices(
        self,
        srv: Any,
        flt: Any,
        snapshots: list[dict[str, Any]] | None = None,
    ) -> int:
        count, bridged_frozen = await self._async_sync_srv_core(srv, flt, snapshots)
        self._primary_bridged = bridged_frozen
        self._recompute_bridged_eids()
        return count
    async def _async_sync_sub_devices(
        self,
        bid: str,
        srv: Any,
        flt: Any,
        snapshots: list[dict[str, Any]] | None = None,
    ) -> int:
        count, bridged_frozen = await self._async_sync_srv_core(srv, flt, snapshots)
        self._sub_bridged[bid] = bridged_frozen
        if bid in self._sub_meta:
            self._sub_meta[bid]["entity_count"] = count
        return count
    def _resolve_state_persist_path(
        self,
        config: Mapping[str, Any],
        *,
        bridge_id: str = "",
    ) -> Path | None:
        hass = self.hass
        if hass is None:
            return None
        cfg_obj = getattr(hass, "config", None)
        if cfg_obj is None:
            return None
        raw_dir = getattr(cfg_obj, "config_dir", None)
        if isinstance(raw_dir, str) and raw_dir.strip() == "/nonexistent-ha-config":
            return None
        bid = str(bridge_id or config.get("bridge_id") or "").strip()
        tid = str(config.get("takeover_entry_id") or "").strip()
        if bid:
            safe_bid = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in bid)
            filename = f"unihome.smartcore_hap_state.{safe_bid}.json"
        elif tid:
            safe_tid = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in tid)
            filename = f"unihome.smartcore_hap_state.{safe_tid}.json"
        else:
            filename = "unihome.smartcore_hap_state.json"
        path_fn = getattr(cfg_obj, "path", None)
        if callable(path_fn):
            with suppress(Exception):
                raw_path = path_fn(".storage", filename)
                if isinstance(raw_path, (str, Path)):
                    s = str(raw_path).strip()
                    if s and not s.startswith("/nonexistent-ha-config"):
                        return Path(s).expanduser()
        if isinstance(raw_dir, (str, Path)) and str(raw_dir).strip():
            return Path(raw_dir).expanduser() / ".storage" / filename
        return None
    async def _async_persist_srv_state(
        self,
        srv: Any,
        persist_path: Path | None,
        last_pgen: int,
        *,
        is_primary: bool,
    ) -> tuple[bool, int]:
        native_persists = persist_path is not None and callable(getattr(srv, "set_state_persist_path", None))
        persisted = native_persists
        cur_pgen = (
            int(srv.pairing_generation())
            if callable(getattr(srv, "pairing_generation", None))
            else last_pgen
        )
        # Only export to Python disk/Store when Rust native file persistence is unavailable or persist_path is None
        need_export = (persist_path is not None and not native_persists) or (
            is_primary
            and persist_path is None
            and isinstance(self._config.get("active"), dict)
        )
        if need_export and callable(getattr(srv, "export_state_json", None)):
            raw = ""
            with suppress(Exception):
                raw = await run_blocking(self.hass, srv.export_state_json)
            if raw:
                exported = _json_loads(raw)
                if isinstance(exported, dict):
                    if persist_path is not None and not native_persists:
                        try:
                            await run_blocking(
                                self.hass, atomic_write_json, persist_path, exported, mode=0o600
                            )
                            persisted = True
                        except Exception as err:
                            _LOG.warning("SmartCore HAP fallback persist failed (%s): %s", persist_path, err)
                    if is_primary and persist_path is None and isinstance(self._config.get("active"), dict):
                        self._config["active"]["import_state"] = exported
                        self._trimmed_import_state = False
                        await self._async_save_store()
                        self._release_heavy_ram()
                        persisted = True
        return persisted, cur_pgen
    async def _async_persist_dirty_state(self, srv: Any) -> bool:
        persisted, cur_pgen = await self._async_persist_srv_state(
            srv, self._state_persist_path, self._last_pairing_gen, is_primary=True
        )
        self._last_pairing_gen = cur_pgen
        return persisted
    async def async_poll_state_changes(self) -> dict[str, bool]:
        """Check native HAP server dirty flags, persist state, and refresh mDNS TXT ``sf``/``c#``."""
        if not self._running:
            return {
                "state_dirty": False,
                "mdns_dirty": False,
                "persisted": False,
                "mdns_updated": False,
            }
        any_state_dirty = False
        any_mdns_dirty = False
        any_persisted = False
        any_mdns_updated = False

        srv = self._server
        if srv is not None:
            take_state = getattr(srv, "take_state_dirty", None)
            take_mdns = getattr(srv, "take_mdns_dirty", None)
            state_dirty = bool(take_state()) if callable(take_state) else False
            mdns_dirty = bool(take_mdns()) if callable(take_mdns) else False
            any_state_dirty |= state_dirty
            any_mdns_dirty |= mdns_dirty
            if state_dirty:
                any_persisted |= await self._async_persist_dirty_state(srv)
            if mdns_dirty and self._server is srv and self._running:
                await self._async_advertise_mdns(srv, int(self._bridge_meta.get("port") or 0))
                any_mdns_updated = True

        for bid, sub_srv in list(self._sub_servers.items()):
            take_state = getattr(sub_srv, "take_state_dirty", None)
            take_mdns = getattr(sub_srv, "take_mdns_dirty", None)
            state_dirty = bool(take_state()) if callable(take_state) else False
            mdns_dirty = bool(take_mdns()) if callable(take_mdns) else False
            any_state_dirty |= state_dirty
            any_mdns_dirty |= mdns_dirty
            if state_dirty:
                persisted, cur_pgen = await self._async_persist_srv_state(
                    sub_srv,
                    self._sub_persist.get(bid),
                    self._sub_pairing_gen.get(bid, 0),
                    is_primary=False,
                )
                self._sub_pairing_gen[bid] = cur_pgen
                any_persisted |= persisted
            if mdns_dirty and self._sub_servers.get(bid) is sub_srv and self._running:
                await self._async_advertise_mdns(
                    sub_srv,
                    int((self._sub_meta.get(bid) or {}).get("port") or 0),
                    bridge_id=bid,
                )
                any_mdns_updated = True

        return {
            "state_dirty": any_state_dirty,
            "mdns_dirty": any_mdns_dirty,
            "persisted": any_persisted,
            "mdns_updated": any_mdns_updated,
        }
    def _schedule_state_poll(self) -> None:
        if self._poll_handle is not None or not self._running or (self._server is None and not self._sub_servers):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if loop.is_closed():
            return
        self._poll_handle = loop.call_later(2.0, self._on_state_poll_timer)
    def _on_state_poll_timer(self) -> None:
        self._poll_handle = None
        if not self._running or (self._server is None and not self._sub_servers):
            return
        if self._poll_task is not None and not self._poll_task.done():
            self._schedule_state_poll()
            return
        coro = self._async_state_poll_tick()
        create_t: Any = getattr(self.hass, "async_create_task", None) if self.hass is not None else None
        if callable(create_t):
            self._poll_task = create_t(coro)
        else:
            self._poll_task = asyncio.create_task(coro)
    async def _async_state_poll_tick(self) -> None:
        cancelled = False
        try:
            await self.async_poll_state_changes()
        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception:
            _LOG.debug("SmartCore HAP state poll failed", exc_info=True)
        finally:
            self._poll_task = None
            if not cancelled and self._running and (self._server is not None or self._sub_servers):
                self._schedule_state_poll()
    def _cancel_state_poll(self) -> None:
        if self._poll_handle is not None:
            self._poll_handle.cancel()
            self._poll_handle = None
        poll_task, self._poll_task = self._poll_task, None
        if poll_task is not None:
            if not poll_task.done():
                poll_task.cancel()
            elif not poll_task.cancelled():
                poll_task.exception()
    async def _async_cancel_state_poll(self) -> None:
        if self._poll_handle is not None:
            self._poll_handle.cancel()
            self._poll_handle = None
        task, self._poll_task = self._poll_task, None
        if task is not None:
            if not task.done():
                task.cancel()
            elif not task.cancelled():
                task.exception()
            with suppress(asyncio.CancelledError, Exception):
                await task
    async def async_refresh_devices(
        self,
        *,
        snapshots: list[dict[str, Any]] | None = None,
    ) -> int:
        """Re-apply active HAP filters against current HA states across primary and sub-bridges."""
        if not self._running:
            return 0
        total = 0
        base_snaps = (
            self.omni.sync_all_to_switchboard("ha")
            if snapshots is None and callable(getattr(self.omni, "sync_all_to_switchboard", None))
            else (self.omni.build_entity_snapshots() if snapshots is None else snapshots)
        )
        need_primary_mdns: tuple[Any, int] | None = None
        need_sub_mdns: list[tuple[str, Any, int]] = []

        srv = self._server
        if srv is not None:
            prev_cv = srv.metrics().get("config_version")
            active = self._config.get("active")
            flt = active.get("filter") if isinstance(active, Mapping) else None
            total += await self._async_sync_srv_devices(srv, flt, base_snaps)
            new_cv = srv.metrics().get("config_version")
            if new_cv != prev_cv and self._server is srv and self._running:
                need_primary_mdns = (srv, int(self._bridge_meta.get("port") or 0))

        bridges = self._config.get("bridges") or {}
        for bid, sub_srv in list(self._sub_servers.items()):
            prev_cv = sub_srv.metrics().get("config_version")
            bcfg = bridges.get(bid)
            flt = bcfg.get("filter") if isinstance(bcfg, Mapping) else None
            total += await self._async_sync_sub_devices(bid, sub_srv, flt, base_snaps)
            new_cv = sub_srv.metrics().get("config_version")
            if new_cv != prev_cv and self._sub_servers.get(bid) is sub_srv and self._running:
                need_sub_mdns.append((bid, sub_srv, int((self._sub_meta.get(bid) or {}).get("port") or 0)))

        self._recompute_bridged_eids()
        poll_res = await self.async_poll_state_changes()
        if not poll_res.get("mdns_updated"):
            if need_primary_mdns is not None:
                p_srv, p_port = need_primary_mdns
                if self._server is p_srv and self._running:
                    await self._async_advertise_mdns(p_srv, p_port)
            for bid, s_srv, s_port in need_sub_mdns:
                if self._sub_servers.get(bid) is s_srv and self._running:
                    await self._async_advertise_mdns(s_srv, s_port, bridge_id=bid)
        return total
    async def async_ensure_started(
        self,
        *,
        snapshots: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        await self._async_load_store(need_import_state=True)
        if self._running:
            return {"ok": True, "already_running": True, **self.status()}

        cfg = self._config.get("active")
        bridges = self._config.get("bridges") or {}
        has_enabled_subs = any(
            isinstance(bcfg, Mapping) and bcfg.get("enabled", True) for bcfg in bridges.values()
        )
        if not isinstance(cfg, Mapping) and not has_enabled_subs:
            return await self.async_create_bridge()

        was_enabled = bool(self._config.get("enabled"))
        room_enabled = bool(self._config.get("room_bridges_enabled", False))
        pause_primary = bool(self._config.get("pause_primary_for_room_bridges", True))

        primary_res: dict[str, Any] = {"ok": True}
        if isinstance(cfg, Mapping) and not (room_enabled and pause_primary):
            primary_res = await self.async_start(dict(cfg), snapshots=snapshots)

        if has_enabled_subs:
            for bid, bcfg in list(bridges.items()):
                if not isinstance(bcfg, Mapping) or not bcfg.get("enabled", True):
                    continue
                if bcfg.get("managed_by_room_split") and not room_enabled:
                    continue
                await self._async_start_sub_bridge(bid, dict(bcfg), snapshots=snapshots)

        if primary_res.get("ok") or self._sub_servers:
            self._config["enabled"] = True
            await self._async_save_store()
            if isinstance(cfg, Mapping):
                desired_port = primary_res.get("port", cfg.get("port", 21065))
                desired_name = str(cfg.get("bridge_name") or "UniHome SmartCore Bridge")
                cur_hap_opt = self.omni.smartcore_options().get("hap") or {}
                if (
                    not was_enabled
                    or not bool(cur_hap_opt.get("enabled"))
                    or cur_hap_opt.get("port") != desired_port
                    or cur_hap_opt.get("bridge_name") != desired_name
                    or bool(cur_hap_opt.get("room_bridges_enabled", False)) != room_enabled
                ):
                    patch: dict[str, Any] = {
                        "enabled": True,
                        "port": desired_port,
                        "bridge_name": desired_name,
                        "room_bridges_enabled": room_enabled,
                    }
                    if cfg.get("takeover_entry_id"):
                        patch["takeover_entry_id"] = str(cfg["takeover_entry_id"])
                    self.omni.update_module_options("hap", patch)
            self._schedule_state_poll()
        return {"ok": bool(self._running), **self.status()}
    async def _build_and_start_server(
        self,
        config: Mapping[str, Any],
        *,
        bridge_id: str = "",
        _fresh_bridge: bool = False,
        _prefer_config_import: bool = False,
    ) -> tuple[Any, Path | None, dict[str, Any], int]:
        effective_cfg = dict(config)
        persist_path = self._resolve_state_persist_path(effective_cfg, bridge_id=bridge_id)

        # Bug 5: prefer latest persist_path on restarts unless takeover explicitly supplied fresh state
        if not _fresh_bridge and not _prefer_config_import and persist_path is not None:
            disk_state = await run_blocking(self.hass, read_json_file, persist_path, dict_only=True)
            if isinstance(disk_state, dict) and disk_state.get("private_key_hex"):
                exp_mac = str(effective_cfg.get("mac") or "").strip().lower()
                disk_mac = str(disk_state.get("mac") or "").strip().lower()
                if not exp_mac or not disk_mac or exp_mac == disk_mac:
                    effective_cfg["import_state"] = disk_state

        if effective_cfg.get("takeover_entry_id") and effective_cfg.get("import_state") is None and not bridge_id:
            await self._async_load_store(need_import_state=True)
            disk_active = self._config.get("active")
            if isinstance(disk_active, Mapping) and disk_active.get("import_state") is not None:
                effective_cfg["import_state"] = disk_active["import_state"]

        effective_cfg["entity_config"] = _sanitize_entity_config(effective_cfg.get("entity_config"))
        nat = self.omni._native or get_native_core()
        self.omni.ensure_active()
        srv = await run_blocking(
            self.hass,
            nat.HapBridgeServer,
            _json_dumps(effective_cfg, ensure_ascii=False),
            self.omni.switchboard,
        )
        if persist_path is not None and callable(getattr(srv, "set_state_persist_path", None)):
            try:
                await run_blocking(self.hass, srv.set_state_persist_path, str(persist_path))
            except Exception as err:
                _LOG.warning("SmartCore HAP set_state_persist_path(%s) failed: %s", persist_path, err)
        return srv, persist_path, effective_cfg, 0
    async def async_start(
        self,
        config: Mapping[str, Any],
        *,
        snapshots: list[dict[str, Any]] | None = None,
        _fresh_bridge: bool = False,
        _prefer_config_import: bool = False,
    ) -> dict[str, Any]:
        await self._async_stop_primary()
        srv, persist_path, effective_cfg, _ = await self._build_and_start_server(
            config,
            _fresh_bridge=_fresh_bridge,
            _prefer_config_import=_prefer_config_import,
        )
        count = await self._async_sync_srv_devices(srv, effective_cfg.get("filter"), snapshots)
        bound_port = await run_blocking(self.hass, srv.start)
        self._server = srv
        self._state_persist_path = persist_path
        self._last_pairing_gen = (
            int(srv.pairing_generation())
            if callable(getattr(srv, "pairing_generation", None))
            else 0
        )
        self._bridge_meta = {
            "bridge_name": effective_cfg.get("bridge_name", "UniHome SmartCore Bridge"),
            "port": bound_port,
            "mac": effective_cfg.get("mac", ""),
            "takeover_entry_id": str(effective_cfg.get("takeover_entry_id") or ""),
            "setup_uri": srv.setup_uri(),
            "entity_count": count,
        }
        self._recompute_bridged_eids()
        self._release_heavy_ram()
        await self._async_advertise_mdns(srv, bound_port)
        if callable(getattr(srv, "take_state_dirty", None)):
            srv.take_state_dirty()
        if callable(getattr(srv, "take_mdns_dirty", None)):
            srv.take_mdns_dirty()
        self._schedule_state_poll()
        return {"ok": True, "port": bound_port, **self.status()}

    async def _async_start_sub_bridge(
        self,
        bridge_id: str,
        config: Mapping[str, Any],
        *,
        snapshots: list[dict[str, Any]] | None = None,
        _fresh_bridge: bool = False,
    ) -> dict[str, Any]:
        await self._async_stop_sub_bridge(bridge_id)
        try:
            srv, persist_path, effective_cfg, _ = await self._build_and_start_server(
                config,
                bridge_id=bridge_id,
                _fresh_bridge=_fresh_bridge,
            )
            count = await self._async_sync_sub_devices(bridge_id, srv, effective_cfg.get("filter"), snapshots)
            bound_port = await run_blocking(self.hass, srv.start)
        except Exception as err:
            _LOG.warning("SmartCore HAP sub-bridge %s failed to start: %s", bridge_id, err)
            return {"ok": False, "error": str(err)}
        self._sub_servers[bridge_id] = srv
        self._sub_persist[bridge_id] = persist_path
        self._sub_pairing_gen[bridge_id] = (
            int(srv.pairing_generation())
            if callable(getattr(srv, "pairing_generation", None))
            else 0
        )
        self._sub_meta[bridge_id] = {
            "bridge_id": bridge_id,
            "bridge_name": effective_cfg.get("bridge_name", bridge_id),
            "port": bound_port,
            "mac": effective_cfg.get("mac", ""),
            "room": str(effective_cfg.get("room") or ""),
            "room_key": str(effective_cfg.get("room_key") or ""),
            "managed_by_room_split": bool(effective_cfg.get("managed_by_room_split", False)),
            "setup_uri": srv.setup_uri(),
            "entity_count": count,
        }
        self._recompute_bridged_eids()
        await self._async_advertise_mdns(srv, bound_port, bridge_id=bridge_id)
        if callable(getattr(srv, "take_state_dirty", None)):
            srv.take_state_dirty()
        if callable(getattr(srv, "take_mdns_dirty", None)):
            srv.take_mdns_dirty()
        self._schedule_state_poll()
        return {"ok": True, "port": bound_port}
    def _sync_mdns_records(self) -> None:
        records: list[Any] = []
        srv = self._server
        if srv is not None:
            p = int(self._bridge_meta.get("port") or 0)
            if p > 0:
                with suppress(Exception):
                    records.append(_json_loads(srv.mdns_record_json(p)))
        for bid, sub_srv in self._sub_servers.items():
            p = int((self._sub_meta.get(bid) or {}).get("port") or 0)
            if p > 0:
                with suppress(Exception):
                    records.append(_json_loads(sub_srv.mdns_record_json(p)))
        with suppress(Exception):
            self.omni.mdns.set_records_json(_json_dumps(records, ensure_ascii=False))
    async def _async_advertise_mdns(self, srv: Any, port: int, *, bridge_id: str = "") -> None:
        try:
            rec = _json_loads(srv.mdns_record_json(port))
            self._sync_mdns_records()
            prev = self._sub_mdns.get(bridge_id) if bridge_id else self._mdns_handle
            handle = await async_register_mdns_service(
                self.hass,
                service_type="_hap._tcp.local.",
                service_name=f"{rec['instance_name']}._hap._tcp.local.",
                port=port,
                properties={str(k): str(v) for k, v in rec.get("txt") or ()},
                server=f"{rec['host_name']}.local.",
                prev_handle=prev,
            )
            if bridge_id:
                self._sub_mdns[bridge_id] = handle
            else:
                self._mdns_handle = handle
        except ImportError:
            pass
        except Exception as err:
            _LOG.warning("SmartCore HAP mDNS advertise failed: %s", err)
    def update_camera_snapshot(self, entity_id: str, jpeg_bytes: bytes) -> None:
        if not jpeg_bytes:
            return
        if self._server is not None:
            self._server.set_camera_snapshot(entity_id, jpeg_bytes)
        for sub_srv in self._sub_servers.values():
            sub_srv.set_camera_snapshot(entity_id, jpeg_bytes)
    _omni_module_key = "hap"
    async def _async_stop_primary(self) -> None:
        if self._server is not None and self._running:
            take_state = getattr(self._server, "take_state_dirty", None)
            if not callable(take_state) or bool(take_state()):
                with suppress(Exception):
                    await self._async_persist_dirty_state(self._server)
        if self._mdns_handle is not None:
            azc, info = self._mdns_handle
            self._mdns_handle = None
            with suppress(Exception):
                await azc.async_unregister_service(info)
        if self._server is not None:
            srv, self._server = self._server, None
            with suppress(Exception):
                await run_blocking(self.hass, srv.stop)
        self._state_persist_path = None
        self._last_pairing_gen = 0
        self._primary_bridged = None
        self._sync_mdns_records()
        self._recompute_bridged_eids()
    async def _async_stop_sub_bridge(self, bridge_id: str) -> None:
        sub_srv = self._sub_servers.get(bridge_id)
        if sub_srv is not None and self._running:
            take_state = getattr(sub_srv, "take_state_dirty", None)
            if not callable(take_state) or bool(take_state()):
                with suppress(Exception):
                    await self._async_persist_srv_state(
                        sub_srv,
                        self._sub_persist.get(bridge_id),
                        self._sub_pairing_gen.get(bridge_id, 0),
                        is_primary=False,
                    )
        handle = self._sub_mdns.pop(bridge_id, None)
        if handle is not None:
            azc, info = handle
            with suppress(Exception):
                await azc.async_unregister_service(info)
        srv = self._sub_servers.pop(bridge_id, None)
        if srv is not None:
            with suppress(Exception):
                await run_blocking(self.hass, srv.stop)
        self._sub_persist.pop(bridge_id, None)
        self._sub_pairing_gen.pop(bridge_id, None)
        self._sub_bridged.pop(bridge_id, None)
        self._sub_meta.pop(bridge_id, None)
        self._sync_mdns_records()
        self._recompute_bridged_eids()
    async def async_stop(self) -> None:
        await self._async_cancel_state_poll()
        if self._running:
            with suppress(Exception):
                await self.async_poll_state_changes()
        await self._async_stop_primary()
        for bid in list(self._sub_servers):
            await self._async_stop_sub_bridge(bid)
        self._running = False
        self._bridged_eids = None
        self._sync_mdns_records()
        self.omni.recompute_tracked_entities()
    async def async_plan_auto_shards(
        self,
        *,
        strategy: str = "preserve_single_then_domain",
        max_per_bridge: int = 149,
        snapshots: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Plan 150-accessory HomeKit auto-sharding using native Rust ``hap_plan_shards_py``."""
        await self._async_load_store()
        src_filter, _ = self._active_source_filter_and_ec()
        base_snaps = (
            self.omni.build_entity_snapshots() if snapshots is None else snapshots
        )
        filtered = _filter_hap_snapshots(base_snaps, src_filter)
        active = self._config.get("active") if isinstance(self._config.get("active"), Mapping) else {}
        base_name = str(active.get("bridge_name") or "UniHome SmartCore Bridge")
        base_mac = str(active.get("mac") or _random_mac())
        base_setup = str(active.get("setup_id") or _random_setup_id())
        pinned: dict[str, int] = {}
        if self._server is not None and callable(getattr(self._server, "aid_for_entity", None)):
            for snap in filtered:
                eid = str(snap.get("entity_id") or "")
                if eid:
                    aid = self._server.aid_for_entity(eid)
                    if isinstance(aid, int) and not isinstance(aid, bool) and aid > 1:
                        pinned[eid] = aid
        nat = self.omni._native or get_native_core()
        plan_fn = getattr(nat, "hap_plan_shards_py", None)
        cap = max(1, min(149, int(max_per_bridge)))
        if callable(plan_fn):
            raw = await run_blocking(
                self.hass,
                plan_fn,
                base_name,
                base_mac,
                base_setup,
                _json_dumps(filtered, allow_nan=False, ensure_ascii=False),
                _json_dumps(pinned, ensure_ascii=False),
                strategy,
                cap,
            )
            shards = list(_json_loads(raw))
        else:
            eids = sorted(str(x.get("entity_id") or "") for x in filtered if x.get("entity_id"))
            shards = [
                {
                    "shard_index": idx,
                    "shard_key": "primary" if idx == 0 else f"overflow_{idx}",
                    "bridge_name": base_name if idx == 0 else f"{base_name} (#{idx + 1})",
                    "mac": base_mac if idx == 0 else _random_mac(),
                    "setup_id": base_setup if idx == 0 else _random_setup_id(),
                    "port_offset": idx,
                    "entity_ids": eids[pos : pos + cap],
                }
                for idx, pos in enumerate(range(0, max(1, len(eids)), cap))
            ]
        return {
            "ok": True,
            "total_entities": len(filtered),
            "max_per_bridge": cap,
            "accessory_ceiling": 150,
            "requires_sharding": len(filtered) > cap,
            "shards": shards,
        }
    def status(self, *, include_qr: bool = True) -> dict[str, Any]:
        metrics = dict(self._server.metrics()) if self._server is not None else {}
        sub_list: list[dict[str, Any]] = []
        stored_bridges = self._config.get("bridges") or {}
        for bid, bcfg in stored_bridges.items():
            if not isinstance(bcfg, Mapping):
                continue
            sub_srv = self._sub_servers.get(bid)
            smeta = self._sub_meta.get(bid) or {}
            s_metrics = dict(sub_srv.metrics()) if sub_srv is not None else {}
            raw_flt = bcfg.get("filter")
            flt = raw_flt if isinstance(raw_flt, Mapping) else {}
            raw_inc = flt.get("include_entities")
            inc = raw_inc if isinstance(raw_inc, (list, tuple, set, frozenset)) else ()
            item: dict[str, Any] = {
                "bridge_id": bid,
                "bridge_name": smeta.get("bridge_name") or bcfg.get("bridge_name") or bid,
                "port": smeta.get("port") or bcfg.get("port") or 0,
                "mac": smeta.get("mac") or bcfg.get("mac") or "",
                "room": smeta.get("room") or bcfg.get("room") or "",
                "managed_by_room_split": bool(bcfg.get("managed_by_room_split", False)),
                "enabled": bool(bcfg.get("enabled", True)),
                "running": sub_srv is not None,
                "entity_count": int(smeta.get("entity_count") or len(inc)),
                "metrics": s_metrics,
            }
            if include_qr and sub_srv is not None:
                item["setup_uri"] = smeta.get("setup_uri", "")
                qr_svg = smeta.get("setup_qr_svg", "")
                if not qr_svg:
                    with suppress(Exception):
                        qr_svg = str(sub_srv.setup_qr_svg() or "")
                item["setup_qr_svg"] = qr_svg
            sub_list.append(item)

        out: dict[str, Any] = {
            "enabled": bool(self._config.get("enabled", False)),
            "running": self._running,
            "primary_running": self._server is not None,
            "room_bridges_enabled": bool(self._config.get("room_bridges_enabled", False)),
            "pause_primary_for_room_bridges": bool(self._config.get("pause_primary_for_room_bridges", True)),
            "bridge_name": self._bridge_meta.get("bridge_name") or (self._config.get("active") or {}).get("bridge_name", ""),
            "port": self._bridge_meta.get("port") or (self._config.get("active") or {}).get("port", 0),
            "takeover_entry_id": self._bridge_meta.get("takeover_entry_id") or (self._config.get("active") or {}).get("takeover_entry_id", ""),
            "backups": {
                k: {bk: bv for bk, bv in v.items() if bk != "backup_dir"}
                for k, v in (self._config.get("backups") or {}).items()
                if isinstance(v, Mapping)
            },
            "metrics": metrics,
            "bridges": sub_list,
            "shard_summary": {
                "primary_entities": max(0, int(metrics.get("accessory_count") or (self._bridge_meta.get("entity_count") or 0))),
                "sub_bridge_entities": sum(int(b.get("entity_count") or 0) for b in sub_list),
                "shard_count": (1 if (self._server is not None or self._config.get("active")) else 0) + len(sub_list),
                "max_entities_per_bridge": 149,
                "accessory_ceiling": 150,
                "near_limit": int(metrics.get("accessory_count") or (self._bridge_meta.get("entity_count") or 0)) >= 135,
            },
        }
        if include_qr:
            out["setup_uri"] = self._bridge_meta.get("setup_uri", "")
            qr_svg = self._bridge_meta.get("setup_qr_svg", "")
            if not qr_svg and self._server is not None:
                with suppress(Exception):
                    qr_svg = str(self._server.setup_qr_svg() or "")
            out["setup_qr_svg"] = qr_svg
        return out


__all__ = ["SmartCoreHapManager"]
