"""Dynamic HomeKit, Homebridge, and HA Assistant storage parsers (Native HA Host Edition).

Never hardcodes ``/config``: always resolves ``.storage`` via ``hass.config.path`` or an explicit
``config_dir``.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from .._util import ha_config_dir, norm_mac_colon, safe_int as _safe_int
from ._common import read_json_file

_DEFAULT_HOMEBRIDGE_PERSIST = Path.home() / ".homebridge" / "persist"


def resolve_config_dir(hass: Any = None, config_dir: str | Path | None = None) -> Path:
    """Resolve Home Assistant configuration directory dynamically."""
    if config_dir is not None:
        return Path(config_dir).expanduser().resolve()
    resolved = ha_config_dir(hass)
    if resolved is not None:
        return resolved.expanduser().resolve()
    return (Path.home() / ".homeassistant").resolve()


def resolve_storage_dir(hass: Any = None, config_dir: str | Path | None = None) -> Path:
    """Resolve Home Assistant ``.storage`` directory dynamically via ``hass.config.path``."""
    if config_dir is None:
        cfg = getattr(hass, "config", None)
        path_fn = getattr(cfg, "path", None)
        if callable(path_fn):
            with suppress(Exception):
                return Path(path_fn(".storage")).expanduser().resolve()
    return resolve_config_dir(hass, config_dir) / ".storage"


def _strip_ha_storage_wrapper(raw: Mapping[str, Any]) -> dict[str, Any]:
    data = raw.get("data")
    if isinstance(data, Mapping):
        return dict(data)
    return dict(raw)


def _normalize_mac(raw: Any) -> str:
    norm = norm_mac_colon(str(raw or ""))
    if norm:
        return norm.upper()
    return str(raw or "").strip().upper()


def _normalize_paired_clients(raw: Any) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, str] = {}
    for cid, key_val in raw.items():
        k = str(cid or "").strip()
        if not k:
            continue
        if isinstance(key_val, str):
            out[k] = key_val.strip()
        elif isinstance(key_val, Mapping):
            pk = str(key_val.get("publicKey") or key_val.get("public_key") or "").strip()
            if pk:
                out[k] = pk
    return out


def parse_ha_homekit_storage(
    hass: Any = None,
    *,
    config_dir: str | Path | None = None,
    include_secrets: bool = False,
) -> list[dict[str, Any]]:
    """Load HA official HomeKit bridges from ``<config_dir>/.storage/``."""
    storage_dir = resolve_storage_dir(hass, config_dir)
    entries_doc = _strip_ha_storage_wrapper(read_json_file(storage_dir / "core.config_entries", dict_only=True))
    raw_entries = entries_doc.get("entries")
    entry_meta: dict[str, dict[str, Any]] = {}
    if isinstance(raw_entries, list):
        for item in raw_entries:
            if not isinstance(item, Mapping):
                continue
            if str(item.get("domain") or "") != "homekit":
                continue
            eid = str(item.get("entry_id") or "").strip()
            if not eid or str(item.get("source") or "") == "ignore":
                continue
            entry_meta[eid] = dict(item)

    # Also discover homekit.<entry_id>.state files even if core.config_entries is absent/partial
    discovered_ids = set(entry_meta)
    if storage_dir.is_dir():
        for p in sorted(storage_dir.glob("homekit.*.state")):
            parts = p.name.split(".")
            if len(parts) == 3 and parts[0] == "homekit" and parts[2] == "state":
                discovered_ids.add(parts[1])

    bridges: list[dict[str, Any]] = []
    for entry_id in sorted(discovered_ids):
        meta = entry_meta.get(entry_id, {})
        data_map = meta.get("data") if isinstance(meta.get("data"), Mapping) else {}
        opts_map = meta.get("options") if isinstance(meta.get("options"), Mapping) else {}

        state_raw = _strip_ha_storage_wrapper(
            read_json_file(storage_dir / f"homekit.{entry_id}.state", dict_only=True)
        )
        aids_raw = _strip_ha_storage_wrapper(
            read_json_file(storage_dir / f"homekit.{entry_id}.aids", dict_only=True)
        )
        iids_raw = _strip_ha_storage_wrapper(
            read_json_file(storage_dir / f"homekit.{entry_id}.iids", dict_only=True)
        )

        paired_clients = _normalize_paired_clients(state_raw.get("paired_clients"))
        client_props = (
            dict(state_raw["client_properties"])
            if isinstance(state_raw.get("client_properties"), Mapping)
            else {}
        )
        client_uuids = (
            dict(state_raw["client_uuid_to_bytes"])
            if isinstance(state_raw.get("client_uuid_to_bytes"), Mapping)
            else {}
        )
        aid_allocs = (
            dict(aids_raw["allocations"])
            if isinstance(aids_raw.get("allocations"), Mapping)
            else {}
        )
        aid_types = (
            dict(aids_raw["accessory_types"])
            if isinstance(aids_raw.get("accessory_types"), Mapping)
            else {}
        )
        iid_allocs = (
            dict(iids_raw["allocations"])
            if isinstance(iids_raw.get("allocations"), Mapping)
            else {}
        )

        port_i = _safe_int(data_map.get("port", 21063), 21063)

        rec: dict[str, Any] = {
            "source": "homeassistant_homekit",
            "entry_id": entry_id,
            "title": str(meta.get("title") or data_map.get("name") or f"HomeKit {entry_id[:8]}"),
            "disabled_by": meta.get("disabled_by"),
            "mode": str(opts_map.get("mode") or data_map.get("mode") or "bridge").lower(),
            "port": port_i,
            "mac": _normalize_mac(state_raw.get("mac")),
            "config_version": _safe_int(state_raw.get("config_version"), 1),
            "accessories_hash": str(state_raw.get("accessories_hash") or ""),
            "paired_count": len(paired_clients),
            "paired_client_ids": sorted(paired_clients),
            "aid_count": len(aid_allocs),
            "iid_accessory_count": len(iid_allocs),
            "aid_allocations": aid_allocs,
            "aid_accessory_types": aid_types,
            "iid_allocations": iid_allocs,
            "filter": dict(opts_map["filter"]) if isinstance(opts_map.get("filter"), Mapping) else {},
            "entity_config": (
                dict(opts_map["entity_config"])
                if isinstance(opts_map.get("entity_config"), Mapping)
                else {}
            ),
            "has_private_key": bool(state_raw.get("private_key")),
            "storage_dir": str(storage_dir),
        }
        if include_secrets:
            rec["private_key"] = str(state_raw.get("private_key") or "")
            rec["public_key"] = str(state_raw.get("public_key") or "")
            rec["paired_clients"] = paired_clients
            rec["client_properties"] = client_props
            rec["client_uuid_to_bytes"] = client_uuids
        bridges.append(rec)
    return bridges


def parse_homebridge_persist(
    persist_dir: str | Path | None = None,
    *,
    include_secrets: bool = False,
) -> list[dict[str, Any]]:
    """Parse local Homebridge ``persist/`` (AccessoryInfo.<MAC>.json & IdentifierCache.<MAC>.json)."""
    root = Path(persist_dir).expanduser() if persist_dir else _DEFAULT_HOMEBRIDGE_PERSIST
    if not root.is_dir():
        return []
    bridges: list[dict[str, Any]] = []
    for acc_file in sorted(root.glob("AccessoryInfo.*.json")):
        suffix = acc_file.name[len("AccessoryInfo.") : -len(".json")]
        raw = read_json_file(acc_file, dict_only=True)
        if not raw:
            continue
        id_cache = read_json_file(root / f"IdentifierCache.{suffix}.json", dict_only=True)
        cache_map = id_cache.get("cache") if isinstance(id_cache.get("cache"), Mapping) else {}
        paired = _normalize_paired_clients(raw.get("pairedClients"))
        perms = (
            dict(raw["pairedClientsPermission"])
            if isinstance(raw.get("pairedClientsPermission"), Mapping)
            else {}
        )
        rec: dict[str, Any] = {
            "source": "homebridge",
            "entry_id": f"homebridge_{suffix.replace(':', '').lower()}",
            "title": str(raw.get("displayName") or f"Homebridge {suffix}"),
            "disabled_by": None,
            "mode": "bridge",
            "port": _safe_int(raw.get("port"), 51826),
            "mac": _normalize_mac(raw.get("username") or suffix),
            "config_version": _safe_int(raw.get("configVersion"), 1),
            "setup_id": str(raw.get("setupID") or ""),
            "paired_count": len(paired),
            "paired_client_ids": sorted(paired),
            "aid_count": len(cache_map),
            "identifier_cache": dict(cache_map),
            "persist_dir": str(root),
            "has_private_key": bool(raw.get("signSk")),
        }
        if include_secrets:
            rec["private_key"] = str(raw.get("signSk") or "")
            rec["public_key"] = str(raw.get("signPk") or "")
            rec["pincode"] = str(raw.get("pincode") or "")
            rec["paired_clients"] = paired
            rec["paired_clients_permission"] = perms
        bridges.append(rec)
    return bridges


def extract_ha_assistant_metadata(
    hass: Any = None,
    *,
    config_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Extract room names, device links, aliases, and exposed entity rules from HA."""
    storage_dir = resolve_storage_dir(hass, config_dir)

    areas: dict[str, str] = {}
    devices: dict[str, dict[str, Any]] = {}
    entities: dict[str, dict[str, Any]] = {}

    area_doc = _strip_ha_storage_wrapper(read_json_file(storage_dir / "core.area_registry", dict_only=True))
    for item in area_doc.get("areas") or ():
        if isinstance(item, Mapping):
            aid = str(item.get("id") or "").strip()
            name = str(item.get("name") or "").strip()
            if aid and name:
                areas[aid] = name

    dev_doc = _strip_ha_storage_wrapper(read_json_file(storage_dir / "core.device_registry", dict_only=True))
    for item in dev_doc.get("devices") or ():
        if isinstance(item, Mapping):
            did = str(item.get("id") or "").strip()
            if did:
                devices[did] = {
                    "area_id": str(item.get("area_id") or "").strip(),
                    "name": str(item.get("name_by_user") or item.get("name") or "").strip(),
                    "manufacturer": str(item.get("manufacturer") or "").strip(),
                    "model": str(item.get("model") or "").strip(),
                }

    ent_doc = _strip_ha_storage_wrapper(read_json_file(storage_dir / "core.entity_registry", dict_only=True))
    er_disabled: dict[str, set[str]] = {}
    for item in ent_doc.get("entities") or ():
        if not isinstance(item, Mapping):
            continue
        eid = str(item.get("entity_id") or "").strip()
        if not eid:
            continue
        did = str(item.get("device_id") or "").strip()
        aid = str(item.get("area_id") or "").strip()
        if not aid and did in devices:
            aid = devices[did]["area_id"]
        raw_aliases = item.get("aliases") or ()
        aliases = [
            str(a).strip()
            for a in raw_aliases
            if isinstance(a, str) and str(a).strip()
        ] if isinstance(raw_aliases, Iterable) and not isinstance(raw_aliases, (str, bytes)) else []
        er_exposed: set[str] = set()
        raw_opts = item.get("options")
        if isinstance(raw_opts, Mapping):
            for asst_key, asst_cfg in raw_opts.items():
                if not isinstance(asst_cfg, Mapping) or "should_expose" not in asst_cfg:
                    continue
                asst_name = str(asst_key or "").strip()
                if not asst_name:
                    continue
                if asst_cfg.get("should_expose") is True:
                    er_exposed.add(asst_name)
                elif asst_cfg.get("should_expose") is False:
                    er_disabled.setdefault(eid, set()).add(asst_name)
        entities[eid] = {
            "entity_id": eid,
            "name": str(item.get("name") or item.get("original_name") or eid).strip(),
            "area_id": aid,
            "area_name": areas.get(aid, ""),
            "device_id": did,
            "aliases": aliases,
            "labels": [str(x).strip() for x in (item.get("labels") or ()) if str(x).strip()],
            "exposed_assistants": sorted(er_exposed),
        }

    exposed_doc = _strip_ha_storage_wrapper(
        read_json_file(storage_dir / "homeassistant.exposed_entities", dict_only=True)
    )
    exposed_map = exposed_doc.get("exposed_entities")
    if isinstance(exposed_map, Mapping):
        for eid, cfg in exposed_map.items():
            if not isinstance(cfg, Mapping):
                continue
            assistants_map = cfg.get("assistants")
            if not isinstance(assistants_map, Mapping):
                continue
            enabled = {
                str(k)
                for k, v in assistants_map.items()
                if v is True or (isinstance(v, Mapping) and v.get("should_expose") is not False)
            }
            disabled = {
                str(k)
                for k, v in assistants_map.items()
                if v is False or (isinstance(v, Mapping) and v.get("should_expose") is False)
            }
            eid_s = str(eid)
            row = entities.setdefault(
                eid_s,
                {
                    "entity_id": eid_s,
                    "name": eid_s,
                    "area_id": "",
                    "area_name": "",
                    "device_id": "",
                    "aliases": [],
                    "labels": [],
                    "exposed_assistants": [],
                },
            )
            combined = (set(row.get("exposed_assistants") or ()) | enabled) - disabled - er_disabled.get(eid_s, set())
            row["exposed_assistants"] = sorted(combined)

    return {
        "storage_dir": str(storage_dir),
        "areas": areas,
        "entities": entities,
        "has_google_assistant_storage": (storage_dir / "google_assistant").is_file(),
    }


