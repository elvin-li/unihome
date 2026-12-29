"""UPnP IGD router WAN monitoring coordinator, entities, and entity-adoption helper."""
from __future__ import annotations

from collections.abc import Mapping
import contextlib
from datetime import timedelta
import json
import logging
import random
import time
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfInformation, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from .._util import format_url_host, iter_entity_entries, norm_mac_colon
from ..const import DOMAIN
from ..native import get_native_core

_LOG = logging.getLogger(__name__)

DEFAULT_SCAN_INTERVAL = timedelta(seconds=60)
_DISCOVER_TIMEOUT_MS = 1500
_DESC_TIMEOUT_MS = 3000
_POLL_TIMEOUT_MS = 3000
_MIWIFI_TIMEOUT_MS = 2000
_MIWIFI_RETRY_S = 3600.0
_REDISCOVER_MAX_S = 1800.0

WAN_STATUS_DESCRIPTION = BinarySensorEntityDescription(
    key="wan_status",
    translation_key="router_wan_status",
    device_class=BinarySensorDeviceClass.CONNECTIVITY,
    entity_category=EntityCategory.DIAGNOSTIC,
)

ROUTER_WAN_SENSORS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="external_ip",
        translation_key="router_wan_external_ip",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=True,
        icon="mdi:ip-network",
    ),
    SensorEntityDescription(
        key="uptime",
        translation_key="router_wan_uptime",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="bytes_received",
        translation_key="router_wan_bytes_received",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    SensorEntityDescription(
        key="bytes_sent",
        translation_key="router_wan_bytes_sent",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)


def resolve_router_wan_host(entry: ConfigEntry) -> str:
    """Resolve target router host from ``options.router_wan.host`` fallback ``options.central_ssh.host``."""
    opts = getattr(entry, "options", None) or {}
    rw = opts.get("router_wan")
    if isinstance(rw, Mapping):
        host = str(rw.get("host") or "").strip()
        if host:
            return host
    ssh = opts.get("central_ssh")
    if isinstance(ssh, Mapping):
        host = str(ssh.get("host") or "").strip()
        if host:
            return host
    return ""


def _default_location_url(entry: ConfigEntry, host: str) -> str:
    opts = getattr(entry, "options", None) or {}
    rw = opts.get("router_wan")
    if isinstance(rw, Mapping):
        loc = str(rw.get("location_url") or rw.get("location") or "").strip()
        if loc:
            return loc
    if host:
        host_fmt = format_url_host(host)
        return f"http://{host_fmt}:5351/rootDesc.xml"
    return ""


def _parse_miwifi_meta(raw: str) -> dict[str, str]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    if not isinstance(parsed, Mapping):
        return {}
    out: dict[str, str] = {}
    mac = norm_mac_colon(str(parsed.get("mac") or ""))
    if mac:
        out["mac"] = mac
    for src_k, dst_k in (("routername", "friendly_name"), ("hardware", "model_name")):
        val = str(parsed.get(src_k) or "").strip()
        if val:
            out[dst_k] = val
    return out


class RouterWanCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """60-second coordinator polling router UPnP IGD WAN status off the event loop."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        opts = getattr(entry, "options", None) or {}
        rw = opts.get("router_wan") if isinstance(opts.get("router_wan"), Mapping) else {}
        super().__init__(
            hass,
            _LOG,
            config_entry=entry,
            name="UniHome Router WAN",
            update_interval=self._resolve_interval(rw),
        )
        self.entry = entry
        self.host = resolve_router_wan_host(entry)
        self._location_url = _default_location_url(entry, self.host)
        self._description: dict[str, Any] | None = None
        self._mac = norm_mac_colon(str(rw.get("mac") or ""))
        self._miwifi_checked = False
        self._miwifi_retry_at = 0.0
        self._miwifi_meta: dict[str, str] = {}
        self._ssdp_attempts = 0
        self._rediscover_at = 0.0
        self._ssdp_ran = False

    @staticmethod
    def _resolve_interval(rw: Mapping[str, Any]) -> timedelta:
        raw_iv = rw.get("scan_interval_s")
        if raw_iv is not None and not isinstance(raw_iv, bool):
            with contextlib.suppress(TypeError, ValueError, OverflowError):
                return timedelta(seconds=min(86400 * 365, max(10, int(raw_iv))))
        return DEFAULT_SCAN_INTERVAL

    def apply_options(self) -> dict[str, bool]:
        """Re-apply live ``router_wan`` host, URL, MAC, enabled, and interval changes."""
        opts = getattr(self.entry, "options", None) or {}
        rw = opts.get("router_wan") if isinstance(opts.get("router_wan"), Mapping) else {}
        enabled = bool(rw.get("enabled"))
        was_enabled = self.update_interval is not None
        prev_interval = self.update_interval
        new_host = resolve_router_wan_host(self.entry)
        new_loc = _default_location_url(self.entry, new_host)
        target_changed = new_host != self.host or new_loc != self._location_url
        if target_changed:
            self.host = new_host
            self._location_url = new_loc
            self._description = None
            self._miwifi_checked = False
            self._miwifi_retry_at = 0.0
            self._miwifi_meta = {}
            self._ssdp_attempts = 0
            self._rediscover_at = 0.0
        new_mac = norm_mac_colon(str(rw.get("mac") or ""))
        if new_mac != self._mac:
            self._mac = new_mac
        next_interval = self._resolve_interval(rw) if enabled else None
        self.update_interval = next_interval
        if not enabled:
            unsched = getattr(self, "_unschedule_refresh", None)
            if callable(unsched):
                unsched()
        elif getattr(self, "_listeners", None) and (
            not was_enabled or next_interval != prev_interval or target_changed
        ):
            sched = getattr(self, "_schedule_refresh", None)
            if callable(sched):
                sched()
        return {"enabled": enabled, "changed": target_changed}

    @property
    def description(self) -> dict[str, Any] | None:
        """Return cached UPnP IGD description dictionary if available."""
        return self._description

    @property
    def device_key(self) -> str:
        """Return stable device identifier suffix (host or config entry ID)."""
        entry_id = str(getattr(self.entry, "entry_id", "") or "").strip()
        return self.host or entry_id or "default"

    @property
    def mac(self) -> str:
        """Return normalized router MAC address if known."""
        return self._mac

    @property
    def device_info(self) -> DeviceInfo:
        """Build DeviceInfo linked by MAC and UniHome ``router_wan_<host_or_udn>`` identifier."""
        desc = self._description or {}
        ident = f"router_wan_{self.device_key}"
        name = (
            str(desc.get("friendly_name") or "").strip()
            or self._miwifi_meta.get("friendly_name")
            or (f"Router ({self.host})" if self.host else "Router WAN")
        )
        manufacturer = str(desc.get("manufacturer") or "").strip() or None
        model = (
            str(desc.get("model_name") or "").strip()
            or self._miwifi_meta.get("model_name")
            or None
        )
        connections = {(dr.CONNECTION_NETWORK_MAC, self._mac)} if self._mac else set()
        return DeviceInfo(
            identifiers={(DOMAIN, ident)},
            connections=connections,
            name=name,
            manufacturer=manufacturer,
            model=model,
        )

    async def _discover_and_fetch_description(
        self, core: Any, *, prefer_discovery: bool = False, fallback_loc: str = ""
    ) -> dict[str, Any]:
        candidates: list[str] = []
        if not prefer_discovery and self._location_url:
            candidates.append(self._location_url)
        discovered: list[str] = []
        if self._ssdp_allowed():
            self._ssdp_ran = True
            try:
                discovered = await self.hass.async_add_executor_job(
                    core.upnp_igd_discover,
                    _DISCOVER_TIMEOUT_MS,
                    self.host or None,
                )
            except Exception as err:
                _LOG.debug("UPnP IGD SSDP discovery failed for %s: %s", self.host or "*", err)
                discovered = []

        for loc in discovered or ():
            if loc and loc not in candidates:
                candidates.append(loc)
        if fallback_loc and fallback_loc not in candidates:
            candidates.append(fallback_loc)

        last_err: Exception | None = None
        for loc in candidates:
            try:
                desc = await self.hass.async_add_executor_job(
                    core.upnp_igd_fetch_description,
                    loc,
                    _DESC_TIMEOUT_MS,
                )
            except Exception as err:
                last_err = err
                continue
            if isinstance(desc, Mapping) and desc.get("wan_conn_control_url"):
                self._location_url = loc
                self._description = dict(desc)
                return self._description

        raise UpdateFailed(
            f"Unable to fetch UPnP IGD description for {self.host or 'router'}: {last_err or 'no IGD found'}"
        )

    def _ssdp_allowed(self) -> bool:
        """SSDP multicast runs on the first failure, then only every 2^n x interval (capped)."""
        return self._ssdp_attempts == 0 or time.monotonic() >= self._rediscover_at

    def _note_poll_failure(self) -> None:
        if not self._ssdp_ran:
            return
        self._ssdp_attempts += 1
        iv = (self.update_interval or DEFAULT_SCAN_INTERVAL).total_seconds()
        delay = min(_REDISCOVER_MAX_S, iv * (2 ** min(self._ssdp_attempts, 16)))
        self._rediscover_at = time.monotonic() + delay * random.uniform(0.9, 1.1)

    async def _maybe_fetch_miwifi_meta(self, core: Any) -> None:
        if self._miwifi_checked or not self.host:
            return
        if self._miwifi_retry_at and time.monotonic() < self._miwifi_retry_at:
            return
        try:
            raw = await self.hass.async_add_executor_job(
                core.miwifi_fetch_init_info,
                self.host,
                _MIWIFI_TIMEOUT_MS,
            )
        except Exception:
            # Non-Xiaomi routers refuse/time out: retry rarely instead of every poll.
            self._miwifi_retry_at = time.monotonic() + _MIWIFI_RETRY_S
            return
        self._miwifi_checked = True
        meta = _parse_miwifi_meta(str(raw or ""))
        self._miwifi_meta = meta
        if not self._mac and meta.get("mac"):
            self._mac = meta["mac"]

    def _wants_wan_cfg(self) -> bool:
        """Skip extra UPnP WANCommonInterfaceConfig SOAP calls when all byte counters are disabled."""
        reg_fn = getattr(er, "async_get", None)
        if not callable(reg_fn):
            return True
        try:
            ent_reg = reg_fn(self.hass)
            get_eid = getattr(ent_reg, "async_get_entity_id", None)
            get_entry = getattr(ent_reg, "async_get", None)
            if not (callable(get_eid) and callable(get_entry)):
                return True
            found = 0
            enabled = 0
            for key in ("bytes_received", "bytes_sent"):
                eid = get_eid("sensor", DOMAIN, f"router_wan_{self.device_key}_{key}")
                if not eid:
                    continue
                ent = get_entry(eid)
                if ent is None:
                    continue
                found += 1
                if getattr(ent, "disabled_by", None) is None:
                    enabled += 1
            return True if found == 0 else enabled > 0
        except Exception:
            return True

    async def _poll_with_description(self, core: Any, desc: Mapping[str, Any]) -> dict[str, Any]:
        wan_cfg_url = desc.get("wan_cfg_control_url") if self._wants_wan_cfg() else None
        status = await self.hass.async_add_executor_job(
            core.upnp_igd_poll_status,
            desc["wan_conn_control_url"],
            desc["wan_conn_service_type"],
            wan_cfg_url,
            _POLL_TIMEOUT_MS,
        )
        return dict(status)

    async def _async_update_data(self) -> dict[str, Any]:
        core = get_native_core()
        await self._maybe_fetch_miwifi_meta(core)
        self._ssdp_ran = False
        try:
            data = await self._async_poll_router(core)
        except Exception:
            self._note_poll_failure()
            raise
        self._ssdp_attempts = 0
        self._rediscover_at = 0.0
        return data

    async def _async_poll_router(self, core: Any) -> dict[str, Any]:
        desc = self._description
        if desc is None:
            desc = await self._discover_and_fetch_description(core)

        try:
            return await self._poll_with_description(core, desc)
        except Exception as first_err:
            # Router reboot or port change invalidates cached control URLs: re-discover via SSDP first.
            _LOG.debug("UPnP IGD poll failed (%s); re-discovering %s", first_err, self.host or "*")
            prev_loc = self._location_url
            self._description = None
            self._location_url = ""
            try:
                fresh_desc = await self._discover_and_fetch_description(
                    core, prefer_discovery=True, fallback_loc=prev_loc
                )
                return await self._poll_with_description(core, fresh_desc)
            except UpdateFailed:
                self._location_url = prev_loc or _default_location_url(self.entry, self.host)
                raise
            except Exception as retry_err:
                self._location_url = prev_loc or _default_location_url(self.entry, self.host)
                raise UpdateFailed(f"UPnP IGD poll failed after rediscovery: {retry_err}") from retry_err


class _RouterWanBaseEntity(CoordinatorEntity[RouterWanCoordinator]):
    """Shared device metadata and availability wiring for Router WAN entities."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: RouterWanCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"router_wan_{coordinator.device_key}_{key}"

    @property
    def device_info(self) -> DeviceInfo:
        return self.coordinator.device_info


class RouterWanBinarySensor(_RouterWanBaseEntity, BinarySensorEntity):
    """Diagnostic connectivity binary sensor reflecting WAN link status."""

    entity_description = WAN_STATUS_DESCRIPTION
    _unrecorded_attributes = (
        getattr(BinarySensorEntity, "_unrecorded_attributes", frozenset())
        | frozenset({"connection_status", "last_connection_error", "physical_link_status"})
    )

    def __init__(self, coordinator: RouterWanCoordinator) -> None:
        super().__init__(coordinator, WAN_STATUS_DESCRIPTION.key)

    @property
    def is_on(self) -> bool | None:
        data = self.coordinator.data
        if not isinstance(data, Mapping):
            return None
        return bool(data.get("connected"))

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        data = self.coordinator.data
        if not isinstance(data, Mapping):
            return None
        attrs = {
            k: data.get(k)
            for k in ("connection_status", "last_connection_error", "physical_link_status")
            if data.get(k) not in (None, "")
        }
        return attrs or None


class RouterWanSensor(_RouterWanBaseEntity, SensorEntity):
    """Diagnostic UPnP IGD WAN metric sensor (external IP, uptime, byte counters)."""

    def __init__(
        self,
        coordinator: RouterWanCoordinator,
        description: SensorEntityDescription,
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        data = self.coordinator.data
        if not isinstance(data, Mapping):
            return None
        key = self.entity_description.key
        if key == "uptime":
            return data.get("uptime_s") if "uptime_s" in data else data.get("uptime")
        if key == "external_ip":
            val = str(data.get("external_ip") or "").strip()
            return val or None
        return data.get(key)


def _match_upnp_metric_key(entity_id: str) -> tuple[str, str] | None:
    if entity_id.startswith("binary_sensor.") and entity_id.endswith("_wan_status"):
        return ("binary_sensor", "wan_status")
    if entity_id.startswith("sensor.") and entity_id.endswith("_external_ip"):
        return ("sensor", "external_ip")
    return None


async def async_adopt_upnp_router_entities(
    hass: HomeAssistant,
    uh_entry: ConfigEntry,
    *,
    device_key: str | None = None,
) -> list[str]:
    """Adopt existing ``upnp`` WAN status & external IP entities onto UniHome without changing ``entity_id``."""
    ent_reg = er.async_get(hass)
    candidates: list[tuple[Any, str, str]] = []
    for ent in list(iter_entity_entries(ent_reg)):
        if getattr(ent, "platform", None) != "upnp":
            continue
        matched = _match_upnp_metric_key(str(getattr(ent, "entity_id", "") or ""))
        if matched is None:
            continue
        domain, metric_key = matched
        candidates.append((ent, domain, metric_key))

    if not candidates:
        return []

    entry_id_str = str(getattr(uh_entry, "entry_id", "") or "").strip()
    key_base = (device_key or resolve_router_wan_host(uh_entry) or entry_id_str or "default").strip() or "default"

    # Pre-filter migratable entities before unloading any upnp config entry to avoid
    # unloading integrations when target unique_ids already exist or multiple routers collide.
    planned_uids: set[tuple[str, str]] = set()
    migratable: list[tuple[Any, str, str, str]] = []
    for ent, domain, metric_key in candidates:
        target_uid = f"router_wan_{key_base}_{metric_key}"
        if (domain, target_uid) in planned_uids:
            continue
        existing_uid_eid = ent_reg.async_get_entity_id(domain, DOMAIN, target_uid)
        if existing_uid_eid is not None and existing_uid_eid != ent.entity_id:
            continue
        planned_uids.add((domain, target_uid))
        migratable.append((ent, domain, metric_key, target_uid))

    if not migratable:
        return []

    # Unload only the upnp config entries that own migratable entities.
    upnp_entry_ids = {
        str(getattr(ent, "config_entry_id", "") or "")
        for ent, _, _, _ in migratable
        if getattr(ent, "config_entry_id", None) and getattr(ent, "config_entry_id", None) != uh_entry.entry_id
    }
    unloaded_entries: set[str] = set()
    failed_entries: set[str] = set()
    config_entries = getattr(hass, "config_entries", None)
    for upnp_eid in sorted(upnp_entry_ids):
        if config_entries is None:
            continue
        upnp_entry = config_entries.async_get_entry(upnp_eid)
        if upnp_entry is None:
            unloaded_entries.add(upnp_eid)
            continue
        state_obj = getattr(upnp_entry, "state", None)
        state_val = getattr(state_obj, "value", state_obj)
        if state_val == "not_loaded":
            unloaded_entries.add(upnp_eid)
            continue
        try:
            ok = await config_entries.async_unload(upnp_eid)
        except Exception as err:
            _LOG.warning("Failed to unload upnp config entry %s during WAN entity adoption: %s", upnp_eid, err)
            failed_entries.add(upnp_eid)
            continue
        if ok is False:
            failed_entries.add(upnp_eid)
        else:
            unloaded_entries.add(upnp_eid)

    target_device_id: str | None = None
    if any(
        not (getattr(ent, "config_entry_id", None) and str(getattr(ent, "config_entry_id", "")) in failed_entries)
        for ent, _, _, _ in migratable
    ):
        try:
            dev_reg = dr.async_get(hass)
            if dev_reg is not None and entry_id_str:
                host_hint = resolve_router_wan_host(uh_entry)
                target_dev = dev_reg.async_get_or_create(
                    config_entry_id=uh_entry.entry_id,
                    identifiers={(DOMAIN, f"router_wan_{key_base}")},
                    name=f"Router ({host_hint})" if host_hint else "Router WAN",
                )
                target_device_id = getattr(target_dev, "id", None)
        except Exception as err:
            _LOG.debug("Unable to resolve target device for router_wan adoption: %s", err)

    adopted: list[str] = []
    for ent, domain, _metric_key, target_uid in migratable:
        src_eid = str(getattr(ent, "config_entry_id", "") or "")
        if src_eid and src_eid in failed_entries:
            continue
        existing_uid_eid = ent_reg.async_get_entity_id(domain, DOMAIN, target_uid)
        if existing_uid_eid is not None and existing_uid_eid != ent.entity_id:
            continue
        try:
            with contextlib.suppress(ValueError):
                migrate_kw: dict[str, Any] = {
                    "new_config_entry_id": uh_entry.entry_id,
                    "new_unique_id": target_uid,
                }
                if target_device_id is not None:
                    migrate_kw["new_device_id"] = target_device_id
                ent_reg.async_update_entity_platform(
                    ent.entity_id,
                    DOMAIN,
                    **migrate_kw,
                )
                adopted.append(ent.entity_id)
                continue
        except Exception as err:
            _LOG.debug("Skipping adoption of %s: %s", ent.entity_id, err)
    return adopted
