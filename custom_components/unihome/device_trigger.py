"""Device automation triggers for MIoT spec events, catalog actions, and binary/lock states.

Every event entity of a device (see :mod:`.event`) offers one trigger per event type, and
binary/lock entities with recognized device classes offer state-transition triggers:

    {"platform": "device", "domain": "unihome", "device_id": ..., "type": "double", "subtype": "action"}

``subtype`` is the entity key (``action`` for catalog actions, ``event_<siid>_<eiid>`` for spec
events, or the binary_sensor/lock key), and ``type`` is the event or transition name. Triggers
listen directly on the runtime's per-device push channel, so they fire even if the underlying
entity is disabled.
"""
from __future__ import annotations

import inspect
import logging
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

import voluptuous as vol

from .const import DOMAIN
from .event import event_attributes, event_types, resolve_event_type

if TYPE_CHECKING:  # pragma: no cover - typing only
    from homeassistant.core import CALLBACK_TYPE, HomeAssistant

try:  # pragma: no cover - real HA
    from homeassistant.components.device_automation import DEVICE_TRIGGER_BASE_SCHEMA
    from homeassistant.components.device_automation.exceptions import (
        InvalidDeviceAutomationConfig,
    )
except ImportError:  # offline stubs
    DEVICE_TRIGGER_BASE_SCHEMA = vol.Schema({
        vol.Required("platform"): "device",
        vol.Required("domain"): DOMAIN,
        vol.Required("device_id"): str,
    })

    class InvalidDeviceAutomationConfig(Exception):  # type: ignore[no-redef]
        """Raised when a trigger names a device or event this integration does not have."""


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

_BINARY_TRIGGER_MAP: dict[str, tuple[str, str]] = {
    "motion": ("detected", "cleared"),
    "occupancy": ("detected", "cleared"),
    "presence": ("detected", "cleared"),
    "moisture": ("detected", "cleared"),
    "smoke": ("detected", "cleared"),
    "gas": ("detected", "cleared"),
    "vibration": ("detected", "cleared"),
    "tamper": ("detected", "cleared"),
    "door": ("opened", "closed"),
    "window": ("opened", "closed"),
    "opening": ("opened", "closed"),
    "garage_door": ("opened", "closed"),
    "lock": ("unlocked", "locked"),
}

BUTTON_TRIGGER_ALIASES: dict[str, frozenset[str]] = {
    "button_short_press": frozenset({
        "click",
        "single",
        "single_click",
        "press",
        "short_press",
        "button_1_single",
    }),
    "button_double_press": frozenset({
        "double",
        "double_click",
        "double_press",
        "button_1_double",
    }),
    "button_long_press": frozenset({
        "long",
        "long_press",
        "hold",
        "long_click",
        "long_click_press",
        "button_1_hold",
    }),
}


def _norm_event_type(etype: str) -> str:
    return etype.strip().lower().replace("-", "_")


def _trigger_event_types(desc: Any) -> list[str]:
    """Raw event types plus canonical HA button aliases supported by ``desc``."""
    types = list(event_types(desc))
    normed = {_norm_event_type(t) for t in types}
    for alias, raw_names in BUTTON_TRIGGER_ALIASES.items():
        if alias not in types and (normed & raw_names):
            types.append(alias)
    return types


def _matches_event_trigger(raw_type: str | None, want_type: str) -> bool:
    if raw_type is None:
        return False
    if raw_type == want_type:
        return True
    raw_names = BUTTON_TRIGGER_ALIASES.get(want_type)
    if raw_names is not None:
        return _norm_event_type(raw_type) in raw_names
    return False


def _platform_str(desc: Any) -> str:
    plat = getattr(desc, "platform", None)
    return str(getattr(plat, "value", plat) or "")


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


async def _device_descs(rt: Any, did: str) -> list[Any]:
    descs = list(getattr(rt.manager, "descs", {}).get(did) or [])
    if not descs:
        try:
            descs = list(await rt.hub.entities(did))
        except Exception:
            _LOG.debug("no entity descriptions for %s", did, exc_info=True)
            return []
    return descs


