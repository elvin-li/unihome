"""Value converters for the entity kinds that need more than a 1:1 property mapping.

A converter wraps one primary :class:`EntityDesc` (plus its spec) and speaks two directions:

* ``decode(values)``  raw MIoT values ``{(siid, piid): value}`` -> front end state dict
* ``set_*`` / ``turn_*`` / ``open`` ... -> a list of :class:`Write` / :class:`Call` commands

No I/O and no Home Assistant imports, so HA, the daemon and the panel share the same logic
and it is unit testable. Behaviour follows what real devices need (reverse curtains, airers,
AC that must be switched on before the mode is accepted, fans that only have levels, ...).
"""
from __future__ import annotations



import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, ClassVar

from unihome.core.customizes.names import fmt
from unihome.core.entities import ActionRef, EntityDesc, Platform, PropRef
from unihome.core.spec import DeviceSpec, SpecProperty, _norm
from unihome.core.values import safe_bool, safe_float
Ref = tuple[int, int]
Values = Mapping[Ref, Any]
@dataclass(frozen=True, slots=True)
class Write:
    siid: int
    piid: int
    value: Any
@dataclass(frozen=True, slots=True)
class Call:
    siid: int
    aiid: int
    params: tuple[Any, ...] = ()
Command = Write | Call
# ------------------------------------------------------------------- helpers


_key = _norm
@lru_cache(maxsize=256)
def _word_rx(text_lower: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![a-z]){re.escape(text_lower)}(?![a-z])")
def list_find(prop: SpecProperty | None, *texts: str) -> Any | None:
    """Value of the first list item whose description equals one of ``texts`` (case/space
    insensitive); falls back to a whole-word match. ``None`` when nothing fits."""
    if prop is None or not prop.value_list or not texts:
        return None
    _, _, by_desc, _ = prop._get_list_cache()
    for t in texts:
        want = _key(t)
        if want in by_desc:
            return by_desc[want]
    lower_items = [(item.description.lower(), item.value) for item in prop.value_list]
    for t in texts:
        word = _word_rx(t.lower())
        for desc_low, val in lower_items:
            if word.search(desc_low):
                return val
    return None
def describe(prop: SpecProperty | None, value: Any) -> str | None:
    """Description of a value-list value, or ``None``."""
    return prop.list_description(value) if prop is not None and value is not None else None
def scale(value: float, src: tuple[float, float], dst: tuple[float, float]) -> float:
    """Linear map of ``value`` from range ``src`` to ``dst`` (not clamped)."""
    lo, hi = src
    if hi == lo:
        return dst[0]
    return dst[0] + (value - lo) * (dst[1] - dst[0]) / (hi - lo)
def clamp_step(value: float, lo: float, hi: float, step: float | None) -> float:
    if not (math.isfinite(value) and math.isfinite(lo) and math.isfinite(hi)):
        return lo if math.isfinite(lo) else 0.0
    if lo > hi:
        lo, hi = hi, lo
    value = min(max(value, lo), hi)
    if step and math.isfinite(step) and step > 0:
        n = (value - lo) / step
        if math.isfinite(n):
            value = lo + round(n) * step
            value = min(max(value, lo), hi)
            decimals = max(0, -math.floor(math.log10(step))) if step < 1 else 0
            value = round(value, decimals + 1)
    return value
def apply_value_ratio(value: Any, ratio: float | None) -> Any:
    """``value_ratio`` customization: raw -> displayed (e.g. mV -> V)."""
    if ratio in (None, 1, 1.0) or isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    if not (math.isfinite(value) and math.isfinite(ratio)):
        return value
    out = value * ratio
    if not math.isfinite(out):
        return value
    return int(out) if isinstance(out, float) and out.is_integer() and abs(ratio) >= 1 else round(out, 6)
def invert_value_ratio(value: float, ratio: float | None) -> float:
    return value if not ratio else value / ratio
# ------------------------------------------------------------------- base


