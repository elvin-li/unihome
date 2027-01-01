"""Model-independent vacuum room and map helpers."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

_ROOM_LIST_KEYS = ("rooms", "room_list", "roomList", "segments", "room_attrs", "roomDataInfo")
_ROOM_ID_KEYS = ("id", "room_id", "roomId", "number", "segment_id")
_ROOM_NAME_KEYS = ("name", "room_name", "roomName", "custom_name")
_MAP_ID_KEYS = ("map_id", "mapId", "cur_map_id", "current_map_id", "currentMapId")
_ATTR_REF_RE = re.compile(
    r"attrs(?:\[['\"]([^'\"]+)['\"]\]|\.get\(\s*['\"]([^'\"]+)['\"])",
)


def parse_maybe_json(value: Any) -> Any:
    """Decode JSON containers while leaving ordinary strings unchanged."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text or text[0] not in "[{":
        return value
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return value


def parse_action_spec(value: Any) -> tuple[str | None, list[Any] | None]:
    """Return an action name and optional configured parameters."""
    if isinstance(value, str):
        name = value.strip()
        return (name, None) if name else (None, None)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and value:
        name = value[0]
        if isinstance(name, str) and name.strip():
            return name.strip(), list(value[1:])
    return None, None


def normalize_rooms(value: Any) -> list[tuple[str, str]] | None:
    """Normalize common MIoT room payloads; ``None`` means malformed or missing."""
    value = parse_maybe_json(value)
    if isinstance(value, Mapping):
        fields = value.get("fields")
        if (
            isinstance(fields, Sequence)
            and not isinstance(fields, (str, bytes, Mapping))
            and len(fields) > 3
        ):
            nested = normalize_rooms(parse_maybe_json(fields[3]))
            if nested is not None:
                return nested
        selected: Any = None
        for key in _ROOM_LIST_KEYS:
            candidate = value.get(key)
            if isinstance(candidate, Sequence) and not isinstance(candidate, (str, bytes, Mapping)):
                selected = candidate
                break
        if selected is None:
            return None
        value = selected
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, Mapping)):
        return None
    if not value:
        return []

    rooms: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, Mapping):
            continue
        room_id = next((item.get(key) for key in _ROOM_ID_KEYS if item.get(key) is not None), None)
        if room_id is None or isinstance(room_id, bool):
            continue
        room_id_text = str(room_id).strip()
        if not room_id_text or room_id_text in seen:
            continue
        seen.add(room_id_text)
        room_name = next((item.get(key) for key in _ROOM_NAME_KEYS if item.get(key) is not None), None)
        name = str(room_name).strip() if room_name is not None else ""
        rooms.append((room_id_text, name or f"Room {room_id_text}"))
    return rooms or None


def map_identity(value: Any) -> str | int | None:
    """Extract a stable map/floor identity from decoded map data."""
    if not isinstance(value, Mapping):
        return None
    for key in _MAP_ID_KEYS:
        map_id = value.get(key)
        if type(map_id) in (str, int) and map_id != "":
            return map_id
    return None


def map_prefix(map_id: Any) -> str | None:
    """Encode a map identity into a collision-safe segment-ID prefix."""
    if type(map_id) not in (str, int) or map_id == "":
        return None
    return f"map:{json.dumps(map_id, ensure_ascii=True, separators=(',', ':'))}:"


def template_attr_refs(template: Any) -> tuple[str, ...] | None:
    """Return constant ``attrs`` references, rejecting dynamic attribute access."""
    if not isinstance(template, str) or ("{{" not in template and "{%" not in template):
        return ()
    refs = tuple(dict.fromkeys(a or b for a, b in _ATTR_REF_RE.findall(template)))
    scrubbed = _ATTR_REF_RE.sub("attrs_ref", template)
    if re.search(r"\battrs\s*(?:\[|\.get\s*\()", scrubbed):
        return None
    return refs


def action_outputs(result: Any) -> list[Any]:
    """Normalize MIoT action output values for map-name templates."""
    values = result.get("out") if isinstance(result, Mapping) else None
    if not isinstance(values, list):
        return []
    out: list[Any] = []
    for value in values:
        if isinstance(value, Mapping) and "piid" in value:
            value = value.get("value")
        out.append(parse_maybe_json(value))
    return out
