"""On-demand ESPHome API manager matching low-memory idle disconnect design."""

from __future__ import annotations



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
_LOG = logging.getLogger(__name__)
DEFAULT_IDLE_TTL_S = 120.0
CONNECT_TIMEOUT_S = 10.0
_MAX_YAML_BYTES = 512 * 1024
_UNSET = object()
SWITCH_ALLOWED: tuple[str, ...] = ("A1.开关",)
_AUX_CARD_SWITCH_TOKENS: tuple[str, ...] = (
    "按键锁",
    "童锁",
    "child_lock",
    "button_lock",
    "key_lock",
    "lock",
    "led",
    "指示灯",
    "indicator",
    "backlight",
    "背光",
    "buzzer",
    "蜂鸣",
    "beep",
    "adaptive",
    "自适应",
    "校准",
    "calibration",
    "abc",
)
_BLOCKED_SWITCH_TOKENS: tuple[str, ...] = (
    "restart",
    "reboot",
    "factory",
    "reset",
    "safe_mode",
    "shutdown",
    "ota",
    "diagnostic",
)
def _is_switch_blocked(entity_name: str, meta: dict[str, Any] | None) -> bool:
    low_name = entity_name.strip().lower()
    low_oid = str((meta or {}).get("object_id") or "").strip().lower()
    if any(tok in low_name or tok in low_oid for tok in _BLOCKED_SWITCH_TOKENS):
        return True
    if meta is not None:
        ecat = meta.get("entity_category")
        if ecat in (1, 2, "config", "diagnostic"):
            return True
        if str(meta.get("device_class") or "").strip().lower() == "restart":
            return True
    return False
def _is_switch_allowed(entity_name: str, meta: dict[str, Any] | None) -> bool:
    if _is_switch_blocked(entity_name, meta):
        return False
    if entity_name in SWITCH_ALLOWED:
        return True
    return meta is not None and meta.get("kind") == "SwitchInfo"
def _is_card_power_switch(entity_name: str, meta: dict[str, Any] | None) -> bool:
    """Return True only for primary power-outlet switches rendered on ESPHome cards."""
    if entity_name in SWITCH_ALLOWED:
        return True
    if not _is_switch_allowed(entity_name, meta):
        return False
    low_name = entity_name.strip().lower()
    low_oid = str((meta or {}).get("object_id") or "").strip().lower()
    return not any(tok in low_name or tok in low_oid for tok in _AUX_CARD_SWITCH_TOKENS)
_METRIC_EXCLUDE_TOKENS: tuple[str, ...] = (
    "led",
    "指示灯",
    "threshold",
    "告警",
    "阈值",
    "offset",
    "补偿",
    "微调",
    "校准",
    "chip",
    "芯片",
    "raw",
    "model",
    "型号",
)
_CURATED_METRIC_RULES: tuple[tuple[str, str, str, int, tuple[str, ...]], ...] = (
    ("co2", "carbon_dioxide", "ppm", 0, ("co2",)),
    ("pm25", "pm25", "µg/m³", 0, ("pm2.5", "pm25")),
    ("tvoc", "volatile_organic_compounds_parts", "ppb", 0, ("tvoc",)),
    ("ch2o", "", "µg/m³", 0, ("ch2o", "甲醛", "hcho")),
    ("temperature", "temperature", "°C", 1, ("temperature", "温度")),
    ("humidity", "humidity", "%", 1, ("humidity", "湿度")),
    ("pm10", "pm10", "µg/m³", 0, ("pm10",)),
    ("aqi", "aqi", "", 0, ("aqi",)),
    ("rssi", "signal_strength", "dBm", 0, ("rssi",)),
    ("uptime", "", "s", 0, ("uptime", "运行时间")),
)
def _match_curated_sensor_metric(meta: dict[str, Any]) -> tuple[str, str, int] | None:
    """Map an ESPHome SensorInfo descriptor to a curated node-card metric key."""
    if meta.get("kind") != "SensorInfo":
        return None
    name = str(meta.get("name") or "").strip()
    oid = str(meta.get("object_id") or "").strip()
    low = f"{name} {oid}".lower()
    if any(tok in low for tok in _METRIC_EXCLUDE_TOKENS):
        return None
    dc = str(meta.get("device_class") or "").strip().lower()
    ecat = meta.get("entity_category")
    is_cfg_diag = ecat in (1, 2, "config", "diagnostic")
    for metric_key, expected_dc, default_unit, prec, tokens in _CURATED_METRIC_RULES:
        if is_cfg_diag and metric_key not in ("rssi", "uptime"):
            continue
        if expected_dc and dc == expected_dc:
            return metric_key, str(meta.get("unit") or default_unit), prec
        if metric_key == "uptime" and dc == "duration" and any(tok in low for tok in tokens):
            return metric_key, str(meta.get("unit") or default_unit), prec
        if any(tok in low for tok in tokens):
            return metric_key, str(meta.get("unit") or default_unit), prec
    return None
def _entity_card_priority(meta: dict[str, Any]) -> tuple[int, str]:
    """Sort key keeping primary non-LED sensors ahead of LED/config/diagnostic items."""
    kind = str(meta.get("kind") or "")
    name = str(meta.get("name") or meta.get("object_id") or "").strip()
    low = f"{name} {meta.get('object_id') or ''}".lower()
    ecat = meta.get("entity_category")
    is_aux = (
        ecat in (1, 2, "config", "diagnostic")
        or kind in ("LightInfo", "SelectInfo", "NumberInfo", "ButtonInfo")
        or any(tok in low for tok in _METRIC_EXCLUDE_TOKENS)
    )
    if is_aux:
        rank = 3
    elif kind == "SensorInfo":
        rank = 0
    elif kind in ("BinarySensorInfo", "ClimateInfo"):
        rank = 1
    else:
        rank = 2
    return (rank, name.lower())
ESP_FIELDS: tuple[tuple[str, str, str, int], ...] = (
    ("B1.功率", "power", "W", 1),
    ("B3.电压", "voltage", "V", 1),
    ("B2.电流", "current", "A", 3),
    ("C3.今日用电量", "energy_today", "kWh", 3),
    ("C9.累计总用电量", "energy_total", "kWh", 3),
    ("M20.可用内存", "free_mem", "B", 0),
    ("M21.内存碎片率", "mem_frag", "%", 1),
    ("M4.信号强度", "rssi", "dBm", 0),
    ("M9.运行时间", "uptime", "", 0),
    ("M16.保护状态", "protection", "", 0),
)
_FAKE_NET_V4 = ipaddress.ip_network("198.18.0.0/15")
_FAKE_NET_V6 = ipaddress.ip_network("fdfe:dcba:9876::/64")
_SUBST_KEY_RE = re.compile(r"^\s{2,4}([a-zA-Z0-9_]+):\s*(.*?)\s*$")
_PORT_RE = re.compile(r"^\s*port:\s*(\d+)\s*$")
_HOST_RE = re.compile(r"^\s*use_address:\s*[\"']?([^\"'\s#]+)[\"']?")
_API_KEY_RE = re.compile(r"^\s*key:\s*[\"']?([^\"'\s#]+)[\"']?")
def is_fake_ip(value: str) -> bool:
    """Return True if *value* falls inside proxy/TUN reserved fake-IP ranges."""
    s = value.strip()
    if not s or s.endswith(".local") or (":" not in s and (not s[0].isdigit() or "." not in s)):
        return False
    try:
        addr = ipaddress.ip_address(s)
    except ValueError:
        return False
    if addr.version == 4:
        return addr in _FAKE_NET_V4
    return addr in _FAKE_NET_V6
def _fast_int(val: Any, default: int) -> int:
    if type(val) is int:
        return val
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError, OverflowError):
        return default
def _strip_quotes(raw: str) -> str:
    raw = raw.split("#", 1)[0].strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {"'", '"'}:
        return raw[1:-1]
    return raw