class Converter:
    __slots__ = ("ent", "spec")
    platform: ClassVar[Platform]

    def __init__(self, ent: EntityDesc, spec: DeviceSpec) -> None:
        self.ent = ent
        self.spec = spec

    # -- access

    def ref(self, role: str) -> Ref | None:
        r = self.ent.props.get(role)
        return (r.siid, r.piid) if r else None

    def prop(self, role: str) -> SpecProperty | None:
        r = self.ref(role)
        return self.spec.prop(*r) if r else None

    def raw(self, values: Values, role: str) -> Any:
        r = self.ref(role)
        return values.get(r) if r else None

    def write(self, role: str, value: Any) -> list[Command]:
        r = self.ref(role)
        return [Write(r[0], r[1], value)] if r else []

    def call(self, role: str, *params: Any) -> list[Command]:
        a: ActionRef | None = self.ent.actions.get(role)
        return [Call(a.siid, a.aiid, tuple(params))] if a else []

    def opt(self, key: str, default: Any = None) -> Any:
        v = self.ent.options.get(key)
        return default if v is None else v

    def decode(self, values: Values) -> dict[str, Any]:
        raise NotImplementedError
# ------------------------------------------------------------------- climate

_HVAC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("off", re.compile(r"^(off|power ?off|shut ?down|idle|stop|关闭|关机|关|待机|空闲|停止)$")),
    ("heat_cool", re.compile(r"heat[ _-]?cool")),
    ("dry", re.compile(r"dry|dehumid|defog|demist|除湿|干燥|除雾")),
    ("heat", re.compile(r"heat|warm|hot|制热|取暖|供暖|暖")),
    ("cool", re.compile(r"cool|cold|refriger|制冷|冷")),
    ("fan_only", re.compile(r"fan|wind|blow|ventilat|送风|通风|换气|吹风")),
    ("auto", re.compile(r"auto|自动|智能")),
)
def _first_pattern(text: Any, patterns: tuple[tuple[str, re.Pattern[str]], ...]) -> str | None:
    """Name of the first pattern found in ``text`` (stripped, lower case), else None."""
    t = str(text).strip().lower()
    for name, pat in patterns:
        if pat.search(t):
            return name
    return None
@lru_cache(maxsize=256)
def hvac_mode_from_text(text: str) -> str | None:
    """Map a mode description (English or Chinese) to an HA hvac mode name."""
    return _first_pattern(text, _HVAC_PATTERNS)
