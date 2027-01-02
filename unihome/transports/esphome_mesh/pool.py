"""Multi-node ESPHome Bluetooth Proxy pool, 0x1828 GATT roaming & 0x2A ADV-TX cascade."""
from __future__ import annotations



import asyncio
import collections
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
import contextlib
from dataclasses import dataclass, field
import hmac
import inspect
import json
import logging
import math
import time
from typing import Any

from unihome.ble import mesh as meshmod
from unihome.ble.ad import Advertisement
from unihome.ble.adapter import BleAdapter
from unihome.ble.mibeacon import mac_to_bytes
from unihome.core.types import TransportKind
from unihome.core.values import finite_number as _finite_float
from unihome.net.backoff import Backoff, after_session
from unihome.net.engine import finish_cleanup
from unihome.router.breaker import BreakerState, CircuitBreaker

from .api import (
    BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH,
    BLE_PROXY_FEATURE_ACTIVE_CONNECTIONS,
    BLE_PROXY_FEATURE_PASSIVE,
    BLE_PROXY_FEATURE_REMOTE_CACHING,
    EspHomeApiError,
    EspHomeProxyClient,
    GattService,
    _spawn_bg_task,
)
from .state import MeshStateStore
_LOG = logging.getLogger(__name__)
GATT_PROXY_SERVICE_UUID = "00001828-0000-1000-8000-00805f9b34fb"
GATT_PROXY_DATA_IN_UUID = "00002add-0000-1000-8000-00805f9b34fb"
GATT_PROXY_DATA_OUT_UUID = "00002ade-0000-1000-8000-00805f9b34fb"
CAND_BACKOFF_MIN_S = 5.0
CAND_BACKOFF_MAX_S = 120.0
ROAM_RSSI_DELTA_DB = 6
ROAM_COOLDOWN_S = 30.0
_MAX_CANDIDATES = 256
_MAX_BACKOFF_ENTRIES = 256
_MAX_PROXY_TRACKERS = 256
_MAX_GATT_HANDLE_CACHE = 64
_MAX_HEALTH_SEEDS = 64
_GATT_SAR_PACE_S = 0.012
_RSSI_EWMA_ALPHA = 0.35
_MAX_CONCURRENT_ADV_PROXIES = 2
_STALE_GATT_RETRY_DELAY_S = 0.35
_AFFINITY_HYSTERESIS_DB = 6.0
_AFFINITY_COOLDOWN_S = 30.0
_AFFINITY_STALE_S = 180.0
_DEVICE_RSSI_TTL_S = 180.0
_MAX_AFFINITY_ENTRIES = 256
_MAX_DEVICE_RSSI_DEVICES = 256
_ROAM_IDLE_TX_S = 10.0
_ADV_CO_TX_GRACE_S = 0.0
_CO_TX_STAGGER_S = 0.025
_MAX_PROXIES_PER_DEV = 32
_SECONDARY_GATT_MIN_FREE_SLOTS = 2
_ELECTION_HYSTERESIS = 12.0
_ELECTION_MIN_HOLD_S = 60.0
_LOAD_BALANCE_SOFT_CAP = 4
_LOAD_BALANCE_PENALTY_DB = 0.6
_LOAD_BALANCE_MAX_PENALTY_DB = 4.0
_SEG_ACK_TX_COOLDOWN_S = 0.45
_MAX_SENT_SEG_ACKS = 128
_STALE_BLE_CONNECT_ERR_CODES = frozenset(
    {
        BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH,
        0x0B,
        0x0D,
        0x0E,
        0x0F,
        0x16,
        0x22,
        0x2A,
    }
)
def _put_lru(mapping: collections.OrderedDict[Any, Any], key: Any, val: Any, limit: int) -> None:
    if key in mapping:
        mapping.move_to_end(key)
    mapping[key] = val
    while len(mapping) > limit:
        mapping.popitem(last=False)


def _finite_num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def proxy_seeds_within_epsilon(
    cur: Mapping[str, Mapping[str, float]] | None,
    prev: Mapping[str, Mapping[str, float]] | None,
    *,
    rtt_abs_tol_ms: float = 0.5,
    rtt_rel_tol: float = 0.10,
    rssi_tol_db: float = 1.0,
    sr_tol: float = 0.02,
) -> bool:
    """Return True when two ``export_health_seeds()`` snapshots differ only within negligible jitter."""
    if prev is None:
        return not cur
    if cur is None:
        return not prev
    if len(cur) != len(prev) or cur.keys() != prev.keys():
        return False
    for pk, cur_vals in cur.items():
        prev_vals = prev.get(pk)
        if not isinstance(prev_vals, Mapping) or len(cur_vals) != len(prev_vals) or cur_vals.keys() != prev_vals.keys():
            return False
        for metric, raw_cur in cur_vals.items():
            raw_prev = prev_vals.get(metric)
            if (
                isinstance(raw_cur, bool)
                or isinstance(raw_prev, bool)
                or not isinstance(raw_cur, (int, float))
                or not isinstance(raw_prev, (int, float))
            ):
                return False
            c_val = float(raw_cur)
            p_val = float(raw_prev)
            if not math.isfinite(c_val) or not math.isfinite(p_val):
                return False
            if metric == "rtt_ms":
                if abs(c_val - p_val) > max(rtt_abs_tol_ms, abs(p_val) * rtt_rel_tol):
                    return False
            elif metric == "ema_rssi":
                if abs(c_val - p_val) > rssi_tol_db:
                    return False
            elif metric == "success_rate":
                if abs(c_val - p_val) > sr_tol:
                    return False
            elif abs(c_val - p_val) > 1e-6:
                return False
    return True
def _prune_stale_entries(mapping: dict[tuple[str, str], Any], cutoff: float, *, cap_to: int = 0) -> None:
    stale = [k for k, v in mapping.items() if v.last_seen < cutoff]
    for k in stale:
        mapping.pop(k, None)
    while cap_to and len(mapping) > cap_to:
        mapping.pop(next(iter(mapping)))
def _find_cccd_handle(ch: Any) -> int:
    """Resolve the 0x2902 CCCD handle from ``cccd_handle`` or GATT descriptors."""
    direct = int(getattr(ch, "cccd_handle", 0) or 0)
    if direct > 0:
        return direct
    for desc in getattr(ch, "descriptors", None) or ():
        uuid = str(getattr(desc, "uuid", "") or "").strip().lower()
        if uuid.startswith("00002902-") or uuid in ("2902", "0x2902"):
            handle = int(getattr(desc, "handle", 0) or 0)
            if handle > 0:
                return handle
    return 0
def _is_stale_gatt_connect_error(exc: Exception, client: Any) -> bool:
    """Return True when a BLE connect failure indicates HCI ``0x3E`` or a stale/refused session."""
    code = int(getattr(exc, "error_code", 0) or getattr(client, "last_ble_error", 0) or 0)
    if code in _STALE_BLE_CONNECT_ERR_CODES or (code & 0xFF) == BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH:
        return True
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in ("0x3e", "err=62", "already connected", "already exists", "connection refused", "refused")
    )
class ConnectionBackoff(Backoff):
    """Exponential reconnect backoff with spread jitter and short-session storm guard."""

    __slots__ = ("settle_s", "stable_s")

    def __init__(
        self,
        min_s: float = 1.5,
        max_s: float = 30.0,
        *,
        factor: float = 1.8,
        spread: float = 0.2,
        stable_s: float = 15.0,
        settle_s: float = 1.0,
    ) -> None:
        super().__init__(
            float(min_s),
            max(float(min_s), float(max_s)),
            factor=float(factor),
            jitter="spread" if spread > 0.0 else "none",
            spread=float(spread),
        )
        self.stable_s = float(stable_s)
        self.settle_s = float(settle_s)

    def after_session(self, lasted: float) -> float:
        """Reset backoff only after a stable session; flapping sessions keep escalating."""
        return after_session(self, lasted, stable_s=self.stable_s, settle_s=self.settle_s)
