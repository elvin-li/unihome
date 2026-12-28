"""BLE adapter: advertisements in, ``PropValue`` / ``Event`` out on the bus.

Zero configuration: ``BleAdapter(bus)`` works as is. Bindkeys, device ids,
models and names come from an injected :class:`KeyProvider`, which the daemon
fills from the cloud account sync. Devices the provider does not know are
ignored (unless ``BleSettings.accept_unknown_plain`` is switched on, which
only ever applies to unencrypted beacons). There is no BLE-only UI or config
file; ``BleSettings`` is a plain defaulted dataclass the daemon may fill from
its single settings file.

Sources (all feed the same pipeline):

* :meth:`ingest_mibeacon` raw FE95 service data (bleak, or anything else)
* :meth:`ingest_advertisement` / :meth:`ingest_raw_adv` parsed or raw AD bytes
* :meth:`ingest_esphome_message` ESPHome Bluetooth proxy message payloads
* :meth:`ingest_xiaomihub_state` xiaomihub MQTT state documents
* :meth:`ingest_xiaomihub_datagram` xiaomihub scanner UDP JSON

Published values carry ``source=TransportKind.BLE`` unless the caller names the path that
relayed the frame (xiaomihub). The router counts them as push (``push_sources``), so a
device that BLE keeps current is not polled over another path.
"""
from __future__ import annotations



import contextlib
import logging
import math
import sys
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, fields
from typing import Any, Protocol

from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.native import get_native_core
from unihome.core.types import DeviceInfo, Event, PropKey, PropValue, TransportKind

from . import mesh as meshmod
from .ad import (
    ATC_PVVX_UUID16,
    MFR_SWITCHBOT,
    MFR_XIAOMI,
    QINGPING_UUID16,
    SWITCHBOT_UUID16,
    Advertisement,
    has_relevant_ble_ad,
    parse_ad_structures,
    parse_esphome_message,
)
from .bthome import (
    BTHOME_V1_ENC_UUID16,
    BTHOME_V1_UUID16,
    BTHOME_V2_UUID16,
    BTHomeError,
    bthome_to_updates,
    parse_bthome,
)
from .catalog import decode_convs, is_ble_catalog_ready, resolve_ble_convs
from .mibeacon import (
    MiBeaconError,
    MiBeaconObject,
    decrypt_payload,
    frame_counter,
    is_fe95_provisioned_raw,
    mac_str_from_le,
    normalize_mac,
    parse_frame,
    parse_objects,
    try_normalize_mac,
)
from .objects import PROPS, decode_object, event_args
from .passive import PassiveBleFrame, decode_passive_adv
from .sources import hub_node_id, parse_xiaomihub_datagram, parse_xiaomihub_state

_LOG = logging.getLogger(__name__)
_MAX_DEVS = 4096
BLE_VIRTUAL_ORIGIN = "ble_virtual"
_MAX_PROXIES_PER_DEV = 32
_MAX_UNKNOWN_SEEN = 64
_AVAIL_REFRESH_S = 60.0
_BLE_ONLINE_TTL_S = 3900.0
_REBOOT_SILENCE_S = 600.0
_BTHOME_PLAIN_FP_DEDUP_S = 1.5
_MAX_BTHOME_PLAIN_FPS = 32
_RSSI_EWMA_ALPHA = 0.3
_U64_MASK = 0xFFFFFFFFFFFFFFFF
_U32_HALF = 0x7FFFFFFF


@dataclass(slots=True)
class ProxyObs:
    """Per-proxy RSSI and deduplication observation for a BLE or Mesh device."""

    rssi_ewma: float
    last_rssi: int
    ttl: int = 0
    last_seen: float = 0.0
    pkt_count: int = 0
    dedup_wins: int = 0


@dataclass(frozen=True, slots=True)
class BleKeyInfo:
    """What the cloud account knows about one BLE device."""

    mac: str
    bindkey: bytes | None = field(default=None, repr=False)  # 16 bytes (or a 12 byte legacy token)
    did: str = ""                  # MIoT did; default ``ble_<mac>``
    model: str = ""
    name: str = ""
    hub_did: str = ""              # did xiaomihub uses for this device, if different

    @staticmethod
    def from_hex(mac: str, bindkey_hex: str = "", **kw: Any) -> BleKeyInfo:
        key = bytes.fromhex(bindkey_hex) if bindkey_hex else None
        return BleKeyInfo(mac=normalize_mac(mac), bindkey=key, **kw)


class KeyProvider(Protocol):
    """Injected by the daemon. Must be cheap and non-blocking (serve from a cache)."""

    def lookup(self, mac: str) -> BleKeyInfo | None: ...


class CachedKeyProvider:
    """In-memory provider. The cloud sync calls :meth:`replace` after each refresh."""

    __slots__ = ("_by_mac", "_version")

    def __init__(self, entries: Iterable[BleKeyInfo] = ()) -> None:
        self._by_mac: dict[str, BleKeyInfo] = {}
        self._version: int = 0
        self.replace(entries)

    def replace(self, entries: Iterable[BleKeyInfo]) -> None:
        new_map = {normalize_mac(e.mac): e for e in entries}
        self._version += 1
        macs_changed = new_map.keys() != self._by_mac.keys()
        self._by_mac = new_map
        if (
            macs_changed
            and (mod := sys.modules.get("unihome.net.io_hub")) is not None
            and (hub := mod.get_io_hub()) is not None
        ):
            with contextlib.suppress(Exception):
                hub.refresh_tracked_macs()

    def tracked_macs(self) -> tuple[str, ...]:
        return tuple(self._by_mac)

    def lookup(self, mac: str) -> BleKeyInfo | None:
        return self._by_mac.get(mac)

    def __len__(self) -> int:
        return len(self._by_mac)


@dataclass(slots=True)
class BleSettings:
    """Every field has a default; unknown keys are ignored by :meth:`from_dict`."""

    enabled: bool = True
    publish_rssi: bool = False
    rssi_min_delta_db: int = 3           # Matter 1.4.2 Quieter Reporting RSSI deadband (dBm)
    rssi_heartbeat_s: float = 15.0       # max silence before refreshing unchanged RSSI
    accept_unknown_plain: bool = False   # publish unencrypted beacons of devices not in the account
    accept_bthome_plain: bool = True     # accept unencrypted BTHome v1/v2 sensors without cloud keys
    dedup_window: int = 16               # recent frame counters remembered per device
    xiaomihub_topic_prefix: str = "xiaomihub"
    catalog: bool = True                 # decode with the per-model catalog (unihome.ble.catalog)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> BleSettings:
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in names})


@dataclass(slots=True)
class MeshNode:
    did: str
    address: int
    formats: dict[tuple[int, int], str] = field(default_factory=dict)  # (siid, piid) -> MIoT format
    ele_num: int = 1
    category: str = ""
    mac: str = ""
    model: str = ""
    prop_ranges: dict[tuple[int, int], tuple[float, float]] = field(default_factory=dict)


@dataclass(slots=True)
class _UnknownRec:
    mac: str
    pdid: int
    is_mesh: bool
    unprovisioned: bool
    encrypted: bool
    rssi: int
    source_node: str
    reason: str
    first_seen: float
    last_seen: float
    pkt_count: int = 1
    notified_at: float = -999.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "mac": self.mac,
            "pdid": self.pdid,
            "is_mesh": self.is_mesh,
            "unprovisioned": self.unprovisioned,
            "encrypted": self.encrypted,
            "rssi": self.rssi,
            "source_node": self.source_node,
            "reason": self.reason,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "pkt_count": self.pkt_count,
        }


@dataclass(slots=True)
class _Dev:
    mac: str
    did: str
    model: str
    name: str
    key: bytes | None = field(repr=False)
    hub_did: str
    recent: deque[Any]
    auth_payloads: deque[bytes] | None = None
    max_cnt: int | None = None
    cnt_mask: int = 0
    last_seen: float = 0.0
    reboot_cnt: int | None = None
    reboot_hits: int = 0
    bt_max_cnt: int | None = None
    bt_cnt_mask: int = 0
    bt_last_seen: float = 0.0
    bt_reboot_cnt: int | None = None
    bt_reboot_hits: int = 0
    proxy_obs: dict[str, ProxyObs] = field(default_factory=dict)
    _eid_convs: dict[tuple[int, int | None], tuple[Any, ...]] | None = None
    bt_plain_fps: dict[tuple[str, int, bytes], float] = field(default_factory=dict)
    last_pub_rssi: int | None = None
    last_pub_rssi_ts: float = -999.0


