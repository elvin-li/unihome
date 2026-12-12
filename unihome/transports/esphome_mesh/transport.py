"""UniHome Transport implementation for ESPHome Bluetooth Mesh (GATT Proxy + 0x2A ADV + passive RX)."""
from __future__ import annotations

import asyncio
import collections
import contextlib
import math
import struct
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from unihome.ble import mesh as meshmod
from unihome.ble.adapter import BleAdapter, MeshNode
from unihome.ble.mibeacon import normalize_mac
from unihome.core.bus import AVAILABILITY, DEVICES, PROP, AvailEvent, DevicesEvent, EventBus
from unihome.core.types import (
    ActionCall,
    DeviceInfo,
    PropKey,
    PropValue,
    TransportKind,
)
from unihome.transports._common import mark_connected, mark_error
from unihome.transports.base import DeviceOffline, NotSupported, Transport, TransportError

from .pool import ActiveGattSession, EspHomeProxyPool, ProxyConfig, proxy_seeds_within_epsilon
from .state import MeshDeviceSpec, MeshRule, MeshStateStore, normalize_single_light_sig_rules

DEFAULT_ACK_TIMEOUT_S = 3.0
_ST_HB_LE = struct.Struct("<HB")
_ST_HhB_LE = struct.Struct("<HhB")
_ST_HHhB_LE = struct.Struct("<HHhB")
_LIGHT_SET_NOTIFY = {1: "8204", 2: "824E", 3: "8266", 4: "8278"}


def _pct_to_lightness(pct: int) -> int:
    val = max(0, min(100, int(pct)))
    return 0 if val == 0 else max(1, min(65535, round(val * 65535 / 100)))


def _resolve_rule_target(
    dev: MeshDeviceSpec,
    siid: int,
    piid: int,
    *,
    for_set: bool = False,
) -> tuple[int, str, str, bool]:
    is_grp = meshmod.is_group_address(dev.pri_address)
    is_curtain = dev.category in ("curtain", "cover")
    is_climate = dev.category == "climate"
    rule = dev.learned_rules.get((siid, piid))
    notify = rule.notify.upper() if rule is not None else "C5"
    fmt = rule.fmt if rule is not None else dev.formats.get((siid, piid), "")
    idx = rule.index if rule is not None else 0

    if is_curtain:
        notify, idx = "C5", 0
        if not fmt:
            fmt = "uint8"
    elif is_climate:
        notify, idx = "C5", 0
    elif rule is None and dev.proto in ("auto", "sig"):
        if dev.category in ("switch", "plug") and piid == 1 and 2 <= siid < 2 + max(1, dev.ele_num):
            notify, idx = "8204", 0 if is_grp else (siid - 2)
        elif for_set and dev.category in ("light", "dimmer", "cct_light", "rgb_light") and siid == 2:
            notify = _LIGHT_SET_NOTIFY.get(piid, notify)
    if dev.proto == "miot":
        notify, idx = "C5", 0

    dst = dev.pri_address if is_grp else (dev.pri_address + idx)
    return dst, notify, fmt, is_grp


def _encode_set_access(
    dev: MeshDeviceSpec,
    siid: int,
    piid: int,
    value: Any,
    tid: int,
) -> tuple[int, bytes, str]:
    """Encode a property write into ``(dst_unicast_or_group, access_bytes, notify_tag)``."""
    dst, notify, fmt, is_grp = _resolve_rule_target(dev, siid, piid, for_set=True)
    t = tid & 0xFF
    if notify == "8204":
        op = meshmod.OP_ONOFF_SET_UNACK if is_grp else meshmod.OP_ONOFF_SET
        return dst, op + bytes([1 if bool(value) else 0, t]), "8204"
    if notify == "824E":
        op = meshmod.OP_LIGHTNESS_SET_UNACK if is_grp else meshmod.OP_LIGHTNESS_SET
        raw_bri = int(value)
        lightness_u16 = max(0, min(65535, raw_bri)) if (fmt == "uint16" and raw_bri > 100) else _pct_to_lightness(raw_bri)
        return dst, op + meshmod._U16_LE.pack(lightness_u16) + bytes([t]), "824E"
    if notify in ("8266", "8260"):
        kelvin = max(800, min(20000, int(value)))
        op = meshmod.OP_CTL_TEMP_SET_UNACK if is_grp else meshmod.OP_CTL_TEMP_SET
        return dst, op + meshmod._HH_LE.pack(kelvin, 0) + bytes([t]), notify
    if notify == "8278":
        if isinstance(value, (tuple, list)) and len(value) >= 3:
            hue16, sat16, light16 = meshmod.rgb_to_hsl16(int(value[0]), int(value[1]), int(value[2]))
        else:
            hue16, sat16, light16 = meshmod.rgb24_to_hsl16(int(value))
        return dst, meshmod.encode_hsl_set(light16, hue16, sat16, t, ack=not is_grp), "8278"

    if not fmt:
        if isinstance(value, bool):
            fmt = "bool"
        elif isinstance(value, float):
            fmt = "float"
        elif isinstance(value, int):
            fmt = "uint8" if 0 <= value <= 255 else ("uint16" if 0 <= value <= 65535 else "uint32")
        else:
            fmt = "string"
    val_bytes, miot_type = meshmod.encode_miot_typed_value(fmt, value)
    return dst, meshmod.encode_miot_set(siid, piid, val_bytes, ack=not is_grp, tid=t, miot_type=miot_type), "C5"


def _encode_get_access(dev: MeshDeviceSpec, siid: int, piid: int) -> tuple[int, bytes]:
    dst, notify, _fmt, _is_grp = _resolve_rule_target(dev, siid, piid, for_set=False)
    if notify == "8204":
        return dst, meshmod.OP_ONOFF_GET
    if notify == "824E":
        return dst, meshmod.OP_LIGHTNESS_GET
    if notify == "8266":
        return dst, meshmod.OP_CTL_TEMP_GET
    if notify == "8260":
        return dst, meshmod.OP_CTL_GET
    if notify == "8278":
        return dst, meshmod.OP_LIGHT_HSL_GET
    return dst, meshmod.encode_miot_get(siid, piid)


