"""Value coercion and validation against a MIoT spec property."""
from __future__ import annotations

import math
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from unihome.core.spec import INT_FORMATS, SpecAction, SpecProperty

if TYPE_CHECKING:
    from unihome.core.spec import DeviceSpec

_INT_BOUNDS: dict[str, tuple[int, int]] = {
    "uint8": (0, 2**8 - 1),
    "uint16": (0, 2**16 - 1),
    "uint32": (0, 2**32 - 1),
    "uint64": (0, 2**64 - 1),
    "int8": (-(2**7), 2**7 - 1),
    "int16": (-(2**15), 2**15 - 1),
    "int32": (-(2**31), 2**31 - 1),
    "int64": (-(2**63), 2**63 - 1),
}

_TRUE = {"true", "on", "yes", "1", "open"}
_FALSE = {"false", "off", "no", "0", "close", "closed"}


class SpecValueError(ValueError):
    """Value does not fit the spec property."""


def _where(prop: SpecProperty) -> str:
    return f"{prop.siid}.{prop.piid} ({prop.name})"


def _to_bool(prop: SpecProperty, v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v)
    if isinstance(v, str):
        low = v.strip().lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
    raise SpecValueError(f"{_where(prop)}: not a bool: {v!r}")


def _to_number(prop: SpecProperty, v: Any) -> float:
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        try:
            f = float(v)
        except OverflowError:
            raise SpecValueError(f"{_where(prop)}: overflow: {v!r}") from None
    elif isinstance(v, str):
        try:
            f = float(v.strip())
        except ValueError:
            raise SpecValueError(f"{_where(prop)}: not a number: {v!r}") from None
    else:
        raise SpecValueError(f"{_where(prop)}: not a number: {v!r}")
    if not math.isfinite(f):
        raise SpecValueError(f"{_where(prop)}: not finite: {v!r}")
    return f


def _from_list(prop: SpecProperty, v: Any) -> Any:
    values = [i.value for i in prop.value_list]
    if isinstance(v, str):
        is_num = _numeric_str(v)
        try_desc = not is_num
        if is_num and prop.format in INT_FORMATS:
            try:
                f = float(v.strip())
                try_desc = not math.isfinite(f) or f != int(f) or int(f) not in values
            except ValueError:
                try_desc = True
        elif is_num:
            try_desc = v not in values
        if try_desc:
            try:
                return prop.list_value(v)
            except KeyError:
                if not is_num:
                    raise SpecValueError(
                        f"{_where(prop)}: {v!r} not in value-list "
                        f"{[i.description for i in prop.value_list]}"
                    ) from None
    if prop.format in INT_FORMATS:
        f = _to_number(prop, v)
        if f != int(f):
            raise SpecValueError(f"{_where(prop)}: not an integer: {v!r}")
        cand: Any = int(f)
    else:
        cand = v if (prop.format != "string" or isinstance(v, str)) else str(v)
    if cand not in values:
        raise SpecValueError(f"{_where(prop)}: {v!r} not in value-list {values}")
    return cand


def accepts(parse: Callable[[Any], Any], value: Any) -> bool:
    """True when ``parse(value)`` returns, False when it raises ``ValueError`` (other errors
    propagate)."""
    try:
        parse(value)
    except ValueError:
        return False
    return True


def _numeric_str(s: str) -> bool:
    return accepts(float, s)


