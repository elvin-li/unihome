"""Home Assistant manager for Matter & Google Home bridge (HAMH / Matterbridge / native HA).

Zero startup overhead when disabled: no background timers or network requests run until
enabled or explicitly invoked by the Ecosystems -> Bridge UI.
"""

from __future__ import annotations



import asyncio
from collections.abc import Mapping, Sequence
import logging
import os
from typing import Any

from homeassistant.core import HomeAssistant

from .._util import format_url_host

from unihome.platforms.matter_bridge import (
    DEFAULT_HAMH_URL,
    DEFAULT_MATTERBRIDGE_URL,
    DOMAIN_TO_MATTER,
    BridgeFilter,
    EntitySnapshot,
    MatterBridgeClient,
    MatterBridgeClientError,
    build_export_config,
    build_filter_preview,
    detect_local_bridge_servers,
    export_hamh_bridge_config,
    generate_pairing_info,
    normalize_bridge_url,
)

from .._util import (
    area_name_map,
    clone_json as _clone_json,
    enum_str,
    get_entity_entry,
)
from ..const import DOMAIN
from ..core.redact import resolve_masked_secret
from .config import devices_for_config_entries
from .base import EcosystemAdapter, make_private_store

_LOG = logging.getLogger(__name__)
STORE_VERSION = 1
STORE_KEY = f"{DOMAIN}.matter_bridge"
INJECT_BRIDGE_CLIENT = "matter_bridge_client_factory"

_DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "backend": "auto",
    "base_url": DEFAULT_HAMH_URL,
    "auth_token": "",
    "bridge_name": "UniHome Google Bridge",
    "bridge_port": 5540,
    "country_code": "CN",
    "passcode": 20202021,
    "discriminator": 3840,
    "vendor_id": 0xFFF1,
    "product_id": 0x8000,
    "project_id": "",
    "selected_bridge_id": "",
    "filter": {
        "mode": "include",
        "domains": ["light", "switch", "climate", "cover", "fan"],
        "areas": [],
        "labels": [],
        "include_entities": [],
        "exclude_entities": [],
        "merge_companion_sensors": True,
        "expose_unavailable": False,
    },
}


def _normalize_config(raw: Any) -> dict[str, Any]:
    d = raw if isinstance(raw, Mapping) else {}
    flt = BridgeFilter.from_mapping(d.get("filter") if isinstance(d.get("filter"), Mapping) else _DEFAULT_CONFIG["filter"])
    backend = str(d.get("backend") or "auto").strip().lower()
    if backend not in ("auto", "smartcore", "hamh", "matterbridge"):
        backend = "auto"
    raw_url = str(d.get("base_url") or DEFAULT_HAMH_URL).strip()
    try:
        base_url = normalize_bridge_url(raw_url)
    except MatterBridgeClientError:
        base_url = DEFAULT_HAMH_URL

    def _int_bound(key: str, default: int, lo: int, hi: int) -> int:
        val = d.get(key, default)
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return default
        return max(lo, min(hi, int(val)))

    return {
        "enabled": bool(d.get("enabled", False)),
        "backend": backend,
        "base_url": base_url,
        "auth_token": str(d.get("auth_token") or "").strip(),
        "bridge_name": str(d.get("bridge_name") or _DEFAULT_CONFIG["bridge_name"]).strip()
        or _DEFAULT_CONFIG["bridge_name"],
        "bridge_port": _int_bound("bridge_port", 5540, 1024, 65535),
        "country_code": (str(d.get("country_code") or "CN").strip().upper()[:2]) or "CN",
        "passcode": _int_bound("passcode", 20202021, 1, 99_999_998),
        "discriminator": _int_bound("discriminator", 3840, 0, 4095),
        "vendor_id": _int_bound("vendor_id", 0xFFF1, 0, 0xFFFF),
        "product_id": _int_bound("product_id", 0x8000, 0, 0xFFFF),
        "project_id": str(d.get("project_id") or "").strip(),
        "selected_bridge_id": str(d.get("selected_bridge_id") or "").strip(),
        "filter": flt.to_dict(),
    }