def _parse_key16(val: Any) -> bytes | None:
    if isinstance(val, (bytes, bytearray)):
        b = bytes(val)
        return b if len(b) == 16 else None
    if isinstance(val, str):
        s = val.strip()
        if len(s) == 32:
            with contextlib.suppress(ValueError):
                b = bytes.fromhex(s)
                return b if len(b) == 16 else None
    return None


def _infer_mesh_category(model: str, current: str = "") -> str:
    m = model.lower()
    if any(tok in m for tok in ("light", "bulb", "lamp", "ceiling")):
        return "light"
    if any(tok in m for tok in ("curtain", "cover", "blind")):
        return "curtain"
    if any(tok in m for tok in ("aircondition", "thermostat", "heater", "climate")):
        return "climate"
    if "plug" in m or "outlet" in m:
        return "plug"
    return current or "switch"


class _PendingMeshVerify:
    __slots__ = (
        "category",
        "did",
        "event",
        "last_reported",
        "matched",
        "piid",
        "received_any",
        "siid",
        "target",
        "task",
    )

    def __init__(
        self,
        *,
        did: str,
        siid: int,
        piid: int,
        target: Any,
        category: str,
    ) -> None:
        self.did = did
        self.siid = siid
        self.piid = piid
        self.target = target
        self.category = category
        self.event = asyncio.Event()
        self.matched = False
        self.received_any = False
        self.last_reported: Any = None
        self.task: asyncio.Task[None] | None = None