class ProxyCircuitBreaker(CircuitBreaker):
    """Per-proxy circuit breaker (``closed -> open -> half_open``) with exponential cooldown."""

    __slots__ = ()

    def __init__(
        self,
        failures: int = 3,
        cooldown: float = 10.0,
        max_cooldown: float = 120.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(
            failures,
            float(cooldown),
            float(max_cooldown),
            clock,
            jitter=0.0,
        )
class ProxyHealth:
    """Per-proxy EWMA RSSI, ACK latency, Laplace-smoothed success rate & bearer TX counters."""

    __slots__ = (
        "adv_tx_err",
        "adv_tx_ok",
        "ema_ack_ms",
        "ema_rssi",
        "failures",
        "gatt_tx_err",
        "gatt_tx_ok",
        "last_ok",
        "successes",
    )

    def __init__(self) -> None:
        self.ema_rssi: float | None = None
        self.ema_ack_ms: float | None = None
        self.successes: float = 0.0
        self.failures: float = 0.0
        self.last_ok: float = 0.0
        self.gatt_tx_ok: int = 0
        self.gatt_tx_err: int = 0
        self.adv_tx_ok: int = 0
        self.adv_tx_err: int = 0

    def observe_rssi(self, rssi: int) -> None:
        val = float(rssi)
        if self.ema_rssi is None:
            self.ema_rssi = val
        else:
            self.ema_rssi = (1.0 - _RSSI_EWMA_ALPHA) * self.ema_rssi + _RSSI_EWMA_ALPHA * val

    def record_ack_latency(self, latency_ms: float) -> None:
        if not math.isfinite(latency_ms):
            return
        val = max(1.0, min(10000.0, float(latency_ms)))
        if self.ema_ack_ms is None:
            self.ema_ack_ms = val
        else:
            self.ema_ack_ms = (1.0 - _RSSI_EWMA_ALPHA) * self.ema_ack_ms + _RSSI_EWMA_ALPHA * val

    def record_outcome(self, ok: bool) -> None:
        if ok:
            self.successes += 1.0
            self.last_ok = time.monotonic()
        else:
            self.failures += 1.0
        if (self.successes + self.failures) >= 40.0:
            self.successes *= 0.5
            self.failures *= 0.5

    def record_gatt_tx(self, ok: bool) -> None:
        if ok:
            self.gatt_tx_ok += 1
        else:
            self.gatt_tx_err += 1
        self.record_outcome(ok)

    def record_adv_tx(self, ok: bool) -> None:
        if ok:
            self.adv_tx_ok += 1
        else:
            self.adv_tx_err += 1
        self.record_outcome(ok)

    @property
    def success_rate(self) -> float:
        return (self.successes + 1.5) / (self.successes + self.failures + 2.0)
def _mac_to_int(mac: str) -> int:
    return int.from_bytes(mac_to_bytes(mac), "big")
async def _write_gatt_chunks_paced(
    client: Any,
    addr_int: int,
    handle_in: int,
    chunks: list[bytes],
    *,
    timeout: float | None = None,
) -> None:
    """Write SAR chunks to ``0x2ADD`` with 12 ms inter-chunk pacing between SAR continuation chunks."""
    for idx, chunk in enumerate(chunks):
        if idx > 0 and chunks[idx - 1] and (chunks[idx - 1][0] >> 6) in (1, 2):
            await asyncio.sleep(_GATT_SAR_PACE_S)
        coro = client.ble_write_gatt(addr_int, handle_in, chunk, response=False)
        if timeout is not None:
            await asyncio.wait_for(coro, timeout=timeout)
        else:
            await coro
def _norm_proxy_alias(raw: Any) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    hex_only = txt.replace(":", "").replace("-", "").replace(".", "")
    if len(hex_only) == 12:
        try:
            int(hex_only, 16)
            return ":".join(hex_only[i:i + 2].upper() for i in range(0, 12, 2))
        except ValueError:
            pass
    return txt.casefold()
def _mac_plus_offset(mac: str, delta: int) -> str:
    norm = _norm_proxy_alias(mac)
    parts = norm.split(":")
    if len(parts) != 6:
        return ""
    try:
        raw = [int(p, 16) for p in parts]
    except ValueError:
        return ""
    raw[5] = (raw[5] + delta) & 0xFF
    return ":".join(f"{b:02X}" for b in raw)
@dataclass(slots=True)
class ProxyConfig:
    """Configuration for a standalone ESPHome Bluetooth Proxy connection."""

    host: str
    port: int = 6053
    noise_psk: str = ""
    name: str = ""
    enabled: bool = True
    room: str = ""
    mac: str = ""

    @property
    def key(self) -> str:
        return self.name.strip() or f"{self.host}:{self.port}"

    def conn_sig(self) -> tuple[str, int, str, bool]:
        return (self.host, self.port, self.noise_psk, self.enabled)
@dataclass(slots=True)
class ProxyCandidate:
    """One RSSI-ranked ``0x1828`` Mesh GATT Proxy candidate seen through a proxy."""

    proxy_key: str
    ble_mac: str
    address_type: int
    rssi: int
    last_seen: float
    matched_addr: int | None = None
    ema_rssi: float | None = None
@dataclass(slots=True)
class _NearbyProxy:
    """Any ``0x1828`` Mesh GATT Proxy advertisement seen through a proxy."""

    proxy_key: str
    ble_mac: str
    address_type: int
    rssi: int
    last_seen: float
    service_data: bytes
    cached_nid: bytes = b""
    cached_topo_key: tuple[int, int] = (-1, -1)
    cached_matched: bool = False
    cached_matched_addr: int | None = None
@dataclass(slots=True)
class _DeviceProxyRssiSample:
    """Smoothed per-device RSSI measurement observed through one proxy."""

    ema_rssi: float
    last_seen: float
@dataclass(slots=True)
class DeviceProxyAffinity:
    """Hysteresis-stabilized primary/backup proxy assignment for one Mesh device."""

    owner_proxy: str
    backup_proxy: str = ""
    owner_rssi: float = -100.0
    assigned_at: float = 0.0
    preferred_bearer: str = ""
    ema_ack_ms: float | None = None
    last_ack_at: float = 0.0
@dataclass(slots=True)
class ActiveGattSession:
    """Active ``0x1828`` Mesh GATT Proxy connection."""

    proxy_key: str
    ble_mac: str
    ble_addr_int: int
    mtu: int
    handle_data_in: int
    handle_data_out: int
    connected_at: float
    rssi: int = -75
    last_tx_at: float = 0.0
    sar: meshmod.ProxyAssembler = field(default_factory=meshmod.ProxyAssembler)
    ema_rssi: float | None = None
    generation: int = 0
class SharedProxyAdapter:
    """Socket-sharing adapter reusing an existing ``EspHomeManager`` node connection."""

    __slots__ = (
        "_bound_client",
        "_conn_unsubs",
        "_mgr",
        "_notify_unsubs",
        "_on_gatt_notify",
        "_rtt_ms",
        "name",
    )

    def __init__(self, manager: Any, node_id: str, on_gatt_notify: Callable[[str, int, int, bytes], None]) -> None:
        self._mgr = manager
        self.name = node_id
        self._on_gatt_notify = on_gatt_notify
        self._bound_client: Any = None
        self._notify_unsubs: dict[tuple[int, int], Callable[[], Any]] = {}
        self._conn_unsubs: dict[int, Callable[[], Any]] = {}
        self._rtt_ms: float | None = None

    @property
    def rtt_ms(self) -> float | None:
        client = self._client
        live = _finite_float(getattr(client, "rtt_ms", None)) if client is not None else None
        if live is not None:
            self._rtt_ms = live
            return live
        if client is not None:
            cid = int(getattr(client, "_native_conn_id", 0) or 0)
            if cid > 0:
                with contextlib.suppress(Exception):
                    from unihome.net.io_hub import get_io_hub

                    hub = get_io_hub()
                    if hub is not None and callable(getattr(hub, "esphome_rtt_ms", None)):
                        hub_rtt = _finite_float(hub.esphome_rtt_ms(cid))
                        if hub_rtt is not None:
                            self._rtt_ms = hub_rtt
                            return hub_rtt
        return self._rtt_ms

    @rtt_ms.setter
    def rtt_ms(self, value: float | None) -> None:
        self._rtt_ms = _finite_float(value) if value is not None else None

    @property
    def _client(self) -> Any | None:
        return self._mgr.get_client(self.name)

    @property
    def device_info_obj(self) -> Any | None:
        client = self._client
        return getattr(client, "device_info_obj", None) if client is not None else None

    @property
    def host(self) -> str:
        client = self._client
        if client is not None:
            h = str(getattr(client, "host", "") or "").strip()
            if h:
                return h
        health = self._mgr.node_health(self.name)
        return str(health.get("host") or "") if isinstance(health, Mapping) else ""

    @property
    def port(self) -> int:
        client = self._client
        if client is not None:
            with contextlib.suppress(TypeError, ValueError):
                p = int(getattr(client, "port", 0) or 0)
                if p > 0:
                    return p
        health = self._mgr.node_health(self.name)
        with contextlib.suppress(TypeError, ValueError):
            if isinstance(health, Mapping):
                p = int(health.get("port") or 6053)
                if p > 0:
                    return p
        return 6053

    @property
    def supports_active_ble(self) -> bool:
        client = self._client
        if client is not None and hasattr(client, "supports_active_ble"):
            return bool(client.supports_active_ble)
        fn = getattr(self._mgr, "ble_feature_flags", None)
        if callable(fn):
            flags = int(fn(self.name))
            return bool(flags & BLE_PROXY_FEATURE_ACTIVE_CONNECTIONS)
        health = self._mgr.node_health(self.name)
        flags = int(health.get("bluetooth_proxy_feature_flags") or 0) if isinstance(health, Mapping) else 0
        return bool(flags & BLE_PROXY_FEATURE_ACTIVE_CONNECTIONS)

    @property
    def supports_active_connections(self) -> bool:
        return self.supports_active_ble

    @property
    def connections_limit(self) -> int:
        client = self._client
        if client is not None and hasattr(client, "connections_limit"):
            with contextlib.suppress(TypeError, ValueError):
                return max(0, int(client.connections_limit or 0))
        health = self._mgr.node_health(self.name)
        if isinstance(health, Mapping):
            with contextlib.suppress(TypeError, ValueError):
                return max(0, int(health.get("ble_slots_limit") or 0))
        return 0

    @property
    def subscription_confirmed(self) -> bool:
        client = self._client
        return bool(getattr(client, "subscription_confirmed", False)) if client is not None else False

    @property
    def subscription_conflict(self) -> bool:
        client = self._client
        return bool(getattr(client, "subscription_conflict", False)) if client is not None else False

    @property
    def scanner_state(self) -> Any:
        client = self._client
        return getattr(client, "scanner_state", None) if client is not None else None

    @property
    def scanner_mode(self) -> Any:
        client = self._client
        return getattr(client, "scanner_mode", None) if client is not None else None

    @property
    def connected(self) -> bool:
        return self._client is not None

    @property
    def ble_connected_addrs(self) -> frozenset[int] | None:
        client = self._client
        if client is None:
            return frozenset()
        addrs = getattr(client, "ble_connected_addrs", None)
        if isinstance(addrs, (set, frozenset)):
            return frozenset(addrs)
        if self._conn_unsubs:
            return frozenset(self._conn_unsubs)
        return None

    def _ensure_gatt_notify(self, client: Any) -> None:
        if hasattr(client, "_on_gatt_notify") and getattr(client, "_on_gatt_notify", None) is None:
            client._on_gatt_notify = self._on_gatt_notify
            self._bound_client = client

    @property
    def connections_free(self) -> int:
        fn = getattr(self._mgr, "ble_connections_free", None)
        if callable(fn):
            return int(fn(self.name))
        health = self._mgr.node_health(self.name)
        if isinstance(health, Mapping) and health.get("ble_slots_free") is not None:
            with contextlib.suppress(TypeError, ValueError):
                limit = int(health.get("ble_slots_limit") or 0)
                free = int(health["ble_slots_free"])
                if free > 0 or limit > 0:
                    return max(0, free)
        client = self._client
        if client is not None and hasattr(client, "connections_free"):
            return max(0, int(client.connections_free or 0))
        flags = int(health.get("bluetooth_proxy_feature_flags") or 0) if isinstance(health, Mapping) else 0
        return 1 if (flags & 0x02) and int(health.get("ble_slots_limit") or 0) == 0 else 0

    @property
    def supports_remote_caching(self) -> bool:
        client = self._client
        if client is not None and hasattr(client, "supports_remote_caching"):
            return bool(client.supports_remote_caching)
        fn = getattr(self._mgr, "ble_feature_flags", None)
        if callable(fn):
            flags = int(fn(self.name))
            return bool(flags & BLE_PROXY_FEATURE_REMOTE_CACHING) if flags else True
        health = self._mgr.node_health(self.name)
        flags = int(health.get("bluetooth_proxy_feature_flags") or 0)
        return bool(flags & BLE_PROXY_FEATURE_REMOTE_CACHING) if flags else True

    @property
    def supports_adv_tx(self) -> bool:
        fn = getattr(self._mgr, "has_service", None)
        if callable(fn):
            return bool(fn(self.name, "send_mesh_pdu"))
        health = self._mgr.node_health(self.name)
        if health.get("supports_mesh_service"):
            return True
        return "send_mesh_pdu" in self._mgr.list_services(self.name)

    @property
    def room(self) -> str:
        health = self._mgr.node_health(self.name)
        if isinstance(health, Mapping):
            return str(health.get("room") or health.get("area") or "")
        return ""

    async def send_adv_mesh_pdu(self, net_pdu: bytes | Sequence[bytes]) -> bool:
        if isinstance(net_pdu, (bytes, bytearray)):
            raw = net_pdu if type(net_pdu) is bytes else bytes(net_pdu)
            data: dict[str, Any] = {"net_pdu": raw, "pdu_hex": raw.hex()}
        else:
            pdu_list = [p if type(p) is bytes else bytes(p) for p in net_pdu]
            if not pdu_list:
                return False
            data = {"net_pdus": pdu_list, "pdu_hex": " ".join(p.hex() for p in pdu_list)}
        return bool(await self._mgr.execute_service(self.name, "send_mesh_pdu", data))

    async def ble_connect(
        self,
        address: int,
        *,
        address_type: int = 0,
        use_cache: bool = False,
        timeout: float = 15.0,
    ) -> int:
        client = self._client
        if client is None:
            raise EspHomeApiError(f"shared client disconnected: {self.name}")
        if callable(getattr(client, "ble_connect", None)):
            self._ensure_gatt_notify(client)
            return int(await client.ble_connect(address, address_type=address_type, use_cache=use_cache, timeout=timeout))
        conn_fn = getattr(client, "bluetooth_device_connect", None)
        if not callable(conn_fn):
            raise EspHomeApiError(f"client {self.name} lacks BLE connect API")
        fut: asyncio.Future[tuple[bool, int, int]] = asyncio.get_running_loop().create_future()

        def _on_conn(connected: bool, mtu: int, error: int) -> None:
            if not fut.done():
                fut.set_result((bool(connected), int(mtu or 23), int(error or 0)))
            elif not connected:
                self._conn_unsubs.pop(address, None)
                self._on_gatt_notify(self.name, address, 0, b"")

        ff_fn = getattr(self._mgr, "ble_feature_flags", None)
        feature_flags = int(ff_fn(self.name)) if callable(ff_fn) else 0
        if not feature_flags:
            health = self._mgr.node_health(self.name)
            feature_flags = int(health.get("bluetooth_proxy_feature_flags") or 0)
        if not feature_flags and self.supports_remote_caching:
            feature_flags = (
                BLE_PROXY_FEATURE_PASSIVE
                | BLE_PROXY_FEATURE_ACTIVE_CONNECTIONS
                | BLE_PROXY_FEATURE_REMOTE_CACHING
            )

        conn_kwargs: dict[str, Any] = {"timeout": timeout, "address_type": address_type}
        try:
            sig_params = inspect.signature(conn_fn).parameters
        except (TypeError, ValueError):
            sig_params = {}
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
        if has_varkw or "feature_flags" in sig_params:
            conn_kwargs["feature_flags"] = feature_flags
        if has_varkw or "has_cache" in sig_params:
            conn_kwargs["has_cache"] = bool(use_cache)

        unsub = await conn_fn(address, _on_conn, **conn_kwargs)
        if callable(unsub):
            self._conn_unsubs[address] = unsub
        try:
            connected, mtu, err = await asyncio.wait_for(fut, timeout=timeout)
            if not connected or err != 0:
                raise EspHomeApiError(
                    f"BLE connect failed (connected={connected}, err={err})",
                    error_code=err,
                )
            return mtu or 23
        except BaseException:
            cunsub = self._conn_unsubs.pop(address, None)
            if callable(cunsub):
                with contextlib.suppress(Exception):
                    cunsub()
            with contextlib.suppress(BaseException):
                await finish_cleanup(self.ble_disconnect(address), grace=3.0)
            raise

    async def ble_disconnect(self, address: int) -> None:
        if self._notify_unsubs:
            for key in [k for k in self._notify_unsubs if k[0] == address]:
                unsub = self._notify_unsubs.pop(key, None)
                if callable(unsub):
                    with contextlib.suppress(Exception):
                        unsub()
        cunsub = self._conn_unsubs.pop(address, None)
        if callable(cunsub):
            with contextlib.suppress(Exception):
                cunsub()
        client = self._client
        if client is None:
            return
        if callable(getattr(client, "ble_disconnect", None)):
            await client.ble_disconnect(address)
        elif callable(getattr(client, "bluetooth_device_disconnect", None)):
            await client.bluetooth_device_disconnect(address)

    async def ble_get_services(self, address: int, timeout: float = 10.0) -> list[GattService]:
        client = self._client
        if client is None:
            raise EspHomeApiError(f"shared client disconnected: {self.name}")
        if callable(getattr(client, "ble_get_services", None)):
            return list(await asyncio.wait_for(client.ble_get_services(address, timeout=timeout), timeout=timeout))
        resp = await asyncio.wait_for(client.bluetooth_gatt_get_services(address), timeout=timeout)
        svcs = getattr(resp, "services", resp)
        return list(svcs or ())

    async def ble_start_notify(self, address: int, handle: int, *, enable: bool = True, timeout: float = 6.0) -> None:
        client = self._client
        if client is None:
            raise EspHomeApiError(f"shared client disconnected: {self.name}")
        if callable(getattr(client, "ble_start_notify", None)):
            self._ensure_gatt_notify(client)
            await client.ble_start_notify(address, handle, enable=enable, timeout=timeout)
            return
        if not enable:
            unsub = self._notify_unsubs.pop((address, handle), None)
            if callable(unsub):
                with contextlib.suppress(Exception):
                    unsub()
            return

        def _on_data(*args: Any) -> None:
            if len(args) >= 2:
                cb_handle = int(args[0] or handle)
                raw_data = bytes(args[1])
            elif len(args) == 1:
                cb_handle = handle
                raw_data = bytes(args[0])
            else:
                return
            self._on_gatt_notify(self.name, address, cb_handle, raw_data)

        res = await asyncio.wait_for(client.bluetooth_gatt_start_notify(address, handle, _on_data), timeout=timeout)
        if isinstance(res, tuple) and len(res) >= 2 and callable(res[1]):
            self._notify_unsubs[(address, handle)] = res[1]
        elif callable(res):
            self._notify_unsubs[(address, handle)] = res

    async def ble_write_gatt(
        self,
        address: int,
        handle: int,
        data: bytes,
        *,
        response: bool = False,
        timeout: float = 6.0,
    ) -> None:
        client = self._client
        if client is None:
            raise EspHomeApiError(f"shared client disconnected: {self.name}")
        if callable(getattr(client, "ble_write_gatt", None)):
            await client.ble_write_gatt(address, handle, data, response=response, timeout=timeout)
            return
        await asyncio.wait_for(
            client.bluetooth_gatt_write(address, handle, data, response=response),
            timeout=timeout,
        )

    async def ble_write_descriptor(self, address: int, handle: int, data: bytes, *, timeout: float = 6.0) -> None:
        client = self._client
        if client is None:
            raise EspHomeApiError(f"shared client disconnected: {self.name}")
        if callable(getattr(client, "ble_write_descriptor", None)):
            await client.ble_write_descriptor(address, handle, data, timeout=timeout)
            return
        await asyncio.wait_for(client.bluetooth_gatt_write_descriptor(address, handle, data), timeout=timeout)

    def close_sync(self) -> None:
        for client in (self._client, self._bound_client):
            if client is not None and getattr(client, "_on_gatt_notify", None) is self._on_gatt_notify:
                client._on_gatt_notify = None
        self._bound_client = None
        for unsub in list(self._notify_unsubs.values()):
            if callable(unsub):
                with contextlib.suppress(Exception):
                    unsub()
        self._notify_unsubs.clear()
        for unsub in list(self._conn_unsubs.values()):
            if callable(unsub):
                with contextlib.suppress(Exception):
                    unsub()
        self._conn_unsubs.clear()

    async def close(self) -> None:
        self.close_sync()


_FRAGILE_GATT_PROXY_PREFIXES: tuple[str, ...] = (
    "lemesh.switch.",
    "dwdz.switch.",
    "giot.switch.",
    "iot.switch.",
    "linju.switch.",
    "wainft.switch.",
    "leshi.switch.",
    "chuangmi.switch.",
    "babai.switch.",
)


class EspHomeProxyPool:
    """Multi-proxy ``0x1828`` GATT pool, ``0x2A`` ADV-TX cascade & ``BleAdapter`` fan-out."""
    def __init__(
        self,
        adapter: BleAdapter,
        state: MeshStateStore,
        *,
        decoder: meshmod.MeshDecoder | None = None,
        correlator: meshmod.TxCorrelator | None = None,
        external_gatt_active: Callable[[], bool] | None = None,
        source: TransportKind | None = None,
        candidate_ttl_s: float = 45.0,
        roam_delta_db: int = ROAM_RSSI_DELTA_DB,
        roam_cooldown_s: float = ROAM_COOLDOWN_S,
        max_gatt_sessions: int = 2,
        client_factory: Callable[[ProxyConfig], EspHomeProxyClient] | None = None,
        on_gatt_connected: Callable[[ActiveGattSession], None] | None = None,
        on_gatt_disconnected: Callable[[], None] | None = None,
        model_for_address: Callable[[str], str] | None = None,
    ) -> None:
        self.adapter = adapter
        self.state = state
        self.decoder = decoder
        self.correlator = correlator or meshmod.TxCorrelator()
        self._external_gatt_active = external_gatt_active
        self._source = source if source is not None else TransportKind.ESPHOME_MESH
        self._candidate_ttl_s = float(candidate_ttl_s)
        self._roam_delta_db = int(roam_delta_db)
        self._roam_cooldown_s = float(roam_cooldown_s)
        self._max_gatt_sessions = max(1, min(4, int(max_gatt_sessions)))
        self._client_factory = client_factory
        self._on_gatt_connected = on_gatt_connected
        self._on_gatt_disconnected = on_gatt_disconnected
        self._model_for_address = model_for_address

        self._configs: dict[str, ProxyConfig] = {}
        self._clients: dict[str, Any] = {}
        self._proxy_aliases: dict[str, str] = {}
        self._shared_nodes: set[str] = set()
        self._excluded_sources: set[str] = set()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._proxy_gen_seq: int = 0
        self._proxy_gens: dict[str, int] = {}
        self._proxy_disc_events: dict[str, asyncio.Event] = {}
        self._candidates: dict[tuple[str, str], ProxyCandidate] = {}
        self._nearby_proxies: dict[tuple[str, str], _NearbyProxy] = {}
        self._cand_backoff: dict[tuple[str, str], tuple[Backoff, float]] = {}
        self._breakers: dict[str, ProxyCircuitBreaker] = {}
        self._health: dict[str, ProxyHealth] = {}
        self._health_seeds: collections.OrderedDict[str, dict[str, float]] = collections.OrderedDict()
        self._gatt_handle_cache: collections.OrderedDict[str, tuple[int, int, int]] = collections.OrderedDict()
        self._session: ActiveGattSession | None = None
        self._sessions: dict[str, ActiveGattSession] = {}
        self._primary_key: str = ""
        self._device_proxy_rssi: collections.OrderedDict[str, dict[str, _DeviceProxyRssiSample]] = collections.OrderedDict()
        self._device_affinity: collections.OrderedDict[str, DeviceProxyAffinity] = collections.OrderedDict()
        self._last_tx_proxy: collections.OrderedDict[str, tuple[str, str]] = collections.OrderedDict()
        self._sent_seg_ack_ts: collections.OrderedDict[bytes, float] = collections.OrderedDict()
        self._inflight_seg_acks: set[bytes] = set()
        self._cluster_primary: str = ""
        self._cluster_secondary: str = ""
        self._cluster_roles: dict[str, str] = {}
        self._cluster_scores: dict[str, float] = {}
        self._cluster_epoch: int = 0
        self._cluster_elected_at: float = 0.0
        self._cluster_reason: str = ""
        self._cluster_cache_ts: float = 0.0
        self._cluster_cache_fp: Any = None
        self._connect_lock = asyncio.Lock()
        self._proxy_tx_locks: dict[str, asyncio.Lock] = {}
        self._gatt_wake = asyncio.Event()
        self._manager_task: asyncio.Task[None] | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._running = False
        self._mgr_unsubs: list[Callable[[], None]] = []
        self._attached_managers: list[Any] = []
        self._tracked_addr_cache_key: tuple[int, int, int, int, int] | None = None
        self._tracked_addr_cache_val: frozenset[int] = frozenset()
        self._tracked_mac_cache_val: frozenset[str] = frozenset()
        self._mesh_unsub: Callable[[], None] | None = None
        self._adv_unsub: Callable[[], None] | None = None
        self._in_adapter_forward = False

        self.adv_total = 0
        self.mesh_gatt_rx_total = 0
        self.mesh_tx_total = 0
        self.last_gatt_error = ""

        if self._mesh_unsub is None:
            self._mesh_unsub = self.adapter.add_mesh_listener(self._on_decoded_mesh_message)
    def add_proxy(self, row: dict[str, Any]) -> None:
        """Add or replace one standalone proxy entry and start it when running."""
        cfg = ProxyConfig(
            host=str(row.get("host") or "").strip(),
            port=int(row.get("port") or 6053),
            noise_psk=str(row.get("noise_psk") or ""),
            name=str(row.get("proxy_id") or row.get("name") or "").strip(),
            enabled=bool(row.get("enabled", True)),
            room=str(row.get("room") or row.get("area") or "").strip(),
            mac=str(row.get("mac") or "").strip().upper(),
        )
        if not cfg.host or cfg.key in self._shared_nodes:
            return
        cur = [c for k, c in self._configs.items() if k != cfg.key]
        cur.append(cfg)
        self.set_proxies(cur)
    update_proxy = add_proxy

    def set_adapter(self, adapter: BleAdapter) -> None:
        """Re-bind this pool to *adapter*, cleanly unsubscribing old adapter listeners first."""
        if self.adapter is adapter:
            if self._mesh_unsub is None:
                self._mesh_unsub = self.adapter.add_mesh_listener(self._on_decoded_mesh_message)
            if self._running and self._adv_unsub is None:
                self._adv_unsub = self.adapter.add_adv_listener(self._on_adapter_adv, relevant_only=True)
            return
        if self._adv_unsub is not None:
            with contextlib.suppress(Exception):
                self._adv_unsub()
            self._adv_unsub = None
        if self._mesh_unsub is not None:
            with contextlib.suppress(Exception):
                self._mesh_unsub()
            self._mesh_unsub = None
        self.adapter = adapter
        self._tracked_addr_cache_key = None
        self._mesh_unsub = self.adapter.add_mesh_listener(self._on_decoded_mesh_message)
        if self._running:
            self._adv_unsub = self.adapter.add_adv_listener(self._on_adapter_adv, relevant_only=True)
    def _refresh_tracked_cache(self) -> tuple[frozenset[int], frozenset[str]]:
        keys_obj = getattr(self.adapter, "keys", None)
        by_mac = getattr(keys_obj, "_by_mac", None)
        keys_ver = int(getattr(keys_obj, "_version", 0) or 0)
        devs_obj = getattr(self.adapter, "_devs", None)
        st_devs = self.state.devices
        st_rev = getattr(self.state, "_rev", len(st_devs))
        cache_key = (
            id(by_mac) if isinstance(by_mac, Mapping) else id(keys_obj),
            len(by_mac) if isinstance(by_mac, Mapping) else 0,
            keys_ver,
            len(devs_obj) if isinstance(devs_obj, Mapping) else 0,
            st_rev,
        )
        if cache_key == self._tracked_addr_cache_key:
            return self._tracked_addr_cache_val, self._tracked_mac_cache_val
        addrs: set[int] = set()
        macs: set[str] = set()
        raw_key_macs: Iterable[Any] = ()
        if isinstance(by_mac, Mapping):
            raw_key_macs = by_mac
        elif callable(tracked_fn := getattr(keys_obj, "tracked_macs", None)):
            raw_key_macs = tracked_fn()
        for mac in raw_key_macs:
            if mac:
                macs.add(str(mac).strip().upper())
                with contextlib.suppress(ValueError):
                    addrs.add(_mac_to_int(mac))
        if isinstance(devs_obj, Mapping):
            for mac in devs_obj:
                if mac:
                    macs.add(str(mac).strip().upper())
                    with contextlib.suppress(ValueError):
                        addrs.add(_mac_to_int(mac))
        for dev in st_devs.values():
            if dev.mac:
                macs.add(dev.mac.strip().upper())
                with contextlib.suppress(ValueError):
                    addrs.add(_mac_to_int(dev.mac))
        frozen_addrs = frozenset(addrs)
        frozen_macs = frozenset(macs)
        self._tracked_addr_cache_key = cache_key
        self._tracked_addr_cache_val = frozen_addrs
        self._tracked_mac_cache_val = frozen_macs
        return frozen_addrs, frozen_macs
    def _tracked_addr_ints(self) -> frozenset[int]:
        return self._refresh_tracked_cache()[0]
    def _tracked_macs(self) -> frozenset[str]:
        return self._refresh_tracked_cache()[1]
    def is_excluded_source(self, source_node: str | None) -> bool:
        """Return True for non-ESPHome proxy sources (e.g. local radio or SSH router taps)."""
        s = str(source_node or "").strip()
        sl = s.lower()
        return (
            not s
            or sl == "local"
            or sl == "core bluetooth"
            or s.startswith("router_ble:")
            or s in self._excluded_sources
        )
    def set_excluded_sources(self, sources: Iterable[str] | None) -> None:
        """Exclude non-ESPHome BLE source IDs (e.g. router SSH proxies) and purge stale caches."""
        ex = {str(x).strip() for x in (sources or ()) if str(x).strip()}
        self._excluded_sources = ex
        if not ex:
            return
        for ck in [k for k in self._candidates if k[0] in ex]:
            self._candidates.pop(ck, None)
        for nk in [k for k in self._nearby_proxies if k[0] in ex]:
            self._nearby_proxies.pop(nk, None)
        for bk in [k for k in self._cand_backoff if k[0] in ex]:
            self._cand_backoff.pop(bk, None)
        for k in list(ex):
            self._health.pop(k, None)
            self._health_seeds.pop(k, None)
        for pmap in self._device_proxy_rssi.values():
            for k in ex:
                pmap.pop(k, None)
    def _refresh_proxy_aliases(self) -> None:
        """Build alias map (BT MAC, WiFi MAC, name, unambiguous +2 offset) -> proxy_key."""
        auth: dict[str, set[str]] = {}
        fallback: dict[str, set[str]] = {}
        all_keys: list[str] = list(dict.fromkeys([*self._configs.keys(), *self._clients.keys()]))
        for pk in all_keys:
            a_set = auth.setdefault(pk, set())
            f_set = fallback.setdefault(pk, set())
            pk_norm = _norm_proxy_alias(pk)
            if pk_norm:
                a_set.add(pk_norm)
            cfg = self._configs.get(pk)
            if cfg is not None:
                if cfg.name:
                    nn = _norm_proxy_alias(cfg.name)
                    if nn:
                        a_set.add(nn)
                if cfg.mac:
                    nm = _norm_proxy_alias(cfg.mac)
                    if ":" in nm:
                        a_set.add(nm)
                        off = _mac_plus_offset(nm, 2)
                        if off:
                            f_set.add(off)
            cl = self._clients.get(pk)
            if cl is None:
                continue
            dinfo = getattr(cl, "device_info_obj", None)
            if dinfo is not None:
                bt_m = _norm_proxy_alias(getattr(dinfo, "bluetooth_mac_address", ""))
                if ":" in bt_m:
                    a_set.add(bt_m)
                wf_m = _norm_proxy_alias(getattr(dinfo, "mac_address", ""))
                if ":" in wf_m:
                    a_set.add(wf_m)
                    off = _mac_plus_offset(wf_m, 2)
                    if off:
                        f_set.add(off)
                dn = _norm_proxy_alias(getattr(dinfo, "name", ""))
                if dn:
                    a_set.add(dn)
            for attr in ("bluetooth_mac_address",):
                bv = _norm_proxy_alias(getattr(cl, attr, ""))
                if ":" in bv:
                    a_set.add(bv)
            for attr in ("mac_address", "mac"):
                wv = _norm_proxy_alias(getattr(cl, attr, ""))
                if ":" in wv:
                    a_set.add(wv)
                    off = _mac_plus_offset(wv, 2)
                    if off:
                        f_set.add(off)
            cl_name = _norm_proxy_alias(getattr(cl, "name", ""))
            if cl_name:
                a_set.add(cl_name)
            inner_cl = getattr(cl, "_client", None)
            inner_name = _norm_proxy_alias(getattr(inner_cl, "name", "")) if inner_cl is not None else ""
            if inner_name:
                a_set.add(inner_name)
            mgr = getattr(cl, "_mgr", None)
            if mgr is not None:
                dinfo_fn = getattr(mgr, "device_info", None)
                md = dinfo_fn(getattr(cl, "name", pk)) if callable(dinfo_fn) else None
                if isinstance(md, Mapping):
                    bt_m = _norm_proxy_alias(md.get("bluetooth_mac_address", ""))
                    if ":" in bt_m:
                        a_set.add(bt_m)
                    wf_m = _norm_proxy_alias(md.get("mac_address", ""))
                    if ":" in wf_m:
                        a_set.add(wf_m)
                        off = _mac_plus_offset(wf_m, 2)
                        if off:
                            f_set.add(off)
                    dn = _norm_proxy_alias(md.get("name", ""))
                    if dn:
                        a_set.add(dn)
                spec_fn = getattr(mgr, "get_spec", None)
                spec = spec_fn(getattr(cl, "name", pk)) if callable(spec_fn) else None
                if spec is not None:
                    sm = _norm_proxy_alias(getattr(spec, "mac", ""))
                    if ":" in sm:
                        a_set.add(sm)
                        off = _mac_plus_offset(sm, 2)
                        if off:
                            f_set.add(off)
                    sn = _norm_proxy_alias(getattr(spec, "name", ""))
                    if sn:
                        a_set.add(sn)

        auth_counts: dict[str, int] = {}
        for aset in auth.values():
            for a in aset:
                auth_counts[a] = auth_counts.get(a, 0) + 1
        fb_counts: dict[str, int] = {}
        for fset in fallback.values():
            for a in fset:
                fb_counts[a] = fb_counts.get(a, 0) + 1

        aliases: dict[str, str] = {}
        for pk, aset in auth.items():
            for a in aset:
                if auth_counts.get(a, 0) == 1:
                    aliases[a] = pk
        for pk, fset in fallback.items():
            for a in fset:
                if a not in aliases and fb_counts.get(a, 0) == 1:
                    aliases[a] = pk
        self._proxy_aliases = aliases
    def _resolve_proxy_key(self, raw_source: str) -> str:
        src = str(raw_source or "").strip()
        if not src:
            return ""
        clients = getattr(self, "_clients", None)
        configs = getattr(self, "_configs", None)
        if (clients is not None and src in clients) or (configs is not None and src in configs):
            return src
        aliases = getattr(self, "_proxy_aliases", None)
        return aliases.get(_norm_proxy_alias(src), src) if aliases else src
    def _remap_cached_proxy_sources(self) -> None:
        """Migrate cached nearby/candidate/RSSI/affinity entries learned under a proxy alias."""
        for nk, entry in list(self._nearby_proxies.items()):
            old_pk, mac = nk
            new_pk = self._resolve_proxy_key(old_pk)
            if new_pk == old_pk:
                continue
            self._nearby_proxies.pop(nk, None)
            entry.proxy_key = new_pk
            dst_k = (new_pk, mac)
            prev = self._nearby_proxies.get(dst_k)
            if prev is None or entry.last_seen >= prev.last_seen:
                self._nearby_proxies[dst_k] = entry

        for ck, cand in list(self._candidates.items()):
            old_pk, mac = ck
            new_pk = self._resolve_proxy_key(old_pk)
            if new_pk == old_pk:
                continue
            self._candidates.pop(ck, None)
            cand.proxy_key = new_pk
            dst_k = (new_pk, mac)
            prev_c = self._candidates.get(dst_k)
            if prev_c is None or cand.last_seen >= prev_c.last_seen:
                self._candidates[dst_k] = cand

        for bk, bo_val in list(self._cand_backoff.items()):
            old_pk, mac = bk
            new_pk = self._resolve_proxy_key(old_pk)
            if new_pk == old_pk:
                continue
            self._cand_backoff.pop(bk, None)
            dst_k = (new_pk, mac)
            prev_b = self._cand_backoff.get(dst_k)
            if prev_b is None or bo_val[1] > prev_b[1]:
                self._cand_backoff[dst_k] = bo_val

        for pmap in self._device_proxy_rssi.values():
            for old_pk in [k for k in pmap if self._resolve_proxy_key(k) != k]:
                new_pk = self._resolve_proxy_key(old_pk)
                sample = pmap.pop(old_pk)
                prev_s = pmap.get(new_pk)
                if prev_s is None or sample.last_seen >= prev_s.last_seen:
                    pmap[new_pk] = sample

        for aff in self._device_affinity.values():
            if aff.owner_proxy:
                aff.owner_proxy = self._resolve_proxy_key(aff.owner_proxy)
            if aff.backup_proxy:
                aff.backup_proxy = self._resolve_proxy_key(aff.backup_proxy)
    def _on_adapter_adv(self, adv: Advertisement) -> None:
        if self._in_adapter_forward or not adv.mesh_proxy:
            return
        raw_src = str(adv.source_node or "").strip()
        if self.is_excluded_source(raw_src):
            return
        pkey = self._resolve_proxy_key(raw_src) if raw_src else ""
        if pkey and self.is_excluded_source(pkey):
            return
        if pkey in self._shared_nodes and any(
            getattr(mgr, "_ble_adv_callback", None) == self.adapter.ingest_advertisement
            for mgr in self._attached_managers
        ):
            return
        self.ingest_advertisement(
            adv,
            proxy_key=pkey,
            forward_to_adapter=False,
        )
    def _on_decoded_mesh_message(self, msg: meshmod.MeshMessage, _source_node: str) -> None:
        self.correlator.resolve(msg)
    @property
    def active_session(self) -> ActiveGattSession | None:
        return self._session
    def _reconcile_sessions(self) -> None:
        """Keep ``_session`` and ``_sessions`` synchronized when ``_session`` is mutated externally."""
        if self._session is None and self._primary_key:
            self._sessions.pop(self._primary_key, None)
            self._primary_key = ""
            if self._sessions:
                self._promote_primary_session()
        elif self._session is not None:
            self._sessions.setdefault(self._session.proxy_key, self._session)
            if not self._primary_key:
                self._primary_key = self._session.proxy_key
    @property
    def active_sessions(self) -> list[ActiveGattSession]:
        """Return all active GATT Proxy sessions (primary first, deduplicated by proxy key)."""
        self._reconcile_sessions()
        if self._session is None:
            return list(self._sessions.values())
        pri_pk = self._session.proxy_key
        out: list[ActiveGattSession] = [self._session]
        for pk, sess in self._sessions.items():
            if pk != pri_pk:
                out.append(sess)
        return out
    @property
    def has_active_gatt(self) -> bool:
        for sess in self.active_sessions:
            cl = self._clients.get(sess.proxy_key)
            if cl is None or getattr(cl, "connected", False):
                return True
        return False
    @property
    def cluster_epoch(self) -> int:
        """Monotonic election epoch incremented whenever Primary changes."""
        return self._cluster_epoch
    def cluster_snapshot(self, now: float | None = None) -> dict[str, Any]:
        """Return current cluster election state for diagnostics & UI."""
        t = time.monotonic() if now is None else now
        return {
            "primary": self._cluster_primary,
            "secondary": self._cluster_secondary,
            "epoch": self._cluster_epoch,
            "reason": self._cluster_reason,
            "held_s": round(max(0.0, t - self._cluster_elected_at), 1) if self._cluster_primary else 0.0,
            "roles": dict(self._cluster_roles),
            "scores": dict(self._cluster_scores),
        }
    def elect_cluster_roles(self, now: float | None = None) -> tuple[str, str]:
        """Elect deterministic ``(primary, secondary)`` cluster roles with hysteresis & zone diversity."""
        t = time.monotonic() if now is None else now
        all_keys: list[str] = list(self._configs.keys())
        seen_keys = set(all_keys)
        for ck in self._clients:
            if ck not in seen_keys:
                all_keys.append(ck)
                seen_keys.add(ck)

        if not all_keys:
            self._cluster_primary = ""
            self._cluster_secondary = ""
            self._cluster_roles.clear()
            self._cluster_scores.clear()
            self._cluster_reason = "no_proxies"
            return ("", "")

        fp = tuple(
            (
                k,
                bool((cl := self._clients.get(k)) is not None and getattr(cl, "connected", False)),
                self._breakers[k].state if k in self._breakers else None,
                bool(getattr(cl, "supports_adv_tx", False)) if cl is not None else False,
                int(getattr(cl, "connections_free", 0) or 0) if cl is not None else 0,
                bool(getattr(cl, "subscription_conflict", False)) if cl is not None else False,
                k in self._sessions or (self._session is not None and self._session.proxy_key == k),
            )
            for k in all_keys
        )
        if (
            now is None
            and self._cluster_primary
            and self._cluster_cache_fp == fp
            and (t - self._cluster_cache_ts) < 1.0
        ):
            return (self._cluster_primary, self._cluster_secondary)

        rssi_cutoff = t - _AFFINITY_STALE_S
        covered_devices: dict[str, int] = {}
        dev_rssi_by_proxy: dict[str, dict[str, float]] = {}
        for dev_key, pmap in self._device_proxy_rssi.items():
            for pkey, sample in pmap.items():
                if sample.last_seen >= rssi_cutoff:
                    covered_devices[pkey] = covered_devices.get(pkey, 0) + 1
                    dev_rssi_by_proxy.setdefault(pkey, {})[dev_key] = float(sample.ema_rssi)

        scores: dict[str, float] = {}
        eligible: list[str] = []
        roles: dict[str, str] = {}
        for k in all_keys:
            cl = self._clients.get(k)
            br = self._breakers.get(k)
            is_open = br is not None and br.state is BreakerState.OPEN
            has_conflict = bool(getattr(cl, "subscription_conflict", False)) if cl is not None else False
            free_slots = max(0, int(getattr(cl, "connections_free", 0) or 0)) if cl is not None else 0
            can_tx = (
                free_slots > 0
                or (bool(getattr(cl, "supports_adv_tx", False)) if cl is not None else False)
                or k in self._sessions
                or (self._session is not None and self._session.proxy_key == k)
            )
            if cl is None or not getattr(cl, "connected", False) or is_open or (has_conflict and not can_tx):
                roles[k] = "standby"
                continue
            h = self._health.get(k)
            seed = self._health_seeds.get(k, {})
            if h is not None and (hsr := _finite_num(h.success_rate)) is not None:
                sr = hsr
            elif (ssr := _finite_num(seed.get("success_rate"))) is not None:
                sr = ssr
            else:
                sr = 0.75
            sr_score = (sr - 0.5) * 24.0
            rtt = _finite_num(self._effective_rtt(k, cl))
            rtt_score = max(-15.0, 12.0 - min(rtt, 250.0) * 0.08) if rtt is not None else 0.0
            ack_ms = _finite_num(h.ema_ack_ms) if h is not None else None
            ack_score = max(-10.0, 8.0 - min(ack_ms, 2000.0) * 0.008) if ack_ms is not None else 0.0
            adv_bonus = 15.0 if getattr(cl, "supports_adv_tx", False) else 0.0
            slot_bonus = min(4, free_slots) * 3.0
            cov_bonus = min(10.0, covered_devices.get(k, 0) * 1.2)
            br_penalty = -10.0 if (br is not None and br.state is BreakerState.HALF_OPEN) else 0.0
            conflict_penalty = -12.0 if has_conflict else 0.0
            total = (
                50.0 + sr_score + rtt_score + ack_score + adv_bonus + slot_bonus + cov_bonus + br_penalty + conflict_penalty
            )
            scores[k] = round(total, 1)
            eligible.append(k)

        self._cluster_scores = scores
        if not eligible:
            self._cluster_primary = ""
            self._cluster_secondary = ""
            self._cluster_roles = roles
            self._cluster_reason = "no_eligible"
            return ("", "")

        eligible.sort(key=lambda pk: (scores[pk], pk), reverse=True)
        top_pk = eligible[0]
        top_score = scores[top_pk]
        prev_pri = self._cluster_primary
        prev_sec = self._cluster_secondary

        new_pri = top_pk
        reason = "initial"
        if prev_pri and prev_pri in scores:
            cur_score = scores[prev_pri]
            held_s = t - self._cluster_elected_at
            if prev_pri == top_pk or held_s < _ELECTION_MIN_HOLD_S or top_score < (cur_score + _ELECTION_HYSTERESIS):
                new_pri = prev_pri
                reason = self._cluster_reason or "steady"
            else:
                reason = "better_score_preempt"
        elif prev_pri:
            best_cand = top_pk
            if prev_sec and prev_sec in scores and scores[prev_sec] >= (top_score - 2.0):
                best_cand = prev_sec
            new_pri = best_cand
            reason = "failover"

        if new_pri != prev_pri:
            self._cluster_epoch += 1
            self._cluster_elected_at = t
            self._cluster_reason = reason
            _LOG.info(
                "Cluster Primary elected: %s (epoch=%d, reason=%s, score=%.1f)",
                new_pri,
                self._cluster_epoch,
                reason,
                scores.get(new_pri, 0.0),
            )
        elif not self._cluster_reason:
            self._cluster_reason = reason

        pri_cfg = self._configs.get(new_pri)
        pri_room = pri_cfg.room.strip().casefold() if (pri_cfg is not None and pri_cfg.room) else str(getattr(self._clients.get(new_pri), "room", "") or "").strip().casefold()
        pri_devs = dev_rssi_by_proxy.get(new_pri, {})

        new_sec = ""
        best_sec_score = -1e9
        for k in eligible:
            if k == new_pri:
                continue
            k_cfg = self._configs.get(k)
            k_room = k_cfg.room.strip().casefold() if (k_cfg is not None and k_cfg.room) else str(getattr(self._clients.get(k), "room", "") or "").strip().casefold()
            room_bonus = 10.0 if (k_room and pri_room and k_room != pri_room) else 0.0
            disjoint = 0
            for dkey in dev_rssi_by_proxy.get(k, {}):
                if dkey not in pri_devs or pri_devs[dkey] < -75.0:
                    disjoint += 1
            zone_score = scores[k] + room_bonus + min(8.0, disjoint * 2.0)
            if zone_score > best_sec_score:
                best_sec_score = zone_score
                new_sec = k

        for k in eligible:
            if k == new_pri:
                roles[k] = "primary"
            elif k == new_sec:
                roles[k] = "secondary"
            else:
                roles[k] = "follower"

        self._cluster_primary = new_pri
        self._cluster_secondary = new_sec
        self._cluster_roles = roles
        self._cluster_cache_ts = t
        self._cluster_cache_fp = fp
        return (new_pri, new_sec)
    def _promote_primary_session(self) -> ActiveGattSession | None:
        """Promote the healthiest connected secondary session when ``_session`` is absent."""
        best: tuple[int, float, ActiveGattSession] | None = None
        for pk, s in list(self._sessions.items()):
            cl = self._clients.get(pk)
            if cl is not None and not getattr(cl, "connected", False):
                self._sessions.pop(pk, None)
                continue
            br = self._breakers.get(pk)
            br_tier = 1 if (br is None or br.healthy) else 0
            eff_rssi = s.ema_rssi if s.ema_rssi is not None else float(s.rssi)
            cand = (br_tier, eff_rssi, s)
            if best is None or cand[:2] > best[:2]:
                best = cand
        self._session = best[2] if best is not None else None
        self._primary_key = self._session.proxy_key if self._session is not None else ""
        return self._session
    def _next_proxy_gen(self, proxy_key: str) -> int:
        self._proxy_gen_seq += 1
        gen = self._proxy_gen_seq
        self._proxy_gens[proxy_key] = gen
        return gen
    def _clear_session(
        self,
        *,
        proxy_key: str | None = None,
        notify: bool = True,
        promote: bool = True,
        expected_gen: int | None = None,
        require_gen_match: bool = False,
    ) -> ActiveGattSession | None:
        self._reconcile_sessions()
        if proxy_key is None:
            popped = self._session
            if popped is None and self._sessions:
                popped = next(iter(self._sessions.values()))
            self._sessions.clear()
            self._session = None
            self._primary_key = ""
            if notify and popped is not None:
                self._notify_gatt_disconnected()
            else:
                self._gatt_wake.set()
            return popped

        cur_sess = self._sessions.get(proxy_key)
        if cur_sess is None and self._session is not None and self._session.proxy_key == proxy_key:
            cur_sess = self._session
        if expected_gen is not None:
            if require_gen_match:
                if cur_sess is None or expected_gen == 0 or cur_sess.generation != expected_gen:
                    return None
            else:
                active_gen = self._proxy_gens.get(proxy_key)
                if active_gen is not None and active_gen != expected_gen:
                    return None
                if cur_sess is not None and cur_sess.generation not in (0, expected_gen):
                    return None

        popped = self._sessions.pop(proxy_key, None)
        if self._session is not None and self._session.proxy_key == proxy_key:
            popped = popped or self._session
            self._session = None
        if self._primary_key == proxy_key:
            self._primary_key = ""
        if popped is None:
            return None
        promoted = (self._promote_primary_session() if promote else None) if self._session is None else self._session
        self._gatt_wake.set()
        if notify and promoted is None:
            self._notify_gatt_disconnected()
        return popped
    def external_gatt_active(self) -> bool:
        """Return True when an external GATT owner (e.g. HA Bleak) is active."""
        return bool(self._external_gatt_active()) if self._external_gatt_active is not None else False
    @property
    def subscription_conflicts(self) -> list[str]:
        """Return proxy keys reporting a BLE advertisement single-subscriber conflict."""
        return [k for k, cl in self._clients.items() if bool(getattr(cl, "subscription_conflict", False))]
    def _proxy_tx_lock(self, proxy_key: str) -> asyncio.Lock:
        lock = self._proxy_tx_locks.get(proxy_key)
        if lock is None:
            if len(self._proxy_tx_locks) >= _MAX_PROXY_TRACKERS:
                evict = next(
                    (
                        k
                        for k, lk in self._proxy_tx_locks.items()
                        if k not in self._clients and k not in self._configs and not lk.locked()
                    ),
                    None,
                )
                if evict is None:
                    evict = next((k for k, lk in self._proxy_tx_locks.items() if not lk.locked()), None)
                if evict is not None:
                    self._proxy_tx_locks.pop(evict, None)
            lock = asyncio.Lock()
            self._proxy_tx_locks[proxy_key] = lock
        return lock
    def _evict_tracker(self, mapping: dict[str, Any]) -> None:
        evict = next((k for k in mapping if k not in self._clients and k not in self._configs), None)
        if evict is None:
            evict = next(iter(mapping))
        mapping.pop(evict, None)

    def _breaker_for(self, proxy_key: str) -> ProxyCircuitBreaker:
        br = self._breakers.get(proxy_key)
        if br is None:
            if len(self._breakers) >= _MAX_PROXY_TRACKERS:
                self._evict_tracker(self._breakers)
            br = ProxyCircuitBreaker()
            self._breakers[proxy_key] = br
        return br
    def _health_for(self, proxy_key: str) -> ProxyHealth:
        h = self._health.get(proxy_key)
        if h is None:
            if len(self._health) >= _MAX_PROXY_TRACKERS:
                self._evict_tracker(self._health)
            h = ProxyHealth()
            self._health[proxy_key] = h
        return h
    def _effective_rtt(self, proxy_key: str, client: Any | None) -> float | None:
        if client is not None:
            rtt = _finite_float(getattr(client, "rtt_ms", None))
            if rtt is not None:
                return rtt
        return _finite_float(self._health_seeds.get(proxy_key, {}).get("rtt_ms"))
    def _snapshot_client_rtt(self, proxy_key: str, client: Any | None) -> None:
        if client is None:
            return
        if (self._configs or self._shared_nodes) and proxy_key not in self._configs and proxy_key not in self._shared_nodes:
            return
        rtt = _finite_float(getattr(client, "rtt_ms", None))
        if rtt is not None:
            clamped = round(max(1.0, min(2000.0, rtt)), 2)
            seed = self._health_seeds.get(proxy_key)
            if seed is None:
                seed = {}
                _put_lru(self._health_seeds, proxy_key, seed, _MAX_HEALTH_SEEDS)
            else:
                self._health_seeds.move_to_end(proxy_key)
            seed["rtt_ms"] = clamped
    def export_health_seeds(self) -> dict[str, dict[str, float]]:
        """Export bounded per-proxy RTT, RSSI, and success-rate hints for fast restart warm-up."""
        out: dict[str, dict[str, float]] = {}
        seen: set[str] = set()
        for key in (*self._clients, *self._health, *self._health_seeds):
            if key in seen:
                continue
            seen.add(key)
            if len(out) >= _MAX_HEALTH_SEEDS:
                break
            entry: dict[str, float] = {}
            seed = self._health_seeds.get(key, {})
            rtt = self._effective_rtt(key, self._clients.get(key))
            if rtt is not None:
                entry["rtt_ms"] = round(max(1.0, min(2000.0, rtt)), 2)
            h = self._health.get(key)
            ema_rssi = h.ema_rssi if (h is not None and h.ema_rssi is not None) else _finite_float(seed.get("ema_rssi"))
            if ema_rssi is not None:
                entry["ema_rssi"] = round(max(-127.0, min(0.0, ema_rssi)), 2)
            if h is not None and (h.successes > 0.0 or h.failures > 0.0):
                entry["success_rate"] = round(max(0.0, min(1.0, h.success_rate)), 4)
            elif (seed_sr := _finite_float(seed.get("success_rate"))) is not None:
                entry["success_rate"] = round(max(0.0, min(1.0, seed_sr)), 4)
            if entry:
                out[key] = entry
        return out
    def import_health_seeds(self, seeds: Mapping[str, Any]) -> None:
        """Restore persisted per-proxy RTT, RSSI, and success-rate hints before ranking."""
        if not isinstance(seeds, Mapping):
            return
        for raw_key, raw_vals in seeds.items():
            key = str(raw_key or "").strip()
            if not key or not isinstance(raw_vals, Mapping):
                continue
            if len(self._health_seeds) >= _MAX_HEALTH_SEEDS and key not in self._health_seeds:
                break
            cleaned: dict[str, float] = {}
            if (raw_rtt := _finite_float(raw_vals.get("rtt_ms"))) is not None:
                rtt = round(max(1.0, min(2000.0, raw_rtt)), 2)
                cleaned["rtt_ms"] = rtt
                cl = self._clients.get(key)
                if cl is not None and getattr(cl, "rtt_ms", None) is None:
                    cl.rtt_ms = rtt
            if (raw_rssi := _finite_float(raw_vals.get("ema_rssi"))) is not None:
                rssi = round(max(-127.0, min(0.0, raw_rssi)), 2)
                cleaned["ema_rssi"] = rssi
                h = self._health_for(key)
                if h.ema_rssi is None:
                    h.ema_rssi = rssi
            if (raw_sr := _finite_float(raw_vals.get("success_rate"))) is not None:
                sr = round(max(0.0, min(1.0, raw_sr)), 4)
                cleaned["success_rate"] = sr
                h = self._health_for(key)
                if h.successes == 0.0 and h.failures == 0.0:
                    h.successes = sr * 6.0
                    h.failures = (1.0 - sr) * 6.0
            if cleaned:
                self._health_seeds[key] = cleaned
    def _spawn_bg(self, coro: Awaitable[object], *, name: str = "") -> asyncio.Task[Any] | None:
        return _spawn_bg_task(self._bg_tasks, coro, name=name)
    @property
    def has_connected_proxy(self) -> bool:
        return any(bool(getattr(c, "connected", False)) for c in self._clients.values())
    @property
    def has_unconflicted_proxy(self) -> bool:
        return any(
            bool(getattr(c, "connected", False)) and not bool(getattr(c, "subscription_conflict", False))
            for c in self._clients.values()
        )
    @property
    def has_gatt_proxy(self) -> bool:
        if self.active_session is not None:
            return True
        for c in self._clients.values():
            if not bool(getattr(c, "connected", False)):
                continue
            flags = int(getattr(getattr(c, "device_info_obj", None), "bluetooth_proxy_feature_flags", 0) or 0)
            active_ok = bool(getattr(c, "supports_active_connections", flags & BLE_PROXY_FEATURE_ACTIVE_CONNECTIONS))
            if active_ok and int(getattr(c, "connections_free", 0) or 0) > 0:
                return True
        return False
    @property
    def has_adv_tx(self) -> bool:
        return any(
            bool(getattr(c, "connected", False) and getattr(c, "supports_adv_tx", False))
            for c in self._clients.values()
        )
    @property
    def adv_tx_proxy_keys(self) -> list[str]:
        return [
            k for k, c in self._clients.items()
            if getattr(c, "connected", False) and getattr(c, "supports_adv_tx", False)
        ]
    def best_proxy_rtt_ms(self) -> float | None:
        """Return lowest finite proxy TCP RTT (ms) across connected proxies, if available."""
        best: float | None = None
        for key, cl in self._clients.items():
            if not getattr(cl, "connected", False):
                continue
            rtt = self._effective_rtt(key, cl)
            if rtt is not None and (best is None or rtt < best):
                best = rtt
        return best
    def best_adv_tx_rssi(
        self,
        target_did: str = "",
        target_mac: str = "",
        *,
        now: float | None = None,
    ) -> float | None:
        """Return strongest fresh direct EWMA RSSI (dBm) for target across healthy ADV-TX proxies."""
        if not (target_did or target_mac) or not self.has_adv_tx:
            return None
        t = time.monotonic() if now is None else now
        best: float | None = None
        dev_rssi_map = self._resolve_device_rssi_map(target_did=target_did, target_mac=target_mac)
        if dev_rssi_map:
            for pk, sample in dev_rssi_map.items():
                if (t - sample.last_seen) > _AFFINITY_STALE_S:
                    continue
                cl = self._clients.get(pk)
                if cl is None or not (getattr(cl, "connected", False) and getattr(cl, "supports_adv_tx", False)):
                    continue
                br = self._breakers.get(pk)
                if br is not None and not br.healthy:
                    continue
                val = float(sample.ema_rssi)
                if best is None or val > best:
                    best = val
        if best is None and self.adapter is not None:
            obs_fn = getattr(self.adapter, "proxy_observations", None)
            if callable(obs_fn):
                for lookup_key in (target_mac.strip().upper(), target_did.strip()):
                    if not lookup_key:
                        continue
                    for raw_pk, obs in (obs_fn(lookup_key) or {}).items():
                        if (t - float(getattr(obs, "last_seen", 0.0) or 0.0)) > _AFFINITY_STALE_S:
                            continue
                        pk = self._resolve_proxy_key(raw_pk)
                        cl = self._clients.get(pk)
                        if cl is None or not (getattr(cl, "connected", False) and getattr(cl, "supports_adv_tx", False)):
                            continue
                        br = self._breakers.get(pk)
                        if br is not None and not br.healthy:
                            continue
                        val = float(getattr(obs, "rssi_ewma", -100.0))
                        if best is None or val > best:
                            best = val
                    if best is not None:
                        break
        return best
    def _build_proxy_row(self, key: str, *, cfg: ProxyConfig | None, assigned: int) -> dict[str, Any]:
        client = self._clients.get(key)
        br = self._breakers.get(key)
        h = self._health.get(key)
        seed = self._health_seeds.get(key, {})
        rtt = _finite_num(getattr(client, "rtt_ms", None) if client else seed.get("rtt_ms"))
        ema_rssi = _finite_num(h.ema_rssi if (h is not None and h.ema_rssi is not None) else seed.get("ema_rssi"))
        ema_ack_ms = _finite_num(h.ema_ack_ms) if h is not None else None
        sr_raw = _finite_num(h.success_rate if h is not None else seed.get("success_rate", 0.75))
        sr = sr_raw if sr_raw is not None else 0.75
        row: dict[str, Any] = {
            "proxy_id": key,
            "node_id": key,
            "name": (cfg.name or key) if cfg is not None else key,
            "room": cfg.room if cfg is not None else (str(getattr(client, "room", "") or "") if client is not None else ""),
            "connected": bool(getattr(client, "connected", False)),
            "connections_free": int(getattr(client, "connections_free", 0) or 0) if client is not None else 0,
            "connections_limit": int(getattr(client, "connections_limit", 0) or 0) if client is not None else 0,
            "supports_adv_tx": bool(getattr(client, "supports_adv_tx", False)) if client is not None else False,
            "breaker": br.state.value if br is not None else BreakerState.CLOSED.value,
            "rtt_ms": round(frtt, 1) if (frtt := _finite_num(rtt)) is not None else None,
            "ema_rssi": round(frssi, 1) if (frssi := _finite_num(ema_rssi)) is not None else None,
            "ema_ack_ms": round(fack, 1) if (fack := _finite_num(ema_ack_ms)) is not None else None,
            "assigned_devices": assigned,
            "role": self._cluster_roles.get(key, "standby"),
            "election_score": self._cluster_scores.get(key),
            "success_rate": round(fsr, 4) if (fsr := _finite_num(sr)) is not None else 0.75,
            "adv_tx_ok": h.adv_tx_ok if h is not None else 0,
            "adv_tx_err": h.adv_tx_err if h is not None else 0,
            "gatt_tx_ok": h.gatt_tx_ok if h is not None else 0,
            "gatt_tx_err": h.gatt_tx_err if h is not None else 0,
            "subscription_confirmed": bool(getattr(client, "subscription_confirmed", False)) if client is not None else False,
            "subscription_conflict": bool(getattr(client, "subscription_conflict", False)) if client is not None else False,
            "scanner_state": getattr(client, "scanner_state", None) if client is not None else None,
            "scanner_mode": getattr(client, "scanner_mode", None) if client is not None else None,
            "source": "configured" if cfg is not None else "esphome",
        }
        if cfg is not None:
            row["host"] = cfg.host
            row["port"] = cfg.port
        elif client is not None:
            host = str(getattr(client, "host", "") or "").strip()
            if host:
                row["host"] = host
                row["port"] = int(getattr(client, "port", 6053) or 6053)
        return row
    @property
    def proxies(self) -> dict[str, dict[str, Any]]:
        """Configured and shared ESPHome proxy status rows keyed by proxy identifier."""
        self.elect_cluster_roles()
        assign_counts: dict[str, int] = {}
        for aff in self._device_affinity.values():
            if aff.owner_proxy:
                assign_counts[aff.owner_proxy] = assign_counts.get(aff.owner_proxy, 0) + 1
        rows: dict[str, dict[str, Any]] = {}
        for key, cfg in self._configs.items():
            rows[key] = self._build_proxy_row(key, cfg=cfg, assigned=assign_counts.get(key, 0))
        for nid in self._shared_nodes:
            rows[nid] = self._build_proxy_row(nid, cfg=None, assigned=assign_counts.get(nid, 0))
        return rows
    def mismatched_network_ids(self, now: float | None = None) -> list[str]:
        """Return hex Network IDs seen in nearby ``0x1828`` ads that do not match the active decoder."""
        t = time.monotonic() if now is None else now
        cutoff = t - self._candidate_ttl_s
        dec = self.decoder
        nids: set[str] = set()
        for k, entry in list(self._nearby_proxies.items()):
            if entry.last_seen < cutoff:
                self._nearby_proxies.pop(k, None)
                continue
            sd = entry.service_data
            if len(sd) >= 9 and sd[0] == 0x00:
                adv_nid = sd[1:9]
                if dec is None or not hmac.compare_digest(adv_nid, dec.network_id):
                    nids.add(adv_nid.hex())
        return sorted(nids)
    def recheck_nearby_network_matches(self) -> int:
        """Re-evaluate cached ``0x1828`` proxies against the current decoder; return matched count."""
        dec = self.decoder
        if dec is None:
            return 0
        dec_nid = dec.network_id
        topo_key = (getattr(self.state, "_rev", 0), len(dec.device_keys))
        now = time.monotonic()
        cutoff = now - self._candidate_ttl_s
        matched_count = 0
        for k, entry in list(self._nearby_proxies.items()):
            if entry.last_seen < cutoff:
                self._nearby_proxies.pop(k, None)
                continue
            if entry.cached_nid == dec_nid and entry.cached_topo_key == topo_key:
                matched, matched_addr = entry.cached_matched, entry.cached_matched_addr
            else:
                matched, matched_addr = dec.match_proxy_adv(entry.service_data)
                entry.cached_nid = dec_nid
                entry.cached_topo_key = topo_key
                entry.cached_matched = matched
                entry.cached_matched_addr = matched_addr
            if not matched:
                continue
            matched_count += 1
            prev = self._candidates.get(k)
            if prev is not None:
                prev.address_type = entry.address_type
                prev.rssi = entry.rssi
                prev.last_seen = max(prev.last_seen, entry.last_seen)
                if matched_addr is not None:
                    prev.matched_addr = matched_addr
            else:
                self._candidates[k] = ProxyCandidate(
                    proxy_key=entry.proxy_key,
                    ble_mac=entry.ble_mac,
                    address_type=entry.address_type,
                    rssi=entry.rssi,
                    last_seen=entry.last_seen,
                    matched_addr=matched_addr,
                    ema_rssi=float(entry.rssi),
                )
        if len(self._candidates) > _MAX_CANDIDATES:
            _prune_stale_entries(self._candidates, cutoff, cap_to=_MAX_CANDIDATES)
        if matched_count:
            self._gatt_wake.set()
        return matched_count
    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-safe status snapshot for the panel and diagnostics."""
        now = time.monotonic()
        proxies = list(self.proxies.values())
        connected = False
        adv_tx_proxies: list[str] = []
        subscription_conflicts: list[str] = []
        for proxy in proxies:
            if proxy.get("connected"):
                connected = True
                if proxy.get("supports_adv_tx"):
                    adv_tx_proxies.append(str(proxy["proxy_id"]))
            if proxy.get("subscription_conflict"):
                subscription_conflicts.append(str(proxy["proxy_id"]))
        sess = self._session
        all_sessions = self.active_sessions
        return {
            "connected": connected,
            "proxy_count": len(proxies),
            "proxies": proxies,
            "cluster": self.cluster_snapshot(now=now),
            "subscription_conflicts": subscription_conflicts,
            "mismatched_network_ids": self.mismatched_network_ids(),
            "adv_tx_proxies": adv_tx_proxies,
            "active_proxy": sess.proxy_key if sess is not None else "",
            "active_mac": sess.ble_mac if sess is not None else "",
            "gatt_session": (
                {
                    "proxy": sess.proxy_key,
                    "ble_mac": sess.ble_mac,
                    "mtu": sess.mtu,
                    "rssi": sess.rssi,
                    "uptime_s": round(max(0.0, now - sess.connected_at), 1),
                }
                if sess is not None
                else None
            ),
            "gatt_sessions": [
                {
                    "proxy": s.proxy_key,
                    "ble_mac": s.ble_mac,
                    "mtu": s.mtu,
                    "rssi": s.rssi,
                    "uptime_s": round(max(0.0, now - s.connected_at), 1),
                }
                for s in all_sessions
            ],
            "device_assignments": self.device_assignments_snapshot(now=now),
            "adv_tx": bool(adv_tx_proxies),
            "adv_total": self.adv_total,
            "candidate_count": len(self._candidates),
            "nearby_1828_count": len(self._nearby_proxies),
            "mesh_gatt_rx_total": self.mesh_gatt_rx_total,
            "mesh_tx_total": self.mesh_tx_total,
            "last_gatt_error": self.last_gatt_error,
        }
    def remove_proxy(self, proxy_id: str) -> None:
        """Remove a configured standalone proxy entry and stop its background loop."""
        pid = str(proxy_id or "").strip()
        if not pid:
            return
        self.set_proxies([c for k, c in self._configs.items() if k != pid])
    async def scan_proxies(self) -> list[dict[str, Any]]:
        """Return currently known proxy rows."""
        return list(self.proxies.values())
    async def reconnect_gatt(self, *, did: str = "", mac: str = "") -> dict[str, Any]:
        """Drop the active GATT proxy session and immediately connect the highest-RSSI candidate."""
        await self._disconnect_session()
        target_mac = str(mac or "").strip().upper()
        if did and not target_mac:
            dev = self.state.devices.get(did)
            if dev is not None and dev.mac:
                target_mac = dev.mac.upper()
        best = None
        if target_mac:
            best = max(
                (c for c in self._candidates.values() if c.ble_mac.upper() == target_mac),
                key=lambda c: c.rssi,
                default=None,
            )
        if best is None:
            best = self.select_best_candidate(ignore_backoff=True)
        if best is None:
            return {"connected": False, "reason": "no_candidate"}
        ok = await self.connect_gatt_candidate(best)
        return {"connected": ok, "proxy_key": best.proxy_key, "mac": best.ble_mac}
    @staticmethod
    def _is_ble_capable_node(manager: Any, node_id: str) -> bool:
        flags_fn = getattr(manager, "ble_feature_flags", None)
        svc_fn = getattr(manager, "has_service", None)
        if not callable(flags_fn) and not callable(svc_fn):
            return True
        if callable(flags_fn):
            with contextlib.suppress(TypeError, ValueError):
                if int(flags_fn(node_id) or 0) > 0:
                    return True
        if callable(svc_fn) and bool(svc_fn(node_id, "send_mesh_pdu")):
            return True
        return False
    def attach_esphome_manager(self, manager: Any) -> Callable[[], None]:
        """Share existing ``EspHomeManager`` ``:6053`` sockets without opening duplicates."""
        self._attached_managers.append(manager)
        for nid in manager.node_ids():
            if manager.get_client(nid) is not None and self._is_ble_capable_node(manager, nid):
                self._bind_shared_node(manager, nid)

        bound_tracked = False
        if (
            getattr(manager, "_tracked_addrs", None) is None
            and getattr(manager, "_ble_adv_callback", None) in (None, self.adapter.ingest_advertisement)
            and callable(getattr(manager, "set_tracked_addrs", None))
        ):
            manager.set_tracked_addrs(self._tracked_addr_ints)
            bound_tracked = True

        def _on_node(node_id: str, connected: bool) -> None:
            if connected and self._is_ble_capable_node(manager, node_id):
                self._bind_shared_node(manager, node_id)
            else:
                self._unbind_shared_node(node_id)

        def _on_adv(adv: Advertisement) -> None:
            already_forwarded = getattr(manager, "_ble_adv_callback", None) == self.adapter.ingest_advertisement
            self.ingest_advertisement(
                adv,
                proxy_key=adv.source_node,
                forward_to_adapter=not already_forwarded,
            )

        unsub_node = manager.add_node_listener(_on_node)
        unsub_adv = manager.add_ble_adv_listener(_on_adv)
        self._mgr_unsubs.extend((unsub_node, unsub_adv))

        def _detach() -> None:
            if manager in self._attached_managers:
                self._attached_managers.remove(manager)
            if bound_tracked and getattr(manager, "_tracked_addrs", None) == self._tracked_addr_ints:
                with contextlib.suppress(Exception):
                    manager.set_tracked_addrs(None)
            for u in (unsub_node, unsub_adv):
                with contextlib.suppress(Exception):
                    u()
                if u in self._mgr_unsubs:
                    self._mgr_unsubs.remove(u)
            for nid in list(self._shared_nodes):
                self._unbind_shared_node(nid)

        return _detach
    def _bind_shared_node(self, manager: Any, node_id: str) -> None:
        # Stop any redundant standalone socket for this node.
        if node_id in self._tasks or node_id in self._proxy_gens:
            self._stop_proxy_task(node_id)
        self._shared_nodes.add(node_id)
        self._next_proxy_gen(node_id)
        self._clients[node_id] = SharedProxyAdapter(manager, node_id, self._handle_gatt_notify)
        self._refresh_proxy_aliases()
        self._remap_cached_proxy_sources()
        self.recheck_nearby_network_matches()
        self.elect_cluster_roles()
    def _unbind_shared_node(self, node_id: str) -> None:
        self._shared_nodes.discard(node_id)
        gen = self._proxy_gens.pop(node_id, None)
        adapter = self._clients.pop(node_id, None)
        if isinstance(adapter, SharedProxyAdapter):
            snap_rtt = _finite_float(adapter.rtt_ms)
            if snap_rtt is not None:
                self._health_seeds.setdefault(node_id, {})["rtt_ms"] = round(max(1.0, min(2000.0, snap_rtt)), 2)
            adapter.close_sync()
        lk = self._proxy_tx_locks.get(node_id)
        if lk is not None and not lk.locked():
            self._proxy_tx_locks.pop(node_id, None)
        self._clear_session(proxy_key=node_id, notify=True, expected_gen=gen)
        self._refresh_proxy_aliases()
        self.elect_cluster_roles()
    def coalesce_stagger_batch(
        self,
        items: Sequence[tuple[str, str, Any, str, str]],
        *,
        now_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        """Coalesce and stagger a burst of `(target_id, attr, val, lane, gw_key)` commands via zero-JSON Rust FFI."""
        stagger: Any = getattr(self, "_stagger_q", None)
        if stagger is None:
            try:
                from unihome.core.native import get_native_core

                cls = getattr(get_native_core(), "BatchStaggerQueue", None)
                if not callable(cls):
                    return []
                stagger = cls()
                self._stagger_q = stagger
            except Exception:
                return []
        ts = int(now_ms if now_ms is not None else time.time() * 1000)
        batch_fn = getattr(stagger, "coalesce_batch_py", None)
        if callable(batch_fn):
            norm_items = [
                (str(tid), str(attr), val, str(lane), str(gw_key))
                for tid, attr, val, lane, gw_key in items
            ]
            return list(batch_fn(norm_items, ts, len(norm_items) + 16))
        for target_id, attr, value, lane, gw_key in items:
            stagger.enqueue(str(target_id), str(attr), json.dumps(value, allow_nan=False), str(lane), str(gw_key), ts)
        return json.loads(stagger.pop_ready_json(ts, len(items) + 16))
    def set_proxies(self, proxies: list[ProxyConfig]) -> None:
        """Configure standalone proxy endpoints (skips nodes already shared by ``EspHomeManager``)."""
        incoming = {
            p.key: p for p in proxies if p.enabled and p.host and p.key not in self._shared_nodes
        }
        removed = set(self._configs) - set(incoming)
        conn_modified = {
            k for k, cfg in incoming.items()
            if k in self._configs and self._configs[k].conn_sig() != cfg.conn_sig()
        }
        new_map: dict[str, ProxyConfig] = {}
        for k, cfg in incoming.items():
            existing = self._configs.get(k)
            new_map[k] = existing if existing is not None and existing == cfg else cfg
        self._configs = new_map
        if removed:
            for key in removed:
                lk = self._proxy_tx_locks.get(key)
                if lk is not None and not lk.locked():
                    self._proxy_tx_locks.pop(key, None)
            for ck in [k for k in self._candidates if k[0] in removed]:
                self._candidates.pop(ck, None)
            for bk in [k for k in self._cand_backoff if k[0] in removed]:
                self._cand_backoff.pop(bk, None)
            for pmap in self._device_proxy_rssi.values():
                for key in removed:
                    pmap.pop(key, None)
            for dkey, aff in list(self._device_affinity.items()):
                if aff.owner_proxy in removed:
                    self._device_affinity.pop(dkey, None)
                elif aff.backup_proxy in removed:
                    aff.backup_proxy = ""
        if self._health_seeds:
            for stale_seed in [k for k in self._health_seeds if k not in new_map and k not in self._shared_nodes]:
                self._health_seeds.pop(stale_seed, None)
        self._refresh_proxy_aliases()
        self._remap_cached_proxy_sources()
        if not self._running:
            return
        for key in removed | conn_modified:
            self._stop_proxy_task(key)
        for key, cfg in new_map.items():
            if key not in self._tasks or self._tasks[key].done():
                gen = self._next_proxy_gen(key)
                self._tasks[key] = asyncio.create_task(self._proxy_runner(cfg, gen), name=f"mesh-proxy-{key}")
    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        if self._adv_unsub is None:
            self._adv_unsub = self.adapter.add_adv_listener(self._on_adapter_adv, relevant_only=True)
        if self._mesh_unsub is None:
            self._mesh_unsub = self.adapter.add_mesh_listener(self._on_decoded_mesh_message)
        for key, cfg in list(self._configs.items()):
            if key not in self._shared_nodes and (key not in self._tasks or self._tasks[key].done()):
                gen = self._next_proxy_gen(key)
                self._tasks[key] = asyncio.create_task(self._proxy_runner(cfg, gen), name=f"mesh-proxy-{key}")
        if self._manager_task is None or self._manager_task.done():
            self._manager_task = asyncio.create_task(self._gatt_manager_loop(), name="mesh-gatt-mgr")
    async def stop(self) -> None:
        self._running = False
        self._proxy_gens.clear()
        self._gatt_wake.set()
        for ev in self._proxy_disc_events.values():
            ev.set()
        self.correlator.cancel_all()
        for unsub in list(self._mgr_unsubs):
            with contextlib.suppress(Exception):
                unsub()
        self._mgr_unsubs.clear()
        self._attached_managers.clear()
        if self._adv_unsub is not None:
            with contextlib.suppress(Exception):
                self._adv_unsub()
            self._adv_unsub = None
        if self._mesh_unsub is not None:
            with contextlib.suppress(Exception):
                self._mesh_unsub()
            self._mesh_unsub = None
        mgr_and_bg: list[asyncio.Task[Any]] = []
        if self._manager_task is not None:
            self._manager_task.cancel()
            mgr_and_bg.append(self._manager_task)
            self._manager_task = None
        for t in list(self._bg_tasks):
            if not t.done():
                t.cancel()
            mgr_and_bg.append(t)
        self._bg_tasks.clear()
        self._inflight_seg_acks.clear()
        if mgr_and_bg:
            mgr_and_bg_tasks = mgr_and_bg
        else:
            mgr_and_bg_tasks = []

        async def _teardown() -> None:
            try:
                if mgr_and_bg_tasks:
                    await asyncio.gather(*mgr_and_bg_tasks, return_exceptions=True)
            finally:
                old_sessions = self.active_sessions
                self._clear_session(notify=False)
                try:
                    for sess in old_sessions:
                        cl = self._clients.get(sess.proxy_key)
                        if cl is not None and getattr(cl, "connected", False):
                            with contextlib.suppress(Exception):
                                await asyncio.wait_for(cl.ble_disconnect(sess.ble_addr_int), timeout=1.5)
                finally:
                    proxy_tasks: list[asyncio.Task[Any]] = []
                    for key in list(self._tasks):
                        t = self._tasks.pop(key, None)
                        if t is not None and not t.done():
                            t.cancel()
                            proxy_tasks.append(t)
                    try:
                        if proxy_tasks:
                            await asyncio.gather(*proxy_tasks, return_exceptions=True)
                    finally:
                        for k, cl in self._clients.items():
                            self._snapshot_client_rtt(k, cl)
                        shared_adapters = [
                            cl for nid in list(self._shared_nodes)
                            if isinstance((cl := self._clients.get(nid)), SharedProxyAdapter)
                        ]
                        for nid in list(self._shared_nodes):
                            self._unbind_shared_node(nid)
                        clients = list(self._clients.values()) + shared_adapters
                        self._clients.clear()
                        self._shared_nodes.clear()
                        self._session = None
                        if clients:
                            await asyncio.gather(*(c.close() for c in clients), return_exceptions=True)

        await finish_cleanup(_teardown())
    def _stop_proxy_task(self, key: str) -> None:
        old_gen = self._proxy_gens.pop(key, None)
        ev = self._proxy_disc_events.pop(key, None)
        if ev is not None:
            ev.set()
        t = self._tasks.pop(key, None)
        if t is not None and not t.done():
            t.cancel()
            self._bg_tasks.add(t)

            def _reap_stopped(done_t: asyncio.Task[Any]) -> None:
                self._bg_tasks.discard(done_t)
                if not done_t.cancelled():
                    with contextlib.suppress(BaseException):
                        done_t.exception()

            t.add_done_callback(_reap_stopped)
        client = self._clients.pop(key, None)
        if client is not None and not isinstance(client, SharedProxyAdapter):
            self._spawn_bg(client.close(), name=f"mesh-proxy-close-{key}")
        self._clear_session(proxy_key=key, notify=True, expected_gen=old_gen)
        self.elect_cluster_roles()
    def _build_client(self, cfg: ProxyConfig) -> EspHomeProxyClient:
        if self._client_factory is not None:
            return self._client_factory(cfg)
        return EspHomeProxyClient(
            cfg.host,
            cfg.port,
            noise_psk=cfg.noise_psk,
            name=cfg.key,
            on_raw_adv=lambda _pname, adv, k=cfg.key: self.ingest_advertisement(adv, proxy_key=k),
            on_gatt_notify=lambda _pname, addr, handle, data, k=cfg.key: self._handle_gatt_notify(k, addr, handle, data),
            on_disconnect=lambda _pname, _reason, k=cfg.key: self._handle_proxy_disconnect(k),
        )

    async def _proxy_runner(self, cfg: ProxyConfig, gen: int | None = None) -> None:
        if gen is None:
            gen = self._proxy_gens.get(cfg.key) or self._next_proxy_gen(cfg.key)
        bo = ConnectionBackoff(1.5, 30.0)
        br = self._breaker_for(cfg.key)
        disc_ev = asyncio.Event()
        self._proxy_disc_events[cfg.key] = disc_ev
        try:
            while self._running and cfg.key in self._configs and self._proxy_gens.get(cfg.key) == gen:
                if not br.acquire():
                    if br.state is BreakerState.OPEN:
                        rem = max(0.25, (br._opened_at + br._cur_cooldown) - time.monotonic())
                    else:
                        rem = 0.5
                    await asyncio.sleep(min(rem, 30.0))
                    continue
                client = self._build_client(cfg)
                if self._client_factory is None:
                    client._on_raw_adv = (
                        lambda _pname, adv, k=cfg.key, cl=client, g=gen: self._on_client_raw_adv(k, cl, adv, gen=g)
                    )
                    client._on_gatt_notify = (
                        lambda _pname, addr, handle, data, k=cfg.key, cl=client, g=gen: self._on_client_gatt_notify(
                            k, cl, addr, handle, data, gen=g
                        )
                    )
                    client._on_disconnect = (
                        lambda _pname, _reason, k=cfg.key, ev=disc_ev, cl=client, g=gen: self._on_client_disconnect(
                            k, cl, ev, gen=g
                        )
                    )
                seed_rtt = _finite_num(self._health_seeds.get(cfg.key, {}).get("rtt_ms"))
                if seed_rtt is not None and seed_rtt >= 0.0:
                    client.rtt_ms = seed_rtt
                self._clients[cfg.key] = client
                session_t0 = 0.0
                disc_ev.clear()
                try:
                    await client.connect(timeout=10.0)
                    await client.subscribe_bluetooth()
                    if (
                        not self._running
                        or self._configs.get(cfg.key) is not cfg
                        or self._proxy_gens.get(cfg.key) != gen
                        or self._clients.get(cfg.key) is not client
                    ):
                        break
                    session_t0 = time.monotonic()
                    br.record_success()
                    self._refresh_proxy_aliases()
                    self._remap_cached_proxy_sources()
                    self.recheck_nearby_network_matches()
                    self.elect_cluster_roles(now=session_t0)
                    self._gatt_wake.set()
                    while (
                        self._running
                        and client.connected
                        and cfg.key in self._configs
                        and self._proxy_gens.get(cfg.key) == gen
                    ):
                        disc_ev.clear()
                        if not client.connected:
                            break
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(disc_ev.wait(), timeout=30.0)
                    wait_s = bo.after_session(time.monotonic() - session_t0)
                except asyncio.CancelledError:
                    br.release()
                    return
                except Exception as exc:
                    _LOG.debug("ESPHome proxy %s error: %s", cfg.key, exc)
                    br.record_failure()
                    wait_s = bo.after_session(time.monotonic() - session_t0) if session_t0 else bo.next()
                finally:
                    is_current = (
                        self._proxy_gens.get(cfg.key) == gen and self._clients.get(cfg.key) is client
                    )
                    if is_current:
                        self._snapshot_client_rtt(cfg.key, client)
                        self._clients.pop(cfg.key, None)
                        self._clear_session(proxy_key=cfg.key, notify=True, expected_gen=gen)
                        self.elect_cluster_roles()
                    else:
                        self._clear_session(
                            proxy_key=cfg.key,
                            notify=False,
                            expected_gen=gen,
                            require_gen_match=True,
                        )
                    with contextlib.suppress(Exception):
                        await client.close()
                if not self._running or cfg.key not in self._configs or self._proxy_gens.get(cfg.key) != gen:
                    return
                await asyncio.sleep(wait_s)
        finally:
            if self._proxy_disc_events.get(cfg.key) is disc_ev:
                self._proxy_disc_events.pop(cfg.key, None)
            cur_task = asyncio.current_task()
            if cur_task is not None and self._tasks.get(cfg.key) is cur_task:
                self._tasks.pop(cfg.key, None)
    def _on_client_raw_adv(
        self,
        proxy_key: str,
        client: Any,
        adv: Advertisement,
        *,
        gen: int | None = None,
    ) -> None:
        if (gen is not None and self._proxy_gens.get(proxy_key) != gen) or self._clients.get(proxy_key) is not client:
            return
        self.ingest_advertisement(adv, proxy_key=proxy_key)
    def _on_client_gatt_notify(
        self,
        proxy_key: str,
        client: Any,
        addr: int,
        handle: int,
        data: bytes,
        *,
        gen: int | None = None,
    ) -> None:
        if (gen is not None and self._proxy_gens.get(proxy_key) != gen) or self._clients.get(proxy_key) is not client:
            return
        self._handle_gatt_notify(proxy_key, addr, handle, data)
    def _on_client_disconnect(
        self,
        proxy_key: str,
        client: Any,
        disc_ev: asyncio.Event | None = None,
        *,
        gen: int | None = None,
    ) -> None:
        if disc_ev is not None:
            disc_ev.set()
        if (gen is not None and self._proxy_gens.get(proxy_key) != gen) or self._clients.get(proxy_key) is not client:
            return
        self._handle_proxy_disconnect(proxy_key, gen=gen)
    def _handle_proxy_disconnect(self, proxy_key: str, *, gen: int | None = None) -> None:
        if gen is not None and self._proxy_gens.get(proxy_key) != gen:
            return
        self._breaker_for(proxy_key).force_open()
        ev = self._proxy_disc_events.get(proxy_key)
        if ev is not None:
            ev.set()
        self._clear_session(proxy_key=proxy_key, notify=True, expected_gen=gen)
        self.elect_cluster_roles()
    def observe_device_rssi(
        self,
        device_key: str,
        proxy_key: str,
        rssi: int,
        *,
        now: float | None = None,
    ) -> None:
        """Record smoothed per-device RSSI for proximity affinity and cluster zone selection."""
        dkey = str(device_key or "").strip()
        pkey = str(proxy_key or "").strip()
        if not dkey or not pkey or not (-127 <= int(rssi) <= 0):
            return
        t = time.monotonic() if now is None else now
        pmap = self._device_proxy_rssi.get(dkey)
        if pmap is None:
            pmap = {}
            _put_lru(self._device_proxy_rssi, dkey, pmap, _MAX_DEVICE_RSSI_DEVICES)
        else:
            self._device_proxy_rssi.move_to_end(dkey)
            if len(pmap) >= _MAX_PROXIES_PER_DEV:
                cutoff = t - _DEVICE_RSSI_TTL_S
                for stale_k in [k for k, v in pmap.items() if v.last_seen < cutoff]:
                    pmap.pop(stale_k, None)
        prev = pmap.get(pkey)
        if prev is None:
            while len(pmap) >= _MAX_PROXIES_PER_DEV:
                oldest = min(pmap.items(), key=lambda kv: kv[1].last_seen)[0]
                pmap.pop(oldest, None)
            pmap[pkey] = _DeviceProxyRssiSample(ema_rssi=float(rssi), last_seen=t)
        else:
            prev.ema_rssi = (1.0 - _RSSI_EWMA_ALPHA) * prev.ema_rssi + _RSSI_EWMA_ALPHA * float(rssi)
            prev.last_seen = t
        npool = self._get_native_proxy_pool()
        if npool is not None:
            npool.observe_rssi(dkey, pkey, int(rssi), float(t))
    def ingest_advertisement(
        self,
        adv: Advertisement,
        *,
        proxy_key: str = "",
        forward_to_adapter: bool = True,
    ) -> int:
        """Process raw BLE adv from a proxy: track 0x1828 candidates & fan out to BleAdapter."""
        now = adv.rx_mono or time.monotonic()
        raw_snode = proxy_key or adv.source_node
        snode = self._resolve_proxy_key(raw_snode) if raw_snode else ""
        if (snode and self.is_excluded_source(snode)) or (
            raw_snode and raw_snode != snode and self.is_excluded_source(raw_snode)
        ):
            if forward_to_adapter:
                self._in_adapter_forward = True
                try:
                    return self.adapter.ingest_advertisement(adv, source_node=snode or raw_snode)
                finally:
                    self._in_adapter_forward = False
            return 0
        self.adv_total += 1
        if snode:
            h = self._health.get(snode)
            if h is None:
                h = self._health_for(snode)
            h.observe_rssi(adv.rssi)
            if adv.mac:
                norm_mac = adv.mac.strip().upper()
                if norm_mac in self._device_proxy_rssi or norm_mac in self._tracked_macs():
                    self.observe_device_rssi(norm_mac, snode, adv.rssi, now=now)
        mesh_proxy = adv.mesh_proxy
        nearby_entry: _NearbyProxy | None = None
        if mesh_proxy and snode and adv.mac:
            sdata = mesh_proxy if type(mesh_proxy) is bytes else bytes(mesh_proxy)
            nkey = (snode, adv.mac)
            nearby_entry = self._nearby_proxies.get(nkey)
            if nearby_entry is not None:
                nearby_entry.address_type = adv.address_type
                nearby_entry.rssi = adv.rssi
                nearby_entry.last_seen = now
                if nearby_entry.service_data != sdata:
                    nearby_entry.service_data = sdata
                    nearby_entry.cached_nid = b""
                    nearby_entry.cached_topo_key = (-1, -1)
                    nearby_entry.cached_matched = False
                    nearby_entry.cached_matched_addr = None
            else:
                nearby_entry = _NearbyProxy(
                    proxy_key=snode,
                    ble_mac=adv.mac,
                    address_type=adv.address_type,
                    rssi=adv.rssi,
                    last_seen=now,
                    service_data=sdata,
                )
                self._nearby_proxies[nkey] = nearby_entry
                if len(self._nearby_proxies) > _MAX_CANDIDATES:
                    _prune_stale_entries(self._nearby_proxies, now - self._candidate_ttl_s, cap_to=_MAX_CANDIDATES)
        dec = self.decoder
        if dec is not None and mesh_proxy:
            if nearby_entry is not None:
                dec_nid = dec.network_id
                topo_key = (getattr(self.state, "_rev", 0), len(dec.device_keys))
                if nearby_entry.cached_nid == dec_nid and nearby_entry.cached_topo_key == topo_key:
                    matched, matched_addr = nearby_entry.cached_matched, nearby_entry.cached_matched_addr
                else:
                    matched, matched_addr = dec.match_proxy_adv(nearby_entry.service_data)
                    nearby_entry.cached_nid = dec_nid
                    nearby_entry.cached_topo_key = topo_key
                    nearby_entry.cached_matched = matched
                    nearby_entry.cached_matched_addr = matched_addr
            else:
                matched, matched_addr = dec.match_proxy_adv(mesh_proxy)
            if matched and snode and adv.mac:
                key = (snode, adv.mac)
                prev = self._candidates.get(key)
                if prev is not None:
                    prev_ema = prev.ema_rssi if prev.ema_rssi is not None else float(prev.rssi)
                    prev.address_type = adv.address_type
                    prev.rssi = adv.rssi
                    prev.last_seen = now
                    prev.matched_addr = matched_addr if matched_addr is not None else prev.matched_addr
                    prev.ema_rssi = (1.0 - _RSSI_EWMA_ALPHA) * prev_ema + _RSSI_EWMA_ALPHA * float(adv.rssi)
                else:
                    self._candidates[key] = ProxyCandidate(
                        proxy_key=snode,
                        ble_mac=adv.mac,
                        address_type=adv.address_type,
                        rssi=adv.rssi,
                        last_seen=now,
                        matched_addr=matched_addr,
                        ema_rssi=float(adv.rssi),
                    )
                    if self._session is None:
                        self._gatt_wake.set()
                if (
                    live_sess := self._sessions.get(snode)
                ) is not None and live_sess.ble_mac == adv.mac:
                    live_sess.rssi = adv.rssi
                    prev_ema = live_sess.ema_rssi if live_sess.ema_rssi is not None else float(live_sess.rssi)
                    live_sess.ema_rssi = (1.0 - _RSSI_EWMA_ALPHA) * prev_ema + _RSSI_EWMA_ALPHA * float(adv.rssi)
                elif (
                    self._session is not None
                    and self._session.proxy_key == snode
                    and self._session.ble_mac == adv.mac
                ):
                    self._session.rssi = adv.rssi
                    prev_ema = self._session.ema_rssi if self._session.ema_rssi is not None else float(self._session.rssi)
                    self._session.ema_rssi = (1.0 - _RSSI_EWMA_ALPHA) * prev_ema + _RSSI_EWMA_ALPHA * float(adv.rssi)
                if matched_addr is not None:
                    hit = self.state.device_by_address(matched_addr)
                    if hit is not None:
                        self.observe_device_rssi(hit[0].did, snode, adv.rssi, now=now)
                if len(self._candidates) > _MAX_CANDIDATES:
                    _prune_stale_entries(self._candidates, now - self._candidate_ttl_s, cap_to=_MAX_CANDIDATES)
        if forward_to_adapter:
            self._in_adapter_forward = True
            try:
                count = self.adapter.ingest_advertisement(adv, source=self._source, source_node=snode)
            finally:
                self._in_adapter_forward = False
        else:
            count = 0
        if dec is not None:
            dec_iv = int(getattr(dec, "iv_index", 0) or 0)
            if dec_iv > self.state.iv_index:
                self.state.update_iv_index(dec_iv, persist=True)
            if dec.has_pending_segment_acks():
                self._schedule_pending_segment_acks()
        return count
    def _handle_gatt_notify(self, proxy_key: str, addr: int, handle: int, data: bytes) -> None:
        proxy_key = self._resolve_proxy_key(proxy_key)
        self._reconcile_sessions()
        sess = self._sessions.get(proxy_key)
        if sess is None or sess.ble_addr_int != addr:
            sess = (
                self._session
                if (self._session is not None and self._session.proxy_key == proxy_key and self._session.ble_addr_int == addr)
                else None
            )
        if sess is None:
            return
        if handle == 0 and not data:
            self._clear_session(proxy_key=proxy_key, notify=True)
            return
        if handle != sess.handle_data_out or not data:
            return
        assembled = sess.sar.feed(data)
        if assembled is None or self.decoder is None:
            return
        mtype, payload = assembled
        if mtype == meshmod.PROXY_MSG_BEACON:
            info = self.decoder.ingest_beacon(payload)
            if info is not None:
                self.state.update_iv_index(
                    int(info["iv_index"]), iv_update=bool(info.get("iv_update"))
                )
            return
        if mtype == meshmod.PROXY_MSG_NETWORK:
            self.mesh_gatt_rx_total += 1
            self.adapter.ingest_mesh_pdu(
                payload, source=self._source, source_node=proxy_key, rssi=sess.rssi, adv_mac=sess.ble_mac
            )
            self._schedule_pending_segment_acks()
    def _filter_unsent_seg_acks(self, ack_pdus: Iterable[bytes], now: float | None = None) -> list[bytes]:
        ts = time.monotonic() if now is None else now
        out: list[bytes] = []
        for p in ack_pdus:
            if not p or p in self._inflight_seg_acks:
                continue
            last_ts = self._sent_seg_ack_ts.get(p)
            if last_ts is not None and (ts - last_ts) < _SEG_ACK_TX_COOLDOWN_S:
                continue
            if p not in out:
                out.append(p)
        return out

    def _schedule_pending_segment_acks(self) -> None:
        dec = self.decoder
        if dec is None:
            return
        has_acks = (
            dec.has_pending_segment_acks()
            if hasattr(dec, "has_pending_segment_acks")
            else bool(getattr(dec, "_pending_seg_acks", None))
        )
        if not has_acks:
            return
        if not self.has_active_gatt and not self.has_adv_tx:
            return
        acks = dec.pop_pending_segment_acks()
        if not acks:
            return
        active_pdus = self._filter_unsent_seg_acks(acks)
        if not active_pdus:
            return
        self._inflight_seg_acks.update(active_pdus)
        task = self._spawn_bg(self._send_segment_acks(active_pdus, _premarked=True), name="mesh-seg-ack")
        if task is None:
            self._inflight_seg_acks.difference_update(active_pdus)
            self._requeue_segment_acks(active_pdus)
        else:
            task.add_done_callback(
                lambda _t, pdus=tuple(active_pdus): self._inflight_seg_acks.difference_update(pdus)
            )
    def _requeue_segment_acks(self, ack_pdus: list[bytes]) -> None:
        dec = self.decoder
        if dec is None or not ack_pdus:
            return
        if hasattr(dec, "requeue_pending_segment_acks"):
            dec.requeue_pending_segment_acks(ack_pdus)
            return
        q = getattr(dec, "_pending_seg_acks", None)
        if q is not None:
            for pdu in reversed(ack_pdus):
                if pdu and pdu not in q:
                    q.appendleft(pdu)
    def _mark_seg_acks_sent(self, pdus: Iterable[bytes], now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        cutoff = ts - (_SEG_ACK_TX_COOLDOWN_S * 4.0)
        while self._sent_seg_ack_ts:
            oldest_k, oldest_ts = next(iter(self._sent_seg_ack_ts.items()))
            if oldest_ts <= cutoff or len(self._sent_seg_ack_ts) >= _MAX_SENT_SEG_ACKS:
                self._sent_seg_ack_ts.pop(oldest_k, None)
            else:
                break
        for p in pdus:
            if p:
                self._sent_seg_ack_ts.pop(p, None)
                self._sent_seg_ack_ts[p] = ts

    async def _send_segment_acks(self, ack_pdus: list[bytes], *, _premarked: bool = False) -> None:
        if not ack_pdus:
            return
        if _premarked:
            active_pdus = list(ack_pdus)
        else:
            active_pdus = self._filter_unsent_seg_acks(ack_pdus)
            if not active_pdus:
                return
            self._inflight_seg_acks.update(active_pdus)
        unsent_pdus: list[bytes] = list(active_pdus)
        try:
            if self.has_active_gatt:
                ordered = self._select_ordered_gatt_sessions()
                if not ordered:
                    return
                sess, client = ordered[0]
                async with self._proxy_tx_lock(sess.proxy_key):
                    if (self._sessions.get(sess.proxy_key) is not sess and self._session is not sess) or not getattr(
                        client, "connected", False
                    ):
                        return
                    try:
                        chunks = (
                            meshmod.sar_encode(meshmod.PROXY_MSG_NETWORK, active_pdus[0], mtu=sess.mtu)
                            if len(active_pdus) == 1
                            else [
                                chunk
                                for net_pdu in active_pdus
                                for chunk in meshmod.sar_encode(meshmod.PROXY_MSG_NETWORK, net_pdu, mtu=sess.mtu)
                            ]
                        )
                        await _write_gatt_chunks_paced(client, sess.ble_addr_int, sess.handle_data_in, chunks)
                        self.mesh_tx_total += len(active_pdus)
                        self._mark_seg_acks_sent(active_pdus)
                        unsent_pdus.clear()
                    except Exception as exc:
                        _LOG.debug("Segment Ack TX failed on %s: %s", sess.ble_mac, exc)
                return
            if self.has_adv_tx:
                dec = self.decoder
                target_fn = getattr(dec, "ack_target_for", None) if dec is not None else None
                by_addr_fn = getattr(self.state, "device_by_address", None)
                grouped: dict[tuple[str, str], list[bytes]] = {}
                for p in active_pdus:
                    tdid = ""
                    tmac = ""
                    if callable(target_fn) and callable(by_addr_fn):
                        dst_addr = int(target_fn(p) or 0)
                        if dst_addr > 0:
                            hit = by_addr_fn(dst_addr)
                            if hit is not None:
                                tdid = str(getattr(hit[0], "did", "") or "")
                                tmac = str(getattr(hit[0], "mac", "") or "")
                    grouped.setdefault((tdid, tmac), []).append(p)
                still_unsent: list[bytes] = []
                for (tdid, tmac), grp_pdus in grouped.items():
                    if tdid or tmac:
                        ok = bool(
                            await self.send_mesh_pdus(
                                grp_pdus,
                                repeats=1,
                                target_did=tdid,
                                target_mac=tmac,
                                max_adv_proxies=1,
                            )
                        )
                    else:
                        ok = bool(await self.send_mesh_pdus(grp_pdus, repeats=1, max_adv_proxies=1))
                    if ok:
                        self._mark_seg_acks_sent(grp_pdus)
                    else:
                        still_unsent.extend(grp_pdus)
                unsent_pdus = still_unsent
        finally:
            self._inflight_seg_acks.difference_update(active_pdus)
            if unsent_pdus:
                self._requeue_segment_acks(unsent_pdus)
    def _record_cand_failure(self, proxy_key: str, ble_mac: str, now: float | None = None) -> float:
        ts = time.monotonic() if now is None else now
        key = (proxy_key, ble_mac)
        entry = self._cand_backoff.get(key)
        bo = entry[0] if entry is not None else Backoff(
            CAND_BACKOFF_MIN_S, CAND_BACKOFF_MAX_S, jitter="spread", spread=0.2
        )
        delay = max(CAND_BACKOFF_MIN_S, min(CAND_BACKOFF_MAX_S, bo.next()))
        self._cand_backoff[key] = (bo, ts + delay)
        if len(self._cand_backoff) > _MAX_BACKOFF_ENTRIES:
            for bk in [k for k, (_b, ra) in self._cand_backoff.items() if ra <= ts]:
                self._cand_backoff.pop(bk, None)
            while len(self._cand_backoff) > _MAX_BACKOFF_ENTRIES:
                self._cand_backoff.pop(next(iter(self._cand_backoff)), None)
        return delay
    def _clear_cand_failure(self, proxy_key: str, ble_mac: str) -> None:
        self._cand_backoff.pop((proxy_key, ble_mac), None)
    def _proxy_score(self, proxy_key: str, client: Any) -> tuple[int, float, float]:
        br = self._breakers.get(proxy_key)
        healthy = 1 if (br is None or br.healthy) else 0
        rate = self._health_for(proxy_key).success_rate
        eff_rtt = self._effective_rtt(proxy_key, client)
        rtt = float(eff_rtt if eff_rtt is not None else 20.0)
        return healthy, rate, -rtt
    def _candidate_score(self, cand: ProxyCandidate, client: Any) -> tuple[int, float, float, float]:
        healthy, rate, neg_rtt = self._proxy_score(cand.proxy_key, client)
        rssi_val = cand.ema_rssi if cand.ema_rssi is not None else float(cand.rssi)
        return (healthy, rssi_val, rate, neg_rtt)

    def _is_fragile_gatt_candidate(self, ble_mac: str) -> bool:
        """Return True for low-RAM inline BLE Mesh breakers that freeze if used as a 0x1828 GATT proxy."""
        norm = str(ble_mac or "").strip().upper()
        if not norm:
            return False
        model = ""
        if callable(self._model_for_address):
            with contextlib.suppress(Exception):
                model = str(self._model_for_address(norm) or "").strip().lower()
        if not model:
            devs = getattr(self.state, "devices", None)
            if isinstance(devs, Mapping):
                compact = norm.replace(":", "")
                for mdev in devs.values():
                    dmac = str(getattr(mdev, "mac", "") or "").strip().upper().replace(":", "")
                    if dmac and dmac == compact:
                        model = str(getattr(mdev, "model", "") or "").strip().lower()
                        break
        return bool(model and model.startswith(_FRAGILE_GATT_PROXY_PREFIXES))

    def select_best_candidate(
        self,
        now: float | None = None,
        *,
        ignore_backoff: bool = False,
        exclude: tuple[str, str] | None = None,
        prefer_mac: str = "",
    ) -> ProxyCandidate | None:
        """Select strongest-RSSI fresh ``0x1828`` candidate on a connected proxy with free slots."""
        t = time.monotonic() if now is None else now
        cluster_pri, _ = self.elect_cluster_roles(now=t)
        cutoff = t - self._candidate_ttl_s
        pref = prefer_mac.strip().upper()
        adv_ready = self.has_adv_tx
        expired: list[tuple[str, str]] = []
        best_score: tuple[int, int, int, float, float, float] | None = None
        best_cand: ProxyCandidate | None = None
        best_bo_key: tuple[int, float, int] | None = None
        best_bo_cand: ProxyCandidate | None = None
        for k, cand in self._candidates.items():
            if cand.last_seen < cutoff:
                expired.append(k)
                continue
            if exclude is not None and k == exclude:
                continue
            fragile = self._is_fragile_gatt_candidate(cand.ble_mac)
            if fragile and adv_ready:
                continue
            client = self._clients.get(cand.proxy_key)
            if client is None or not getattr(client, "connected", False) or int(getattr(client, "connections_free", 0)) <= 0:
                continue
            br = self._breakers.get(cand.proxy_key)
            if br is not None and br.state is BreakerState.OPEN and not ignore_backoff:
                continue
            bo = self._cand_backoff.get(k)
            if bo is not None and bo[1] > t:
                if ignore_backoff and best_cand is None:
                    bo_key = (1 if fragile else 0, bo[1], -cand.rssi)
                    if best_bo_key is None or bo_key < best_bo_key:
                        best_bo_key = bo_key
                        best_bo_cand = cand
                continue
            healthy, rssi_val, rate, neg_rtt = self._candidate_score(cand, client)
            if cluster_pri and cand.proxy_key == cluster_pri:
                rssi_val += 2.0
            pref_hit = 1 if (pref and cand.ble_mac == pref) else 0
            non_fragile = 0 if fragile else 1
            score = (non_fragile, healthy, pref_hit, rssi_val, rate, neg_rtt)
            if best_score is None or score > best_score:
                best_score = score
                best_cand = cand
        for k in expired:
            self._candidates.pop(k, None)
        if best_cand is not None:
            return best_cand
        return best_bo_cand if ignore_backoff else None
    def select_secondary_candidate(self, now: float | None = None) -> ProxyCandidate | None:
        """Select a distinct-proxy, distinct-node ``0x1828`` candidate with ``>= 2`` free BLE slots."""
        self._reconcile_sessions()
        if len(self._sessions) >= self._max_gatt_sessions:
            return None
        t = time.monotonic() if now is None else now
        _pri, cluster_sec = self.elect_cluster_roles(now=t)
        cutoff = t - self._candidate_ttl_s
        sessions = self.active_sessions
        used_proxies = {s.proxy_key for s in sessions}
        used_macs = {s.ble_mac for s in sessions}
        best_score: tuple[int, float, float, float] | None = None
        best_cand: ProxyCandidate | None = None
        for k, cand in list(self._candidates.items()):
            if cand.last_seen < cutoff:
                self._candidates.pop(k, None)
                continue
            if cand.proxy_key in used_proxies or cand.ble_mac in used_macs:
                continue
            if self._is_fragile_gatt_candidate(cand.ble_mac):
                continue
            client = self._clients.get(cand.proxy_key)
            if client is None or not getattr(client, "connected", False):
                continue
            if int(getattr(client, "connections_free", 0) or 0) < _SECONDARY_GATT_MIN_FREE_SLOTS:
                continue
            br = self._breakers.get(cand.proxy_key)
            if br is not None and not br.healthy:
                continue
            bo = self._cand_backoff.get(k)
            if bo is not None and bo[1] > t:
                continue
            healthy, rssi_val, rate, neg_rtt = self._candidate_score(cand, client)
            if cluster_sec and cand.proxy_key == cluster_sec:
                rssi_val += 6.0
            score = (healthy, rssi_val, rate, neg_rtt)
            if best_score is None or score > best_score:
                best_score = score
                best_cand = cand
        return best_cand
    def should_roam(self, best: ProxyCandidate, now: float | None = None) -> bool:
        """Return True when *best* significantly outperforms the active GATT session without thrashing."""
        sess = self._session
        if sess is None:
            return True
        if best.proxy_key == sess.proxy_key and best.ble_mac == sess.ble_mac:
            return False
        t = time.monotonic() if now is None else now
        if (t - sess.connected_at) < self._roam_cooldown_s:
            return False
        if sess.last_tx_at > 0.0 and (t - sess.last_tx_at) < _ROAM_IDLE_TX_S:
            return False
        for other in self.active_sessions:
            if other is not sess and other.ble_mac == best.ble_mac:
                return False
        best_rssi = best.ema_rssi if best.ema_rssi is not None else float(best.rssi)
        sess_rssi = sess.ema_rssi if sess.ema_rssi is not None else float(sess.rssi)
        return best_rssi >= sess_rssi + self._roam_delta_db
    def _notify_gatt_disconnected(self) -> None:
        self._gatt_wake.set()
        if self._on_gatt_disconnected is not None:
            with contextlib.suppress(Exception):
                self._on_gatt_disconnected()
    async def _disconnect_session(self, *, proxy_key: str | None = None) -> None:
        self._reconcile_sessions()
        target_pk = proxy_key if proxy_key is not None else (self._session.proxy_key if self._session is not None else None)
        if target_pk is None:
            return
        sess = self._clear_session(proxy_key=target_pk, notify=True)
        if sess is None:
            return
        client = self._clients.get(sess.proxy_key)
        if client is not None and getattr(client, "connected", False):
            with contextlib.suppress(Exception):
                await client.ble_disconnect(sess.ble_addr_int)
    def _gatt_loop_timeout(self, now: float | None = None) -> float:
        t = time.monotonic() if now is None else now
        if not self.state.keys_ready or self.external_gatt_active():
            return 15.0
        if self._session is not None:
            rem_roam = max(1.5, self._roam_cooldown_s - (t - self._session.connected_at))
            return min(15.0, rem_roam)
        if self._candidates:
            waits = [
                max(0.5, bo[1] - t)
                for k in self._candidates
                if (bo := self._cand_backoff.get(k)) is not None and bo[1] > t
            ]
            return min(15.0, min(waits)) if len(waits) == len(self._candidates) and waits else 1.5
        return 15.0

    async def _gatt_manager_loop(self) -> None:
        while self._running:
            try:
                self._gatt_wake.clear()
                if self.state.keys_ready and not self.external_gatt_active():
                    now = time.monotonic()
                    self._reconcile_sessions()
                    self.elect_cluster_roles(now=now)
                    for pk in list(self._sessions):
                        cl = self._clients.get(pk)
                        if cl is None or not getattr(cl, "connected", False):
                            self._clear_session(proxy_key=pk, notify=True)
                    if self._session is not None:
                        client = self._clients.get(self._session.proxy_key)
                        if client is None or not getattr(client, "connected", False):
                            self._clear_session(proxy_key=self._session.proxy_key, notify=True)
                        else:
                            self._schedule_pending_segment_acks()
                            best = self.select_best_candidate(now=now)
                            if best is not None and self.should_roam(best, now=now):
                                old_sess = self._session
                                if best.proxy_key != old_sess.proxy_key:
                                    # Make-before-break for cross-proxy roam (disconnects prev_primary inside _connect_lock)
                                    await self.connect_gatt_candidate(best, replace_primary=True)
                                else:
                                    old = self._clear_session(
                                        proxy_key=old_sess.proxy_key,
                                        notify=False,
                                        promote=False,
                                    )
                                    if old is not None:
                                        old_cl = self._clients.get(old.proxy_key)
                                        if old_cl is not None and getattr(old_cl, "connected", False):
                                            with contextlib.suppress(Exception):
                                                await asyncio.wait_for(old_cl.ble_disconnect(old.ble_addr_int), timeout=2.0)
                                    roamed = await self.connect_gatt_candidate(best)
                                    if not roamed and self._session is None:
                                        if self._promote_primary_session() is None and old is not None:
                                            self._notify_gatt_disconnected()
                    elif self.has_adv_tx:
                        self._schedule_pending_segment_acks()
                    if self._session is None:
                        cand = self.select_best_candidate(now=now)
                        if cand is not None:
                            await self.connect_gatt_candidate(cand)
                    if self._session is not None and len(self._sessions) < self._max_gatt_sessions:
                        sec = self.select_secondary_candidate(now=time.monotonic())
                        if sec is not None:
                            await self.connect_gatt_candidate(sec, timeout=12.0, as_secondary=True)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._gatt_wake.wait(), timeout=self._gatt_loop_timeout())
            except asyncio.CancelledError:
                return
            except Exception as exc:
                _LOG.debug("GATT manager loop error: %s", exc)
                await asyncio.sleep(1.5)
    async def _setup_gatt_session(
        self,
        client: Any,
        cand: ProxyCandidate,
        addr_int: int,
        *,
        use_cache: bool,
        cached_handles: tuple[int, int, int] | None,
        deadline: float,
    ) -> ActiveGattSession | None:
        def _budget(cap: float) -> float:
            rem = deadline - time.monotonic()
            if rem <= 0.05:
                raise TimeoutError("GATT setup budget exhausted")
            return min(cap, rem)

        ble_connected = False
        try:
            mtu = await client.ble_connect(
                addr_int,
                address_type=cand.address_type,
                use_cache=use_cache,
                timeout=_budget(15.0),
            )
            ble_connected = True
            h_in = h_out = cccd_out = 0
            if use_cache and cached_handles is not None:
                h_in, h_out, cccd_out = cached_handles
            else:
                services = await client.ble_get_services(addr_int, timeout=_budget(10.0))
                for svc in services:
                    if str(getattr(svc, "uuid", "")).lower() == GATT_PROXY_SERVICE_UUID:
                        for ch in getattr(svc, "characteristics", ()):
                            cu = str(getattr(ch, "uuid", "")).lower()
                            if cu == GATT_PROXY_DATA_IN_UUID:
                                h_in = int(getattr(ch, "handle", 0))
                            elif cu == GATT_PROXY_DATA_OUT_UUID:
                                h_out = int(getattr(ch, "handle", 0))
                                cccd_out = _find_cccd_handle(ch)
            if not h_in or not h_out:
                self.last_gatt_error = f"{cand.ble_mac} missing 0x1828/0x2ADD/0x2ADE"
                with contextlib.suppress(Exception):
                    await client.ble_disconnect(addr_int)
                return None
            self._gatt_handle_cache[cand.ble_mac] = (h_in, h_out, cccd_out)
            self._gatt_handle_cache.move_to_end(cand.ble_mac)
            if len(self._gatt_handle_cache) > _MAX_GATT_HANDLE_CACHE:
                self._gatt_handle_cache.popitem(last=False)
            sess = ActiveGattSession(
                proxy_key=cand.proxy_key,
                ble_mac=cand.ble_mac,
                ble_addr_int=addr_int,
                mtu=max(23, int(mtu or 23)),
                handle_data_in=h_in,
                handle_data_out=h_out,
                connected_at=time.monotonic(),
                rssi=cand.rssi,
                ema_rssi=cand.ema_rssi if cand.ema_rssi is not None else float(cand.rssi),
            )
            await client.ble_start_notify(addr_int, h_out, enable=True, timeout=_budget(6.0))
            if cccd_out and getattr(client, "supports_remote_caching", True):
                try:
                    await client.ble_write_descriptor(addr_int, cccd_out, b"\x01\x00", timeout=_budget(4.0))
                except Exception as exc:
                    ble_addrs = getattr(client, "ble_connected_addrs", None)
                    if ble_addrs is not None and addr_int not in ble_addrs:
                        raise
                    _LOG.debug("Ignoring CCCD 0x2902 write error on %s handle %d: %s", cand.ble_mac, cccd_out, exc)
            elif not cccd_out:
                _LOG.debug("GATT Proxy 0x2ADE on %s has no CCCD 0x2902 descriptor; continuing", cand.ble_mac)

            if self.state.keys_ready:
                async with self._proxy_tx_lock(cand.proxy_key):
                    try:
                        await self.state.ensure_seq_reserved(2, fsync=True)
                        chunks = meshmod.build_proxy_config_blacklist(
                            net_key=self.state.net_key,
                            iv_index=self.state.tx_iv_index,
                            seq=self.state.next_seq(),
                            src=self.state.unicast_address,
                            mtu=sess.mtu,
                        )
                        chunks.extend(
                            meshmod.build_proxy_config_add_addresses(
                                net_key=self.state.net_key,
                                iv_index=self.state.tx_iv_index,
                                seq=self.state.next_seq(),
                                src=self.state.unicast_address,
                                mtu=sess.mtu,
                            )
                        )
                        await _write_gatt_chunks_paced(
                            client, addr_int, h_in, chunks, timeout=_budget(4.0)
                        )
                    except Exception as exc:
                        _LOG.debug("Proxy Config Blacklist filter write ignored on %s: %s", cand.ble_mac, exc)
            return sess
        except asyncio.CancelledError:
            if ble_connected:
                with contextlib.suppress(BaseException):
                    await finish_cleanup(client.ble_disconnect(addr_int), grace=3.0)
            raise
        except Exception:
            if ble_connected:
                with contextlib.suppress(Exception):
                    await client.ble_disconnect(addr_int)
            raise
    async def connect_gatt_candidate(
        self,
        cand: ProxyCandidate,
        *,
        timeout: float = 20.0,
        as_secondary: bool = False,
        replace_primary: bool = False,
    ) -> bool:
        """Establish a ``0x1828`` GATT Proxy session through *cand* and install Blacklist filter."""
        if self._external_gatt_active is not None and self._external_gatt_active():
            return False
        async with self._connect_lock:
            self._reconcile_sessions()
            if as_secondary:
                existing = self._sessions.get(cand.proxy_key)
                if existing is not None:
                    ex_cl = self._clients.get(existing.proxy_key)
                    if ex_cl is not None and getattr(ex_cl, "connected", False):
                        return True
                    self._clear_session(proxy_key=cand.proxy_key, notify=False)
                if len(self._sessions) >= self._max_gatt_sessions:
                    return False
                if any(s.ble_mac == cand.ble_mac for s in self.active_sessions):
                    return False
            elif self._session is not None and not replace_primary:
                cur = self._clients.get(self._session.proxy_key)
                if cur is not None and getattr(cur, "connected", False):
                    return True
                self._clear_session(proxy_key=self._session.proxy_key, notify=True)
            client = self._clients.get(cand.proxy_key)
            if client is None or not getattr(client, "connected", False) or int(getattr(client, "connections_free", 0)) <= 0:
                return False
            start_gen = self._proxy_gens.get(cand.proxy_key, 0)
            addr_int = _mac_to_int(cand.ble_mac)
            deadline = time.monotonic() + max(5.0, float(timeout))
            health = self._health_for(cand.proxy_key)
            cached = self._gatt_handle_cache.get(cand.ble_mac)
            can_use_cache = bool(
                cached is not None and getattr(client, "supports_remote_caching", False) and cached[2] > 0
            )
            try:
                async def _retry_stale(exc: EspHomeApiError) -> bool:
                    if (
                        _is_stale_gatt_connect_error(exc, client)
                        and (deadline - time.monotonic()) > (_STALE_GATT_RETRY_DELAY_S + 0.25)
                    ):
                        _LOG.debug(
                            "Stale GATT connect error on %s -> %s (%s); disconnecting and retrying",
                            cand.proxy_key,
                            cand.ble_mac,
                            exc,
                        )
                        with contextlib.suppress(Exception):
                            await client.ble_disconnect(addr_int)
                        await asyncio.sleep(_STALE_GATT_RETRY_DELAY_S)
                        return True
                    return False

                sess: ActiveGattSession | None = None
                try:
                    sess = await self._setup_gatt_session(
                        client,
                        cand,
                        addr_int,
                        use_cache=can_use_cache,
                        cached_handles=cached if can_use_cache else None,
                        deadline=deadline,
                    )
                except EspHomeApiError as exc:
                    if can_use_cache:
                        self._gatt_handle_cache.pop(cand.ble_mac, None)
                        if (deadline - time.monotonic()) <= 0.25:
                            raise
                        await _retry_stale(exc)
                    elif not await _retry_stale(exc):
                        raise
                    sess = await self._setup_gatt_session(
                        client, cand, addr_int, use_cache=False, cached_handles=None, deadline=deadline
                    )

                if sess is None:
                    self._record_cand_failure(cand.proxy_key, cand.ble_mac)
                    health.record_outcome(False)
                    return False
                ble_addrs = getattr(client, "ble_connected_addrs", None)
                if not getattr(client, "connected", False) or (ble_addrs is not None and addr_int not in ble_addrs):
                    if getattr(client, "connected", False) and hasattr(client, "ble_disconnect"):
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(client.ble_disconnect(addr_int), timeout=2.0)
                    self._record_cand_failure(cand.proxy_key, cand.ble_mac)
                    health.record_outcome(False)
                    self._breaker_for(cand.proxy_key).record_failure()
                    return False
                if self._clients.get(cand.proxy_key) is not client or (
                    start_gen != 0 and self._proxy_gens.get(cand.proxy_key) != start_gen
                ):
                    if getattr(client, "connected", False) and hasattr(client, "ble_disconnect"):
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(client.ble_disconnect(addr_int), timeout=2.0)
                    return False
                sess.generation = start_gen
                sess.rssi = cand.rssi
                sess.ema_rssi = cand.ema_rssi if cand.ema_rssi is not None else float(cand.rssi)
                prev_sess = self._sessions.get(cand.proxy_key)
                if (
                    prev_sess is not None
                    and prev_sess.ble_addr_int != sess.ble_addr_int
                    and getattr(client, "connected", False)
                    and hasattr(client, "ble_disconnect")
                ):
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(client.ble_disconnect(prev_sess.ble_addr_int), timeout=2.0)
                prev_primary = self._session
                if replace_primary and prev_primary is not None and prev_primary.proxy_key != cand.proxy_key:
                    self._sessions.pop(prev_primary.proxy_key, None)
                    old_cl = self._clients.get(prev_primary.proxy_key)
                    if old_cl is not None and getattr(old_cl, "connected", False) and hasattr(old_cl, "ble_disconnect"):
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(old_cl.ble_disconnect(prev_primary.ble_addr_int), timeout=2.0)
                self._sessions[cand.proxy_key] = sess
                became_primary = prev_primary is None
                if became_primary or replace_primary:
                    self._session = sess
                    self._primary_key = sess.proxy_key
                self._clear_cand_failure(cand.proxy_key, cand.ble_mac)
                self._breaker_for(cand.proxy_key).record_success()
                health.record_outcome(True)
                self.last_gatt_error = ""
                if became_primary and self._on_gatt_connected is not None:
                    with contextlib.suppress(Exception):
                        self._on_gatt_connected(sess)
                return True
            except asyncio.CancelledError:
                if not replace_primary:
                    stale = self._clients.get(cand.proxy_key) is not client
                    self._clear_session(
                        proxy_key=cand.proxy_key,
                        notify=False,
                        expected_gen=start_gen if start_gen else None,
                        require_gen_match=stale,
                    )
                if (
                    getattr(client, "connected", False)
                    and hasattr(client, "ble_disconnect")
                    and addr_int in (getattr(client, "ble_connected_addrs", None) or ())
                ):
                    _spawn_bg_task(self._bg_tasks, client.ble_disconnect(addr_int), name=f"gatt-cancel-disc:{cand.proxy_key}")
                raise
            except Exception as exc:
                self.last_gatt_error = f"{cand.proxy_key} -> {cand.ble_mac}: {exc}"
                if not replace_primary:
                    stale = self._clients.get(cand.proxy_key) is not client
                    self._clear_session(
                        proxy_key=cand.proxy_key,
                        notify=False,
                        expected_gen=start_gen if start_gen else None,
                        require_gen_match=stale,
                    )
                if (
                    getattr(client, "connected", False)
                    and hasattr(client, "ble_disconnect")
                    and addr_int in (getattr(client, "ble_connected_addrs", None) or ())
                ):
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(client.ble_disconnect(addr_int), timeout=1.5)
                self._record_cand_failure(cand.proxy_key, cand.ble_mac)
                health.record_outcome(False)
                self._breaker_for(cand.proxy_key).record_failure()
                return False
    def _resolve_device_rssi_map(
        self,
        *,
        target_did: str = "",
        target_mac: str = "",
    ) -> dict[str, _DeviceProxyRssiSample] | None:
        tdid = target_did.strip()
        if tdid:
            pmap = self._device_proxy_rssi.get(tdid)
            if pmap:
                return pmap
        tmac = target_mac.strip().upper()
        if not tmac and tdid:
            dev = self.state.devices.get(tdid)
            if dev is not None and dev.mac:
                tmac = dev.mac.strip().upper()
        if tmac:
            pmap = self._device_proxy_rssi.get(tmac)
            if pmap:
                return pmap
        return None
    def _proxy_link_penalty(self, proxy_key: str, client: Any) -> tuple[float, float]:
        health = self._health.get(proxy_key)
        sr = hsr if (health is not None and (hsr := _finite_num(health.success_rate)) is not None) else 0.75
        rtt = _finite_num(self._effective_rtt(proxy_key, client))
        rtt_pen = min(rtt, 200.0) * 0.05 if rtt is not None else 0.0
        ack_ms = _finite_num(health.ema_ack_ms) if health is not None else None
        ack_pen = min(ack_ms, 2500.0) * 0.004 if ack_ms is not None else 0.0
        return sr, rtt_pen + ack_pen
    def resolve_device_proxy_assignment(
        self,
        *,
        target_did: str = "",
        target_mac: str = "",
        require_adv_tx: bool = False,
        now: float | None = None,
    ) -> tuple[str, str]:
        """Compute hysteresis-stabilized ``(owner_proxy, backup_proxy)`` with soft-cap load balancing."""
        akey = target_did.strip() or target_mac.strip().upper()
        dev_rssi_map = self._resolve_device_rssi_map(target_did=target_did, target_mac=target_mac)
        if not akey or not dev_rssi_map:
            return ("", "")

        t = time.monotonic() if now is None else now
        assign_counts: dict[str, int] = {}
        for dkey, prev_aff in self._device_affinity.items():
            if dkey != akey and prev_aff.owner_proxy:
                assign_counts[prev_aff.owner_proxy] = assign_counts.get(prev_aff.owner_proxy, 0) + 1

        scored: list[tuple[int, float, float, str]] = []
        by_proxy: dict[str, tuple[int, float, float]] = {}
        for k, cl in self._clients.items():
            if not getattr(cl, "connected", False):
                continue
            if require_adv_tx and not getattr(cl, "supports_adv_tx", False):
                continue
            sample = dev_rssi_map.get(k)
            if sample is None or (t - sample.last_seen) > _AFFINITY_STALE_S:
                continue
            br = self._breakers.get(k)
            br_tier = 2 if (br is None or br.healthy) else (1 if br.state is BreakerState.HALF_OPEN else 0)
            sr, link_pen = self._proxy_link_penalty(k, cl)
            extra_assigned = max(0, assign_counts.get(k, 0) - _LOAD_BALANCE_SOFT_CAP)
            load_pen = min(_LOAD_BALANCE_MAX_PENALTY_DB, extra_assigned * _LOAD_BALANCE_PENALTY_DB)
            comp = float(sample.ema_rssi) + (sr - 0.5) * 10.0 - link_pen - load_pen
            scored.append((br_tier, comp, float(sample.ema_rssi), k))
            by_proxy[k] = (br_tier, comp, float(sample.ema_rssi))

        if not scored:
            return ("", "")
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        top_tier, top_comp, top_rssi, top_pk = scored[0]

        prev = self._device_affinity.get(akey)
        owner = top_pk
        owner_rssi = top_rssi
        assigned_at = t
        if prev is not None and prev.owner_proxy in by_proxy:
            o_tier, o_comp, o_rssi = by_proxy[prev.owner_proxy]
            if (
                prev.owner_proxy == top_pk
                or (
                    o_tier >= top_tier
                    and o_tier >= 2
                    and (
                        (t - prev.assigned_at) < _AFFINITY_COOLDOWN_S
                        or top_comp < (o_comp + _AFFINITY_HYSTERESIS_DB)
                    )
                )
            ):
                owner = prev.owner_proxy
                owner_rssi = o_rssi
                assigned_at = prev.assigned_at

        backup = next((pk for _tier, _c, _r, pk in scored if pk != owner), "")
        if require_adv_tx and prev is not None and prev.owner_proxy != owner:
            prev_cl = self._clients.get(prev.owner_proxy)
            if prev_cl is not None and getattr(prev_cl, "connected", False) and not getattr(prev_cl, "supports_adv_tx", False):
                return (owner, backup)
        if prev is not None and prev.owner_proxy == owner:
            prev.backup_proxy = backup
            prev.owner_rssi = owner_rssi
            prev.assigned_at = assigned_at
            self._device_affinity.move_to_end(akey)
        else:
            _put_lru(
                self._device_affinity,
                akey,
                DeviceProxyAffinity(
                    owner_proxy=owner,
                    backup_proxy=backup,
                    owner_rssi=owner_rssi,
                    assigned_at=assigned_at,
                    preferred_bearer=prev.preferred_bearer if prev is not None else "",
                    ema_ack_ms=prev.ema_ack_ms if prev is not None else None,
                ),
                _MAX_AFFINITY_ENTRIES,
            )
        return (owner, backup)
    def record_device_ack(
        self,
        target_did: str,
        latency_ms: float,
        *,
        proxy_key: str = "",
        bearer: str = "",
    ) -> None:
        """Record real end-to-end command ACK RTT onto proxy health and device affinity."""
        if not math.isfinite(latency_ms):
            return
        val = max(1.0, min(10000.0, float(latency_ms)))
        akey = target_did.strip()
        pk = proxy_key.strip()
        eff_bearer = bearer
        if not pk and akey:
            last_tx = self._last_tx_proxy.pop(akey, None)
            if last_tx is not None:
                pk = last_tx[0]
                if not eff_bearer:
                    eff_bearer = last_tx[1]
        if pk and pk not in self._configs and pk not in self._clients:
            matched_pk = ""
            for ck, cl in self._clients.items():
                if getattr(cl, "name", None) == pk:
                    matched_pk = ck
                    break
            if not matched_pk:
                pk_upper = pk.upper()
                for s in self.active_sessions:
                    if s.ble_mac.upper() == pk_upper:
                        matched_pk = s.proxy_key
                        break
            if not matched_pk and akey:
                existing_aff = self._device_affinity.get(akey)
                if existing_aff is not None and existing_aff.owner_proxy:
                    matched_pk = existing_aff.owner_proxy
            pk = matched_pk
        if pk and (pk in self._configs or pk in self._clients):
            self._health_for(pk).record_ack_latency(val)
        if not akey:
            return
        aff = self._device_affinity.get(akey)
        if aff is None:
            if not pk:
                return
            aff = DeviceProxyAffinity(owner_proxy=pk, assigned_at=time.monotonic())
            _put_lru(self._device_affinity, akey, aff, _MAX_AFFINITY_ENTRIES)
        else:
            self._device_affinity.move_to_end(akey)
        aff.ema_ack_ms = (
            val if aff.ema_ack_ms is None else (1.0 - _RSSI_EWMA_ALPHA) * aff.ema_ack_ms + _RSSI_EWMA_ALPHA * val
        )
        aff.last_ack_at = time.monotonic()
        if eff_bearer:
            aff.preferred_bearer = eff_bearer
    def device_assignments_snapshot(self, now: float | None = None) -> dict[str, dict[str, Any]]:
        t = time.monotonic() if now is None else now
        return {
            akey: {
                "owner_proxy": aff.owner_proxy,
                "backup_proxy": aff.backup_proxy,
                "owner_rssi": round(aff.owner_rssi, 1),
                "preferred_bearer": aff.preferred_bearer,
                "ema_ack_ms": round(aff.ema_ack_ms, 1) if aff.ema_ack_ms is not None else None,
                "age_s": round(max(0.0, t - aff.assigned_at), 1) if aff.assigned_at > 0 else None,
            }
            for akey, aff in self._device_affinity.items()
        }
    def _get_native_proxy_pool(self) -> Any:
        pool = getattr(self, "_native_proxy_pool", False)
        if pool is False:
            try:
                from unihome.core.native import get_native_core

                cls = getattr(get_native_core(), "NativeEspHomeProxyPool", None)
                pool = cls(_DEVICE_RSSI_TTL_S, _RSSI_EWMA_ALPHA) if callable(cls) else None
            except Exception:
                pool = None
            self._native_proxy_pool = pool
        return pool

    def _resolve_device_rssi_key_and_map(
        self,
        *,
        target_did: str = "",
        target_mac: str = "",
    ) -> tuple[str, dict[str, _DeviceProxyRssiSample] | None]:
        tdid = target_did.strip()
        if tdid:
            pmap = self._device_proxy_rssi.get(tdid)
            if pmap:
                return tdid, pmap
        tmac = target_mac.strip().upper()
        if not tmac and tdid:
            dev = self.state.devices.get(tdid)
            if dev is not None and dev.mac:
                tmac = dev.mac.strip().upper()
        if tmac:
            pmap = self._device_proxy_rssi.get(tmac)
            if pmap:
                return tmac, pmap
        return "", None

    def _select_ordered_gatt_sessions(
        self,
        *,
        target_did: str = "",
        target_mac: str = "",
    ) -> list[tuple[ActiveGattSession, Any]]:
        """Rank live GATT sessions by direct MAC hit, assigned owner proxy, and per-device RSSI."""
        sessions = self.active_sessions
        if not sessions:
            return []
        norm_mac = target_mac.strip().upper()
        if not norm_mac and target_did:
            dev = self.state.devices.get(target_did.strip())
            if dev is not None and dev.mac:
                norm_mac = dev.mac.strip().upper()
        owner_proxy, _backup = self.resolve_device_proxy_assignment(target_did=target_did, target_mac=norm_mac)
        dev_rssi_map = self._resolve_device_rssi_map(target_did=target_did, target_mac=norm_mac)
        now = time.monotonic()
        npool = self._get_native_proxy_pool()
        if npool is not None and len(sessions) > 1:
            live_pairs: list[tuple[ActiveGattSession, Any]] = []
            cand_tuples: list[tuple[int, str, str, float]] = []
            seen_px: set[str] = set()
            for sess in sessions:
                cl = self._clients.get(sess.proxy_key)
                if cl is None or not getattr(cl, "connected", False):
                    continue
                if sess.proxy_key not in seen_px:
                    seen_px.add(sess.proxy_key)
                    sr, link_pen = self._proxy_link_penalty(sess.proxy_key, cl)
                    npool.upsert_proxy(
                        sess.proxy_key,
                        True,
                        bool(getattr(cl, "supports_adv_tx", False)),
                        3,
                        3,
                        float(sr),
                        float(link_pen),
                    )
                target_rssi = sess.ema_rssi if sess.ema_rssi is not None else float(sess.rssi)
                if dev_rssi_map is not None:
                    sample = dev_rssi_map.get(sess.proxy_key)
                    if sample is not None and (now - sample.last_seen) <= _DEVICE_RSSI_TTL_S:
                        target_rssi = float(sample.ema_rssi)
                idx = len(live_pairs)
                live_pairs.append((sess, cl))
                cand_tuples.append((idx, sess.proxy_key, sess.ble_mac, float(target_rssi)))
            if len(live_pairs) <= 1:
                return live_pairs
            order = npool.rank_gatt_sessions(norm_mac, cand_tuples, now, owner_proxy or None)
            return [live_pairs[i] for i in order if 0 <= i < len(live_pairs)]
        ranked: list[tuple[int, int, float, ActiveGattSession, Any]] = []
        for sess in sessions:
            cl = self._clients.get(sess.proxy_key)
            if cl is None or not getattr(cl, "connected", False):
                continue
            direct_hit = 1 if (norm_mac and sess.ble_mac == norm_mac) else 0
            owner_hit = 1 if (owner_proxy and sess.proxy_key == owner_proxy) else 0
            sr, link_pen = self._proxy_link_penalty(sess.proxy_key, cl)
            target_rssi = sess.ema_rssi if sess.ema_rssi is not None else float(sess.rssi)
            if dev_rssi_map is not None:
                sample = dev_rssi_map.get(sess.proxy_key)
                if sample is not None and (now - sample.last_seen) <= _DEVICE_RSSI_TTL_S:
                    target_rssi = float(sample.ema_rssi)
            score = target_rssi + (sr - 0.5) * 16.0 - link_pen
            ranked.append((direct_hit, owner_hit, score, sess, cl))
        ranked.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        return [(s, cl) for _d, _o, _sc, s, cl in ranked]

    def _select_adv_tx_clients(
        self,
        *,
        target_did: str = "",
        target_mac: str = "",
        retry_attempt: int = 0,
        max_proxies: int | None = None,
    ) -> list[tuple[str, Any]]:
        now = time.monotonic()
        eff_cap = (
            max(1, min(_MAX_CONCURRENT_ADV_PROXIES, int(max_proxies)))
            if max_proxies is not None
            else _MAX_CONCURRENT_ADV_PROXIES
        )
        rssi_key, dev_rssi_map = self._resolve_device_rssi_key_and_map(
            target_did=target_did, target_mac=target_mac
        )
        owner_proxy, backup_proxy = self.resolve_device_proxy_assignment(
            target_did=target_did, target_mac=target_mac, require_adv_tx=True, now=now
        )
        untargeted = (not target_did and not target_mac) or dev_rssi_map is None
        npool = self._get_native_proxy_pool()
        if not untargeted and npool is not None and rssi_key and dev_rssi_map is not None:
            adv_clients: dict[str, Any] = {}
            for key, client in list(self._clients.items()):
                if getattr(client, "connected", False) and getattr(client, "supports_adv_tx", False):
                    adv_clients[key] = client
            prev_adv_keys: set[str] | None = getattr(self, "_npool_adv_keys", None)
            if prev_adv_keys:
                for stale_k in prev_adv_keys - adv_clients.keys():
                    npool.remove_proxy(stale_k)
            self._npool_adv_keys = set(adv_clients)
            if len(adv_clients) <= 1:
                out_single: list[tuple[str, Any]] = []
                for key, client in adv_clients.items():
                    br = self._breakers.get(key)
                    if br is not None and br.state is BreakerState.OPEN and retry_attempt <= 0:
                        continue
                    out_single.append((key, client))
                return out_single
            for key, client in adv_clients.items():
                sr, link_pen = self._proxy_link_penalty(key, client)
                npool.upsert_proxy(key, True, True, 3, 3, float(sr), float(link_pen))
                br = self._breakers.get(key)
                st = br.state if br is not None else BreakerState.CLOSED
                npool.set_breaker_state(key, st.value, float(now))
                sample = dev_rssi_map.get(key)
                if sample is not None and (now - sample.last_seen) <= _DEVICE_RSSI_TTL_S:
                    npool.set_rssi_snapshot(rssi_key, key, float(sample.ema_rssi), float(sample.last_seen))
            ordered = [
                k
                for k in npool.rank_adv_tx_proxies(
                    rssi_key,
                    max(0, int(retry_attempt)),
                    float(now),
                    owner_proxy or None,
                    backup_proxy or None,
                    False,
                )
                if k in adv_clients
            ]
            limit_n = eff_cap
            if limit_n > 1 and retry_attempt <= 0 and len(ordered) >= 2:
                top_br = self._breakers.get(ordered[0])
                top_s = dev_rssi_map.get(ordered[0])
                sec_s = dev_rssi_map.get(ordered[1])
                if (top_br is None or top_br.healthy) and top_s is not None and (now - top_s.last_seen) <= _DEVICE_RSSI_TTL_S:
                    top_rssi = float(top_s.ema_rssi)
                    sec_rssi = (
                        float(sec_s.ema_rssi)
                        if (sec_s is not None and (now - sec_s.last_seen) <= _DEVICE_RSSI_TTL_S)
                        else -105.0
                    )
                    if top_rssi >= -72.0 or (top_rssi >= -80.0 and (top_rssi - sec_rssi) >= 6.0):
                        limit_n = 1
            return [(k, adv_clients[k]) for k in ordered[:limit_n]]

        cluster_pri, cluster_sec = self.elect_cluster_roles(now=now)
        ranked: list[tuple[int, float, str, Any]] = []
        for key, client in list(self._clients.items()):
            if not (getattr(client, "connected", False) and getattr(client, "supports_adv_tx", False)):
                continue
            br = self._breakers.get(key)
            if br is not None and br.state is BreakerState.OPEN and retry_attempt <= 0:
                continue
            br_tier = 2 if (br is None or br.healthy) else (1 if br.state is BreakerState.HALF_OPEN else 0)
            sr, link_pen = self._proxy_link_penalty(key, client)
            score = sr * 20.0 - link_pen
            if dev_rssi_map is not None:
                sample = dev_rssi_map.get(key)
                target_rssi = (
                    float(sample.ema_rssi)
                    if (sample is not None and (now - sample.last_seen) <= _DEVICE_RSSI_TTL_S)
                    else -105.0
                )
                score += target_rssi
            if untargeted:
                if key == cluster_pri:
                    score += 14.0 if retry_attempt == 0 else 4.0
                elif key == cluster_sec:
                    score += 14.0 if retry_attempt > 0 else 10.0
            elif retry_attempt == 0 and owner_proxy and key == owner_proxy:
                score += 4.0
            elif retry_attempt > 0 and backup_proxy and key == backup_proxy:
                score += 10.0
            ranked.append((br_tier, score, key, client))
        if len(ranked) <= 1:
            return [(k, cl) for _, _, k, cl in ranked]
        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        limit = eff_cap
        if limit > 1 and not untargeted and retry_attempt <= 0 and dev_rssi_map is not None:
            top_tier, _top_sc, top_k, _top_cl = ranked[0]
            top_s = dev_rssi_map.get(top_k)
            sec_s = dev_rssi_map.get(ranked[1][2])
            if top_tier == 2 and top_s is not None and (now - top_s.last_seen) <= _DEVICE_RSSI_TTL_S:
                top_rssi = float(top_s.ema_rssi)
                sec_rssi = (
                    float(sec_s.ema_rssi)
                    if (sec_s is not None and (now - sec_s.last_seen) <= _DEVICE_RSSI_TTL_S)
                    else -105.0
                )
                # Align Python fallback with Rust NativeEspHomeProxyPool single-best airtime pruning
                if top_rssi >= -72.0 or (top_rssi >= -80.0 and (top_rssi - sec_rssi) >= 6.0):
                    limit = 1
        return [(k, cl) for _, _, k, cl in ranked[:limit]]

    async def _dispatch_adv_tx(
        self,
        net_pdus: list[bytes],
        *,
        target_did: str = "",
        target_mac: str = "",
        retry_attempt: int = 0,
        repeats: int = 1,
        max_proxies: int | None = None,
    ) -> str | None:
        adv_targets = self._select_adv_tx_clients(
            target_did=target_did, target_mac=target_mac, retry_attempt=retry_attempt, max_proxies=max_proxies
        )
        if not adv_targets:
            return None
        n_rep = max(1, int(repeats))

        async def _send_one_adv(pk: str, cl: Any, delay_s: float = 0.0) -> str | None:
            try:
                if delay_s > 0.0:
                    await asyncio.sleep(delay_s)
                ok_any = False
                for _ in range(n_rep):
                    if len(net_pdus) == 1:
                        if await asyncio.wait_for(cl.send_adv_mesh_pdu(net_pdus[0]), timeout=4.0):
                            ok_any = True
                    elif isinstance(cl, (EspHomeProxyClient, SharedProxyAdapter)):
                        if await asyncio.wait_for(cl.send_adv_mesh_pdu(net_pdus), timeout=4.0):
                            ok_any = True
                    else:
                        for net_pdu in net_pdus:
                            if await asyncio.wait_for(cl.send_adv_mesh_pdu(net_pdu), timeout=4.0):
                                ok_any = True
                if ok_any:
                    self._health_for(pk).record_adv_tx(True)
                    return pk
                self._health_for(pk).record_adv_tx(False)
                return None
            except Exception as exc:
                self._health_for(pk).record_adv_tx(False)
                self._breaker_for(pk).record_failure()
                _LOG.debug("ADV TX failed on %s: %s", pk, exc)
                return None

        tdid = target_did.strip()
        if len(adv_targets) == 1:
            hit = await _send_one_adv(*adv_targets[0])
            if hit is not None:
                if tdid:
                    _put_lru(self._last_tx_proxy, tdid, (hit, "adv_0x2a"), 512)
                self.mesh_tx_total += len(net_pdus)
                return f"adv_0x2a({hit})"
            return None

        tasks = [
            asyncio.create_task(_send_one_adv(k, c, idx * _CO_TX_STAGGER_S))
            for idx, (k, c) in enumerate(adv_targets)
        ]
        pending: set[asyncio.Task[str | None]] = set(tasks)
        adv_nodes: list[str] = []
        try:
            while pending and not adv_nodes:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    with contextlib.suppress(BaseException):
                        res = t.result()
                        if res is not None:
                            adv_nodes.append(res)
        except asyncio.CancelledError:
            for t in pending:
                t.cancel()
            if pending:
                with contextlib.suppress(BaseException):
                    await asyncio.gather(*pending, return_exceptions=True)
            raise
        if pending:
            async def _drain_stragglers(rem: set[asyncio.Task[str | None]]) -> None:
                try:
                    _done_s, still_p = await asyncio.wait(rem, timeout=0.5)
                    if still_p:
                        for t in still_p:
                            if not t.done():
                                t.cancel()
                        with contextlib.suppress(BaseException):
                            await asyncio.gather(*still_p, return_exceptions=True)
                except asyncio.CancelledError:
                    for t in rem:
                        if not t.done():
                            t.cancel()
                    with contextlib.suppress(BaseException):
                        await asyncio.gather(*rem, return_exceptions=True)
                    raise

            self._spawn_bg(_drain_stragglers(pending), name="adv-tx-straggler")
        if adv_nodes:
            if tdid:
                _put_lru(self._last_tx_proxy, tdid, (adv_nodes[0], "adv_0x2a"), 512)
            self.mesh_tx_total += len(net_pdus)
            return f"adv_0x2a({','.join(adv_nodes)})"
        return None
    async def send_mesh_pdus_detailed(
        self,
        net_pdus: list[bytes],
        *,
        prefer_adv_fallback: bool = True,
        repeats: int = 1,
        target_did: str = "",
        target_mac: str = "",
        prefer_bearer: str = "",
        retry_attempt: int = 0,
        max_adv_proxies: int | None = None,
    ) -> tuple[bool, str, str]:
        """Transmit encrypted Mesh Network PDUs via ``0x1828`` GATT Proxy or ``0x2A`` ADV-TX."""
        if not net_pdus:
            return False, "none", "empty mesh PDU list"

        tdid = target_did.strip()
        eff_prefer_bearer = prefer_bearer
        if not eff_prefer_bearer and tdid:
            aff = self._device_affinity.get(tdid)
            if aff is not None and aff.preferred_bearer:
                now = time.monotonic()
                ts = max(aff.assigned_at, aff.last_ack_at)
                if ts <= 0.0 or (now - ts) <= _AFFINITY_STALE_S:
                    owner_pk = aff.owner_proxy
                    owner_ok = True
                    if owner_pk:
                        cl = self._clients.get(owner_pk)
                        br = self._breakers.get(owner_pk)
                        owner_ok = (cl is None or bool(getattr(cl, "connected", False))) and (
                            br is None or br.state is not BreakerState.OPEN
                        )
                        if owner_ok and aff.preferred_bearer == "adv_0x2a" and cl is not None:
                            owner_ok = bool(getattr(cl, "supports_adv_tx", False))
                    if owner_ok:
                        eff_prefer_bearer = aff.preferred_bearer

        async def _try_gatt_tx() -> tuple[str, str] | None:
            failed_cand: tuple[str, str] | None = None
            single_pdu = net_pdus[0] if len(net_pdus) == 1 else None

            async def _attempt_sessions(*, primary: bool) -> tuple[str, str] | None:
                nonlocal failed_cand
                for sess, client in self._select_ordered_gatt_sessions(target_did=tdid, target_mac=target_mac):
                    failed_write = False
                    async with self._proxy_tx_lock(sess.proxy_key):
                        if self._sessions.get(sess.proxy_key) is not sess and self._session is not sess:
                            continue
                        try:
                            chunks = (
                                meshmod.sar_encode(meshmod.PROXY_MSG_NETWORK, single_pdu, mtu=sess.mtu)
                                if single_pdu is not None
                                else [
                                    chunk
                                    for net_pdu in net_pdus
                                    for chunk in meshmod.sar_encode(
                                        meshmod.PROXY_MSG_NETWORK, net_pdu, mtu=sess.mtu
                                    )
                                ]
                            )
                            await _write_gatt_chunks_paced(
                                client, sess.ble_addr_int, sess.handle_data_in, chunks
                            )
                            sess.last_tx_at = time.monotonic()
                            self.mesh_tx_total += len(net_pdus)
                            self._health_for(sess.proxy_key).record_gatt_tx(True)
                            if tdid:
                                _put_lru(self._last_tx_proxy, tdid, (sess.proxy_key, "gatt_proxy"), 512)
                            return "gatt_proxy", f"gatt_proxy({sess.proxy_key}->{sess.ble_mac})"
                        except Exception as exc:
                            failed_write = True
                            self.last_gatt_error = (
                                f"GATT write failed: {exc}" if primary else f"GATT failover write failed: {exc}"
                            )
                            self._health_for(sess.proxy_key).record_gatt_tx(False)
                            if primary:
                                self._breaker_for(sess.proxy_key).record_failure()
                                failed_cand = (sess.proxy_key, sess.ble_mac)
                            self._clear_session(proxy_key=sess.proxy_key, notify=True)
                            self._record_cand_failure(sess.proxy_key, sess.ble_mac)
                    if failed_write and getattr(client, "connected", False) and hasattr(client, "ble_disconnect"):
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(client.ble_disconnect(sess.ble_addr_int), timeout=2.0)
                return None

            hit = await _attempt_sessions(primary=True)
            if hit is not None:
                return hit
            if failed_cand is not None:
                if prefer_adv_fallback and self.has_adv_tx:
                    self._gatt_wake.set()
                    return None
                alt = self.select_best_candidate(ignore_backoff=False, exclude=failed_cand)
                if alt is not None and await self.connect_gatt_candidate(alt, timeout=4.0):
                    return await _attempt_sessions(primary=False)
            elif (
                not self.has_active_gatt
                and self.state.keys_ready
                and not self.external_gatt_active()
            ):
                if prefer_adv_fallback and self.has_adv_tx:
                    self._gatt_wake.set()
                    return None
                if not self._candidates and self._nearby_proxies:
                    self.recheck_nearby_network_matches()
                cand = self.select_best_candidate(ignore_backoff=False, prefer_mac=target_mac)
                if cand is not None and await self.connect_gatt_candidate(cand, timeout=6.0):
                    return await _attempt_sessions(primary=False)
            return None

        if eff_prefer_bearer == "adv_0x2a" and prefer_adv_fallback and self.has_adv_tx:
            adv_detail = await self._dispatch_adv_tx(
                net_pdus,
                target_did=tdid,
                target_mac=target_mac,
                retry_attempt=retry_attempt,
                repeats=repeats,
                max_proxies=max_adv_proxies,
            )
            if adv_detail is not None:
                return True, "adv_0x2a", adv_detail
            gatt_res = await _try_gatt_tx()
            if gatt_res is not None:
                return True, gatt_res[0], gatt_res[1]
        else:
            gatt_res = await _try_gatt_tx()
            if gatt_res is not None:
                return True, gatt_res[0], gatt_res[1]
            if prefer_adv_fallback:
                adv_detail = await self._dispatch_adv_tx(
                    net_pdus,
                    target_did=tdid,
                    target_mac=target_mac,
                    retry_attempt=retry_attempt,
                    repeats=repeats,
                    max_proxies=max_adv_proxies,
                )
                if adv_detail is not None:
                    return True, "adv_0x2a", adv_detail

        return False, "none", "no active 0x1828 GATT proxy or 0x2A ADV-TX node"
    async def send_mesh_pdus(
        self,
        net_pdus: list[bytes],
        *,
        prefer_adv_fallback: bool = True,
        repeats: int = 1,
        target_did: str = "",
        target_mac: str = "",
        prefer_bearer: str = "",
        retry_attempt: int = 0,
        max_adv_proxies: int | None = None,
    ) -> bool:
        ok, _bearer, _detail = await self.send_mesh_pdus_detailed(
            net_pdus,
            prefer_adv_fallback=prefer_adv_fallback,
            repeats=repeats,
            target_did=target_did,
            target_mac=target_mac,
            prefer_bearer=prefer_bearer,
            retry_attempt=retry_attempt,
            max_adv_proxies=max_adv_proxies,
        )
        return ok
