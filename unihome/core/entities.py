"""Map a MIoT device spec to platform-neutral entity descriptions.

Each service that matches a known device class becomes one *primary* entity
(light, climate, cover, ...) that claims the properties/actions it uses. What is
left over becomes generic entities: sensor / binary_sensor for read-only
properties, switch / number / select for writable ones, button for actions
without input and event for events.

Front ends (HA integration, daemon MQTT discovery) turn these descriptions into
their own objects; nothing here depends on them.
"""
from __future__ import annotations

import enum
import fnmatch
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from unihome.core.spec import DeviceSpec, SpecAction, SpecEvent, SpecProperty, SpecService


class Platform(str, enum.Enum):
    SWITCH = "switch"
    LIGHT = "light"
    CLIMATE = "climate"
    FAN = "fan"
    COVER = "cover"
    SENSOR = "sensor"
    BINARY_SENSOR = "binary_sensor"
    NUMBER = "number"
    SELECT = "select"
    BUTTON = "button"
    LOCK = "lock"
    VACUUM = "vacuum"
    HUMIDIFIER = "humidifier"
    MEDIA_PLAYER = "media_player"
    EVENT = "event"


@dataclass(frozen=True, slots=True)
class PropRef:
    siid: int
    piid: int


@dataclass(frozen=True, slots=True)
class ActionRef:
    siid: int
    aiid: int


@dataclass(frozen=True, slots=True)
class EventRef:
    siid: int
    eiid: int


@dataclass(slots=True)
class EntityDesc:
    """One entity. ``props`` / ``actions`` map a role name to a spec element.

    Roles used by primary platforms:

    * light: on, brightness, color_temp, color, mode
    * switch: on
    * climate: on, mode, target_temperature, current_temperature,
      current_humidity, fan_level, swing
    * fan: on, fan_level, speed, mode, swing
    * cover: motor, position, target_position, status
    * humidifier: on, target_humidity, current_humidity, mode
    * vacuum: status, battery, fan_level, mode; actions start, stop, pause, dock
    * lock: state, locked; actions lock, unlock
    * media_player: volume, mute, playing_state; actions play, pause, next,
      previous, power_on, power_off
    * generic (sensor, binary_sensor, number, select, switch): value
    * button: press   * event: event
    """

    platform: Platform
    key: str                       # unique within the device
    name: str
    siid: int
    props: dict[str, PropRef] = field(default_factory=dict)
    actions: dict[str, ActionRef] = field(default_factory=dict)
    events: dict[str, EventRef] = field(default_factory=dict)
    device_class: str | None = None
    unit: str | None = None
    options: dict[str, Any] = field(default_factory=dict)  # platform specific
    primary: bool = False
    disabled: bool = False

    def prop(self, role: str = "value") -> PropRef | None:
        return self.props.get(role)


# ------------------------------------------------------------ name tables

_PRIMARY_SERVICES: dict[str, Platform] = {
    "light": Platform.LIGHT,
    "switch": Platform.SWITCH,
    "outlet": Platform.SWITCH,
    "air-conditioner": Platform.CLIMATE,
    "thermostat": Platform.CLIMATE,
    "heater": Platform.CLIMATE,
    "ptc-bath-heater": Platform.CLIMATE,
    "fan": Platform.FAN,
    "air-purifier": Platform.FAN,
    "air-fresh": Platform.FAN,
    "curtain": Platform.COVER,
    "window-opener": Platform.COVER,
    "airer": Platform.COVER,
    "motor-controller": Platform.COVER,
    "humidifier": Platform.HUMIDIFIER,
    "dehumidifier": Platform.HUMIDIFIER,
    "vacuum": Platform.VACUUM,
    "sweep": Platform.VACUUM,
    "lock": Platform.LOCK,
    "physical-controls-locked": Platform.SWITCH,
    "speaker": Platform.MEDIA_PLAYER,
    "television": Platform.MEDIA_PLAYER,
    "play-control": Platform.MEDIA_PLAYER,
}

# services whose content is never exposed
_SKIP_SERVICES = {"device-information"}

# sensor device classes by property name
_SENSOR_CLASS: dict[str, str] = {
    "temperature": "temperature",
    "indoor-temperature": "temperature",
    "relative-humidity": "humidity",
    "humidity": "humidity",
    "pm2.5-density": "pm25",
    "pm10-density": "pm10",
    "co2-density": "carbon_dioxide",
    "tvoc-density": "volatile_organic_compounds",
    "battery-level": "battery",
    "illumination": "illuminance",
    "electric-power": "power",
    "power": "power",
    "power-consumption": "energy",
    "electric-current": "current",
    "voltage": "voltage",
    "atmospheric-pressure": "pressure",
}