def _advance_u32_window(
    max_cnt: int | None,
    cnt_mask: int,
    last_seen: float,
    reboot_cnt: int | None,
    reboot_hits: int,
    cnt: int,
    now: float,
) -> tuple[bool, bool, int, int, float, int | None, int]:
    """Advance a wrap-safe 64-bit sliding replay window with reboot recovery.

    Returns ``(accepted, did_reset, max_cnt, cnt_mask, last_seen, reboot_cnt, reboot_hits)``.
    """
    if max_cnt is None:
        return True, False, cnt, 1, now, None, 0
    fwd = (cnt - max_cnt) & 0xFFFFFFFF
    if 1 <= fwd <= _U32_HALF:
        new_mask = ((cnt_mask << fwd) | 1) & _U64_MASK if fwd < 64 else 1
        return True, False, cnt, new_mask, now, None, 0
    bwd = (max_cnt - cnt) & 0xFFFFFFFF
    in_window = bwd < 64 and cnt != 0
    next_after_reboot = reboot_cnt is not None and ((cnt - reboot_cnt) & 0xFFFFFFFF) == 1
    seen_in_window = in_window and bool(cnt_mask & (1 << bwd))
    if (fwd == 0 or seen_in_window) and not next_after_reboot:
        return False, False, max_cnt, cnt_mask, last_seen, reboot_cnt, reboot_hits
    silence_elapsed = last_seen > 0.0 and (now - last_seen) >= _REBOOT_SILENCE_S
    if silence_elapsed and (not in_window or cnt in (0, 1)):
        return True, True, cnt, 1, now, None, 0
    if in_window and reboot_cnt is None:
        return True, False, max_cnt, cnt_mask | (1 << bwd), now, reboot_cnt, reboot_hits
    reset_ok = False
    if silence_elapsed:
        reset_ok = True
    elif reboot_cnt is not None and 1 <= ((cnt - reboot_cnt) & 0xFFFFFFFF) <= 64 and (not in_window or next_after_reboot):
        reboot_hits += 1
        reboot_cnt = cnt
        if reboot_hits >= 2:
            reset_ok = True
    elif not in_window:
        reboot_cnt = cnt
        reboot_hits = 1
    if not reset_ok:
        return False, False, max_cnt, cnt_mask, last_seen, reboot_cnt, reboot_hits
    return True, True, cnt, 1, now, None, 0


