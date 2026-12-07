"""Async UDP client, LAN discovery, and non-throwing probe for Gree Wi-Fi devices."""
from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from unihome.platforms._lan_common import build_discovery_targets, norm_mac_compact

from .cipher import GreeCipher, create_cipher
from .converter import decode_status_with_state
from .protocol import (
    ALL_PROBE_COLS,
    CORE_COLS,
    DEFAULT_PORT,
    PROBE_MINI_BATCHES,
    SUB_GATEWAY_MIDS,
    GreeDeviceDiscovery,
    GreeSubDevice,
    build_bind_packet,
    build_cmd_packet,
    build_scan_packet,
    build_status_packet,
    build_subdev_packet,
    parse_bind_response,
    parse_scan_response,
    parse_status_response,
    parse_subdev_response,
    unpack_packet,
    valid_status_columns,
)


@dataclass(slots=True)
class GreeConfig:
    """Connection config for one Gree Wi-Fi LAN device or wired gateway."""

    host: str
    port: int = DEFAULT_PORT
    mac: str = ""
    name: str = ""
    model: str = ""
    mid: str = ""
    ver: str = ""
    key: str = ""
    cipher_version: int | None = None
    timeout: float = 2.0
    poll_interval: float = 4.0
    confirm_delay: float = 0.4