class ClimateConverter(Converter):
    """Air conditioners, heaters, thermostats, bath heaters."""

    __slots__ = ("_svc", "default_mode", "has_off_item", "hvac_modes", "mode_to_value", "value_to_mode")
    platform = Platform.CLIMATE

    def __init__(self, ent: EntityDesc, spec: DeviceSpec) -> None:
        super().__init__(ent, spec)
        self.mode_to_value: dict[str, Any] = {}
        self.value_to_mode: dict[Any, str] = {}
        mode = self.prop("mode")
        if mode is not None:
            for item in mode.value_list:
                name = hvac_mode_from_text(item.description)
                if name and name not in self.mode_to_value:
                    self.mode_to_value[name] = item.value
                    self.value_to_mode[item.value] = name
        svc = spec.services.get(ent.siid)
        self._svc = svc.name if svc else ""
        self.has_off_item = "off" in self.mode_to_value
        if mode is None:
            self.default_mode = "heat" if self._svc in ("heater", "ptc-bath-heater") else "auto"
        else:
            self.default_mode = ""
        modes: list[str] = []
        if self.ref("on") or self.has_off_item:
            modes.append("off")
        if mode is None:
            modes.append(self.default_mode)
        modes.extend(m for m in self.mode_to_value if m != "off")
        self.hvac_modes = modes

    @property
    def temp_range(self) -> tuple[float, float, float | None] | None:
        return self.ent.options.get("temp_range")

    def decode(self, values: Values) -> dict[str, Any]:
        on = self.raw(values, "on")
        mode_raw = self.raw(values, "mode")
        on_b = safe_bool(on) if self.ref("on") else None
        hvac = None
        if on_b is False:
            hvac = "off"
        elif mode_raw is not None:
            try:
                hvac = self.value_to_mode.get(mode_raw)
            except TypeError:
                hvac = None
            if hvac is None and not isinstance(mode_raw, bool):
                raw_s = str(mode_raw)
                for k, m in self.value_to_mode.items():
                    if not isinstance(k, bool) and str(k) == raw_s:
                        hvac = m
                        break
        if hvac is None and self.ref("mode") is None and on_b:
            hvac = self.default_mode
        fan_prop = self.prop("fan_level")
        swing_raw = self.raw(values, "swing")
        swing = None
        if swing_raw is not None:
            swing = "on" if (swing_raw is True or swing_raw == 1) else "off"
        return {
            "hvac_mode": hvac,
            "target_temperature": self.raw(values, "target_temperature"),
            "current_temperature": self.raw(values, "current_temperature"),
            "current_humidity": self.raw(values, "current_humidity"),
            "fan_mode": describe(fan_prop, self.raw(values, "fan_level")),
            "swing_mode": swing,
        }

    def set_hvac_mode(self, mode: str) -> list[Command]:
        if mode == "off":
            if self.ref("on"):
                return self.write("on", False)
            if "off" in self.mode_to_value:
                return self.write("mode", self.mode_to_value["off"])
            return []
        if self.ref("mode"):
            if mode not in self.mode_to_value:
                return []
            return [*self.write("on", True), *self.write("mode", self.mode_to_value[mode])]
        # no mode property: the device has exactly one mode
        return self.write("on", True) if mode == self.default_mode else []

    def turn_on(self) -> list[Command]:
        want = self.opt("turn_on_hvac")
        cmds = self.write("on", True)
        if want and self.ref("mode"):
            val = list_find(self.prop("mode"), str(want))
            if val is not None:
                cmds += self.write("mode", val)
        return cmds

    def turn_off(self) -> list[Command]:
        return self.set_hvac_mode("off")

    def set_temperature(self, temperature: float) -> list[Command]:
        temp_f = safe_float(temperature)
        if temp_f is None:
            return []
        rng = self.temp_range
        if rng:
            temp_f = clamp_step(temp_f, rng[0], rng[1], rng[2])
        prop = self.prop("target_temperature")
        out_temp: int | float = round(temp_f) if (prop is not None and prop.format not in ("float", "double")) else temp_f
        return self.write("target_temperature", out_temp)

    def set_fan_mode(self, mode: str) -> list[Command]:
        val = list_find(self.prop("fan_level"), mode)
        return self.write("fan_level", val) if val is not None else []

    def set_swing(self, on: bool) -> list[Command]:
        prop = self.prop("swing")
        if prop is None:
            return []
        if prop.value_list:
            val = list_find(prop, "on" if on else "off")
            return self.write("swing", val) if val is not None else []
        return self.write("swing", bool(on))
# ------------------------------------------------------------------- fan / purifier


