"""JSON as it travels on the wire: compact encoding and forgiving object decoding.

``dumps_compact`` writes no spaces (what devices, hubs and the cloud expect).
``loads_object`` turns bytes, text or an already decoded dict into a dict, and
returns ``default`` for anything that is not a JSON object.
``loads`` is ``json.loads`` that reports pathologically nested input as a
``ValueError`` (the stdlib raises ``RecursionError`` for it).
"""
from __future__ import annotations

import json
from typing import Any, TypeVar

try:
    import orjson as _orjson
except ImportError:  # pragma: no cover - optional speedup
    _orjson = None  # type: ignore[assignment]

_D = TypeVar("_D")
_SEP = (",", ":")
_COMPACT_ENC = json.JSONEncoder(separators=_SEP)
_COMPACT_ENC_NO_NAN = json.JSONEncoder(separators=_SEP, allow_nan=False)


def dumps_compact(obj: Any, **kw: Any) -> str:
    if not kw:
        if _orjson is not None:
            try:
                return _orjson.dumps(obj).decode("utf-8")
            except TypeError:
                pass
        return _COMPACT_ENC.encode(obj)
    if kw.get("ensure_ascii") is True:
        return json.dumps(obj, separators=_SEP, **kw)
    if len(kw) == 1 and kw.get("allow_nan") is False:
        return _COMPACT_ENC_NO_NAN.encode(obj)
    if _orjson is not None and len(kw) == 1 and kw.get("sort_keys") is True:
        try:
            return _orjson.dumps(obj, option=_orjson.OPT_SORT_KEYS).decode("utf-8")
        except TypeError:
            pass
    return json.dumps(obj, separators=_SEP, **kw)


def dumps_bytes(obj: Any, **kw: Any) -> bytes:
    if not kw:
        if _orjson is not None:
            try:
                return _orjson.dumps(obj)
            except TypeError:
                pass
        return _COMPACT_ENC.encode(obj).encode("utf-8")
    if kw.get("ensure_ascii") is True:
        return json.dumps(obj, separators=_SEP, **kw).encode("utf-8")
    if len(kw) == 1 and kw.get("allow_nan") is False:
        return _COMPACT_ENC_NO_NAN.encode(obj).encode("utf-8")
    if _orjson is not None and len(kw) == 1 and kw.get("sort_keys") is True:
        try:
            return _orjson.dumps(obj, option=_orjson.OPT_SORT_KEYS)
        except TypeError:
            pass
    return json.dumps(obj, separators=_SEP, **kw).encode("utf-8")


def _stdlib_loads(text: str) -> Any:
    try:
        return json.loads(text)
    except RecursionError:
        raise ValueError("JSON nested too deep") from None


def loads(text: str | bytes | bytearray) -> Any:
    """``json.loads`` whose only failure for bad text is ``ValueError``."""
    if _orjson is not None and isinstance(text, (str, bytes, bytearray)):
        try:
            return _orjson.loads(text)
        except ValueError:
            pass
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
                except ValueError:
                    text = payload.decode("utf-8", "replace" if lossy else "strict")
                    obj = _stdlib_loads(text)
            else:
                text = payload.decode("utf-8", "replace" if lossy else "strict")
                obj = _stdlib_loads(text)
        else:
            obj = loads(payload)
    except (TypeError, ValueError):   # JSONDecodeError and UnicodeDecodeError are ValueErrors
        return default
    return obj if isinstance(obj, dict) else default
