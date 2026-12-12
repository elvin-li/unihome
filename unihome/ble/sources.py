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

from .ad import (
    AD_COMPLETE_NAME,
    AD_MESH_BEACON,
    AD_MESH_MESSAGE,
    AD_SERVICE_DATA_16,
    AD_SHORT_NAME,
    Advertisement,
)
from .bthome import BTHOME_UUID128_TO_16
from .mibeacon import FE95_UUID128, mac_str_from_be, mac_str_from_le, normalize_mac, try_normalize_mac

if TYPE_CHECKING:
    from .adapter import BleAdapter

_LOG = logging.getLogger(__name__)
_EID_KEY = re.compile(r"^eid_([0-9a-fA-F]{4})$")
_XHUB_BIN_HDR = struct.Struct("<BBbH")
_SEEN_DEVICES_MAX = 256
_UUID_META_TTL_S = 60.0
_CB_FILTER_UUID_STRS = ("FE95", "FCD2", "181C", "181E", "1828", "1827")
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
    if _CB_ARP_FN is not None:
        return _CB_ARP_FN
    mod = sys.modules.get("objc")
    if mod is not None:
        _CB_ARP_FN = getattr(mod, "autorelease_pool", None)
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
    if _CB_UUIDS is not None:
        return _CB_UUIDS
    mod = sys.modules.get("CoreBluetooth")
    if mod is not None:
        cb_cls = getattr(mod, "CBUUID", None)
        fn = getattr(cb_cls, "UUIDWithString_", None) if cb_cls is not None else None
        if callable(fn):
            try:
                _CB_UUIDS = tuple(fn(u) for u in _CB_FILTER_UUID_STRS)
                return _CB_UUIDS
            except Exception:
                return None
        return None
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
    has_pool = callable(arp)
    for key, orig_cb in list(cb_map.items()):
        if not callable(orig_cb) or getattr(orig_cb, "_uh_sd_filtered", False):
            continue

        def _dispatch(
            p: Any,
            a: Any,
            r: Any,
            _orig: Any = orig_cb,
            _uuids: tuple[Any, ...] | None = uuids,
        ) -> Any:
            obj_for_key = getattr(a, "objectForKey_", None)
            if obj_for_key is not None:
                sd = obj_for_key("kCBAdvDataServiceData")
                suuids = obj_for_key("kCBAdvDataServiceUUIDs")
                if not sd and not suuids:
                    return None
                sd_get = getattr(sd, "objectForKey_", None) if sd else None
                if sd_get is not None and _uuids is not None:
                    matched = any(sd_get(u) is not None for u in _uuids)
                    if not matched and suuids is not None:
                        matched = any(
                            "1827" in str(u).upper() or "1828" in str(u).upper()
                            for u in suuids
                        )
                    if not matched:
                        return None
                elif not sd and suuids is not None:
                    if not any("1827" in str(u).upper() or "1828" in str(u).upper() for u in suuids):
                        return None
                return _orig(p, a, r)
            if isinstance(a, dict):
                sd = a.get("kCBAdvDataServiceData")
                suuids = a.get("kCBAdvDataServiceUUIDs") or ()
                if not sd and not suuids:
                    return None
                matched = False
                if isinstance(sd, dict):
                    for k in sd:
                        ks = str(k).upper()
                        if any(t in ks for t in _CB_FILTER_UUID_STRS):
                            matched = True
                            break
                if not matched and suuids:
                    matched = any(
                        "1827" in str(u).upper() or "1828" in str(u).upper()
                        for u in suuids
                    )
                if not matched:
                    return None
                return _orig(p, a, r)
            return _orig(p, a, r)

        if has_pool:
            def _filtered(
                p: Any,
                a: Any,
                r: Any,
                _pool: Any = arp,
                _fn: Any = _dispatch,
            ) -> Any:
                with _pool():
                    return _fn(p, a, r)
        else:
            def _filtered(
                p: Any,
                a: Any,
                r: Any,
                _fn: Any = _dispatch,
            ) -> Any:
                return _fn(p, a, r)

        _filtered._uh_sd_filtered = True  # type: ignore[attr-defined]
        cb_map[key] = _filtered


