# ruff: noqa: E402, F401, F811, F821, F822
"""On-demand ESPHome API manager matching low-memory idle disconnect design."""

from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part


import asyncio
import contextlib
from collections.abc import Callable, Iterator, MutableMapping
from dataclasses import dataclass, field
import ipaddress
import logging
import math
import os
from pathlib import Path
import re
import stat
import time
from types import MappingProxyType
from typing import Any

from unihome.ble.ad import (
    Advertisement,
    _uuid_to_u16,
    mac_from_int,
    parse_ad_structures,
    parse_relevant_ad_structures,
)
from unihome.net.engine import finish_cleanup, spawn_bg_task
_load_split_part('_manager_part_3', globals())
_load_split_part('_manager_part_4', globals())


_load_split_part('_manager_esphomemanager_1_1', globals())
_load_split_part('_manager_esphomemanager_2_2', globals())
class EspHomeManager(_EspHomeManagerSplitMixin1, _EspHomeManagerSplitMixin2):
    """Manage persistent or on-demand ESPHome connections and idle disconnects."""
    def __init__(
        self,
        *,
        idle_ttl_s: float = DEFAULT_IDLE_TTL_S,
        persistent: bool = False,
        zeroconf_instance: Any = None,
        client_factory: Callable[[EspHomeNodeSpec], Any] | None = None,
        reconnect_retry_s: float = 5.0,
        ble_adv_callback: Callable[[Any], Any] | None = None,
        tracked_addrs: set[int] | frozenset[int] | Callable[[], set[int] | frozenset[int]] | None = None,
    ) -> None:
        self._idle_ttl_s = max(10.0, float(idle_ttl_s))
        self._persistent = bool(persistent)
        self._persistent_started = False
        self._zeroconf_instance = zeroconf_instance
        self._client_factory = client_factory
        self._reconnect_retry_s = max(0.05, float(reconnect_retry_s))
        self._ble_adv_callback = ble_adv_callback
        self._tracked_addrs = tracked_addrs
        self._nodes: dict[str, _NodeRuntime] = {}
        self._reaper_task: asyncio.Task[None] | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._state_listeners: set[Callable[[str, int, Any], Any]] = set()
        self._node_listeners: set[Callable[[str, bool], Any]] = set()
        self._ble_adv_listeners: set[Callable[[Any], Any]] = set()
        self._state_listeners_snap: tuple[Callable[[str, int, Any], Any], ...] = ()
        self._node_listeners_snap: tuple[Callable[[str, bool], Any], ...] = ()
        self._ble_adv_listeners_snap: tuple[Callable[[Any], Any], ...] = ()


def _norm_yaml_path(path: str | None) -> str:
    p = str(path or "").strip()
    return os.path.normpath(p) if p else ""


def merge_esphome_specs(
    options: dict[str, Any] | None,
    yaml_specs: list[EspHomeNodeSpec],
) -> list[EspHomeNodeSpec]:
    """Merge HA-stored ESPHome node overrides with discovered YAML specs.

    Configured values in ``options["esphome"]["nodes"]`` (such as live ``host``,
    ``mac``, ``noise_psk``, ``password``, ``friendly_name``) override YAML defaults
    and deduplicate matching YAML specs.
    """
    esp_opt = (options or {}).get("esphome")
    nodes_cfg = esp_opt.get("nodes") if isinstance(esp_opt, dict) else None
    ignored_raw = esp_opt.get("ignored_nodes") if isinstance(esp_opt, dict) else None
    ignored_ids = {
        str(x).strip().lower()
        for x in (ignored_raw or ())
        if str(x).strip()
    }

    def _is_ignored(ys: EspHomeNodeSpec) -> bool:
        return bool(
            ignored_ids
            and (
                (ys.node_id or "").strip().lower() in ignored_ids
                or (ys.name or "").strip().lower() in ignored_ids
            )
        )

    if not nodes_cfg:
        return [ys for ys in yaml_specs if not _is_ignored(ys)]

    by_path: dict[str, EspHomeNodeSpec] = {}
    by_id: dict[str, EspHomeNodeSpec] = {}
    for ys in yaml_specs:
        np = _norm_yaml_path(ys.yaml_path)
        if np:
            by_path[np] = ys
        if ys.node_id:
            by_id[ys.node_id] = ys
        if ys.name:
            by_id.setdefault(ys.name, ys)

    claimed: set[int] = set()
    merged: list[EspHomeNodeSpec] = []

    for cfg in nodes_cfg:
        if not isinstance(cfg, dict):
            continue
        cfg_path = _norm_yaml_path(cfg.get("yaml_path"))
        cfg_nid = str(cfg.get("node_id") or "").strip()
        cfg_name = str(cfg.get("name") or "").strip()
        ys = by_path.get(cfg_path) or by_id.get(cfg_nid) or by_id.get(cfg_name)
        if ys is not None:
            claimed.add(id(ys))

        node_id = cfg_nid or cfg_name or (ys.node_id if ys else "")
        if not node_id:
            continue
        name = cfg_name or (ys.name if ys else node_id)
        friendly_name = str(cfg.get("friendly_name") or (ys.friendly_name if ys else name)).strip()
        host = str(cfg.get("host") or (ys.host if ys else "")).strip()
        port = int(cfg.get("port") or (ys.port if ys else 6053) or 6053)
        noise_psk = (
            cfg.get("noise_psk")
            if cfg.get("noise_psk") is not None
            else (ys.noise_psk if ys else None)
        )
        password = str(
            cfg.get("password")
            if cfg.get("password") is not None
            else (ys.password if ys else "")
        )
        project = str(cfg.get("project") or (ys.project if ys else ""))
        yaml_path = str(cfg.get("yaml_path") or (ys.yaml_path if ys else ""))
        ha_entry_id = str(cfg.get("ha_entry_id") or (ys.ha_entry_id if ys else ""))
        mac = str(cfg.get("mac") or (ys.mac if ys else "")).strip().upper()

        merged.append(
            EspHomeNodeSpec(
                node_id=node_id,
                name=name,
                friendly_name=friendly_name,
                host=host,
                port=port,
                noise_psk=noise_psk,
                password=password,
                project=project,
                yaml_path=yaml_path,
                ha_entry_id=ha_entry_id,
                mac=mac,
            )
        )

    merged.extend(ys for ys in yaml_specs if id(ys) not in claimed and not _is_ignored(ys))

    return merged
