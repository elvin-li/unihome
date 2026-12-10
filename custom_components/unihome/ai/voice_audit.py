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
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from ..const import DOMAIN
from ..core.redact import MAC_RE as _MAC_RE
from ..core.redact import REDACTED, mask_ip, scrub
from ..core.stack_adapter import kind_str

try:
    from unihome.core.hub import is_placeholder_name as _core_is_placeholder_name
except Exception:
    _core_is_placeholder_name = None  # type: ignore[assignment]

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
    # Fast-exit on clean short strings (<7 chars without ASCII letters or without any separator).
    if len(s) < 5 or (len(s) < 24 and s.replace("_", "").isalnum()):
        return s
    if len(s) < 7 and not any("a" <= c <= "z" or "A" <= c <= "Z" for c in s):
        return s

    if "." in s and len(s) >= 7:
        s = _IPV4_CANDIDATE_RE.sub(lambda m: mask_ip(m.group(0)), s)
    if len(s) >= 24 or any(not c.isalnum() and c != "_" for c in s):
        s = scrub(s)
    if (":" in s or "-" in s) and len(s) >= 17:
        s = _MAC_RE.sub(REDACTED, s)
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
    if _core_is_placeholder_name is not None:
        try:
            if _core_is_placeholder_name(s, model=model):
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
    short = rest.lstrip(" \t-_·:/\uff1a").strip()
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
    rt: Any = None,
) -> tuple[str, str]:
    raw_name = str(_field(info, "name", "") or "").strip()
    model = str(_field(info, "model", "") or "").strip()
    reg_fn = getattr(rt, "_reg_name_and_room", None) if rt is not None else None
    if callable(reg_fn) and not isinstance(info, Mapping):
        try:
            rn, rr = reg_fn(did, info, _dev_reg=dev_reg, _area_reg=area_reg)
            name = str(rn or "").strip()
            if name == did and not raw_name and not model:
                name = ""
            return name, str(rr).strip() if rr else ""
        except Exception:
            pass

    name = raw_name or model
    extra = _field(info, "extra", None)
    raw_room = _field(info, "room", None)
    if not raw_room and isinstance(extra, Mapping):
        raw_room = extra.get("room") or extra.get("room_name")
    room = str(raw_room).strip() if raw_room else ""

    if dev_reg is not None and did:
        try:
            get_dev = getattr(dev_reg, "async_get_device", None)
            if callable(get_dev):
                try:
                    ha_dev = get_dev(identifiers={(DOMAIN, did)})
                except TypeError:
                    ha_dev = None
            else:
                ha_dev = None
            if ha_dev is None and not callable(get_dev):
                from ..runtime import get_device_by_did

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


def _device_descs(descs_map: Any, did: str) -> Iterable[Any]:
    if isinstance(descs_map, Mapping) and did in descs_map:
        return descs_map.get(did) or ()
    return ()


def _entity_info(
    objects: Mapping[str, Any] | None,
    did: str,
    desc: Any,
    *,
    ent_reg: Any = None,
) -> tuple[bool, str, str, str | None, list[str]]:
    """Return ``(disabled, platform, effective_label, entity_id, aliases)`` without network I/O."""
    opts = _field(desc, "options", None) or {}
    raw_plat = _field(desc, "platform", "")
    is_bin_text = isinstance(opts, Mapping) and opts.get("binary_text")
    platform = "sensor" if is_bin_text else kind_str(raw_plat)
    disabled = bool(_field(desc, "disabled", False))
    desc_key = str(_field(desc, "key", None) or _field(desc, "entity_key", "") or "")
    label = str(_field(desc, "name", "") or "").strip()

    uid = f"{did}_{desc_key}" if desc_key else ""
    ent = objects.get(uid) if (uid and objects is not None) else None
    eid = getattr(ent, "entity_id", None) if ent is not None else _field(desc, "entity_id", None)
    reg_eid: str | None = str(eid) if eid else None
    aliases: list[str] = []

    if ent_reg is not None and (reg_eid is not None or uid):
        try:
            if reg_eid is None:
                reg_eid = ent_reg.async_get_entity_id(platform, DOMAIN, uid)
            if reg_eid:
                reg_entry = ent_reg.async_get(reg_eid)
                if reg_entry is not None:
                    if getattr(reg_entry, "disabled_by", None) is not None:
                        disabled = True
                    custom_ent_name = str(getattr(reg_entry, "name", None) or "").strip()
                    if custom_ent_name:
                        label = custom_ent_name
                    raw_aliases = getattr(reg_entry, "aliases", None) or ()
                    aliases = sorted(
                        {a for a in raw_aliases if isinstance(a, str) and a.strip()}
                    )
        except Exception:
            pass
    return disabled, platform, label, reg_eid, aliases


