"""Pure synchronous voice & HomeKit / Google Assistant readiness auditor.

Inspects loaded (non-excluded) devices and entity descriptions in memory with
zero network I/O and zero raw identifiers (no DIDs, MACs, IPs, or tokens):

1. ``duplicate_names_in_room``: 2+ devices sharing ``(room, name)``.
2. ``placeholder_names``: raw technical names (``_minet_``, hex suffix, model slug, ``blt.``).
3. ``room_prefix_aliases``: device names starting with their room name (suggested short alias).
4. ``generic_gang_entities``: multi-switch entities still carrying generic gang labels.
5. ``homekit_budget``: included device & primary entity counts vs HomeKit's 150-accessory limit.
"""
from __future__ import annotations

import collections
import ipaddress
import re
from collections.abc import Iterable, Mapping
from typing import Any

from .const import DOMAIN
from .redact import REDACTED, scrub
from .stack_adapter import kind_str

_MAC_RE = re.compile(r"\b[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}\b")
_IPV4_CANDIDATE_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_HEX_SUFFIX_RE = re.compile(r"_[0-9a-fA-F]{4,}$")
_MODEL_SLUG_RE = re.compile(r"^[a-z0-9_-]+(?:\.[a-z0-9_-]+){2,}$", re.IGNORECASE)
_RAW_DID_PREFIX_RE = re.compile(r"^(?:blt\.|lumi\.[0-9a-f]{6,}$)", re.IGNORECASE)

_GENERIC_GANG_RE = re.compile(
    r"^(?:"
    r"开关\s*\d+"
    r"|switch(?:\s+service)?\s*\d+"
    r"|(?:left|right|middle|center)(?:\s+switch(?:\s+service)?)?(?:\s*\d+)?"
    r"|(?:左|中|右)(?:键)?(?:开关)?(?:\s*\d+)?"
    r"|(?:按键|键|gang|channel|路)\s*\d+"
    r"|第?[一二三四1-9](?:路|键)(?:开关)?"
    r")$",
    re.IGNORECASE,
)
_AUX_SWITCH_RE = re.compile(
    r"(?:physical[-\s]*control|child[-\s]*lock|key[-\s]*lock|indicator|led|童锁|按键锁|指示灯)",
    re.IGNORECASE,
)

SAMPLE_LIMIT = 20
HOMEKIT_BRIDGE_LIMIT = 150


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _safe_text(value: Any) -> str:
    s = str(value or "").strip()
    if not s:
        return ""

    def _mask_ipv4(match: re.Match[str]) -> str:
        raw = match.group(0)
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            return raw
        if ip.version == 4:
            return ".".join(str(ip).split(".")[:3] + ["x"])
        return raw

    s = _IPV4_CANDIDATE_RE.sub(_mask_ipv4, s)
    s = _MAC_RE.sub(REDACTED, scrub(s))
    return s


def is_placeholder_voice_name(name: str, model: str = "") -> bool:
    """Return True if ``name`` looks like an unconfigured technical identifier."""
    s = name.strip()
    if not s:
        return True
    low = s.lower()
    if "_minet_" in low:
        return True
    if _RAW_DID_PREFIX_RE.match(s):
        return True
    if _HEX_SUFFIX_RE.search(s):
        return True
    if _MODEL_SLUG_RE.match(s):
        return True
    try:
        from unihome.core.hub import is_placeholder_name

        if is_placeholder_name(s, model=model):
            return True
    except Exception:
        pass
    return False


def suggested_room_alias(room: str, name: str) -> str | None:
    """Return a shortened alias if ``name`` begins with ``room`` and leaves >= 2 chars."""
    r = room.strip()
    n = name.strip()
    if not r or not n or len(n) <= len(r):
        return None
    if n.startswith(r) or n.lower().startswith(r.lower()):
        rest = n[len(r):]
    else:
        return None
    # Guard against mid-word Latin matches (e.g. room "Bath" inside "Bathroom Light").
    if r[-1].isascii() and r[-1].isalnum() and rest[0].isascii() and rest[0].isalnum():
        return None
    short = rest.lstrip(" \t-_·:：/").strip()
    if len(short) < 2:
        return None
    return short