def _area_name_map(hass: Any) -> dict[str, str]:
    try:
        from homeassistant.helpers import area_registry as ar

        area_reg = ar.async_get(hass)
    except Exception:
        return {}
    return area_name_map(area_reg)


def _public_config(cfg: Mapping[str, Any]) -> dict[str, Any]:
    out = _clone_json(dict(cfg))
    tok = str(out.pop("auth_token", "") or "")
    out["has_auth_token"] = bool(tok)
    out["masked_token"] = "••••" if tok else ""
    return out


def _collect_ha_entities(hass: Any, flt: BridgeFilter | None = None) -> list[EntitySnapshot]:
    if hass is None or not hasattr(hass, "states"):
        return []
    try:
        all_states = hass.states.async_all()
    except Exception:
        return []
    if not all_states:
        return []

    cand_states: list[tuple[str, Any]] = []
    include_eids = set(flt.include_entities) if flt is not None else set()
    exclude_eids = set(flt.exclude_entities) if flt is not None else set()
    scope_domains = set(flt.domains) if flt is not None else set()
    simple_include = bool(
        flt is not None and flt.mode == "include" and not flt.areas and not flt.labels and scope_domains
    )

    for st in all_states:
        eid = str(getattr(st, "entity_id", "") or "").strip()
        if not eid or "." not in eid:
            continue
        if flt is not None:
            eid_low = eid.lower()
            dom = eid_low.partition(".")[0]
            if dom not in DOMAIN_TO_MATTER:
                continue
            if not flt.expose_unavailable and str(getattr(st, "state", "") or "").lower() == "unavailable":
                continue
            if eid_low in exclude_eids:
                continue
            if simple_include and eid_low not in include_eids and dom not in scope_domains:
                continue
        cand_states.append((eid, st))

    if not cand_states:
        return []

    ent_reg: Any = None
    dev_reg: Any = None
    area_names = _area_name_map(hass)
    try:
        from homeassistant.helpers import device_registry as dr, entity_registry as er

        dev_reg = dr.async_get(hass)
        ent_reg = er.async_get(hass)
    except Exception:
        pass

    dev_area_cache: dict[str, str] = {}
    snaps: list[EntitySnapshot] = []
    for eid, st in cand_states:
        did = ""
        aid = ""
        aname = ""
        lbls: tuple[str, ...] = ()
        if ent_reg is not None:
            entry = get_entity_entry(ent_reg, eid)
            if entry is not None:
                if (
                    getattr(entry, "disabled_by", None) is not None
                    or getattr(entry, "hidden_by", None) is not None
                    or enum_str(getattr(entry, "entity_category", None)) in ("config", "diagnostic")
                ):
                    continue
                did = str(getattr(entry, "device_id", "") or "").strip()
                aid = str(getattr(entry, "area_id", "") or "").strip()
                if not aid and did and dev_reg is not None:
                    if did in dev_area_cache:
                        aid = dev_area_cache[did]
                    else:
                        dev = dev_reg.async_get(did) if hasattr(dev_reg, "async_get") else None
                        aid = str(getattr(dev, "area_id", "") or "").strip() if dev is not None else ""
                        dev_area_cache[did] = aid
                aname = area_names.get(aid, "") if aid else ""
                lbls = tuple(str(x) for x in (getattr(entry, "labels", None) or ()) if str(x))

        attrs = getattr(st, "attributes", None)
        attrs_map = dict(attrs) if isinstance(attrs, Mapping) else {}
        if aname and not attrs_map.get("area_name"):
            attrs_map["area_name"] = aname
        snaps.append(
            EntitySnapshot.from_mapping(
                {
                    "entity_id": eid,
                    "state": getattr(st, "state", "unknown"),
                    "name": attrs_map.get("friendly_name") or eid,
                    "device_class": attrs_map.get("device_class") or "",
                    "device_id": did,
                    "area_id": aid,
                    "labels": lbls,
                    "attributes": attrs_map,
                }
            )
        )
    return snaps


