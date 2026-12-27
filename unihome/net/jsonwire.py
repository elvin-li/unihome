"""JSON as it travels on the wire: compact encoding and forgiving object decoding.

``dumps_compact`` writes no spaces (what devices, hubs and the cloud expect).
``loads_object`` turns bytes, text or an already decoded dict into a dict, and
returns ``default`` for anything that is not a JSON object.
``loads`` is ``json.loads`` that reports pathologically nested input as a
``ValueError`` (the stdlib raises ``RecursionError`` for it).
"""
from __future__ import annotations

from collections.abc import Mapping
import json
import math
from typing import Any, TypeVar

from unihome.core.native import get_native_core

try:
    import meteorjson as _orjson
except ImportError:
    try:
        import orjson as _orjson  # type: ignore[no-redef]
    except ImportError:  # pragma: no cover - optional speedup
        _orjson = None  # type: ignore[assignment]

_NATIVE = get_native_core()
_NATIVE_DUMPS_STR = getattr(_NATIVE, "json_dumps_compact_opt", None)
_NATIVE_DUMPS_BYTES = getattr(_NATIVE, "json_dumps_bytes_opt", None)
_NATIVE_LOADS_ANY = getattr(_NATIVE, "json_loads_any", None)
_NATIVE_LOADS_OBJ = getattr(_NATIVE, "json_loads_object_opt", None)

_D = TypeVar("_D")
_SEP = (",", ":")
_COMPACT_ENC = json.JSONEncoder(separators=_SEP)
_COMPACT_ENC_NO_NAN = json.JSONEncoder(separators=_SEP, allow_nan=False)


def _has_nonfinite(obj: Any) -> bool:
    """Return ``True`` when *obj* contains any NaN or infinite float."""
    stack = [obj]
    while stack:
        cur = stack.pop()
        t = type(cur)
        if t is float or isinstance(cur, float):
            if not math.isfinite(cur):
                return True
        elif t is dict or isinstance(cur, dict):
            for k, v in cur.items():
                if (type(k) is float or isinstance(k, float)) and not math.isfinite(k):
                    return True
                vt = type(v)
                if vt is float or isinstance(v, float):
                    if not math.isfinite(v):
                        return True
                elif vt is dict or vt is list or vt is tuple or isinstance(v, (dict, list, tuple)):
                    stack.append(v)
        elif t is list or t is tuple or isinstance(cur, (list, tuple)):
            for item in cur:
                it = type(item)
                if it is float or isinstance(item, float):
                    if not math.isfinite(item):
                        return True
                elif it is dict or it is list or it is tuple or isinstance(item, (dict, list, tuple)):
                    stack.append(item)
    return False


def _check_finite(obj: Any) -> None:
    """Raise ``ValueError`` when *obj* contains NaN or infinite floats (matching ``allow_nan=False``)."""
    if _has_nonfinite(obj):
        raise ValueError("Out of range float values are not JSON compliant")


_ORJSON_SUPPORTED_KWS = frozenset({"ensure_ascii", "allow_nan", "sort_keys", "default"})
_NATIVE_SUPPORTED_KWS = frozenset({"ensure_ascii", "allow_nan"})


def _orjson_bytes(obj: Any, kw: dict[str, Any]) -> bytes | None:
    """Return orjson bytes when options preserve stdlib ``json.dumps`` semantics."""
    if _orjson is None:
        return None
    if kw:
        for key in kw:
            if key not in _ORJSON_SUPPORTED_KWS:
                return None
    opt = _orjson.OPT_SORT_KEYS if kw.get("sort_keys") is True else 0
    require_ascii = kw.get("ensure_ascii", True) is not False
    allow_nan = bool(kw.get("allow_nan", True))
    if not allow_nan:
        _check_finite(obj)
    default_fn = kw.get("default")
    if default_fn is not None and not callable(default_fn):
        return None
    try:
        if default_fn is not None:
            raw = _orjson.dumps(obj, default=default_fn, option=opt) if opt else _orjson.dumps(obj, default=default_fn)
        else:
            raw = _orjson.dumps(obj, option=opt) if opt else _orjson.dumps(obj)
    except TypeError:
        return None
    if allow_nan and b"null" in raw and _has_nonfinite(obj):
        return None
    if require_ascii and not raw.isascii():
        return None
    return raw


