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
import inspect
import logging
import re
import struct
import sys
import time
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from unihome.net.engine import finish_cleanup
from unihome.net.jsonwire import loads, loads_object

from .ad import (
    AD_COMPLETE_NAME,
    AD_MANUFACTURER_DATA,
    AD_MESH_BEACON,
    AD_MESH_MESSAGE,
    AD_SERVICE_DATA_16,
    AD_SHORT_NAME,
    ATC_PVVX_UUID16,
    MFR_SWITCHBOT,
    MFR_XIAOMI,
    QINGPING_UUID16,
    SWITCHBOT_UUID16,
    Advertisement,
    mac_from_int,
    uuid_to_u16,
)
from .bthome import BTHOME_UUID128_TO_16
from .mibeacon import FE95_UUID128, is_fe95_provisioned_raw, mac_str_from_be, mac_str_from_le, normalize_mac, try_normalize_mac

if TYPE_CHECKING:
    from .adapter import BleAdapter
_LOG = logging.getLogger(__name__)
_EID_KEY = re.compile(r"^eid_([0-9a-fA-F]{4})$")
_XHUB_BIN_HDR = struct.Struct("<BBbH")
_UUID_META_TTL_S = 3900.0
_CB_FILTER_UUID_STRS = ("FE95", "FCD2", "181C", "181E", "1828", "1827", "FDCD", "181A", "FD3D")


def _is_xiaomi_mfr_mac(raw: bytes | bytearray | memoryview) -> bool:
    return len(raw) >= 11 and bool(raw[0] & 0x10) and 2 <= ((raw[1] >> 4) & 0x0F) <= 5


def _extract_xiaomi_mfr_mac_pdid(mfr: Any) -> tuple[str, int]:
    raw = mfr.get(MFR_XIAOMI) if isinstance(mfr, dict) else None
    if raw is not None and _is_xiaomi_mfr_mac(raw):
        return mac_str_from_le(bytes(raw[5:11])), int.from_bytes(raw[2:4], "little")
    return "", 0


def _cb_mfr_bytes_relevant(raw_mfr: Any) -> bool:
    if raw_mfr is None:
        return False
    try:
        b = bytes(raw_mfr)
    except Exception:
        return False
    return (len(b) >= 2 and b[0] == 0x69 and b[1] == 0x09) or (
        len(b) >= 13 and b[0] == 0x8F and b[1] == 0x03 and _is_xiaomi_mfr_mac(memoryview(b)[2:])
    )