async def _event_descs(rt: Any, did: str) -> list[Any]:
    return [d for d in await _device_descs(rt, did) if _platform_str(d) == "event"]


def _state_trigger_specs(desc: Any) -> tuple[str, tuple[str, str], tuple[int, int]] | None:
    """Return ``(platform, (true_type, false_type), (siid, piid))`` for binary/lock triggers."""
    plat = _platform_str(desc)
    props = getattr(desc, "props", None) or {}
    if plat == "binary_sensor":
        dc = str(getattr(desc, "device_class", "") or "").lower()
        pair = _BINARY_TRIGGER_MAP.get(dc)
        ref = props.get("value")
        if pair and ref is not None:
            return ("binary_sensor", pair, (int(ref.siid), int(ref.piid)))
    elif plat == "lock":
        ref = props.get("locked") or props.get("state")
        if ref is not None:
            return ("lock", ("locked", "unlocked"), (int(ref.siid), int(ref.piid)))
    return None


def _resolve_state_bool(rt: Any, did: str, desc: Any, plat: str, raw: Any) -> bool | None:
    if raw is None:
        return None
    if plat == "binary_sensor":
        opts = getattr(desc, "options", None) or {}
        dc = str(getattr(desc, "device_class", "") or "").lower()
        base_inv = bool(opts.get("invert", dc == "door"))
        invert = (not base_inv) if opts.get("reverse_state") else base_inv
        disp_fn = getattr(rt, "display", None)
        if callable(disp_fn):
            invert = bool(disp_fn(f"{did}_{desc.key}", "binary_sensor").get("invert", invert))
        return (not bool(raw)) if invert else bool(raw)
    if isinstance(raw, bool):
        return raw
    if "locked" in (getattr(desc, "props", None) or {}):
        return bool(raw)
    spec = rt.hub.spec_for(did)
    ref = (getattr(desc, "props", None) or {}).get("state")
    prop = spec.prop(ref.siid, ref.piid) if (spec is not None and ref is not None) else None
    label = ""
    if prop is not None:
        for item in getattr(prop, "value_list", ()) or ():
            if item.value == raw:
                label = str(item.description or "").lower()
                break
    if "unlock" in label or "open" in label:
        return False
    if "lock" in label:
        return True
    return None


async def async_get_triggers(hass: HomeAssistant, device_id: str) -> list[dict[str, Any]]:
    """Return available device triggers for ``device_id``."""
    did = _did_of(hass, device_id)
    rt = _runtime_for(hass, did) if did else None
    if rt is None or did is None:
        return []
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for desc in await _device_descs(rt, did):
        if _platform_str(desc) == "event":
            for etype in _trigger_event_types(desc):
                pair = (desc.key, etype)
                if pair not in seen:
                    seen.add(pair)
                    out.append({
                        CONF_PLATFORM: "device",
                        CONF_DOMAIN: DOMAIN,
                        CONF_DEVICE_ID: device_id,
                        CONF_TYPE: etype,
                        CONF_SUBTYPE: desc.key,
                    })
            continue
        state_spec = _state_trigger_specs(desc)
        if state_spec is not None:
            _, (on_type, off_type), _ = state_spec
            for etype in (on_type, off_type):
                pair = (desc.key, etype)
                if pair not in seen:
                    seen.add(pair)
                    out.append({
                        CONF_PLATFORM: "device",
                        CONF_DOMAIN: DOMAIN,
                        CONF_DEVICE_ID: device_id,
                        CONF_TYPE: etype,
                        CONF_SUBTYPE: desc.key,
                    })
    return out


