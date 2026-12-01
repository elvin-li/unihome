"""Entity unique_id stability (P0-4).

Unique ids are ``f"{did}_{EntityDesc.key}"`` and are frozen by ``tests/xa/test_golden_ids.py``.
When a key has to change on purpose, add a row to :data:`UNIQUE_ID_RENAMES`; on the next start
:func:`async_migrate_unique_ids` moves the registry entries, so entity ids, names, areas and
history stay with the entity.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from .const import DOMAIN

_LOG = logging.getLogger(__name__)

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