class _DiscoveryProtocol(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.replies: list[tuple[bytes, tuple[str, int]]] = []

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.replies.append((data, addr))


class _ClientUdpProtocol(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.waiter: asyncio.Future[bytes] | None = None

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        del addr
        waiter = self.waiter
        if waiter is not None and not waiter.done():
            waiter.set_result(data)

    def error_received(self, exc: Exception) -> None:
        waiter = self.waiter
        if waiter is not None and not waiter.done():
            waiter.set_exception(exc)

    def connection_lost(self, exc: Exception | None) -> None:
        waiter = self.waiter
        if waiter is not None and not waiter.done():
            waiter.set_exception(exc or ConnectionError("Gree UDP socket closed"))


async def async_discover_gree(
    hosts: Iterable[str] = (),
    timeout: float = 1.6,
    *,
    port: int = DEFAULT_PORT,
) -> list[GreeDeviceDiscovery]:
    """Send plaintext ``{"t":"scan"}`` datagrams and return discovered Gree devices."""
    loop = asyncio.get_running_loop()
    targets = build_discovery_targets(hosts)
    proto = _DiscoveryProtocol()
    transport, _ = await loop.create_datagram_endpoint(
        lambda: proto,
        local_addr=("0.0.0.0", 0),
        allow_broadcast=True,
    )
    try:
        scan_pkt = build_scan_packet()
        for target in targets:
            with contextlib.suppress(OSError):
                transport.sendto(scan_pkt, (target, int(port)))
        await asyncio.sleep(max(0.05, float(timeout)))
    finally:
        transport.close()

    by_mac: dict[str, GreeDeviceDiscovery] = {}
    for raw, addr in proto.replies:
        try:
            dev = parse_scan_response(raw, host=addr[0], port=addr[1])
        except (ValueError, KeyError, TypeError):
            continue
        prev = by_mac.get(dev.mac)
        if prev is None:
            by_mac[dev.mac] = dev
        else:
            prev.name = prev.name or dev.name
            prev.brand = prev.brand or dev.brand
            prev.model = prev.model or dev.model
            prev.mid = prev.mid or dev.mid
            prev.ver = prev.ver or dev.ver
            prev.sub_cnt = max(prev.sub_cnt, dev.sub_cnt)
    return list(by_mac.values())


async def probe_gree_lan(
    host: str,
    port: int = DEFAULT_PORT,
    timeout: float = 2.0,
) -> dict[str, Any]:
    """Read-only UDP scan probe for one Gree LAN endpoint. Never raises."""
    host_clean = str(host or "").strip()
    port_i = int(port)
    if not host_clean:
        return {
            "ok": False,
            "reachable": False,
            "host": "",
            "port": port_i,
            "mac": "",
            "name": "",
            "model": "",
            "mid": "",
            "ver": "",
            "cipher": None,
            "sub_cnt": 0,
            "rtt_ms": None,
            "error": "missing host",
        }
    loop = asyncio.get_running_loop()
    proto = _ClientUdpProtocol()
    transport: asyncio.DatagramTransport | None = None
    t0 = time.monotonic()
    try:
        transport, _ = await asyncio.wait_for(
            loop.create_datagram_endpoint(lambda: proto, remote_addr=(host_clean, port_i)),
            timeout=max(0.1, float(timeout)),
        )
        waiter = loop.create_future()
        proto.waiter = waiter
        transport.sendto(build_scan_packet())
        raw = await asyncio.wait_for(waiter, timeout=max(0.1, float(timeout)))
        rtt_ms = round((time.monotonic() - t0) * 1000.0, 2)
        dev = parse_scan_response(raw, host=host_clean, port=port_i)
        return {
            "ok": True,
            "reachable": True,
            "host": host_clean,
            "port": port_i,
            "mac": dev.mac,
            "name": dev.name,
            "model": dev.model,
            "mid": dev.mid,
            "ver": dev.ver,
            "cipher": dev.cipher_ver,
            "sub_cnt": dev.sub_cnt,
            "rtt_ms": rtt_ms,
            "error": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "reachable": False,
            "host": host_clean,
            "port": port_i,
            "mac": "",
            "name": "",
            "model": "",
            "mid": "",
            "ver": "",
            "cipher": None,
            "sub_cnt": 0,
            "rtt_ms": None,
            "error": str(exc) or type(exc).__name__,
        }
    finally:
        if transport is not None:
            transport.close()


class GreeLanClient:
    """Async UDP client handling Gree V1/V2 scan, bind, adaptive probe, status, and commands."""

    def __init__(self, cfg: GreeConfig) -> None:
        self.cfg = cfg
        self.mac: str = norm_mac_compact(cfg.mac).lower()
        self.name: str = cfg.name
        self.model: str = cfg.model
        self.mid: str = cfg.mid
        self.ver: str = cfg.ver
        self.sub_cnt: int = 0
        self.cipher_ver: int | None = cfg.cipher_version
        self.cipher: GreeCipher | None = (
            create_cipher(cfg.cipher_version, cfg.key or None)
            if cfg.cipher_version in (1, 2)
            else None
        )
        self.bound: bool = False
        self.sub_devices: list[GreeSubDevice] = []
        self.active_cols: dict[str, tuple[str, ...]] = {}
        self.tem_offsets: dict[str, int] = {}
        self.tem_units: dict[str, int] = {}
        self.initial_statuses: dict[str, dict[str, Any]] = {}

        self._lock = asyncio.Lock()
        self._transport: asyncio.DatagramTransport | None = None
        self._proto: _ClientUdpProtocol | None = None

    async def _ensure_endpoint(self) -> tuple[asyncio.DatagramTransport, _ClientUdpProtocol]:
        if self._transport is not None and not self._transport.is_closing() and self._proto is not None:
            return self._transport, self._proto
        loop = asyncio.get_running_loop()
        proto = _ClientUdpProtocol()
        transport, _ = await asyncio.wait_for(
            loop.create_datagram_endpoint(
                lambda: proto,
                remote_addr=(self.cfg.host.strip(), int(self.cfg.port)),
            ),
            timeout=max(0.1, float(self.cfg.timeout)),
        )
        self._transport = transport
        self._proto = proto
        return transport, proto

    async def close(self) -> None:
        transport, self._transport = self._transport, None
        proto, self._proto = self._proto, None
        self.bound = False
        if proto is not None and proto.waiter is not None and not proto.waiter.done():
            proto.waiter.cancel()
        if transport is not None:
            transport.close()

    async def _exchange(
        self,
        packet: bytes,
        *,
        cipher: GreeCipher | None,
        expect_types: set[str] | None = None,
        timeout: float | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any], int]:
        eff_timeout = max(0.05, float(self.cfg.timeout if timeout is None else timeout))
        async with self._lock:
            transport, proto = await self._ensure_endpoint()
            loop = asyncio.get_running_loop()
            deadline = time.monotonic() + eff_timeout
            waiter = loop.create_future()
            proto.waiter = waiter
            transport.sendto(packet)
            while True:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    if proto.waiter is waiter:
                        proto.waiter = None
                    raise TimeoutError("Gree UDP reply timed out")
                raw = await asyncio.wait_for(waiter, timeout=rem)
                try:
                    outer, inner, detected_ver = unpack_packet(raw, cipher=cipher)
                except ValueError:
                    if time.monotonic() >= deadline:
                        raise
                    waiter = loop.create_future()
                    proto.waiter = waiter
                    continue
                if expect_types is not None and inner.get("t") not in expect_types:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Gree reply {expect_types} timed out")
                    waiter = loop.create_future()
                    proto.waiter = waiter
                    continue
                if proto.waiter is waiter:
                    proto.waiter = None
                return outer, inner, detected_ver

    async def scan(self) -> GreeDeviceDiscovery:
        """Send unicast ``scan`` to ``cfg.host`` and update device identity & cipher version."""
        outer, inner, detected_ver = await self._exchange(
            build_scan_packet(),
            cipher=None,
            expect_types={"dev"},
        )
        if inner.get("t") != "dev":
            raise ValueError(f"expected 'dev' reply, got {inner.get('t')!r}")
        mac = norm_mac_compact(inner.get("mac") or inner.get("cid") or outer.get("cid") or "").lower()
        if not mac:
            raise ValueError("Gree scan reply missing mac")
        self.mac = mac
        self.name = self.name or str(inner.get("name") or "")
        self.model = self.model or str(inner.get("model") or "")
        self.mid = str(inner.get("mid") or self.mid or "")
        self.ver = str(inner.get("ver") or self.ver or "")
        self.sub_cnt = max(0, int(inner.get("subCnt") or 0))
        if self.cipher_ver is None:
            self.cipher_ver = detected_ver
        if self.cipher is None or self.cipher.version != self.cipher_ver:
            self.cipher = create_cipher(self.cipher_ver)
        return GreeDeviceDiscovery(
            host=self.cfg.host,
            port=self.cfg.port,
            mac=self.mac,
            cid=str(inner.get("cid") or outer.get("cid") or self.mac),
            name=self.name,
            brand=str(inner.get("brand") or ""),
            model=self.model,
            mid=self.mid,
            ver=self.ver,
            sub_cnt=self.sub_cnt,
            cipher_ver=self.cipher_ver,
        )

    async def bind(self) -> str:
        """Perform ``bind`` handshake and install the per-device session key."""
        if not self.mac or self.cipher_ver is None:
            await self.scan()
        ver = self.cipher_ver if self.cipher_ver in (1, 2) else 1
        generic = create_cipher(ver)
        pkt = build_bind_packet(self.mac, generic)
        _outer, inner, _ = await self._exchange(pkt, cipher=generic, expect_types={"bindok"})
        bound_mac, session_key = parse_bind_response(inner)
        if bound_mac:
            self.mac = bound_mac
        session_cipher = create_cipher(ver, session_key)
        self.cipher = session_cipher
        self.cipher_ver = ver
        self.bound = True
        return session_key

    async def discover_sub_devices(self) -> list[GreeSubDevice]:
        """Fetch paginated ``subDev`` list for gateways with ``subCnt > 0`` or gateway ``mid``."""
        if self.cipher is None or not self.bound:
            await self.bind()
        assert self.cipher is not None
        collected: list[GreeSubDevice] = []
        seen_macs: set[str] = set()
        offset = 0
        while True:
            pkt = build_subdev_packet(self.mac, offset, self.cipher)
            _outer, inner, _ = await self._exchange(
                pkt,
                cipher=self.cipher,
                expect_types={"subList", "subDev"},
            )
            total, batch = parse_subdev_response(inner, parent_mac=self.mac)
            if not batch:
                break
            added = 0
            for item in batch:
                if item.mac not in seen_macs:
                    seen_macs.add(item.mac)
                    collected.append(item)
                    added += 1
            expected_total = total or self.sub_cnt
            if added == 0 or (expected_total and len(collected) >= expected_total):
                break
            offset += len(batch)
        self.sub_devices = collected
        return list(collected)

    async def _query_status_raw(
        self,
        target_mac: str,
        cols: Sequence[str],
        *,
        parent_mac: str | None = None,
    ) -> dict[str, Any]:
        if self.cipher is None or not self.bound:
            await self.bind()
        assert self.cipher is not None
        pkt = build_status_packet(target_mac, cols, self.cipher, parent_mac=parent_mac)
        _outer, inner, _ = await self._exchange(pkt, cipher=self.cipher, expect_types={"dat"})
        return parse_status_response(inner)

    def _update_temp_meta(self, target_mac: str, raw: Mapping[str, Any]) -> None:
        _, next_off, next_un = decode_status_with_state(
            raw,
            tem_offset=self.tem_offsets.get(target_mac),
            tem_un=self.tem_units.get(target_mac),
        )
        if next_off is not None:
            self.tem_offsets[target_mac] = next_off
        if next_un is not None:
            self.tem_units[target_mac] = next_un

    async def probe_columns(
        self,
        target_mac: str | None = None,
        *,
        parent_mac: str | None = None,
    ) -> tuple[str, ...]:
        """Probe supported columns on bind; falls back to 4-5 col mini-batches, never ``["hid"]``."""
        mac = norm_mac_compact(target_mac or self.mac).lower()
        p_mac = norm_mac_compact(parent_mac).lower() if parent_mac else None
        valid: dict[str, Any] = {}
        try:
            raw = await self._query_status_raw(mac, ALL_PROBE_COLS, parent_mac=p_mac)
            valid = valid_status_columns(raw)
        except (OSError, TimeoutError, ValueError):
            valid = {}

        if not valid:
            for batch in PROBE_MINI_BATCHES:
                try:
                    raw = await self._query_status_raw(mac, batch, parent_mac=p_mac)
                except (OSError, TimeoutError, ValueError):
                    continue
                valid.update(valid_status_columns(raw))

        cols = tuple(c for c in ALL_PROBE_COLS if c in valid) if valid else CORE_COLS
        self.active_cols[mac] = cols
        if valid:
            self.initial_statuses[mac] = valid
            self._update_temp_meta(mac, valid)
        return cols

    async def connect(self) -> None:
        """Scan if needed, bind, discover any sub-units, and probe active status columns."""
        if not self.mac or self.cipher_ver is None:
            await self.scan()
        await self.bind()
        if self.sub_cnt > 0 or self.mid in SUB_GATEWAY_MIDS:
            with contextlib.suppress(OSError, TimeoutError, ValueError):
                await self.discover_sub_devices()
        if self.sub_devices:
            for sub in self.sub_devices:
                await self.probe_columns(sub.mac, parent_mac=self.mac)
        else:
            await self.probe_columns(self.mac)

    async def get_status(
        self,
        target_mac: str | None = None,
        *,
        cols: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Poll current status columns for a standalone unit or child sub-unit."""
        mac = norm_mac_compact(target_mac or self.mac).lower()
        parent = self.mac if target_mac and mac != self.mac else None
        query_cols = tuple(cols) if cols is not None else self.active_cols.get(mac, CORE_COLS)
        raw = await self._query_status_raw(mac, query_cols, parent_mac=parent)
        valid = valid_status_columns(raw)
        if valid:
            merged = list(self.active_cols.get(mac, ()))
            changed = False
            for c in valid:
                if c not in merged and c in ALL_PROBE_COLS:
                    merged.append(c)
                    changed = True
            if changed:
                self.active_cols[mac] = tuple(c for c in ALL_PROBE_COLS if c in merged)
            self._update_temp_meta(mac, valid)
        return valid or raw

    async def send_command(
        self,
        opts: Sequence[str],
        vals: Sequence[int],
        *,
        sub_mac: str | None = None,
    ) -> dict[str, Any]:
        """Send an encrypted ``cmd`` write packet (including ``sub`` for sub-units)."""
        if self.cipher is None or not self.bound:
            await self.bind()
        assert self.cipher is not None
        sub = norm_mac_compact(sub_mac).lower() if sub_mac else None
        if sub == self.mac:
            sub = None
        pkt = build_cmd_packet(opts, vals, self.cipher, target_mac=self.mac, sub_mac=sub)
        _outer, inner, _ = await self._exchange(pkt, cipher=self.cipher, expect_types={"res", "dat"})
        return parse_status_response(inner)