def is_generic_gang_label(label: str) -> bool:
    s = label.strip()
    return bool(s and _GENERIC_GANG_RE.match(s))


def _iter_devices(rt: Any) -> Iterable[tuple[str, Any]]:
    hub = getattr(rt, "hub", None)
    devs = getattr(hub, "devices", None)
    if devs is None:
        return ()
    if isinstance(devs, Mapping):
        return devs.items()
    if isinstance(devs, Iterable):
        return ((str(_field(d, "did", "")), d) for d in devs)
    return ()


def _registries(rt: Any) -> tuple[Any, Any, Any]:
    hass = getattr(rt, "hass", None)
    if hass is None:
        return None, None, None
    dev_reg = area_reg = ent_reg = None
    try:
        from homeassistant.helpers import area_registry as ar
        from homeassistant.helpers import device_registry as dr

        dev_reg = dr.async_get(hass)
        area_reg = ar.async_get(hass)
    except Exception:
        dev_reg = area_reg = None
    try:
        from homeassistant.helpers import entity_registry as er

        ent_reg = er.async_get(hass)
    except Exception:
        ent_reg = None
    return dev_reg, area_reg, ent_reg


def _resolve_name_and_room(
    did: str,
    info: Any,
    *,
    dev_reg: Any = None,
    area_reg: Any = None,
    entry_id: str | None = None,
) -> tuple[str, str]:
    raw_name = str(_field(info, "name", "") or "").strip()
    model = str(_field(info, "model", "") or "").strip()
    name = raw_name or model
    extra = _field(info, "extra", None)
    raw_room = _field(info, "room", None)
    if not raw_room and isinstance(extra, Mapping):
        raw_room = extra.get("room") or extra.get("room_name")
    room = str(raw_room).strip() if raw_room else ""

    if dev_reg is not None and did:
        try:
            from .runtime import get_device_by_did

            ha_dev = get_device_by_did(dev_reg, did, entry_id)
            if ha_dev is not None:
                custom = str(getattr(ha_dev, "name_by_user", None) or "").strip()
                if custom:
                    name = custom
                area_id = getattr(ha_dev, "area_id", None)
                if area_id and area_reg is not None:
                    areas = getattr(area_reg, "areas", None)
                    area = areas.get(area_id) if isinstance(areas, Mapping) else None
                    if area is None:
                        get_area = getattr(area_reg, "async_get_area", None)
                        if callable(get_area):
                            area = get_area(area_id)
                    aname = getattr(area, "name", None) if area is not None else None
                    if aname:
                        room = str(aname).strip()
        except Exception:
            pass
    return name, room


def _device_descs(rt: Any, did: str) -> list[Any]:
    mgr = getattr(rt, "manager", None)
    if mgr is None:
        return []
    descs_map = getattr(mgr, "descs", None)
    if isinstance(descs_map, Mapping) and did in descs_map:
        return list(descs_map.get(did) or ())
    return []


def _entity_state_and_label(
    rt: Any,
    did: str,
    desc: Any,
    *,
    ent_reg: Any = None,
) -> tuple[bool, str, str]:
    """Return ``(disabled, platform, effective_label)`` for ``desc`` without network I/O."""
    opts = _field(desc, "options", None) or {}
    raw_plat = _field(desc, "platform", "")
    platform = "sensor" if (isinstance(opts, Mapping) and opts.get("binary_text")) else kind_str(raw_plat)
    disabled = bool(_field(desc, "disabled", False))
    desc_key = str(_field(desc, "key", None) or _field(desc, "entity_key", "") or "")
    label = str(_field(desc, "name", "") or "").strip()

    mgr = getattr(rt, "manager", None)
    objects = getattr(mgr, "objects", None) if mgr is not None else None
    uid = f"{did}_{desc_key}" if desc_key else ""
    ent = objects.get(uid) if (uid and isinstance(objects, Mapping)) else None
    eid = getattr(ent, "entity_id", None) if ent is not None else _field(desc, "entity_id", None)

    if ent_reg is not None and (eid or uid):
        try:
            reg_eid = eid or (ent_reg.async_get_entity_id(platform, DOMAIN, uid) if uid else None)
            if reg_eid:
                reg_entry = ent_reg.async_get(reg_eid)
                if reg_entry is not None:
                    if getattr(reg_entry, "disabled_by", None) is not None:
                        disabled = True
                    custom_ent_name = str(getattr(reg_entry, "name", None) or "").strip()
                    if custom_ent_name:
                        label = custom_ent_name
        except Exception:
            pass
    return disabled, platform, label