def dumps_compact(obj: Any, **kw: Any) -> str:
    if (fast := _orjson_bytes(obj, kw)) is not None:
        return fast.decode("utf-8")
    if _NATIVE_DUMPS_STR is not None and (not kw or kw.keys() <= _NATIVE_SUPPORTED_KWS):
        allow_nan = bool(kw.get("allow_nan", True))
        ensure_ascii = kw.get("ensure_ascii", True) is not False
        out = _NATIVE_DUMPS_STR(obj, allow_nan, ensure_ascii)
        if out is not None:
            return out
    if not kw:
        return _COMPACT_ENC.encode(obj)
    if len(kw) == 1 and kw.get("allow_nan") is False:
        return _COMPACT_ENC_NO_NAN.encode(obj)
    return json.dumps(obj, separators=_SEP, **kw)


def dumps_bytes(obj: Any, **kw: Any) -> bytes:
    if (fast := _orjson_bytes(obj, kw)) is not None:
        return fast
    if _NATIVE_DUMPS_BYTES is not None and (not kw or kw.keys() <= _NATIVE_SUPPORTED_KWS):
        allow_nan = bool(kw.get("allow_nan", True))
        ensure_ascii = kw.get("ensure_ascii", True) is not False
        out = _NATIVE_DUMPS_BYTES(obj, allow_nan, ensure_ascii)
        if out is not None:
            return out
    return dumps_compact(obj, **kw).encode("utf-8")


def _stdlib_loads(text: str) -> Any:
    try:
        return json.loads(text)
    except RecursionError:
        raise ValueError("JSON nested too deep") from None


def _has_nonfinite_token(raw: str | bytes | bytearray) -> bool:
    if isinstance(raw, (bytes, bytearray)):
        return b"NaN" in raw or b"Infinity" in raw
    return "NaN" in raw or "Infinity" in raw


def loads(text: str | bytes | bytearray) -> Any:
    """``json.loads`` whose only failure for bad text is ``ValueError``."""
    if isinstance(text, (str, bytes, bytearray)):
        if _orjson is not None:
            try:
                return _orjson.loads(text)
            except ValueError:
                if not _has_nonfinite_token(text):
                    raise
        elif _NATIVE_LOADS_ANY is not None:
            try:
                return _NATIVE_LOADS_ANY(text)
            except ValueError:
                if not _has_nonfinite_token(text):
                    raise
    if isinstance(text, (bytes, bytearray)):
        text = text.decode("utf-8")
    return _stdlib_loads(text)


def loads_object(payload: Any, default: _D = None, *, lossy: bool = True) -> dict[str, Any] | _D:
    """Decode a JSON object.

    ``lossy`` decodes bytes with replacement characters (a broken byte still
    parses); without it, invalid UTF-8 gives ``default``. A dict is returned as is.
    """
    if type(payload) is dict or isinstance(payload, dict):
        return payload
    try:
        if isinstance(payload, (bytes, bytearray)):
            if _orjson is not None:
                try:
                    obj = _orjson.loads(payload)
                    return obj if isinstance(obj, dict) else default
                except ValueError:
                    if not lossy and not _has_nonfinite_token(payload):
                        return default
            elif _NATIVE_LOADS_OBJ is not None:
                try:
                    obj = _NATIVE_LOADS_OBJ(payload, bool(lossy))
                    return obj if obj is not None else default
                except ValueError:
                    if not _has_nonfinite_token(payload):
                        return default
            obj = _stdlib_loads(payload.decode("utf-8", "replace" if lossy else "strict"))
        elif isinstance(payload, str):
            if not lossy and _orjson is not None:
                try:
                    obj = _orjson.loads(payload)
                    return obj if isinstance(obj, dict) else default
                except ValueError:
                    if not _has_nonfinite_token(payload):
                        return default
                    obj = _stdlib_loads(payload)
            elif _orjson is None and _NATIVE_LOADS_OBJ is not None:
                try:
                    obj = _NATIVE_LOADS_OBJ(payload, bool(lossy))
                    return obj if obj is not None else default
                except ValueError:
                    if not _has_nonfinite_token(payload):
                        return default
                    obj = _stdlib_loads(payload)
            else:
                obj = loads(payload)
        else:
            obj = loads(payload)
    except (TypeError, ValueError):   # JSONDecodeError and UnicodeDecodeError are ValueErrors
        return default
    return obj if isinstance(obj, dict) else default


def clone_json(value: Any) -> Any:
    """Clone nested JSON containers (dict/Mapping/list) without ``copy.deepcopy`` overhead."""
    if isinstance(value, Mapping):
        return {k: clone_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clone_json(v) for v in value]
    return value