def collect_ha_entity_registry_records(
    hass: Any,
) -> list[tuple[str, str, str, str, bool]] | None:
    """Collect ``(entity_id, platform, domain, unique_id, is_disabled)`` on the event loop."""
    if hass is None:
        return None
    with suppress(Exception):
        from homeassistant.helpers import entity_registry as er

        reg = er.async_get(hass)
        entries: Any = getattr(getattr(reg, "entities", None), "values", None)
        if callable(entries):
            records: list[tuple[str, str, str, str, bool]] = []
            for ent in entries():
                eid = str(getattr(ent, "entity_id", "") or "").strip()
                plat = str(getattr(ent, "platform", "") or "").strip()
                uid = str(getattr(ent, "unique_id", "") or "").strip()
                dom = str(getattr(ent, "domain", "") or eid.partition(".")[0]).strip().lower()
                is_disabled = getattr(ent, "disabled_by", None) is not None
                if eid and "." in eid:
                    records.append((eid, plat, dom, uid, is_disabled))
            return records
    return None


def resolve_ha_aid_aliases(
    aid_allocations: Mapping[str, Any] | None,
    *,
    hass: Any = None,
    storage_dir: str | Path | None = None,
    records: Sequence[tuple[str, str, str, str, bool]] | None = None,
) -> dict[str, int]:
    """Enrich HA ``<platform>.<domain>.<unique_id> -> aid`` map with ``entity_id -> aid`` aliases."""
    out: dict[str, int] = {}
    if isinstance(aid_allocations, Mapping):
        for k, v in aid_allocations.items():
            ks = str(k or "").strip()
            if not ks:
                continue
            if isinstance(v, bool):
                continue
            with suppress(TypeError, ValueError):
                out[ks] = int(v)
    if not out:
        return out

    rec_list: list[tuple[str, str, str, str, bool]]
    if records is not None:
        rec_list = list(records)
    else:
        collected = collect_ha_entity_registry_records(hass) if hass is not None else None
        if collected:
            rec_list = collected
        else:
            rec_list = []
            sdir = Path(storage_dir) if storage_dir is not None else resolve_storage_dir(hass)
            ent_doc = _strip_ha_storage_wrapper(read_json_file(sdir / "core.entity_registry", dict_only=True))
            for item in ent_doc.get("entities") or ():
                if not isinstance(item, Mapping):
                    continue
                eid = str(item.get("entity_id") or "").strip()
                plat = str(item.get("platform") or "").strip()
                uid = str(item.get("unique_id") or "").strip()
                dom = eid.partition(".")[0].strip().lower() if "." in eid else ""
                is_disabled = item.get("disabled_by") is not None
                if eid and "." in eid:
                    rec_list.append((eid, plat, dom, uid, is_disabled))

    claimed_active_aids: set[int] = set()
    # Pass 1: exact <platform>.<domain>.<unique_id> -> entity_id (active rows first)
    for eid, plat, dom, uid, is_disabled in sorted(rec_list, key=lambda r: r[4]):
        if not (plat and dom and uid):
            continue
        pdu = f"{plat}.{dom}.{uid}"
        aid = out.get(pdu)
        if aid is None:
            continue
        if eid not in out:
            out[eid] = aid
        if not is_disabled:
            claimed_active_aids.add(aid)

    # Pass 2: UniHome expose_as_light converts switch.<uid> -> light.<uid> while preserving old switch AID
    for eid, plat, dom, uid, is_disabled in sorted(rec_list, key=lambda r: r[4]):
        if eid in out or plat != "unihome" or dom != "light" or not uid:
            continue
        sw_key = f"unihome.switch.{uid}"
        aid = out.get(sw_key)
        if aid is None or aid in claimed_active_aids:
            continue
        out[eid] = aid
        if not is_disabled:
            claimed_active_aids.add(aid)

    return out


__all__ = [
    "collect_ha_entity_registry_records",
    "extract_ha_assistant_metadata",
    "parse_ha_homekit_storage",
    "parse_homebridge_persist",
    "resolve_config_dir",
    "resolve_ha_aid_aliases",
    "resolve_storage_dir",
]