def _ha_native_status(hass: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "matter": {"configured": False, "loaded": 0, "disabled": 0, "device_count": 0},
        "google_assistant": {
            "configured": False,
            "loaded": 0,
            "request_sync_service": False,
        },
        "supervisor": bool(os.environ.get("SUPERVISOR_TOKEN")),
    }
    if hass is None:
        return out
    try:
        entries = getattr(hass, "config_entries", None)
        if entries is not None:
            matter_entries = list(entries.async_entries("matter") or ())
            out["matter"]["configured"] = bool(matter_entries)
            out["matter"]["loaded"] = sum(
                1 for e in matter_entries if getattr(getattr(e, "state", None), "name", "") == "LOADED"
            )
            out["matter"]["disabled"] = sum(1 for e in matter_entries if getattr(e, "disabled_by", None) is not None)
            ga_entries = list(entries.async_entries("google_assistant") or ())
            out["google_assistant"]["configured"] = bool(ga_entries)
            out["google_assistant"]["loaded"] = sum(
                1 for e in ga_entries if getattr(getattr(e, "state", None), "name", "") == "LOADED"
            )
            if matter_entries:
                matter_ids = [str(getattr(e, "entry_id", "")) for e in matter_entries if getattr(e, "entry_id", None)]
                try:
                    from homeassistant.helpers import device_registry as dr

                    out["matter"]["device_count"] = len(
                        devices_for_config_entries(dr.async_get(hass), matter_ids, dr)
                    )
                except Exception:
                    pass
    except Exception:
        pass
    try:
        svcs = getattr(hass, "services", None)
        if svcs is not None and hasattr(svcs, "has_service"):
            out["google_assistant"]["request_sync_service"] = bool(
                svcs.has_service("google_assistant", "request_sync")
            )
    except Exception:
        pass
    return out