def _clear_seen_devices(scanner: Any) -> None:
    """Clear Bleak's ``_backend.seen_devices`` so Cocoa/device refs are released promptly."""
    seen = getattr(getattr(scanner, "_backend", None), "seen_devices", None)
    if isinstance(seen, dict) and seen:
        seen.clear()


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

    __slots__ = ("_factory", "_last_err_ts", "_scanner", "_uuid_mac", "_uuid_meta", "adapter", "running")

    def __init__(self, adapter: BleAdapter, *, scanner_factory: Callable[..., Any] | None = None) -> None:
        self.adapter = adapter
        self._factory = scanner_factory
        self._scanner: Any = None
        self._uuid_mac: dict[str, str] = {}
        self._uuid_meta: dict[str, tuple[str, int, float]] = {}
        self.running = False
        self._last_err_ts = -60.0

    def _process_detect(self, device: Any, adv: Any) -> None:
        svc = adv.service_data or {}
        suuids = getattr(adv, "service_uuids", None) or ()
        if not svc and not suuids:
            return
        addr = str(getattr(device, "address", "") or "")
        mac = try_normalize_mac(addr) if addr else ""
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
        for su in suuids:
            u16 = _service_uuid16(su)
            if u16 in (0x1828, 0x1827) and u16 not in mesh_sdata:
                mesh_sdata[u16] = b""
        if raw_fe95 is None and not bthome_items and not mesh_sdata:
            return
        now = time.monotonic()
        fe95_pdid = int.from_bytes(raw_fe95[2:4], "little") if raw_fe95 is not None and len(raw_fe95) >= 4 else 0
        cached_pdid = 0
        if not mac and addr:
            if (
                raw_fe95 is not None
                and len(raw_fe95) >= 11
                and (int.from_bytes(raw_fe95[0:2], "little") & 0x0010)
            ):
                mac = mac_str_from_le(bytes(raw_fe95[5:11]))
                if len(self._uuid_mac) >= 512:
                    self._uuid_mac.pop(next(iter(self._uuid_mac)))
                self._uuid_mac[addr] = mac
            else:
                meta = self._uuid_meta.get(addr)
                if meta is not None and (now - meta[2]) <= _UUID_META_TTL_S:
                    mac, cached_pdid, _ = meta
                else:
                    mac = self._uuid_mac.get(addr, "")
        if addr and mac and (raw_fe95 is not None or fe95_pdid):
            if len(self._uuid_meta) >= 512:
                self._uuid_meta.pop(next(iter(self._uuid_meta)))
            prev_meta = self._uuid_meta.get(addr)
            eff_pdid = fe95_pdid or (prev_meta[1] if prev_meta else 0)
            self._uuid_meta[addr] = (mac, eff_pdid, now)
        elif addr and mac and not cached_pdid:
            prev_meta = self._uuid_meta.get(addr)
            if prev_meta is not None and (now - prev_meta[2]) <= _UUID_META_TTL_S:
                cached_pdid = prev_meta[1]
        if raw_fe95 is not None:
            self.adapter.ingest_mibeacon(bytes(raw_fe95), rssi_val, fallback_mac=mac, source_node="local")
        for u16, bth_raw in bthome_items:
            self.adapter.ingest_bthome(u16, bth_raw, rssi_val, mac=mac, name=name, source_node="local")
        if mesh_sdata:
            beacons: tuple[bytes, ...] = ()
            if 0x1827 in mesh_sdata and not mesh_sdata[0x1827] and cached_pdid > 0:
                beacons = (b"\x00\x03\x8f" + cached_pdid.to_bytes(2, "big") + b"\x00" * 12,)
            self.adapter.ingest_advertisement(
                Advertisement(
                    mac=mac,
                    rssi=rssi_val,
                    name=name,
                    service_data=mesh_sdata,
                    mesh_beacons=beacons,
                    source_node="local",
                    rx_mono=now,
                ),
                source_node="local",
            )

    def _on_detect(self, device: Any, adv: Any) -> None:
        arp = _macos_autorelease_pool()
        try:
            if callable(arp):
                with arp():
                    self._process_detect(device, adv)
            else:
                self._process_detect(device, adv)
        except Exception:  # a scanner callback must never raise into bleak
            now = time.monotonic()
            if (now - self._last_err_ts) >= 60.0:
                self._last_err_ts = now
                _LOG.exception("bleak callback failed")
        finally:
            if self._scanner is not None:
                _clear_seen_devices(self._scanner)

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
            try:
                await finish_cleanup(scanner.stop())
            finally:
                _clear_seen_devices(scanner)
            raise
        self.running = True

    async def stop(self) -> None:
        scanner, self._scanner = self._scanner, None
        self.running = False
        if scanner is not None:
            try:
                await finish_cleanup(scanner.stop())     # detached: a cancelled wait would leak it
            finally:
                _clear_seen_devices(scanner)