def parse_esphome_yaml(path: Path) -> EspHomeNodeSpec | None:
    """Parse lightweight node metadata from an ESPHome YAML file without full YAML loading."""
    if path.name.startswith("."):
        return None
    try:
        st = path.stat()
        if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_YAML_BYTES:
            return None
        subs: dict[str, str] = {}
        in_subs = False
        in_api = False
        in_encryption = False
        port = 6053
        use_address = ""
        api_key = ""
        total_chars = 0

        with path.open("r", encoding="utf-8", errors="ignore") as fh:
            for raw_line in fh:
                total_chars += len(raw_line)
                if total_chars > _MAX_YAML_BYTES:
                    return None
                line = raw_line.rstrip("\r\n")
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                indent = len(line) - len(line.lstrip(" "))
                if indent == 0:
                    in_subs = stripped == "substitutions:"
                    in_api = stripped == "api:"
                    in_encryption = False
                    continue
                if in_subs:
                    m = _SUBST_KEY_RE.match(line)
                    if m:
                        subs[m.group(1)] = _strip_quotes(m.group(2))
                    continue
                if in_api:
                    if stripped == "encryption:":
                        in_encryption = True
                        continue
                    if indent <= 2:
                        in_encryption = False
                    pm = _PORT_RE.match(line)
                    if pm:
                        port = int(pm.group(1))
                    elif in_encryption:
                        km = _API_KEY_RE.match(line)
                        if km and not km.group(1).startswith("!secret"):
                            api_key = km.group(1)
                    continue
                hm = _HOST_RE.match(line)
                if hm and not use_address:
                    use_address = hm.group(1)
    except OSError:
        return None

    name = subs.get("node_name") or path.stem
    friendly = subs.get("node_name_friendly") or name
    host = subs.get("device_address") or use_address or f"{name}.local"
    project = subs.get("node_project_name") or ""
    if "${" in host:
        host = f"{name}.local"
    return EspHomeNodeSpec(
        node_id=name,
        name=name,
        friendly_name=friendly,
        host=host,
        port=port,
        noise_psk=api_key or None,
        project=project,
        yaml_path=str(path),
    )
def scan_yaml_dir(yaml_dir: str | Path | None) -> list[EspHomeNodeSpec]:
    """Scan *yaml_dir* for valid ESPHome node specs sorted by node_id."""
    if not yaml_dir:
        return []
    root = Path(yaml_dir).expanduser()
    if not root.is_dir():
        return []
    specs: list[EspHomeNodeSpec] = []
    for path in sorted(root.glob("*.y*ml")):
        if path.name.startswith("secrets") or path.stem.startswith("."):
            continue
        spec = parse_esphome_yaml(path)
        if spec is not None:
            specs.append(spec)
    return specs
@dataclass(slots=True)
class EspHomeNodeSpec:
    """Static definition of an ESPHome node discovered from YAML or HA."""

    node_id: str
    name: str
    friendly_name: str
    host: str
    port: int = 6053
    noise_psk: str | None = None
    password: str = ""
    project: str = ""
    yaml_path: str = ""
    ha_entry_id: str = ""
    mac: str = ""
    bt_mac: str = ""
    official_active: bool = False
def _info_to_meta(ikey: int, info: Any) -> dict[str, Any]:
    return {
        "key": ikey,
        "name": str(getattr(info, "name", "") or ""),
        "object_id": str(getattr(info, "object_id", "") or ""),
        "kind": type(info).__name__,
        "unit": str(getattr(info, "unit_of_measurement", "") or "").strip(),
        "accuracy_decimals": getattr(info, "accuracy_decimals", None),
        "entity_category": getattr(info, "entity_category", 0),
        "device_class": str(getattr(info, "device_class", "") or ""),
    }
def _raw_state_scalar(raw_st: Any) -> Any:
    val = getattr(raw_st, "state", getattr(raw_st, "mode", None))
    if val is not None:
        return val
    pos = getattr(raw_st, "position", None)
    if pos is not None:
        return pos
    return getattr(raw_st, "current_operation", None)
@dataclass(slots=True)
class _RawStateValue:
    key: int
    state: Any
class _EntityMetaView(MutableMapping[int, dict[str, Any]]):
    """On-demand MutableMapping view over ``_NodeRuntime.raw_infos`` (no duplicate dict stored)."""

    __slots__ = ("_rt",)

    def __init__(self, rt: _NodeRuntime) -> None:
        self._rt = rt

    def __getitem__(self, key: int) -> dict[str, Any]:
        rt = self._rt
        if rt._entities_override is not None:
            return rt._entities_override[key]
        return _info_to_meta(key, rt.raw_infos[key])

    def __setitem__(self, key: int, value: dict[str, Any]) -> None:
        rt = self._rt
        if rt._entities_override is None:
            rt._entities_override = {k: _info_to_meta(k, info) for k, info in rt.raw_infos.items()}
        rt._entities_override[key] = value
        rt._by_name_keys = None

    def __delitem__(self, key: int) -> None:
        rt = self._rt
        if rt._entities_override is not None:
            del rt._entities_override[key]
        else:
            del rt.raw_infos[key]
        rt._by_name_keys = None

    def __iter__(self) -> Iterator[int]:
        rt = self._rt
        return iter(rt._entities_override if rt._entities_override is not None else rt.raw_infos)

    def __len__(self) -> int:
        rt = self._rt
        return len(rt._entities_override if rt._entities_override is not None else rt.raw_infos)

    def __contains__(self, key: object) -> bool:
        rt = self._rt
        return key in (rt._entities_override if rt._entities_override is not None else rt.raw_infos)

    def clear(self) -> None:
        rt = self._rt
        if rt._entities_override is not None:
            rt._entities_override.clear()
        rt.raw_infos.clear()
        rt._by_name_keys = None
class _NodeStatesView(MutableMapping[int, Any]):
    """On-demand MutableMapping view over ``_NodeRuntime.raw_states`` (no duplicate dict stored)."""

    __slots__ = ("_rt",)

    def __init__(self, rt: _NodeRuntime) -> None:
        self._rt = rt

    def __getitem__(self, key: int) -> Any:
        rt = self._rt
        if rt._states_override is not None:
            return rt._states_override[key]
        return _raw_state_scalar(rt.raw_states[key])

    def __setitem__(self, key: int, value: Any) -> None:
        rt = self._rt
        if rt._states_override is not None:
            rt._states_override[key] = value
        else:
            rt.raw_states[key] = _RawStateValue(key=key, state=value)

    def __delitem__(self, key: int) -> None:
        rt = self._rt
        if rt._states_override is not None:
            del rt._states_override[key]
        else:
            del rt.raw_states[key]

    def __iter__(self) -> Iterator[int]:
        rt = self._rt
        return iter(rt._states_override if rt._states_override is not None else rt.raw_states)

    def __len__(self) -> int:
        rt = self._rt
        return len(rt._states_override if rt._states_override is not None else rt.raw_states)

    def __contains__(self, key: object) -> bool:
        rt = self._rt
        return key in (rt._states_override if rt._states_override is not None else rt.raw_states)

    def clear(self) -> None:
        rt = self._rt
        if rt._states_override is not None:
            rt._states_override.clear()
        rt.raw_states.clear()
@dataclass(slots=True)
class _NodeRuntime:
    """Volatile connection state for an ESPHome client."""

    spec: EspHomeNodeSpec
    client: Any = None
    raw_infos: dict[int, Any] = field(default_factory=dict)
    services: dict[str, Any] = field(default_factory=dict)
    raw_states: dict[int, Any] = field(default_factory=dict)
    device_info: dict[str, Any] = field(default_factory=dict)
    connected: bool = False
    last_active: float = 0.0
    last_error: str = ""
    reconnect_logic: Any = None
    unsubs: list[Callable[[], Any]] = field(default_factory=list)
    ble_unsub: Callable[[], Any] | None = None
    ble_conn_unsub: Callable[[], Any] | None = None
    ble_slots_free: int = 0
    ble_slots_limit: int = 0
    adv_rx_count: int = 0
    adv_rx_window_start: float = 0.0
    adv_rx_per_s: float = 0.0
    supports_mesh_service: bool = False
    conn_gen: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    connected_event: asyncio.Event = field(default_factory=asyncio.Event)
    _by_name: dict[str, int] = field(default_factory=dict)
    _by_name_keys: set[int] | None = None
    _yaml_mtime_ns: int = 0
    _entities_override: dict[int, dict[str, Any]] | None = field(default=None, repr=False, compare=False)
    _states_override: dict[int, Any] | None = field(default=None, repr=False, compare=False)

    @property
    def entities(self) -> MutableMapping[int, dict[str, Any]]:
        if self._entities_override is not None:
            return self._entities_override
        return _EntityMetaView(self)

    @entities.setter
    def entities(self, value: dict[int, dict[str, Any]]) -> None:
        self._entities_override = value
        self._by_name_keys = None

    @property
    def states(self) -> MutableMapping[int, Any]:
        if self._states_override is not None:
            return self._states_override
        return _NodeStatesView(self)

    @states.setter
    def states(self, value: dict[int, Any]) -> None:
        self._states_override = value

    def get_state(self, key: int, default: Any = _UNSET) -> Any:
        if self._states_override is not None:
            return self._states_override.get(key, default)
        raw_st = self.raw_states.get(key)
        return default if raw_st is None else _raw_state_scalar(raw_st)

    def has_state(self, key: int) -> bool:
        if self._states_override is not None:
            return key in self._states_override
        return key in self.raw_states

    def iter_entity_meta(self) -> list[tuple[int, dict[str, Any]]]:
        if self._entities_override is not None:
            return list(self._entities_override.items())
        return [(k, _info_to_meta(k, info)) for k, info in self.raw_infos.items()]

    def entity_meta(self, key: int) -> dict[str, Any] | None:
        if self._entities_override is not None:
            return self._entities_override.get(key)
        info = self.raw_infos.get(key)
        return _info_to_meta(key, info) if info is not None else None

    def entity_count(self) -> int:
        if self._entities_override is not None:
            return len(self._entities_override)
        return len(self.raw_infos)
