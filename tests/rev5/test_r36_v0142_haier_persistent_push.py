"""Tests for persistent Haier uSS v2 session, multi-MIIO_LAN polling, and stale Haier seed filtering."""

from __future__ import annotations

import asyncio
from pathlib import Path
import struct
import sys
import time
from types import SimpleNamespace
from typing import Any

import pytest

_STUBS = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
if _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

from homeassistant.core import HomeAssistant  # noqa: E402

from custom_components.unihome.core import latency_store  # noqa: E402
from custom_components.unihome.runtime import UniHomeRuntime  # noqa: E402
from unihome.core.bus import PROP, EventBus  # noqa: E402
from unihome.core.types import PropKey, PropValue, TransportKind  # noqa: E402
from unihome.platforms.haier import (  # noqa: E402
    INFO_HEARTBEAT,
    INFO_HEARTBEAT_RESP,
    HaierLanConfig,
    HaierLanTransport,
)
from unihome.platforms.haier.protocol import HaierProtocolError  # noqa: E402
from unihome.platforms.haier.uss import (  # noqa: E402
    EPP_CMD_GET_ALL,
    EPP_FRAME_TYPE_REFUSED,
    FLAG_BIZ_ENCRYPTED,
    INFO_BIZ,
    INFO_HELLO_DONE,
    INFO_HELLO_DONE_RESP,
    INFO_HELLO_RESP,
    TYPE_BYTE_V2,
    biz_decrypt,
    biz_encrypt,
    build_epp_frame,
    decode_uss,
    encode_uss,
)
from unihome.transports.base import TransportError  # noqa: E402

_TEST_KEY = "00112233445566778899aabbccddeeff"
_SAMPLE_WORDS = bytes.fromhex(
    "3114021e000303e8000000000000080019140019000000000000222200000000000000004bc500002279000000030000"
)


async def _wait_until(pred, *, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() >= deadline:
            raise TimeoutError("condition not met before timeout")
        await asyncio.sleep(0.01)


async def _start_persistent_uss_server():
    words = bytearray(_SAMPLE_WORDS)
    stats: dict[str, Any] = {
        "connections": 0,
        "queries_4d01": 0,
        "cmd_5d00": 0,
        "heartbeats": 0,
        "refuse_next": False,
        "writers": [],
    }
    sess_id = 5150
    biz_sn = 300

    def _status_blob(ft: int = 0x06) -> bytes:
        epp = build_epp_frame(ft, b"\x6d\x01", bytes(words))
        prefix = bytes.fromhex("00002715000000004e56010000030200000401" + "00" * 59)
        return prefix + struct.pack(">H", len(epp)) + epp

    async def push_current_temp(temp_c: int) -> None:
        words[0] = temp_c & 0xFF
        ct = biz_encrypt(1, _status_blob(0x06), _TEST_KEY)
        pkt = encode_uss(INFO_BIZ, 0, ct, type_byte=TYPE_BYTE_V2, flag=FLAG_BIZ_ENCRYPTED, session=sess_id)
        for w in list(stats["writers"]):
            if not w.is_closing():
                w.write(pkt)
                await w.drain()

    async def drop_active() -> None:
        for w in list(stats["writers"]):
            if not w.is_closing():
                w.close()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        stats["connections"] += 1
        stats["writers"].append(writer)
        buf = bytearray()
        speak = TYPE_BYTE_V2
        try:
            while True:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                while buf:
                    try:
                        msg, consumed = decode_uss(bytes(buf))
                    except HaierProtocolError as err:
                        if "incomplete" in str(err):
                            break
                        return
                    del buf[:consumed]
                    if msg.info_type == 0:
                        writer.write(
                            encode_uss(
                                INFO_HELLO_RESP,
                                msg.sn,
                                struct.pack(">II", 1, 5132),
                                type_byte=speak,
                                session=sess_id,
                            )
                        )
                        await writer.drain()
                    elif msg.info_type == INFO_HELLO_DONE:
                        done_ct = biz_encrypt(1, struct.pack(">I", biz_sn), _TEST_KEY)
                        push_ct = biz_encrypt(1, _status_blob(0x06), _TEST_KEY)
                        writer.write(
                            encode_uss(
                                INFO_HELLO_DONE_RESP,
                                msg.sn,
                                done_ct,
                                type_byte=speak,
                                session=sess_id,
                            )
                            + encode_uss(
                                INFO_BIZ,
                                0,
                                push_ct,
                                type_byte=speak,
                                flag=FLAG_BIZ_ENCRYPTED,
                                session=sess_id,
                            )
                        )
                        await writer.drain()
                    elif msg.info_type == INFO_HEARTBEAT:
                        stats["heartbeats"] += 1
                        writer.write(
                            encode_uss(
                                INFO_HEARTBEAT_RESP,
                                msg.sn,
                                b"",
                                type_byte=speak,
                                session=sess_id,
                            )
                        )
                        await writer.drain()
                    elif msg.info_type == INFO_BIZ:
                        _, body = biz_decrypt(msg.payload, _TEST_KEY)
                        at = body.find(b"\xff\xff")
                        assert at >= 0
                        cmd = body[at + 10 : at + 12]
                        arg = struct.unpack_from(">H", body, at + 12)[0] if len(body) >= at + 15 else 0
                        if cmd == EPP_CMD_GET_ALL:
                            stats["queries_4d01"] += 1
                            ct = biz_encrypt(1, _status_blob(0x02), _TEST_KEY)
                        elif stats["refuse_next"]:
                            stats["refuse_next"] = False
                            ref = build_epp_frame(EPP_FRAME_TYPE_REFUSED, b"\x00\x00")
                            blob = (
                                bytes.fromhex("00002715000000004e56010000030200000401" + "00" * 59)
                                + struct.pack(">H", len(ref))
                                + ref
                            )
                            ct = biz_encrypt(1, blob, _TEST_KEY)
                        elif cmd == b"\x5d\x00":
                            stats["cmd_5d00"] += 1
                            if arg:
                                words[45] |= 0x01
                            else:
                                words[45] &= ~0x01
                            ct = biz_encrypt(1, _status_blob(0x02), _TEST_KEY)
                        elif cmd == b"\x5d\x01":
                            words[1] = arg & 0xFF
                            ct = biz_encrypt(1, _status_blob(0x02), _TEST_KEY)
                        else:
                            ct = biz_encrypt(1, _status_blob(0x02), _TEST_KEY)
                        writer.write(
                            encode_uss(
                                INFO_BIZ,
                                0,
                                ct,
                                type_byte=speak,
                                flag=FLAG_BIZ_ENCRYPTED,
                                session=sess_id,
                            )
                        )
                        await writer.drain()
        finally:
            if writer in stats["writers"]:
                stats["writers"].remove(writer)
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1], stats, push_current_temp, drop_active


