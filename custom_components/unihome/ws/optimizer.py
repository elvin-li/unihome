"""Lazy-loaded WebSocket commands for System Optimizer & HAOS memory/registry relief."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant

from .._util import update_entry_options
from ..const import DEFAULT_OPTIONS
from .common import _answer, make_ws_cmd


@make_ws_cmd("unihome/system_optimizer_scan", pass_rt=True)
async def ws_system_optimizer_scan(
    hass: HomeAssistant,
    connection: Any,
    msg: dict,
    rt: Any,
) -> None:
    """Scan process memory, C/Python allocators, registries, and HA config bloat."""

    async def _work() -> dict[str, Any]:
        from ..ecosystems.system_optimizer import async_scan_ha_system

        return await async_scan_ha_system(hass, rt)

    await _answer(connection, msg, _work, ((ValueError, "invalid_args"),))


@make_ws_cmd(
    "unihome/system_optimizer_apply",
    {
        vol.Optional("trim_memory", default=False): bool,
        vol.Optional("purge_deleted_registry", default=False): bool,
        vol.Optional("disable_entry_ids", default=list): [str],
        vol.Optional("enable_entry_ids", default=list): [str],
        vol.Optional("apply_recommended_safe", default=False): bool,
        vol.Optional("adopt_switch_as_x", default=False): bool,
        vol.Optional("adopt_router_wan", default=False): bool,
        vol.Optional("install_stub_domains", default=list): [str],
        vol.Optional("remove_stub_domains", default=list): [str],
        vol.Optional("archive_custom_components", default=list): [str],
    },
    pass_rt=True,
)
async def ws_system_optimizer_apply(
    hass: HomeAssistant,
    connection: Any,
    msg: dict,
    rt: Any,
) -> None:
    """Apply safe memory trim, orphan registry cleanup, stubs, archival, or takeovers."""

    async def _work() -> dict[str, Any]:
        from ..ecosystems.system_optimizer import async_apply_ha_optimization

        return await async_apply_ha_optimization(
            hass,
            rt,
            {
                "trim_memory": bool(msg.get("trim_memory", False)),
                "purge_deleted_registry": bool(msg.get("purge_deleted_registry", False)),
                "disable_entry_ids": list(msg.get("disable_entry_ids") or ()),
                "enable_entry_ids": list(msg.get("enable_entry_ids") or ()),
                "apply_recommended_safe": bool(msg.get("apply_recommended_safe", False)),
                "adopt_switch_as_x": bool(msg.get("adopt_switch_as_x", False)),
                "adopt_router_wan": bool(msg.get("adopt_router_wan", False)),
                "install_stub_domains": list(msg.get("install_stub_domains") or ()),
                "remove_stub_domains": list(msg.get("remove_stub_domains") or ()),
                "archive_custom_components": list(msg.get("archive_custom_components") or ()),
            },
        )

    await _answer(connection, msg, _work, ((ValueError, "invalid_args"),))


@make_ws_cmd(
    "unihome/system_optimizer_config",
    {
        vol.Optional("auto_trim_enabled"): bool,
        vol.Optional("trim_interval_hours"): int,
    },
    pass_rt=True,
)
async def ws_system_optimizer_config(
    hass: HomeAssistant,
    connection: Any,
    msg: dict,
    rt: Any,
) -> None:
    """Persist periodic auto-trim preferences and reconfigure the runtime scheduler."""

    async def _work() -> dict[str, Any]:
        default_cfg = dict(DEFAULT_OPTIONS["system_optimizer"])
        cur_raw = rt.option("system_optimizer") if callable(getattr(rt, "option", None)) else None
        cfg: dict[str, Any] = {
            **default_cfg,
            **(dict(cur_raw) if isinstance(cur_raw, Mapping) else {}),
        }
        if "auto_trim_enabled" in msg:
            cfg["auto_trim_enabled"] = bool(msg["auto_trim_enabled"])
        if "trim_interval_hours" in msg:
            raw_h = msg["trim_interval_hours"]
            if isinstance(raw_h, bool):
                raise ValueError("trim_interval_hours must be an integer")
            try:
                cfg["trim_interval_hours"] = max(1, min(168, int(raw_h)))
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("trim_interval_hours must be an integer") from exc

        entry = getattr(rt, "entry", None)
        if entry is not None:
            update_entry_options(hass, entry, system_optimizer=cfg)
        reconf = getattr(rt, "reconfigure_auto_trim", None)
        if callable(reconf):
            reconf()
        return {"ok": True, "system_optimizer": cfg}

    await _answer(connection, msg, _work, ((ValueError, "invalid_args"),))




@make_ws_cmd(
    "unihome/proactive_diagnostics",
    {
        vol.Optional("ambient_temp_c"): vol.Any(int, float, None),
    },
    pass_rt=True,
)
async def ws_proactive_diagnostics(
    hass: HomeAssistant,
    connection: Any,
    msg: dict,
    rt: Any,
) -> None:
    """Compute proactive battery cold-sag, coverage blindspots, consumables, TOU valley, and HAP shard diagnostics."""

    async def _work() -> dict[str, Any]:
        import math

        from ..ecosystems.proactive_diagnostics import async_collect_proactive_diagnostics

        raw_t = msg.get("ambient_temp_c")
        amb: float | None = None
        if isinstance(raw_t, (int, float)) and not isinstance(raw_t, bool):
            try:
                val = float(raw_t)
            except OverflowError:
                raise ValueError("ambient_temp_c must be finite") from None
            if not math.isfinite(val):
                raise ValueError("ambient_temp_c must be finite")
            amb = val
        return await async_collect_proactive_diagnostics(hass, rt, ambient_temp_c=amb)

    await _answer(connection, msg, _work, ((ValueError, "invalid_args"),))


OPTIMIZER_COMMANDS = (
    ws_system_optimizer_scan,
    ws_system_optimizer_apply,
    ws_system_optimizer_config,
    ws_proactive_diagnostics,
)

__all__ = [
    "OPTIMIZER_COMMANDS",
    "ws_system_optimizer_apply",
    "ws_system_optimizer_config",
    "ws_proactive_diagnostics",
    "ws_system_optimizer_scan",
]