MESH_PROXY_UUID128 = "00001828-0000-1000-8000-00805f9b34fb"
MESH_PROV_UUID128 = "00001827-0000-1000-8000-00805f9b34fb"
QINGPING_UUID128 = "0000fdcd-0000-1000-8000-00805f9b34fb"
ATC_PVVX_UUID128 = "0000181a-0000-1000-8000-00805f9b34fb"
SWITCHBOT_UUID128 = "0000fd3d-0000-1000-8000-00805f9b34fb"
_RELEVANT_UUID16 = frozenset({
    0xFE95, 0xFCD2, 0x181C, 0x181E, 0x1828, 0x1827,
    QINGPING_UUID16, ATC_PVVX_UUID16, SWITCHBOT_UUID16,
})
_UUID_STR_TO_16: dict[str, int] = {
    **BTHOME_UUID128_TO_16,
    FE95_UUID128: 0xFE95,
    MESH_PROXY_UUID128: 0x1828,
    MESH_PROV_UUID128: 0x1827,
    QINGPING_UUID128: QINGPING_UUID16,
    ATC_PVVX_UUID128: ATC_PVVX_UUID16,
    SWITCHBOT_UUID128: SWITCHBOT_UUID16,
    "fe95": 0xFE95,
    "fcd2": 0xFCD2,
    "181c": 0x181C,
    "181e": 0x181E,
    "1828": 0x1828,
    "1827": 0x1827,
    "fdcd": QINGPING_UUID16,
    "181a": ATC_PVVX_UUID16,
    "fd3d": SWITCHBOT_UUID16,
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
                sd_get = getattr(sd, "objectForKey_", None) if sd else None
                if sd and (sd_get is None or _uuids is None):
                    matched = True
                else:
                    matched = bool(
                        sd_get is not None and _uuids is not None and any(sd_get(u) is not None for u in _uuids)
                    )
                    if not matched and suuids is not None:
                        matched = any("1827" in str(u).upper() or "1828" in str(u).upper() for u in suuids)
                if not matched and not _cb_mfr_bytes_relevant(obj_for_key("kCBAdvDataManufacturerData")):
                    return None
                return _orig(p, a, r)
            if isinstance(a, dict):
                sd = a.get("kCBAdvDataServiceData")
                suuids = a.get("kCBAdvDataServiceUUIDs") or ()
                matched = bool(
                    isinstance(sd, dict)
                    and any(any(t in str(k).upper() for t in _CB_FILTER_UUID_STRS) for k in sd)
                )
                if not matched and suuids:
                    matched = any("1827" in str(u).upper() or "1828" in str(u).upper() for u in suuids)
                if not matched and not _cb_mfr_bytes_relevant(a.get("kCBAdvDataManufacturerData")):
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
def _service_uuid16(key: Any) -> int | None:
    u16 = uuid_to_u16(key)
    if u16 is not None:
        return u16 if u16 in _RELEVANT_UUID16 else None
    ks = str(key).lower().strip()
    hit = _UUID_STR_TO_16.get(ks)
    if hit is not None:
        return hit if hit in _RELEVANT_UUID16 else None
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
def has_native_macos_ble() -> bool:
    """Return True when running on macOS with the compiled ``MacosBleScanner`` kernel."""
    if sys.platform != "darwin":
        return False
    try:
        from unihome.core.native import get_native_core

        core = get_native_core()
        has_fn = getattr(core, "has_macos_ble", None)
        scanner_cls = getattr(core, "MacosBleScanner", None)
        return bool(callable(has_fn) and has_fn() and scanner_cls is not None)
    except Exception:
        return False
class NativeMacosBleSource:
    """Passive macOS CoreBluetooth scanner backed by ``unihome_core.MacosBleScanner``."""

    __slots__ = (
        "_factory",
        "_fd",
        "_last_err_ts",
        "_loop",
        "_scanner",
        "_start_lock",
        "_timeout_ms",
        "adapter",
        "running",
    )

    def __init__(
        self,
        adapter: BleAdapter,
        *,
        timeout_ms: int = 5000,
        scanner_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.adapter = adapter
        self._timeout_ms = max(100, int(timeout_ms))
        self._factory = scanner_factory
        self._scanner: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._fd: int = -1
        self._start_lock = asyncio.Lock()
        self._last_err_ts: float = -60.0
        self.running: bool = False

    def _resolve_factory(self) -> Callable[..., Any]:
        if self._factory is not None:
            return self._factory
        if sys.platform != "darwin":
            raise SourceUnavailable("native macOS BLE scanner is only supported on macOS")
        try:
            from unihome.core.native import get_native_core

            core = get_native_core()
        except Exception as exc:
            raise SourceUnavailable("unihome_core native kernel is unavailable") from exc
        has_fn = getattr(core, "has_macos_ble", None)
        scanner_cls = getattr(core, "MacosBleScanner", None)
        if not (callable(has_fn) and has_fn() and scanner_cls is not None):
            raise SourceUnavailable("MacosBleScanner is unavailable in unihome_core")
        return scanner_cls

    def _ingest_drained(self, batch: Iterable[tuple[Any, ...]]) -> int:
        now = time.monotonic()
        ingested = 0
        for item in batch:
            address, mac_u64, rssi, local_name, service_uuids, service_data, mfr_data, synth_beacons = item
            if isinstance(mac_u64, int) and not isinstance(mac_u64, bool) and mac_u64 != 0:
                mac = mac_from_int(mac_u64)
            else:
                mac = try_normalize_mac(str(address)) if address else ""

            sdata: dict[int, bytes] = {}
            for u16, raw in service_data or ():
                if isinstance(u16, int) and not isinstance(u16, bool):
                    sdata[u16] = raw if type(raw) is bytes else bytes(raw)
                else:
                    parsed_u16 = _service_uuid16(u16)
                    if parsed_u16 is not None:
                        sdata[parsed_u16] = raw if type(raw) is bytes else bytes(raw)

            parsed_suuids = [
                su if (isinstance(su, int) and not isinstance(su, bool)) else _service_uuid16(su)
                for su in (service_uuids or ())
            ]
            has_1828 = (0x1828 in sdata) or (0x1828 in parsed_suuids)
            fe95_prov = is_fe95_provisioned_raw(sdata.get(0xFE95), mac or "00:00:00:00:00:00") is True
            fresh_reg = bool(mac and self.adapter.has_fresh_registered(mac))
            suppress_bare_1827 = has_1828 or fe95_prov or fresh_reg
            for parsed_su in parsed_suuids:
                if parsed_su == 0x1828 and 0x1828 not in sdata:
                    sdata[0x1828] = b""
                elif parsed_su == 0x1827 and 0x1827 not in sdata and not suppress_bare_1827:
                    sdata[0x1827] = b""

            mdata: dict[int, bytes] = {}
            for cid, raw in mfr_data or ():
                if isinstance(cid, int) and not isinstance(cid, bool):
                    mdata[cid] = raw if type(raw) is bytes else bytes(raw)

            beacons = [
                b_raw
                for raw in (synth_beacons or ())
                if raw
                for b_raw in (raw if type(raw) is bytes else bytes(raw),)
                if not (suppress_bare_1827 and b_raw[0] == 0x00)
            ]
            if not sdata and not mdata and not beacons:
                continue

            rssi_val = rssi if (isinstance(rssi, int) and not isinstance(rssi, bool) and rssi != 127) else -75
            mac_int = (
                mac_u64
                if isinstance(mac_u64, int) and not isinstance(mac_u64, bool) and mac_u64 != 0
                else 0
            )
            if mac_int:
                with contextlib.suppress(Exception):
                    from unihome.net.io_hub import get_io_hub

                    hub = get_io_hub()
                    if hub is not None and callable(getattr(hub, "ingest_external_ble", None)):
                        parts = bytearray()
                        for u16, raw_val in sdata.items():
                            item = bytes((len(raw_val) + 3, 0x16, u16 & 0xFF, (u16 >> 8) & 0xFF)) + raw_val
                            if len(item) <= 255:
                                parts.extend(item)
                        for cid, raw_val in mdata.items():
                            item = bytes((len(raw_val) + 3, 0xFF, cid & 0xFF, (cid >> 8) & 0xFF)) + raw_val
                            if len(item) <= 255:
                                parts.extend(item)
                        for bcn in beacons:
                            if len(bcn) + 1 <= 255:
                                parts.extend(bytes((len(bcn) + 1, 0x2B)) + bcn)
                        if parts:
                            hub.ingest_external_ble(1, mac_int, int(rssi_val), bytes(parts))
            adv = Advertisement(
                mac=mac,
                rssi=rssi_val,
                name=str(local_name or ""),
                service_data=sdata,
                manufacturer_data=mdata,
                mesh_beacons=beacons,
                source_node="local",
                rx_mono=now,
            )
            self.adapter.ingest_advertisement(adv, source_node="local")
            ingested += 1
        return ingested

    def _drain(self) -> int:
        scanner = self._scanner
        if scanner is None:
            return 0
        try:
            batch = scanner.drain()
            if not batch:
                return 0
            return self._ingest_drained(batch)
        except Exception:
            now = time.monotonic()
            if (now - self._last_err_ts) >= 60.0:
                self._last_err_ts = now
                _LOG.exception("native macOS BLE drain failed")
            return 0

    def replay_mesh_proxies(self) -> int:
        """Drain any buffered native CoreBluetooth advertisements (including 0x1827/0x1828)."""
        return self._drain()

    def stats(self) -> dict[str, Any]:
        scanner = self._scanner
        if scanner is None or not hasattr(scanner, "stats"):
            return {}
        try:
            return dict(scanner.stats())
        except Exception:
            return {}

    async def start(self) -> None:
        async with self._start_lock:
            if self.running or self._scanner is not None:
                return
            factory = self._resolve_factory()
            init_task = asyncio.create_task(asyncio.to_thread(factory, timeout_ms=self._timeout_ms))
            try:
                scanner = await asyncio.shield(init_task)
            except BaseException:
                def _stop_abandoned(t: asyncio.Task[Any]) -> None:
                    if t.cancelled():
                        return
                    with contextlib.suppress(Exception):
                        abandoned = t.result()
                        if abandoned is not None:
                            abandoned.stop()

                init_task.add_done_callback(_stop_abandoned)
                raise
            try:
                fd = int(scanner.wakeup_fd())
                if fd < 0:
                    raise SourceUnavailable("MacosBleScanner returned invalid wakeup_fd")
                loop = asyncio.get_running_loop()
                loop.add_reader(fd, self._drain)
            except BaseException:
                with contextlib.suppress(Exception):
                    await finish_cleanup(asyncio.to_thread(scanner.stop))
                raise
            self._scanner = scanner
            self._loop = loop
            self._fd = fd
            self.running = True
            self._drain()

    async def stop(self) -> None:
        async with self._start_lock:
            scanner, self._scanner = self._scanner, None
            loop, self._loop = self._loop, None
            fd, self._fd = self._fd, -1
            self.running = False
            if loop is not None and fd >= 0:
                with contextlib.suppress(Exception):
                    loop.remove_reader(fd)
            if scanner is not None:
                try:
                    stop_fn = scanner.stop
                    if inspect.iscoroutinefunction(stop_fn):
                        await finish_cleanup(stop_fn())
                    else:
                        res = await finish_cleanup(asyncio.to_thread(stop_fn))
                        if asyncio.iscoroutine(res):
                            await finish_cleanup(res)
                except Exception:
                    _LOG.debug("native macOS BLE scanner stop failed", exc_info=True)
class BleakSource:
    """Passive scanner. ``scanner_factory`` lets tests inject a fake instead of ``bleak``."""

    __slots__ = (
        "_detect_count",
        "_factory",
        "_last_err_ts",
        "_scanner",
        "_start_lock",
        "_uuid_mac",
        "_uuid_meta",
        "adapter",
        "running",
    )

    def __init__(self, adapter: BleAdapter, *, scanner_factory: Callable[..., Any] | None = None) -> None:
        self.adapter = adapter
        self._factory = scanner_factory
        self._scanner: Any = None
        self._start_lock = asyncio.Lock()
        self._uuid_mac: dict[str, str] = {}
        self._uuid_meta: dict[str, tuple[Any, ...]] = {}
        self.running = False
        self._last_err_ts = -60.0
        self._detect_count = 0

    def _process_detect(self, device: Any, adv: Any) -> None:
        svc = adv.service_data or {}
        suuids = getattr(adv, "service_uuids", None) or ()
        mfr = getattr(adv, "manufacturer_data", None) or {}
        mfr_mac, mfr_pdid = _extract_xiaomi_mfr_mac_pdid(mfr)
        if not svc and not suuids and MFR_SWITCHBOT not in mfr and not mfr_mac:
            return
        addr = str(getattr(device, "address", "") or "")
        mac = try_normalize_mac(addr) if addr else ""
        rssi = getattr(adv, "rssi", None)
        rssi_val = rssi if isinstance(rssi, int) and not isinstance(rssi, bool) else -75
        name = str(getattr(adv, "local_name", "") or getattr(device, "name", "") or "")
        raw_fe95 = svc.get(FE95_UUID128)
        bthome_items: list[tuple[int, bytes]] = []
        mesh_sdata: dict[int, bytes] = {}
        passive_sdata: dict[int, bytes] = {}
        passive_mdata: dict[int, bytes] = {MFR_SWITCHBOT: bytes(mfr[MFR_SWITCHBOT])} if MFR_SWITCHBOT in mfr else {}
        for k, v in svc.items():
            u16 = _service_uuid16(k)
            if u16 is None:
                continue
            if u16 == 0xFE95:
                if raw_fe95 is None:
                    raw_fe95 = v
            elif u16 in (0x1828, 0x1827):
                mesh_sdata[u16] = bytes(v)
            elif u16 in (QINGPING_UUID16, ATC_PVVX_UUID16, SWITCHBOT_UUID16):
                passive_sdata[u16] = bytes(v)
            else:
                bthome_items.append((u16, bytes(v)))
        parsed_suuids = [_service_uuid16(su) for su in suuids]
        for u16 in parsed_suuids:
            if u16 == 0x1828 and 0x1828 not in mesh_sdata:
                mesh_sdata[0x1828] = b""
        has_bare_1827 = (0x1827 in parsed_suuids) and (0x1827 not in mesh_sdata)
        if (
            raw_fe95 is None
            and not mfr_mac
            and not bthome_items
            and not mesh_sdata
            and not has_bare_1827
            and not passive_sdata
            and not passive_mdata
        ):
            return
        now = time.monotonic()
        prev_meta = self._uuid_meta.get(addr) if addr else None
        meta_fresh = prev_meta is not None and (now - float(prev_meta[2])) <= _UUID_META_TTL_S
        cached_pdid = int(prev_meta[1]) if meta_fresh else 0
        prev_prov = bool(prev_meta[3]) if (meta_fresh and len(prev_meta) >= 4) else False
        if not mac and addr:
            learned_mac = ""
            if (
                raw_fe95 is not None
                and len(raw_fe95) >= 11
                and (int.from_bytes(raw_fe95[0:2], "little") & 0x0010)
            ):
                learned_mac = mac_str_from_le(bytes(raw_fe95[5:11]))
            elif mfr_mac:
                learned_mac = mfr_mac
            if learned_mac:
                mac = learned_mac
                if len(self._uuid_mac) >= 512 and addr not in self._uuid_mac:
                    self._uuid_mac.pop(next(iter(self._uuid_mac)))
                self._uuid_mac[addr] = mac
            elif meta_fresh:
                mac = str(prev_meta[0])
            else:
                mac = self._uuid_mac.get(addr, "")
        fe95_pdid = (
            int.from_bytes(raw_fe95[2:4], "little") if raw_fe95 is not None and len(raw_fe95) >= 4 else 0
        ) or mfr_pdid
        fe95_hint = is_fe95_provisioned_raw(raw_fe95, mac or "00:00:00:00:00:00") if raw_fe95 is not None else None
        has_nonempty_1827 = bool(0x1827 in mesh_sdata and mesh_sdata[0x1827])
        has_1828 = 0x1828 in mesh_sdata
        if has_1828 or fe95_hint is True:
            eff_prov = True
        elif fe95_hint is False or has_nonempty_1827:
            eff_prov = False
        else:
            eff_prov = prev_prov or bool(mac and self.adapter.has_fresh_registered(mac))
        if has_bare_1827 and not eff_prov:
            mesh_sdata[0x1827] = b""
        eff_pdid = fe95_pdid or cached_pdid
        if addr and mac and (raw_fe95 is not None or fe95_pdid or has_1828 or fe95_hint is not None):
            if len(self._uuid_meta) >= 512 and addr not in self._uuid_meta:
                self._uuid_meta.pop(next(iter(self._uuid_meta)))
            self._uuid_meta[addr] = (mac, eff_pdid, now, eff_prov)
        if raw_fe95 is not None:
            self.adapter.ingest_mibeacon(bytes(raw_fe95), rssi_val, fallback_mac=mac, source_node="local")
        elif mfr_mac:
            is_known = getattr(self.adapter, "is_known_mac", None)
            if callable(is_known) and is_known(mfr_mac):
                self.adapter.ingest_mibeacon(bytes(mfr[MFR_XIAOMI]), rssi_val, fallback_mac=mac, source_node="local")
        for u16, bth_raw in bthome_items:
            self.adapter.ingest_bthome(u16, bth_raw, rssi_val, mac=mac, name=name, source_node="local")
        if mesh_sdata or passive_sdata or passive_mdata:
            beacons: tuple[bytes, ...] = ()
            if not eff_prov and 0x1827 in mesh_sdata and not mesh_sdata[0x1827] and eff_pdid > 0:
                beacons = (b"\x00\x03\x8f" + eff_pdid.to_bytes(2, "big") + b"\x00" * 12,)
            combined_sdata = {**mesh_sdata, **passive_sdata}
            self.adapter.ingest_advertisement(
                Advertisement(
                    mac=mac,
                    rssi=rssi_val,
                    name=name,
                    service_data=combined_sdata,
                    manufacturer_data=passive_mdata,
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
                self._detect_count += 1
                seen = getattr(getattr(self._scanner, "_backend", None), "seen_devices", None)
                if self._detect_count >= 100 or (isinstance(seen, dict) and len(seen) > 64):
                    self._detect_count = 0
                    _clear_seen_devices(self._scanner)

    async def start(self) -> None:
        async with self._start_lock:
            if self.running or self._scanner is not None:
                return
            if self._factory is None:
                try:
                    from bleak import BleakScanner
                except Exception as exc:
                    raise SourceUnavailable("bleak is not installed") from exc
                self._factory = BleakScanner
            def _is_passive_scan_error(exc: Exception) -> bool:
                if isinstance(exc, TypeError):
                    return True
                msg = str(exc).lower()
                return "passive" in msg or "or_pattern" in msg or "bluez" in msg

            used_passive = False
            try:
                scanner = self._factory(detection_callback=self._on_detect, scanning_mode="passive")
                used_passive = True
            except Exception as exc:
                if _is_passive_scan_error(exc):
                    scanner = self._factory(detection_callback=self._on_detect)
                else:
                    raise
            self._scanner = scanner
            try:
                _install_macos_autorelease_loop(asyncio.get_running_loop())
                try:
                    async with asyncio.timeout(10.0):
                        await scanner.start()
                except Exception as exc:
                    if used_passive and _is_passive_scan_error(exc):
                        with contextlib.suppress(BaseException):
                            await finish_cleanup(scanner.stop())
                        _clear_seen_devices(scanner)
                        scanner = self._factory(detection_callback=self._on_detect)
                        self._scanner = scanner
                        async with asyncio.timeout(10.0):
                            await scanner.start()
                    else:
                        raise
                _install_cb_service_data_filter(scanner)
            except BaseException:
                self._scanner = None
                try:
                    with contextlib.suppress(Exception):
                        await finish_cleanup(scanner.stop())
                finally:
                    _clear_seen_devices(scanner)
                raise
            self.running = True

    async def stop(self) -> None:
        async with self._start_lock:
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
    mdata: dict[int, bytes] | None = None,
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
        elif t == AD_MANUFACTURER_DATA:
            if mdata is not None and vlen >= 2:
                cid = raw[vpos] | (raw[vpos + 1] << 8)
                if cid not in mdata and (
                    cid == MFR_SWITCHBOT or (cid == MFR_XIAOMI and _is_xiaomi_mfr_mac(raw[vpos + 2:end]))
                ):
                    mdata[cid] = bytes(raw[vpos + 2:end])
        elif t == AD_MESH_MESSAGE:
            if collect_msgs and vlen >= 14:
                mesh_msgs.append(bytes(raw[vpos:end]))
        elif t == AD_MESH_BEACON:
            if collect_bcns and vlen >= 2:
                mesh_bcns.append(bytes(raw[vpos:end]))
        elif t in (AD_COMPLETE_NAME, AD_SHORT_NAME) and not name and vlen > 0:
            name = bytes(raw[vpos:end]).decode("utf-8", "replace").strip("\x00 ")
    return name


def _extract_ha_address_type(service_info: Any) -> int:
    raw = getattr(service_info, "address_type", None)
    if raw is None:
        dev = getattr(service_info, "device", None)
        details = getattr(dev, "details", None)
        if isinstance(details, dict):
            raw = details.get("address_type")
    if isinstance(raw, bool):
        return 0
    if isinstance(raw, int):
        return raw if raw in (0, 1) else 0
    if isinstance(raw, str):
        s = raw.strip().lower()
        if s in ("random", "1"):
            return 1
        if s in ("public", "0"):
            return 0
    return 0


def _ha_info_has_mesh_proxy(service_info: Any) -> bool:
    svc = getattr(service_info, "service_data", None) or {}
    for k in svc:
        if _service_uuid16(k) in (0x1828, 0x1827):
            return True
    suuids = getattr(service_info, "service_uuids", None) or ()
    for u in suuids:
        if _service_uuid16(u) in (0x1828, 0x1827):
            return True
    return False


def _ha_bluetooth_available(hass: Any) -> bool:
    comps = getattr(getattr(hass, "config", None), "components", None)
    if comps:
        return "bluetooth" in comps or "homeassistant.components.bluetooth" in sys.modules
    return True


class HaBluetoothSource:
    """Subscribe passive BLE advertisements from Home Assistant's Bluetooth stack."""

    __slots__ = ("_addr_unsubs", "_last_err_ts", "_nodes_unsub", "_recent_fps", "_unsub", "adapter", "hass")

    def __init__(self, adapter: BleAdapter, hass: Any) -> None:
        self.adapter = adapter
        self.hass = hass
        self._unsub: Callable[[], None] | None = None
        self._nodes_unsub: Callable[[], None] | None = None
        self._addr_unsubs: dict[str, Callable[[], None]] = {}
        self._recent_fps: dict[tuple[str, str], tuple[Any, float]] = {}
        self._last_err_ts = -60.0

    def _sync_mesh_addresses(self, macs: Iterable[str] | None = None) -> None:
        """Subscribe per-MAC HA advertisement callbacks so raw ``0x2A`` Mesh frames bypass UUID filters."""
        if self.hass is None or self._unsub is None or not _ha_bluetooth_available(self.hass):
            return
        try:
            from homeassistant.components import bluetooth  # type: ignore[import-not-found]
        except Exception:
            return
        reg_adv = getattr(bluetooth, "async_register_advertisement_callback", None)
        if not callable(reg_adv):
            return
        if macs is None:
            mesh_macs_fn = getattr(self.adapter, "mesh_macs", None)
            raw_macs = mesh_macs_fn() if callable(mesh_macs_fn) else ()
        else:
            raw_macs = macs
        target: set[str] = set()
        for raw in raw_macs:
            nmac = try_normalize_mac(raw) if raw else ""
            if nmac:
                target.add(nmac.upper())
        for old_mac in [m for m in self._addr_unsubs if m not in target]:
            unsub = self._addr_unsubs.pop(old_mac, None)
            if callable(unsub):
                with contextlib.suppress(Exception):
                    unsub()
        for mac in sorted(target):
            if mac in self._addr_unsubs:
                continue
            try:
                self._addr_unsubs[mac] = reg_adv(self.hass, self._on_service_info, mac)
            except Exception as err:
                _LOG.debug("HA bluetooth address register %s skipped: %s", mac, err)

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

    def _on_service_info(
        self,
        service_info: Any,
        _change: Any = None,
        *,
        bypass_dedup: bool = False,
    ) -> None:
        try:
            svc = getattr(service_info, "service_data", None) or {}
            sdata: dict[int, bytes] = {}
            for k, v in svc.items():
                u16 = _service_uuid16(k)
                if u16 is not None:
                    sdata[u16] = bytes(v)
            mfr = getattr(service_info, "manufacturer_data", None) or {}
            mdata: dict[int, bytes] = {}
            if MFR_SWITCHBOT in mfr:
                mdata[MFR_SWITCHBOT] = bytes(mfr[MFR_SWITCHBOT])
            if MFR_XIAOMI in mfr and _is_xiaomi_mfr_mac(mfr[MFR_XIAOMI]):
                mdata[MFR_XIAOMI] = bytes(mfr[MFR_XIAOMI])
            raw_msgs = getattr(service_info, "mesh_messages", None)
            raw_bcns = getattr(service_info, "mesh_beacons", None)
            mesh_msgs: list[bytes] = list(raw_msgs) if raw_msgs else []
            mesh_bcns: list[bytes] = list(raw_bcns) if raw_bcns else []
            name = str(getattr(service_info, "name", "") or "")
            raw = getattr(service_info, "raw", None)
            if raw is None:
                raw = getattr(getattr(service_info, "advertisement", None), "raw", None)
            if isinstance(raw, (bytes, bytearray, memoryview)) and raw:
                name = _extract_relevant_ad(raw, sdata, mesh_msgs, mesh_bcns, name, mdata)

            mac = str(getattr(service_info, "address", "") or "")
            norm_mac = try_normalize_mac(mac) if mac else ""
            if not norm_mac and MFR_XIAOMI in mdata:
                norm_mac = mac_str_from_le(mdata[MFR_XIAOMI][5:11])

            if not sdata and not mdata and not mesh_msgs and not mesh_bcns:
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
            m_fp: Any = (mdata.get(MFR_SWITCHBOT, b""), mdata.get(MFR_XIAOMI, b"")) if mdata else ()
            if not mesh_msgs and not mesh_bcns and not m_fp:
                fp: Any = s_fp if isinstance(s_fp, tuple) and len(s_fp) == 2 else (s_fp, (), ())
            else:
                fp = (s_fp, tuple(mesh_msgs) if mesh_msgs else (), tuple(mesh_bcns) if mesh_bcns else (), m_fp)

            fp_key = (norm_mac, source_node)
            prev_hit = self._recent_fps.get(fp_key)
            if (
                not bypass_dedup
                and prev_hit is not None
                and prev_hit[0] == fp
                and (rx_mono - prev_hit[1]) < 0.1
            ):
                return
            if fp_key in self._recent_fps:
                del self._recent_fps[fp_key]
            elif len(self._recent_fps) >= 512:
                self._recent_fps.pop(next(iter(self._recent_fps)))
            self._recent_fps[fp_key] = (fp, rx_mono)

            addr_type = _extract_ha_address_type(service_info)
            adv = Advertisement(
                mac=norm_mac,
                rssi=rssi_val,
                address_type=addr_type,
                name=name,
                service_data=sdata,
                manufacturer_data=mdata,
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
        if not _ha_bluetooth_available(self.hass):
            return False
        try:
            from homeassistant.components import bluetooth  # type: ignore[import-not-found]
        except Exception:
            return False
        unsubs: list[Callable[[], None]] = []

        matchers = [
            {"service_data_uuid": FE95_UUID128, "connectable": False},
            *({"service_data_uuid": u, "connectable": False} for u in BTHOME_UUID128_TO_16),
            {"service_data_uuid": QINGPING_UUID128, "connectable": False},
            {"service_data_uuid": ATC_PVVX_UUID128, "connectable": False},
            {"service_data_uuid": SWITCHBOT_UUID128, "connectable": False},
            {"manufacturer_id": MFR_SWITCHBOT, "connectable": False},
            {"manufacturer_id": MFR_XIAOMI, "connectable": False},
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
        add_nodes_l = getattr(self.adapter, "add_mesh_nodes_listener", None)
        if callable(add_nodes_l):
            self._nodes_unsub = add_nodes_l(self._sync_mesh_addresses)
        self._sync_mesh_addresses()

        self.replay_mesh_proxies()
        discovered_fn = getattr(bluetooth, "async_discovered_service_info", None)
        if callable(discovered_fn):
            try:
                for info in discovered_fn(self.hass, connectable=False) or ():
                    if _ha_info_has_mesh_proxy(info):
                        continue
                    svc = getattr(info, "service_data", None) or {}
                    mfr = getattr(info, "manufacturer_data", None) or {}
                    if (
                        MFR_SWITCHBOT in mfr
                        or (MFR_XIAOMI in mfr and _is_xiaomi_mfr_mac(mfr[MFR_XIAOMI]))
                        or any(_service_uuid16(k) is not None for k in svc)
                    ):
                        self._on_service_info(info, None)
            except Exception as err:
                _LOG.debug("HA bluetooth initial replay skipped: %s", err)
        return True

    def replay_mesh_proxies(self) -> int:
        """Re-ingest currently cached 0x1828/0x1827 advertisements from HA Bluetooth."""
        if self.hass is None or not _ha_bluetooth_available(self.hass):
            return 0
        try:
            from homeassistant.components import bluetooth
        except Exception:
            return 0
        discovered_fn = getattr(bluetooth, "async_discovered_service_info", None)
        if not callable(discovered_fn):
            return 0
        replayed = 0
        try:
            for info in discovered_fn(self.hass, connectable=False) or ():
                if _ha_info_has_mesh_proxy(info):
                    self._on_service_info(info, None, bypass_dedup=True)
                    replayed += 1
        except Exception as err:
            _LOG.debug("HA bluetooth mesh proxy replay skipped: %s", err)
        return replayed

    def stop(self) -> None:
        nodes_unsub, self._nodes_unsub = self._nodes_unsub, None
        if callable(nodes_unsub):
            with contextlib.suppress(Exception):
                nodes_unsub()
        for mac in list(self._addr_unsubs):
            u = self._addr_unsubs.pop(mac, None)
            if callable(u):
                with contextlib.suppress(Exception):
                    u()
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
        raw_r = doc.get("r", -75)
        if isinstance(raw_r, bool):
            return None
        rssi = int(raw_r)
    except (ValueError, KeyError, TypeError, OverflowError):   # OverflowError: "r": Infinity
        return None
    return Advertisement(mac=mac, rssi=rssi, service_data={0xFE95: raw})
