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

_D = TypeVar("_D")
_SEP = (",", ":")


def dumps_compact(obj: Any, **kw: Any) -> str:
    return json.dumps(obj, separators=_SEP, **kw)


def dumps_bytes(obj: Any, **kw: Any) -> bytes:
    return json.dumps(obj, separators=_SEP, **kw).encode("utf-8")


def loads(text: str | bytes | bytearray) -> Any:
    """``json.loads`` whose only failure for bad text is ``ValueError``."""
    try:
        return json.loads(text)
    except RecursionError:
        raise ValueError("JSON nested too deep") from None


def loads_object(payload: Any, default: _D = None, *, lossy: bool = True) -> dict[str, Any] | _D:
    """Decode a JSON object.

    ``lossy`` decodes bytes with replacement characters (a broken byte still
    parses); without it, invalid UTF-8 gives ``default``. A dict is returned as is.
    """
    if isinstance(payload, dict):
        return payload
    try:
        if isinstance(payload, (bytes, bytearray)):
            payload = payload.decode("utf-8", "replace" if lossy else "strict")
        obj = loads(payload)
    except (TypeError, ValueError):   # JSONDecodeError and UnicodeDecodeError are ValueErrors
        return default
    return obj if isinstance(obj, dict) else default