@pytest.mark.asyncio
async def test_persistent_haier_session_push_write_heartbeat_and_reconnect() -> None:
    server, port, stats, push_temp, drop_active = await _start_persistent_uss_server()
    bus = EventBus()
    prop_events: list[PropValue] = []
    bus.subscribe(PROP, prop_events.append)

    did = "haier:04E229A94F38"
    cfg = HaierLanConfig(
        host="127.0.0.1",
        port=port,
        mac="04E229A94F38",
        key=_TEST_KEY,
        protocol="uss",
        timeout=1.5,
    )
    tr = HaierLanTransport(bus, [cfg], keepalive_s=0.3)
    try:
        await tr.start()
        assert tr.supports_push is True
        await _wait_until(lambda: tr.has_push(did) and stats["heartbeats"] >= 1)
        assert stats["connections"] == 1
        assert tr.health.rtt_ms_ewma is not None and tr.health.rtt_ms_ewma < 200.0

        # Repeated get_props read from live cached push state in <10ms on same TCP socket.
        t0 = time.monotonic()
        pvs = await tr.get_props([PropKey(did, 2, 3), PropKey(did, 2, 4)])
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        assert [p.value for p in pvs] == [50.0, 49.0]
        assert elapsed_ms < 20.0
        assert stats["connections"] == 1

        # Ping uses INFO_HEARTBEAT (0xEA64 -> 0xEA65) over the persistent socket.
        hb_before = stats["heartbeats"]
        rtt = await tr.ping(did)
        assert rtt >= 0.0 and stats["heartbeats"] >= hb_before + 1

        # Write reuses the exact same persistent TCP socket (connections stays 1).
        await tr.set_props([PropValue(PropKey(did, 2, 3), 56.0)])
        pvs2 = await tr.get_props([PropKey(did, 2, 3)])
        assert pvs2[0].value == 56.0
        assert stats["connections"] == 1
        assert any(pv.key == PropKey(did, 2, 3) and pv.value == 56.0 for pv in prop_events)

        # Idempotent power=True write when already ON is short-circuited without sending 5D00;
        # changing power=False DOES send 5D00 over the same socket.
        idemp_res = await tr.set_props([PropValue(PropKey(did, 2, 1), True)])
        assert idemp_res[0].value is True
        assert stats["cmd_5d00"] == 0
        await tr.set_props([PropValue(PropKey(did, 2, 1), False)])
        assert stats["cmd_5d00"] == 1
        pvs_off = await tr.get_props([PropKey(did, 2, 1)])
        assert pvs_off[0].value is False
        assert stats["connections"] == 1

        # Unsolicited device push updates EventBus and cached get_props immediately.
        prop_events.clear()
        await push_temp(52)
        await _wait_until(lambda: any(pv.key == PropKey(did, 2, 4) and pv.value == 52.0 for pv in prop_events))
        pvs3 = await tr.get_props([PropKey(did, 2, 4)])
        assert pvs3[0].value == 52.0

        # Keepalive sends 4D01 periodically without opening new connections.
        await asyncio.sleep(0.45)
        assert stats["queries_4d01"] >= 1
        assert stats["connections"] == 1

        # Outbound command refusal rolls back optimistic pending value.
        stats["refuse_next"] = True
        with pytest.raises(TransportError, match="refused"):
            await tr.set_props([PropValue(PropKey(did, 2, 3), 65.0)])
        pvs4 = await tr.get_props([PropKey(did, 2, 3)])
        assert pvs4[0].value == 56.0

        # Auto-reconnect restores persistent push session after socket drop.
        await drop_active()
        await _wait_until(lambda: stats["connections"] >= 2 and tr.has_push(did), timeout=3.5)
    finally:
        await tr.stop()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_async_poll_once_does_not_mask_other_miio_lan_transports() -> None:
    zh_like = SimpleNamespace(
        kind=TransportKind.MIIO_LAN,
        supports_push=True,
        health=SimpleNamespace(connected=True),
        has_push=lambda did: did == "zh:1",
        can_reach=lambda did: did == "zh:1",
    )
    wide_push_miio = SimpleNamespace(
        kind=TransportKind.MIIO_LAN,
        supports_push=True,
        health=SimpleNamespace(connected=True),
        can_reach=lambda did: did == "wide:1",
    )
    non_push_miio = SimpleNamespace(
        kind=TransportKind.MIIO_LAN,
        supports_push=False,
        health=SimpleNamespace(connected=True),
        can_reach=lambda did: did == "other:1",
    )

    refreshed: list[str] = []

    async def fake_refresh(did: str) -> None:
        refreshed.append(did)

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt._poll_interval = 60
    rt._poll_backoff = {}
    rt._meter_poll_at = {}
    rt.last_seen = {}
    rt.excluded = set()
    rt._meter_keys = lambda _did: []
    rt.stack = SimpleNamespace(
        transports=[zh_like, wide_push_miio, non_push_miio],
        router=SimpleNamespace(push_sources=lambda _did: []),
    )
    rt.hub = SimpleNamespace(
        devices={"zh:1": object(), "wide:1": object(), "other:1": object()},
        sources=lambda _did: {TransportKind.MIIO_LAN},
        refresh=fake_refresh,
    )

    assert await rt.async_poll_once() == 1
    assert refreshed == ["other:1"]


@pytest.mark.asyncio
async def test_latency_store_filters_stale_haier_seeds() -> None:
    hass = HomeAssistant()
    hass.data.setdefault("_stores", {})["unihome.latency_seeds"] = {
        "seeds": {
            "haier:04E229A94F38": {"miio_lan#2": 1832.57},
            "haier:fast": {"miio_lan#2": 42.5},
            "zh:1": {"miio_lan#3": 0.5},
        }
    }
    captured: list[dict[str, dict[str, Any]]] = []
    router = SimpleNamespace(
        seed_latencies=lambda filtered: captured.append(filtered) or sum(len(v) for v in filtered.values())
    )
    count = await latency_store.async_load_seeds(hass, router)
    assert count == 2
    assert captured == [
        {
            "haier:fast": {"miio_lan#2": 42.5},
            "zh:1": {"miio_lan#3": 0.5},
        }
    ]
    assert Path("unihome/platforms/haier/uss.py").is_file()
