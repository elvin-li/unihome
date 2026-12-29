"""Entity unique_id stability.

Unique ids are ``f"{did}_{EntityDesc.key}"`` and are frozen by ``tests/xa/test_golden_ids.py``.
When a key has to change on purpose, add a row to :data:`UNIQUE_ID_RENAMES` (every device) or
:data:`MODEL_KEY_RENAMES` (devices of one XG3 catalog model); on the next start
:func:`async_migrate_unique_ids` moves the registry entries, so entity ids, names, areas and
history stay with the entity.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from typing import Any

from .._util import device_config_entry_ids, entries_for_config_entry, iter_device_entries, iter_pairs, run_blocking
from ..const import DOMAIN

_LOG = logging.getLogger(__name__)
_GHOST_UID_RE = re.compile(r"^(?:miwifi\.[^_]+|.+\.s\d+)_[A-Za-z0-9_]+$")

# (HA platform, legacy key, current key). Retain rows across version skips.
UNIQUE_ID_RENAMES: tuple[tuple[str, str, str], ...] = ()

# (XG3 catalog model key, legacy key, current key). A row applies to devices whose model resolves
# to the catalog profile holding that key, because these keys stay valid on other models.
MODEL_KEY_RENAMES: tuple[tuple[str | int, str, str], ...] = (
    # AlexxIT/XiaomiGateway3 65f7249 -> 9d98b3a (elvin-li/unihome#142)
    (14746, "battery_level", "battery"),
    (20179, "no-one-duration", "no_one_duration"),
    (20179, "has-someone-duration", "has_someone_duration"),
    (5937, "anti_flick", "anti_flicker"),
    (13156, "radar_occupancy", "occupancy"),
    (13156, "radar_occupancy_duration", "has_someone_duration"),
    (13156, "radar_no_one_duration", "no_one_duration"),
    (13156, "radar_switch", "radar"),
    (23071, "has_one_duration", "has_someone_duration"),
    (16359, "indicator_light_mode_normal", "led_mode_normal"),
    (16359, "indicator_light_mode_special", "led_mode_special"),
    (9387, "main_ charging_state", "main_charging_state"),
    (9387, "sub_ charging_state", "sub_charging_state"),
    (16807, "occupy", "occupancy"),
    (15864, "occupy", "occupancy"),
    (20448, "Backlight", "backlight"),
    (4944, "night_light_enable", "night_light"),
    (13203, "battery_status", "charging_status"),
    (17687, "lowest_brightness", "min_brightness"),
    (11572, "Indicator Light Backlight", "backlight"),
    (11572, "Indicator Light Power Light", "led"),
    (11574, "Indicator Light Backlight", "backlight"),
    (11574, "Indicator Light Power Light", "led"),
    (11575, "Indicator Light Backlight", "backlight"),
    (11575, "Indicator Light Power Light", "led"),
    (21667, "target_temp", "ac_target_temp"),
    (21667, "fan_speed", "ac_fan_speed"),
    (14495, "relay_switch", "relay"),
    (21145, "power_on_status", "power_on_state"),
    (19506, "radar_enabled", "radar"),
    (16794, "curtain_style", "opening_direction"),
    (28561, "night_light_switch", "night_light"),
    # 6b0b78b: ES1 / Yeelight presence share one spec now
    (17160, "not_occupancy_duration", "absence_duration"),
    (10441, "not_occupancy_duration", "absence_duration"),
    # xiaomi.switch.2wpro2 used to resolve to 17768 through a UniHome alias; upstream has 21504
    (21504, "channel_1", "switch_1"),
    (21504, "channel_2", "switch_2"),
    (21504, "led", "indicator_light"),
)


def renamed_unique_id(unique_id: str, platform: str,
                      renames: Iterable[tuple[str, str, str]] = UNIQUE_ID_RENAMES) -> str | None:
    """New unique id for ``unique_id`` of an entity on ``platform``, or ``None``."""
    for plat, old, new in renames:
        if plat != platform or old == new:
            continue
        suffix = f"_{old}"
        if unique_id.endswith(suffix) and len(unique_id) > len(suffix):
            return unique_id[: -len(suffix)] + f"_{new}"
    return None


def _catalog_keys(models: Iterable[Any]) -> frozenset[Any]:
    """XG3 model keys of the catalog profiles ``models`` (model strings or pdids) resolve to."""
    from unihome.transports.gateway_root.converters import catalog

    keys: set[Any] = set()
    for m in models:
        if isinstance(m, str) and m.isascii() and m.isdigit():
            m = int(m)
        if m is None or m == "" or isinstance(m, bool):
            continue
        keys.add(m)
        hit = catalog.lookup(m)
        if hit is not None:
            keys.update(mi.model for mi in hit[0].models)
    return frozenset(keys)


def _registry_model(dev: Any) -> str:
    """Model id from a device registry ``model`` such as ``"Product Name (vendor.kind.x)"``."""
    raw = str(getattr(dev, "model", "") or "").strip()
    if raw.endswith(")") and "(" in raw:
        return raw[raw.rindex("(") + 1:-1].strip()
    return raw


async def _async_migrate_model_keys(hass: Any, entry: Any,
                                    renames: tuple[tuple[str | int, str, str], ...]) -> int:
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    old_keys = {old for _m, old, new in renames if old != new}
    if not old_keys:
        return 0
    reg, dev_reg = er.async_get(hass), dr.async_get(hass)
    hub = getattr(getattr(entry, "runtime_data", None), "hub", None)
    found: list[tuple[Any, str, str, tuple[Any, ...]]] = []
    for reg_entry in entries_for_config_entry(reg, entry.entry_id):
        if getattr(reg_entry, "platform", DOMAIN) != DOMAIN or not reg_entry.device_id:
            continue
        dev = dev_reg.async_get(reg_entry.device_id)
        uid = str(reg_entry.unique_id or "")
        for ns, did in iter_pairs(getattr(dev, "identifiers", ())):
            key = uid[len(did) + 1:] if ns == DOMAIN and did and uid.startswith(f"{did}_") else None
            if key in old_keys:
                info = hub.device(did) if hub is not None and callable(getattr(hub, "device", None)) else None
                extra = getattr(info, "extra", None) or {}
                models = tuple(m if isinstance(m, (str, int)) else None
                               for m in (getattr(info, "model", None), extra.get("pdid"), _registry_model(dev)))
                found.append((reg_entry, did, key, models))
                break
    if not found:
        return 0
    groups = {f[3] for f in found}
    resolved = await run_blocking(hass, lambda: {g: _catalog_keys(g) for g in groups})
    moved = 0
    for reg_entry, did, key, models in found:
        keys = resolved[models]
        new = next((n for m, o, n in renames if o == key and o != n and m in keys), None)
        if new is None:
            continue
        new_uid = f"{did}_{new}"
        if reg.async_get_entity_id(reg_entry.domain, DOMAIN, new_uid) is not None:
            _LOG.warning("not renaming %s: %s already exists", reg_entry.entity_id, new_uid)
            continue
        reg.async_update_entity(reg_entry.entity_id, new_unique_id=new_uid)
        moved += 1
    return moved


async def async_migrate_unique_ids(hass: Any, entry: Any,
                                   renames: Iterable[tuple[str, str, str]] = UNIQUE_ID_RENAMES,
                                   model_renames: Iterable[tuple[str | int, str, str]] = MODEL_KEY_RENAMES,
                                   ) -> int:
    """Rename this entry's registry entries per ``renames`` and ``model_renames``.

    Returns how many moved. Safe to run on every start: a moved entity no longer has the
    legacy key, and an existing target unique id is left alone (logged).
    """
    renames = tuple(renames)
    model_renames = tuple(model_renames)
    moved = await _async_migrate_model_keys(hass, entry, model_renames) if model_renames else 0
    if not renames:
        if moved:
            _LOG.info("moved %d entity id(s) to new unique ids", moved)
        return moved
    from homeassistant.helpers import entity_registry as er

    reg = er.async_get(hass)

    def update(reg_entry: Any) -> dict[str, Any] | None:
        nonlocal moved
        if getattr(reg_entry, "platform", DOMAIN) != DOMAIN:
            return None
        new = renamed_unique_id(reg_entry.unique_id, reg_entry.domain, renames)
        if new is None:
            return None
        if reg.async_get_entity_id(reg_entry.domain, DOMAIN, new) is not None:
            _LOG.warning("not renaming %s: %s already exists", reg_entry.entity_id, new)
            return None
        moved += 1
        return {"new_unique_id": new}

    await er.async_migrate_entries(hass, entry.entry_id, update)
    if moved:
        _LOG.info("moved %d entity id(s) to new unique ids", moved)
    return moved


async def async_prune_ghost_registry_entries(hass: Any, entry: Any) -> tuple[int, int]:
    """Remove stale ``<did>.sN`` and ``miwifi.*`` devices and entities from the registries."""
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er
    from unihome.transports.cloud.api import is_ghost_cloud_did

    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    entry_id = getattr(entry, "entry_id", None)

    for_dev_fn = getattr(dr, "async_entries_for_config_entry", None)
    if callable(for_dev_fn) and entry_id is not None:
        dev_entries = list(for_dev_fn(dev_reg, entry_id))
    else:
        dev_entries = []
        for d in iter_device_entries(dev_reg):
            ceids = device_config_entry_ids(d)
            if not ceids or entry_id is None or entry_id in ceids:
                dev_entries.append(d)

    ghost_dev_ids: list[str] = []
    for dev in dev_entries:
        for ns, ident in iter_pairs(getattr(dev, "identifiers", ())):
            if ns == DOMAIN and is_ghost_cloud_did(ident):
                ghost_dev_ids.append(dev.id)
                break

    ghost_dev_set = set(ghost_dev_ids)
    removed_entities = 0
    if entry_id is not None:
        for reg_entry in entries_for_config_entry(ent_reg, entry_id):
            if getattr(reg_entry, "platform", DOMAIN) != DOMAIN:
                continue
            uid = str(getattr(reg_entry, "unique_id", "") or "")
            if getattr(reg_entry, "device_id", None) in ghost_dev_set or ("." in uid and _GHOST_UID_RE.match(uid)):
                ent_reg.async_remove(reg_entry.entity_id)
                removed_entities += 1

    removed_devices = 0
    rm_dev = getattr(dev_reg, "async_remove_device", None)
    if callable(rm_dev):
        for dev_id in ghost_dev_ids:
            rm_dev(dev_id)
            removed_devices += 1

    if removed_devices or removed_entities:
        _LOG.info("pruned %d legacy ghost device(s) and %d entity(ies)", removed_devices, removed_entities)
    return removed_devices, removed_entities
