# ruff: noqa: E402, F401, F811, F821, F822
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

from unihome._split_loader import load_split_part as _load_split_part


import contextlib
import logging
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
_BLE_ONLINE_TTL_S = 1800.0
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

    __slots__ = ("_by_mac",)

    def __init__(self, entries: Iterable[BleKeyInfo] = ()) -> None:
        self._by_mac: dict[str, BleKeyInfo] = {}
        self.replace(entries)

    def replace(self, entries: Iterable[BleKeyInfo]) -> None:
        self._by_mac = {normalize_mac(e.mac): e for e in entries}

    def lookup(self, mac: str) -> BleKeyInfo | None:
        return self._by_mac.get(mac)

    def __len__(self) -> int:
        return len(self._by_mac)


@dataclass(slots=True)
class BleSettings:
    """Every field has a default; unknown keys are ignored by :meth:`from_dict`."""

    enabled: bool = True
    publish_rssi: bool = False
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
    next_after_reboot = reboot_cnt is not None and cnt == reboot_cnt + 1
    seen_in_window = in_window and bool(cnt_mask & (1 << bwd))
    if (fwd == 0 or seen_in_window) and not next_after_reboot:
        return False, False, max_cnt, cnt_mask, last_seen, reboot_cnt, reboot_hits
    if in_window and reboot_cnt is None:
        return True, False, max_cnt, cnt_mask | (1 << bwd), now, reboot_cnt, reboot_hits
    reset_ok = False
    if last_seen > 0.0 and (now - last_seen) >= _REBOOT_SILENCE_S and (cnt < max_cnt or cnt in (0, 1)):
        reset_ok = True
    elif reboot_cnt is not None and cnt > reboot_cnt and (not in_window or next_after_reboot):
        reboot_hits += 1
        reboot_cnt = cnt
        if reboot_hits >= 2:
            reset_ok = True
    elif not in_window and cnt < max_cnt:
        reboot_cnt = cnt
        reboot_hits = 1
    if not reset_ok:
        return False, False, max_cnt, cnt_mask, last_seen, reboot_cnt, reboot_hits
    return True, True, cnt, 1, now, None, 0


_load_split_part('_adapter_bleadapter_1_1', globals())
_load_split_part('_adapter_bleadapter_2_2', globals())
_load_split_part('_adapter_bleadapter_3_3', globals())
class BleAdapter(_BleAdapterSplitMixin1, _BleAdapterSplitMixin2, _BleAdapterSplitMixin3):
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
            "plain_rejected": 0,
        }
