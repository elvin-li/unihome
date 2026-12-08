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

import contextlib
import hashlib
import logging
import re
import sys
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from unihome.net.engine import finish_cleanup
from unihome.net.jsonwire import loads, loads_object

from .ad import Advertisement, parse_ad_structures
from .bthome import BTHOME_UUID128_TO_16
from .mibeacon import FE95_UUID128, is_mac, normalize_mac

if TYPE_CHECKING:
    from .adapter import BleAdapter

_LOG = logging.getLogger(__name__)
_EID_KEY = re.compile(r"^eid_([0-9a-fA-F]{4})$")


class SourceUnavailable(RuntimeError):
    """The optional dependency for this source is not installed."""


_CB_ARP_CHECKED = False
_CB_ARP_FN: Any = None


def _macos_autorelease_pool() -> Any:
    """Return ``objc.autorelease_pool`` on macOS to release CoreBluetooth Cocoa objects promptly."""
    global _CB_ARP_CHECKED, _CB_ARP_FN
    if sys.platform != "darwin":
        return None
    if not _CB_ARP_CHECKED:
        _CB_ARP_CHECKED = True
        try:
            import objc  # type: ignore[import-not-found]

            _CB_ARP_FN = getattr(objc, "autorelease_pool", None)
        except Exception:
            _CB_ARP_FN = None
    return _CB_ARP_FN


def has_bleak() -> bool:
    try:
        import bleak  # noqa: F401
    except Exception:
        return False
    return True


class BleakSource:
    """Passive scanner. ``scanner_factory`` lets tests inject a fake instead of ``bleak``."""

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
                svc = adv.service_data or {}
                addr = str(getattr(device, "address", "") or "")
                mac = addr if is_mac(addr) else ""
                rssi = getattr(adv, "rssi", None)
                rssi_val = rssi if isinstance(rssi, int) else -75
                raw = svc.get(FE95_UUID128)
                if raw is None:
                    for k, v in svc.items():
                        if "fe95" in str(k).lower():
                            raw = v
                            break
                if raw is not None:
                    self.adapter.ingest_mibeacon(bytes(raw), rssi_val, fallback_mac=mac)
                name = str(getattr(adv, "local_name", "") or getattr(device, "name", "") or "")
                for k, v in svc.items():
                    u16 = BTHOME_UUID128_TO_16.get(str(k).lower())
                    if u16 is None and isinstance(k, int) and k in BTHOME_UUID128_TO_16.values():
                        u16 = k
                    if u16 is not None:
                        self.adapter.ingest_bthome(u16, bytes(v), rssi_val, mac=mac, name=name)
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
            await scanner.start()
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

    def __init__(self, adapter: BleAdapter, hass: Any) -> None:
        self.adapter = adapter
        self.hass = hass
        self._unsub: Callable[[], None] | None = None

    @property
    def active(self) -> bool:
        return self._unsub is not None

    def start(self) -> bool:
        """Register passive callback for MiBeacon + BTHome frames; returns True if active."""
        if self._unsub is not None or self.hass is None:
            return self._unsub is not None
        try:
            from homeassistant.components import bluetooth  # type: ignore[import-not-found]
        except Exception:
            return False
        unsubs: list[Callable[[], None]] = []

        def _cb(service_info: Any, _change: Any) -> None:
            try:
                svc = getattr(service_info, "service_data", None) or {}
                mac = str(getattr(service_info, "address", "") or "")
                rssi = getattr(service_info, "rssi", -75)
                rssi_val = rssi if isinstance(rssi, int) and not isinstance(rssi, bool) else -75
                name = str(getattr(service_info, "name", "") or "")
                source_node = str(getattr(service_info, "source", "") or "")
                rx_mono = time.monotonic()
                norm_mac = mac.upper() if is_mac(mac) else ""
                sdata: dict[int, bytes] = {}
                for k, v in svc.items():
                    ks = str(k).lower()
                    if k == 0xFE95 or "fe95" in ks:
                        sdata[0xFE95] = bytes(v)
                    elif k == 0x1828 or "00001828-" in ks:
                        sdata[0x1828] = bytes(v)
                    else:
                        u16 = BTHOME_UUID128_TO_16.get(ks)
                        if u16 is not None:
                            sdata[u16] = bytes(v)
                mesh_msgs: list[bytes] = list(getattr(service_info, "mesh_messages", ()) or ())
                mesh_bcns: list[bytes] = list(getattr(service_info, "mesh_beacons", ()) or ())
                raw = getattr(service_info, "raw", None)
                if raw is None:
                    raw = getattr(getattr(service_info, "advertisement", None), "raw", None)
                if isinstance(raw, (bytes, bytearray, memoryview)) and raw:
                    parsed = parse_ad_structures(
                        norm_mac, rssi_val, bytes(raw), source_node=source_node, rx_mono=rx_mono
                    )
                    for uk, uv in parsed.service_data.items():
                        sdata.setdefault(uk, uv)
                    if not mesh_msgs:
                        mesh_msgs = parsed.mesh_messages
                    if not mesh_bcns:
                        mesh_bcns = parsed.mesh_beacons
                    if not name:
                        name = parsed.name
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

        for matcher in (
            *({"service_data_uuid": u} for u in (FE95_UUID128, *BTHOME_UUID128_TO_16)),
            {"service_data_uuid": "00001828-0000-1000-8000-00805f9b34fb"},
            {"connectable": False},
        ):
            try:
                unsubs.append(
                    bluetooth.async_register_callback(
                        self.hass,
                        _cb,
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
                    if any(
                        k == 0xFE95 or "fe95" in str(k).lower() or str(k).lower() in BTHOME_UUID128_TO_16
                        for k in svc
                    ):
                        _cb(info, None)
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


def parse_xiaomihub_datagram(data: bytes | str) -> Advertisement | None:
    """Parse the scanner JSON ``{"m": mac, "p": product_id, "r": rssi, "d": fe95_hex}``."""
    try:
        doc = loads(data if isinstance(data, str) else data.decode("utf-8"))
        mac = normalize_mac(str(doc["m"]))
        raw = bytes.fromhex(str(doc["d"]))
        rssi = int(doc.get("r", -75))
    except (ValueError, KeyError, TypeError, OverflowError):   # OverflowError: "r": Infinity
        return None
    return Advertisement(mac=mac, rssi=rssi, service_data={0xFE95: raw})