class EspHomeMeshTransport(Transport):
    """BLE Mesh 2.0 / 1.0 transport backed by ESPHome Bluetooth proxies."""

    kind: TransportKind = TransportKind.ESPHOME_MESH

    def __init__(
        self,
        bus: EventBus,
        state: MeshStateStore,
        *,
        adapter: BleAdapter | None = None,
        proxies: list[ProxyConfig] | None = None,
        esphome_manager: Any | None = None,
        external_gatt_active: Callable[[], bool] | None = None,
        ack_timeout_s: float = DEFAULT_ACK_TIMEOUT_S,
        client_factory: Callable[[ProxyConfig], Any] | None = None,
        key_provider: Any | None = None,
        command_verify: bool = True,
        command_retries: int = 2,
        verify_wait_s: float = 0.85,
        verify_get_wait_s: float = 1.2,
    ) -> None:
        super().__init__(bus)
        self.state = state
        self.adapter = adapter or BleAdapter(bus)
        self.ack_timeout_s = max(0.05, float(ack_timeout_s))
        self._key_provider = key_provider
        self.command_verify = bool(command_verify)
        self.command_retries = max(0, min(3, int(command_retries)))
        self._verify_wait_s = max(0.05, float(verify_wait_s))
        self._verify_get_wait_s = max(0.05, float(verify_get_wait_s))
        self._pending_cmd_verify: dict[tuple[str, int, int], _PendingMeshVerify] = {}
        self._cmd_verify_tasks: set[asyncio.Task[None]] = set()
        self._cmd_verify_stats: dict[str, int] = {
            "confirmed": 0,
            "retries": 0,
            "recovered": 0,
            "queries": 0,
            "mismatches": 0,
            "unacked": 0,
        }
        self._heard_dids: set[str] = set()
        self._unreachable_dids: set[str] = set()
        self._reset_dids: set[str] = set()
        self._last_tx_meta: collections.OrderedDict[str, tuple[float, str]] = collections.OrderedDict()
        self.avg_ack_ms: float | None = None
        self._write_locks: dict[str, asyncio.Lock] = {}
        self._stopped = False
        self.decoder: meshmod.MeshDecoder | None = None
        self.correlator = meshmod.TxCorrelator()
        self.pool = EspHomeProxyPool(
            self.adapter,
            self.state,
            decoder=self.decoder,
            correlator=self.correlator,
            external_gatt_active=external_gatt_active,
            source=self.kind,
            client_factory=client_factory,
            on_gatt_connected=self._on_gatt_connected,
            on_gatt_disconnected=self._on_gatt_disconnected,
        )
        self.mesh_pool = self.pool
        if self.state.keys_ready:
            self.state.ensure_rpl_isolation()
            self.decoder = self._build_decoder()
            self.pool.decoder = self.decoder
        if self.state.proxy_health_seeds:
            self.pool.import_health_seeds(self.state.proxy_health_seeds)
        if proxies:
            self.pool.set_proxies(proxies)
        self._esphome_manager = esphome_manager
        self._mgr_detach: Callable[[], None] | None = None
        self._sync_mesh_to_adapter()
        self._unsub_mesh_learn = self.adapter.add_mesh_listener(self._learn_from_message)

    def is_device_confirmed_online(self, did: str) -> bool:
        return did in self._heard_dids and did not in self._unreachable_dids and did not in self._reset_dids

    def _mark_device_heard(self, did: str) -> None:
        self._heard_dids.add(did)
        self._unreachable_dids.discard(did)
        self._reset_dids.discard(did)

    def mark_device_unreachable(self, did: str, *, emit: bool = False) -> None:
        if did and (emit or did not in self._heard_dids):
            self._heard_dids.discard(did)
            self._unreachable_dids.add(did)
            if emit:
                self.bus.publish(AVAILABILITY, AvailEvent(did, False, self.kind, origin=self))

    def mark_device_reset(self, did: str) -> None:
        if did:
            self._reset_dids.add(did)
            self._heard_dids.discard(did)
            self.bus.publish(AVAILABILITY, AvailEvent(did, False, self.kind, origin=self))

    def clear_device_reset(self, did: str) -> None:
        self._reset_dids.discard(did)
        self._unreachable_dids.discard(did)

    def _build_decoder(self) -> meshmod.MeshDecoder:
        dev_keys = {
            d.pri_address: d.dev_key
            for d in self.state.devices.values()
            if d.pri_address > 0 and d.dev_key and len(d.dev_key) == 16
        }
        return meshmod.MeshDecoder(
            self.state.net_key,
            self.state.app_key,
            iv_index=self.state.iv_index,
            device_keys=dev_keys,
            own_address=self.state.unicast_address,
            controller_addr=self.state.unicast_address,
            next_seq=self.state.next_seq,
            ack_indications=lambda: not self.pool.external_gatt_active(),
        )

    def _sync_mesh_to_adapter(self) -> None:
        if self.decoder is None:
            return
        nodes = [
            MeshNode(
                did=d.did,
                address=d.pri_address,
                formats=dict(d.formats),
                ele_num=d.ele_num,
                category=d.category,
            )
            for d in self.state.devices.values()
            if d.pri_address > 0
        ]
        self.adapter.set_mesh(self.decoder, nodes)

    def _record_last_tx(self, did: str, ts_mono: float, bearer: str) -> None:
        if did in self._last_tx_meta:
            self._last_tx_meta.move_to_end(did)
        self._last_tx_meta[did] = (ts_mono, bearer)
        while len(self._last_tx_meta) > 256:
            self._last_tx_meta.popitem(last=False)

    def _record_ack_rtt(self, did: str, ack_ms: float, *, bearer: str = "") -> None:
        if not math.isfinite(ack_ms):
            return
        val = max(1.0, min(10000.0, float(ack_ms)))
        self.avg_ack_ms = val if self.avg_ack_ms is None else (0.75 * self.avg_ack_ms + 0.25 * val)
        self.pool.record_device_ack(did, val, bearer=bearer)

    async def _dispatch_pool_pdus(
        self,
        pdus: list[bytes],
        *,
        target_did: str = "",
        target_mac: str = "",
        prefer_bearer: str = "",
        retry_attempt: int = 0,
    ) -> tuple[bool, str, str]:
        try:
            return await self.pool.send_mesh_pdus_detailed(
                pdus,
                target_did=target_did,
                target_mac=target_mac,
                prefer_bearer=prefer_bearer,
                retry_attempt=retry_attempt,
            )
        except TypeError:
            return await self.pool.send_mesh_pdus_detailed(pdus)

    def _learn_from_message(self, msg: meshmod.MeshMessage, _source_node: str) -> None:
        hit = self.state.device_by_address(msg.src)
        if hit is None:
            return
        dev, elem_idx = hit

        def _ensure_sig_rule(siid: int, piid: int, fmt: str, index: int, notify: str) -> None:
            existing_rule = dev.learned_rules.get((siid, piid))
            if (
                existing_rule is None
                or existing_rule.fmt != fmt
                or existing_rule.index != index
                or existing_rule.notify != notify
                or dev.learned_proto != "sig"
            ):
                self.state.record_learned_rule(
                    dev.did,
                    MeshRule(siid=siid, piid=piid, fmt=fmt, index=index, notify=notify),
                    learned_proto="sig",
                )

        if msg.kind == "miot_status":
            siid = int(msg.data["siid"])
            piid = int(msg.data["piid"])
            rkey = (siid, piid)
            existing_rule = dev.learned_rules.get(rkey)
            if (
                existing_rule is None
                or existing_rule.notify != "C5"
                or existing_rule.index != 0
                or dev.learned_proto != "miot"
            ):
                raw = bytes(msg.data.get("raw") or b"")
                fmt = dev.formats.get(rkey, "")
                if not fmt:
                    m_type = msg.data.get("miot_type")
                    if m_type == meshmod.MIOT_TYPE_BOOL:
                        fmt = "bool"
                    elif m_type == meshmod.MIOT_TYPE_FLOAT:
                        fmt = "float"
                    elif m_type == meshmod.MIOT_TYPE_NUMBER and len(raw) == 4:
                        fmt = "int32" if (raw[3] & 0x80) and raw != b"\xff\xff\xff\xff" else "uint32"
                    elif dev.category in ("curtain", "cover"):
                        fmt = "uint8" if len(raw) == 1 else ("uint16" if len(raw) == 2 else ("uint32" if len(raw) == 4 else "uint8"))
                    else:
                        fmt = "bool" if len(raw) == 1 and piid == 1 else ("uint16" if len(raw) == 2 else ("uint32" if len(raw) == 4 else "uint8"))
                self.state.record_learned_rule(
                    dev.did,
                    MeshRule(siid=siid, piid=piid, fmt=fmt, index=0, notify="C5"),
                    learned_proto="miot",
                )
        elif msg.kind == "onoff":
            _ensure_sig_rule(2 + elem_idx, 1, "bool", elem_idx, "8204")
        elif msg.kind == "lightness":
            _ensure_sig_rule(2, 2, "uint8", elem_idx, "824E")
        elif msg.kind == "ctl_temp":
            _ensure_sig_rule(2, 3, "uint16", elem_idx, "8266")
        elif msg.kind == "ctl":
            r_bri = dev.learned_rules.get((2, 2))
            if r_bri is None or r_bri.notify != "824E" or (elem_idx > 0 and r_bri.index != elem_idx):
                self.state.record_learned_rule(
                    dev.did,
                    MeshRule(siid=2, piid=2, fmt="uint8", index=elem_idx, notify="824E"),
                    learned_proto="sig",
                )
            r_ct = dev.learned_rules.get((2, 3))
            eff_ct_idx = (
                r_ct.index
                if (elem_idx == 0 and r_ct is not None and r_ct.notify in ("8260", "8266") and r_ct.index > 0)
                else elem_idx
            )
            if r_ct is None or r_ct.notify != "8266" or r_ct.index != eff_ct_idx or dev.learned_proto != "sig":
                self.state.record_learned_rule(
                    dev.did,
                    MeshRule(siid=2, piid=3, fmt="uint16", index=eff_ct_idx, notify="8266"),
                    learned_proto="sig",
                )
        elif msg.kind == "light_hsl":
            _ensure_sig_rule(2, 4, "uint32", elem_idx, "8278")
        self._record_verify_message(dev, elem_idx, msg)
        self._mark_device_heard(dev.did)
        self.bus.publish(AVAILABILITY, AvailEvent(dev.did, True, self.kind, origin=self))

    def _check_verify_prop(self, dev: MeshDeviceSpec, siid: int, piid: int, val: Any) -> None:
        pending = self._pending_cmd_verify.get((dev.did, siid, piid))
        if pending is None:
            return
        pending.received_any = True
        pending.last_reported = val
        if meshmod.mesh_values_match(
            val,
            pending.target,
            category=pending.category,
            piid=pending.piid,
        ):
            pending.matched = True
            pending.event.set()
            tx_meta = self._last_tx_meta.pop(dev.did, None)
            if tx_meta is not None:
                self._record_ack_rtt(dev.did, (time.monotonic() - tx_meta[0]) * 1000.0, bearer=tx_meta[1])

    def _record_verify_message(self, dev: MeshDeviceSpec, elem_idx: int, msg: meshmod.MeshMessage) -> None:
        if not self._pending_cmd_verify:
            return
        d = msg.data
        kind = msg.kind
        if kind == "onoff":
            self._check_verify_prop(dev, 2 + elem_idx, 1, bool(d.get("on")))
        elif kind == "miot_status":
            siid = int(d["siid"])
            piid = int(d["piid"])
            if (dev.did, siid, piid) in self._pending_cmd_verify:
                fmt = dev.formats.get((siid, piid), "")
                val = meshmod.decode_miot_value(fmt, bytes(d.get("raw") or b""))
                if val is not None:
                    self._check_verify_prop(dev, siid, piid, val)
        elif kind == "lightness":
            self._check_verify_prop(dev, 2, 2, round(d["lightness"] * 100 / 65535))
        elif kind == "ctl":
            self._check_verify_prop(dev, 2, 2, round(d["lightness"] * 100 / 65535))
            self._check_verify_prop(dev, 2, 3, d["temperature"])
        elif kind == "ctl_temp":
            self._check_verify_prop(dev, 2, 3, d["temperature"])
        elif kind == "light_hsl":
            self._check_verify_prop(dev, 2, 2, round(d["lightness"] * 100 / 65535))
            self._check_verify_prop(dev, 2, 4, d["rgb"])

    def _cancel_pending_verify(self, key: tuple[str, int, int]) -> None:
        prev = self._pending_cmd_verify.pop(key, None)
        if prev is not None and prev.task is not None and not prev.task.done():
            prev.task.cancel()

    async def _async_verify_command(self, pending: _PendingMeshVerify) -> None:
        key = (pending.did, pending.siid, pending.piid)

        def _still_active() -> bool:
            return not self._stopped and self._pending_cmd_verify.get(key) is pending

        retried_any = False

        def _confirm_if_matched() -> bool:
            if not pending.matched:
                return False
            self._cmd_verify_stats["confirmed"] += 1
            if retried_any:
                self._cmd_verify_stats["recovered"] += 1
            return True

        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(pending.event.wait(), timeout=self._verify_wait_s)
            if _confirm_if_matched():
                return

            for attempt in range(1, self.command_retries + 1):
                if _confirm_if_matched() or not _still_active():
                    return
                lock = self._write_locks.setdefault(pending.did, asyncio.Lock())
                async with lock:
                    if _confirm_if_matched() or not _still_active():
                        return
                    dev = self.state.devices.get(pending.did)
                    if dev is None or dev.pri_address <= 0 or meshmod.is_group_address(dev.pri_address):
                        return
                    dst, access, _notify = _encode_set_access(
                        dev, pending.siid, pending.piid, pending.target, self.state.next_tid()
                    )
                    pdus = self._build_pdus(dst, access)
                    if not pdus:
                        break
                    retry_bearer = ""
                    if attempt % 2 == 1:
                        prev_meta = self._last_tx_meta.get(dev.did)
                        prev_b = prev_meta[1] if prev_meta is not None else ""
                        if prev_b == "gatt_proxy" and self.pool.has_adv_tx:
                            retry_bearer = "adv_0x2a"
                        elif prev_b == "adv_0x2a" and self.pool.has_active_gatt:
                            retry_bearer = "gatt"
                    pending.received_any = False
                    ok, r_bearer, _detail = await self._dispatch_pool_pdus(
                        pdus,
                        target_did=dev.did,
                        target_mac=dev.mac,
                        prefer_bearer=retry_bearer,
                        retry_attempt=attempt,
                    )
                    if ok:
                        retried_any = True
                        self._cmd_verify_stats["retries"] += 1
                        self._record_last_tx(dev.did, time.monotonic(), r_bearer)
                if _confirm_if_matched() or not _still_active():
                    return
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(pending.event.wait(), timeout=self._verify_wait_s)
                if _confirm_if_matched():
                    return

            if _confirm_if_matched() or not _still_active():
                return

            lock = self._write_locks.setdefault(pending.did, asyncio.Lock())
            async with lock:
                if _confirm_if_matched() or not _still_active():
                    return
                dev = self.state.devices.get(pending.did)
                if dev is None or dev.pri_address <= 0 or meshmod.is_group_address(dev.pri_address):
                    return
                dst, access = _encode_get_access(dev, pending.siid, pending.piid)
                get_pdus = self._build_pdus(dst, access)
                if get_pdus:
                    pending.received_any = False
                    q_ok, _q_bearer, _q_detail = await self._dispatch_pool_pdus(
                        get_pdus, target_did=dev.did, target_mac=dev.mac
                    )
                    if q_ok:
                        self._cmd_verify_stats["queries"] += 1

            if _confirm_if_matched() or not _still_active():
                return
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(pending.event.wait(), timeout=self._verify_get_wait_s)
            if not _confirm_if_matched() and pending.received_any and _still_active():
                self._cmd_verify_stats["mismatches"] += 1
                self.bus.publish(
                    PROP,
                    PropValue(
                        key=PropKey(pending.did, pending.siid, pending.piid),
                        value=pending.last_reported,
                        code=0,
                        source=self.kind,
                    ),
                )
            elif not _confirm_if_matched() and not pending.received_any and _still_active():
                self._cmd_verify_stats["unacked"] += 1
                self.mark_device_unreachable(pending.did, emit=True)
        except asyncio.CancelledError:
            return
        finally:
            if self._pending_cmd_verify.get(key) is pending:
                self._pending_cmd_verify.pop(key, None)

    def verify_stats(self) -> dict[str, Any]:
        """Return command ACK verification counters, EWMA ACK latency, and configuration."""
        return {
            "command_verify": self.command_verify,
            "command_retries": self.command_retries,
            "avg_ack_ms": round(self.avg_ack_ms, 1) if self.avg_ack_ms is not None else None,
            "command_verify_stats": dict(self._cmd_verify_stats),
        }

    def _on_gatt_connected(self, _sess: ActiveGattSession) -> None:
        mark_connected(self)
        for d in self.state.devices.values():
            if d.pri_address > 0 and d.did not in self._reset_dids and d.did not in self._unreachable_dids:
                self.bus.publish(AVAILABILITY, AvailEvent(d.did, True, self.kind, origin=self))

    def _on_gatt_disconnected(self) -> None:
        if not self.pool.has_connected_proxy and not self.pool.has_adv_tx:
            for d in self.state.devices.values():
                self.bus.publish(AVAILABILITY, AvailEvent(d.did, False, self.kind, origin=self))

    @property
    def supports_push(self) -> bool:
        return True

    @property
    def channel(self) -> str:
        """Current active Mesh bearer: ``'gatt_proxy'``, ``'adv_0x2a'``, or ``'passive'``."""
        if self.pool.active_session is not None:
            return "gatt_proxy"
        if self.pool.has_adv_tx:
            return "adv_0x2a"
        return "passive"

    async def start(self) -> None:
        self._stopped = False
        if self.state.path is not None and not getattr(self.state, "_loaded", False):
            await asyncio.to_thread(self.state.load)
        if self.state.proxy_health_seeds:
            self.pool.import_health_seeds(self.state.proxy_health_seeds)
        if self._key_provider is not None:
            self.sync_keys(persist=False)
        if self.state.keys_ready:
            self.state.ensure_rpl_isolation(persist=False)
            self.state.apply_startup_stride(persist=False)
            if self.decoder is None:
                self.decoder = self._build_decoder()
                self.pool.decoder = self.decoder
                self._sync_mesh_to_adapter()
        if self.state._dirty:
            await self.state.flush(fsync=True)
        if self._esphome_manager is not None and self._mgr_detach is None:
            self._mgr_detach = self.pool.attach_esphome_manager(self._esphome_manager)
        await self.pool.start()
        mark_connected(self)
        infos = await self.list_devices()
        self.bus.publish(DEVICES, DevicesEvent(self.kind, infos, origin=self))
        for info in infos:
            self.bus.publish(AVAILABILITY, AvailEvent(info.did, bool(info.online), self.kind, origin=self))

    async def stop(self) -> None:
        self._stopped = True
        for pending in list(self._pending_cmd_verify.values()):
            if pending.task is not None and not pending.task.done():
                pending.task.cancel()
        self._pending_cmd_verify.clear()
        if self._cmd_verify_tasks:
            await asyncio.gather(*list(self._cmd_verify_tasks), return_exceptions=True)
            self._cmd_verify_tasks.clear()
        if self._unsub_mesh_learn is not None:
            with contextlib.suppress(Exception):
                self._unsub_mesh_learn()
            self._unsub_mesh_learn = None
        if self._mgr_detach is not None:
            with contextlib.suppress(Exception):
                self._mgr_detach()
            self._mgr_detach = None
        await self.pool.stop()
        seeds = self.pool.export_health_seeds()
        if seeds and not proxy_seeds_within_epsilon(seeds, self.state.proxy_health_seeds):
            self.state.proxy_health_seeds = seeds
            self.state._dirty = True
        await self.state.flush(fsync=True)
        self.health.connected = False
        self.health.state = "idle"
        for d in self.state.devices.values():
            self.bus.publish(AVAILABILITY, AvailEvent(d.did, False, self.kind, origin=self))

    async def list_devices(self) -> list[DeviceInfo]:
        online = self.pool.has_connected_proxy or self.channel != "passive"
        return [
            DeviceInfo(
                did=d.did,
                model=d.model,
                name=d.did,
                mac=d.mac or None,
                protocol="mesh",
                online=False if (d.did in self._reset_dids or d.did in self._unreachable_dids) else online,
            )
            for d in self.state.devices.values()
        ]

    def can_reach(self, did: str) -> bool:
        dev = self.state.devices.get(did)
        return dev is not None and dev.pri_address > 0 and self.state.keys_ready and did not in self._reset_dids

    def _build_pdus(self, dst: int, access: bytes) -> list[bytes]:
        if self.decoder is None:
            return []
        est_len = len(access) + 4
        seg_cnt = 1 if est_len <= 15 else (est_len + 11) // 12
        seq = self.state.next_seq(seg_cnt)
        pdus, _used = self.decoder.build_access_pdus(
            dst,
            access,
            seq=seq,
            iv_index=self.state.tx_iv_index,
        )
        return pdus

    def _refresh_decoder(self) -> None:
        self.decoder = self._build_decoder()
        self.pool.decoder = self.decoder
        self._sync_mesh_to_adapter()

    def _require_ready(self) -> None:
        if not self.state.keys_ready or self.decoder is None:
            raise TransportError("mesh keys not configured")

    def _require_device(self, did: str) -> MeshDeviceSpec:
        dev = self.state.devices.get(did)
        if dev is None or dev.pri_address <= 0:
            raise NotSupported(f"unknown mesh device: {did}")
        return dev

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        self._require_ready()
        out: list[PropValue] = []
        for k in keys:
            dev = self._require_device(k.did)
            if meshmod.is_group_address(dev.pri_address):
                raise NotSupported(f"mesh group address does not support get_props: {k.did}")
            dst, access = _encode_get_access(dev, k.siid, k.piid)
            pdus = self._build_pdus(dst, access)
            fut = self.correlator.register(dst, k.siid, k.piid)
            t0 = time.monotonic()
            ok, bearer, detail = await self._dispatch_pool_pdus(pdus, target_did=dev.did, target_mac=dev.mac)
            if not ok:
                fut.cancel()
                mark_error(self, detail)
                raise TransportError(detail)
            try:
                reply = await asyncio.wait_for(fut, timeout=self.ack_timeout_s)
            except TimeoutError as exc:
                self.mark_device_unreachable(k.did, emit=True)
                raise DeviceOffline(f"mesh get timeout for {k.did} {k.siid}:{k.piid}", code=-704083036) from exc
            self._mark_device_heard(dev.did)
            rtt_ms = (time.monotonic() - t0) * 1000.0
            self._record_rtt(rtt_ms, update_state=True)
            self._record_ack_rtt(dev.did, rtt_ms, bearer=bearer)
            val = self._extract_reply_value(dev, k.siid, k.piid, reply)
            out.append(PropValue(key=k, value=val, code=0, source=self.kind))
        return out

    @staticmethod
    def _extract_reply_value(dev: MeshDeviceSpec, siid: int, piid: int, msg: meshmod.MeshMessage) -> Any:
        if msg.kind == "onoff":
            return bool(msg.data.get("on"))
        if msg.kind == "miot_status":
            fmt = dev.formats.get((siid, piid), "")
            return meshmod.decode_miot_value(fmt, bytes(msg.data.get("raw") or b""))
        if msg.kind == "light_hsl":
            return round(msg.data["lightness"] * 100 / 65535) if piid == 2 else msg.data.get("rgb")
        return msg.data

    def build_group_command_pdus(
        self,
        group_addr: int,
        *,
        siid: int = 2,
        piid: int = 1,
        value: Any = True,
        props: list[tuple[int, int, Any]] | None = None,
        onoff: bool | None = None,
        brightness_pct: int | None = None,
        color_temp_k: int | None = None,
        rgb_u32: int | None = None,
        color_piid: int | None = None,
        sig_hsl: bool = False,
    ) -> list[bytes]:
        """Build unacknowledged AppKey-encrypted Mesh Network PDUs for a group address (``0xC000..0xFEFF``)."""
        if self.decoder is None or not self.state.keys_ready or not meshmod.is_group_address(group_addr):
            return []
        pdus: list[bytes] = []
        used_explicit = False
        if onoff is not None:
            used_explicit = True
            access = meshmod.OP_ONOFF_SET_UNACK + bytes([1 if bool(onoff) else 0, self.state.next_tid()])
            pdus.extend(self._build_pdus(group_addr, access))
        if brightness_pct is not None and color_temp_k is not None:
            used_explicit = True
            lightness_u16 = _pct_to_lightness(int(brightness_pct))
            kelvin = max(800, min(20000, int(color_temp_k)))
            access = meshmod.OP_CTL_SET_UNACK + _ST_HHhB_LE.pack(lightness_u16, kelvin, 0, self.state.next_tid())
            pdus.extend(self._build_pdus(group_addr, access))
        elif brightness_pct is not None:
            used_explicit = True
            lightness_u16 = _pct_to_lightness(int(brightness_pct))
            access = meshmod.OP_LIGHTNESS_SET_UNACK + _ST_HB_LE.pack(lightness_u16, self.state.next_tid())
            pdus.extend(self._build_pdus(group_addr, access))
        elif color_temp_k is not None:
            used_explicit = True
            kelvin = max(800, min(20000, int(color_temp_k)))
            access = meshmod.OP_CTL_TEMP_SET_UNACK + _ST_HhB_LE.pack(kelvin, 0, self.state.next_tid())
            pdus.extend(self._build_pdus(group_addr, access))
        if rgb_u32 is not None and not isinstance(rgb_u32, bool):
            used_explicit = True
            try:
                rgb_val = int(rgb_u32)
            except (TypeError, ValueError):
                rgb_val = -1
            if 0 <= rgb_val <= 0xFFFFFF:
                c_piid = int(color_piid or 4)
                val_bytes, miot_type = meshmod.encode_miot_typed_value("uint32", rgb_val)
                access = meshmod.encode_miot_set(
                    int(siid), c_piid, val_bytes, ack=False, tid=self.state.next_tid(), miot_type=miot_type
                )
                pdus.extend(self._build_pdus(group_addr, access))
                if sig_hsl:
                    hue16, sat16, light16 = meshmod.rgb24_to_hsl16(rgb_val)
                    hsl_access = meshmod.encode_hsl_set(
                        light16, hue16, sat16, self.state.next_tid(), ack=False
                    )
                    pdus.extend(self._build_pdus(group_addr, hsl_access))
        miot_items: list[tuple[int, int, Any]] = []
        if props is not None:
            used_explicit = True
            miot_items.extend(props)
        elif not used_explicit:
            miot_items.append((siid, piid, value))
        for p_siid, p_piid, p_val in miot_items:
            fmt = "bool" if isinstance(p_val, bool) else ("uint8" if isinstance(p_val, int) else "string")
            val_bytes, miot_type = meshmod.encode_miot_typed_value(fmt, p_val)
            access = meshmod.encode_miot_set(
                int(p_siid), int(p_piid), val_bytes, ack=False, tid=self.state.next_tid(), miot_type=miot_type
            )
            pdus.extend(self._build_pdus(group_addr, access))
        return pdus

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        self._require_ready()
        out: list[PropValue] = []
        for pv in values:
            dev = self._require_device(pv.key.did)
            if dev.did in self._reset_dids:
                raise DeviceOffline(f"mesh device reset: {dev.did}", code=-704083036)
            is_grp = meshmod.is_group_address(dev.pri_address)
            dst, access, _notify = _encode_set_access(
                dev, pv.key.siid, pv.key.piid, pv.value, self.state.next_tid()
            )
            pdus = self._build_pdus(dst, access)
            t0 = time.monotonic()
            if is_grp:
                ok, _bearer, detail = await self._dispatch_pool_pdus(pdus, target_did=dev.did, target_mac=dev.mac)
                if not ok:
                    mark_error(self, detail)
                    raise TransportError(detail)
                self._record_rtt((time.monotonic() - t0) * 1000.0, update_state=True)
                out.append(PropValue(key=pv.key, value=pv.value, code=0, source=self.kind))
                continue
            fut = self.correlator.register(dst, pv.key.siid, pv.key.piid)
            vkey = (dev.did, pv.key.siid, pv.key.piid)
            self._cancel_pending_verify(vkey)
            pending: _PendingMeshVerify | None = None
            if self.command_verify:
                pending = _PendingMeshVerify(
                    did=dev.did,
                    siid=pv.key.siid,
                    piid=pv.key.piid,
                    target=pv.value,
                    category=dev.category,
                )
                self._pending_cmd_verify[vkey] = pending
            handoff = False
            try:
                ok, bearer, detail = await self._dispatch_pool_pdus(pdus, target_did=dev.did, target_mac=dev.mac)
                if not ok:
                    fut.cancel()
                    mark_error(self, detail)
                    raise TransportError(detail)
                self._record_last_tx(dev.did, t0, bearer)
                code = 1
                try:
                    reply = await asyncio.wait_for(fut, timeout=self.ack_timeout_s)
                    code = 0
                    self._mark_device_heard(dev.did)
                    self._record_ack_rtt(dev.did, (time.monotonic() - t0) * 1000.0, bearer=bearer)
                    if pending is not None and not pending.matched:
                        rep_val = self._extract_reply_value(dev, pv.key.siid, pv.key.piid, reply)
                        pending.received_any = True
                        pending.last_reported = rep_val
                        if meshmod.mesh_values_match(
                            rep_val, pv.value, category=dev.category, piid=pv.key.piid
                        ):
                            pending.matched = True
                except TimeoutError as exc:
                    if dev.did in self._unreachable_dids:
                        raise DeviceOffline(
                            f"mesh set timeout for {dev.did} {pv.key.siid}:{pv.key.piid}",
                            code=-704083036,
                        ) from exc
                    code = 1  # Accepted asynchronously over Mesh bearer
                if pending is not None:
                    if pending.matched:
                        self._cmd_verify_stats["confirmed"] += 1
                        self._last_tx_meta.pop(dev.did, None)
                    else:
                        vtask = asyncio.get_running_loop().create_task(
                            self._async_verify_command(pending),
                            name=f"unihome_mesh_verify_{dev.did}_{pv.key.siid}_{pv.key.piid}",
                        )
                        pending.task = vtask
                        self._cmd_verify_tasks.add(vtask)
                        vtask.add_done_callback(self._cmd_verify_tasks.discard)
                        handoff = True
            finally:
                if not handoff:
                    if not fut.done():
                        fut.cancel()
                    if pending is not None and self._pending_cmd_verify.get(vkey) is pending:
                        self._pending_cmd_verify.pop(vkey, None)
            rtt_ms = (time.monotonic() - t0) * 1000.0
            self._record_rtt(rtt_ms, update_state=True)
            out.append(PropValue(key=pv.key, value=pv.value, code=code, source=self.kind))
        return out

    async def call_action(self, call: ActionCall) -> dict:
        self._require_ready()
        dev = self._require_device(call.did)
        parts: list[bytes] = []
        for param in call.params:
            if isinstance(param, (bytes, bytearray)):
                parts.append(bytes(param))
            elif isinstance(param, bool):
                parts.append(b"\x01" if param else b"\x00")
            elif isinstance(param, int):
                parts.append(meshmod.encode_miot_value("uint8" if 0 <= param <= 255 else "uint16", param))
            else:
                parts.append(meshmod.encode_miot_value("string", param))
        in_bytes = b"".join(parts)
        access = meshmod.encode_miot_action(call.siid, call.aiid, self.state.next_tid(), in_bytes)
        pdus = self._build_pdus(dev.pri_address, access)
        fut = self.correlator.register(dev.pri_address, call.siid, call.aiid)
        t0 = time.monotonic()
        ok, bearer, detail = await self._dispatch_pool_pdus(pdus, target_did=dev.did, target_mac=dev.mac)
        if not ok:
            fut.cancel()
            mark_error(self, detail)
            raise TransportError(detail)
        ack_data: dict[str, Any] = {}
        code = 1
        try:
            reply = await asyncio.wait_for(fut, timeout=self.ack_timeout_s)
            ack_data = dict(reply.data)
            code = 0
            self._mark_device_heard(dev.did)
            self._record_ack_rtt(dev.did, (time.monotonic() - t0) * 1000.0, bearer=bearer)
        except TimeoutError:
            code = 1
        rtt_ms = (time.monotonic() - t0) * 1000.0
        self._record_rtt(rtt_ms, update_state=True)
        return {
            "code": code,
            "did": call.did,
            "siid": call.siid,
            "aiid": call.aiid,
            "bearer": bearer,
            "ack": ack_data,
        }

    async def ping(self, did: str | None = None) -> float:
        if did is not None:
            self._require_device(did)
            await self.get_props([PropKey(did, 2, 1)])
            return float(self.health.rtt_ms_ewma or 0.0)
        if not self.pool.has_connected_proxy:
            raise TransportError("no connected ESPHome proxy")
        t0 = time.monotonic()
        await asyncio.sleep(0)
        rtt_ms = (time.monotonic() - t0) * 1000.0
        return self._record_rtt(rtt_ms, update_state=True)

    def rotate_src_addr(self) -> dict[str, Any]:
        """Rotate controller source unicast address for RPL isolation and rebuild decoder."""
        prev = self.state.unicast_address
        self.state.unicast_address = 0
        new_addr = self.state.ensure_rpl_isolation(extra_used={prev} if prev else None)
        if self.state.keys_ready:
            self._refresh_decoder()
        return {"unicast_address": f"0x{new_addr:04X}", "seq": self.state.seq}

    def _ingest_key_provider(self, *, persist: bool = True) -> bool:
        prov = self._key_provider
        if prov is None:
            return False
        raw_fn = getattr(prov, "ble_mesh_keys", None)
        if callable(raw_fn):
            raw_keys = raw_fn()
        elif callable(prov):
            raw_keys = prov()
        elif isinstance(prov, Mapping):
            raw_keys = prov
        else:
            return False
        if not isinstance(raw_keys, Mapping) or not raw_keys:
            return False

        devs_by_did: dict[str, DeviceInfo] = {}
        dev_fn = getattr(prov, "devices", None)
        if callable(dev_fn):
            with contextlib.suppress(Exception):
                for d in dev_fn() or ():
                    if isinstance(d, DeviceInfo) and d.did:
                        devs_by_did[d.did] = d

        changed = False
        for did_raw, rec in raw_keys.items():
            if not isinstance(rec, Mapping):
                continue
            did = str(did_raw or "").strip()
            nk = _parse_key16(rec.get("net_key"))
            if nk is not None and nk != self.state.net_key:
                self.state.net_key = nk
                changed = True
            ak = _parse_key16(rec.get("app_key"))
            if ak is not None and ak != self.state.app_key:
                self.state.app_key = ak
                changed = True
            raw_iv = rec.get("iv_index")
            if isinstance(raw_iv, int) and not isinstance(raw_iv, bool) and raw_iv > self.state.iv_index:
                prev_iv = self.state.iv_index
                self.state.update_iv_index(raw_iv, persist=persist)
                if self.state.iv_index != prev_iv:
                    changed = True

            if not did or did.startswith("__"):
                continue
            dinfo = devs_by_did.get(did)
            addr_raw = rec.get("unicast_addr") or rec.get("mesh_addr") or rec.get("pri_address")
            pri_addr = meshmod.parse_mesh_address(addr_raw, allow_group=True)
            dkey = _parse_key16(rec.get("dev_key"))
            raw_mac = str(rec.get("mac") or (dinfo.mac if dinfo else "") or "").strip()
            norm_mac = ""
            if raw_mac:
                with contextlib.suppress(ValueError):
                    norm_mac = normalize_mac(raw_mac)
            model = str(rec.get("model") or (dinfo.model if dinfo else "") or "").strip()
            raw_pdid = rec.get("pdid") or (dinfo.extra.get("pdid") if dinfo and isinstance(dinfo.extra, Mapping) else 0)
            try:
                pdid = int(raw_pdid or 0)
            except (TypeError, ValueError):
                pdid = 0
            try:
                ele_num = max(1, min(16, int(rec.get("ele_num") or 1)))
            except (TypeError, ValueError):
                ele_num = 1
            raw_cat = str(rec.get("category") or "").strip()

            existing = self.state.devices.get(did)
            if existing is not None:
                if pri_addr > 0 and existing.pri_address != pri_addr:
                    existing.pri_address = pri_addr
                    changed = True
                if dkey is not None and existing.dev_key != dkey:
                    existing.dev_key = dkey
                    changed = True
                if rec.get("ele_num") is not None and existing.ele_num != ele_num:
                    existing.ele_num = ele_num
                    changed = True
                if pdid and existing.pdid != pdid:
                    existing.pdid = pdid
                    changed = True
                if norm_mac and existing.mac != norm_mac:
                    existing.mac = norm_mac
                    changed = True
                if model and existing.model != model:
                    existing.model = model
                    changed = True
                cat = raw_cat or _infer_mesh_category(existing.model, existing.category)
                if cat and existing.category != cat:
                    existing.category = cat
                    changed = True
                if normalize_single_light_sig_rules(existing):
                    changed = True
            elif pri_addr > 0 or dkey is not None or norm_mac:
                cat = raw_cat or _infer_mesh_category(model)
                self.state.register_device(
                    MeshDeviceSpec(
                        did=did,
                        mac=norm_mac,
                        pri_address=pri_addr,
                        ele_num=ele_num,
                        pdid=pdid,
                        model=model,
                        category=cat,
                        dev_key=dkey,
                    )
                )
                changed = True
        return changed

    def sync_keys(
        self,
        *,
        net_key: bytes | None = None,
        app_key: bytes | None = None,
        iv_index: int | None = None,
        persist: bool = True,
    ) -> bool:
        """Update Mesh network/app keys from explicit args or key_provider and refresh decoder."""
        changed = False
        if self._ingest_key_provider(persist=persist):
            changed = True
        if net_key is not None:
            nk = net_key if type(net_key) is bytes else bytes(net_key)
            if nk != self.state.net_key:
                self.state.net_key = nk
                changed = True
        if app_key is not None:
            ak = app_key if type(app_key) is bytes else bytes(app_key)
            if ak != self.state.app_key:
                self.state.app_key = ak
                changed = True
        if iv_index is not None:
            prev_iv = self.state.iv_index
            prev_upd = self.state.iv_update_in_progress
            self.state.update_iv_index(iv_index, persist=persist)
            if self.state.iv_index != prev_iv or self.state.iv_update_in_progress != prev_upd:
                changed = True
        if changed:
            if persist:
                self.state.save()
            else:
                self.state._dirty = True
        if self.state.keys_ready:
            self.state.ensure_rpl_isolation(persist=persist)
            self._refresh_decoder()
            self.pool.recheck_nearby_network_matches()
            return True
        return False