class FanConverter(Converter):
    """Fans and air purifiers: percentage from a speed range or from discrete levels."""

    __slots__ = ("_levels", "_speed_range", "preset_modes")
    platform = Platform.FAN

    def __init__(self, ent: EntityDesc, spec: DeviceSpec) -> None:
        super().__init__(ent, spec)
        speed = self.prop("speed")
        self._speed_range: tuple[float, float] | None = (
            (speed.value_range.min, speed.value_range.max) if speed and speed.value_range else None
        )
        level = self.prop("fan_level")
        self._levels = [i for i in level.value_list if _key(i.description) not in ("auto", "自动")] if level else []
        self._levels.sort(key=lambda i: i.value)
        mode = self.prop("mode")
        self.preset_modes: list[str] = (
            [i.description for i in mode.value_list] if mode and mode.value_list else []
        )
        if not self.preset_modes and level is not None and self._speed_range is not None:
            # speed drives the percentage; named levels become presets
            self.preset_modes = [i.description for i in level.value_list]

    @property
    def speed_count(self) -> int:
        if self._speed_range is not None:
            lo, hi = self._speed_range
            if hi < lo:
                return 1
            speed_prop = self.prop("speed")
            raw_step = (speed_prop.value_range.step or 1) if speed_prop and speed_prop.value_range else 1
            step = raw_step if raw_step > 0 else 1
            return max(1, int((hi - lo) / step) + 1)
        return len(self._levels)

    def decode(self, values: Values) -> dict[str, Any]:
        on = self.raw(values, "on")
        on_b = safe_bool(on)
        pct: int | None = None
        speed = safe_float(self.raw(values, "speed"))
        if self._speed_range is not None and speed is not None:
            lo, hi = self._speed_range
            if hi >= lo:
                if lo > 0:
                    pct = max(1, min(100, round(100 * (speed - lo + 1) / (hi - lo + 1))))
                elif speed <= 0:
                    pct = 0
                else:
                    pct = max(0, min(100, round(scale(speed, (lo, hi), (0, 100)))))
        elif self._levels:
            lv = self.raw(values, "fan_level")
            for idx, item in enumerate(self._levels):
                if item.value == lv or (
                    lv is not None and not isinstance(lv, bool) and not isinstance(item.value, bool)
                    and str(item.value) == str(lv)
                ):
                    pct = round(100 * (idx + 1) / len(self._levels))
                    break
        if on_b is False:
            pct = 0
        preset = None
        mode_prop = self.prop("mode")
        if mode_prop is not None:
            preset = describe(mode_prop, self.raw(values, "mode"))
        else:
            fl_prop = self.prop("fan_level")
            if fl_prop is not None:
                preset = describe(fl_prop, self.raw(values, "fan_level"))
        swing = self.raw(values, "swing")
        return {
            "is_on": on_b,
            "percentage": pct,
            "preset_mode": preset,
            "oscillating": safe_bool(swing),
        }

    def turn_on(self) -> list[Command]:
        if self.opt("ignore_fan_switch"):
            return []
        return self.write("on", True)

    def turn_off(self) -> list[Command]:
        if self.opt("ignore_fan_switch"):
            return []
        return self.write("on", False)

    def set_percentage(self, pct: int) -> list[Command]:
        if pct <= 0:
            return self.turn_off()
        pct = min(100, pct)
        cmds: list[Command] = self.turn_on()
        if self._speed_range is not None:
            lo, hi = self._speed_range
            prop = self.prop("speed")
            raw_step = prop.value_range.step if prop and prop.value_range else None
            step = raw_step if (raw_step and math.isfinite(raw_step) and raw_step > 0) else 1
            raw = lo + math.ceil(pct / 100 * ((hi - lo) / step + 1) - 1) * step
            raw = clamp_step(raw, lo, hi, step)
            cmds += self.write("speed", int(raw) if float(raw).is_integer() else raw)
        elif self._levels:
            idx = max(0, min(len(self._levels) - 1, math.ceil(pct / 100 * len(self._levels)) - 1))
            cmds += self.write("fan_level", self._levels[idx].value)
        return cmds

    def set_preset_mode(self, name: str) -> list[Command]:
        mode = self.prop("mode")
        if mode is not None:
            val = list_find(mode, name)
            return self.write("mode", val) if val is not None else []
        val = list_find(self.prop("fan_level"), name)
        return self.write("fan_level", val) if val is not None else []

    def oscillate(self, on: bool) -> list[Command]:
        return self.write("swing", bool(on))
# ------------------------------------------------------------------- cover


