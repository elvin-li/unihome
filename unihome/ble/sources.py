"""Advertisement sources. Every source feeds a :class:`~unihome.ble.adapter.BleAdapter`.

* :class:`BleakSource`: local radio through ``bleak`` (optional dependency,
  imported lazily; ``start`` raises :class:`SourceUnavailable` without it).
* :func:`parse_xiaomihub_state` / :func:`parse_xiaomihub_datagram`: decode what
  xiaomihub publishes (MQTT state documents and the scanner's UDP JSON).
* ESPHome Bluetooth proxy messages are decoded by :mod:`unihome.ble.ad` and
  fed through ``BleAdapter.ingest_esphome_message``; the API connection itself
  belongs to whoever owns the ESPHome socket.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import re
import struct
import sys
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from unihome.net.engine import finish_cleanup
from unihome.net.jsonwire import loads, loads_object

from .ad import Advertisement, has_relevant_ble_ad, parse_ad_structures
from .bthome import BTHOME_UUID128_TO_16
from .mibeacon import FE95_UUID128, is_mac, normalize_mac

if TYPE_CHECKING:
    from .adapter import BleAdapter

_LOG = logging.getLogger(__name__)
_EID_KEY = re.compile(r"^eid_([0-9a-fA-F]{4})$")
_XHUB_BIN_HDR = struct.Struct("<BBbH")
_SEEN_DEVICES_MAX = 256
_CB_FILTER_UUID_STRS = ("FE95", "FCD2", "181C", "181E", "1828")
MESH_PROXY_UUID128 = "00001828-0000-1000-8000-00805f9b34fb"
MESH_PROV_UUID128 = "00001827-0000-1000-8000-00805f9b34fb"
_RELEVANT_UUID16 = frozenset({0xFE95, 0xFCD2, 0x181C, 0x181E, 0x1828, 0x1827})
_UUID_STR_TO_16: dict[str, int] = {
    **BTHOME_UUID128_TO_16,
    FE95_UUID128: 0xFE95,
    MESH_PROXY_UUID128: 0x1828,
    MESH_PROV_UUID128: 0x1827,
    "fe95": 0xFE95,
    "fcd2": 0xFCD2,
    "181c": 0x181C,
    "181e": 0x181E,
    "1828": 0x1828,
    "1827": 0x1827,
}


class SourceUnavailable(RuntimeError):
    """The optional dependency for this source is not installed."""


_CB_ARP_FN: Any = None
_CB_UUIDS: tuple[Any, ...] | None = None


def _macos_autorelease_pool() -> Any:
    """Return ``objc.autorelease_pool`` on macOS to release CoreBluetooth Cocoa objects promptly."""
    global _CB_ARP_FN
    if sys.platform != "darwin":
        return None
    mod = sys.modules.get("objc")
    if mod is not None:
        return getattr(mod, "autorelease_pool", None)
    if _CB_ARP_FN is not None:
        return _CB_ARP_FN
    try:
        import objc  # type: ignore[import-not-found]

        _CB_ARP_FN = getattr(objc, "autorelease_pool", None)
    except Exception:
        return None
    return _CB_ARP_FN


def _install_macos_autorelease_loop(loop: Any) -> bool:
    """Wrap ``loop._run_once`` inside ``objc.autorelease_pool()`` on macOS (idempotent)."""
    arp = _macos_autorelease_pool()
    run_once = getattr(loop, "_run_once", None)
    if arp is None or not callable(run_once) or getattr(loop, "_uh_arp_installed", False):
        return False

    def _wrapped_run_once(_orig: Any = run_once, _pool: Any = arp) -> Any:
        with _pool():
            return _orig()

    try:
        loop._run_once = _wrapped_run_once
        loop._uh_arp_installed = True
        return True
    except (AttributeError, TypeError):
        return False


def _cb_target_uuids() -> tuple[Any, ...] | None:
    global _CB_UUIDS
    if sys.platform != "darwin":
        return None
    mod = sys.modules.get("CoreBluetooth")
    if mod is not None:
        cb_cls = getattr(mod, "CBUUID", None)
        fn = getattr(cb_cls, "UUIDWithString_", None) if cb_cls is not None else None
        if callable(fn):
            try:
                return tuple(fn(u) for u in _CB_FILTER_UUID_STRS)
            except Exception:
                return None
        return None
    if _CB_UUIDS is not None:
        return _CB_UUIDS
    try:
        from CoreBluetooth import CBUUID  # type: ignore[import-not-found]

        _CB_UUIDS = tuple(CBUUID.UUIDWithString_(u) for u in _CB_FILTER_UUID_STRS)
    except Exception:
        return None
    return _CB_UUIDS


def _install_cb_service_data_filter(scanner: Any) -> None:
    """Filter CoreBluetooth ads on CBUUIDs inside ``objc.autorelease_pool()`` before Bleak marshaling."""
    backend = getattr(scanner, "_backend", None)
    manager = getattr(backend, "_manager", None)
    cb_map = getattr(manager, "callbacks", None)
    if not isinstance(cb_map, dict) or not cb_map:
        return
    arp = _macos_autorelease_pool()
    uuids = _cb_target_uuids()
    for key, orig_cb in list(cb_map.items()):
        if not callable(orig_cb) or getattr(orig_cb, "_uh_sd_filtered", False):
            continue

        def _filtered(
            p: Any,
            a: Any,
            r: Any,
            _orig: Any = orig_cb,
            _pool: Any = arp,
            _uuids: tuple[Any, ...] | None = uuids,
        ) -> Any:
            ctx = _pool() if callable(_pool) else contextlib.nullcontext()
            with ctx:
                obj_for_key = getattr(a, "objectForKey_", None)
                if obj_for_key is not None:
                    sd = obj_for_key("kCBAdvDataServiceData")
                    if not sd:
                        return None
                    sd_get = getattr(sd, "objectForKey_", None)
                    if sd_get is not None and _uuids is not None and not any(sd_get(u) is not None for u in _uuids):
                        return None
                    return _orig(p, a, r)
                if isinstance(a, dict):
                    sd = a.get("kCBAdvDataServiceData")
                    if not sd:
                        return None
                    if isinstance(sd, dict) and not any(
                        any(t in str(k).upper() for t in _CB_FILTER_UUID_STRS)
                        for k in sd
                    ):
                        return None
                    return _orig(p, a, r)
                return _orig(p, a, r)

        _filtered._uh_sd_filtered = True  # type: ignore[attr-defined]
        cb_map[key] = _filtered


def _trim_seen_devices(scanner: Any) -> int:
    """Clear Bleak's ``_backend.seen_devices`` when it grows past 256 entries."""
    seen = getattr(getattr(scanner, "_backend", None), "seen_devices", None)
    if not isinstance(seen, dict) or len(seen) <= _SEEN_DEVICES_MAX:
        return 0
    dropped = len(seen)
    seen.clear()
    return dropped


