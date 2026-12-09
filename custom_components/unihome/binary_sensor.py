"""Binary sensor platform."""
from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import STATE_ON
from homeassistant.core import callback
from homeassistant.helpers.restore_state import RestoreEntity

from ._platform_helpers import make_platform_setup
from .entity import UniHomeEntity, coerce_device_class, role_ref

DEFAULT_LUMI_MOTION_TIMEOUT_S = 90.0


def _motion_timeout_for(info: Any, dc: str | None) -> float | None:
    if dc not in ("motion", "occupancy"):
        return None
    model = str(getattr(info, "model", "") or "").lower()
    if not model.startswith(("lumi.sensor_motion", "lumi.motion.")):
        return None
    try:
        from unihome.core.customizes.store import load_customizes

        cfg = load_customizes().model_options(model) or {}
        raw = cfg.get("occupancy_timeout", cfg.get("motion_timeout"))
        if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
            return float(max(raw, DEFAULT_LUMI_MOTION_TIMEOUT_S) if raw == 60 else raw)
    except Exception:
        pass
    return DEFAULT_LUMI_MOTION_TIMEOUT_S


class UniHomeBinarySensor(UniHomeEntity, RestoreEntity, BinarySensorEntity):
    __slots__ = (
        "_attr_device_class",
        "_clear_handle",
        "_invert",
        "_motion_active",
        "_motion_timeout",
        "_restored",
    )

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._restored: bool | None = None
        self._clear_handle: asyncio.TimerHandle | None = None
        self._motion_active: bool | None = None
        dc = desc.device_class
        self._attr_device_class = coerce_device_class(BinarySensorDeviceClass, dc)
        # MIoT contact-state is true while the contact is closed; HA "door" is on = open.
        base_inv = bool(self.desc_opts.get("invert", dc == "door"))
        self._invert = (not base_inv) if self.desc_opts.get("reverse_state") else base_inv
        self._motion_timeout = _motion_timeout_for(info, dc)

    def _cancel_motion_timer(self) -> None:
        ch = getattr(self, "_clear_handle", None)
        if ch is not None:
            ch.cancel()
            self._clear_handle = None

    def _arm_motion_timer(self) -> None:
        timeout = getattr(self, "_motion_timeout", None)
        if not timeout or timeout <= 0:
            return
        self._cancel_motion_timer()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._clear_handle = loop.call_later(timeout, self._expire_motion)

    def _expire_motion(self) -> None:
        self._clear_handle = None
        if getattr(self, "_motion_active", None) is False:
            return
        self._motion_active = False
        self._last_snap = self._state_snapshot()
        self.async_write_ha_state()

    def _handle_event(self, ev: Any) -> bool:
        if not getattr(self, "_motion_timeout", None):
            return False
        if getattr(ev, "did", None) != self.did:
            return False
        if getattr(ev, "siid", None) == 2 and getattr(ev, "eiid", None) == 1:
            was_active = getattr(self, "_motion_active", None) is True
            self._motion_active = True
            self._arm_motion_timer()
            if not was_active:
                self._last_snap = self._state_snapshot()
                return True
            return False
        return False

    @callback
    def _on_push(self, kind: str, payload: Any = None) -> None:
        if getattr(self, "_motion_timeout", None) and kind == "prop" and payload is not None:
            ref = role_ref(self.desc, "value")
            if payload == ref:
                v = self.pv()
                if v is not None:
                    active = (not bool(v)) if self._invert else bool(v)
                    prev = getattr(self, "_motion_active", None)
                    self._motion_active = active
                    if active:
                        self._arm_motion_timer()
                    else:
                        self._cancel_motion_timer()
                    if prev is not active:
                        self._last_snap = self._state_snapshot()
                        self.async_write_ha_state()
                        return
                    if self._last_snap is not None and self.available == self._last_snap[0]:
                        return
        super()._on_push(kind, payload)

    def _on_bus_event(self, ev: Any) -> None:
        if self._handle_event(ev):
            self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        val = await self.async_restore_last_value()
        mt = getattr(self, "_motion_timeout", None)
        if val is not None and not (mt and val == STATE_ON):
            self._restored = val == STATE_ON
        if mt:
            if not callable(getattr(self.rt, "_on_event", None)):
                from unihome.core.bus import EVENT

                bus = getattr(self.rt, "bus", None)
                if bus is not None and callable(getattr(bus, "subscribe", None)):
                    self.async_on_remove(bus.subscribe(EVENT, self._on_bus_event))
            self.async_on_remove(self._cancel_motion_timer)
            v = self.pv()
            if v is not None and ((not bool(v)) if self._invert else bool(v)):
                self._motion_active = True
                self._arm_motion_timer()

    @property
    def is_on(self) -> bool | None:
        ma = getattr(self, "_motion_active", None)
        if ma is not None:
            return ma
        v = self.pv()
        if v is None:
            return getattr(self, "_restored", None)
        self._restored = None
        return (not bool(v)) if self._invert else bool(v)


class UniHomeGatewayConnectivity(UniHomeEntity, BinarySensorEntity):
    """Diagnostic binary sensor exposing the live ``gateway_root`` local MQTT connection state."""

    __slots__ = ("_attr_device_class", "_attr_entity_category", "_attr_icon")
    _unrecorded_attributes = frozenset({"host", "port", "model"})

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, False)
        from homeassistant.const import EntityCategory

        self._attr_device_class = coerce_device_class(BinarySensorDeviceClass, desc.device_class or "connectivity")
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_icon = "mdi:lan-connect"

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool | None:
        fn = getattr(self.rt, "gateway_mqtt_state", None)
        if callable(fn):
            conn, _attrs = fn(self.did)
            if conn is not None:
                return conn
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        fn = getattr(self.rt, "gateway_mqtt_state", None)
        if callable(fn):
            _conn, attrs = fn(self.did)
            return attrs or None
        return None

    @callback
    def _on_push(self, kind: str, payload: Any = None) -> None:
        if kind in ("avail", "device"):
            if getattr(self, "hass", None) is not None:
                snap = (self.available, self.is_on)
                if snap == self._last_snap:
                    return
                self._last_snap = snap
                self.async_write_ha_state()
            return
        super()._on_push(kind, payload)


def _binary_factory(rt, info, desc, use_device_name=False):
    if (getattr(desc, "options", None) or {}).get("diagnostic") == "gateway_mqtt":
        return UniHomeGatewayConnectivity(rt, info, desc, use_device_name)
    return UniHomeBinarySensor(rt, info, desc, use_device_name)


async_setup_entry = make_platform_setup("binary_sensor", _binary_factory, esphome=True)