def _extract_relevant_ad(
    raw: bytes | bytearray | memoryview,
    sdata: dict[int, bytes],
    mesh_msgs: list[bytes],
    mesh_bcns: list[bytes],
    name: str,
) -> str:
    """Single-pass LTV scan extracting relevant service data, mesh PDUs, and name."""
    n = len(raw)
    pos = 3 if n >= 3 and raw[0] == 2 and raw[1] == 0x01 else 0
    collect_msgs = not mesh_msgs
    collect_bcns = not mesh_bcns
    while pos < n:
        ln = raw[pos]
        pos += 1
        end = pos + ln
        if ln == 0 or end > n:
            break
        t = raw[pos]
        vpos = pos + 1
        vlen = ln - 1
        pos = end
        if t == 0x01:
            continue
        if t == AD_SERVICE_DATA_16:
            if vlen >= 2:
                u16 = raw[vpos] | (raw[vpos + 1] << 8)
                if u16 in _RELEVANT_UUID16 and u16 not in sdata:
                    sdata[u16] = bytes(raw[vpos + 2:end])
        elif t == AD_MESH_MESSAGE:
            if collect_msgs and vlen >= 14:
                mesh_msgs.append(bytes(raw[vpos:end]))
        elif t == AD_MESH_BEACON:
            if collect_bcns and vlen >= 2:
                mesh_bcns.append(bytes(raw[vpos:end]))
        elif t in (AD_COMPLETE_NAME, AD_SHORT_NAME) and not name and vlen > 0:
            name = bytes(raw[vpos:end]).decode("utf-8", "replace").strip("\x00 ")
    return name


class HaBluetoothSource:
    """Subscribe passive BLE advertisements from Home Assistant's Bluetooth stack."""

    __slots__ = ("_last_err_ts", "_recent_fps", "_unsub", "adapter", "hass")

    def __init__(self, adapter: BleAdapter, hass: Any) -> None:
        self.adapter = adapter
        self.hass = hass
        self._unsub: Callable[[], None] | None = None
        self._recent_fps: dict[tuple[str, str], tuple[Any, float]] = {}
        self._last_err_ts = -60.0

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
            mesh_msgs: list[bytes] = list(raw_msgs) if raw_msgs else []
            mesh_bcns: list[bytes] = list(raw_bcns) if raw_bcns else []
            name = str(getattr(service_info, "name", "") or "")
            raw = getattr(service_info, "raw", None)
            if raw is None:
                raw = getattr(getattr(service_info, "advertisement", None), "raw", None)
            if isinstance(raw, (bytes, bytearray, memoryview)) and raw:
                name = _extract_relevant_ad(raw, sdata, mesh_msgs, mesh_bcns, name)

            mac = str(getattr(service_info, "address", "") or "")
            norm_mac = try_normalize_mac(mac) if mac else ""

            if not sdata and not mesh_msgs and not mesh_bcns:
                has_relevant_uuid = False
                svc_uuids = getattr(service_info, "service_uuids", None)
                if svc_uuids:
                    for u in svc_uuids:
                        if _service_uuid16(u) is not None:
                            has_relevant_uuid = True
                            break
                if not has_relevant_uuid and not self._is_tracked_mac(norm_mac):
                    return

            rssi = getattr(service_info, "rssi", -75)
            rssi_val = rssi if isinstance(rssi, int) and not isinstance(rssi, bool) else -75
            source_node = str(getattr(service_info, "source", "") or "")
            rx_mono = time.monotonic()

            if not sdata:
                s_fp: Any = ()
            elif len(sdata) == 1:
                s_fp = next(iter(sdata.items()))
            else:
                s_fp = frozenset(sdata.items())
            if not mesh_msgs and not mesh_bcns:
                fp: Any = s_fp if isinstance(s_fp, tuple) and len(s_fp) == 2 else (s_fp, (), ())
            else:
                fp = (s_fp, tuple(mesh_msgs) if mesh_msgs else (), tuple(mesh_bcns) if mesh_bcns else ())

            fp_key = (norm_mac, source_node)
            prev_hit = self._recent_fps.get(fp_key)
            if prev_hit is not None and prev_hit[0] == fp and (rx_mono - prev_hit[1]) < 0.1:
                return
            if len(self._recent_fps) >= 32:
                self._recent_fps.pop(next(iter(self._recent_fps)))
            self._recent_fps[fp_key] = (fp, rx_mono)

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
            now = time.monotonic()
            if (now - self._last_err_ts) >= 60.0:
                self._last_err_ts = now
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

        matchers = [
            {"service_data_uuid": FE95_UUID128, "connectable": False},
            *({"service_data_uuid": u, "connectable": False} for u in BTHOME_UUID128_TO_16),
            {"service_data_uuid": MESH_PROXY_UUID128, "connectable": False},
            {"service_data_uuid": MESH_PROV_UUID128, "connectable": False},
            {"service_uuid": MESH_PROXY_UUID128, "connectable": False},
            {"service_uuid": MESH_PROV_UUID128, "connectable": False},
        ]
        for matcher in matchers:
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
                    for k in svc:
                        if _service_uuid16(k) is not None:
                            self._on_service_info(info, None)
                            break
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
                mac = mac_str_from_be(mac_b)
            elif len(raw_fe95) >= 11 and (raw_fe95[0] & 0x10):
                mac = mac_str_from_le(raw_fe95[5:11])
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
