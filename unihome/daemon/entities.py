"""Entity description used for Home Assistant MQTT discovery.

``unihome.core.entities`` handles the MIoT-spec to entity mapping; the daemon uses
this neutral description, and ``coerce_entity`` accepts either an :class:`EntitySpec`
or a plain ``dict`` with matching field names.
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from unihome.core.types import ActionCall, PropKey
from unihome.net.jsonwire import dumps_compact

COMPONENTS = ("sensor", "binary_sensor", "switch", "light", "number", "select", "button")
_OBJ_RE = re.compile(r"[^a-z0-9_]+")
_EMPTY_MAP: Mapping[Any, Any] = MappingProxyType({})


class EntityError(ValueError):
    pass


@dataclass(slots=True)
class EntitySpec:
    component: str                         # one of COMPONENTS
    object_id: str                         # unique within the device
    name: str = ""
    siid: int | None = None                # state property (read)
    piid: int | None = None
    cmd_siid: int | None = None            # command property; defaults to the state one
    cmd_piid: int | None = None
    aiid: int | None = None                # button: action to call
    action_params: tuple[Any, ...] = ()
    device_class: str | None = None
    unit: str | None = None
    state_class: str | None = None
    entity_category: str | None = None
    icon: str | None = None
    min: float | None = None
    max: float | None = None
    step: float | None = None
    options: Mapping[Any, str] = field(default_factory=lambda: _EMPTY_MAP)  # select: device value -> label
    # light extras (all optional): brightness property and color temperature (kelvin)
    bright_siid: int | None = None
    bright_piid: int | None = None
    bright_max: int = 100
    ct_siid: int | None = None
    ct_piid: int | None = None
    ct_min: int = 2700
    ct_max: int = 6500
    on_value: Any = True                   # device value meaning "on" (switch/light/binary_sensor)
    off_value: Any = False

    def state_key(self, did: str) -> PropKey | None:
        return None if self.siid is None or self.piid is None else PropKey(did, self.siid, self.piid)

    def command_key(self, did: str) -> PropKey | None:
        s = self.cmd_siid if self.cmd_siid is not None else self.siid
        p = self.cmd_piid if self.cmd_piid is not None else self.piid
        return None if s is None or p is None else PropKey(did, s, p)

    def action_call(self, did: str) -> ActionCall | None:
        if self.aiid is None or self.siid is None:
            return None
        return ActionCall(did, self.siid, self.aiid, tuple(self.action_params))

    def bright_key(self, did: str) -> PropKey | None:
        if self.bright_siid is None or self.bright_piid is None:
            return None
        return PropKey(did, self.bright_siid, self.bright_piid)

    def ct_key(self, did: str) -> PropKey | None:
        if self.ct_siid is None or self.ct_piid is None:
            return None
        return PropKey(did, self.ct_siid, self.ct_piid)

    def watched_keys(self, did: str) -> list[PropKey]:
        keys = [self.state_key(did), self.bright_key(did), self.ct_key(did)]
        return [k for k in keys if k is not None]


_FIELDS = frozenset(EntitySpec.__dataclass_fields__)


def coerce_entity(obj: Any) -> EntitySpec:
    """Accept an EntitySpec or a mapping of its fields and validate it."""
    if isinstance(obj, EntitySpec):
        spec = obj
    elif isinstance(obj, Mapping):
        unknown = set(obj) - _FIELDS
        if unknown:
            raise EntityError(f"unknown entity field(s): {', '.join(sorted(map(str, unknown)))}")
        data = dict(obj)
        opts_raw = data.get("options")
        if opts_raw is not None:
            items = opts_raw.items() if isinstance(opts_raw, Mapping) else dict(opts_raw).items()
            data["options"] = {opt_key(k): str(v) for k, v in items}
        if "action_params" in data:
            data["action_params"] = tuple(data["action_params"] or ())
        try:
            spec = EntitySpec(**data)
        except TypeError as exc:
            raise EntityError(str(exc)) from None
    else:
        raise EntityError(f"cannot build an entity from {type(obj).__name__}")
    if spec.component not in COMPONENTS:
        raise EntityError(f"unsupported component {spec.component!r}")
    spec.object_id = norm_object_id(spec.object_id)
    if spec.component == "button":
        if spec.aiid is None or spec.siid is None:
            raise EntityError("button needs siid and aiid")
    elif spec.siid is None or spec.piid is None:
        raise EntityError(f"{spec.component} needs siid and piid")
    if spec.component == "select" and not spec.options:
        raise EntityError("select needs options")
    return spec


def norm_object_id(raw: Any) -> str:
    obj_id = _OBJ_RE.sub("_", str(raw).lower()).strip("_")
    if not obj_id:
        raise EntityError("object_id is required")
    return obj_id


def opt_key(k: Any) -> Any:
    if isinstance(k, str):
        try:
            return int(k)
        except ValueError:
            return k
    return k


def lookup_option(options: Mapping[Any, str], raw: Any) -> str | None:
    """Resolve a raw device value against an option mapping, avoiding bool/int collisions."""
    if raw is None or not options:
        return None
    if not isinstance(raw, bool):
        val = options.get(raw)
        if val is not None:
            return val
    for k, v in options.items():
        if type(k) is type(raw) and k == raw:
            return v
    if isinstance(raw, str):
        key = opt_key(raw)
        if key is not raw:
            val = options.get(key)
            if val is not None:
                return val
    elif not isinstance(raw, bool):
        return options.get(str(raw))
    return None


# ---- payload conversion ---------------------------------------------------

def encode_state(spec: EntitySpec, value: Any) -> str:
    """Encode a device property value into MQTT state payload text."""
    if spec.component in ("switch", "light", "binary_sensor"):
        return "ON" if _is_on(spec, value) else "OFF"
    if spec.component == "select":
        found = lookup_option(spec.options, value)
        return str(value) if found is None else found
    if spec.component == "sensor" and spec.options:
        found = lookup_option(spec.options, value)
        if found is not None:
            return found
    return encode_plain(value)


def encode_plain(value: Any) -> str:
    if type(value) is str:
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    if isinstance(value, (dict, list, tuple)):
        return dumps_compact(value)
    return str(value)


def _is_on(spec: EntitySpec, value: Any) -> bool:
    if value == spec.on_value:
        return True
    if isinstance(value, str):
        return value.lower() in ("on", "true", "1")
    return False


def decode_command(spec: EntitySpec, payload: str) -> Any:
    """MQTT command payload text -> device value. Raises EntityError when invalid."""
    text = payload.strip()
    if spec.component in ("switch", "light"):
        low = text.lower()
        if low in ("on", "true", "1"):
            return spec.on_value
        if low in ("off", "false", "0"):
            return spec.off_value
        raise EntityError(f"bad on/off payload {text!r}")
    if spec.component == "number":
        try:
            num = float(text)
        except ValueError:
            raise EntityError(f"bad number {text!r}") from None
        if not math.isfinite(num):
            raise EntityError("number is not finite")
        if spec.min is not None and num < spec.min or spec.max is not None and num > spec.max:
            raise EntityError(f"number {text} outside {spec.min}..{spec.max}")
        return int(num) if num.is_integer() else num
    if spec.component == "select":
        for dev_value, label in spec.options.items():
            if label == text:
                return dev_value
        raise EntityError(f"unknown option {text!r}")
    raise EntityError(f"{spec.component} is not writable")


def decode_int(payload: str, lo: int, hi: int) -> int:
    try:
        num = float(payload.strip())
    except ValueError:
        raise EntityError(f"bad integer {payload!r}") from None
    if not math.isfinite(num):
        raise EntityError(f"bad integer {payload!r}")
    try:
        v = int(num)
    except (ValueError, OverflowError):
        raise EntityError(f"bad integer {payload!r}") from None
    if not lo <= v <= hi:
        raise EntityError(f"value {v} outside {lo}..{hi}")
    return v


WRITABLE = ("switch", "light", "number", "select")