class _SimpleReconnectLoop:
    """Lightweight fallback reconnect runner backed by `ReconnectingRunner`."""

    __slots__ = (
        "_client",
        "_disconnect_ev",
        "_on_connect",
        "_on_connect_error",
        "_on_disconnect",
        "_before_connect",
        "_retry_delay_s",
        "_runner",
    )

    def __init__(
        self,
        *,
        client: Any,
        on_connect: Callable[[], Any],
        on_disconnect: Callable[[bool], Any],
        on_connect_error: Callable[[Exception], Any] | None = None,
        before_connect: Callable[[], Any] | None = None,
        retry_delay_s: float = 5.0,
    ) -> None:
        from unihome.net.backoff import Backoff
        from unihome.net.engine import ReconnectingRunner

        delay = max(0.05, float(retry_delay_s))
        self._client = client
        self._disconnect_ev = asyncio.Event()
        self._on_connect = on_connect
        self._on_disconnect = on_disconnect
        self._on_connect_error = on_connect_error
        self._before_connect = before_connect
        self._retry_delay_s = delay
        self._bind_disconnect_hook()
        self._runner = ReconnectingRunner(
            self._session,
            backoff=Backoff(delay, max(delay, min(60.0, delay * 12.0)), jitter="spread"),
            name="esphome_reconnect",
            on_error=self._handle_error,
        )

    def _bind_disconnect_hook(self) -> None:
        if not hasattr(self._client, "_on_disconnect"):
            return
        prev_cb = getattr(self._client, "_on_disconnect", None)
        if getattr(prev_cb, "_unihome_disconnect_hook", False):
            return
        ev = self._disconnect_ev

        def _hook(*args: Any, **kwargs: Any) -> Any:
            try:
                if callable(prev_cb):
                    return prev_cb(*args, **kwargs)
            finally:
                ev.set()

        _hook._unihome_disconnect_hook = True  # type: ignore[attr-defined]
        self._client._on_disconnect = _hook

    async def _handle_error(self, err: Exception) -> None:
        if self._on_connect_error is not None:
            await self._on_connect_error(err)
        with contextlib.suppress(Exception):
            await self._client.disconnect()

    async def _session(self) -> None:
        self._disconnect_ev.clear()
        if self._before_connect is not None:
            with contextlib.suppress(Exception):
                self._before_connect()
        await asyncio.wait_for(self._client.connect(login=True), timeout=CONNECT_TIMEOUT_S)
        try:
            await self._on_connect()
            if not bool(getattr(self._client, "connected", True)):
                return
            t_up = time.monotonic()
            stable_after = min(15.0, max(0.2, self._retry_delay_s * 2.0))
            backoff_reset = False
            while self._runner.running and bool(getattr(self._client, "connected", True)):
                if not backoff_reset and (time.monotonic() - t_up) >= stable_after:
                    self._runner.reset_backoff()
                    backoff_reset = True
                if not bool(getattr(self._client, "connected", True)):
                    break
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._disconnect_ev.wait(), timeout=self._retry_delay_s)
                self._disconnect_ev.clear()
            if self._runner.running:
                await self._on_disconnect(False)
        finally:
            with contextlib.suppress(Exception):
                await self._client.disconnect()

    async def start(self) -> None:
        await self._runner.start()

    async def stop(self) -> None:
        self._disconnect_ev.set()

        async def _teardown() -> None:
            try:
                await self._runner.stop()
            finally:
                with contextlib.suppress(Exception):
                    await self._client.disconnect()

        await finish_cleanup(_teardown())


