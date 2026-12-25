"""Home Assistant -> Matter 1.3 device-type/cluster mapper, filter, and exporters."""

from __future__ import annotations



from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
import json
import re
from typing import Any
_COLOR_MODES = frozenset({"hs", "rgb", "rgbw", "rgbww", "xy"})
_SWITCH_VALVE_RE = re.compile(
    r"水阀|电磁阀|阀门|\bvalve\b|sprinkler|喷淋|灌溉|faucet|水龙头|shower|花洒|淋浴",
    re.I,
)
_SWITCH_PUMP_RE = re.compile(r"\bpump\b|循环泵|水泵", re.I)
@dataclass(frozen=True, slots=True)
class MatterClusterSpec:
    """Descriptor for a Matter device type and its primary clusters."""

    device_type: int
    device_type_name: str
    clusters: tuple[str, ...]
    google_trait_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "device_type": self.device_type,
            "device_type_hex": f"0x{self.device_type:04X}",
            "device_type_name": self.device_type_name,
            "clusters": list(self.clusters),
            "google_trait_hint": self.google_trait_hint,
        }
DOMAIN_TO_MATTER: dict[str, MatterClusterSpec] = {
    "light": MatterClusterSpec(
        0x010D,
        "ExtendedColorLight",
        ("OnOff", "LevelControl", "ColorControl"),
        "OnOff/Brightness/ColorSetting",
    ),
    "switch": MatterClusterSpec(
        0x010A,
        "OnOffPluginUnit",
        ("OnOff",),
        "OnOff",
    ),
    "climate": MatterClusterSpec(
        0x0301,
        "Thermostat",
        ("Thermostat", "TemperatureMeasurement"),
        "TemperatureSetting",
    ),
    "water_heater": MatterClusterSpec(
        0x050F,
        "WaterHeater",
        ("OnOff", "Thermostat", "WaterHeaterMode"),
        "TemperatureControl/OnOff/Modes",
    ),
    "cover": MatterClusterSpec(
        0x0202,
        "WindowCovering",
        ("WindowCovering",),
        "OpenClose",
    ),
    "fan": MatterClusterSpec(
        0x002B,
        "Fan",
        ("OnOff", "FanControl"),
        "FanSpeed/OnOff",
    ),
    "lock": MatterClusterSpec(
        0x000A,
        "DoorLock",
        ("DoorLock",),
        "LockUnlock",
    ),
    "sensor": MatterClusterSpec(
        0x0302,
        "TemperatureSensor",
        ("TemperatureMeasurement",),
        "SensorState",
    ),
    "binary_sensor": MatterClusterSpec(
        0x0015,
        "ContactSensor",
        ("BooleanState",),
        "OpenClose/SensorState",
    ),
    "media_player": MatterClusterSpec(
        0x0022,
        "Speaker",
        ("OnOff", "LevelControl", "MediaPlayback"),
        "Volume/TransportControl",
    ),
    "vacuum": MatterClusterSpec(
        0x0074,
        "RoboticVacuumCleaner",
        ("RvcRunMode", "RvcOperationalState"),
        "StartStop/Dock",
    ),
    "humidifier": MatterClusterSpec(
        0x002D,
        "AirPurifier",
        ("OnOff", "FanControl", "RelativeHumidityMeasurement"),
        "HumiditySetting/OnOff",
    ),
    "valve": MatterClusterSpec(
        0x0042,
        "WaterValve",
        ("ValveConfigurationAndControl", "OnOff"),
        "OpenClose",
    ),
    "button": MatterClusterSpec(
        0x000F,
        "GenericSwitch",
        ("Switch",),
        "Scene/Trigger",
    ),
    "input_button": MatterClusterSpec(
        0x000F,
        "GenericSwitch",
        ("Switch",),
        "Scene/Trigger",
    ),
    "scene": MatterClusterSpec(
        0x0103,
        "OnOffLightSwitch",
        ("OnOff",),
        "Scene",
    ),
    "script": MatterClusterSpec(
        0x0103,
        "OnOffLightSwitch",
        ("OnOff",),
        "Scene",
    ),
    "select": MatterClusterSpec(
        0x0027,
        "ModeSelect",
        ("ModeSelect",),
        "Modes",
    ),
    "input_select": MatterClusterSpec(
        0x0027,
        "ModeSelect",
        ("ModeSelect",),
        "Modes",
    ),
}
_SENSOR_DEVICE_CLASSES: dict[str, tuple[int, str, tuple[str, ...], str]] = {
    "temperature": (0x0302, "TemperatureSensor", ("TemperatureMeasurement",), "TemperatureControl"),
    "humidity": (0x0307, "HumiditySensor", ("RelativeHumidityMeasurement",), "HumiditySetting"),
    "illuminance": (0x0106, "LightSensor", ("IlluminanceMeasurement",), "SensorState"),
    "pressure": (0x0305, "PressureSensor", ("PressureMeasurement",), "SensorState"),
    "atmospheric_pressure": (0x0305, "PressureSensor", ("PressureMeasurement",), "SensorState"),
    "pm25": (0x002C, "AirQualitySensor", ("AirQuality", "Pm25ConcentrationMeasurement"), "SensorState"),
    "pm10": (0x002C, "AirQualitySensor", ("AirQuality", "Pm10ConcentrationMeasurement"), "SensorState"),
    "carbon_dioxide": (0x002C, "AirQualitySensor", ("AirQuality", "CarbonDioxideConcentrationMeasurement"), "SensorState"),
    "carbon_monoxide": (0x002C, "AirQualitySensor", ("AirQuality", "CarbonMonoxideConcentrationMeasurement"), "SensorState"),
    "volatile_organic_compounds": (0x002C, "AirQualitySensor", ("AirQuality", "TvocMeasurement"), "SensorState"),
    "volatile_organic_compounds_parts": (0x002C, "AirQualitySensor", ("AirQuality", "TvocMeasurement"), "SensorState"),
    "nitrogen_dioxide": (0x002C, "AirQualitySensor", ("AirQuality", "NitrogenDioxideConcentrationMeasurement"), "SensorState"),
    "ozone": (0x002C, "AirQualitySensor", ("AirQuality", "OzoneConcentrationMeasurement"), "SensorState"),
    "sulphur_dioxide": (0x002C, "AirQualitySensor", ("AirQuality", "SulphurDioxideConcentrationMeasurement"), "SensorState"),
    "aqi": (0x002C, "AirQualitySensor", ("AirQuality",), "SensorState"),
    "power": (0x0510, "ElectricalSensor", ("ElectricalPowerMeasurement",), "EnergyStorage"),
    "energy": (0x0510, "ElectricalSensor", ("ElectricalEnergyMeasurement",), "EnergyStorage"),
    "voltage": (0x0510, "ElectricalSensor", ("ElectricalPowerMeasurement",), "SensorState"),
    "current": (0x0510, "ElectricalSensor", ("ElectricalPowerMeasurement",), "SensorState"),
    "battery": (0x0011, "PowerSource", ("PowerSource",), "SensorState"),
    "volume_flow_rate": (0x0306, "FlowSensor", ("FlowMeasurement",), "SensorState"),
}
_BINARY_DEVICE_CLASSES: dict[str, tuple[int, str, tuple[str, ...], str]] = {
    "door": (0x0015, "ContactSensor", ("BooleanState",), "OpenClose"),
    "window": (0x0015, "ContactSensor", ("BooleanState",), "OpenClose"),
    "opening": (0x0015, "ContactSensor", ("BooleanState",), "OpenClose"),
    "garage_door": (0x0015, "ContactSensor", ("BooleanState",), "OpenClose"),
    "motion": (0x0107, "OccupancySensor", ("OccupancySensing",), "SensorState"),
    "occupancy": (0x0107, "OccupancySensor", ("OccupancySensing",), "SensorState"),
    "presence": (0x0107, "OccupancySensor", ("OccupancySensing",), "SensorState"),
    "moisture": (0x0043, "WaterLeakDetector", ("BooleanState",), "SensorState"),
    "smoke": (0x0076, "SmokeCOAlarm", ("SmokeCoAlarm",), "SensorState"),
    "carbon_monoxide": (0x0076, "SmokeCOAlarm", ("SmokeCoAlarm",), "SensorState"),
    "gas": (0x0076, "SmokeCOAlarm", ("SmokeCoAlarm",), "SensorState"),
    "rain": (0x0044, "RainSensor", ("BooleanState",), "SensorState"),
    "cold": (0x0041, "WaterFreezeDetector", ("BooleanState",), "SensorState"),
    "doorbell": (0x0148, "Doorbell", ("BooleanState",), "ObjectDetection"),
}
_COMPANION_SENSOR_CLUSTERS: dict[str, tuple[str, ...]] = {
    "temperature": ("TemperatureMeasurement",),
    "humidity": ("RelativeHumidityMeasurement",),
    "power": ("ElectricalPowerMeasurement",),
    "energy": ("ElectricalEnergyMeasurement",),
    "battery": ("PowerSource",),
    "illuminance": ("IlluminanceMeasurement",),
    "pressure": ("PressureMeasurement",),
}
_PRIMARY_MERGE_PRIORITY: dict[str, int] = {
    "climate": 100,
    "light": 95,
    "water_heater": 92,
    "cover": 90,
    "lock": 85,
    "fan": 80,
    "humidifier": 75,
    "vacuum": 70,
    "valve": 65,
    "media_player": 60,
    "switch": 50,
    "select": 30,
    "input_select": 30,
    "button": 20,
    "input_button": 20,
    "scene": 15,
    "script": 15,
    "binary_sensor": 10,
    "sensor": 5,
}
@dataclass(frozen=True, slots=True)
class EntitySnapshot:
    """Lightweight representation of a Home Assistant entity for bridge mapping."""

    entity_id: str
    domain: str = ""
    name: str = ""
    state: str = "unknown"
    device_class: str = ""
    device_id: str = ""
    area_id: str = ""
    labels: tuple[str, ...] = ()
    attributes: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> EntitySnapshot:
        eid = str(raw.get("entity_id") or "").strip()
        domain = str(raw.get("domain") or (eid.split(".", 1)[0] if "." in eid else "")).strip().lower()
        attrs = raw.get("attributes") if isinstance(raw.get("attributes"), Mapping) else {}
        dclass = str(raw.get("device_class") or attrs.get("device_class") or "").strip().lower()
        labels_raw = raw.get("labels") or ()
        labels = tuple(str(x).strip() for x in labels_raw if str(x).strip()) if isinstance(labels_raw, Iterable) and not isinstance(labels_raw, (str, bytes)) else ()
        return cls(
            entity_id=eid,
            domain=domain,
            name=str(raw.get("name") or attrs.get("friendly_name") or eid).strip(),
            state=str(raw.get("state") or "unknown").strip(),
            device_class=dclass,
            device_id=str(raw.get("device_id") or "").strip(),
            area_id=str(raw.get("area_id") or "").strip(),
            labels=labels,
            attributes=attrs,
        )