def audit_voice_readiness(rt: Any, *, include_entities: bool = False) -> dict[str, Any]:
    """Audit voice assistant & HomeKit Bridge readiness across non-excluded devices."""
    excluded = {str(d) for d in (getattr(rt, "excluded", None) or ())}
    dev_reg, area_reg, ent_reg = _registries(rt)
    mgr = getattr(rt, "manager", None)
    descs_map = getattr(mgr, "descs", None) if mgr is not None else None
    raw_objects = getattr(mgr, "objects", None) if mgr is not None else None
    objects = raw_objects if isinstance(raw_objects, Mapping) else None

    room_name_counts: collections.Counter[tuple[str, str]] = collections.Counter()
    placeholder_names: list[dict[str, str]] = []
    room_prefix_aliases: list[dict[str, Any]] = []
    gang_hits: list[dict[str, Any]] = []
    alias_fixes: list[dict[str, Any]] = []
    entity_rows: list[dict[str, Any]] = []

    total_devs = 0
    prim_count = 0

    for raw_did, info in _iter_devices(rt):
        did = str(raw_did or _field(info, "did", "") or "")
        if info is None or did in excluded:
            continue
        total_devs += 1

        raw_name, raw_room = _resolve_name_and_room(
            did, info, dev_reg=dev_reg, area_reg=area_reg, rt=rt
        )
        raw_model = str(_field(info, "model", "") or "").strip()

        safe_name = _safe_text(raw_name)
        safe_room = _safe_text(raw_room)
        safe_model = _safe_text(raw_model)

        if safe_name:
            room_name_counts[(safe_room, safe_name)] += 1

        is_placeholder = is_placeholder_voice_name(raw_name, raw_model)
        short: str | None = None
        if is_placeholder:
            placeholder_names.append({
                "room": safe_room,
                "name": safe_name,
                "model": safe_model,
            })
        elif raw_room:
            short = suggested_room_alias(raw_room, raw_name)

        gang_candidates: list[tuple[str, str, str | None, list[str]]] = []
        primary_eid: str | None = None
        primary_aliases: list[str] = []

        for desc in _device_descs(descs_map, did):
            if _field(desc, "disabled", False):
                continue
            is_primary = bool(_field(desc, "primary", False))
            opts = _field(desc, "options", None) or {}
            cat = opts.get("entity_category") if isinstance(opts, Mapping) else None
            if not is_primary and cat in ("config", "diagnostic"):
                continue
            disabled, platform, label, reg_eid, aliases = _entity_info(
                objects, did, desc, ent_reg=ent_reg
            )
            if disabled:
                continue
            if is_primary:
                prim_count += 1
                if primary_eid is None and reg_eid:
                    primary_eid = reg_eid
                    primary_aliases = aliases
            if cat in ("config", "diagnostic"):
                continue
            if include_entities and reg_eid and len(entity_rows) < 200:
                entity_rows.append({
                    "entity_id": reg_eid,
                    "room": safe_room,
                    "name": safe_name,
                    "label": _safe_text(label),
                    "platform": platform,
                    "aliases": aliases,
                })
            if platform == "switch" and not _AUX_SWITCH_RE.search(label):
                gang_candidates.append((platform, label, reg_eid, aliases))

        if short is not None:
            safe_short = _safe_text(short)
            row: dict[str, Any] = {
                "room": safe_room,
                "name": safe_name,
                "suggested_alias": safe_short,
            }
            if include_entities:
                row["entity_id"] = primary_eid or ""
                row["aliases"] = primary_aliases
                row["already_aliased"] = safe_short in primary_aliases
                if primary_eid:
                    alias_fixes.append({
                        "entity_id": primary_eid,
                        "room": safe_room,
                        "name": safe_name,
                        "suggested_alias": safe_short,
                        "aliases": primary_aliases,
                        "already_aliased": safe_short in primary_aliases,
                    })
            room_prefix_aliases.append(row)

        if len(gang_candidates) >= 2:
            for _plat, label, reg_eid, aliases in gang_candidates:
                if is_generic_gang_label(label):
                    ghit: dict[str, Any] = {
                        "room": safe_room,
                        "name": safe_name,
                        "label": _safe_text(label),
                    }
                    if include_entities:
                        ghit["entity_id"] = reg_eid or ""
                        ghit["aliases"] = aliases
                    gang_hits.append(ghit)

    duplicate_names_in_room = [
        {"room": room, "name": name, "count": count}
        for (room, name), count in sorted(room_name_counts.items())
        if count >= 2
    ]

    report: dict[str, Any] = {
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
    if include_entities:
        report["alias_fixes"] = alias_fixes
        report["entities"] = entity_rows
    return report


def apply_voice_alias_fixes(
    hass: Any,
    rt: Any,
    items: Iterable[Mapping[str, Any]] | None = None,
    *,
    pre_audit: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Write short voice aliases onto HA entity registry entries for UniHome entities."""
    from homeassistant.helpers import entity_registry as er

    reg = er.async_get(hass)
    if items is None:
        audit = pre_audit if pre_audit is not None else audit_voice_readiness(rt, include_entities=True)
        raw_items: Iterable[Mapping[str, Any]] = (
            it for it in audit.get("alias_fixes", ()) if not it.get("already_aliased")
        )
    else:
        raw_items = items

    updated: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for item in raw_items:
        if not isinstance(item, Mapping):
            raise ValueError("each alias fix must be an object")
        eid = str(item.get("entity_id") or "").strip()
        alias = str(item.get("alias") or item.get("suggested_alias") or "").strip()
        if "." not in eid or not alias or len(alias) > 64 or any(ord(c) < 32 for c in alias):
            raise ValueError("invalid entity_id or alias")
        entry = reg.async_get(eid)
        if entry is None:
            skipped.append({"entity_id": eid, "reason": "not_found"})
            continue
        if getattr(entry, "platform", "") != DOMAIN:
            skipped.append({"entity_id": eid, "reason": "not_unihome"})
            continue
        merged = list(getattr(entry, "aliases", None) or ())
        if any(a == alias for a in merged if isinstance(a, str)):
            skipped.append({"entity_id": eid, "reason": "already_aliased"})
            continue
        merged.append(alias)
        reg.async_update_entity(eid, aliases=merged)
        updated.append({
            "entity_id": eid,
            "alias": alias,
            "aliases": sorted(a for a in merged if isinstance(a, str)),
        })
    return {"updated": updated, "skipped": skipped, "count": len(updated)}


def build_shortcut_recipes(
    hass: Any,
    rt: Any,
    room: str = "",
    speaker: str = "",
) -> dict[str, Any]:
    """Build iPhone Assist, HomePod Personal Request, and 100% local HomeKit Shortcut recipes."""
    clean_room = _safe_text(room)
    clean_speaker = _safe_text(speaker)
    pipeline_name = "UniHome AI"
    ai = getattr(rt, "ai", None)
    if ai is not None:
        try:
            st = ai.pipeline.status()
            if st.get("name"):
                pipeline_name = str(st["name"])
        except Exception:
            pass
        if not clean_speaker:
            try:
                for tg in ai.voice.cfg.targets:
                    if tg.kind == "media_player":
                        clean_speaker = tg.id
                        break
                if not clean_speaker:
                    cands = ai.voice.candidates().get("media_players") or []
                    if cands:
                        clean_speaker = str(cands[0].get("id") or "")
            except Exception:
                pass
    target_speaker = clean_speaker or "media_player.homepod"
    target_area = clean_room or "Living Room"
    payload = {
        "text": "{{text}}",
        "area": clean_room,
        "speaker": clean_speaker,
    }
    homekit_yaml = "\n".join([
        "script:",
        "  unihome_voice_command:",
        '    alias: "UniHome AI Voice Shortcut"',
        "    fields:",
        "      text:",
        '        description: "Plain-word smart home command"',
        "    sequence:",
        "      - action: unihome.ai_command",
        "        data:",
        '          text: "{{ text }}"',
        f'          area: "{target_area}"',
        f'          speaker: "{target_speaker}"',
        "          speak: true",
        "",
        "homekit:",
        "  - filter:",
        "      include_entities:",
        "        - script.unihome_voice_command",
    ])
    return {
        "room": clean_room,
        "speaker": clean_speaker,
        "iphone_assist": {
            "pipeline": pipeline_name,
            "steps": [
                "Open Apple Shortcuts on iPhone and create a new Shortcut.",
                (
                    "Add the Home Assistant 'Assist' action and choose the "
                    f"'{pipeline_name}' pipeline."
                ),
                "Bind the Shortcut to Siri, Back Tap, or Action Button for one-tap voice control.",
            ],
        },
        "homepod_personal_request": {
            "service": "unihome.ai_command",
            "payload": payload,
            "json": json.dumps(payload, ensure_ascii=False, indent=2),
            "steps": [
                (
                    "Create an Apple Shortcut with 'Dictate Text' followed by "
                    "Home Assistant 'Call Service'."
                ),
                (
                    "Select service unihome.ai_command and pass the JSON payload "
                    "{text, area, speaker}."
                ),
                (
                    "Enable Personal Requests on HomePod in the Apple Home app "
                    "so Siri runs it by voice."
                ),
            ],
        },
        "homekit_local_yaml": homekit_yaml,
    }