def coerce_value(prop: SpecProperty, value: Any, *, clamp: bool = False) -> Any:
    """Return ``value`` converted to the property's wire type.

    * bool: accepts bool, 0/1 and on/off/true/false strings.
    * integer formats: accepts int, integral float, numeric string; checks the
      format bounds, value-range and step (aligned to range min).
    * float: checks value-range; snaps to step when the step is set.
    * value-list: accepts a value or a description ("Auto" -> 0).
    * string: str() of anything except None.

    ``clamp=True`` clamps to the value-range and rounds to the nearest step
    instead of raising.
    """
    if value is None:
        raise SpecValueError(f"{_where(prop)}: value is None")
    fmt = prop.format
    if fmt == "bool":
        return _to_bool(prop, value)
    if prop.value_list:
        return _from_list(prop, value)
    if fmt in INT_FORMATS or fmt == "float":
        f = _to_number(prop, value)
        rng = prop.value_range
        if rng is not None:
            if f < rng.min or f > rng.max:
                if not clamp:
                    raise SpecValueError(
                        f"{_where(prop)}: {value!r} outside [{rng.min:g}, {rng.max:g}]"
                    )
                f = min(max(f, rng.min), rng.max)
            if rng.step and rng.step > 0:
                n = (f - rng.min) / rng.step
                if abs(n - round(n)) > 1e-6:
                    if not clamp and fmt != "float":
                        raise SpecValueError(
                            f"{_where(prop)}: {value!r} not on step {rng.step:g} from {rng.min:g}"
                        )
                    f = rng.min + round(n) * rng.step
                    f = min(max(f, rng.min), rng.max)
                elif fmt == "float":
                    f = rng.min + round(n) * rng.step
        if fmt == "float":
            return round(f, 6)
        if f != int(f):
            if not clamp:
                raise SpecValueError(f"{_where(prop)}: not an integer: {value!r}")
            f = round(f)
        i = int(f)
        lo, hi = _INT_BOUNDS[fmt]
        if i < lo or i > hi:
            if not clamp:
                raise SpecValueError(f"{_where(prop)}: {value!r} outside {fmt}")
            i = min(max(i, lo), hi)
        return i
    if fmt == "string":
        return value if isinstance(value, str) else str(value)
    # hex / tlv8 / unknown formats: pass through untouched
    return value


def check_writable(prop: SpecProperty) -> None:
    if not prop.writable:
        raise SpecValueError(f"{_where(prop)}: not writable")


def check_readable(prop: SpecProperty) -> None:
    if not prop.readable:
        raise SpecValueError(f"{_where(prop)}: not readable")


def coerce_action_params(
    spec: DeviceSpec, action: SpecAction, params: tuple[Any, ...] | list[Any], *, clamp: bool = False
) -> tuple[Any, ...]:
    """Validate positional action input against the action's ``in`` piids."""
    params = tuple(params)
    if len(params) != len(action.in_):
        raise SpecValueError(
            f"action {action.siid}.{action.aiid} ({action.name}) takes "
            f"{len(action.in_)} params, got {len(params)}"
        )
    return tuple(
        coerce_value(prop, v, clamp=clamp) if (prop := spec.prop(action.siid, piid)) else v
        for piid, v in zip(action.in_, params, strict=True)
    )


def decode_value(prop: SpecProperty, value: Any) -> Any:
    """Lenient decode of a value received from a device (never raises)."""
    out = _decode(prop, value)
    t = getattr(prop, "transform", None)
    if t:
        from unihome.core.customizes.spec_patch import apply_transform

        return apply_transform(t, out)
    return out


def safe_float(v: Any) -> float | None:
    """Convert *v* to a finite float, returning ``None`` for bools or invalid values."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        try:
            f = float(v)
        except OverflowError:
            return None
        return f if math.isfinite(f) else None
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            return None
        return f if math.isfinite(f) else None
    return None


def safe_bool(v: Any) -> bool | None:
    """Convert *v* to a bool, handling numeric 0/1 and common on/off/true/false strings."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        try:
            f = float(v)
        except OverflowError:
            return None
        if not math.isfinite(f):
            return None
        return f != 0.0
    if isinstance(v, str):
        low = v.strip().lower()
        if low in _TRUE:
            return True
        if low in _FALSE or low in ("", "disabled", "disable"):
            return False
        return None
    return bool(v)


def _decode(prop: SpecProperty, value: Any) -> Any:
    try:
        if prop.format == "bool":
            return _to_bool(prop, value)
        if prop.format in INT_FORMATS:
            f = _to_number(prop, value)
            return int(f) if f == int(f) else f
        if prop.format == "float":
            return _to_number(prop, value)
    except SpecValueError:
        return value
    return value