class EspHomeManager:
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

    @property
    def idle_ttl_s(self) -> float:
        return self._idle_ttl_s
    @property
    def persistent(self) -> bool:
        return self._persistent

    @persistent.setter
    def persistent(self, value: bool) -> None:
        self._persistent = bool(value)
    def set_zeroconf_instance(self, instance: Any) -> None:
        self._zeroconf_instance = instance
    def _subscribe_missing_ble_proxies(self) -> None:
        for node_id, rt in self._nodes.items():
            if rt.connected and rt.client is not None and rt.ble_unsub is None:
                self._subscribe_ble_proxy(node_id, rt, rt.client)
    def set_ble_adv_callback(self, cb: Callable[[Any], Any] | None) -> None:
        """Set optional callback receiving parsed BLE ``Advertisement`` frames from proxies."""
        self._ble_adv_callback = cb
        if cb is not None:
            self._subscribe_missing_ble_proxies()
    def set_tracked_addrs(
        self,
        tracked_addrs: set[int] | frozenset[int] | Callable[[], set[int] | frozenset[int]] | None,
    ) -> None:
        """Set optional tracked BLE address integer set for zero-copy advertisement pre-filtering."""
        self._tracked_addrs = tracked_addrs
        for rt in self._nodes.values():
            fn = getattr(rt.client, "set_tracked_addrs", None)
            if callable(fn):
                fn(tracked_addrs)
    def add_ble_adv_listener(self, cb: Callable[[Any], Any]) -> Callable[[], None]:
        """Register an additional listener receiving parsed BLE ``Advertisement`` frames."""
        self._ble_adv_listeners.add(cb)
        self._ble_adv_listeners_snap = tuple(self._ble_adv_listeners)
        self._subscribe_missing_ble_proxies()

        def _unsub() -> None:
            self._ble_adv_listeners.discard(cb)
            self._ble_adv_listeners_snap = tuple(self._ble_adv_listeners)

        return _unsub
    def add_state_listener(self, cb: Callable[[str, int, Any], Any]) -> Callable[[], None]:
        """Register callback(node_id, key, raw_state) invoked on incoming ESPHome frames."""
        self._state_listeners.add(cb)
        self._state_listeners_snap = tuple(self._state_listeners)

        def _unsub() -> None:
            self._state_listeners.discard(cb)
            self._state_listeners_snap = tuple(self._state_listeners)

        return _unsub
    def add_node_listener(self, cb: Callable[[str, bool], Any]) -> Callable[[], None]:
        """Register callback(node_id, connected) invoked when a node connects or disconnects."""
        self._node_listeners.add(cb)
        self._node_listeners_snap = tuple(self._node_listeners)

        def _unsub() -> None:
            self._node_listeners.discard(cb)
            self._node_listeners_snap = tuple(self._node_listeners)

        return _unsub
    def _spawn_bg(self, coro: Any, *, label: str = "esphome_bg") -> None:
        spawn_bg_task(self._bg_tasks, coro, log=_LOG, label=label)
    @staticmethod
    def _clear_unsubs(rt: _NodeRuntime) -> None:
        for unsub in rt.unsubs:
            with contextlib.suppress(Exception):
                unsub()
        rt.unsubs.clear()
        ble_unsub, rt.ble_unsub = rt.ble_unsub, None
        if callable(ble_unsub):
            with contextlib.suppress(Exception):
                ble_unsub()
        ble_conn_unsub, rt.ble_conn_unsub = rt.ble_conn_unsub, None
        if callable(ble_conn_unsub):
            with contextlib.suppress(Exception):
                ble_conn_unsub()
    def _emit_state(self, node_id: str, key: int, state: Any) -> None:
        for cb in self._state_listeners_snap:
            try:
                res = cb(node_id, key, state)
                if asyncio.iscoroutine(res):
                    self._spawn_bg(res, label=f"esphome state listener {node_id}/{key}")
            except Exception as err:
                _LOG.debug("esphome state listener error for %s/%s: %s", node_id, key, err)
    def _emit_node(self, node_id: str, connected: bool) -> None:
        for cb in self._node_listeners_snap:
            try:
                res = cb(node_id, connected)
                if asyncio.iscoroutine(res):
                    self._spawn_bg(res, label=f"esphome node listener {node_id}")
            except Exception as err:
                _LOG.debug("esphome node listener error for %s: %s", node_id, err)
    @staticmethod
    def _probe_yaml_mtime_ns(yaml_path: str) -> int:
        yp = str(yaml_path or "").strip()
        if not yp:
            return 0
        try:
            return Path(yp).stat().st_mtime_ns
        except OSError:
            return 0

    def _refresh_yaml_spec(self, rt: _NodeRuntime) -> bool:
        """Re-parse ``rt.spec.yaml_path`` when edited on disk after ``set_specs``."""
        yp = str(getattr(rt.spec, "yaml_path", "") or "").strip()
        if not yp or rt.spec.official_active:
            return False
        cur_mtime = self._probe_yaml_mtime_ns(yp)
        if cur_mtime <= 0:
            return False
        if rt._yaml_mtime_ns <= 0:
            rt._yaml_mtime_ns = cur_mtime
            return False
        if cur_mtime == rt._yaml_mtime_ns:
            return False
        rt._yaml_mtime_ns = cur_mtime
        fresh = parse_esphome_yaml(Path(yp))
        if fresh is None:
            return False
        changed = False
        if fresh.host and not is_fake_ip(fresh.host) and fresh.host != rt.spec.host:
            rt.spec.host = fresh.host
            changed = True
        if fresh.port and fresh.port != rt.spec.port:
            rt.spec.port = fresh.port
            changed = True
        if fresh.noise_psk and fresh.noise_psk != rt.spec.noise_psk:
            rt.spec.noise_psk = fresh.noise_psk
            changed = True
        if fresh.password and fresh.password != rt.spec.password:
            rt.spec.password = fresh.password
            changed = True
        if fresh.friendly_name and fresh.friendly_name != rt.spec.friendly_name:
            rt.spec.friendly_name = fresh.friendly_name
        if changed and rt.client is not None:
            for attr, val in (("host", rt.spec.host), ("port", rt.spec.port), ("noise_psk", rt.spec.noise_psk)):
                if hasattr(rt.client, attr):
                    with contextlib.suppress(Exception):
                        setattr(rt.client, attr, val)
        return changed

    def set_specs(self, specs: list[EspHomeNodeSpec]) -> None:
        """Replace known specs while keeping any still-valid live connections."""
        seen: set[str] = set()
        to_start: list[tuple[str, _NodeRuntime]] = []
        persistent_active = self._persistent and self._persistent_started
        for spec in specs:
            seen.add(spec.node_id)
            cur = self._nodes.get(spec.node_id)
            can_start = persistent_active and not spec.official_active and not is_fake_ip(spec.host)
            mtime_ns = self._probe_yaml_mtime_ns(spec.yaml_path)
            if cur is None:
                cur = _NodeRuntime(spec=spec, _yaml_mtime_ns=mtime_ns)
                self._nodes[spec.node_id] = cur
                if can_start:
                    to_start.append((spec.node_id, cur))
            else:
                endpoint_changed = (
                    cur.spec.host != spec.host
                    or cur.spec.port != spec.port
                    or cur.spec.noise_psk != spec.noise_psk
                )
                cur.spec = spec
                cur._yaml_mtime_ns = mtime_ns
                if can_start and (endpoint_changed or cur.reconnect_logic is None):
                    if endpoint_changed and cur.reconnect_logic is not None:
                        old_rl = cur.reconnect_logic
                        cur.reconnect_logic = None
                        cur.conn_gen += 1
                        cur.connected = False
                        cur.connected_event.clear()
                        cur.client = None
                        self._clear_unsubs(cur)
                        self._spawn_bg(old_rl.stop(), label=f"esphome stop {spec.node_id}")
                    to_start.append((spec.node_id, cur))
        for nid in [k for k in self._nodes if k not in seen]:
            cur = self._nodes.pop(nid, None)
            if cur is None:
                continue
            self._clear_unsubs(cur)
            rl = cur.reconnect_logic
            cur.reconnect_logic = None
            cur.conn_gen += 1
            client = cur.client
            cur.client = None
            cur.connected = False
            cur.connected_event.clear()
            if rl is not None:
                self._spawn_bg(rl.stop(), label=f"esphome stop {nid}")
            elif client is not None:
                self._spawn_bg(client.disconnect(), label=f"esphome disconnect {nid}")
        for nid, rt_item in to_start:
            self._spawn_bg(self._start_node_persistent(nid, rt_item), label=f"esphome start {nid}")
    def node_ids(self) -> list[str]:
        return list(self._nodes)
    def raw_infos(self, node_id: str) -> dict[int, Any]:
        rt = self._nodes.get(node_id)
        return dict(rt.raw_infos) if rt is not None else {}
    def raw_states(self, node_id: str) -> dict[int, Any]:
        rt = self._nodes.get(node_id)
        return dict(rt.raw_states) if rt is not None else {}
    def device_info(self, node_id: str) -> dict[str, Any]:
        rt = self._nodes.get(node_id)
        return dict(rt.device_info) if rt is not None else {}
    def get_spec(self, node_id: str) -> EspHomeNodeSpec | None:
        rt = self._nodes.get(node_id)
        return rt.spec if rt is not None else None
    @staticmethod
    def _client_is_alive(rt: _NodeRuntime) -> bool:
        return (
            rt.connected
            and rt.client is not None
            and bool(getattr(rt.client, "connected", True))
            and getattr(rt.client, "_connection", True) is not None
        )
    def get_client(self, node_id: str) -> Any | None:
        """Return the active connected client for *node_id*, or None if disconnected."""
        rt = self._nodes.get(node_id)
        if rt is None or not self._client_is_alive(rt):
            return None
        return rt.client
    def is_connected(self, node_id: str) -> bool:
        """Return True when *node_id* is connected in O(1) without allocating snapshots."""
        return self.get_client(node_id) is not None
    def node_state(self, node_id: str, key: int | None = None, default: Any = None) -> Any:
        """Return cached state for *key* (or read-only state view) in O(1) without copying."""
        rt = self._nodes.get(node_id)
        if rt is None:
            return default if key is not None else MappingProxyType({})
        if key is None:
            return MappingProxyType(rt.states)
        return rt.get_state(key, default)
    def list_services(self, node_id: str) -> dict[str, Any]:
        """Return discovered ESPHome user services keyed by service name."""
        rt = self._nodes.get(node_id)
        return dict(rt.services) if rt is not None else {}
    def has_service(self, node_id: str, service_name: str) -> bool:
        """Return True when *service_name* is registered on *node_id* in O(1) without copying."""
        rt = self._nodes.get(node_id)
        return bool(rt is not None and service_name in rt.services)
    def ble_feature_flags(self, node_id: str) -> int:
        """Return Bluetooth proxy feature flags for *node_id* in O(1) without allocating."""
        rt = self._nodes.get(node_id)
        if rt is None:
            return 0
        return int(rt.device_info.get("bluetooth_proxy_feature_flags") or 0)
    def ble_connections_free(self, node_id: str) -> int:
        """Return available BLE proxy connection slots for *node_id* in O(1) without allocating."""
        rt = self._nodes.get(node_id)
        if rt is None:
            return 0
        if rt.ble_slots_free > 0 or rt.ble_slots_limit > 0:
            return max(0, rt.ble_slots_free)
        client = rt.client if rt.connected else None
        if client is not None and hasattr(client, "connections_free"):
            with contextlib.suppress(TypeError, ValueError):
                return max(0, int(client.connections_free or 0))
        flags = int(rt.device_info.get("bluetooth_proxy_feature_flags") or 0)
        return 1 if (flags & 0x02) and rt.ble_slots_limit == 0 else 0
    def node_health(self, node_id: str) -> dict[str, Any]:
        """Return Bluetooth proxy and connection health telemetry for *node_id*."""
        rt = self._nodes.get(node_id)
        if rt is None:
            return {}
        return {
            "node_id": node_id,
            "connected": self._client_is_alive(rt),
            "bluetooth_proxy_feature_flags": int(
                rt.device_info.get("bluetooth_proxy_feature_flags") or 0
            ),
            "ble_slots_free": rt.ble_slots_free,
            "ble_slots_limit": rt.ble_slots_limit,
            "adv_rx_per_s": round(rt.adv_rx_per_s, 2),
            "supports_mesh_service": rt.supports_mesh_service,
            "last_error": rt.last_error,
        }
    def _resolve_client(self, spec: EspHomeNodeSpec) -> Any:
        if self._client_factory is not None:
            return self._client_factory(spec)
        from .native_client import EspHomeNativeClient

        return EspHomeNativeClient(
            host=spec.host,
            port=spec.port,
            password=spec.password or None,
            noise_psk=spec.noise_psk,
            name=spec.node_id or spec.name,
            tracked_addrs=self._tracked_addrs,
        )
    async def _populate_runtime(self, node_id: str, rt: _NodeRuntime, client: Any) -> None:
        """Fetch device_info + entity list and subscribe to state updates."""
        if callable(getattr(client, "device_info", None)):
            try:
                dinfo = await asyncio.wait_for(client.device_info(), timeout=CONNECT_TIMEOUT_S)
                if dinfo is not None:
                    rt.device_info = {
                        "name": str(getattr(dinfo, "name", "") or ""),
                        "friendly_name": str(getattr(dinfo, "friendly_name", "") or ""),
                        "mac_address": str(getattr(dinfo, "mac_address", "") or ""),
                        "bluetooth_mac_address": str(getattr(dinfo, "bluetooth_mac_address", "") or ""),
                        "esphome_version": str(getattr(dinfo, "esphome_version", "") or ""),
                        "compilation_time": str(getattr(dinfo, "compilation_time", "") or ""),
                        "model": str(getattr(dinfo, "model", "") or ""),
                        "manufacturer": str(getattr(dinfo, "manufacturer", "") or ""),
                        "project_name": str(getattr(dinfo, "project_name", "") or ""),
                        "project_version": str(getattr(dinfo, "project_version", "") or ""),
                        "suggested_area": str(getattr(dinfo, "suggested_area", "") or ""),
                        "bluetooth_proxy_feature_flags": int(
                            getattr(dinfo, "bluetooth_proxy_feature_flags", 0) or 0
                        ),
                    }
                    if not rt.spec.mac and rt.device_info["mac_address"]:
                        rt.spec.mac = rt.device_info["mac_address"].upper()
                    if rt.device_info["bluetooth_mac_address"]:
                        rt.spec.bt_mac = rt.device_info["bluetooth_mac_address"].upper()
            except Exception as err:
                _LOG.debug("device_info failed for %s: %s", node_id, err)

        infos, services = await asyncio.wait_for(
            client.list_entities_services(),
            timeout=CONNECT_TIMEOUT_S,
        )
        rt.client = client
        rt.connected = True
        rt.last_error = ""
        rt.last_active = time.monotonic()
        rt.adv_rx_window_start = rt.last_active
        rt.adv_rx_count = 0
        rt.adv_rx_per_s = 0.0
        rt.connected_event.set()
        rt._entities_override = None
        rt._states_override = None
        rt.raw_infos.clear()
        rt.raw_states.clear()
        rt.services.clear()
        gate = getattr(client, "_state_gate", None)
        if gate is not None and callable(getattr(gate, "clear", None)):
            gate.clear()
        for svc in services or ():
            sname = str(getattr(svc, "name", "") or "")
            if sname:
                rt.services[sname] = svc
        client_svcs = getattr(client, "services", None)
        if isinstance(client_svcs, dict):
            for sname, svc in client_svcs.items():
                if sname:
                    rt.services.setdefault(sname if type(sname) is str else str(sname), svc)
        rt.supports_mesh_service = "send_mesh_pdu" in rt.services

        rt._by_name.clear()
        for info in infos:
            key = getattr(info, "key", None)
            if key is None:
                continue
            ikey = int(key)
            name = str(getattr(info, "name", "") or "")
            rt.raw_infos[ikey] = info
            rt._by_name[name] = ikey
        rt._by_name_keys = set(rt.raw_infos)

        def _on_state(state: Any) -> None:
            key = getattr(state, "key", None)
            if key is not None:
                ikey = int(key)
                rt.raw_states[ikey] = state
                if rt._states_override is not None:
                    rt._states_override[ikey] = _raw_state_scalar(state)
                rt.last_active = time.monotonic()
                self._emit_state(node_id, ikey, state)

        self._clear_unsubs(rt)
        try:
            unsub = client.subscribe_states(_on_state)
            if callable(unsub):
                rt.unsubs.append(unsub)
        except Exception as err:
            _LOG.debug("subscribe_states failed for %s: %s", node_id, err)

        self._subscribe_ble_slots(node_id, rt, client)
        self._subscribe_ble_proxy(node_id, rt, client)
    def _subscribe_ble_slots(self, node_id: str, rt: _NodeRuntime, client: Any) -> None:
        proxy_flags = int(rt.device_info.get("bluetooth_proxy_feature_flags") or 0)
        if proxy_flags <= 0 or rt.ble_conn_unsub is not None:
            return
        if hasattr(client, "connections_free"):
            with contextlib.suppress(TypeError, ValueError):
                rt.ble_slots_free = max(0, int(client.connections_free or 0))
        if hasattr(client, "connections_limit"):
            with contextlib.suppress(TypeError, ValueError):
                rt.ble_slots_limit = max(0, int(client.connections_limit or 0))
        sub_free = getattr(client, "subscribe_bluetooth_connections_free", None)
        if not callable(sub_free):
            return

        def _on_free(*args: Any) -> None:
            try:
                if len(args) >= 2:
                    free, limit = int(args[0]), int(args[1])
                elif len(args) == 1:
                    obj = args[0]
                    free = int(getattr(obj, "free", getattr(obj, "connections_free", 0)) or 0)
                    limit = int(getattr(obj, "limit", getattr(obj, "connections_limit", 0)) or 0)
                else:
                    return
                rt.ble_slots_free = max(0, free)
                rt.ble_slots_limit = max(0, limit)
            except (TypeError, ValueError, OverflowError):
                return

        try:
            unsub = sub_free(_on_free)
            if callable(unsub):
                rt.ble_conn_unsub = unsub
        except Exception as err:
            _LOG.debug("subscribe_bluetooth_connections_free failed for %s: %s", node_id, err)
    def _subscribe_ble_proxy(self, node_id: str, rt: _NodeRuntime, client: Any) -> None:
        if rt.spec.official_active:
            return
        if (self._ble_adv_callback is None and not self._ble_adv_listeners_snap) or rt.ble_unsub is not None:
            return
        proxy_flags = int(rt.device_info.get("bluetooth_proxy_feature_flags") or 0)
        if proxy_flags <= 0:
            return

        def _emit_ble_adv(adv: Advertisement) -> None:
            cb_ble = self._ble_adv_callback
            if cb_ble is not None:
                cb_ble(adv)
            for listener in self._ble_adv_listeners_snap:
                try:
                    listener(adv)
                except Exception as err:
                    _LOG.debug("ble adv listener error for %s: %s", node_id, err)

        def _on_ble_raw(resp: Any) -> None:
            if self._ble_adv_callback is None and not self._ble_adv_listeners_snap:
                return
            now = time.monotonic()
            t_raw = self._tracked_addrs
            tracked = t_raw() if callable(t_raw) else t_raw
            raw_advs = getattr(resp, "advertisements", None)
            advs = raw_advs if raw_advs is not None else (resp if isinstance(resp, (list, tuple)) else (resp,))
            for item in advs:
                def _record_adv_rx(ts: float) -> None:
                    rt.adv_rx_count += 1
                    elapsed = ts - rt.adv_rx_window_start
                    if elapsed < 0.001:
                        elapsed = 0.001
                    rt.adv_rx_per_s = rt.adv_rx_count / elapsed
                    if elapsed >= 5.0:
                        rt.adv_rx_window_start = ts
                        rt.adv_rx_count = 0

                if isinstance(item, Advertisement):
                    if item.source_node != node_id:
                        item.source_node = node_id
                    if not item.rx_mono:
                        item.rx_mono = now
                    _record_adv_rx(now)
                    _emit_ble_adv(item)
                    continue
                addr = getattr(item, "address", None)
                if addr is None:
                    continue
                raw_data = getattr(item, "data", None)
                try:
                    addr_int = addr if type(addr) is int else None
                    rssi = _fast_int(getattr(item, "rssi", -75), -75)
                    atype = _fast_int(getattr(item, "address_type", 0), 0)
                    if raw_data is not None:
                        raw_bytes = raw_data if type(raw_data) is bytes else bytes(raw_data)
                        is_tracked = tracked is not None and addr_int is not None and addr_int in tracked
                        if tracked is not None and not is_tracked:
                            adv = parse_relevant_ad_structures(
                                addr_int if addr_int is not None else str(addr),
                                rssi,
                                raw_bytes,
                                address_type=atype,
                                source_node=node_id,
                                rx_mono=now,
                            )
                            if adv is None:
                                continue
                        else:
                            mac = addr if isinstance(addr, str) else mac_from_int(int(addr))
                            adv = parse_ad_structures(
                                mac,
                                rssi,
                                raw_bytes,
                                address_type=atype,
                                source_node=node_id,
                                rx_mono=now,
                            )
                    else:
                        mac = addr if isinstance(addr, str) else mac_from_int(int(addr))
                        raw_sdata = getattr(item, "service_data", None) or {}
                        sdata: dict[int, bytes] = {}
                        for k, v in raw_sdata.items():
                            if isinstance(k, int) and not isinstance(k, bool):
                                sdata[k] = v if type(v) is bytes else bytes(v)
                            elif isinstance(k, str):
                                u16 = _uuid_to_u16(k)
                                if u16 is not None:
                                    sdata[u16] = v if type(v) is bytes else bytes(v)
                        name = str(getattr(item, "name", "") or "")
                        adv = Advertisement(
                            mac=mac.upper(),
                            rssi=rssi,
                            address_type=atype,
                            name=name,
                            service_data=sdata,
                            source_node=node_id,
                            rx_mono=now,
                        )
                    _record_adv_rx(now)
                    _emit_ble_adv(adv)
                except Exception:
                    continue

        sub_raw = getattr(client, "subscribe_bluetooth_le_raw_advertisements", None)
        if callable(sub_raw):
            try:
                unsub_ble = sub_raw(_on_ble_raw)
                if callable(unsub_ble):
                    rt.ble_unsub = unsub_ble
                    return
            except Exception as err:
                _LOG.debug("subscribe_bluetooth_le_raw_advertisements failed for %s: %s", node_id, err)
        sub_legacy = getattr(client, "subscribe_bluetooth_le_advertisements", None)
        if callable(sub_legacy):
            try:
                unsub_ble = sub_legacy(_on_ble_raw)
                if callable(unsub_ble):
                    rt.ble_unsub = unsub_ble
            except Exception as err:
                _LOG.debug("subscribe_bluetooth_le_advertisements failed for %s: %s", node_id, err)
    @staticmethod
    def _resolve_reconnect_logic_cls() -> Any:
        return None
    async def _start_node_persistent(
        self,
        node_id: str,
        rt: _NodeRuntime,
        *,
        reconnect_cls: Any = _UNSET,
    ) -> bool:
        if rt.spec.official_active or rt.reconnect_logic is not None:
            return False
        if is_fake_ip(rt.spec.host):
            rt.last_error = f"fake_ip_rejected:{rt.spec.host}"
            return False
        rl_cls = self._resolve_reconnect_logic_cls() if reconnect_cls is _UNSET else reconnect_cls
        client = self._resolve_client(rt.spec)

        rl_holder: list[Any] = [None]

        async def _on_connect(_nid: str = node_id, _rt: _NodeRuntime = rt, _cli: Any = client) -> None:
            async with _rt.lock:
                if rl_holder[0] is not _rt.reconnect_logic:
                    return
                _rt.conn_gen += 1
                try:
                    await self._populate_runtime(_nid, _rt, _cli)
                except Exception as err:
                    _rt.last_error = str(err)
                    _rt.connected = False
                    _rt.connected_event.clear()
                    _LOG.debug("esphome %s populate failed on connect (%s): %s", _nid, type(err).__name__, err)
                    self._emit_node(_nid, False)
                    with contextlib.suppress(Exception):
                        await _cli.disconnect()
                    return
            self._emit_node(_nid, True)

        async def _on_disconnect(_expected: bool, _nid: str = node_id, _rt: _NodeRuntime = rt) -> None:
            if rl_holder[0] is not _rt.reconnect_logic:
                return
            self._clear_unsubs(_rt)
            _rt.conn_gen += 1
            _rt.connected = False
            _rt.connected_event.clear()
            self._emit_node(_nid, False)

        async def _on_connect_error(err: Exception, _nid: str = node_id, _rt: _NodeRuntime = rt) -> None:
            if rl_holder[0] is not _rt.reconnect_logic:
                return
            self._clear_unsubs(_rt)
            _rt.conn_gen += 1
            _rt.last_error = str(err)
            _rt.connected = False
            _rt.connected_event.clear()
            self._emit_node(_nid, False)

        if rl_cls is not None and hasattr(client, "zeroconf_manager"):
            rl = rl_cls(
                client=client,
                on_connect=_on_connect,
                on_disconnect=_on_disconnect,
                zeroconf_instance=self._zeroconf_instance,
                name=rt.spec.name or rt.spec.node_id,
                on_connect_error=_on_connect_error,
            )
        else:
            rl = _SimpleReconnectLoop(
                client=client,
                on_connect=_on_connect,
                on_disconnect=_on_disconnect,
                on_connect_error=_on_connect_error,
                before_connect=lambda _rt=rt: self._refresh_yaml_spec(_rt),
                retry_delay_s=self._reconnect_retry_s,
            )
        rl_holder[0] = rl
        rt.client = client
        rt.reconnect_logic = rl
        try:
            await rl.start()
        except Exception:
            rt.reconnect_logic = None
            rt.client = None
            rt.connected = False
            with contextlib.suppress(Exception):
                await client.disconnect()
            raise
        return True
    async def start_persistent(self) -> list[str]:
        """Start persistent ReconnectLogic tasks for all configured non-fake nodes."""
        if not self._persistent:
            return []
        self._persistent_started = True
        if not self._nodes:
            return []
        started: list[str] = []
        rl_cls = self._resolve_reconnect_logic_cls()
        for node_id, rt in list(self._nodes.items()):
            if await self._start_node_persistent(node_id, rt, reconnect_cls=rl_cls):
                started.append(node_id)
        return started

    async def connect(self, node_id: str) -> dict[str, Any]:
        """Connect to *node_id* on demand (or restart persistent connection) and load states."""
        rt = self._nodes.get(node_id)
        if rt is None:
            raise KeyError(f"unknown_esphome_node:{node_id}")
        yaml_changed = self._refresh_yaml_spec(rt)
        if self._persistent and not rt.spec.official_active:
            if not yaml_changed and self.is_connected(node_id):
                return self.snapshot_node(node_id)
            async with rt.lock:
                if not yaml_changed and self.is_connected(node_id):
                    return self.snapshot_node(node_id)
                self._persistent_started = True
                rt.connected_event.clear()
                if rt.reconnect_logic is not None:
                    old_rl = rt.reconnect_logic
                    rt.reconnect_logic = None
                    with contextlib.suppress(Exception):
                        await old_rl.stop()
                if (
                    "start_persistent" in self.__dict__
                    or type(self).start_persistent is not EspHomeManager.start_persistent
                ):
                    started = await self.start_persistent()
                    ok = node_id in started
                else:
                    ok = await self._start_node_persistent(node_id, rt)
            if ok and rt.reconnect_logic is not None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        rt.connected_event.wait(),
                        timeout=CONNECT_TIMEOUT_S,
                    )
            return self.snapshot_node(node_id)

        async with rt.lock:
            rt.last_active = time.monotonic()
            if self._client_is_alive(rt):
                self._ensure_reaper()
                return self.snapshot_node(node_id)
            if rt.reconnect_logic is not None:
                old_rl = rt.reconnect_logic
                rt.reconnect_logic = None
                with contextlib.suppress(Exception):
                    await old_rl.stop()

            if is_fake_ip(rt.spec.host):
                rt.last_error = f"fake_ip_rejected:{rt.spec.host}"
                raise ValueError(rt.last_error)

            client = self._resolve_client(rt.spec)
            try:
                await asyncio.wait_for(client.connect(login=True), timeout=CONNECT_TIMEOUT_S)
                await self._populate_runtime(node_id, rt, client)
            except BaseException as err:
                if isinstance(err, Exception):
                    rt.last_error = str(err)
                if rt.client is client:
                    self._clear_unsubs(rt)
                    rt.client = None
                    rt.connected = False
                    rt.connected_event.clear()

                async def _cleanup() -> None:
                    with contextlib.suppress(Exception):
                        await client.disconnect()

                await finish_cleanup(_cleanup())
                raise

            self._emit_node(node_id, True)
            # Brief yield so immediate state frames settle if client pushes synchronously/quickly.
            await asyncio.sleep(0.05)
            self._ensure_reaper()
            return self.snapshot_node(node_id)
    async def disconnect(self, node_id: str) -> dict[str, Any]:
        """Disconnect *node_id* immediately and release its client socket."""
        rt = self._nodes.get(node_id)
        if rt is None:
            raise KeyError(f"unknown_esphome_node:{node_id}")
        rl = rt.reconnect_logic
        rt.reconnect_logic = None
        if rl is not None:
            try:
                await rl.stop()
            except Exception as err:
                _LOG.debug("esphome reconnect_logic stop %s failed: %s", node_id, err)
        async with rt.lock:
            self._clear_unsubs(rt)
            client = rt.client
            rt.client = None
            rt.connected = False
            rt.connected_event.clear()
            if client is not None:
                try:
                    await client.disconnect()
                except Exception as err:
                    _LOG.debug("esphome disconnect %s failed: %s", node_id, err)
            self._emit_node(node_id, False)
            return self.snapshot_node(node_id)
    async def _ensure_connected_for_cmd(self, node_id: str) -> _NodeRuntime:
        rt = self._nodes.get(node_id)
        if rt is None:
            raise KeyError(f"unknown_esphome_node:{node_id}")
        yaml_changed = self._refresh_yaml_spec(rt)
        if yaml_changed and self._persistent and not rt.spec.official_active:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.connect(node_id), timeout=min(CONNECT_TIMEOUT_S, 4.0))
        if not self._client_is_alive(rt):
            if rt.reconnect_logic is not None:
                if (
                    self._persistent
                    and not rt.connected
                    and isinstance(rt.reconnect_logic, _SimpleReconnectLoop)
                    and not rt.spec.official_active
                ):
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(self.connect(node_id), timeout=min(CONNECT_TIMEOUT_S, 4.0))
                    if self._client_is_alive(rt):
                        return rt
                else:
                    disc_ev = getattr(rt.reconnect_logic, "_disconnect_ev", None)
                    if disc_ev is not None and callable(getattr(disc_ev, "set", None)):
                        disc_ev.set()
                raise RuntimeError(f"esphome_node_disconnected:{node_id}")
            await self.connect(node_id)
            if not self._client_is_alive(rt):
                raise RuntimeError(f"esphome_node_disconnected:{node_id}")
        return rt
    async def _run_client_cmd(self, node_id: str, fn: Callable[[Any], None]) -> None:
        rt = await self._ensure_connected_for_cmd(node_id)
        async with rt.lock:
            if not self._client_is_alive(rt):
                raise RuntimeError(f"esphome_node_disconnected:{node_id}")
            rt.last_active = time.monotonic()
            fn(rt.client)
    async def set_switch(self, node_id: str, entity_name: str, state: bool) -> dict[str, Any]:
        """Toggle a discovered or allowlisted switch on *node_id* while blocking diagnostic/restart switches."""
        if _is_switch_blocked(entity_name, None):
            raise PermissionError(f"switch_not_allowed:{entity_name}")
        await self.connect(node_id)
        rt = self._nodes[node_id]
        async with rt.lock:
            rt.last_active = time.monotonic()
            target_key = self._entities_by_name(rt).get(entity_name)
            if target_key is None:
                entity_items = rt.iter_entity_meta()
                target_key = next(
                    (k for k, meta in entity_items if meta.get("object_id") == entity_name),
                    None,
                )
            target_meta = rt.entity_meta(target_key) if target_key is not None else None
            if not _is_switch_allowed(entity_name, target_meta):
                raise PermissionError(f"switch_not_allowed:{entity_name}")
            if target_key is None:
                raise KeyError(f"switch_entity_missing:{entity_name}")
            if not self._client_is_alive(rt):
                raise RuntimeError(f"esphome_node_disconnected:{node_id}")
            rt.client.switch_command(target_key, bool(state))
            rt.raw_states[target_key] = _RawStateValue(key=target_key, state=bool(state))
            if rt._states_override is not None:
                rt._states_override[target_key] = bool(state)
            return self.snapshot_node(node_id)
    async def execute_service(
        self,
        node_id: str,
        service_name: str,
        data: dict[str, Any] | None = None,
    ) -> bool:
        """Invoke a discovered ESPHome user service on *node_id* over the shared client."""
        rt = await self._ensure_connected_for_cmd(node_id)
        src_data = data or {}
        send_adv_args: list[bytes] | bytes | None = None
        exec_fn: Any = None
        svc: Any = None
        payload: dict[str, Any] | None = None

        async with rt.lock:
            client = rt.client
            if not self._client_is_alive(rt):
                raise RuntimeError(f"esphome_node_disconnected:{node_id}")
            svc = rt.services.get(service_name)
            if svc is None:
                return False
            rt.last_active = time.monotonic()
            if service_name == "send_mesh_pdu" and callable(getattr(client, "send_adv_mesh_pdu", None)):
                raw_pdus = src_data.get("net_pdus")
                if isinstance(raw_pdus, (list, tuple)) and raw_pdus:
                    send_adv_args = [p if type(p) is bytes else bytes(p) for p in raw_pdus]
                elif isinstance(src_data.get("net_pdu"), (bytes, bytearray)):
                    pdu_raw = src_data["net_pdu"]
                    send_adv_args = pdu_raw if type(pdu_raw) is bytes else bytes(pdu_raw)
                else:
                    pdu_hex = str(src_data.get("pdu_hex") or "")
                    if pdu_hex:
                        send_adv_args = bytes.fromhex(pdu_hex)
            if send_adv_args is None:
                exec_fn = getattr(client, "execute_service", None)
                if not callable(exec_fn):
                    return False
                arg_names = {
                    str(getattr(a, "name", "") or "")
                    for a in (getattr(svc, "args", None) or ())
                }
                synth_hex: str | None = None
                if service_name == "send_mesh_pdu" and "pdu_hex" not in src_data:
                    raw_pdus = src_data.get("net_pdus")
                    if isinstance(raw_pdus, (list, tuple)) and raw_pdus:
                        synth_hex = " ".join(
                            (p if type(p) is bytes else bytes(p)).hex() for p in raw_pdus
                        )
                    elif isinstance(src_data.get("net_pdu"), (bytes, bytearray)):
                        npdu = src_data["net_pdu"]
                        synth_hex = (npdu if type(npdu) is bytes else bytes(npdu)).hex()
                if arg_names:
                    payload = {k: v for k, v in src_data.items() if k in arg_names}
                    if synth_hex is not None and "pdu_hex" in arg_names:
                        payload["pdu_hex"] = synth_hex
                elif service_name == "send_mesh_pdu" and (synth_hex is not None or "pdu_hex" in src_data):
                    payload = {
                        k: v for k, v in src_data.items() if k not in ("net_pdu", "net_pdus")
                    }
                    if synth_hex is not None:
                        payload["pdu_hex"] = synth_hex
                else:
                    payload = dict(src_data)

        if send_adv_args is not None:
            if isinstance(send_adv_args, list):
                try:
                    return bool(await client.send_adv_mesh_pdu(send_adv_args))
                except TypeError:
                    ok_any = False
                    for item in send_adv_args:
                        if await client.send_adv_mesh_pdu(item):
                            ok_any = True
                    return ok_any
            return bool(await client.send_adv_mesh_pdu(send_adv_args))

        res = exec_fn(svc, payload)
        if asyncio.iscoroutine(res):
            res = await res
        return res if isinstance(res, bool) else True
    async def send_switch(self, node_id: str, key: int, state: bool) -> None:
        await self._run_client_cmd(node_id, lambda c: c.switch_command(int(key), bool(state)))
    async def send_number(self, node_id: str, key: int, value: float) -> None:
        await self._run_client_cmd(node_id, lambda c: c.number_command(int(key), float(value)))
    async def send_button(self, node_id: str, key: int) -> None:
        await self._run_client_cmd(node_id, lambda c: c.button_command(int(key)))
    async def send_light(self, node_id: str, key: int, **kwargs: Any) -> None:
        await self._run_client_cmd(node_id, lambda c: c.light_command(int(key), **kwargs))
    async def send_select(self, node_id: str, key: int, option: str) -> None:
        await self._run_client_cmd(node_id, lambda c: c.select_command(int(key), str(option)))
    async def send_climate(self, node_id: str, key: int, **kwargs: Any) -> None:
        await self._run_client_cmd(node_id, lambda c: c.climate_command(int(key), **kwargs))
    async def send_cover(self, node_id: str, key: int, **kwargs: Any) -> None:
        await self._run_client_cmd(node_id, lambda c: c.cover_command(int(key), **kwargs))
    async def send_fan(self, node_id: str, key: int, **kwargs: Any) -> None:
        await self._run_client_cmd(node_id, lambda c: c.fan_command(int(key), **kwargs))
    async def send_lock(self, node_id: str, key: int, command: Any, *, code: str | None = None) -> None:
        await self._run_client_cmd(node_id, lambda c: c.lock_command(int(key), command, code=code))
    async def send_text(self, node_id: str, key: int, state: str) -> None:
        await self._run_client_cmd(node_id, lambda c: c.text_command(int(key), str(state)))
    async def send_water_heater(self, node_id: str, key: int, **kwargs: Any) -> None:
        await self._run_client_cmd(node_id, lambda c: c.water_heater_command(int(key), **kwargs))
    async def sweep_idle(self, now: float | None = None) -> list[str]:
        """Disconnect any node whose last_active exceeds idle_ttl_s (unless persistent)."""
        if self._persistent:
            return []
        ts = time.monotonic() if now is None else now
        closed: list[str] = []
        for node_id, rt in list(self._nodes.items()):
            if rt.connected and rt.reconnect_logic is None and (ts - rt.last_active) >= self._idle_ttl_s:
                await self.disconnect(node_id)
                closed.append(node_id)
        return closed
    def _ensure_reaper(self) -> None:
        if self._persistent:
            return
        if self._reaper_task is not None and not self._reaper_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._reaper_task = loop.create_task(self._reaper_loop(), name="unihome_esphome_reaper")
    async def _reaper_loop(self) -> None:
        cur = asyncio.current_task()
        try:
            while not self._persistent and any(rt.connected for rt in self._nodes.values()):
                await asyncio.sleep(min(30.0, self._idle_ttl_s / 2))
                try:
                    await self.sweep_idle()
                except Exception as err:
                    _LOG.debug("esphome reaper sweep failed: %s", err)
        except asyncio.CancelledError:
            pass
        finally:
            if self._reaper_task is cur:
                self._reaper_task = None
    async def async_close(self) -> None:
        """Stop background reaper, reconnect loops, and disconnect every open ESPHome client."""
        self._persistent_started = False
        reaper, self._reaper_task = self._reaper_task, None
        if reaper is not None:
            if not reaper.done():
                reaper.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await reaper
            elif not reaper.cancelled():
                reaper.exception()
        for node_id, rt in list(self._nodes.items()):
            if rt.connected or rt.reconnect_logic is not None or rt.client is not None:
                await self.disconnect(node_id)
        pending = [t for t in self._bg_tasks if not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._bg_tasks.clear()
    @staticmethod
    def _entities_by_name(rt: _NodeRuntime) -> dict[str, int]:
        if rt._entities_override is not None:
            if rt._by_name_keys is None or rt._by_name_keys != rt._entities_override.keys():
                rt._by_name = {meta["name"]: key for key, meta in rt._entities_override.items()}
                rt._by_name_keys = set(rt._entities_override)
            return rt._by_name
        if rt._by_name_keys is None or rt._by_name_keys != rt.raw_infos.keys():
            rt._by_name = {
                str(getattr(info, "name", "") or ""): key
                for key, info in rt.raw_infos.items()
            }
            rt._by_name_keys = set(rt.raw_infos)
        return rt._by_name
    def snapshot_node(self, node_id: str) -> dict[str, Any]:
        """Return JSON-serializable status & curated metrics for *node_id*."""
        rt = self._nodes[node_id]
        metrics: dict[str, Any] = {}
        switches: list[dict[str, Any]] = []
        by_name = self._entities_by_name(rt)
        entity_items = rt.iter_entity_meta()

        for raw_name, metric_key, unit, precision in ESP_FIELDS:
            key = by_name.get(raw_name)
            if key is None or not rt.has_state(key):
                continue
            raw_st = rt.raw_states.get(key)
            if bool(getattr(raw_st, "missing_state", False)):
                continue
            val = rt.get_state(key)
            if isinstance(val, float) and not math.isfinite(val):
                continue
            if isinstance(val, (int, float)) and not isinstance(val, bool) and precision >= 0:
                val = round(float(val), precision) if precision > 0 else round(float(val))
            metrics[metric_key] = {"name": raw_name, "value": val, "unit": unit}

        _AQ_TRIGGER_METRICS = ("co2", "pm25", "pm10", "tvoc", "ch2o", "aqi")
        curated_metrics: dict[str, Any] = {}
        for key, meta in entity_items:
            if not rt.has_state(key):
                continue
            raw_st = rt.raw_states.get(key)
            if raw_st is not None and bool(getattr(raw_st, "missing_state", False)):
                continue
            matched_metric = _match_curated_sensor_metric(meta)
            if matched_metric is None:
                continue
            metric_key, unit, precision = matched_metric
            if metric_key in metrics or metric_key in curated_metrics:
                continue
            val = rt.get_state(key)
            if val is None or (isinstance(val, float) and not math.isfinite(val)):
                continue
            if isinstance(val, (int, float)) and not isinstance(val, bool) and precision >= 0:
                val = round(float(val), precision) if precision > 0 else round(float(val))
            curated_metrics[metric_key] = {
                "name": meta["name"] or meta["object_id"] or str(key),
                "value": val,
                "unit": unit,
            }
        if any(k in curated_metrics for k in _AQ_TRIGGER_METRICS):
            metrics.update(curated_metrics)

        seen_sw_keys: set[int] = set()
        for sw_name in SWITCH_ALLOWED:
            key = by_name.get(sw_name)
            if key is not None:
                seen_sw_keys.add(key)
                switches.append({"name": sw_name, "state": bool(rt.get_state(key, False))})
        for key, meta in entity_items:
            if key in seen_sw_keys:
                continue
            sw_name = meta.get("name") or meta.get("object_id") or ""
            if sw_name and _is_card_power_switch(sw_name, meta):
                seen_sw_keys.add(key)
                switches.append({"name": sw_name, "state": bool(rt.get_state(key, False))})

        ranked_entities: list[tuple[tuple[int, str], dict[str, Any]]] = []
        for key, meta in entity_items:
            if not rt.has_state(key):
                continue
            raw_st = rt.raw_states.get(key)
            if raw_st is not None and bool(getattr(raw_st, "missing_state", False)):
                continue
            val = rt.get_state(key)
            if val is None or (isinstance(val, float) and not math.isfinite(val)):
                continue
            if isinstance(val, bool):
                state_str = "on" if val else "off"
            elif isinstance(val, float):
                dec = meta.get("accuracy_decimals")
                if isinstance(dec, int) and not isinstance(dec, bool) and 0 <= dec <= 6:
                    state_str = f"{val:.{dec}f}"
                else:
                    state_str = f"{round(val, 2):g}"
            else:
                state_str = str(val)
                if len(state_str) > 120:
                    state_str = state_str[:117] + "..."
            ranked_entities.append((
                _entity_card_priority(meta),
                {
                    "name": meta["name"] or meta["object_id"] or str(key),
                    "state": state_str,
                    "unit": meta.get("unit", ""),
                    "kind": meta["kind"],
                },
            ))
        ranked_entities.sort(key=lambda item: item[0])
        live_entities = [item[1] for item in ranked_entities[:16]]

        dinfo = rt.device_info
        return {
            "node_id": rt.spec.node_id,
            "name": rt.spec.name,
            "friendly_name": rt.spec.friendly_name,
            "host": rt.spec.host,
            "port": rt.spec.port,
            "mac": rt.spec.mac or str(dinfo.get("mac_address") or "").upper(),
            "bt_mac": rt.spec.bt_mac or str(dinfo.get("bluetooth_mac_address") or "").upper(),
            "esphome_version": str(dinfo.get("esphome_version") or ""),
            "model": str(dinfo.get("model") or ""),
            "manufacturer": str(dinfo.get("manufacturer") or ""),
            "project": rt.spec.project,
            "yaml_path": rt.spec.yaml_path,
            "ha_entry_id": rt.spec.ha_entry_id,
            "persistent": self._persistent,
            "connected": self._client_is_alive(rt),
            "last_error": rt.last_error,
            "entity_count": rt.entity_count(),
            "services": sorted(rt.services),
            "bluetooth_proxy_feature_flags": int(
                dinfo.get("bluetooth_proxy_feature_flags") or 0
            ),
            "ble_slots_free": rt.ble_slots_free,
            "ble_slots_limit": rt.ble_slots_limit,
            "adv_rx_per_s": round(rt.adv_rx_per_s, 2),
            "supports_mesh_service": rt.supports_mesh_service,
            "metrics": metrics,
            "switches": switches,
            "live_entities": live_entities,
        }
    def snapshot_all(self) -> list[dict[str, Any]]:
        return [self.snapshot_node(nid) for nid in self._nodes]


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
        bt_mac = str(cfg.get("bt_mac") or (ys.bt_mac if ys else "")).strip().upper()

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
                bt_mac=bt_mac,
            )
        )

    merged.extend(ys for ys in yaml_specs if id(ys) not in claimed and not _is_ignored(ys))

    return merged
