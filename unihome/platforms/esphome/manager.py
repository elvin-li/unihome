"""On-demand ESPHome API manager matching low-memory idle disconnect design."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import ipaddress
import logging
from pathlib import Path
import re
import time
from typing import Any

_LOG = logging.getLogger(__name__)

DEFAULT_IDLE_TTL_S = 120.0
CONNECT_TIMEOUT_S = 10.0

SWITCH_ALLOWED: tuple[str, ...] = ("A1.开关",)

ESP_FIELDS: tuple[tuple[str, str, str, int], ...] = (
    ("B1.功率", "power", "W", 1),
    ("B3.电压", "voltage", "V", 1),
    ("B2.电流", "current", "A", 3),
    ("C3.今日用电量", "energy_today", "kWh", 3),
    ("C9.累计总用电量", "energy_total", "kWh", 3),
    ("M20.可用内存", "free_mem", "B", 0),
    ("M21.内存碎片率", "mem_frag", "%", 1),
    ("M4.信号强度", "rssi", "dBm", 0),
    ("M9.运行时间", "uptime", "s", 0),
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
    try:
        addr = ipaddress.ip_address(value.strip())
    except ValueError:
        return False
    if addr.version == 4:
        return addr in _FAKE_NET_V4
    return addr in _FAKE_NET_V6


def _strip_quotes(raw: str) -> str:
    raw = raw.split("#", 1)[0].strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {"'", '"'}:
        return raw[1:-1]
    return raw


def parse_esphome_yaml(path: Path) -> EspHomeNodeSpec | None:
    """Parse lightweight node metadata from an ESPHome YAML file without full YAML loading."""
    if not path.is_file() or path.name.startswith("."):
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None

    subs: dict[str, str] = {}
    in_subs = False
    in_api = False
    in_encryption = False
    port = 6053
    use_address = ""
    api_key = ""

    for line in text.splitlines():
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


@dataclass(slots=True)
class _NodeRuntime:
    """Volatile connection state for an on-demand ESPHome client."""

    spec: EspHomeNodeSpec
    client: Any = None
    entities: dict[int, dict[str, Any]] = field(default_factory=dict)
    states: dict[int, Any] = field(default_factory=dict)
    connected: bool = False
    last_active: float = 0.0
    last_error: str = ""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class EspHomeManager:
    """Manage on-demand ESPHome connections and idle disconnects."""

    def __init__(
        self,
        *,
        idle_ttl_s: float = DEFAULT_IDLE_TTL_S,
        client_factory: Callable[[EspHomeNodeSpec], Any] | None = None,
    ) -> None:
        self._idle_ttl_s = max(10.0, float(idle_ttl_s))
        self._client_factory = client_factory
        self._nodes: dict[str, _NodeRuntime] = {}
        self._reaper_task: asyncio.Task[None] | None = None

    @property
    def idle_ttl_s(self) -> float:
        return self._idle_ttl_s

    def set_specs(self, specs: list[EspHomeNodeSpec]) -> None:
        """Replace known specs while keeping any still-valid live connections."""
        seen: set[str] = set()
        for spec in specs:
            seen.add(spec.node_id)
            cur = self._nodes.get(spec.node_id)
            if cur is None:
                self._nodes[spec.node_id] = _NodeRuntime(spec=spec)
            else:
                cur.spec = spec
        for nid in list(self._nodes):
            if nid not in seen:
                cur = self._nodes.pop(nid, None)
                if cur is not None and cur.client is not None:
                    client = cur.client
                    cur.client = None
                    cur.connected = False
                    try:
                        loop = asyncio.get_running_loop()
                    except RuntimeError:
                        pass
                    else:
                        loop.create_task(client.disconnect())

    def node_ids(self) -> list[str]:
        return list(self._nodes)

    def _resolve_client(self, spec: EspHomeNodeSpec) -> Any:
        if self._client_factory is not None:
            return self._client_factory(spec)
        try:
            from aioesphomeapi import APIClient
        except ImportError as err:
            raise RuntimeError("aioesphomeapi_unavailable") from err
        return APIClient(
            address=spec.host,
            port=spec.port,
            password=spec.password or None,
            noise_psk=spec.noise_psk,
        )

    async def connect(self, node_id: str) -> dict[str, Any]:
        """Connect to *node_id* on demand and load current entity metadata + states."""
        rt = self._nodes.get(node_id)
        if rt is None:
            raise KeyError(f"unknown_esphome_node:{node_id}")
        async with rt.lock:
            rt.last_active = time.monotonic()
            if rt.connected and rt.client is not None:
                self._ensure_reaper()
                return self.snapshot_node(node_id)

            if is_fake_ip(rt.spec.host):
                rt.last_error = f"fake_ip_rejected:{rt.spec.host}"
                raise ValueError(rt.last_error)

            client = self._resolve_client(rt.spec)
            try:
                await asyncio.wait_for(client.connect(login=True), timeout=CONNECT_TIMEOUT_S)
                infos, _services = await asyncio.wait_for(
                    client.list_entities_services(),
                    timeout=CONNECT_TIMEOUT_S,
                )
            except Exception as err:
                rt.last_error = str(err)
                try:
                    await client.disconnect()
                except Exception:
                    pass
                raise

            rt.client = client
            rt.connected = True
            rt.last_error = ""
            rt.entities.clear()
            for info in infos:
                key = getattr(info, "key", None)
                if key is None:
                    continue
                rt.entities[int(key)] = {
                    "key": int(key),
                    "name": str(getattr(info, "name", "") or ""),
                    "object_id": str(getattr(info, "object_id", "") or ""),
                    "kind": type(info).__name__,
                }

            def _on_state(state: Any) -> None:
                key = getattr(state, "key", None)
                if key is not None:
                    rt.states[int(key)] = getattr(state, "state", None)
                    rt.last_active = time.monotonic()

            try:
                client.subscribe_states(_on_state)
            except Exception as err:
                _LOG.debug("subscribe_states failed for %s: %s", node_id, err)

            # Brief yield so immediate state frames settle if client pushes synchronously/quickly.
            await asyncio.sleep(0.05)
            self._ensure_reaper()
            return self.snapshot_node(node_id)

    async def disconnect(self, node_id: str) -> dict[str, Any]:
        """Disconnect *node_id* immediately and release its client socket."""
        rt = self._nodes.get(node_id)
        if rt is None:
            raise KeyError(f"unknown_esphome_node:{node_id}")
        async with rt.lock:
            client = rt.client
            rt.client = None
            rt.connected = False
            if client is not None:
                try:
                    await client.disconnect()
                except Exception as err:
                    _LOG.debug("esphome disconnect %s failed: %s", node_id, err)
            return self.snapshot_node(node_id)

    async def set_switch(self, node_id: str, entity_name: str, state: bool) -> dict[str, Any]:
        """Toggle an allowed switch on *node_id* (auto-connecting on demand)."""
        if entity_name not in SWITCH_ALLOWED:
            raise PermissionError(f"switch_not_allowed:{entity_name}")
        await self.connect(node_id)
        rt = self._nodes[node_id]
        async with rt.lock:
            rt.last_active = time.monotonic()
            target_key = next(
                (k for k, meta in rt.entities.items() if meta.get("name") == entity_name),
                None,
            )
            if target_key is None:
                raise KeyError(f"switch_entity_missing:{entity_name}")
            rt.client.switch_command(target_key, bool(state))
            rt.states[target_key] = bool(state)
            return self.snapshot_node(node_id)

    async def sweep_idle(self, now: float | None = None) -> list[str]:
        """Disconnect any node whose last_active exceeds idle_ttl_s."""
        ts = time.monotonic() if now is None else now
        closed: list[str] = []
        for node_id, rt in list(self._nodes.items()):
            if rt.connected and (ts - rt.last_active) >= self._idle_ttl_s:
                await self.disconnect(node_id)
                closed.append(node_id)
        return closed

    def _ensure_reaper(self) -> None:
        if self._reaper_task is not None and not self._reaper_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._reaper_task = loop.create_task(self._reaper_loop(), name="unihome_esphome_reaper")

    async def _reaper_loop(self) -> None:
        try:
            while any(rt.connected for rt in self._nodes.values()):
                await asyncio.sleep(min(30.0, self._idle_ttl_s / 2))
                await self.sweep_idle()
        except asyncio.CancelledError:
            pass

    async def async_close(self) -> None:
        """Stop background reaper and disconnect every open ESPHome client."""
        if self._reaper_task is not None and not self._reaper_task.done():
            self._reaper_task.cancel()
            try:
                await self._reaper_task
            except asyncio.CancelledError:
                pass
        self._reaper_task = None
        for node_id in list(self._nodes):
            rt = self._nodes.get(node_id)
            if rt is not None and rt.connected:
                await self.disconnect(node_id)

    def snapshot_node(self, node_id: str) -> dict[str, Any]:
        """Return JSON-serializable status & curated metrics for *node_id*."""
        rt = self._nodes[node_id]
        metrics: dict[str, Any] = {}
        switches: list[dict[str, Any]] = []
        by_name = {meta["name"]: key for key, meta in rt.entities.items()}

        for raw_name, metric_key, unit, precision in ESP_FIELDS:
            key = by_name.get(raw_name)
            if key is None or key not in rt.states:
                continue
            val = rt.states[key]
            if isinstance(val, (int, float)) and precision >= 0:
                val = round(float(val), precision) if precision > 0 else int(round(float(val)))
            metrics[metric_key] = {"name": raw_name, "value": val, "unit": unit}

        for sw_name in SWITCH_ALLOWED:
            key = by_name.get(sw_name)
            if key is not None:
                switches.append({"name": sw_name, "state": bool(rt.states.get(key, False))})

        return {
            "node_id": rt.spec.node_id,
            "name": rt.spec.name,
            "friendly_name": rt.spec.friendly_name,
            "host": rt.spec.host,
            "port": rt.spec.port,
            "project": rt.spec.project,
            "yaml_path": rt.spec.yaml_path,
            "ha_entry_id": rt.spec.ha_entry_id,
            "connected": rt.connected,
            "last_error": rt.last_error,
            "metrics": metrics,
            "switches": switches,
        }

    def snapshot_all(self) -> list[dict[str, Any]]:
        return [self.snapshot_node(nid) for nid in self._nodes]
