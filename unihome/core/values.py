"""Value coercion and validation against a MIoT spec property."""
from __future__ import annotations

import math
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from unihome.core.native import get_native_core
from unihome.core.spec import INT_FORMATS, SpecAction, SpecProperty

if TYPE_CHECKING:
    from unihome.core.spec import DeviceSpec

_NATIVE = get_native_core()
_NATIVE_PARSE_BOOL = getattr(_NATIVE, "parse_miot_bool_str", None)
_NATIVE_COERCE_NUM = getattr(_NATIVE, "coerce_miot_number", None)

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

_TRUE = frozenset({"true", "on", "yes", "1", "open"})
_FALSE = frozenset({"false", "off", "no", "0", "close", "closed"})
_SAFE_FALSE = _FALSE | frozenset({"", "disabled", "disable"})
_NUM_HEAD_CHARS = frozenset("+-.0123456789iInN")
_apply_transform_fn: Callable[[Any, Any], Any] | None = None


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
        if _NATIVE_PARSE_BOOL is not None:
            res = _NATIVE_PARSE_BOOL(v, False)
            if res is not None:
                return bool(res)
        else:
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
    vl = prop.value_list
    _, vals_set, _, _ = prop._get_list_cache()
    if isinstance(v, str):
        s = v.strip()
        is_num = False
        parsed_f: float | None = None
        if s and s[0] in _NUM_HEAD_CHARS:
            try:
                parsed_f = float(s)
                is_num = True
            except ValueError:
                is_num = False
        try_desc = not is_num
        if is_num and prop.format in INT_FORMATS:
            assert parsed_f is not None
            if not math.isfinite(parsed_f):
                try_desc = True
            else:
                iv = int(parsed_f)
                try_desc = parsed_f != iv or iv not in vals_set
        elif is_num:
            try_desc = v not in vals_set
        if try_desc:
            try:
                return prop.list_value(v)
            except KeyError:
                if not is_num:
                    raise SpecValueError(
                        f"{_where(prop)}: {v!r} not in value-list "
                        f"{[i.description for i in vl]}"
                    ) from None
    if prop.format in INT_FORMATS:
        if isinstance(v, bool):
            raise SpecValueError(f"{_where(prop)}: not an integer: {v!r}")
        if type(v) is int:
            cand: Any = v
        else:
            f = _to_number(prop, v)
            iv = int(f)
            if f != iv:
                raise SpecValueError(f"{_where(prop)}: not an integer: {v!r}")
            cand = iv
    else:
        cand = v if (prop.format != "string" or isinstance(v, str)) else str(v)
    try:
        in_vals = cand in vals_set
    except TypeError:
        in_vals = any(i.value == cand for i in vl)
    if not in_vals:
        raise SpecValueError(f"{_where(prop)}: {v!r} not in value-list {[i.value for i in vl]}")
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
    """Return ``value`` converted to the property's wire type."""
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
        is_flt = fmt == "float"
        if _NATIVE_COERCE_NUM is not None:
            rng_tup = (
                (float(rng.min), float(rng.max), float(rng.step or 0.0))
                if rng is not None
                else None
            )
            try:
                f = float(_NATIVE_COERCE_NUM(f, rng_tup, is_flt, clamp))
            except ValueError as err:
                reason = str(err)
                if reason == "range" and rng is not None:
                    raise SpecValueError(
                        f"{_where(prop)}: {value!r} outside [{rng.min:g}, {rng.max:g}]"
                    ) from None
                if reason == "step" and rng is not None:
                    raise SpecValueError(
                        f"{_where(prop)}: {value!r} not on step {rng.step:g} from {rng.min:g}"
                    ) from None
                raise SpecValueError(f"{_where(prop)}: not an integer: {value!r}") from None
            if is_flt:
                return f
        else:
            if rng is not None:
                if f < rng.min or f > rng.max:
                    if not clamp:
                        raise SpecValueError(
                            f"{_where(prop)}: {value!r} outside [{rng.min:g}, {rng.max:g}]"
                        )
                    f = min(max(f, rng.min), rng.max)
                if rng.step and math.isfinite(rng.step) and rng.step > 0:
                    n = (f - rng.min) / rng.step
                    if math.isfinite(n):
                        if abs(n - round(n)) > 1e-6:
                            if not clamp and not is_flt:
                                raise SpecValueError(
                                    f"{_where(prop)}: {value!r} not on step {rng.step:g} from {rng.min:g}"
                                )
                            f = rng.min + round(n) * rng.step
                            f = min(max(f, rng.min), rng.max)
                        elif is_flt:
                            f = rng.min + round(n) * rng.step
            if is_flt:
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
    global _apply_transform_fn
    out = _decode(prop, value)
    t = getattr(prop, "transform", None)
    if t:
        fn = _apply_transform_fn
        if fn is None:
            from unihome.core.customizes.spec_patch import apply_transform as fn

            _apply_transform_fn = fn
        return fn(t, out)
    return out


def _parse_finite_str(raw: str) -> float | None:
    s = raw.strip()
    if not s or s[0] not in _NUM_HEAD_CHARS:
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def finite_number(v: Any) -> float | None:
    """Return finite ``float(v)`` for non-bool ``int``/``float``, else ``None``."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        try:
            f = float(v)
        except OverflowError:
            return None
        return f if math.isfinite(f) else None
    return None


def safe_float(v: Any, default: float | None = None) -> float | None:
    """Convert *v* to a finite float, returning *default* for bools or invalid values."""
    if v is None or isinstance(v, bool):
        return default
    if isinstance(v, (int, float)):
        f = finite_number(v)
        return default if f is None else f
    if isinstance(v, str):
        f = _parse_finite_str(v)
        return default if f is None else f
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return default
    return f if math.isfinite(f) else default


def safe_int(v: Any, default: int | None = None) -> int | None:
    """Convert *v* to a finite integer, returning *default* for bools or invalid values."""
    f = safe_float(v)
    return default if f is None else int(round(f))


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
        if _NATIVE_PARSE_BOOL is not None:
            return _NATIVE_PARSE_BOOL(v, True)
        low = v.strip().lower()
        if low in _TRUE:
            return True
        if low in _SAFE_FALSE:
            return False
        return None
    return bool(v)


def _decode(prop: SpecProperty, value: Any) -> Any:
    fmt = prop.format
    if fmt == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        if isinstance(value, str):
            if _NATIVE_PARSE_BOOL is not None:
                res = _NATIVE_PARSE_BOOL(value, False)
                if res is not None:
                    return bool(res)
                return value
            low = value.strip().lower()
            if low in _TRUE:
                return True
            if low in _FALSE:
                return False
        return value
    if fmt in INT_FORMATS:
        if type(value) is int:
            return value
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, float):
            if math.isfinite(value):
                iv = int(value)
                return iv if value == iv else value
            return value
        if isinstance(value, str):
            f = _parse_finite_str(value)
            if f is not None:
                iv = int(f)
                return iv if f == iv else f
        return value
    if fmt == "float":
        if type(value) is float:
            return value
        if isinstance(value, (int, bool)):
            try:
                f = float(value)
                return f if math.isfinite(f) else value
            except OverflowError:
                return value
        if isinstance(value, str):
            f = _parse_finite_str(value)
            return value if f is None else f
        return value
    return value