class CoverConverter(Converter):
    """Curtains, window openers, airers with reverse direction and position mapping."""

    __slots__ = (
        "close_texts",
        "current_range",
        "deviated",
        "is_airer",
        "motor_reverse",
        "open_texts",
        "position_mapping",
        "position_reverse",
        "target2current",
        "target_range",
    )
    platform = Platform.COVER

    def __init__(self, ent: EntityDesc, spec: DeviceSpec) -> None:
        super().__init__(ent, spec)
        o = ent.options
        self.motor_reverse = bool(o.get("motor_reverse"))
        self.position_reverse = bool(o.get("position_reverse"))
        self.open_texts = [str(x).lower() for x in (o.get("open_texts") or ["open", "up", "rise"])]
        self.close_texts = [str(x).lower() for x in (o.get("close_texts") or ["close", "down", "lower", "drop"])]
        if self.motor_reverse:
            self.open_texts, self.close_texts = self.close_texts, self.open_texts
        mapping = o.get("cover_position_mapping") or {}
        pos_map: dict[int, Any] = {}
        if isinstance(mapping, dict):
            for k, v in mapping.items():
                kf = safe_float(k)
                if kf is not None and kf.is_integer():
                    pos_map[int(kf)] = v
        self.position_mapping = pos_map
        dev_f = safe_float(o.get("deviated_position"))
        self.deviated = 2 if dev_f is None else int(dev_f)
        rng = o.get("position_range") or (0, 100)
        self.target_range = (rng[0], rng[1])
        cur = self.prop("position")
        self.current_range = (
            (cur.value_range.min, cur.value_range.max) if cur is not None and cur.value_range else (0, 100)
        )
        has_current = self.ref("position") is not None and (
            (cur is not None and cur.value_range is not None) or bool(self.position_mapping)
        )
        self.target2current = o.get("target2current_position")
        if self.target2current is None:
            self.target2current = not has_current
        svc = self.spec.services.get(ent.siid)
        self.is_airer = svc.name == "airer" if svc is not None else False

    @property
    def supports_position(self) -> bool:
        return self.ref("target_position") is not None

    @property
    def supports_stop(self) -> bool:
        motor = self.prop("motor")
        return motor is not None and list_find(motor, "stop", "pause") is not None

    def _closed_position(self) -> int:
        return self.current_range[0] + self.deviated

    def decode(self, values: Values) -> dict[str, Any]:
        status_prop = self.prop("status")
        st = self.raw(values, "status")
        opening = closing = None
        closed: bool | None = None
        if status_prop is not None and st is not None:
            desc = (describe(status_prop, st) or "").lower()
            if "closing" in desc:
                closing = True
            elif "opening" in desc:
                opening = True
            elif "closed" in desc:
                closed = True
            elif "opened" in desc or desc == "open":
                closed = False
            elif "rising" in desc:
                closing = self.position_reverse or None
                opening = (not self.position_reverse) or None
            elif any(w in desc for w in ("falling", "dropping", "declining", "lowering")) or desc == "down":
                opening = self.position_reverse or None
                closing = (not self.position_reverse) or None
            elif any(w in desc for w in ("lower limit", "lowest", "floor")):
                closed = not self.position_reverse
            elif any(w in desc for w in ("upper limit", "highest", "ceiling")):
                closed = self.position_reverse
        pos: int | None = None
        cur = safe_float(self.raw(values, "position"))
        if cur is not None and not self.target2current:
            pos = round(cur)
            if cur.is_integer() and int(cur) in self.position_mapping:
                pos = round(float(self.position_mapping[int(cur)]))
            if self.position_reverse:
                pos = round(self.current_range[1]) - pos
        tgt_raw = safe_float(self.raw(values, "target_position"))
        target: int | None = None
        if tgt_raw is not None:
            target = round(tgt_raw)
            if self.position_reverse:
                target = round(self.target_range[1]) - target
        if self.target2current:
            pos = target
        if pos is not None:
            is_closed = pos <= self._closed_position()
            if pos <= self.deviated:
                pos = 0
                is_closed = not self.is_airer
            elif pos >= 100 - self.deviated:
                pos = 100
                is_closed = self.is_airer
            if closed is None:
                closed = is_closed
        return {
            "position": pos,
            "target_position": target,
            "is_closed": closed,
            "is_opening": opening,
            "is_closing": closing,
        }

    def open(self) -> list[Command]:
        motor = self.prop("motor")
        if motor is not None:
            val = list_find(motor, *self.open_texts)
            if val is not None:
                return self.write("motor", val)
        return self.set_position(100)

    def close(self) -> list[Command]:
        motor = self.prop("motor")
        if motor is not None:
            val = list_find(motor, *self.close_texts)
            if val is not None:
                return self.write("motor", val)
        return self.set_position(0)

    def stop(self) -> list[Command]:
        motor = self.prop("motor")
        val = list_find(motor, "stop", "pause")
        return self.write("motor", val) if val is not None else []

    def set_position(self, position: int) -> list[Command]:
        if not self.supports_position:
            return []
        pos_f = safe_float(position)
        if pos_f is None:
            return []
        position = int(min(100, max(0, round(pos_f))))
        if self.position_reverse:
            position = self.target_range[1] - position
        return self.write("target_position", position)