@dataclass(slots=True)
class MappedEndpoint:
    """Single bridged Matter endpoint (with optional merged companion sensor clusters)."""

    entity_id: str
    domain: str
    name: str
    device_type: int
    device_type_name: str
    clusters: list[str]
    device_id: str = ""
    area_id: str = ""
    google_trait_hint: str = ""
    companion_entities: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "domain": self.domain,
            "name": self.name,
            "device_type": self.device_type,
            "device_type_hex": f"0x{self.device_type:04X}",
            "device_type_name": self.device_type_name,
            "clusters": list(self.clusters),
            "device_id": self.device_id,
            "area_id": self.area_id,
            "google_trait_hint": self.google_trait_hint,
            "companion_entities": list(self.companion_entities),
        }
def _clean_str_tuple(raw: Any, *, lower: bool = False) -> tuple[str, ...]:
    if not raw:
        return ()
    if isinstance(raw, str):
        items = [x.strip() for x in raw.replace("\n", ",").split(",")]
    elif isinstance(raw, Iterable):
        items = [str(x).strip() for x in raw]
    else:
        return ()
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not item:
            continue
        val = item.lower() if lower else item
        if val not in seen:
            seen.add(val)
            out.append(val)
    return tuple(out)
@dataclass(frozen=True, slots=True)
class BridgeFilter:
    """Entity selection filter shared between Matter bridges and Google Home exports."""

    mode: str = "include"  # "include" | "exclude" | "all"
    domains: tuple[str, ...] = ()
    areas: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    include_entities: tuple[str, ...] = ()
    exclude_entities: tuple[str, ...] = ()
    merge_companion_sensors: bool = True
    expose_unavailable: bool = False

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None) -> BridgeFilter:
        d = raw if isinstance(raw, Mapping) else {}
        mode = str(d.get("mode") or "include").strip().lower()
        if mode not in ("include", "exclude", "all"):
            mode = "include"
        return cls(
            mode=mode,
            domains=_clean_str_tuple(d.get("domains"), lower=True),
            areas=_clean_str_tuple(d.get("areas"), lower=True),
            labels=_clean_str_tuple(d.get("labels"), lower=True),
            include_entities=_clean_str_tuple(d.get("include_entities"), lower=True),
            exclude_entities=_clean_str_tuple(d.get("exclude_entities"), lower=True),
            merge_companion_sensors=bool(d.get("merge_companion_sensors", True)),
            expose_unavailable=bool(d.get("expose_unavailable", False)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "domains": list(self.domains),
            "areas": list(self.areas),
            "labels": list(self.labels),
            "include_entities": list(self.include_entities),
            "exclude_entities": list(self.exclude_entities),
            "merge_companion_sensors": self.merge_companion_sensors,
            "expose_unavailable": self.expose_unavailable,
        }

    def matches(self, entity: EntitySnapshot) -> bool:
        return self._matcher()(entity)

    def _matcher(self) -> Callable[[EntitySnapshot], bool]:
        exclude = frozenset(self.exclude_entities)
        include = frozenset(self.include_entities)
        domains = frozenset(self.domains)
        areas = frozenset(self.areas)
        labels = frozenset(self.labels)
        has_scope = bool(domains or areas or labels)
        mode = self.mode
        expose_unavail = self.expose_unavailable

        def _match(entity: EntitySnapshot) -> bool:
            eid = entity.entity_id.lower()
            dom = entity.domain.lower()
            if not eid or (
                dom not in DOMAIN_TO_MATTER
                and not (dom == "event" and entity.device_class.lower() == "doorbell")
            ):
                return False
            if not expose_unavail and entity.state.lower() == "unavailable":
                return False
            if eid in exclude:
                return False
            if eid in include:
                return True
            in_scope = True
            if domains and dom not in domains:
                in_scope = False
            if in_scope and areas:
                in_scope = entity.area_id.lower() in areas
            if in_scope and labels:
                in_scope = any(lbl.lower() in labels for lbl in entity.labels)
            if mode == "all":
                return in_scope if has_scope else True
            if mode == "exclude":
                return not in_scope if has_scope else True
            # "include": when scope selectors exist, require matching one (or explicit include_entities).
            return in_scope if has_scope else False

        return _match
def map_entity_to_matter(entity: EntitySnapshot) -> MatterClusterSpec | None:
    """Resolve the Matter device type and clusters for *entity*, or ``None`` if unsupported."""
    dom = entity.domain.lower()
    attrs = entity.attributes
    dclass = entity.device_class.lower()

    if dom == "light":
        modes = {
            str(m).lower()
            for m in (attrs.get("supported_color_modes") or ())
            if m is not None
        }
        if modes & _COLOR_MODES:
            return DOMAIN_TO_MATTER["light"]
        if "color_temp" in modes:
            return MatterClusterSpec(
                0x010C,
                "ColorTemperatureLight",
                ("OnOff", "LevelControl", "ColorControl"),
                "OnOff/Brightness/ColorSetting",
            )
        if "brightness" in modes:
            return MatterClusterSpec(
                0x0101,
                "DimmableLight",
                ("OnOff", "LevelControl"),
                "OnOff/Brightness",
            )
        return MatterClusterSpec(0x0100, "OnOffLight", ("OnOff",), "OnOff")

    if dom == "climate":
        clusters = ["Thermostat", "TemperatureMeasurement"]
        if attrs.get("fan_modes"):
            clusters.append("FanControl")
        if attrs.get("current_humidity") is not None:
            clusters.append("RelativeHumidityMeasurement")
        return MatterClusterSpec(0x0301, "Thermostat", tuple(clusters), "TemperatureSetting")

    if dom == "sensor":
        info = _SENSOR_DEVICE_CLASSES.get(dclass)
        if info is not None:
            return MatterClusterSpec(*info)
        return None

    if dom == "binary_sensor":
        info = _BINARY_DEVICE_CLASSES.get(dclass)
        if info is not None:
            return MatterClusterSpec(*info)
        if not dclass:
            return DOMAIN_TO_MATTER["binary_sensor"]
        return None

    if dom == "switch":
        if dclass == "outlet":
            return DOMAIN_TO_MATTER["switch"]
        txt = f"{entity.entity_id} {entity.name}"
        if _SWITCH_VALVE_RE.search(txt):
            return MatterClusterSpec(
                0x0042,
                "WaterValve",
                ("ValveConfigurationAndControl", "OnOff"),
                "OpenClose",
            )
        if _SWITCH_PUMP_RE.search(txt):
            return MatterClusterSpec(
                0x0303,
                "Pump",
                ("OnOff", "PumpConfigurationAndControl"),
                "OnOff",
            )
        if dclass == "switch":
            return MatterClusterSpec(0x010F, "MountedOnOffControl", ("OnOff",), "OnOff")
        return DOMAIN_TO_MATTER["switch"]

    if dom == "event" and dclass == "doorbell":
        return MatterClusterSpec(0x0148, "Doorbell", ("Switch",), "ObjectDetection")

    if dom == "fan":
        txt = f"{entity.entity_id} {entity.name}".lower()
        if any(k in txt for k in ("air_purifier", "purifier", "airfresh", "净化器", "空净")):
            return MatterClusterSpec(0x002D, "AirPurifier", ("OnOff", "FanControl", "AirQuality"), "FanSpeed/OnOff")
        return DOMAIN_TO_MATTER["fan"]

    if dom == "media_player" and dclass in ("tv", "projector"):
        return MatterClusterSpec(
            0x0028,
            "BasicVideoPlayer",
            ("OnOff", "MediaPlayback", "KeypadInput"),
            "AppSelector/InputSelector/Volume",
        )

    return DOMAIN_TO_MATTER.get(dom)
def map_entities_to_endpoints(
    entities: Iterable[EntitySnapshot | Mapping[str, Any]],
    flt: BridgeFilter | Mapping[str, Any] | None = None,
    *,
    _prematched: bool = False,
) -> list[MappedEndpoint]:
    """Filter and map HA entities to Matter endpoints, merging companion device sensors."""
    bf = flt if isinstance(flt, BridgeFilter) else BridgeFilter.from_mapping(flt)
    if _prematched:
        matched = list(entities)  # type: ignore[arg-type]
    else:
        match = bf._matcher()
        matched = []
        for raw in entities:
            snap = raw if isinstance(raw, EntitySnapshot) else EntitySnapshot.from_mapping(raw)
            if match(snap):
                matched.append(snap)

    if not bf.merge_companion_sensors:
        return [
            MappedEndpoint(
                entity_id=e.entity_id,
                domain=e.domain,
                name=e.name,
                device_type=spec.device_type,
                device_type_name=spec.device_type_name,
                clusters=list(spec.clusters),
                device_id=e.device_id,
                area_id=e.area_id,
                google_trait_hint=spec.google_trait_hint,
            )
            for e in matched
            if (spec := map_entity_to_matter(e)) is not None
        ]

    # Group entities with a shared device_id to attach companion sensor clusters onto primary endpoint.
    by_dev: dict[str, list[EntitySnapshot]] = {}
    standalone: list[EntitySnapshot] = []
    for snap in matched:
        if snap.device_id:
            by_dev.setdefault(snap.device_id, []).append(snap)
        else:
            standalone.append(snap)

    endpoints: list[MappedEndpoint] = []

    def _to_endpoint(e: EntitySnapshot) -> MappedEndpoint | None:
        spec = map_entity_to_matter(e)
        if spec is None:
            return None
        return MappedEndpoint(
            entity_id=e.entity_id,
            domain=e.domain,
            name=e.name,
            device_type=spec.device_type,
            device_type_name=spec.device_type_name,
            clusters=list(spec.clusters),
            device_id=e.device_id,
            area_id=e.area_id,
            google_trait_hint=spec.google_trait_hint,
        )

    for group in by_dev.values():
        ordered = sorted(
            group,
            key=lambda e: (-_PRIMARY_MERGE_PRIORITY.get(e.domain, 0), e.entity_id),
        )
        primary = ordered[0]
        ep = _to_endpoint(primary)
        if ep is None:
            continue
        primaries = [ep]
        # Keep distinct non-sensor actuators/controls as their own endpoints; merge eligible sensors.
        if primary.domain in ("sensor", "binary_sensor"):
            for extra in ordered[1:]:
                extra_ep = _to_endpoint(extra)
                if extra_ep is not None:
                    primaries.append(extra_ep)
            endpoints.extend(primaries)
            continue

        for other in ordered[1:]:
            if other.domain == "sensor" and other.device_class in _COMPANION_SENSOR_CLUSTERS:
                for cl in _COMPANION_SENSOR_CLUSTERS[other.device_class]:
                    if cl not in ep.clusters:
                        ep.clusters.append(cl)
                ep.companion_entities.append(other.entity_id)
            else:
                other_ep = _to_endpoint(other)
                if other_ep is not None:
                    primaries.append(other_ep)
        endpoints.extend(primaries)

    for e in standalone:
        ep = _to_endpoint(e)
        if ep is not None:
            endpoints.append(ep)

    return endpoints
def build_filter_preview(
    entities: Iterable[EntitySnapshot | Mapping[str, Any]],
    flt: BridgeFilter | Mapping[str, Any] | None = None,
    *,
    sample_limit: int = 80,
) -> dict[str, Any]:
    """Summarize filtered entities, mapped Matter endpoints, and domain/device-type histograms."""
    bf = flt if isinstance(flt, BridgeFilter) else BridgeFilter.from_mapping(flt)
    match = bf._matcher()
    snapshots = [
        e if isinstance(e, EntitySnapshot) else EntitySnapshot.from_mapping(e)
        for e in entities
    ]
    matched = [e for e in snapshots if match(e)]
    endpoints = map_entities_to_endpoints(matched, bf, _prematched=True)

    by_domain: dict[str, int] = {}
    by_device_type: dict[str, int] = {}
    merged_count = 0
    for ep in endpoints:
        by_domain[ep.domain] = by_domain.get(ep.domain, 0) + 1
        by_device_type[ep.device_type_name] = by_device_type.get(ep.device_type_name, 0) + 1
        merged_count += len(ep.companion_entities)

    return {
        "total_entities": len(snapshots),
        "matched_count": len(matched),
        "endpoint_count": len(endpoints),
        "merged_count": merged_count,
        "by_domain": dict(sorted(by_domain.items())),
        "by_device_type": dict(sorted(by_device_type.items())),
        "endpoints": [ep.to_dict() for ep in endpoints[: max(1, int(sample_limit))]],
        "truncated": len(endpoints) > max(1, int(sample_limit)),
    }


def _filter_rules_for_hamh(flt: BridgeFilter) -> dict[str, Any]:
    scope: list[dict[str, str]] = [{"type": "domain", "value": d} for d in flt.domains]
    scope.extend({"type": "area", "value": a} for a in flt.areas)
    scope.extend({"type": "label", "value": lbl} for lbl in flt.labels)
    exclude = [{"type": "pattern", "value": eid} for eid in flt.exclude_entities]
    if flt.mode == "exclude":
        return {"include": [], "exclude": scope + exclude}
    include = list(scope)
    include.extend({"type": "pattern", "value": eid} for eid in flt.include_entities)
    if flt.mode == "include" and not include:
        include.append({"type": "pattern", "value": "__unihome_none__"})
    scope_axes = sum(1 for x in (flt.domains, flt.areas, flt.labels) if x)
    out: dict[str, Any] = {"include": include, "exclude": exclude}
    if scope_axes > 1:
        out["includeMode"] = "all"
    return out


def export_hamh_bridge_config(
    name: str,
    port: int,
    flt: BridgeFilter | Mapping[str, Any] | None = None,
    *,
    country_code: str = "CN",
    auto_force_sync: bool = True,
) -> dict[str, Any]:
    """Build a bridge payload compatible with HAMH ``POST /api/matter/bridges``."""
    bf = flt if isinstance(flt, BridgeFilter) else BridgeFilter.from_mapping(flt)
    return {
        "name": str(name or "UniHome Google Bridge").strip() or "UniHome Google Bridge",
        "port": max(1024, min(65535, int(port or 5540))),
        "countryCode": str(country_code or "CN").strip().upper()[:2] or "CN",
        "filter": _filter_rules_for_hamh(bf),
        "featureFlags": {
            "autoForceSync": bool(auto_force_sync),
            "includeServerInfo": False,
        },
    }


def export_matterbridge_config(
    name: str,
    port: int,
    passcode: int,
    discriminator: int,
    flt: BridgeFilter | Mapping[str, Any] | None = None,
    *,
    prefix: str = "unihome",
) -> dict[str, Any]:
    """Build a Matterbridge Home Assistant plugin JSON configuration."""
    bf = flt if isinstance(flt, BridgeFilter) else BridgeFilter.from_mapping(flt)
    return {
        "name": str(name or "UniHome Bridge").strip() or "UniHome Bridge",
        "port": max(1024, min(65535, int(port or 5540))),
        "passcode": int(passcode),
        "discriminator": int(discriminator),
        "prefix": str(prefix or "unihome").strip(),
        "whiteList": list(bf.include_entities) if bf.mode == "include" else [],
        "blackList": list(bf.exclude_entities),
        "filterByDomain": list(bf.domains),
        "filterByArea": list(bf.areas),
        "filterByLabel": list(bf.labels),
        "mergeCompanionSensors": bf.merge_companion_sensors,
    }


_DEFAULT_GA_DOMAINS: tuple[str, ...] = (
    "light",
    "switch",
    "climate",
    "cover",
    "fan",
    "scene",
    "script",
    "vacuum",
)
_YAML_SPECIAL_CHARS = frozenset(":#{}[],&*?|<>=!%@`\"'\\\n\r")
_YAML_RESERVED = frozenset({"true", "false", "yes", "no", "on", "off", "null", "~"})


def _yaml_scalar(value: str) -> str:
    text = str(value).strip()
    if not text or text.lower() in _YAML_RESERVED or any(c in _YAML_SPECIAL_CHARS for c in text):
        return json.dumps(text, ensure_ascii=False)
    if text[0] in "-?:@`|>!&*#%{}[]\"'":
        return json.dumps(text, ensure_ascii=False)
    return text


def export_google_assistant_yaml(
    flt: BridgeFilter | Mapping[str, Any] | None = None,
    *,
    project_id: str = "<your-gcp-project-id>",
    endpoints: Iterable[MappedEndpoint] | None = None,
    report_state: bool = False,
    include_locks: bool = False,
) -> str:
    """Render Home Assistant ``google_assistant:`` configuration YAML snippet."""
    bf = flt if isinstance(flt, BridgeFilter) else BridgeFilter.from_mapping(flt)
    ep_list = list(endpoints) if endpoints is not None else []
    ep_by_eid = {ep.entity_id: ep for ep in ep_list}
    lock_explicit = bool(
        include_locks
        or "lock" in bf.domains
        or any(eid.startswith("lock.") for eid in bf.include_entities)
    )
    domains = list(bf.domains) if bf.domains else list(_DEFAULT_GA_DOMAINS)
    if include_locks and "lock" not in domains:
        domains.append("lock")

    lines = [
        "google_assistant:",
        f"  project_id: {_yaml_scalar(project_id or '<your-gcp-project-id>')}",
        f"  report_state: {'true' if report_state else 'false'}",
    ]
    if report_state:
        lines.append("  service_account: !include SERVICE_ACCOUNT.JSON")
    else:
        lines.extend([
            "  # Uncomment to enable proactive state reporting with a GCP service account JSON:",
            "  # service_account: !include SERVICE_ACCOUNT.JSON",
        ])
    lines.append(f"  expose_by_default: {'true' if bf.mode != 'include' else 'false'}")
    lines.append("  exposed_domains:")
    lines.extend(f"    - {_yaml_scalar(dom)}" for dom in domains)
    if lock_explicit:
        lines.append('  # secure_devices_pin: "1234"  # required by Google Assistant to unlock locks')

    def _append_entity_meta(ep: MappedEndpoint | None) -> None:
        if ep is None:
            return
        if ep.area_id:
            lines.append(f"      room: {_yaml_scalar(ep.area_id)}")
        if ep.name and ep.name != ep.entity_id:
            lines.append("      aliases:")
            lines.append(f"        - {_yaml_scalar(ep.name)}")

    exposed_eps = [
        ep
        for ep in ep_list
        if ep.domain != "lock" or lock_explicit
    ]
    if bf.include_entities or bf.exclude_entities or exposed_eps:
        lines.append("  entity_config:")
        seen_eids: set[str] = set()
        for eid in bf.exclude_entities:
            if eid in seen_eids:
                continue
            seen_eids.add(eid)
            lines.append(f"    {_yaml_scalar(eid)}:")
            lines.append("      expose: false")
        for eid in bf.include_entities:
            if eid in seen_eids:
                continue
            seen_eids.add(eid)
            lines.append(f"    {_yaml_scalar(eid)}:")
            lines.append("      expose: true")
            _append_entity_meta(ep_by_eid.get(eid))
        for ep in exposed_eps:
            if ep.entity_id not in seen_eids:
                seen_eids.add(ep.entity_id)
                lines.append(f"    {_yaml_scalar(ep.entity_id)}:")
                if bf.mode == "include":
                    lines.append("      expose: true")
                _append_entity_meta(ep)
    return "\n".join(lines) + "\n"


def build_export_config(
    target: str,
    *,
    name: str = "UniHome Google Bridge",
    port: int = 5540,
    passcode: int = 20202021,
    discriminator: int = 3840,
    flt: BridgeFilter | Mapping[str, Any] | None = None,
    project_id: str = "<your-gcp-project-id>",
    endpoints: Iterable[MappedEndpoint] | None = None,
) -> dict[str, Any]:
    """Produce formatted bridge export payload for ``hamh``, ``matterbridge``, or ``google_assistant``."""
    kind = str(target or "hamh").strip().lower()
    if kind == "matterbridge":
        cfg = export_matterbridge_config(name, port, passcode, discriminator, flt)
        return {"format": "json", "target": "matterbridge", "config": cfg}
    if kind == "google_assistant":
        yaml_text = export_google_assistant_yaml(flt, project_id=project_id, endpoints=endpoints)
        return {"format": "yaml", "target": "google_assistant", "yaml": yaml_text}
    cfg = export_hamh_bridge_config(name, port, flt)
    return {"format": "json", "target": "hamh", "config": cfg}


__all__ = [
    "DOMAIN_TO_MATTER",
    "BridgeFilter",
    "EntitySnapshot",
    "MappedEndpoint",
    "MatterClusterSpec",
    "build_export_config",
    "build_filter_preview",
    "export_google_assistant_yaml",
    "export_hamh_bridge_config",
    "export_matterbridge_config",
    "map_entities_to_endpoints",
    "map_entity_to_matter",
]