def create_transport(
    kind: TransportKind,
    bus: EventBus,
    options: dict[str, Any] | None = None,
    providers: Any | None = None,
) -> EspHomeMeshTransport:
    """Factory entry point used by ``unihome.stack.default_factory``."""
    del kind
    opts = options or {}
    state_path = opts.get("state_path")
    state = opts.get("state")
    if state is None:
        state = MeshStateStore(
            state_path,
            net_key=bytes.fromhex(str(opts["net_key"])) if opts.get("net_key") else b"",
            app_key=bytes.fromhex(str(opts["app_key"])) if opts.get("app_key") else b"",
            iv_index=int(opts.get("iv_index") or 0),
            auto_load=False,
        )
    proxies = [
        ProxyConfig(
            host=str(p["host"]),
            port=int(p.get("port") or 6053),
            noise_psk=str(p.get("noise_psk") or ""),
            name=str(p.get("proxy_id") or p.get("name") or ""),
            enabled=bool(p.get("enabled", True)),
        )
        for p in (opts.get("proxies") or ())
        if isinstance(p, dict) and p.get("host")
    ]
    key_provider = opts.get("key_provider") or (getattr(providers, "tokens", None) if providers is not None else None)
    tr = EspHomeMeshTransport(
        bus,
        state,
        adapter=opts.get("adapter"),
        proxies=proxies,
        esphome_manager=opts.get("esphome_manager"),
        external_gatt_active=opts.get("external_gatt_active"),
        ack_timeout_s=float(opts.get("ack_timeout_s") or DEFAULT_ACK_TIMEOUT_S),
        key_provider=key_provider,
    )
    if key_provider is not None:
        tr.sync_keys()
    return tr