class BleAdapter:
    __slots__ = (
        "__weakref__",
        "_adv_listeners",
        "_avail_published",
        "_last_heard_did",
        "_last_mesh_bri",
        "_sig_u16_seen",
        "_by_did",
        "_did_counts",
        "_by_hub_node",
        "_clear_keys_fn",
        "_devs",
        "_devs_u64",
        "_extract_fe95_fn",
        "_cached_mesh_macs",
        "_cached_mesh_nodes_len",
        "_cached_mesh_nodes_obj",
        "_cached_tracked_macs_u64",
        "_fast_ingest_fn",
        "_ingest_and_check_new_fn",
        "_inv_dev_fn",
        "_last_mesh_err_ts",
        "_mesh",
        "_mesh_elem_idx",
        "_mesh_listeners",
        "_mesh_nodes",
        "_mesh_nodes_listeners",
        "_observe_rssi_fn",
        "_pin_dev_fn",
        "_proxy_id_cursor",
        "_proxy_id_map",
        "_proxy_id_rev",
        "_proxy_obs",
        "_reg_key_fn",
        "_registered_keys",
        "_registered_seen",
        "_rust_engine",
        "_seed_v4_fn",
        "_set_tracked_macs_fn",
        "_unknown_seen",
        "_unpin_dev_fn",
        "_unprov_seen_ts",
        "_unreg_key_fn",
        "bus",
        "keys",
        "on_provisioned_device",
        "on_unknown_device",
        "settings",
        "stats",
    )
    def __init__(
        self, bus: EventBus, key_provider: KeyProvider | None = None,
        settings: BleSettings | None = None,
    ) -> None:
        self.bus = bus
        self.keys: KeyProvider = key_provider if key_provider is not None else CachedKeyProvider()
        self.settings = settings or BleSettings()
        self._devs: OrderedDict[str, _Dev] = OrderedDict()
        self._devs_u64: dict[int, _Dev] = {}
        self._by_did: set[str] = set()
        self._did_counts: dict[str, int] = {}
        self._by_hub_node: dict[str, str] = {}
        self._proxy_obs: OrderedDict[str, OrderedDict[str, ProxyObs]] = OrderedDict()
        native = get_native_core()
        eng = native.BleMeshEngine(2048)
        self._rust_engine = eng
        self._extract_fe95_fn = native.extract_fe95_dedup_fields
        self._ingest_and_check_new_fn = eng.ingest_and_check_new
        self._observe_rssi_fn = eng.observe_rssi
        self._fast_ingest_fn = fn if callable(fn := getattr(eng, "ingest_mibeacon_fast", None)) else None
        self._reg_key_fn = fn if callable(fn := getattr(eng, "register_mibeacon_key", None)) else None
        self._unreg_key_fn = fn if callable(fn := getattr(eng, "unregister_mibeacon_key", None)) else None
        self._pin_dev_fn = fn if callable(fn := getattr(eng, "pin_device", None)) else None
        self._unpin_dev_fn = fn if callable(fn := getattr(eng, "unpin_device", None)) else None
        self._inv_dev_fn = fn if callable(fn := getattr(eng, "invalidate_device", None)) else None
        self._clear_keys_fn = fn if callable(fn := getattr(eng, "clear_mibeacon_keys", None)) else None
        self._seed_v4_fn = fn if callable(fn := getattr(eng, "seed_mibeacon_v4_state", None)) else None
        self._set_tracked_macs_fn = fn if callable(fn := getattr(eng, "set_tracked_macs", None)) else None
        self._registered_keys: dict[int, tuple[bytes, int]] = {}
        self._proxy_id_cursor: int = 0
        self._proxy_id_map: dict[str, int] = {}
        self._proxy_id_rev: list[str] = [""]
        self._unknown_seen: OrderedDict[str, _UnknownRec] = OrderedDict()
        self._registered_seen: OrderedDict[str, float] = OrderedDict()
        self._unprov_seen_ts: OrderedDict[str, float] = OrderedDict()
        self._mesh: meshmod.MeshDecoder | None = None
        self._mesh_nodes: dict[int, MeshNode] = {}
        self._mesh_elem_idx: dict[int, int] = {}
        self._cached_mesh_macs: frozenset[str] = frozenset()
        self._cached_mesh_nodes_len: int = 0
        self._cached_mesh_nodes_obj: dict[int, MeshNode] | None = None
        self._cached_tracked_macs_u64: frozenset[int] = frozenset()
        self._mesh_listeners: list[Callable[[meshmod.MeshMessage, str], None]] = []
        self._mesh_nodes_listeners: list[Callable[[frozenset[str]], None]] = []
        self._adv_listeners: list[tuple[Callable[[Advertisement], None], bool]] = []
        self._avail_published: OrderedDict[tuple[str, TransportKind], float] = OrderedDict()
        self._last_heard_did: OrderedDict[str, float] = OrderedDict()
        self._last_mesh_bri: dict[str, int] = {}
        self._sig_u16_seen: set[str] = set()
        self._last_mesh_err_ts = -60.0
        self.on_unknown_device: Callable[[dict[str, Any]], None] | None = None
        self.on_provisioned_device: Callable[[str], None] | None = None
        self.stats: dict[str, int] = {
            "frames": 0, "published": 0, "duplicate": 0, "unknown_device": 0,
            "no_key": 0, "decrypt_failed": 0, "bad_frame": 0, "mesh_messages": 0,
            "plain_rejected": 0, "rssi_quieted": 0,
        }

    def _resolve(
        self,
        mac: str,
        *,
        plain: bool,
        allow_plain_unknown: bool | None = None,
        default_name: str = "",
        default_model: str = "",
    ) -> _Dev | None:
        dev = self._devs.get(mac)
        if dev is not None:
            self._devs.move_to_end(mac)
            return dev
        info = self.keys.lookup(mac)
        if info is None:
            allow = self.settings.accept_unknown_plain if allow_plain_unknown is None else allow_plain_unknown
            if not (plain and allow):
                self.stats["unknown_device"] += 1
                return None
            info = BleKeyInfo(mac=mac, model=default_model, name=default_name)
        return self._add(info)
    def _inc_did_ref(self, did: str) -> None:
        self._did_counts[did] = self._did_counts.get(did, 0) + 1
        self._by_did.add(did)
    def _dec_did_ref(self, did: str) -> None:
        rem = self._did_counts.get(did, 0) - 1
        if rem <= 0:
            self._did_counts.pop(did, None)
            self._by_did.discard(did)
        else:
            self._did_counts[did] = rem
    def _add(self, info: BleKeyInfo) -> _Dev:
        mac = normalize_mac(info.mac)
        prev_dev = self._devs.pop(mac, None)
        if prev_dev is not None:
            self._dec_did_ref(prev_dev.did)
        while len(self._devs) >= _MAX_DEVS:
            old_mac = next((m for m, d in self._devs.items() if d.key is None), next(iter(self._devs)))
            old_dev = self._devs.pop(old_mac)
            old_u64 = int(old_mac.replace(":", ""), 16)
            self._devs_u64.pop(old_u64, None)
            self._registered_keys.pop(old_u64, None)
            if self._unreg_key_fn is not None:
                self._unreg_key_fn(old_u64)
            elif self._unpin_dev_fn is not None:
                self._unpin_dev_fn(old_u64)
            self._dec_did_ref(old_dev.did)
            old_hub = hub_node_id(old_dev.hub_did or old_dev.did)
            if self._by_hub_node.get(old_hub) == old_mac:
                self._by_hub_node.pop(old_hub, None)
        win = max(2, self.settings.dedup_window)
        dev = _Dev(
            mac=mac, did=info.did or f"ble_{mac.replace(':', '').lower()}", model=info.model,
            name=info.name, key=info.bindkey, hub_did=info.hub_did,
            recent=deque(maxlen=win),
            proxy_obs=OrderedDict(self._proxy_obs.pop(mac, ())),
        )
        mac_u64 = int(mac.replace(":", ""), 16)
        self._devs[mac] = dev
        self._devs_u64[mac_u64] = dev
        self._inc_did_ref(dev.did)
        self._by_hub_node[hub_node_id(dev.hub_did or dev.did)] = mac
        if info.bindkey:
            key_b = bytes(info.bindkey)
            reg_entry = (key_b, win)
            if self._registered_keys.get(mac_u64) != reg_entry:
                if self._reg_key_fn is not None:
                    self._reg_key_fn(mac_u64, key_b, win)
                self._registered_keys[mac_u64] = reg_entry
            self._unknown_seen.pop(mac, None)
        else:
            if mac_u64 in self._registered_keys:
                self._registered_keys.pop(mac_u64, None)
                if self._unreg_key_fn is not None:
                    self._unreg_key_fn(mac_u64)
            if info.did and self._pin_dev_fn is not None:
                self._pin_dev_fn(mac_u64)
        self._sync_tracked_macs()
        return dev
    def _refresh_dev_from_keys(
        self,
        dev: _Dev,
        *,
        force_key: bool = False,
        fresh: BleKeyInfo | None = None,
    ) -> _Dev:
        """Refresh a cached ``_Dev`` when ``keys`` gains a bindkey, rotated key, or real cloud DID."""
        info = fresh if fresh is not None else self.keys.lookup(dev.mac)
        if info is None:
            if force_key and dev.key:
                mac_u64 = int(dev.mac.replace(":", ""), 16)
                dev.key = None
                self._registered_keys.pop(mac_u64, None)
                if self._unreg_key_fn is not None:
                    self._unreg_key_fn(mac_u64)
            return dev
        new_key = info.bindkey
        if not new_key and dev.key and force_key:
            mac_u64 = int(dev.mac.replace(":", ""), 16)
            dev.key = None
            self._registered_keys.pop(mac_u64, None)
            if self._unreg_key_fn is not None:
                self._unreg_key_fn(mac_u64)
        if new_key and (force_key or not dev.key) and new_key != dev.key:
            if self._inv_dev_fn is not None:
                self._inv_dev_fn(int(dev.mac.replace(":", ""), 16))
            return self._add(info)
        if dev.did.startswith("ble_") and info.did and info.did != dev.did:
            old_did = dev.did
            old_hub = hub_node_id(dev.hub_did or old_did)
            dev.did = info.did
            if info.model:
                dev.model = info.model
            if info.name:
                dev.name = info.name
            if info.hub_did:
                dev.hub_did = info.hub_did
            dev._eid_convs = None
            self._dec_did_ref(old_did)
            self._inc_did_ref(dev.did)
            if self._by_hub_node.get(old_hub) == dev.mac:
                self._by_hub_node.pop(old_hub, None)
            self._by_hub_node[hub_node_id(dev.hub_did or dev.did)] = dev.mac
            if info.bindkey:
                self._unknown_seen.pop(dev.mac, None)
            if self._pin_dev_fn is not None:
                self._pin_dev_fn(int(dev.mac.replace(":", ""), 16))
        return dev
    def forget_cache(self) -> None:
        """Drop resolved devices while retaining recent proxy RSSI observations."""
        for mac, dev in self._devs.items():
            if dev.proxy_obs:
                if mac not in self._proxy_obs and len(self._proxy_obs) >= _MAX_DEVS:
                    self._proxy_obs.popitem(last=False)
                self._proxy_obs[mac] = OrderedDict(dev.proxy_obs)
        self._devs.clear()
        self._devs_u64.clear()
        self._by_did.clear()
        self._did_counts.clear()
        self._by_hub_node.clear()
        self._avail_published.clear()
        self._last_heard_did.clear()
        self._registered_keys.clear()
        if self._clear_keys_fn is not None:
            self._clear_keys_fn()
        self._sync_tracked_macs()
    def add_mesh_listener(self, cb: Callable[[meshmod.MeshMessage, str], None]) -> Callable[[], None]:
        """Register callback invoked for each decoded :class:`MeshMessage` with ``source_node``."""
        self._mesh_listeners.append(cb)
        return lambda: self._mesh_listeners.remove(cb) if cb in self._mesh_listeners else None
    def _compute_mesh_macs(self) -> frozenset[str]:
        macs: set[str] = set()
        for node in self._mesh_nodes.values():
            raw = getattr(node, "mac", "")
            if raw:
                nmac = try_normalize_mac(raw)
                if nmac:
                    macs.add(nmac.upper())
        self._cached_mesh_macs = frozenset(macs)
        self._cached_mesh_nodes_obj = self._mesh_nodes
        self._cached_mesh_nodes_len = len(self._mesh_nodes)
        return self._cached_mesh_macs
    def _sync_tracked_macs(self) -> None:
        mesh_u64 = {int(m.replace(":", ""), 16) for m in self._cached_mesh_macs}
        tracked = frozenset(self._devs_u64) | mesh_u64
        if tracked == self._cached_tracked_macs_u64:
            return
        self._cached_tracked_macs_u64 = tracked
        if self._set_tracked_macs_fn is not None:
            self._set_tracked_macs_fn(tracked)
    def tracked_macs_u64(self) -> frozenset[int]:
        """Return cached tracked BLE + Mesh MAC integers."""
        return self._cached_tracked_macs_u64
    def mesh_macs(self) -> frozenset[str]:
        """Return normalized uppercase MAC addresses for all registered Mesh nodes."""
        if (
            self._cached_mesh_nodes_obj is self._mesh_nodes
            and len(self._mesh_nodes) == self._cached_mesh_nodes_len
        ):
            return self._cached_mesh_macs
        return self._compute_mesh_macs()
    def add_mesh_nodes_listener(self, cb: Callable[[frozenset[str]], None]) -> Callable[[], None]:
        """Register callback invoked with normalized Mesh MACs whenever ``set_mesh`` runs."""
        self._mesh_nodes_listeners.append(cb)
        return lambda: self._mesh_nodes_listeners.remove(cb) if cb in self._mesh_nodes_listeners else None
    def add_adv_listener(
        self,
        cb: Callable[[Advertisement], None],
        *,
        relevant_only: bool = False,
    ) -> Callable[[], None]:
        """Register callback invoked for each ingested :class:`Advertisement`."""
        entry = (cb, bool(relevant_only))
        self._adv_listeners.append(entry)
        return lambda: self._adv_listeners.remove(entry) if entry in self._adv_listeners else None
    def is_known_mac(self, mac: str) -> bool:
        """Return True when *mac* is an active or key-provider-tracked BLE device."""
        nmac = try_normalize_mac(mac) if mac else ""
        return bool(nmac and (nmac in self._devs or self.keys.lookup(nmac) is not None))
    def _can_prefilter_adv(self) -> bool:
        if not self._adv_listeners:
            return True
        for _, rel in self._adv_listeners:
            if not rel:
                return False
        return True
    def _record_proxy_obs(
        self,
        key: str,
        source_node: str,
        rssi: int | None,
        ttl: int = 0,
        now: float | None = None,
        *,
        won_dedup: bool = False,
        table: dict[str, ProxyObs] | None = None,
    ) -> None:
        if not source_node:
            return
        ts = time.monotonic() if now is None else now
        rval = int(rssi) if rssi is not None else -75
        if table is None:
            table = self._proxy_obs.get(key)
            if table is None:
                if len(self._proxy_obs) >= _MAX_DEVS:
                    self._proxy_obs.popitem(last=False)
                table = OrderedDict()
                self._proxy_obs[key] = table
            else:
                self._proxy_obs.move_to_end(key)
        obs = table.get(source_node)
        if obs is None:
            if len(table) >= _MAX_PROXIES_PER_DEV:
                if isinstance(table, OrderedDict):
                    table.popitem(last=False)
                else:
                    oldest = min(table.items(), key=lambda kv: kv[1].last_seen)[0]
                    del table[oldest]
            table[source_node] = ProxyObs(
                rssi_ewma=float(rval),
                last_rssi=rval,
                ttl=ttl,
                last_seen=ts,
                pkt_count=1,
                dedup_wins=1 if won_dedup else 0,
            )
            return
        if isinstance(table, OrderedDict):
            table.move_to_end(source_node)
        obs.rssi_ewma = (1.0 - _RSSI_EWMA_ALPHA) * obs.rssi_ewma + _RSSI_EWMA_ALPHA * float(rval)
        obs.last_rssi = rval
        if ttl > obs.ttl:
            obs.ttl = ttl
        obs.last_seen = ts
        obs.pkt_count += 1
        if won_dedup:
            obs.dedup_wins += 1
    def _obs_map_for(self, mac_or_did: str) -> dict[str, ProxyObs] | None:
        key = str(mac_or_did or "").strip()
        if not key:
            return None
        norm = try_normalize_mac(key)
        for cand in (norm, key):
            if not cand:
                continue
            dev = self._devs.get(cand)
            if dev is not None:
                return dev.proxy_obs
            obs = self._proxy_obs.get(cand)
            if obs is not None:
                return obs
        mapped_mac = self._by_hub_node.get(hub_node_id(key))
        if mapped_mac and mapped_mac in self._devs:
            return self._devs[mapped_mac].proxy_obs
        return None
    def proxy_observations(self, mac_or_did: str) -> dict[str, ProxyObs]:
        """Return per-proxy RSSI/TTL observations for a MAC address or device id."""
        return dict(self._obs_map_for(mac_or_did) or {})
    def _proxy_num(self, source_node: str) -> int:
        if not source_node:
            return 0
        pid = self._proxy_id_map.get(source_node)
        if pid is None:
            if len(self._proxy_id_rev) < 65535:
                pid = len(self._proxy_id_rev)
                self._proxy_id_rev.append(source_node)
            else:
                pid = (self._proxy_id_cursor % 65534) + 1
                self._proxy_id_cursor = pid
                old_node = self._proxy_id_rev[pid]
                if old_node:
                    self._proxy_id_map.pop(old_node, None)
                self._proxy_id_rev[pid] = source_node
            self._proxy_id_map[source_node] = pid
        return pid
    def proxy_observations_for(self, mac_or_did: str) -> dict[str, dict[str, Any]]:
        """Return JSON-safe proxy RSSI summary (combining ``ProxyObs`` and Rust EMA)."""
        out: dict[str, dict[str, Any]] = {}
        for node, obs in self.proxy_observations(mac_or_did).items():
            ewma = float(obs.rssi_ewma)
            out[node] = {
                "rssi_ewma": round(ewma, 1) if math.isfinite(ewma) else float(int(obs.last_rssi)),
                "last_rssi": int(obs.last_rssi),
                "pkt_count": int(obs.pkt_count),
                "dedup_wins": int(obs.dedup_wins),
            }
        return out
    def rust_engine_stats(self) -> dict[str, Any]:
        """Return deduplication & RSSI statistics from the Rust ``BleMeshEngine``."""
        return dict(self._rust_engine.stats())
    def best_proxy(self, mac_or_did: str, *, max_age_s: float = 60.0) -> tuple[str, ProxyObs] | None:
        """Return the highest-EWMA-RSSI fresh proxy observation for *mac_or_did*."""
        obs_map = self._obs_map_for(mac_or_did)
        if not obs_map:
            return None
        cutoff = time.monotonic() - max(0.0, float(max_age_s))
        best: tuple[str, ProxyObs] | None = None
        for k, o in obs_map.items():
            if o.last_seen >= cutoff and (best is None or o.rssi_ewma > best[1].rssi_ewma):
                best = (k, o)
        return best
    def _upsert_unknown_rec(
        self,
        *,
        mac: str,
        pdid: int,
        is_mesh: bool,
        unprovisioned: bool,
        encrypted: bool,
        rssi: int,
        source_node: str,
        now: float,
        reason: str,
    ) -> None:
        if not mac:
            return
        norm = try_normalize_mac(mac)
        mac = norm if norm else mac.strip().upper()
        if not mac:
            return
        if source_node:
            self._record_proxy_obs(mac, source_node, rssi, now=now)
        if unprovisioned:
            self._unprov_seen_ts.pop(mac, None)
            if len(self._unprov_seen_ts) >= _MAX_UNKNOWN_SEEN:
                self._unprov_seen_ts.popitem(last=False)
            self._unprov_seen_ts[mac] = now
        rec = self._unknown_seen.get(mac)
        if rec is None:
            if len(self._unknown_seen) >= _MAX_UNKNOWN_SEEN:
                self._unknown_seen.popitem(last=False)
            rec = _UnknownRec(
                mac=mac,
                pdid=int(pdid or 0),
                is_mesh=bool(is_mesh),
                unprovisioned=bool(unprovisioned),
                encrypted=bool(encrypted),
                rssi=int(rssi),
                source_node=str(source_node or ""),
                reason=reason,
                first_seen=now,
                last_seen=now,
            )
            self._unknown_seen[mac] = rec
        else:
            self._unknown_seen.move_to_end(mac)
            rec.pdid = int(pdid or rec.pdid or 0)
            rec.is_mesh = bool(is_mesh) or rec.is_mesh
            rec.unprovisioned = bool(unprovisioned)
            rec.encrypted = bool(encrypted)
            rec.rssi = int(rssi)
            if source_node:
                rec.source_node = str(source_node)
            rec.reason = reason
            rec.last_seen = now
            rec.pkt_count += 1
        cb = self.on_unknown_device
        if cb is not None and (now - rec.notified_at) >= 30.0:
            rec.notified_at = now
            with contextlib.suppress(Exception):
                cb(rec.to_dict())
    def _record_unknown_frame(
        self,
        frame: Any,
        rssi: int,
        source_node: str,
        now: float,
        *,
        reason: str,
    ) -> None:
        self._upsert_unknown_rec(
            mac=str(getattr(frame, "mac", "") or "").strip().upper(),
            pdid=int(getattr(frame, "product_id", 0) or 0),
            is_mesh=bool(getattr(frame, "is_mesh", False)),
            unprovisioned=bool(getattr(frame, "mesh_unprovisioned", False)),
            encrypted=bool(getattr(frame, "encrypted", False)),
            rssi=rssi,
            source_node=source_node,
            now=now,
            reason=reason,
        )
    def _record_unprovisioned_adv(
        self,
        mac: str,
        pdid: int,
        rssi: int,
        source_node: str,
        now: float,
    ) -> None:
        self._upsert_unknown_rec(
            mac=mac,
            pdid=pdid,
            is_mesh=True,
            unprovisioned=True,
            encrypted=False,
            rssi=rssi,
            source_node=source_node,
            now=now,
            reason="mesh_unprovisioned",
        )
    def unknown_candidates(self, *, max_age_s: float = 600.0) -> list[dict[str, Any]]:
        """Return recently heard unknown/unprovisioned MiBeacon & SIG Mesh devices sorted by recency."""
        now = time.monotonic()
        cutoff = now - max(0.0, float(max_age_s))
        out: list[dict[str, Any]] = []
        for rec in self._unknown_seen.values():
            if rec.last_seen < cutoff:
                continue
            mac = rec.mac
            enc = rec.encrypted
            unprov = rec.unprovisioned
            dev = self._devs.get(mac)
            ki = self.keys.lookup(mac)
            was_known = bool(dev is not None or ki is not None)
            if not unprov:
                if dev is not None and (dev.key or not enc):
                    continue
                if ki is not None and (ki.bindkey or not enc):
                    continue
            row = rec.to_dict()
            row["was_known"] = was_known
            row["age_s"] = round(max(0.0, now - rec.last_seen), 1)
            bp = self.best_proxy(mac, max_age_s=max_age_s)
            if bp is not None:
                row["best_proxy"] = bp[0]
                row["rssi_ewma"] = round(bp[1].rssi_ewma, 1)
            else:
                row["best_proxy"] = rec.source_node
                row["rssi_ewma"] = float(rec.rssi)
            out.append(row)
        out.sort(key=lambda r: float(r.get("last_seen", 0.0)), reverse=True)
        return out
    def _note_registered_seen(self, mac: str, now: float) -> None:
        nmac = try_normalize_mac(mac) if mac else ""
        if not nmac:
            return
        self._unprov_seen_ts.pop(nmac, None)
        self._registered_seen.pop(nmac, None)
        if len(self._registered_seen) >= _MAX_DEVS:
            self._registered_seen.popitem(last=False)
        self._registered_seen[nmac] = now
        rec = self._unknown_seen.get(nmac)
        if rec is not None and rec.unprovisioned:
            rec.unprovisioned = False
            rec.reason = "registered_seen"
            rec.last_seen = now
        cb = getattr(self, "on_provisioned_device", None)
        if cb is not None:
            with contextlib.suppress(Exception):
                cb(nmac)
    def has_fresh_registered(self, mac: str, *, max_age_s: float = 120.0) -> bool:
        """Return True when *mac* showed ``registered=1``, ``0x1828``, or decrypted auth newer than unprov beacons."""
        nmac = try_normalize_mac(mac) if mac else ""
        if not nmac:
            return False
        reg_ts = self._registered_seen.get(nmac)
        if reg_ts is None:
            return False
        if (time.monotonic() - reg_ts) > max(0.0, float(max_age_s)):
            return False
        unprov_ts = self._unprov_seen_ts.get(nmac, -1.0)
        return reg_ts >= unprov_ts
    async def list_devices(self) -> list[DeviceInfo]:
        return [
            DeviceInfo(did=d.did, model=d.model, name=d.name or d.did, mac=d.mac, protocol="ble")
            for d in self._devs.values()
        ]
    def can_reach(self, did: str) -> bool:
        return did in self._by_did
    # ---- ingestion ---------------------------------------------------------

    def _accept_v4_counter(self, dev: _Dev, cnt: int, now: float) -> bool:
        """Wrap-safe 64-bit sliding replay window for multi-proxy MiBeacon v4/v5."""
        (
            accepted,
            did_reset,
            dev.max_cnt,
            dev.cnt_mask,
            dev.last_seen,
            dev.reboot_cnt,
            dev.reboot_hits,
        ) = _advance_u32_window(
            dev.max_cnt, dev.cnt_mask, dev.last_seen, dev.reboot_cnt, dev.reboot_hits, cnt, now
        )
        if did_reset:
            dev.recent.clear()
            if dev.auth_payloads is not None:
                dev.auth_payloads.clear()
        return accepted
    def _accept_bthome_counter(self, dev: _Dev, cnt: int, now: float) -> bool:
        """Wrap-safe 64-bit sliding replay window for encrypted BTHome v1/v2."""
        (
            accepted,
            did_reset,
            dev.bt_max_cnt,
            dev.bt_cnt_mask,
            dev.bt_last_seen,
            dev.bt_reboot_cnt,
            dev.bt_reboot_hits,
        ) = _advance_u32_window(
            dev.bt_max_cnt, dev.bt_cnt_mask, dev.bt_last_seen, dev.bt_reboot_cnt, dev.bt_reboot_hits, cnt, now
        )
        if did_reset:
            dev.recent.clear()
        return accepted
    def _record_duplicate(self, dev: _Dev, source_node: str, rssi: int, now: float) -> int:
        if source_node:
            self._record_proxy_obs(dev.mac, source_node, rssi, now=now, won_dedup=False, table=dev.proxy_obs)
        self.stats["duplicate"] += 1
        return 0

    def ingest_mibeacon(
        self,
        raw: bytes,
        rssi: int = -75,
        *,
        fallback_mac: str = "",
        source: TransportKind | None = None,
        source_node: str = "",
    ) -> int:
        """Handle FE95 service data. Returns the number of bus messages published."""
        if not self.settings.enabled:
            return 0
        self.stats["frames"] += 1
        raw_b = bytes(raw) if not isinstance(raw, bytes) else raw
        fb_u64 = 0
        if fallback_mac and (not raw_b or (raw_b[0] & 0x10) == 0):
            norm_fb = try_normalize_mac(fallback_mac)
            if norm_fb:
                fb_u64 = int(norm_fb.replace(":", ""), 16)
        proxy_id = self._proxy_num(source_node)
        if not self._devs and self._devs_u64:
            self._devs_u64.clear()
            self._registered_keys.clear()
            if self._clear_keys_fn is not None:
                self._clear_keys_fn()
        fast_fn = self._fast_ingest_fn if self._devs else None
        if fast_fn is not None:
            now = time.monotonic()
            fast = fast_fn(proxy_id, raw_b, fb_u64, int(rssi), int(now * 1000))
            if fast is not None:
                status, f_mac_u64, f_pdid, _f_cnt, f_objs, f_reg = fast
                if status == 2:
                    self.stats["bad_frame"] += 1
                    return 0
                fast_dev = self._devs_u64.get(f_mac_u64) if f_mac_u64 else None
                if fast_dev is not None and self._devs.get(fast_dev.mac) is fast_dev:
                    if fast_dev.did.startswith("ble_"):
                        fast_dev = self._refresh_dev_from_keys(fast_dev)
                    if f_reg:
                        self._note_registered_seen(fast_dev.mac, now)
                    if status == 0:
                        return self._record_duplicate(fast_dev, source_node, rssi, now)
                    if status == 1 and f_objs is not None:
                        if source_node:
                            self._record_proxy_obs(
                                fast_dev.mac, source_node, rssi, now=now, won_dedup=True, table=fast_dev.proxy_obs
                            )
                        self._unknown_seen.pop(fast_dev.mac, None)
                        return self._publish_object_pairs(fast_dev, f_objs, rssi, source, pdid=f_pdid)
                elif status == 1:
                    return 0
        dedup = self._extract_fe95_fn(raw_b, fb_u64)
        if dedup is None:
            self.stats["bad_frame"] += 1
            return 0
        _fctrl, _ver, _pdid, _fcnt, mac_u64, pkt_id, d_enc, d_has_obj, d_mesh, _d_reg, _d_mi = dedup
        fast_dev = self._devs_u64.get(mac_u64) if mac_u64 else None
        rust_checked = False
        if (
            d_enc
            and d_has_obj
            and fast_dev is not None
            and fast_dev.reboot_cnt is None
            and fast_dev.key
            and fast_dev.auth_payloads
            and fast_dev.max_cnt is not None
        ):
            payload_hit = any(
                (raw_b.endswith(p, 0, -2) if d_mesh and len(raw_b) >= len(p) + 2 else raw_b.endswith(p))
                for p in fast_dev.auth_payloads
            )
            if payload_hit:
                rust_checked = True
                if not proxy_id or not self._ingest_and_check_new_fn(proxy_id, mac_u64, pkt_id, int(rssi)):
                    now_dup = time.monotonic()
                    if source_node:
                        self._record_proxy_obs(
                            fast_dev.mac,
                            source_node,
                            rssi,
                            now=now_dup,
                            won_dedup=False,
                            table=fast_dev.proxy_obs,
                        )
                    self.stats["duplicate"] += 1
                    return 0
        elif mac_u64 and proxy_id:
            self._observe_rssi_fn(proxy_id, mac_u64, int(rssi))
        try:
            frame = parse_frame(raw_b, fallback_mac)
        except MiBeaconError:
            self.stats["bad_frame"] += 1
            return 0
        if (
            frame.registered
            or (frame.is_mesh and frame.version == 5 and frame.has_mesh_info and frame.mesh_state == 2)
        ) and frame.mac:
            self._note_registered_seen(frame.mac, time.monotonic())
        if frame.is_mesh and frame.mesh_unprovisioned:
            self._record_unknown_frame(frame, rssi, source_node, time.monotonic(), reason="mesh_unprovisioned")
            return 0
        if not frame.has_object:
            if frame.mac not in self._devs and self.keys.lookup(frame.mac) is None:
                self._record_unknown_frame(frame, rssi, source_node, time.monotonic(), reason="beacon")
            return 0
        dev = self._resolve(frame.mac, plain=not frame.encrypted)
        if dev is None:
            self._record_unknown_frame(frame, rssi, source_node, time.monotonic(), reason="unknown_device")
            return 0
        if (frame.encrypted and not dev.key) or dev.did.startswith("ble_"):
            dev = self._refresh_dev_from_keys(dev)
        if frame.encrypted and not dev.key:
            self.stats["no_key"] += 1
            self._record_unknown_frame(frame, rssi, source_node, time.monotonic(), reason="no_key")
            return 0
        now = time.monotonic()
        pre_cnt = frame_counter(frame)
        if frame.encrypted:
            # Skip AES-CCM decrypt when an identical already-authenticated payload arrives from another proxy
            # (unless the device is currently inside a battery-swap reboot recovery window).
            if (
                pre_cnt is not None
                and dev.reboot_cnt is None
                and dev.auth_payloads is not None
                and frame.payload in dev.auth_payloads
            ):
                return self._record_duplicate(dev, source_node, rssi, now)
        elif pre_cnt is not None and pre_cnt in dev.recent:
            return self._record_duplicate(dev, source_node, rssi, now)
        try:
            plain, cnt = decrypt_payload(frame, dev.key or b"")
        except MiBeaconError:
            refreshed = self._refresh_dev_from_keys(dev, force_key=True) if frame.encrypted else dev
            if refreshed is not dev and refreshed.key:
                try:
                    plain, cnt = decrypt_payload(frame, refreshed.key)
                except MiBeaconError:
                    self.stats["decrypt_failed"] += 1
                    return 0
                dev = refreshed
            else:
                self.stats["decrypt_failed"] += 1
                return 0
        if frame.encrypted and frame.version >= 4:
            if not self._accept_v4_counter(dev, cnt, now):
                return self._record_duplicate(dev, source_node, rssi, now)
            if source_node:
                self._record_proxy_obs(dev.mac, source_node, rssi, now=now, won_dedup=True, table=dev.proxy_obs)
            self._unknown_seen.pop(dev.mac, None)
            self._note_registered_seen(dev.mac, now)
            if dev.auth_payloads is None:
                dev.auth_payloads = deque(maxlen=max(2, self.settings.dedup_window))
            dev.auth_payloads.append(frame.payload)
            if not rust_checked and mac_u64 and proxy_id:
                self._ingest_and_check_new_fn(proxy_id, mac_u64, pkt_id, int(rssi))
            if self._seed_v4_fn is not None and mac_u64:
                self._seed_v4_fn(mac_u64, cnt, int(now * 1000), frame.payload)
            return self._publish_objects(
                dev, parse_objects(plain, stop_on_zero_len=False), rssi, source, pdid=frame.product_id
            )
        if cnt in dev.recent:
            return self._record_duplicate(dev, source_node, rssi, now)
        if source_node:
            self._record_proxy_obs(dev.mac, source_node, rssi, now=now, won_dedup=True, table=dev.proxy_obs)
        self._unknown_seen.pop(dev.mac, None)
        if frame.encrypted:
            self._note_registered_seen(dev.mac, now)
        n = self._publish_objects(
            dev, parse_objects(plain, stop_on_zero_len=False), rssi, source, pdid=frame.product_id
        )
        if n > 0:
            dev.recent.append(cnt)
            if not rust_checked and mac_u64 and proxy_id:
                self._ingest_and_check_new_fn(proxy_id, mac_u64, pkt_id, int(rssi))
            if frame.encrypted:
                if dev.auth_payloads is None:
                    dev.auth_payloads = deque(maxlen=max(2, self.settings.dedup_window))
                dev.auth_payloads.append(frame.payload)
        return n
    def _decode(self, dev: _Dev, eid: int, data: bytes, pdid: int | None) -> list[Any]:
        """Per-model catalog first (by model, then product id), the generic decoder otherwise."""
        if self.settings.catalog:
            cache = dev._eid_convs
            ckey = (eid, pdid)
            convs = cache.get(ckey) if cache is not None else None
            if convs is None:
                convs = resolve_ble_convs(dev.model, pdid, eid)
                if convs or is_ble_catalog_ready():
                    if cache is None:
                        dev._eid_convs = cache = {}
                    if len(cache) < 64:
                        cache[ckey] = convs
            if convs:
                return decode_convs(convs, data)
        return decode_object(eid, data, model=dev.model or "")
    def is_device_confirmed_online(self, did: str) -> bool:
        """Return True only if *did* produced a decoded BLE packet within ``_BLE_ONLINE_TTL_S``."""
        ts = self._last_heard_did.get(did)
        return ts is not None and (time.monotonic() - ts) < _BLE_ONLINE_TTL_S
    def _emit_avail_online(self, did: str, source: TransportKind) -> None:
        if not did or source is TransportKind.ESPHOME_MESH:
            return
        now = time.monotonic()
        self._last_heard_did.pop(did, None)
        if len(self._last_heard_did) >= _MAX_DEVS:
            self._last_heard_did.popitem(last=False)
        self._last_heard_did[did] = now
        key = (did, source)
        last = self._avail_published.get(key)
        if last is not None and (now - last) < _AVAIL_REFRESH_S:
            return
        self._avail_published.pop(key, None)
        if len(self._avail_published) >= _MAX_DEVS:
            self._avail_published.popitem(last=False)
        self._avail_published[key] = now
        self.bus.publish(
            busmod.AVAILABILITY,
            busmod.AvailEvent(did, True, source, origin=self),
        )
    def _publish_object_pairs(
        self,
        dev: _Dev,
        pairs: Iterable[tuple[int, bytes]],
        rssi: int | None,
        source: TransportKind | None,
        *,
        pdid: int | None = None,
    ) -> int:
        source = source if source is not None else TransportKind.BLE
        n = 0
        for eid, data in pairs:
            for r in self._decode(dev, eid, data, pdid):
                if r.kind == "prop":
                    siid, piid = r.spec_id
                    self.bus.publish(busmod.PROP, PropValue(PropKey(dev.did, siid, piid), r.value,
                                                            source=source, origin=BLE_VIRTUAL_ORIGIN))
                else:
                    siid, eiid = r.spec_id
                    self.bus.publish(busmod.EVENT, Event(dev.did, siid, eiid,
                                                         event_args(r.value, r.key), source=source))
                    if r.key == "lock" and isinstance(r.value, dict):
                        for pkey, vkey in (
                            ("lock_action", "action"),
                            ("lock_method", "method"),
                            ("lock_key_id", "key_id"),
                        ):
                            val = r.value.get(vkey)
                            if val is not None:
                                ps, pp = PROPS[pkey]
                                self.bus.publish(
                                    busmod.PROP,
                                    PropValue(PropKey(dev.did, ps, pp), val, source=source,
                                              origin=BLE_VIRTUAL_ORIGIN),
                                )
                                n += 1
                n += 1
        return self._finalize_ble_publish(dev, n, rssi, source)

    def _finalize_ble_publish(
        self,
        dev: _Dev,
        n: int,
        rssi: int | None,
        source: TransportKind | None,
    ) -> int:
        if n and self.settings.publish_rssi and rssi is not None:
            r_int = int(rssi)
            now_r = time.monotonic()
            min_delta = max(0, int(self.settings.rssi_min_delta_db))
            hb_s = max(0.0, float(self.settings.rssi_heartbeat_s))
            if (
                dev.last_pub_rssi is None
                or abs(r_int - dev.last_pub_rssi) >= min_delta
                or (now_r - dev.last_pub_rssi_ts) >= hb_s
            ):
                dev.last_pub_rssi = r_int
                dev.last_pub_rssi_ts = now_r
                siid, piid = PROPS["rssi"]
                self.bus.publish(
                    busmod.PROP,
                    PropValue(PropKey(dev.did, siid, piid), r_int, source=source, origin=BLE_VIRTUAL_ORIGIN),
                )
                n += 1
            else:
                self.stats["rssi_quieted"] += 1
        if n > 0:
            self._emit_avail_online(dev.did, source)
        self.stats["published"] += n
        return n
    def _publish_objects(self, dev: _Dev, objs: Iterable[Any], rssi: int | None,
                         source: TransportKind | None, *, pdid: int | None = None) -> int:
        return self._publish_object_pairs(
            dev, ((o.eid, o.data) for o in objs), rssi, source, pdid=pdid
        )
    def _expects_encryption(self, frame_mac: str, adv_info: BleKeyInfo | None) -> bool:
        if adv_info is not None and adv_info.bindkey:
            return True
        dev = self._devs.get(frame_mac)
        if dev is not None:
            return bool(dev.key)
        info = self.keys.lookup(frame_mac)
        return bool(info is not None and info.bindkey)
    def ingest_bthome(
        self,
        uuid16: int,
        raw: bytes,
        rssi: int = -75,
        *,
        mac: str = "",
        name: str = "",
        source: TransportKind | None = None,
        source_node: str = "",
    ) -> int:
        """Handle BTHome v1 (0x181C/0x181E) or v2 (0xFCD2) service data."""
        if not self.settings.enabled:
            return 0
        self.stats["frames"] += 1
        raw_b = raw if type(raw) is bytes else bytes(raw)
        norm_mac = try_normalize_mac(mac) if mac else ""
        info = self.keys.lookup(norm_mac) if norm_mac else None
        try:
            frame = parse_bthome(uuid16, raw_b, mac=norm_mac, bindkey=info.bindkey if info else None)
        except BTHomeError as exc:
            msg = str(exc)
            if "bindkey" in msg:
                self.stats["no_key"] += 1
            elif "decrypt" in msg:
                self.stats["decrypt_failed"] += 1
            else:
                self.stats["bad_frame"] += 1
            return 0
        if not frame.mac:
            self.stats["bad_frame"] += 1
            return 0
        if not frame.encrypted and self._expects_encryption(frame.mac, info):
            # Devices with a bindkey only send encrypted BTHome; reject matching plaintext frames as spoofs.
            self.stats["plain_rejected"] += 1
            return 0
        dev = self._resolve(
            frame.mac,
            plain=not frame.encrypted,
            allow_plain_unknown=self.settings.accept_bthome_plain or self.settings.accept_unknown_plain,
            default_name=name,
            default_model="bthome.v2" if frame.version == 2 else "bthome.v1",
        )
        if dev is None:
            return 0
        if info is not None and (
            dev.did.startswith("ble_") or (info.bindkey and info.bindkey != dev.key)
        ):
            dev = self._refresh_dev_from_keys(
                dev,
                force_key=bool(info.bindkey and info.bindkey != dev.key),
                fresh=info,
            )
        now = time.monotonic()
        if frame.encrypted:
            if frame.counter is None or not self._accept_bthome_counter(dev, frame.counter, now):
                return self._record_duplicate(dev, source_node, rssi, now)
        else:
            cnt = frame.counter if frame.counter is not None else frame.packet_id
            if cnt is not None:
                dedup_key: Any = ("bt", cnt)
                if dedup_key in dev.recent:
                    return self._record_duplicate(dev, source_node, rssi, now)
                dev.recent.append(dedup_key)
            elif frame.trigger_based:
                dev_info = raw_b[0] if frame.version == 2 and raw_b else 0
                fp_key = (dev_info, raw_b)
                fps = dev.bt_plain_fps
                cutoff = now - _BTHOME_PLAIN_FP_DEDUP_S
                if fps:
                    prev_ts = fps.get(fp_key)
                    if prev_ts is not None and prev_ts > cutoff:
                        return self._record_duplicate(dev, source_node, rssi, now)
                    for k in [k for k, ts in fps.items() if ts <= cutoff]:
                        del fps[k]
                    while len(fps) >= _MAX_BTHOME_PLAIN_FPS:
                        fps.pop(next(iter(fps)))
                fps[fp_key] = now
        if source_node:
            self._record_proxy_obs(dev.mac, source_node, rssi, now=now, won_dedup=True, table=dev.proxy_obs)

        src = source if source is not None else TransportKind.BLE
        props, events = bthome_to_updates(dev.did, frame, src)
        for pv in props:
            if pv.origin is None:
                pv.origin = BLE_VIRTUAL_ORIGIN
            self.bus.publish(busmod.PROP, pv)
        for ev in events:
            self.bus.publish(busmod.EVENT, ev)
        n = len(props) + len(events)
        return self._finalize_ble_publish(dev, n, rssi, src)
    def ingest_passive_ble(
        self,
        frame: PassiveBleFrame,
        rssi: int = -75,
        *,
        name: str = "",
        source: TransportKind | None = None,
        source_node: str = "",
    ) -> int:
        """Ingest one decoded multi-brand passive BLE frame (Qingping, ATC/PVVX, SwitchBot)."""
        if not self.settings.enabled:
            return 0
        self.stats["frames"] += 1
        if frame.encrypted:
            self.stats["no_key"] += 1
            return 0
        if self._expects_encryption(frame.mac, None):
            self.stats["plain_rejected"] += 1
            return 0
        dev = self._resolve(
            frame.mac,
            plain=True,
            allow_plain_unknown=self.settings.accept_bthome_plain or self.settings.accept_unknown_plain,
            default_name=name or f"{frame.brand} {frame.mac[-5:]}",
            default_model=frame.model,
        )
        if dev is None:
            return 0
        if dev.did.startswith("ble_"):
            dev = self._refresh_dev_from_keys(dev)
        now = time.monotonic()
        if frame.frame_cnt is not None:
            dedup_key: Any = (frame.protocol, frame.frame_cnt)
            if dedup_key in dev.recent:
                return self._record_duplicate(dev, source_node, rssi, now)
            dev.recent.append(dedup_key)
        if source_node:
            self._record_proxy_obs(dev.mac, source_node, rssi, now=now, won_dedup=True, table=dev.proxy_obs)
        src = source if source is not None else TransportKind.BLE
        n = 0
        for r in frame.readings:
            siid, piid = r.spec_id
            self.bus.publish(busmod.PROP, PropValue(PropKey(dev.did, siid, piid), r.value, source=src,
                                                    origin=BLE_VIRTUAL_ORIGIN))
            n += 1
        return self._finalize_ble_publish(dev, n, rssi, src)
    def ingest_advertisement(
        self,
        adv: Advertisement,
        source: TransportKind | None = None,
        *,
        source_node: str = "",
    ) -> int:
        n = 0
        snode = source_node or adv.source_node
        ble_source = TransportKind.BLE if source is TransportKind.ESPHOME_MESH else source
        fe95_raw = adv.mibeacon
        mdata = adv.manufacturer_data
        raw = fe95_raw
        if raw is None and mdata and MFR_XIAOMI in mdata:
            x_raw = mdata[MFR_XIAOMI]
            x_mac = (
                mac_str_from_le(x_raw[5:11])
                if len(x_raw) >= 11 and (x_raw[0] & 0x10) and 2 <= ((x_raw[1] >> 4) & 0x0F) <= 5
                else ""
            )
            if x_mac and self.is_known_mac(x_mac):
                raw = x_raw
        sdata = adv.service_data
        now = time.monotonic()
        has_prov_svc = bool(sdata and 0x1827 in sdata)
        has_nonempty_prov_svc = bool(has_prov_svc and sdata.get(0x1827))
        has_proxy_svc = bool(sdata and 0x1828 in sdata)
        if has_proxy_svc and adv.mac:
            self._note_registered_seen(adv.mac, now)
        fe95_prov_hint = (
            is_fe95_provisioned_raw(raw, adv.mac or "00:00:00:00:00:00")
            if raw is not None
            else None
        )
        check_unprov = bool(
            adv.mac
            and self.settings.enabled
            and not has_proxy_svc
            and fe95_prov_hint is not True
            and (has_prov_svc or adv.mesh_beacons)
        )
        unprov_recorded = False
        if raw is not None:
            before_ts: float | None = None
            nmac = ""
            if check_unprov:
                nmac = try_normalize_mac(adv.mac)
                if nmac:
                    prev_rec = self._unknown_seen.get(nmac)
                    if prev_rec is not None:
                        before_ts = prev_rec.last_seen
            n += self.ingest_mibeacon(
                raw, adv.rssi, fallback_mac=adv.mac, source=ble_source, source_node=snode
            )
            if check_unprov and nmac:
                rec = self._unknown_seen.get(nmac)
                if rec is not None and rec.unprovisioned and rec.last_seen != before_ts:
                    unprov_recorded = True
        if check_unprov and not unprov_recorded:
            unprov_beacon: bytes | None = None
            if adv.mesh_beacons:
                for b in adv.mesh_beacons:
                    if len(b) >= 17 and b[0] == 0x00:
                        unprov_beacon = b
                        break
            if (has_prov_svc or unprov_beacon is not None) and not (
                not has_nonempty_prov_svc
                and unprov_beacon is None
                and self.has_fresh_registered(adv.mac)
            ):
                pdid = 0
                if unprov_beacon is not None and len(unprov_beacon) >= 5 and unprov_beacon[1:3] == b"\x03\x8f":
                    pdid = int.from_bytes(unprov_beacon[3:5], "big")
                self._record_unprovisioned_adv(adv.mac, pdid, adv.rssi, snode, now)
        if sdata and not (fe95_raw is not None and len(sdata) == 1):
            for uuid16 in (BTHOME_V2_UUID16, BTHOME_V1_UUID16, BTHOME_V1_ENC_UUID16):
                bth_raw = sdata.get(uuid16)
                if bth_raw is not None:
                    n += self.ingest_bthome(
                        uuid16,
                        bth_raw,
                        adv.rssi,
                        mac=adv.mac,
                        name=adv.name,
                        source=ble_source,
                        source_node=snode,
                    )
        if (mdata and MFR_SWITCHBOT in mdata) or (
            sdata
            and not (len(sdata) == 1 and (fe95_raw is not None or BTHOME_V2_UUID16 in sdata))
            and (QINGPING_UUID16 in sdata or ATC_PVVX_UUID16 in sdata or SWITCHBOT_UUID16 in sdata)
        ):
            for pframe in decode_passive_adv(adv):
                n += self.ingest_passive_ble(
                    pframe,
                    adv.rssi,
                    name=adv.name,
                    source=ble_source,
                    source_node=snode,
                )
        if self._mesh is not None:
            for b in adv.mesh_beacons:
                if not b or b[0] == 0x00:
                    continue
                if self._mesh.ingest_beacon(b) is None and len(b) >= 14:
                    n += self.ingest_mesh_pdu(
                        b, source=source, source_node=snode, rssi=adv.rssi, adv_mac=adv.mac
                    )
            for p in adv.mesh_messages:
                if len(p) >= 22 and p[0] == 0x01 and p[1] <= 0x03 and self._mesh.ingest_beacon(p) is not None:
                    continue
                n += self.ingest_mesh_pdu(
                    p, source=source, source_node=snode, rssi=adv.rssi, adv_mac=adv.mac
                )
        if self._adv_listeners:
            for cb, _rel in list(self._adv_listeners):
                with contextlib.suppress(Exception):
                    cb(adv)
        return n
    def ingest_raw_adv(
        self,
        mac: str,
        rssi: int,
        raw: bytes,
        source: TransportKind | None = None,
        *,
        source_node: str = "",
    ) -> int:
        if not self.settings.enabled:
            return 0
        if self._can_prefilter_adv() and not has_relevant_ble_ad(raw):
            return 0
        return self.ingest_advertisement(
            parse_ad_structures(mac, rssi, raw, source_node=source_node),
            source,
            source_node=source_node,
        )
    def ingest_esphome_message(
        self,
        msg_type: int,
        payload: bytes,
        *,
        source_node: str = "",
    ) -> int:
        """Feed an ESPHome Bluetooth proxy advertisement message (ids 67 and 93)."""
        if not self.settings.enabled:
            return 0
        total = 0
        for a in parse_esphome_message(
            msg_type,
            payload,
            source_node=source_node,
            relevant_only=self._can_prefilter_adv(),
        ):
            total += self.ingest_advertisement(a, source_node=source_node)
        return total
    def ingest_xiaomihub_state(self, topic: str, payload: bytes | str) -> int:
        """Feed a ``<prefix>/<node>/state`` MQTT message from xiaomihub."""
        if not self.settings.enabled:
            return 0
        parsed = parse_xiaomihub_state(topic, payload, self.settings.xiaomihub_topic_prefix)
        if parsed is None:
            return 0
        node, rssi, objs = parsed
        mac = self._by_hub_node.get(node)
        dev = self._devs.get(mac) if mac else None
        if dev is None:
            self.stats["unknown_device"] += 1
            return 0
        return self._publish_objects(dev, [MiBeaconObject(e, d) for e, d in objs], rssi,
                                     TransportKind.XIAOMIHUB)
    def ingest_xiaomihub_datagram(self, data: bytes | str) -> int:
        adv = parse_xiaomihub_datagram(data)
        return self.ingest_advertisement(adv, TransportKind.XIAOMIHUB) if adv else 0

    def set_mesh(self, decoder: meshmod.MeshDecoder, nodes: Iterable[MeshNode]) -> None:
        """Attach a Mesh network (keys come from the cloud sync, supplied by the daemon)."""
        self._mesh = decoder
        nodes_list = list(nodes)
        elem_nodes: dict[int, MeshNode] = {}
        elem_idx_map: dict[int, int] = {}
        for n in nodes_list:
            span = max(1, min(16, int(getattr(n, "ele_num", 1) or 1)))
            for idx in range(span):
                addr = n.address + idx
                if addr not in elem_nodes or idx == 0:
                    elem_nodes[addr] = n
                    elem_idx_map[addr] = idx
        self._mesh_nodes = elem_nodes
        self._mesh_elem_idx = elem_idx_map
        macs = self._compute_mesh_macs()
        self._sync_tracked_macs()
        if self._mesh_nodes_listeners:
            for cb in tuple(self._mesh_nodes_listeners):
                try:
                    cb(macs)
                except Exception:
                    now_err = time.monotonic()
                    if (now_err - self._last_mesh_err_ts) >= 60.0:
                        self._last_mesh_err_ts = now_err
                        _LOG.exception("mesh nodes listener failed")
    def _record_mesh_proxy_obs(
        self,
        node: MeshNode,
        source_node: str,
        rssi: int | None,
        ttl: int,
        adv_mac: str,
        *,
        won_dedup: bool,
    ) -> None:
        node_mac = try_normalize_mac(getattr(node, "mac", "")) if getattr(node, "mac", "") else ""
        rx_mac = try_normalize_mac(adv_mac) if adv_mac else ""
        if rx_mac:
            self._unknown_seen.pop(rx_mac, None)
            if won_dedup:
                self._note_registered_seen(rx_mac, time.monotonic())
        if node_mac:
            self._unknown_seen.pop(node_mac, None)
            if won_dedup and node_mac != rx_mac:
                self._note_registered_seen(node_mac, time.monotonic())
        if node_mac:
            obs_key = node_mac if rx_mac == node_mac else node.did
        elif rx_mac and ttl >= 5:
            obs_key = rx_mac
        else:
            obs_key = node.did
        if not rx_mac or (node_mac and rx_mac == node_mac) or ttl >= 5:
            self._record_proxy_obs(obs_key, source_node, rssi, ttl=ttl, won_dedup=won_dedup)
            if node_mac and obs_key != node.did:
                self._record_proxy_obs(node.did, source_node, rssi, ttl=ttl, won_dedup=won_dedup)
    def ingest_mesh_pdu(
        self,
        pdu: bytes,
        source: TransportKind | None = None,
        *,
        source_node: str = "",
        rssi: int | None = None,
        adv_mac: str = "",
    ) -> int:
        if self._mesh is None or not self.settings.enabled:
            return 0
        n = 0
        msgs = self._mesh.ingest_network_pdu(pdu)
        if not msgs:
            hit = getattr(self._mesh, "_last_dedup_hit", None)
            if hit is not None and source_node:
                hit_src, hit_ttl = hit
                node = self._mesh_nodes.get(hit_src)
                if node is not None:
                    self._record_mesh_proxy_obs(
                        node, source_node, rssi, hit_ttl, adv_mac, won_dedup=False
                    )
            return 0
        for m in msgs:
            self.stats["mesh_messages"] += 1
            for cb in tuple(self._mesh_listeners):
                try:
                    cb(m, source_node)
                except Exception:
                    now_err = time.monotonic()
                    if (now_err - self._last_mesh_err_ts) >= 60.0:
                        self._last_mesh_err_ts = now_err
                        _LOG.exception("mesh listener failed")
            node = self._mesh_nodes.get(m.src)
            if node is None:
                self.stats["unknown_device"] += 1
                continue
            elem_idx = self._mesh_elem_idx.get(m.src, 0)
            self._record_mesh_proxy_obs(node, source_node, rssi, m.ttl, adv_mac, won_dedup=True)
            pub = self._publish_mesh(node, m, source, elem_idx=elem_idx)
            if pub > 0:
                self._emit_avail_online(node.did, source if source is not None else TransportKind.BLE)
            n += pub
        return n
    def _publish_prop(self, did: str, siid: int, piid: int, value: Any, source: TransportKind) -> int:
        self.bus.publish(busmod.PROP, PropValue(PropKey(did, siid, piid), value, source=source))
        return 1
    def _publish_mesh(
        self,
        node: MeshNode,
        m: meshmod.MeshMessage,
        source: TransportKind | None,
        *,
        elem_idx: int = 0,
    ) -> int:
        src = source if source is not None else TransportKind.BLE
        d = m.data
        if m.kind == "miot_status":
            fmt = node.formats.get((d["siid"], d["piid"]), "")
            v = meshmod.decode_miot_value(fmt, d["raw"], miot_type=d.get("miot_type"))
            return self._publish_prop(node.did, d["siid"], d["piid"], v, src) if v is not None else 0
        if m.kind == "miot_event":
            self.bus.publish(busmod.EVENT, Event(node.did, d["siid"], d["eiid"],
                                                 [{"raw": d["raw"].hex()}], source=src))
            return 1
        if m.kind == "onoff":
            return self._publish_prop(node.did, 2 + elem_idx, 1, d["on"], src)
        pct_scale = meshmod.is_pct_sig_lightness_model(getattr(node, "model", ""))
        if m.kind in ("lightness", "ctl"):
            raw_l = int(d["lightness"])
            u16_seen = getattr(self, "_sig_u16_seen", None)
            if u16_seen is None:
                u16_seen = set()
                self._sig_u16_seen = u16_seen
            last_bri = getattr(self, "_last_mesh_bri", None)
            if last_bri is None:
                last_bri = {}
                self._last_mesh_bri = last_bri
            raw_u16_spec = meshmod.sig_lightness_uses_raw_u16(
                node.formats, getattr(node, "prop_ranges", None), (2, 2)
            )
            suppress_bri = False
            if not pct_scale and not raw_u16_spec:
                if raw_l > 100:
                    u16_seen.add(node.did)
                elif (
                    "target_lightness" not in d
                    and 1 <= raw_l <= 100
                    and last_bri.get(node.did, 0) > 1
                    and node.did in u16_seen
                ):
                    suppress_bri = True
            elif raw_l > 100:
                pct_scale = False
            if m.kind == "lightness":
                if suppress_bri:
                    return 0
                bri = meshmod.sig_lightness_to_miot(
                    raw_l, node.formats, getattr(node, "prop_ranges", None), (2, 2), pct_scale=pct_scale
                )
                last_bri[node.did] = int(bri)
                return self._publish_prop(node.did, 2, 2, bri, src)
            if suppress_bri:
                return self._publish_prop(node.did, 2, 3, d["temperature"], src)
            bri = meshmod.sig_lightness_to_miot(
                raw_l, node.formats, getattr(node, "prop_ranges", None), (2, 2), pct_scale=pct_scale
            )
            last_bri[node.did] = int(bri)
            return (
                self._publish_prop(node.did, 2, 2, bri, src)
                + self._publish_prop(node.did, 2, 3, d["temperature"], src)
            )
        if m.kind == "ctl_temp":
            return self._publish_prop(node.did, 2, 3, d["temperature"], src)
        if m.kind == "light_hsl":
            bri = meshmod.sig_lightness_to_miot(
                d["lightness"], node.formats, getattr(node, "prop_ranges", None), (2, 2)
            )
            return (
                self._publish_prop(node.did, 2, 2, bri, src)
                + self._publish_prop(node.did, 2, 4, d["rgb"], src)
            )
        return 0