_BINARY_CLASS: dict[str, str] = {
    "contact-state": "door",
    "motion-state": "motion",
    "occupancy-status": "occupancy",
    "submersion-state": "moisture",
    "smoke-status": "smoke",
    "gas-status": "gas",
    "charging-state": "battery_charging",
}

_UNIT_MAP = {
    "celsius": "°C",
    "fahrenheit": "°F",
    "kelvin": "K",
    "percentage": "%",
    "lux": "lx",
    "watt": "W",
    "kWh": "kWh",
    "ampere": "A",
    "volt": "V",
    "mA": "mA",
    "pascal": "Pa",
    "kPa": "kPa",
    "hours": "h",
    "minutes": "min",
    "seconds": "s",
    "days": "d",
    "μg/m3": "µg/m³",
    "ppm": "ppm",
    "mg/m3": "mg/m³",
}


def ha_unit(unit: str | None) -> str | None:
    if not unit:
        return None
    return _UNIT_MAP.get(unit, unit)


# --------------------------------------------------------------- overrides

# Per-model overrides. Keys are model names or fnmatch patterns; all matching
# entries apply in order of increasing specificity (exact match last). Fields:
#   exclude:            ["p:2:3", "a:5:1", "e:7:1", "s:4"]  -> drop element / service
#   service_platform:   {siid_or_name: platform or None}    -> force/disable primary
#   prop_platform:      {"siid:piid": platform}             -> generic platform
#   names:              {entity key: name}
#   disabled:           [entity key]
#   options:            {entity key: {...}}                 -> merged into options
Overrides = Mapping[str, Mapping[str, Any]]

MODEL_OVERRIDES: dict[str, dict[str, Any]] = {}


def _matching_overrides(model: str, overrides: Overrides) -> list[Mapping[str, Any]]:
    hits: list[tuple[int, Mapping[str, Any]]] = []
    for pat, ov in overrides.items():
        if pat == model:
            hits.append((10**6, ov))
        elif any(c in pat for c in "*?[") and fnmatch.fnmatchcase(model, pat):
            hits.append((len(pat.replace("*", "")), ov))
    hits.sort(key=lambda t: t[0])
    return [ov for _, ov in hits]


@dataclass(slots=True)
class _Merged:
    exclude: set[str] = field(default_factory=set)
    service_platform: dict[str, Platform | None] = field(default_factory=dict)
    prop_platform: dict[str, Platform] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)
    disabled: set[str] = field(default_factory=set)
    options: dict[str, dict[str, Any]] = field(default_factory=dict)


def _merge(ovs: Iterable[Mapping[str, Any]]) -> _Merged:
    m = _Merged()
    for ov in ovs:
        m.exclude.update(ov.get("exclude", ()))
        for k, v in (ov.get("service_platform") or {}).items():
            m.service_platform[str(k)] = Platform(v) if v else None
        for k, v in (ov.get("prop_platform") or {}).items():
            m.prop_platform[str(k)] = Platform(v)
        m.names.update(ov.get("names") or {})
        m.disabled.update(ov.get("disabled", ()))
        for k, v in (ov.get("options") or {}).items():
            m.options.setdefault(k, {}).update(v)
    return m


# ----------------------------------------------------------------- builder