def _service_uuid16(key: Any) -> int | None:
    if isinstance(key, int) and not isinstance(key, bool):
        return key if key in _RELEVANT_UUID16 else None
    ks = str(key).lower().strip()
    hit = _UUID_STR_TO_16.get(ks)
    if hit is not None:
        return hit
    if "fe95" in ks:
        return 0xFE95
    if "00001828-" in ks:
        return 0x1828
    if "00001827-" in ks:
        return 0x1827
    return None


def has_bleak() -> bool:
    try:
        import bleak  # noqa: F401
    except Exception:
        return False
    return True


class BleakSource:
    """Passive scanner. ``scanner_factory`` lets tests inject a fake instead of ``bleak``."""

    __slots__ = ("_factory", "_scanner", "adapter", "running")

    def __init__(self, adapter: BleAdapter, *, scanner_factory: Callable[..., Any] | None = None) -> None:
        self.adapter = adapter
        self._factory = scanner_factory
        self._scanner: Any = None
        self.running = False

    def _on_detect(self, device: Any, adv: Any) -> None:
        arp = _macos_autorelease_pool()
        ctx = arp() if callable(arp) else contextlib.nullcontext()
        with ctx:
            try:
                if self._scanner is not None:
                    _trim_seen_devices(self._scanner)
                svc = adv.service_data or {}
                if not svc:
                    return
                addr = str(getattr(device, "address", "") or "")
                mac = addr if is_mac(addr) else ""
                rssi = getattr(adv, "rssi", None)
                rssi_val = rssi if isinstance(rssi, int) and not isinstance(rssi, bool) else -75
                name = str(getattr(adv, "local_name", "") or getattr(device, "name", "") or "")
                raw_fe95 = svc.get(FE95_UUID128)
                bthome_items: list[tuple[int, bytes]] = []
                mesh_sdata: dict[int, bytes] = {}
                for k, v in svc.items():
                    u16 = _service_uuid16(k)
                    if u16 is None:
                        continue
                    if u16 == 0xFE95:
                        if raw_fe95 is None:
                            raw_fe95 = v
                    elif u16 in (0x1828, 0x1827):
                        mesh_sdata[u16] = bytes(v)
                    else:
                        bthome_items.append((u16, bytes(v)))
                if raw_fe95 is not None:
                    self.adapter.ingest_mibeacon(bytes(raw_fe95), rssi_val, fallback_mac=mac)
                for u16, bth_raw in bthome_items:
                    self.adapter.ingest_bthome(u16, bth_raw, rssi_val, mac=mac, name=name)
                if mesh_sdata:
                    self.adapter.ingest_advertisement(
                        Advertisement(
                            mac=mac,
                            rssi=rssi_val,
                            name=name,
                            service_data=mesh_sdata,
                            rx_mono=time.monotonic(),
                        )
                    )
            except Exception:  # a scanner callback must never raise into bleak
                _LOG.exception("bleak callback failed")

    async def start(self) -> None:
        if self._factory is None:
            try:
                from bleak import BleakScanner
            except Exception as exc:
                raise SourceUnavailable("bleak is not installed") from exc
            self._factory = BleakScanner
        scanner = self._factory(detection_callback=self._on_detect)
        self._scanner = scanner
        try:
            _install_macos_autorelease_loop(asyncio.get_running_loop())
            await scanner.start()
            _install_cb_service_data_filter(scanner)
        except BaseException:
            self._scanner = None
            await finish_cleanup(scanner.stop())
            raise
        self.running = True

    async def stop(self) -> None:
        scanner, self._scanner = self._scanner, None
        self.running = False
        if scanner is not None:
            await finish_cleanup(scanner.stop())     # detached: a cancelled wait would leak it