# ------------------------------------------------------------------- vacuum

_VACUUM_STATES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("error", re.compile(r"error|fault|stuck|trapped|abnormal|故障|异常")),
    ("returning", re.compile(r"return|go ?charg|find ?charg|go ?home|\bgo ?back\b|^\s*back\s*$|回充|返回")),
    ("paused", re.compile(r"pause|暂停")),
    ("docked", re.compile(r"charg|dock|dust collect|wash|drying|充电|基站")),
    ("cleaning", re.compile(r"sweep|clean|mop|work|zone|spot|room|clear|扫|拖|清洁|工作")),
    ("idle", re.compile(r"idle|standby|sleep|dormant|shutdown|stop|^off$|待机|休眠|空闲|停止")),
)
@lru_cache(maxsize=256)
def vacuum_state_from_text(text: str) -> str | None:
    return _first_pattern(text, _VACUUM_STATES)
class VacuumConverter(Converter):
    __slots__ = ("_fan_speeds",)
    platform = Platform.VACUUM

    def __init__(self, ent: EntityDesc, spec: DeviceSpec) -> None:
        super().__init__(ent, spec)
        fan_prop = self.prop("fan_level")
        self._fan_speeds: tuple[str, ...] = (
            tuple(i.description for i in fan_prop.value_list)
            if fan_prop is not None
            else ()
        )

    def decode(self, values: Values) -> dict[str, Any]:
        st = self.raw(values, "status")
        desc = describe(self.prop("status"), st)
        fan_prop = self.prop("fan_level")
        fan = describe(fan_prop, self.raw(values, "fan_level")) if fan_prop is not None else None
        return {
            "state": vacuum_state_from_text(desc) if desc else None,
            "status_text": desc,
            "battery": self.raw(values, "battery"),
            "fan_speed": fan,
            "fan_speed_list": list(self._fan_speeds),
        }

    def start(self) -> list[Command]:
        return self.call("start")

    def pause(self) -> list[Command]:
        return self.call("pause") or self.call("stop")

    def stop(self) -> list[Command]:
        return self.call("stop") or self.call("pause")

    def return_to_base(self) -> list[Command]:
        return self.call("dock")

    def set_fan_speed(self, speed: str) -> list[Command]:
        val = list_find(self.prop("fan_level"), speed)
        return self.write("fan_level", val) if val is not None else []
# ------------------------------------------------------------------- media player


_MEDIA_STATES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("playing", re.compile(r"play|播放")),
    ("paused", re.compile(r"pause|暂停")),
    ("idle", re.compile(r"stop|idle|standby|停止|空闲")),
    ("off", re.compile(r"^off$|关")),
)


@lru_cache(maxsize=256)
def _media_state_from_text(text: str) -> str | None:
    return _first_pattern(text, _MEDIA_STATES)


