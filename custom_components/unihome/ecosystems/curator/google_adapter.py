"""Google Assistant & Gemini Home curation adapter (YAML + Nabu Casa/Assist dual-mode)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from unihome.net import jsonwire
import logging
from typing import Any

from ..bridges import KNOWN_EXPOSURE_ASSISTANTS, inspect_native_exposure
from .engine import CurateOptions, EntityRecord, curate_entities, is_blocked_by_registry
from .mapping_rules import apply_user_overrides as _apply_overrides
from .matter_adapter import detect_three_way_overlaps, resolve_matter_exposed_eids
from .room_mapping import build_room_mapping_with_prefs
from .store import CuratorStore, _clone_json

_LOG = logging.getLogger(__name__)

# Exact match to homeassistant.components.google_assistant.const.DEFAULT_EXPOSED_DOMAINS (22 domains)
_FALLBACK_GA_DEFAULT_DOMAINS: tuple[str, ...] = (
    "alarm_control_panel",
    "binary_sensor",
    "climate",
    "cover",
    "event",
    "fan",
    "group",
    "humidifier",
    "input_boolean",
    "input_select",
    "lawn_mower",
    "light",
    "lock",
    "media_player",
    "scene",
    "script",
    "select",
    "sensor",
    "switch",
    "vacuum",
    "valve",
    "water_heater",
)
_YAML_SPECIAL_CHARS = frozenset(":#{}[],&*?|<>=!%@`\"'\\\n\r")
_YAML_RESERVED = frozenset({"true", "false", "yes", "no", "on", "off", "null", "~"})


def _ga_default_exposed_domains() -> tuple[str, ...]:
    try:
        from homeassistant.components.google_assistant.const import DEFAULT_EXPOSED_DOMAINS

        return tuple(sorted(str(x) for x in DEFAULT_EXPOSED_DOMAINS))
    except Exception:
        return _FALLBACK_GA_DEFAULT_DOMAINS


def _yaml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value).strip()
    if not text or text.lower() in _YAML_RESERVED or any(c in _YAML_SPECIAL_CHARS for c in text):
        return jsonwire.dumps_compact(text, ensure_ascii=False)
    if text[0] in "-?:@`|>!&*#%{}[]\"'":
        return jsonwire.dumps_compact(text, ensure_ascii=False)
    return jsonwire.dumps_compact(text, ensure_ascii=False) if any(ord(c) > 127 for c in text) else text


def _read_yaml_ga_config(hass: Any) -> dict[str, Any]:
    if hass is None:
        return {}
    data = getattr(hass, "data", None)
    if isinstance(data, Mapping):
        ga = data.get("google_assistant")
        if isinstance(ga, Mapping):
            # Support both direct dict and {DATA_CONFIG: dict}
            if "project_id" in ga or "expose_by_default" in ga or "entity_config" in ga:
                return dict(ga)
            for v in ga.values():
                if isinstance(v, Mapping) and "project_id" in v:
                    return dict(v)
        # Try entry.runtime_data if google_assistant component loaded
        ce = getattr(hass, "config_entries", None)
        if ce is not None and hasattr(ce, "async_entries"):
            for e in ce.async_entries("google_assistant") or ():
                rt = getattr(e, "runtime_data", None)
                if isinstance(rt, Mapping):
                    return dict(rt)
                cfg = getattr(rt, "config", None) or getattr(rt, "_config", None)
                if isinstance(cfg, Mapping):
                    return dict(cfg)
                if hasattr(rt, "project_id"):
                    return {
                        "project_id": getattr(rt, "project_id", ""),
                        "expose_by_default": getattr(rt, "expose_by_default", True),
                        "exposed_domains": list(getattr(rt, "exposed_domains", ()) or ()),
                        "entity_config": dict(getattr(rt, "entity_config", None) or {}),
                        "report_state": getattr(rt, "report_state", False),
                    }
    return {}


def _detect_google_modes(hass: Any) -> dict[str, Any]:
    yaml_cfg = _read_yaml_ga_config(hass)
    ce = getattr(hass, "config_entries", None)
    ga_entries: list[Any] = []
    if ce is not None and hasattr(ce, "async_entries"):
        try:
            ga_entries = [
                e for e in (ce.async_entries("google_assistant") or ())
                if getattr(e, "source", None) != "ignore"
            ]
        except Exception:
            ga_entries = []
    has_yaml = bool(yaml_cfg) or any(getattr(e, "source", None) == "import" for e in ga_entries)
    exposure = inspect_native_exposure(hass)
    has_cloud = bool(exposure.get("cloud", {}).get("configured") or exposure.get("cloud", {}).get("logged_in"))
    has_exposed_store = bool(exposure.get("exposed_entities_available"))
    mode = "yaml" if has_yaml and not has_cloud else ("exposed_entities" if (has_cloud or has_exposed_store) else "yaml")
    if has_yaml and (has_cloud or has_exposed_store):
        mode = "dual"
    has_service_account = bool(yaml_cfg.get("service_account") or yaml_cfg.get("service_account_json"))
    svcs = getattr(hass, "services", None) if hass is not None else None
    has_req_sync = bool(svcs is not None and hasattr(svcs, "has_service") and svcs.has_service("google_assistant", "request_sync"))
    project_id = str(
        yaml_cfg.get("project_id")
        or (ga_entries[0].data.get("project_id") if ga_entries and isinstance(getattr(ga_entries[0], "data", None), Mapping) else "")
        or (getattr(ga_entries[0], "title", "") if ga_entries else "")
        or "<your-gcp-project-id>"
    ).strip()
    return {
        "mode": mode,
        "has_yaml": has_yaml,
        "has_exposed_store": has_exposed_store,
        "has_cloud": has_cloud,
        "yaml_cfg": yaml_cfg,
        "project_id": project_id,
        "has_service_account": has_service_account,
        "has_request_sync": has_req_sync,
        "exposure": exposure,
    }


def _evaluate_current_yaml_exposed(
    yaml_cfg: Mapping[str, Any],
    records: Mapping[str, EntityRecord],
) -> tuple[list[str], list[str], bool]:
    """Evaluate which active entities YAML google_assistant currently exposes."""
    expose_by_default = bool(yaml_cfg.get("expose_by_default", True))
    raw_domains = yaml_cfg.get("exposed_domains")
    domains = (
        tuple(str(d).strip().lower() for d in raw_domains if str(d).strip())
        if isinstance(raw_domains, (list, tuple, set)) and raw_domains
        else _ga_default_exposed_domains()
    )
    dom_set = set(domains)
    ec_raw = yaml_cfg.get("entity_config")
    ec_map = ec_raw if isinstance(ec_raw, Mapping) else {}

    leaked: list[str] = []
    for eid, rec in records.items():
        if rec.disabled_by or rec.hidden_by or rec.entity_category in ("config", "diagnostic"):
            continue
        ent_cfg = ec_map.get(eid) if isinstance(ec_map.get(eid), Mapping) else {}
        explicit_expose = ent_cfg.get("expose") if isinstance(ent_cfg, Mapping) else None
        if explicit_expose is False:
            continue
        if explicit_expose is True or (expose_by_default and rec.domain in dom_set):
            leaked.append(eid)
    leaked.sort()
    return leaked, sorted(domains), expose_by_default


def render_google_assistant_yaml(
    *,
    project_id: str,
    report_state: bool = False,
    has_service_account: bool = False,
    secure_devices_pin: str = "",
    final_eids: Iterable[str],
    records: Mapping[str, EntityRecord],
    existing_entity_config: Mapping[str, Any] | None = None,
) -> str:
    """Render clean, properly escaped HA ``google_assistant:`` YAML configuration."""
    lines = [
        "google_assistant:",
        f"  project_id: {_yaml_scalar(project_id or '<your-gcp-project-id>')}",
        f"  report_state: {'true' if report_state else 'false'}",
    ]
    if has_service_account:
        lines.append("  # service_account: !include SERVICE_ACCOUNT.JSON  # 保留既有服务账号")
    lines.extend([
        "  expose_by_default: false",
        "  entity_config:",
    ])
    if secure_devices_pin:
        lines.insert(3, f"  secure_devices_pin: {_yaml_scalar(secure_devices_pin)}")

    ec_prev = existing_entity_config if isinstance(existing_entity_config, Mapping) else {}
    for eid in sorted(final_eids):
        rec = records.get(eid)
        if rec is None:
            continue
        prev = ec_prev.get(eid) if isinstance(ec_prev.get(eid), Mapping) else {}
        name = str(prev.get("name") or rec.clean_name or rec.name).strip()
        room = str(rec.target_room or prev.get("room") or rec.ha_area_name or "").strip()
        aliases = list(rec.aliases)
        lines.append(f"    {eid}:")
        lines.append("      expose: true")
        if name:
            lines.append(f"      name: {_yaml_scalar(name)}")
        if room:
            lines.append(f"      room: {_yaml_scalar(room)}")
        if aliases:
            lines.append("      aliases:")
            for al in aliases:
                lines.append(f"        - {_yaml_scalar(al)}")
    return "\n".join(lines) + "\n"


def render_customize_outlet_yaml(warnings: Iterable[Mapping[str, Any]]) -> str:
    items = list(warnings)
    if not items:
        return ""
    lines = ["homeassistant:", "  customize:"]
    for item in items:
        dc = str(item.get("recommended_device_class") or "outlet").strip() or "outlet"
        lines.append(f"    {item['entity_id']}:")
        lines.append(f"      device_class: {dc}")
    return "\n".join(lines) + "\n"


async def _async_plan_google_internal(
    hass: Any,
    options: CurateOptions,
    store: CuratorStore,
) -> tuple[dict[str, Any], dict[str, EntityRecord], dict[str, Any]]:
    """Build Google Assistant plan alongside reusable curation context for apply."""
    saved_rm = await store.async_get_room_mapping()
    prefs = await store.async_get_prefs()
    rm_data = build_room_mapping_with_prefs(hass, saved_rm, prefs)
    rm_by_id = rm_data["by_area_id"]

    curated = curate_entities(hass, options, rm_by_id)
    records: dict[str, EntityRecord] = curated["records"]
    included: list[EntityRecord] = curated["included"]
    excluded: list[EntityRecord] = curated["excluded"]

    modes = _detect_google_modes(hass)
    yaml_cfg: dict[str, Any] = modes["yaml_cfg"]
    yaml_current, current_domains, expose_by_default = _evaluate_current_yaml_exposed(yaml_cfg, records)
    cloud_current = list((modes["exposure"].get("assistants") or {}).get("cloud.google_assistant", {}).get("entity_ids") or ())
    current_eids = sorted(set(yaml_current) | set(cloud_current))
    current_set = set(current_eids)

    rec_eids = sorted(r.entity_id for r in included)
    rec_set = set(rec_eids)

    matter_eids = resolve_matter_exposed_eids(hass)
    three_way = detect_three_way_overlaps(
        hass,
        google_eids=rec_set,
        matter_eids=matter_eids,
    )

    yaml_text = render_google_assistant_yaml(
        project_id=modes["project_id"],
        report_state=bool(yaml_cfg.get("report_state", False)),
        has_service_account=bool(modes["has_service_account"]),
        secure_devices_pin=str(yaml_cfg.get("secure_devices_pin") or ""),
        final_eids=rec_eids,
        records=records,
        existing_entity_config=yaml_cfg.get("entity_config"),
    )
    customize_yaml = render_customize_outlet_yaml(curated["device_class_warnings"])

    sync_hint = (
        "已检测到 service_account，应用后可调用 google_assistant.request_sync 自动刷新。"
        if (modes["has_service_account"] and modes["has_request_sync"])
        else '未配置 GCP service_account，更新配置后请对 Google 音箱或 Gemini 说："Hey Google, sync my devices"。'
    )
    snapshots = await store.async_list_snapshots("google_assistant")

    plan = {
        "ok": True,
        "target": "google_assistant",
        "mode": modes["mode"],
        "project_id": modes["project_id"],
        "expose_by_default": expose_by_default,
        "exposed_domains_before": current_domains,
        "before_count": len(current_eids),
        "before_domain_count": len(current_domains) if expose_by_default else len({e.split(".")[0] for e in current_eids}),
        "after_count": len(rec_eids),
        "current_entity_ids": current_eids,
        "recommended_entity_ids": rec_eids,
        "diff": {
            "kept": sorted(current_set & rec_set),
            "added": sorted(rec_set - current_set),
            "removed": sorted(current_set - rec_set),
        },
        "items": [r.to_dict() for r in included] + [r.to_dict() for r in excluded],
        "included_items": [r.to_dict() for r in included],
        "excluded_items": [r.to_dict() for r in excluded],
        "counts": curated["counts"],
        "critical_power_items": curated["critical_power_items"],
        "device_class_warnings": curated["device_class_warnings"],
        "switch_as_x_warnings": curated["switch_as_x_warnings"],
        "three_way_overlaps": three_way,
        "yaml_preview": yaml_text,
        "customize_outlet_yaml": customize_yaml,
        "has_service_account": bool(modes["has_service_account"]),
        "has_request_sync": bool(modes["has_request_sync"]),
        "can_hot_apply": bool(modes["has_exposed_store"]),
        "sync_hint": sync_hint,
        "room_mapping": rm_data["rooms"],
        "google_room_lang": rm_data["google_room_lang"],
        "homekit_room_lang": rm_data["homekit_room_lang"],
        "matter_room_lang": rm_data["matter_room_lang"],
        "prefs": prefs,
        "snapshots": snapshots,
    }
    return plan, records, modes


async def async_plan_google(
    hass: Any,
    options: CurateOptions,
    store: CuratorStore,
) -> dict[str, Any]:
    """Build dry-run plan for Google Assistant / Gemini Home."""
    plan, _, _ = await _async_plan_google_internal(hass, options, store)
    return plan


async def async_apply_google(
    hass: Any,
    options: CurateOptions,
    store: CuratorStore,
    *,
    dry_run: bool = True,
    overrides: Mapping[str, Any] | None = None,
    sync_aliases: bool = False,
    auto_request_sync: bool = False,
) -> dict[str, Any]:
    """Apply or dry-run Google Assistant curation."""
    plan, records, modes = await _async_plan_google_internal(hass, options, store)

    final_eids, rejected_overrides = _apply_overrides(
        plan["recommended_entity_ids"], records, overrides
    )
    final_set = set(final_eids)
    current_set = set(plan["current_entity_ids"])

    final_dc_warnings: list[dict[str, Any]] = []
    for eid in final_eids:
        rec = records.get(eid)
        if rec is not None and rec.domain == "switch" and rec.recommended_type == "outlet" and rec.device_class != "outlet":
            final_dc_warnings.append({
                "entity_id": rec.entity_id,
                "name": rec.clean_name or rec.name,
                "area": rec.ha_area_name,
                "current_device_class": rec.device_class or "none",
                "recommended_device_class": "outlet",
            })

    yaml_cfg: dict[str, Any] = modes["yaml_cfg"]
    yaml_text = render_google_assistant_yaml(
        project_id=modes["project_id"],
        report_state=bool(yaml_cfg.get("report_state", False)),
        has_service_account=bool(modes["has_service_account"]),
        secure_devices_pin=str(yaml_cfg.get("secure_devices_pin") or ""),
        final_eids=final_eids,
        records=records,
        existing_entity_config=yaml_cfg.get("entity_config"),
    )
    customize_yaml = render_customize_outlet_yaml(final_dc_warnings)

    result = {
        **plan,
        "dry_run": bool(dry_run),
        "after_count": len(final_eids),
        "recommended_entity_ids": final_eids,
        "diff": {
            "kept": sorted(current_set & final_set),
            "added": sorted(final_set - current_set),
            "removed": sorted(current_set - final_set),
        },
        "device_class_warnings": final_dc_warnings,
        "customize_outlet_yaml": customize_yaml,
        "rejected_overrides": rejected_overrides,
        "yaml_preview": yaml_text,
        "request_sync_called": False,
    }

    if dry_run:
        result["applied"] = False
        result["reason"] = "dry_run"
        return result

    if not modes["has_exposed_store"]:
        # Self-hosted YAML google_assistant cannot safely overwrite configuration.yaml dynamically;
        # return YAML + optionally invoke request_sync if service_account is configured.
        if auto_request_sync and modes["has_service_account"] and modes["has_request_sync"]:
            await hass.services.async_call("google_assistant", "request_sync", {}, blocking=True)
            result["request_sync_called"] = True
        result["applied"] = False
        result["mode_applied"] = "yaml_only"
        result["reason"] = "yaml_copy_required"
        return result

    from homeassistant.components.homeassistant import exposed_entities as ee

    prev_settings = _clone_json(dict(ee.async_get_assistant_settings(hass, "cloud.google_assistant") or {}))
    snap = await store.async_save_snapshot(
        "google_assistant",
        entry_id="",
        mode="exposed_entities",
        previous_data={"assistant": "cloud.google_assistant", "settings": prev_settings},
        summary={"before_count": plan["before_count"], "after_count": len(final_eids)},
    )

    # Expose final whitelist and unexpose previously exposed extras
    all_target_eids = set(prev_settings) | set(current_set) | final_set
    for eid in sorted(all_target_eids):
        want = eid in final_set
        rec = records.get(eid)
        if want and rec is not None and is_blocked_by_registry(rec) is not None:
            want = False
        ee.async_expose_entity(hass, "cloud.google_assistant", eid, want)

    if sync_aliases:
        from homeassistant.helpers import entity_registry as er

        ent_reg = er.async_get(hass)
        has_get = hasattr(ent_reg, "async_get")
        for eid in final_eids:
            rec = records.get(eid)
            if rec is None or not rec.aliases:
                continue
            if has_get and ent_reg.async_get(eid) is None:
                continue
            try:
                ent_reg.async_update_entity(eid, aliases=list(rec.aliases))
            except Exception as err:
                _LOG.debug("sync_aliases skipped %s: %s", eid, err)

    if auto_request_sync and modes["has_request_sync"]:
        await hass.services.async_call("google_assistant", "request_sync", {}, blocking=True)
        result["request_sync_called"] = True

    result["applied"] = True
    result["mode_applied"] = "exposed_entities"
    result["snapshot_id"] = snap["snapshot_id"]
    result["snapshots"] = await store.async_list_snapshots("google_assistant")
    return result


async def async_rollback_google(
    hass: Any,
    snapshot: Mapping[str, Any],
) -> dict[str, Any]:
    """Restore ``cloud.google_assistant`` exposure state from *snapshot*."""
    prev = snapshot.get("previous_data")
    if not isinstance(prev, Mapping):
        return {"ok": False, "reason": "invalid_snapshot_data", "snapshot_id": snapshot.get("snapshot_id")}
    assistant = str(prev.get("assistant") or "cloud.google_assistant")
    if assistant not in KNOWN_EXPOSURE_ASSISTANTS:
        assistant = "cloud.google_assistant"
    settings = prev.get("settings")
    if not isinstance(settings, Mapping):
        return {"ok": False, "reason": "invalid_snapshot_data", "snapshot_id": snapshot.get("snapshot_id")}
    from homeassistant.components.homeassistant import exposed_entities as ee

    cur_settings = dict(ee.async_get_assistant_settings(hass, assistant) or {})
    for eid in sorted(set(cur_settings) | set(settings)):
        row = settings.get(eid)
        want = bool(row.get("should_expose")) if isinstance(row, Mapping) else False
        ee.async_expose_entity(hass, assistant, eid, want)

    return {
        "ok": True,
        "target": "google_assistant",
        "snapshot_id": snapshot.get("snapshot_id"),
    }