class HaBluetoothSource:
    """Subscribe passive BLE advertisements from Home Assistant's Bluetooth stack."""

    __slots__ = ("_last_fp", "_unsub", "adapter", "hass")

    def __init__(self, adapter: BleAdapter, hass: Any) -> None:
        self.adapter = adapter
        self.hass = hass
        self._unsub: Callable[[], None] | None = None
        self._last_fp: tuple[str, str, Any, float] | None = None

    @property
    def active(self) -> bool:
        return self._unsub is not None

    def _is_tracked_mac(self, norm_mac: str) -> bool:
        if not norm_mac:
            return False
        devs = getattr(self.adapter, "_devs", None)
        if isinstance(devs, dict) and norm_mac in devs:
            return True
        keys = getattr(self.adapter, "keys", None)
        lookup = getattr(keys, "lookup", None) if keys is not None else None
        if callable(lookup):
            try:
                return lookup(norm_mac) is not None
            except Exception:
                return False
        return False

    def _on_service_info(self, service_info: Any, _change: Any = None) -> None:
        try:
            svc = getattr(service_info, "service_data", None) or {}
            sdata: dict[int, bytes] = {}
            for k, v in svc.items():
                u16 = _service_uuid16(k)
                if u16 is not None:
                    sdata[u16] = bytes(v)
            raw_msgs = getattr(service_info, "mesh_messages", None)
            raw_bcns = getattr(service_info, "mesh_beacons", None)
            svc_uuids = getattr(service_info, "service_uuids", None)
            has_relevant_uuid = bool(svc_uuids) and any(_service_uuid16(u) is not None for u in svc_uuids)
            raw = getattr(service_info, "raw", None)
            if raw is None:
                raw = getattr(getattr(service_info, "advertisement", None), "raw", None)
            raw_relevant = (
                isinstance(raw, (bytes, bytearray, memoryview))
                and bool(raw)
                and has_relevant_ble_ad(raw)
            )
            if not sdata and not raw_msgs and not raw_bcns and not has_relevant_uuid and not raw_relevant:
                mac = str(getattr(service_info, "address", "") or "")
                norm_mac = mac.upper() if is_mac(mac) else ""
                if not self._is_tracked_mac(norm_mac):
                    return
            else:
                mac = str(getattr(service_info, "address", "") or "")
                norm_mac = mac.upper() if is_mac(mac) else ""

            mesh_msgs: list[bytes] = list(raw_msgs) if raw_msgs else []
            mesh_bcns: list[bytes] = list(raw_bcns) if raw_bcns else []
            rssi = getattr(service_info, "rssi", -75)
            rssi_val = rssi if isinstance(rssi, int) and not isinstance(rssi, bool) else -75
            name = str(getattr(service_info, "name", "") or "")
            source_node = str(getattr(service_info, "source", "") or "")
            rx_mono = time.monotonic()
            if raw_relevant:
                parsed = parse_ad_structures(
                    norm_mac, rssi_val, bytes(raw), source_node=source_node, rx_mono=rx_mono
                )
                for uk, uv in parsed.service_data.items():
                    if uk in _RELEVANT_UUID16:
                        sdata.setdefault(uk, uv)
                if not mesh_msgs:
                    mesh_msgs = parsed.mesh_messages
                if not mesh_bcns:
                    mesh_bcns = parsed.mesh_beacons
                if not name:
                    name = parsed.name
                if not sdata and not mesh_msgs and not mesh_bcns and not has_relevant_uuid and not self._is_tracked_mac(norm_mac):
                    return

            fp = (tuple(sorted(sdata.items())), tuple(mesh_msgs), tuple(mesh_bcns))
            if self._last_fp is not None:
                prev_mac, prev_node, prev_fp, prev_ts = self._last_fp
                if (
                    prev_mac == norm_mac
                    and prev_node == source_node
                    and prev_fp == fp
                    and (rx_mono - prev_ts) < 0.1
                ):
                    return
            self._last_fp = (norm_mac, source_node, fp, rx_mono)

            adv = Advertisement(
                mac=norm_mac,
                rssi=rssi_val,
                name=name,
                service_data=sdata,
                mesh_messages=mesh_msgs,
                mesh_beacons=mesh_bcns,
                source_node=source_node,
                rx_mono=rx_mono,
            )
            self.adapter.ingest_advertisement(adv, source_node=source_node)
        except Exception:  # a bluetooth callback must never raise into HA
            _LOG.exception("HA bluetooth callback failed")

    def start(self) -> bool:
        """Register passive callback for MiBeacon + BTHome + Mesh frames; returns True if active."""
        if self._unsub is not None or self.hass is None:
            return self._unsub is not None
        try:
            from homeassistant.components import bluetooth  # type: ignore[import-not-found]
        except Exception:
            return False
        unsubs: list[Callable[[], None]] = []

        for matcher in (
            *({"service_data_uuid": u} for u in (FE95_UUID128, *BTHOME_UUID128_TO_16)),
            {"service_data_uuid": MESH_PROXY_UUID128},
            {"service_data_uuid": MESH_PROV_UUID128},
            {"connectable": False},
        ):
            try:
                unsubs.append(
                    bluetooth.async_register_callback(
                        self.hass,
                        self._on_service_info,
                        matcher,
                        bluetooth.BluetoothScanningMode.PASSIVE,
                    )
                )
            except Exception as err:
                _LOG.debug("HA bluetooth register %s skipped: %s", matcher, err)
        if not unsubs:
            return False

        def _stop_all() -> None:
            for u in unsubs:
                with contextlib.suppress(Exception):
                    u()

        self._unsub = _stop_all

        discovered_fn = getattr(bluetooth, "async_discovered_service_info", None)
        if callable(discovered_fn):
            try:
                for info in discovered_fn(self.hass, connectable=False) or ():
                    svc = getattr(info, "service_data", None) or {}
                    if any(_service_uuid16(k) is not None for k in svc):
                        self._on_service_info(info, None)
            except Exception as err:
                _LOG.debug("HA bluetooth initial replay skipped: %s", err)
        return True

    def stop(self) -> None:
        unsub, self._unsub = self._unsub, None
        if unsub is not None:
            unsub()