class MediaPlayerConverter(Converter):
    __slots__ = ("volume_range", "volume_step")
    platform = Platform.MEDIA_PLAYER

    def __init__(self, ent: EntityDesc, spec: DeviceSpec) -> None:
        super().__init__(ent, spec)
        vol = self.prop("volume")
        self.volume_range = (vol.value_range.min, vol.value_range.max) if vol and vol.value_range else (0, 100)
        raw_step = vol.value_range.step if vol and vol.value_range else None
        self.volume_step = raw_step if (raw_step and math.isfinite(raw_step) and raw_step > 0) else 1

    def decode(self, values: Values) -> dict[str, Any]:
        desc = describe(self.prop("playing_state"), self.raw(values, "playing_state"))
        state = _media_state_from_text(desc) if desc else None
        vol = safe_float(self.raw(values, "volume"))
        level = None
        if vol is not None:
            level = round(scale(vol, self.volume_range, (0.0, 1.0)), 4)
        mute = self.raw(values, "mute")
        return {"state": state, "volume_level": level, "is_muted": safe_bool(mute)}

    def set_volume(self, level: float) -> list[Command]:
        lv = safe_float(level)
        if lv is None:
            return []
        level = min(1.0, max(0.0, lv))
        raw = scale(level, (0.0, 1.0), self.volume_range)
        raw = clamp_step(raw, self.volume_range[0], self.volume_range[1], self.volume_step)
        return self.write("volume", int(raw) if float(raw).is_integer() else raw)

    def mute(self, muted: bool) -> list[Command]:
        return self.write("mute", bool(muted))

    def play(self) -> list[Command]:
        return self.call("play")

    def pause(self) -> list[Command]:
        return self.call("pause")

    def next_track(self) -> list[Command]:
        return self.call("next")

    def previous_track(self) -> list[Command]:
        return self.call("previous")

    def turn_on(self) -> list[Command]:
        return self.call("power_on")

    def turn_off(self) -> list[Command]:
        return self.call("power_off")


# ------------------------------------------------------------------- humidifier


class HumidifierConverter(Converter):
    """Humidifiers and dehumidifiers, with ``target_humidity_ratio`` for odd scales."""

    __slots__ = ("max_humidity", "min_humidity", "modes", "ratio", "raw_range")
    platform = Platform.HUMIDIFIER

    def __init__(self, ent: EntityDesc, spec: DeviceSpec) -> None:
        super().__init__(ent, spec)
        r = ent.options.get("target_humidity_ratio")
        self.ratio = (
            float(r)
            if isinstance(r, (int, float)) and not isinstance(r, bool) and math.isfinite(r) and r > 0
            else 1.0
        )
        rng = ent.options.get("humidity_range")
        self.raw_range = (rng[0], rng[1]) if rng else (0, 100)
        self.min_humidity = round(self.raw_range[0] * self.ratio)
        self.max_humidity = round(self.raw_range[1] * self.ratio)
        mode = self.prop("mode")
        self.modes = [i.description for i in mode.value_list] if mode and mode.value_list else []

    def decode(self, values: Values) -> dict[str, Any]:
        tgt = safe_float(self.raw(values, "target_humidity"))
        scaled_tgt = tgt * self.ratio if (tgt is not None and math.isfinite(self.ratio)) else None
        on = self.raw(values, "on")
        return {
            "is_on": safe_bool(on),
            "target_humidity": round(scaled_tgt) if (scaled_tgt is not None and math.isfinite(scaled_tgt)) else None,
            "current_humidity": safe_float(self.raw(values, "current_humidity")),
            "mode": describe(self.prop("mode"), self.raw(values, "mode")),
        }

    def set_humidity(self, humidity: int) -> list[Command]:
        hf = safe_float(humidity)
        if hf is None:
            return []
        humidity = int(min(self.max_humidity, max(self.min_humidity, round(hf))))
        raw: float = round(humidity / self.ratio) if (self.ratio and math.isfinite(self.ratio)) else humidity
        prop = self.prop("target_humidity")
        if prop and prop.value_range and prop.value_range.step:
            raw = clamp_step(raw, prop.value_range.min, prop.value_range.max, prop.value_range.step)
        return self.write("target_humidity", int(raw))

    def set_mode(self, mode: str) -> list[Command]:
        val = list_find(self.prop("mode"), mode)
        return self.write("mode", val) if val is not None else []

    def turn_on(self) -> list[Command]:
        return self.write("on", True)

    def turn_off(self) -> list[Command]:
        return self.write("on", False)


