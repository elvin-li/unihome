"""Tests for Haier uSS passive-first fast read, RTT EWMA, and platform path labels."""

from __future__ import annotations

import asyncio
from pathlib import Path
import struct
import time
from types import SimpleNamespace

import pytest

from custom_components.unihome.runtime import UniHomeRuntime
from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.platforms.haier import HaierLanConfig, HaierLanTransport
from unihome.platforms.haier.protocol import HaierProtocolError
from unihome.platforms.haier.uss import (
    EPP_CMD_GET_ALL,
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
    uss_read_status,
)

_TEST_KEY = "00112233445566778899aabbccddeeff"
_SAMPLE_WORDS = bytes.fromhex(
    "3114021e000303e8000000000000080019140019000000000000222200000000000000004bc500002279000000030000"
)


def _status_blob(ft: int = 0x06) -> bytes:
    epp = build_epp_frame(ft, b"\x6d\x01", _SAMPLE_WORDS)
    prefix = bytes.fromhex("00002715000000004e56010000030200000401" + "00" * 59)
    return prefix + struct.pack(">H", len(epp)) + epp


async def _start_push_or_pull_uss_server(*, auto_push: bool):
    queries_seen = 0

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal queries_seen
        buf = bytearray()
        sess = 4242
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
                            encode_uss(INFO_HELLO_RESP, msg.sn, struct.pack(">II", 1, 5132), session=sess)
                        )
                        await writer.drain()
                    elif msg.info_type == INFO_HELLO_DONE:
                        done_ct = biz_encrypt(1, struct.pack(">I", 777), _TEST_KEY)
                        writer.write(
                            encode_uss(
                                INFO_HELLO_DONE_RESP,
                                msg.sn,
                                done_ct,
                                type_byte=TYPE_BYTE_V2,
                                session=sess,
                            )
                        )
                        if auto_push:
                            push_ct = biz_encrypt(1, _status_blob(0x06), _TEST_KEY)
                            writer.write(
                                encode_uss(
                                    INFO_BIZ,
                                    0,
                                    push_ct,
                                    type_byte=TYPE_BYTE_V2,
                                    flag=FLAG_BIZ_ENCRYPTED,
                                    session=sess,
                                )
                            )
                        await writer.drain()
                    elif msg.info_type == INFO_BIZ:
                        queries_seen += 1
                        _, body = biz_decrypt(msg.payload, _TEST_KEY)
                        at = body.find(b"\xff\xff")
                        if at >= 0 and body[at + 10 : at + 12] == EPP_CMD_GET_ALL:
                            ct = biz_encrypt(1, _status_blob(0x02), _TEST_KEY)
                            writer.write(
                                encode_uss(
                                    INFO_BIZ,
                                    0,
                                    ct,
                                    type_byte=TYPE_BYTE_V2,
                                    flag=FLAG_BIZ_ENCRYPTED,
                                    session=sess,
                                )
                            )
                            await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1], lambda: queries_seen


@pytest.mark.asyncio
async def test_passive_first_uss_read_avoids_4d01_when_push_arrives() -> None:
    server, port, count_fn = await _start_push_or_pull_uss_server(auto_push=True)
    try:
        t0 = time.monotonic()
        attrs, kv = await uss_read_status(
            "127.0.0.1", "04E229A94F38", _TEST_KEY, port=port, timeout=2.0
        )
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        assert kv == 5132
        assert attrs["current_temp"] == 49.0
        assert attrs["work_status"] == "保温"
        assert count_fn() == 0
        assert elapsed_ms < 450.0
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_passive_first_uss_read_falls_back_to_4d01_when_silent() -> None:
    server, port, count_fn = await _start_push_or_pull_uss_server(auto_push=False)
    try:
        attrs, kv = await uss_read_status(
            "127.0.0.1", "04E229A94F38", _TEST_KEY, port=port, timeout=2.5
        )
        assert kv == 5132
        assert attrs["target_temp"] == 50.0
        assert count_fn() == 1
    finally:
        server.close()
        await server.wait_closed()


def test_haier_instance_id_and_runtime_transport_labels() -> None:
    bus = EventBus()
    ht = HaierLanTransport(bus, [HaierLanConfig(host="10.0.0.88", mac="04E229A94F38")])
    assert ht.health.instance_id == "haier:10.0.0.88:56800"

    zh_t = SimpleNamespace(
        kind=TransportKind.MIIO_LAN,
        health=SimpleNamespace(
            instance_id="zhonghong:10.0.0.10:9999",
            connected=True,
            state="connected",
            rtt_ms_ewma=1.1,
            errors=0,
            last_error="",
            last_error_type="",
        ),
        supports_push=True,
        can_reach=lambda _did: False,
    )
    haier_t = SimpleNamespace(
        kind=TransportKind.MIIO_LAN,
        health=SimpleNamespace(
            instance_id="haier:10.0.0.88:56800",
            connected=True,
            state="connected",
            rtt_ms_ewma=95.0,
            errors=0,
            last_error="",
            last_error_type="",
        ),
        supports_push=False,
        can_reach=lambda _did: False,
    )
    miio_t = SimpleNamespace(
        kind=TransportKind.MIIO_LAN,
        health=SimpleNamespace(
            instance_id="",
            connected=True,
            state="connected",
            rtt_ms_ewma=12.0,
            errors=0,
            last_error="",
            last_error_type="",
        ),
        supports_push=False,
        can_reach=lambda _did: False,
    )

    fake_rt = SimpleNamespace(
        excluded=set(),
        hub=SimpleNamespace(devices={}),
        stack=SimpleNamespace(transports=[miio_t, haier_t, zh_t]),
        _router_transports=lambda: [("miio_lan", miio_t), ("miio_lan#2", haier_t), ("miio_lan#3", zh_t)],
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("custom_components.unihome.core.stack_adapter.health_rows", lambda _st: [])
        rows = UniHomeRuntime.transport_rows(fake_rt)  # type: ignore[arg-type]

    by_name = {r["name"]: r for r in rows}
    assert by_name["miio_lan"]["label"] == "miio_lan"
    assert by_name["miio_lan#2"]["label"] == "haier"
    assert by_name["miio_lan#3"]["label"] == "zhonghong"

    js = Path("custom_components/unihome/frontend/unihome-panel.js").read_text(encoding="utf-8")
    assert 'haier:"海尔本地直连"' in js
    assert 'zhonghong:"中弘空调网关"' in js