class _Builder:
    def __init__(self, spec: DeviceSpec, ov: _Merged) -> None:
        self.spec = spec
        self.ov = ov
        self.used_props: set[tuple[int, int]] = set()
        self.used_actions: set[tuple[int, int]] = set()
        self.entities: list[EntityDesc] = []
        self._name_count: dict[str, int] = {}
        for s in spec.services.values():
            self._name_count[s.name] = self._name_count.get(s.name, 0) + 1

    # -- helpers

    def excluded_service(self, svc: SpecService) -> bool:
        return svc.name in _SKIP_SERVICES or f"s:{svc.siid}" in self.ov.exclude

    def ok_prop(self, p: SpecProperty) -> bool:
        return (p.siid, p.piid) not in self.used_props and f"p:{p.siid}:{p.piid}" not in self.ov.exclude

    def ok_action(self, a: SpecAction) -> bool:
        return (a.siid, a.aiid) not in self.used_actions and f"a:{a.siid}:{a.aiid}" not in self.ov.exclude

    def ok_event(self, e: SpecEvent) -> bool:
        return f"e:{e.siid}:{e.eiid}" not in self.ov.exclude

    def svc_label(self, svc: SpecService) -> str:
        label = svc.description or svc.name
        if self._name_count.get(svc.name, 0) > 1:
            label = f"{label} {svc.siid}"
        return label

    def take(self, svc: SpecService, ent: EntityDesc, role: str, *names: str) -> SpecProperty | None:
        for n in names:
            p = svc.prop(n)
            if p and self.ok_prop(p):
                ent.props[role] = PropRef(p.siid, p.piid)
                self.used_props.add((p.siid, p.piid))
                return p
        return None

    def take_action(self, svc: SpecService, ent: EntityDesc, role: str, *names: str) -> SpecAction | None:
        for n in names:
            a = svc.action(n)
            if a and self.ok_action(a):
                ent.actions[role] = ActionRef(a.siid, a.aiid)
                self.used_actions.add((a.siid, a.aiid))
                return a
        return None

    def take_sibling(self, ent: EntityDesc, role: str, service_names: Iterable[str], *names: str) -> None:
        for sname in service_names:
            for svc in self.spec.services_named(sname):
                if not self.excluded_service(svc) and self.take(svc, ent, role, *names):
                    return

    def add(self, ent: EntityDesc) -> None:
        ent.name = self.ov.names.get(ent.key, ent.name)
        if ent.key in self.ov.disabled:
            ent.disabled = True
        if ent.key in self.ov.options:
            ent.options.update(self.ov.options[ent.key])
        self.entities.append(ent)

    # -- primary

    def primary_platform(self, svc: SpecService) -> Platform | None:
        for k in (str(svc.siid), svc.name):
            if k in self.ov.service_platform:
                return self.ov.service_platform[k]
        return _PRIMARY_SERVICES.get(svc.name)

    def build_primary(self, svc: SpecService, platform: Platform) -> None:
        ent = EntityDesc(
            platform=platform,
            key=f"{platform.value}_{svc.siid}",
            name=self.svc_label(svc),
            siid=svc.siid,
            primary=True,
        )
        fn = getattr(self, f"_p_{platform.value}", None)
        if fn is None or not fn(svc, ent):
            # roll back claimed elements
            for r in ent.props.values():
                self.used_props.discard((r.siid, r.piid))
            for r in ent.actions.values():
                self.used_actions.discard((r.siid, r.aiid))
            return
        self.add(ent)

    def _p_switch(self, svc: SpecService, ent: EntityDesc) -> bool:
        return self.take(svc, ent, "on", "on", "switch-status", "physical-controls-locked") is not None

    def _p_light(self, svc: SpecService, ent: EntityDesc) -> bool:
        if not self.take(svc, ent, "on", "on"):
            return False
        b = self.take(svc, ent, "brightness", "brightness")
        if b and b.value_range:
            ent.options["brightness_range"] = (b.value_range.min, b.value_range.max)
        ct = self.take(svc, ent, "color_temp", "color-temperature")
        if ct and ct.value_range:
            ent.options["color_temp_kelvin"] = (ct.value_range.min, ct.value_range.max)
        if self.take(svc, ent, "color", "color"):
            ent.options["color_mode_rgb"] = True
        m = self.take(svc, ent, "mode", "mode")
        if m and m.value_list:
            ent.options["effects"] = [i.description for i in m.value_list]
        return True

    def _p_climate(self, svc: SpecService, ent: EntityDesc) -> bool:
        self.take(svc, ent, "on", "on")
        mode = self.take(svc, ent, "mode", "mode")
        tt = self.take(svc, ent, "target_temperature", "target-temperature")
        if not (tt or ("on" in ent.props and mode)):
            return False
        if tt and tt.value_range:
            ent.options["temp_range"] = (tt.value_range.min, tt.value_range.max, tt.value_range.step)
            ent.unit = ha_unit(tt.unit) or "°C"
        if mode and mode.value_list:
            ent.options["hvac_modes"] = [i.description for i in mode.value_list]
        self.take(svc, ent, "current_temperature", "temperature", "indoor-temperature")
        if "current_temperature" not in ent.props:
            self.take_sibling(ent, "current_temperature", ("environment", "temperature-humidity-sensor"),
                              "temperature", "indoor-temperature")
        self.take_sibling(ent, "current_humidity", ("environment",), "relative-humidity")
        fl = self.take(svc, ent, "fan_level", "fan-level")
        if not fl:
            self.take_sibling(ent, "fan_level", ("fan-control",), "fan-level")
        if fl is None and "fan_level" in ent.props:
            r = ent.props["fan_level"]
            fl = self.spec.prop(r.siid, r.piid)
        if fl and fl.value_list:
            ent.options["fan_modes"] = [i.description for i in fl.value_list]
        if not self.take(svc, ent, "swing", "vertical-swing", "horizontal-swing"):
            self.take_sibling(ent, "swing", ("fan-control",), "vertical-swing", "horizontal-swing")
        return True

    def _p_fan(self, svc: SpecService, ent: EntityDesc) -> bool:
        if not self.take(svc, ent, "on", "on"):
            return False
        fl = self.take(svc, ent, "fan_level", "fan-level")
        if fl and fl.value_list:
            ent.options["preset_modes"] = [i.description for i in fl.value_list]
        sp = self.take(svc, ent, "speed", "speed-level", "stepless-fan-level")
        if sp and sp.value_range:
            ent.options["speed_range"] = (sp.value_range.min, sp.value_range.max)
        m = self.take(svc, ent, "mode", "mode")
        if m and m.value_list:
            ent.options["modes"] = [i.description for i in m.value_list]
        self.take(svc, ent, "swing", "horizontal-swing", "oscillating")
        return True

    def _p_cover(self, svc: SpecService, ent: EntityDesc) -> bool:
        motor = self.take(svc, ent, "motor", "motor-control")
        pos = self.take(svc, ent, "target_position", "target-position")
        self.take(svc, ent, "position", "current-position")
        if not (motor or pos):
            return False
        if motor and motor.value_list:
            cmds: dict[str, Any] = {}
            for item in motor.value_list:
                d = item.description.lower()
                if any(w in d for w in ("open", "up", "rise")):
                    cmds.setdefault("open", item.value)
                elif any(w in d for w in ("close", "down", "lower")):
                    cmds.setdefault("close", item.value)
                elif any(w in d for w in ("pause", "stop")):
                    cmds.setdefault("stop", item.value)
            ent.options["motor_values"] = cmds
        if pos and pos.value_range:
            ent.options["position_range"] = (pos.value_range.min, pos.value_range.max)
        self.take(svc, ent, "status", "status")
        ent.device_class = {"curtain": "curtain", "window-opener": "window", "airer": "shade"}.get(svc.name)
        return True

    def _p_humidifier(self, svc: SpecService, ent: EntityDesc) -> bool:
        if not self.take(svc, ent, "on", "on"):
            return False
        th = self.take(svc, ent, "target_humidity", "target-humidity")
        if th and th.value_range:
            ent.options["humidity_range"] = (th.value_range.min, th.value_range.max)
        m = self.take(svc, ent, "mode", "mode", "fan-level")
        if m and m.value_list:
            ent.options["modes"] = [i.description for i in m.value_list]
        self.take(svc, ent, "current_humidity", "relative-humidity")
        if "current_humidity" not in ent.props:
            self.take_sibling(ent, "current_humidity", ("environment",), "relative-humidity")
        ent.device_class = svc.name
        return True

    def _p_vacuum(self, svc: SpecService, ent: EntityDesc) -> bool:
        self.take(svc, ent, "status", "status")
        start = self.take_action(svc, ent, "start", "start-sweep", "start-clean", "start-sweep-mop")
        if not start:
            return False
        self.take_action(svc, ent, "stop", "stop-sweeping", "stop-clean", "stop-sweep")
        self.take_action(svc, ent, "pause", "pause-sweeping", "pause", "pause-clean")
        self.take_action(svc, ent, "dock", "start-charge")
        if "dock" not in ent.actions:
            for b in self.spec.services_named("battery"):
                self.take_action(b, ent, "dock", "start-charge")
        fl = self.take(svc, ent, "fan_level", "fan-level", "suction-level")
        if fl and fl.value_list:
            ent.options["fan_speeds"] = [i.description for i in fl.value_list]
        self.take(svc, ent, "mode", "mode", "sweep-type")
        self.take_sibling(ent, "battery", ("battery",), "battery-level")
        return True

    def _p_lock(self, svc: SpecService, ent: EntityDesc) -> bool:
        self.take(svc, ent, "state", "lock-state", "status")
        self.take(svc, ent, "locked", "locked", "lock")
        self.take_action(svc, ent, "lock", "lock")
        self.take_action(svc, ent, "unlock", "unlock", "open")
        return bool(ent.props or ent.actions)

    def _p_media_player(self, svc: SpecService, ent: EntityDesc) -> bool:
        self.take(svc, ent, "volume", "volume")
        self.take(svc, ent, "mute", "mute")
        self.take(svc, ent, "playing_state", "playing-state")
        for role, names in (
            ("play", ("play",)),
            ("pause", ("pause",)),
            ("next", ("next",)),
            ("previous", ("previous",)),
            ("power_on", ("turn-on",)),
            ("power_off", ("turn-off",)),
        ):
            self.take_action(svc, ent, role, *names)
        if not (ent.props or ent.actions):
            return False
        for sname in ("speaker", "play-control"):
            for s in self.spec.services_named(sname):
                if s.siid != svc.siid and not self.excluded_service(s):
                    self.take(s, ent, "volume", "volume")
                    self.take(s, ent, "mute", "mute")
                    self.take(s, ent, "playing_state", "playing-state")
                    for role in ("play", "pause", "next", "previous"):
                        self.take_action(s, ent, role, role)
        return True

    # -- generic

    def generic_prop(self, svc: SpecService, p: SpecProperty) -> None:
        forced = self.ov.prop_platform.get(f"{p.siid}:{p.piid}")
        platform = forced or self._generic_platform(p)
        if platform is None:
            return
        label = p.description or p.name
        if svc.name not in _SKIP_SERVICES and len(self.spec.services) > 1:
            slabel = self.svc_label(svc)
            if slabel and slabel.lower() not in label.lower():
                label = f"{slabel} {label}"
        ent = EntityDesc(
            platform=platform,
            key=f"{platform.value}_{p.siid}_{p.piid}",
            name=label,
            siid=p.siid,
            props={"value": PropRef(p.siid, p.piid)},
            unit=ha_unit(p.unit),
        )
        if platform is Platform.SENSOR:
            ent.device_class = _SENSOR_CLASS.get(p.name)
            if p.value_list:
                ent.device_class = "enum"
                ent.options["values"] = {i.value: i.description for i in p.value_list}
            elif p.is_numeric:
                ent.options["state_class"] = "total_increasing" if p.name == "power-consumption" else "measurement"
        elif platform is Platform.BINARY_SENSOR:
            ent.device_class = _BINARY_CLASS.get(p.name)
        elif platform is Platform.SELECT:
            ent.options["values"] = {i.value: i.description for i in p.value_list}
        elif platform is Platform.NUMBER and p.value_range:
            r = p.value_range
            ent.options.update(min=r.min, max=r.max, step=r.step or 1)
        self.used_props.add((p.siid, p.piid))
        self.add(ent)

    @staticmethod
    def _generic_platform(p: SpecProperty) -> Platform | None:
        if p.writable:
            if p.is_bool:
                return Platform.SWITCH
            if p.value_list:
                return Platform.SELECT
            if p.is_numeric and p.value_range:
                return Platform.NUMBER
            if p.readable:
                return Platform.SENSOR
            return None  # write-only, no shape (e.g. action input)
        if p.readable or p.notifiable:
            if p.is_bool:
                return Platform.BINARY_SENSOR
            return Platform.SENSOR
        return None

    def build(self) -> list[EntityDesc]:
        services = [s for s in self.spec.services.values() if not self.excluded_service(s)]
        for svc in services:
            pf = self.primary_platform(svc)
            if pf is not None:
                self.build_primary(svc, pf)
        # props only used as action input are not entities
        action_inputs = {
            (a.siid, piid)
            for s in services
            for a in s.actions.values()
            for piid in a.in_
        }
        for svc in services:
            for p in svc.properties.values():
                if not self.ok_prop(p):
                    continue
                if (p.siid, p.piid) in action_inputs and not p.readable:
                    continue
                self.generic_prop(svc, p)
            for a in svc.actions.values():
                if not self.ok_action(a) or a.in_:
                    continue
                self.used_actions.add((a.siid, a.aiid))
                self.add(EntityDesc(
                    platform=Platform.BUTTON,
                    key=f"button_{a.siid}_{a.aiid}",
                    name=f"{self.svc_label(svc)} {a.description or a.name}".strip(),
                    siid=a.siid,
                    actions={"press": ActionRef(a.siid, a.aiid)},
                ))
            for e in svc.events.values():
                if not self.ok_event(e):
                    continue
                self.add(EntityDesc(
                    platform=Platform.EVENT,
                    key=f"event_{e.siid}_{e.eiid}",
                    name=f"{self.svc_label(svc)} {e.description or e.name}".strip(),
                    siid=e.siid,
                    events={"event": EventRef(e.siid, e.eiid)},
                    options={"event_type": e.name, "arguments": list(e.arguments)},
                ))
        return self.entities


def build_entities(
    spec: DeviceSpec,
    model: str = "",
    overrides: Overrides | None = None,
) -> list[EntityDesc]:
    """Return entity descriptions for one device.

    ``overrides`` defaults to :data:`MODEL_OVERRIDES`.
    """
    ovs = _matching_overrides(model, MODEL_OVERRIDES if overrides is None else overrides) if model else []
    return _Builder(spec, _merge(ovs)).build()