# ------------------------------------------------------------------- registry


_CONVERTERS: dict[Platform, type[Converter]] = {
    Platform.CLIMATE: ClimateConverter,
    Platform.FAN: FanConverter,
    Platform.COVER: CoverConverter,
    Platform.VACUUM: VacuumConverter,
    Platform.MEDIA_PLAYER: MediaPlayerConverter,
    Platform.HUMIDIFIER: HumidifierConverter,
}


def converter_for(ent: EntityDesc, spec: DeviceSpec) -> Converter | None:
    """The converter for a primary entity, or ``None`` for platforms that map 1:1."""
    cls = _CONVERTERS.get(ent.platform)
    return cls(ent, spec) if cls and ent.primary else None


# ------------------------------------------------------------------- water purifier


@dataclass(slots=True)
class PurifierSummary:
    status: str | None = None
    fault: str | None = None
    tds_in: float | None = None
    tds_out: float | None = None
    filters: dict[str, float] = field(default_factory=dict)  # filter name -> life percent / hours


def water_purifier_summary(spec: DeviceSpec, values: Values) -> PurifierSummary:
    """Status, fault, TDS in/out and filter life of a water purifier, from raw values."""
    out = PurifierSummary()
    for svc in spec.services.values():
        for p in svc.properties.values():
            v = values.get((p.siid, p.piid))
            if v is None:
                continue
            n = fmt(p.name)
            if svc.name in ("water-purifier", "tds-sensor") or n.startswith("tds") or n in ("status", "fault"):
                if n == "status" and svc.name == "water-purifier":
                    out.status = describe(p, v) or str(v)
                elif n == "fault":
                    out.fault = describe(p, v) or str(v)
                elif n == "tds_in":
                    out.tds_in = safe_float(v)
                elif n == "tds_out":
                    out.tds_out = safe_float(v)
            if (
                (svc.name in ("filter", "filter-life") or "filter" in n)
                and (n.startswith("filter_life") or n.endswith("life_level") or n == "filter_left_time")
                and isinstance(v, (int, float))
                and not isinstance(v, bool)
            ):
                out.filters[f"{svc.name}-{svc.siid}.{n}"] = float(v)
    return out


# ------------------------------------------------------------------- camera basics


@dataclass(slots=True)
class CameraInfo:
    """What a camera / video doorbell spec offers. Streaming is out of scope here."""

    siid: int
    switch: PropRef | None = None            # camera-control.on
    image_rollover: PropRef | None = None
    night_shot: PropRef | None = None
    motion_detection: PropRef | None = None
    wdr_mode: PropRef | None = None
    full_color: PropRef | None = None
    recording_mode: PropRef | None = None
    battery: PropRef | None = None
    actions: dict[str, ActionRef] = field(default_factory=dict)  # e.g. start-p2p, snapshot


_CAMERA_PROPS = {
    "switch": ("on",),
    "image_rollover": ("image-rollover",),
    "night_shot": ("night-shot",),
    "motion_detection": ("motion-detection",),
    "wdr_mode": ("wdr-mode",),
    "full_color": ("glimmer-full-color",),
    "recording_mode": ("recording-mode",),
}


def camera_info(spec: DeviceSpec) -> CameraInfo | None:
    """Basic camera description, or ``None`` when the spec has no camera service."""
    svc = next(iter(spec.services_named("camera-control") or spec.services_named("video-doorbell")), None)
    if svc is None:
        return None
    info = CameraInfo(siid=svc.siid)
    for field_name, names in _CAMERA_PROPS.items():
        for n in names:
            p = svc.prop(n)
            if p is not None:
                setattr(info, field_name, PropRef(p.siid, p.piid))
                break
    for b in spec.services_named("battery"):
        p = b.prop("battery-level")
        if p is not None:
            info.battery = PropRef(p.siid, p.piid)
    for a in svc.actions.values():
        info.actions[a.name] = ActionRef(a.siid, a.aiid)
    return info
