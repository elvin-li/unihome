"""Entity unique_id stability (P0-4).

Unique ids are ``f"{did}_{EntityDesc.key}"`` and are frozen by ``tests/xa/test_golden_ids.py``.
When a key has to change on purpose, add a row to :data:`UNIQUE_ID_RENAMES`; on the next start
:func:`async_migrate_unique_ids` moves the registry entries, so entity ids, names, areas and
history stay with the entity.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping
from typing import Any

from .const import DOMAIN

_LOG = logging.getLogger(__name__)
_GHOST_UID_RE = re.compile(r"^(?:miwifi\.[^_]+|.+\.s\d+)_[A-Za-z0-9_]+$")

# (HA platform, old key, new key). Keep old rows: a user may skip versions.
UNIQUE_ID_RENAMES: tuple[tuple[str, str, str], ...] = ()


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


async def async_migrate_unique_ids(hass: Any, entry: Any,
                                   renames: Iterable[tuple[str, str, str]] = UNIQUE_ID_RENAMES) -> int:
    """Rename this entry's registry entries per ``renames``. Returns how many moved."""
    renames = tuple(renames)
    if not renames:
        return 0
    from homeassistant.helpers import entity_registry as er

    reg = er.async_get(hass)
    moved = 0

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
    """Remove stale ``<did>.sN`` and ``miwifi.*`` devices and entities left by older versions."""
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
        devices_map = getattr(dev_reg, "devices", None)
        vals = devices_map.values() if isinstance(devices_map, Mapping) else ()
        dev_entries = [
            d for d in vals
            if not getattr(d, "config_entries", None)
            or entry_id is None
            or entry_id in d.config_entries
        ]

    ghost_dev_ids: list[str] = []
    for dev in dev_entries:
        for ident in getattr(dev, "identifiers", ()) or ():
            if (
                isinstance(ident, (tuple, list))
                and len(ident) >= 2
                and ident[0] == DOMAIN
                and isinstance(ident[1], str)
                and is_ghost_cloud_did(ident[1])
            ):
                ghost_dev_ids.append(dev.id)
                break

    ghost_dev_set = set(ghost_dev_ids)
    removed_entities = 0
    if entry_id is not None:
        for reg_entry in list(er.async_entries_for_config_entry(ent_reg, entry_id)):
            if getattr(reg_entry, "platform", DOMAIN) != DOMAIN:
                continue
            uid = str(getattr(reg_entry, "unique_id", "") or "")
            if getattr(reg_entry, "device_id", None) in ghost_dev_set or _GHOST_UID_RE.match(uid):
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