async def async_validate_trigger_config(
    hass: HomeAssistant,
    config: dict[str, Any],
) -> dict[str, Any]:
    """Validate trigger config against a loaded device's event or binary/lock specs."""
    config = TRIGGER_SCHEMA(config)
    did = _did_of(hass, config[CONF_DEVICE_ID])
    rt = _runtime_for(hass, did) if did else None
    if rt is None or did is None:  # device not loaded yet: accept, attach resolves it later
        return config
    want_key = config[CONF_SUBTYPE]
    want_type = config[CONF_TYPE]
    for desc in await _device_descs(rt, did):
        if desc.key != want_key:
            continue
        if _platform_str(desc) == "event" and want_type in _trigger_event_types(desc):
            return config
        state_spec = _state_trigger_specs(desc)
        if state_spec is not None and want_type in state_spec[1]:
            return config
    raise InvalidDeviceAutomationConfig(f"unknown trigger {want_key}/{want_type}")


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


async def async_attach_trigger(
    hass: HomeAssistant,
    config: dict[str, Any],
    action: Any,
    trigger_info: Any = None,
) -> CALLBACK_TYPE:
    """Attach a push listener for one UniHome device trigger."""
    device_id = config[CONF_DEVICE_ID]
    did = _did_of(hass, device_id)
    rt = _runtime_for(hass, did) if did else None
    if rt is None or did is None:
        raise InvalidDeviceAutomationConfig(f"device {device_id} is not a loaded UniHome device")
    want_type, want_key = config[CONF_TYPE], config[CONF_SUBTYPE]
    descs = [d for d in await _device_descs(rt, did) if d.key == want_key]
    event_matches = [d for d in descs if _platform_str(d) == "event" and want_type in _trigger_event_types(d)]
    state_matches = [
        (d, spec) for d in descs if (spec := _state_trigger_specs(d)) is not None and want_type in spec[1]
    ]
    if not event_matches and not state_matches:
        raise InvalidDeviceAutomationConfig(f"unknown trigger {want_key}/{want_type}")

    run = _runner(hass, action)
    info = dict(trigger_info or {}) if isinstance(trigger_info, Mapping) else {}

    last_states: dict[tuple[int, int], bool | None] = {}
    for d, (plat, _, prop_ref) in state_matches:
        val_fn = getattr(rt, "value", None)
        cur_raw = val_fn(did, prop_ref[0], prop_ref[1]) if callable(val_fn) else None
        last_states[prop_ref] = _resolve_state_bool(rt, did, d, plat, cur_raw)

    def _emit(extra: dict[str, Any], description: str) -> None:
        run({
            "trigger": {
                **info,
                CONF_PLATFORM: "device",
                CONF_DOMAIN: DOMAIN,
                CONF_DEVICE_ID: device_id,
                CONF_TYPE: want_type,
                CONF_SUBTYPE: want_key,
                "did": did,
                "description": description,
                **extra,
            }
        })

    def on_push(kind: str, payload: Any) -> None:
        if kind == "event":
            for desc in event_matches:
                resolved = resolve_event_type(desc, payload)
                if _matches_event_trigger(resolved, want_type):
                    attrs = event_attributes(payload, rt.hub.spec_for(did))
                    if resolved != want_type:
                        attrs.setdefault("event_type", resolved)
                    what = f"{want_key} {want_type}"
                    if attrs.get("source_name"):
                        what = f"{what} ({attrs['source_name']})"
                    _emit(attrs, what)
                    return
            return
        if kind == "prop" and state_matches:
            for d, (plat, (on_type, off_type), prop_ref) in state_matches:
                if payload is not None and payload != prop_ref:
                    continue
                val_fn = getattr(rt, "value", None)
                cur_raw = val_fn(did, prop_ref[0], prop_ref[1]) if callable(val_fn) else None
                cur_bool = _resolve_state_bool(rt, did, d, plat, cur_raw)
                prev_bool = last_states.get(prop_ref)
                if cur_bool is None or cur_bool == prev_bool:
                    continue
                last_states[prop_ref] = cur_bool
                fired_type = on_type if cur_bool else off_type
                if fired_type == want_type:
                    _emit({"value": cur_raw}, f"{want_key} {want_type}")
                    return

    return rt.subscribe(did, on_push)