def hub_node_id(did: str) -> str:
    """xiaomihub's anonymised node id for a device id (``xh_`` + 10 hex of sha1)."""
    return "xh_" + hashlib.sha1(did.strip().encode()).hexdigest()[:10]


def parse_xiaomihub_state(
    topic: str, payload: bytes | str, topic_prefix: str = "xiaomihub",
) -> tuple[str, int | None, list[tuple[int, bytes]]] | None:
    """Parse ``<prefix>/<node_id>/state``. Returns ``(node_id, rssi, [(eid, data)])`` or None."""
    parts = topic.split("/")
    if len(parts) != 3 or parts[0] != topic_prefix or parts[2] != "state" or not parts[1].startswith("xh_"):
        return None
    doc = loads_object(payload, lossy=False)
    if doc is None:
        return None
    objs: list[tuple[int, bytes]] = []
    for k, v in doc.items():
        m = _EID_KEY.match(k)
        if m and isinstance(v, str):
            try:
                objs.append((int(m.group(1), 16), bytes.fromhex(v)))
            except ValueError:
                continue
    rssi = doc.get("rssi")
    return parts[1], rssi if isinstance(rssi, int) and not isinstance(rssi, bool) else None, objs


def parse_xiaomihub_datagram(data: bytes | bytearray | memoryview | str) -> Advertisement | None:
    """Parse XiaomiHub binary ``0x95 0x01`` or legacy JSON ``{"m": mac, "p": product_id, "r": rssi, "d": fe95_hex}``."""
    if isinstance(data, (bytes, bytearray, memoryview)):
        mv = data if isinstance(data, memoryview) else memoryview(data)
        if len(mv) >= 2 and mv[0] == 0x95 and mv[1] == 0x01:
            if len(mv) < 16 or len(mv) > 11 + 256:
                return None
            _magic, _ver, rssi_b, _pdid = _XHUB_BIN_HDR.unpack_from(mv, 0)
            mac_b = bytes(mv[5:11])
            raw_fe95 = bytes(mv[11:])
            if any(mac_b):
                mac = mac_b.hex(":").upper()
            elif len(raw_fe95) >= 11 and (raw_fe95[0] & 0x10):
                mac = raw_fe95[5:11][::-1].hex(":").upper()
            else:
                return None
            return Advertisement(mac=mac, rssi=int(rssi_b), service_data={0xFE95: raw_fe95})
        text_src = bytes(mv)
    else:
        text_src = data
    try:
        doc = loads(text_src if isinstance(text_src, str) else text_src.decode("utf-8"))
        if not isinstance(doc, dict):
            return None
        mac = normalize_mac(str(doc["m"]))
        raw = bytes.fromhex(str(doc["d"]))
        rssi = int(doc.get("r", -75))
    except (ValueError, KeyError, TypeError, OverflowError):   # OverflowError: "r": Infinity
        return None
    return Advertisement(mac=mac, rssi=rssi, service_data={0xFE95: raw})