class MatterBridgeManager(EcosystemAdapter):
    """Private Store-backed Matter & Google Home bridge manager."""
    __slots__ = ("_config", "_lock", "_store", "entry_id", "hass")
    def __init__(self, hass: HomeAssistant, entry_id: str = DOMAIN) -> None:
        self.hass = hass
        self.entry_id = str(entry_id or DOMAIN)
        self._store: Any = make_private_store(hass, STORE_VERSION, STORE_KEY)
        self._config: dict[str, Any] | None = None
        self._lock = asyncio.Lock()

    @property
    def ecosystem_id(self) -> str:
        return "matter_bridge"
    @property
    def is_ecosystem_active(self) -> bool:
        return bool(self._config and self._config.get("enabled"))
    def _get_lock(self) -> asyncio.Lock:
        lock = getattr(self, "_lock", None)
        if lock is None:
            lock = self._lock = asyncio.Lock()
        return lock
    def _bucket(self) -> dict[str, dict[str, Any]]:
        data = getattr(self.hass, "data", None)
        if not isinstance(data, dict):
            return {}
        return data.setdefault(DOMAIN, {}).setdefault("_matter_bridge", {})
    def _session(self) -> Any:
        try:
            from homeassistant.helpers.aiohttp_client import async_get_clientsession

            return async_get_clientsession(self.hass)
        except Exception:
            return None
    def _client(self, cfg: Mapping[str, Any] | None = None) -> MatterBridgeClient:
        c = cfg or self._config or _DEFAULT_CONFIG
        data = getattr(self.hass, "data", None)
        injected = (data.get(DOMAIN) or {}).get(INJECT_BRIDGE_CLIENT) if isinstance(data, dict) else None
        if callable(injected):
            return injected(c)
        return MatterBridgeClient(
            base_url=str(c.get("base_url") or DEFAULT_HAMH_URL),
            backend=str(c.get("backend") or "auto"),
            auth_token=str(c.get("auth_token") or ""),
            session=self._session(),
        )
    async def _load_unlocked(self) -> dict[str, Any]:
        bucket = self._bucket()
        if self._config is not None and (not bucket or self.entry_id in bucket):
            return _clone_json(self._config)
        if self.entry_id in bucket:
            self._config = _clone_json(bucket[self.entry_id])
            return _clone_json(self._config)
        raw = await self._store.async_load()
        entry_raw = raw.get(self.entry_id) if isinstance(raw, Mapping) and "base_url" not in raw else raw
        cfg = _normalize_config(entry_raw)
        bucket[self.entry_id] = _clone_json(cfg)
        self._config = cfg
        return _clone_json(cfg)
    async def async_load(self) -> dict[str, Any]:
        async with self._get_lock():
            return await self._load_unlocked()
    async def _save_unlocked(self, cfg: dict[str, Any]) -> dict[str, Any]:
        norm = _normalize_config(cfg)
        self._bucket()[self.entry_id] = _clone_json(norm)
        self._config = norm
        raw = await self._store.async_load()
        is_legacy = isinstance(raw, Mapping) and "base_url" in raw
        data = dict(raw) if isinstance(raw, Mapping) and not is_legacy else {}
        if not is_legacy and data.get(self.entry_id) == norm:
            return norm
        data[self.entry_id] = norm
        await self._store.async_save(data)
        return norm
    async def _async_save(self, cfg: dict[str, Any]) -> dict[str, Any]:
        async with self._get_lock():
            return await self._save_unlocked(cfg)
    def _public_config(self, cfg: Mapping[str, Any]) -> dict[str, Any]:
        return _public_config(cfg)
    def _build_summary_from_cfg(self, cfg: Mapping[str, Any], *, include_pairing_svg: bool = True) -> dict[str, Any]:
        try:
            pairing = generate_pairing_info(
                passcode=int(cfg["passcode"]),
                discriminator=int(cfg["discriminator"]),
                vendor_id=int(cfg["vendor_id"]),
                product_id=int(cfg["product_id"]),
                include_svg=include_pairing_svg and bool(cfg["enabled"]),
            ).to_dict()
        except ValueError:
            pairing = generate_pairing_info(include_svg=False).to_dict()
        return {
            "config": self._public_config(cfg),
            "pairing": pairing,
            "native_ha": _ha_native_status(self.hass),
        }
    async def async_summary(self, *, include_pairing_svg: bool = True) -> dict[str, Any]:
        """Build lightweight redacted summary without probing external servers."""
        cfg = await self.async_load()
        return self._build_summary_from_cfg(cfg, include_pairing_svg=include_pairing_svg)
    async def async_save_config(self, patch: Mapping[str, Any]) -> dict[str, Any]:
        """Validate and persist bridge configuration updates."""
        async with self._get_lock():
            current = await self._load_unlocked()
            nxt = dict(current)
            for key in (
                "enabled",
                "backend",
                "base_url",
                "bridge_name",
                "bridge_port",
                "country_code",
                "passcode",
                "discriminator",
                "vendor_id",
                "product_id",
                "project_id",
                "selected_bridge_id",
            ):
                if key in patch:
                    nxt[key] = patch[key]
            if bool(patch.get("clear_auth_token")):
                nxt["auth_token"] = ""
            elif "auth_token" in patch:
                raw_tok = str(patch.get("auth_token") or "").strip()
                if raw_tok and raw_tok != "••••":
                    nxt["auth_token"] = resolve_masked_secret(raw_tok, current.get("auth_token"), keep=True)
                else:
                    nxt["auth_token"] = str(current.get("auth_token") or "")
            if isinstance(patch.get("filter"), Mapping):
                nxt["filter"] = BridgeFilter.from_mapping(patch["filter"]).to_dict()

            # Validate bridge_url + pairing values upfront so user gets clear feedback.
            if "base_url" in patch:
                nxt["base_url"] = normalize_bridge_url(str(patch["base_url"]))
            generate_pairing_info(
                passcode=int(nxt["passcode"]),
                discriminator=int(nxt["discriminator"]),
                vendor_id=int(nxt["vendor_id"]),
                product_id=int(nxt["product_id"]),
                include_svg=False,
            )
            saved = await self._save_unlocked(nxt)
            return self._build_summary_from_cfg(saved, include_pairing_svg=True)
    async def _discover_supervisor_addons(self) -> list[dict[str, Any]]:
        token = os.environ.get("SUPERVISOR_TOKEN", "").strip()
        if not token:
            return []
        sess = self._session()
        if sess is None:
            return []
        addons_found: list[dict[str, Any]] = []
        try:
            import aiohttp

            to = aiohttp.ClientTimeout(total=2.0)
            hdrs = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
            async with sess.get("http://supervisor/addons", headers=hdrs, timeout=to) as resp:
                if resp.status >= 400:
                    return []
                payload = await resp.json()
        except Exception as err:
            _LOG.debug("supervisor addon scan skipped: %s", err)
            return []

        raw_addons = (
            (payload.get("data") or {}).get("addons")
            if isinstance(payload, Mapping)
            else ()
        ) or ()
        for item in raw_addons:
            if not isinstance(item, Mapping):
                continue
            slug = str(item.get("slug") or "").lower()
            name = str(item.get("name") or "").lower()
            if not any(kw in slug or kw in name for kw in ("matter", "hamh", "google", "bridge")):
                continue
            state = str(item.get("state") or "").lower()
            repo = str(item.get("repository") or "").strip()
            version = str(item.get("version") or "").strip()
            ingress_url = str(item.get("ingress_url") or "").strip()
            url_str = str(item.get("url") or "").strip()
            is_t0bst4r = any(
                "t0bst4r" in field
                for field in (repo.lower(), slug, name, url_str.lower())
                if field
            )
            port = 8283 if "matterbridge" in slug or "matterbridge" in name else 8482
            host_slug = slug.replace("_", "-")
            candidates = [f"http://{host_slug}:{port}"]
            if item.get("ip_address"):
                candidates.insert(0, f"http://{format_url_host(item['ip_address'])}:{port}")
            addons_found.append(
                {
                    "slug": str(item.get("slug") or ""),
                    "name": str(item.get("name") or ""),
                    "state": state,
                    "version": version,
                    "repository": repo,
                    "ingress_url": ingress_url,
                    "fork_warning": "archived_t0bst4r" if is_t0bst4r else "",
                    "candidate_urls": candidates,
                }
            )
        return addons_found
    async def _ha_lan_ip(self) -> str:
        if self.hass is None:
            return ""
        try:
            from homeassistant.components import network

            ip_val = await network.async_get_source_ip(self.hass)
            ip_s = str(ip_val or "").strip()
            if ip_s and ip_s not in ("127.0.0.1", "::1", "0.0.0.0"):
                return ip_s
        except Exception:
            pass
        return ""
    async def async_detect_servers(self) -> dict[str, Any]:
        """Auto-detect local HAMH / Matterbridge servers and HAOS Supervisor add-ons."""
        cfg = await self.async_load()
        addons = await self._discover_supervisor_addons()
        lan_ip = await self._ha_lan_ip()
        candidates: list[str] = [
            DEFAULT_HAMH_URL,
            DEFAULT_MATTERBRIDGE_URL,
            "http://localhost:8482",
            "http://localhost:8283",
        ]
        if lan_ip:
            ip_fmt = format_url_host(lan_ip)
            candidates.extend((f"http://{ip_fmt}:8482", f"http://{ip_fmt}:8283"))
        if cfg.get("base_url"):
            candidates.insert(0, str(cfg["base_url"]))
        for addon in addons:
            candidates.extend(addon.get("candidate_urls") or ())
        probes = await detect_local_bridge_servers(candidates, session=self._session())
        return {
            "servers": [p.to_dict() for p in probes],
            "reachable": [p.to_dict() for p in probes if p.reachable],
            "supervisor_addons": addons,
            "lan_ip": lan_ip,
            "native_ha": _ha_native_status(self.hass),
        }
    async def async_probe(self) -> dict[str, Any]:
        """Probe configured Matter bridge daemon, list bridges, and inspect devices."""
        cfg = await self.async_load()
        async with self._client(cfg) as client:
            probe = await client.probe_health()
            selected_id = str(cfg.get("selected_bridge_id") or "")
            devices: list[dict[str, Any]] = []
            if probe.reachable and probe.bridges:
                target_id = selected_id or str(probe.bridges[0].get("id") or "")
                if target_id:
                    try:
                        devices = await client.get_bridge_devices(target_id)
                    except Exception as err:
                        _LOG.debug("bridge devices lookup skipped: %s", err)
        return {
            "probe": probe.to_dict(),
            "devices": devices,
            "summary": await self.async_summary(include_pairing_svg=True),
        }
    async def async_preview_filter(self, filter_patch: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Compute Matter cluster mapping preview against live HA entities."""
        cfg = await self.async_load()
        flt = BridgeFilter.from_mapping(filter_patch if filter_patch is not None else cfg.get("filter"))
        snaps = _collect_ha_entities(self.hass, flt)
        return build_filter_preview(snaps, flt)
    async def async_export(self, target: str = "hamh") -> dict[str, Any]:
        """Export HAMH JSON, Matterbridge JSON, or HA google_assistant YAML config."""
        cfg = await self.async_load()
        flt = BridgeFilter.from_mapping(cfg.get("filter"))
        snaps = _collect_ha_entities(self.hass, flt)
        preview = build_filter_preview(snaps, flt)
        res = build_export_config(
            target,
            name=str(cfg["bridge_name"]),
            port=int(cfg["bridge_port"]),
            passcode=int(cfg["passcode"]),
            discriminator=int(cfg["discriminator"]),
            flt=flt,
            project_id=str(cfg.get("project_id") or ""),
        )
        res["preview_counts"] = {
            "matched_count": preview["matched_count"],
            "endpoint_count": preview["endpoint_count"],
            "merged_count": preview["merged_count"],
        }
        return res
    async def async_bridge_crud(
        self,
        action: str,
        *,
        bridge_id: str = "",
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create, update, delete, or control (start/stop/restart) a remote Matter bridge."""
        cfg = await self.async_load()
        act = str(action or "").strip().lower()
        bid = str(bridge_id or cfg.get("selected_bridge_id") or "").strip()
        async with self._client(cfg) as client:
            if act == "create":
                req = dict(payload) if isinstance(payload, Mapping) else export_hamh_bridge_config(
                    cfg["bridge_name"],
                    int(cfg["bridge_port"]),
                    cfg["filter"],
                    country_code=cfg["country_code"],
                )
                created = await client.create_bridge(req)
                if created.get("id"):
                    async with self._get_lock():
                        cfg_next = await self._load_unlocked()
                        cfg_next["selected_bridge_id"] = str(created["id"])
                        await self._save_unlocked(cfg_next)
                return {"bridge": created, "probe": (await client.probe_health()).to_dict()}
            if not bid:
                raise MatterBridgeClientError("bridge_id is required")
            if act == "update":
                req = dict(payload) if isinstance(payload, Mapping) else export_hamh_bridge_config(
                    cfg["bridge_name"],
                    int(cfg["bridge_port"]),
                    cfg["filter"],
                    country_code=cfg["country_code"],
                )
                updated = await client.update_bridge(bid, req)
                return {"bridge": updated, "probe": (await client.probe_health()).to_dict()}
            if act == "delete":
                ok = await client.delete_bridge(bid)
                return {"deleted": ok, "probe": (await client.probe_health()).to_dict()}
            if act in ("start", "stop", "restart"):
                res = await client.control_bridge(bid, act)
                return {"result": res, "probe": (await client.probe_health()).to_dict()}
            if act == "devices":
                return {"devices": await client.get_bridge_devices(bid)}
        raise MatterBridgeClientError(f"unsupported action: {act}")
    async def async_google_sync(self) -> dict[str, Any]:
        """Invoke HA native ``google_assistant.request_sync`` if configured."""
        native = _ha_native_status(self.hass)
        if not native["google_assistant"]["request_sync_service"]:
            return {
                "ok": False,
                "reason": "service_unavailable",
                "native_ha": native,
            }
        try:
            await self.hass.services.async_call("google_assistant", "request_sync", {}, blocking=True)
            return {"ok": True, "native_ha": native}
        except Exception as err:
            _LOG.debug("google_assistant.request_sync failed: %s", err)
            return {"ok": False, "error": str(err), "native_ha": native}
    async def async_quick_setup(
        self,
        *,
        preset: str = "google_safe",
        areas: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Detect a reachable HAMH/Matterbridge server, save safe config, probe/create bridge, and return commissioning info."""
        preset_key = str(preset or "google_safe").strip().lower()
        preset_domains: dict[str, list[str]] = {
            "google_safe": ["light", "switch", "climate", "cover", "fan"],
            "primary_safe": ["light", "switch", "climate", "cover", "fan"],
            "all_safe": ["light", "switch", "climate", "cover", "fan", "humidifier", "vacuum", "valve", "media_player"],
        }
        if preset_key not in preset_domains:
            raise ValueError(f"unsupported quick_setup preset: {preset}")

        area_list: list[str] = []
        if areas is not None:
            area_names = _area_name_map(self.hass)
            name_to_id = {v.lower(): k for k, v in area_names.items()}
            for raw_area in areas:
                s = str(raw_area or "").strip()
                if not s:
                    continue
                resolved = name_to_id.get(s.lower(), s)
                if resolved not in area_list:
                    area_list.append(resolved)

        cfg = await self.async_load()
        detected = await self.async_detect_servers()
        reachable = list(detected.get("reachable") or ())

        if not reachable:
            data = getattr(self.hass, "data", None)
            if isinstance(data, dict) and callable((data.get(DOMAIN) or {}).get(INJECT_BRIDGE_CLIENT)):
                async with self._client(cfg) as probe_client:
                    probe = await probe_client.probe_health()
                if probe.reachable:
                    reachable = [probe.to_dict()]

        if not reachable:
            return {
                "ok": False,
                "error": "no_reachable_server",
                "detected": detected,
                "commissioning": {
                    "qr_svg": "",
                    "manual_code_formatted": "",
                    "manual_code": "",
                    "qr_payload": "",
                },
                "qr_svg": "",
                "manual_code_formatted": "",
                "summary": await self.async_summary(include_pairing_svg=False),
            }

        cur_url = str(cfg.get("base_url") or "")
        chosen = next(
            (s for s in reachable if s.get("backend") == "hamh" and s.get("url") == cur_url),
            None,
        ) or next((s for s in reachable if s.get("backend") == "hamh"), reachable[0])
        target_url = str(chosen.get("url") or cfg.get("base_url") or DEFAULT_HAMH_URL)
        target_backend = str(chosen.get("backend") or cfg.get("backend") or "auto")

        flt_dict = {
            "mode": "include",
            "domains": preset_domains[preset_key],
            "areas": area_list,
            "labels": [],
            "include_entities": [],
            "exclude_entities": [],
            "merge_companion_sensors": True,
            "expose_unavailable": False,
        }
        save_patch: dict[str, Any] = {
            "enabled": True,
            "backend": target_backend,
            "base_url": target_url,
            "filter": flt_dict,
        }
        cfg_saved = _normalize_config({**cfg, **save_patch})
        async with self._client(cfg_saved) as client:
            probe = await client.probe_health()
            bridge: dict[str, Any] = {}
            selected_id = str(cfg_saved.get("selected_bridge_id") or "")
            async def _maybe_enrich_bridge(br: dict[str, Any]) -> dict[str, Any]:
                bid_cur = str(br.get("id") or "")
                if bid_cur and not (br.get("commissioning") or {}).get("qr_svg"):
                    try:
                        full_br = await client.get_bridge(bid_cur)
                        if full_br:
                            return full_br
                    except Exception:
                        pass
                return br

            if probe.bridges:
                bridge = next(
                    (b for b in probe.bridges if str(b.get("id") or "") == selected_id),
                    probe.bridges[0],
                )
                if probe.backend == "hamh":
                    bridge = await _maybe_enrich_bridge(bridge)
            elif (probe.backend or target_backend) == "hamh":
                req = export_hamh_bridge_config(
                    cfg_saved["bridge_name"],
                    int(cfg_saved["bridge_port"]),
                    cfg_saved["filter"],
                    country_code=cfg_saved["country_code"],
                )
                bridge = await client.create_bridge(req)
                probe = await client.probe_health()
                bridge = await _maybe_enrich_bridge(bridge)

        bid = str(bridge.get("id") or "")
        if bid and bid != selected_id:
            save_patch["selected_bridge_id"] = bid
        await self.async_save_config(save_patch)

        comm = dict(bridge.get("commissioning") or {})
        return {
            "ok": True,
            "preset": preset_key,
            "backend": probe.backend or target_backend,
            "base_url": target_url,
            "bridge": bridge,
            "commissioning": comm,
            "qr_svg": str(comm.get("qr_svg") or ""),
            "manual_code_formatted": str(comm.get("manual_code_formatted") or ""),
            "detected": detected,
            "summary": await self.async_summary(include_pairing_svg=True),
        }


def matter_bridge_summary(
    hass: Any,
    entry: Any = None,
    *,
    cached_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build synchronous, zero-I/O Matter Bridge summary for bridges_summary."""
    if isinstance(cached_summary, Mapping) and "config" in cached_summary:
        return dict(cached_summary)
    eid = str(getattr(entry, "entry_id", DOMAIN) or DOMAIN)
    data = getattr(hass, "data", None)
    bucket = (data.get(DOMAIN) or {}).get("_matter_bridge") if isinstance(data, Mapping) else None
    cfg = _normalize_config(bucket.get(eid) if isinstance(bucket, Mapping) else None)
    return {
        "config": _public_config(cfg),
        "native_ha": _ha_native_status(hass),
    }


def matter_bridge_manager(hass: HomeAssistant, entry: Any = None) -> MatterBridgeManager:
    """Return a cached :class:`MatterBridgeManager` bound to *hass* (and optional *entry*)."""
    eid = str(getattr(entry, "entry_id", DOMAIN) or DOMAIN)
    data = getattr(hass, "data", None)
    if not isinstance(data, dict):
        return MatterBridgeManager(hass, eid)
    managers = data.setdefault(DOMAIN, {}).setdefault("_matter_bridge_managers", {})
    mgr = managers.get(eid)
    if mgr is None or mgr.hass is not hass:
        mgr = MatterBridgeManager(hass, eid)
        managers[eid] = mgr
    return mgr


async def async_quick_setup(
    hass: HomeAssistant,
    entry: Any = None,
    *,
    preset: str = "google_safe",
    areas: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Run one-click Matter bridge detection, safe filter setup, and bridge commissioning."""
    return await matter_bridge_manager(hass, entry).async_quick_setup(preset=preset, areas=areas)


__all__ = [
    "INJECT_BRIDGE_CLIENT",
    "MatterBridgeManager",
    "async_quick_setup",
    "matter_bridge_manager",
    "matter_bridge_summary",
]