def audit_voice_readiness(rt: Any) -> dict[str, Any]:
    """Audit voice assistant & HomeKit Bridge readiness across non-excluded devices."""
    excluded = {str(d) for d in (getattr(rt, "excluded", None) or ())}
    dev_reg, area_reg, ent_reg = _registries(rt)

    room_name_counts: collections.Counter[tuple[str, str]] = collections.Counter()
    placeholder_names: list[dict[str, str]] = []
    room_prefix_aliases: list[dict[str, str]] = []
    gang_hits: list[dict[str, str]] = []

    total_devs = 0
    prim_count = 0

    for raw_did, info in _iter_devices(rt):
        did = str(raw_did or _field(info, "did", "") or "")
        if info is None or did in excluded:
            continue
        total_devs += 1

        raw_name, raw_room = _resolve_name_and_room(did, info, dev_reg=dev_reg, area_reg=area_reg)
        raw_model = str(_field(info, "model", "") or "").strip()

        safe_name = _safe_text(raw_name)
        safe_room = _safe_text(raw_room)
        safe_model = _safe_text(raw_model)

        if safe_name:
            room_name_counts[(safe_room, safe_name)] += 1

        is_placeholder = is_placeholder_voice_name(raw_name, raw_model)
        if is_placeholder:
            placeholder_names.append({
                "room": safe_room,
                "name": safe_name,
                "model": safe_model,
            })
        elif raw_room:
            short = suggested_room_alias(raw_room, raw_name)
            if short is not None:
                room_prefix_aliases.append({
                    "room": safe_room,
                    "name": safe_name,
                    "suggested_alias": _safe_text(short),
                })

        descs = _device_descs(rt, did)
        gang_candidates: list[tuple[str, str]] = []
        for desc in descs:
            disabled, platform, label = _entity_state_and_label(rt, did, desc, ent_reg=ent_reg)
            if disabled:
                continue
            if bool(_field(desc, "primary", False)):
                prim_count += 1
            opts = _field(desc, "options", None) or {}
            cat = opts.get("entity_category") if isinstance(opts, Mapping) else None
            if cat in ("config", "diagnostic"):
                continue
            if platform == "switch" and not _AUX_SWITCH_RE.search(label):
                gang_candidates.append((platform, label))

        if len(gang_candidates) >= 2:
            for _plat, label in gang_candidates:
                if is_generic_gang_label(label):
                    gang_hits.append({
                        "room": safe_room,
                        "name": safe_name,
                        "label": _safe_text(label),
                    })

    duplicate_names_in_room = [
        {"room": room, "name": name, "count": count}
        for (room, name), count in sorted(room_name_counts.items())
        if count >= 2
    ]

    return {
        "duplicate_names_in_room": duplicate_names_in_room,
        "placeholder_names": placeholder_names,
        "room_prefix_aliases": room_prefix_aliases,
        "generic_gang_entities": {
            "count": len(gang_hits),
            "sample": gang_hits[:SAMPLE_LIMIT],
        },
        "homekit_budget": {
            "included_devices": total_devs,
            "primary_entities": prim_count,
            "over_150_bridge_limit": total_devs > HOMEKIT_BRIDGE_LIMIT,
        },
    }
