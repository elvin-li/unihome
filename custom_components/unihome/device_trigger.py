"""Device triggers from MIoT spec events and gateway / BLE / Mesh actions (PARITY P1-3).

Every event entity of a device (see :mod:`.event`) offers one trigger per event type:

    {"platform": "device", "domain": "unihome", "device_id": ..., "type": "double", "subtype": "action"}

``subtype`` is the entity key (``action`` for catalog actions, ``event_<siid>_<eiid>`` for spec
events), ``type`` the event type. Triggers listen on the runtime's per-device push channel, so
they fire even when the event entity is disabled.
"""
from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from typing import Any

import voluptuous as vol

from .const import DOMAIN
from .event import event_attributes, event_types, resolve_event_type

try:  # pragma: no cover - real HA
    from homeassistant.components.device_automation import DEVICE_TRIGGER_BASE_SCHEMA
except ImportError:  # offline stubs
    DEVICE_TRIGGER_BASE_SCHEMA = vol.Schema({
        vol.Required("platform"): "device", vol.Required("domain"): DOMAIN,
        vol.Required("device_id"): str,
    })

_LOG = logging.getLogger(__name__)

CONF_PLATFORM = "platform"
CONF_DOMAIN = "domain"
CONF_DEVICE_ID = "device_id"
CONF_TYPE = "type"
CONF_SUBTYPE = "subtype"

TRIGGER_SCHEMA = DEVICE_TRIGGER_BASE_SCHEMA.extend({
    vol.Required(CONF_TYPE): str,
    vol.Required(CONF_SUBTYPE): str,
})


class InvalidDeviceAutomationConfig(Exception):
    """Raised when a trigger names a device or event this integration does not have."""


def _did_of(hass: Any, device_id: str) -> str | None:
    from homeassistant.helpers import device_registry as dr

    dev = dr.async_get(hass).async_get(device_id)
    if dev is None:
        return None
    for ident in dev.identifiers:
        if isinstance(ident, tuple) and len(ident) == 2 and ident[0] == DOMAIN:
            return str(ident[1])
    return None


def _runtime_for(hass: Any, did: str) -> Any:
    for entry in hass.config_entries.async_entries(DOMAIN):
        rt = getattr(entry, "runtime_data", None)
        if rt is None:
            continue
        if did in getattr(rt.manager, "descs", {}) or rt.hub.device(did) is not None:
            return rt
    return None


async def _event_descs(rt: Any, did: str) -> list[Any]:
    descs = list(getattr(rt.manager, "descs", {}).get(did) or [])
    if not descs:
        try:
            descs = list(await rt.hub.entities(did))
        except Exception:
            _LOG.debug("no entity descriptions for %s", did, exc_info=True)
            return []
    return [d for d in descs if getattr(getattr(d, "platform", None), "value", d.platform) == "event"]


async def async_get_triggers(hass: Any, device_id: str) -> list[dict[str, Any]]:
    did = _did_of(hass, device_id)
    rt = _runtime_for(hass, did) if did else None
    if rt is None:
        return []
    out: list[dict[str, Any]] = []
    for desc in await _event_descs(rt, did):
        for etype in event_types(desc):
            out.append({CONF_PLATFORM: "device", CONF_DOMAIN: DOMAIN, CONF_DEVICE_ID: device_id,
                        CONF_TYPE: etype, CONF_SUBTYPE: desc.key})
    return out


async def async_validate_trigger_config(hass: Any, config: dict[str, Any]) -> dict[str, Any]:
    config = TRIGGER_SCHEMA(config)
    did = _did_of(hass, config[CONF_DEVICE_ID])
    rt = _runtime_for(hass, did) if did else None
    if rt is None:  # device not loaded yet: accept, attach resolves it later
        return config
    for desc in await _event_descs(rt, did):
        if desc.key == config[CONF_SUBTYPE] and config[CONF_TYPE] in event_types(desc):
            return config
    raise InvalidDeviceAutomationConfig(f"unknown trigger {config[CONF_SUBTYPE]}/{config[CONF_TYPE]}")


def _runner(hass: Any, action: Any) -> Callable[[dict[str, Any]], None]:
    try:  # pragma: no cover - real HA
        from homeassistant.core import HassJob

        job = HassJob(action)
        if hasattr(hass, "async_run_hass_job"):
            return lambda data: hass.async_run_hass_job(job, data)
    except ImportError:
        pass

    def run(data: dict[str, Any]) -> None:
        res = action(data)
        if inspect.isawaitable(res):
            hass.async_create_task(res)
    return run


async def async_attach_trigger(hass: Any, config: dict[str, Any], action: Any,
                               trigger_info: Any = None) -> Callable[[], None]:
    device_id = config[CONF_DEVICE_ID]
    did = _did_of(hass, device_id)
    rt = _runtime_for(hass, did) if did else None
    if rt is None:
        raise InvalidDeviceAutomationConfig(f"device {device_id} is not a loaded UniHome device")
    want_type, want_key = config[CONF_TYPE], config[CONF_SUBTYPE]
    descs = [d for d in await _event_descs(rt, did) if d.key == want_key]
    run = _runner(hass, action)
    info = dict(trigger_info or {}) if isinstance(trigger_info, dict) else {}

    def on_push(kind: str, payload: Any) -> None:
        if kind != "event":
            return
        for desc in descs:
            if resolve_event_type(desc, payload) == want_type:
                attrs = event_attributes(payload, rt.hub.spec_for(did))
                what = f"{want_key} {want_type}"
                if attrs.get("source_name"):
                    what = f"{what} ({attrs['source_name']})"
                run({"trigger": {**info, CONF_PLATFORM: "device", CONF_DOMAIN: DOMAIN,
                                 CONF_DEVICE_ID: device_id, CONF_TYPE: want_type,
                                 CONF_SUBTYPE: want_key, "did": did,
                                 "description": what, **attrs}})
                return

    return rt.subscribe(did, on_push)
