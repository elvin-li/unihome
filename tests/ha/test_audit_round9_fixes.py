"""Offline non-socket unit tests for Round 9 audit fixes."""
from __future__ import annotations

import asyncio
import base64
import io
import json
from types import SimpleNamespace
from typing import Any
import zipfile

import aiohttp
import pytest

from unihome.platforms.homeconnect import cloud as hc_cloud
from unihome.platforms.homeconnect import protocol as hc_proto
from unihome.platforms.homeconnect.client import HomeConnectConfig, HomeConnectLanClient
from unihome.platforms.homeconnect.protocol import (
    DEFAULT_AES_PORT,
    DEFAULT_TLS_PORT,
    HCMessage,
    HomeConnectProtocolError,
    _profile_record_from_json,
    parse_profile_upload,
)
from unihome.transports.cloud.api import CloudApi, CloudError


def _fake_jwt(sub: str = "hc-user-1") -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"none"}').decode("ascii").rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps({"sub": sub}).encode("utf-8")).decode("ascii").rstrip("=")
    return f"{hdr}.{body}.sig"


class _FakeResp:
    def __init__(self, status: int, payload: Any = None, raw: bytes = b"") -> None:
        self.status = status
        self._payload = payload
        self._raw = raw
        self.content = self

    async def __aenter__(self) -> _FakeResp:
        return self

    async def __aexit__(self, *_args: Any) -> bool:
        return False

    async def json(self, content_type: Any = None) -> Any:
        return self._payload

    async def read(self, n: int = -1) -> bytes:
        return self._raw if n < 0 else self._raw[:n]


class _RecordingSession:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.closed = False

    def post(self, url: str, **kwargs: Any) -> _FakeResp:
        self.calls.append(("POST", url, kwargs.get("timeout")))
        return _FakeResp(200, {"access_token": _fake_jwt()})

    def get(self, url: str, **kwargs: Any) -> _FakeResp:
        self.calls.append(("GET", url, kwargs.get("timeout")))
        if url.endswith("/paired-appliances"):
            return _FakeResp(
                200,
                {
                    "appliances": [
                        {
                            "haId": "BOSCH-DW-01",
                            "mac": "AA:BB:CC:DD:EE:FF",
                            "brand": "BOSCH",
                            "haType": "Dishwasher",
                            "vib": "SMV6ZCX42E",
                        }
                    ]
                },
            )
        if url.endswith("/encryption-information"):
            return _FakeResp(200, {"tls": {"key": "00112233445566778899aabbccddeeff"}})
        return _FakeResp(404)

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_homeconnect_cloud_external_session_applies_request_timeout() -> None:
    sess = _RecordingSession()
    profiles = await hc_cloud.async_fetch_cloud_profiles(
        "raw-auth-code",
        "verifier-123",
        "CN",
        session=sess,  # type: ignore[arg-type]
        timeout=7.5,
    )
    assert len(profiles) == 1
    assert profiles[0]["ha_id"] == "BOSCH-DW-01"
    assert sess.closed is False
    assert len(sess.calls) == 4
    for method, _url, req_timeout in sess.calls:
        assert method in ("POST", "GET")
        assert isinstance(req_timeout, aiohttp.ClientTimeout)
        assert req_timeout.total == 7.5


def test_cloud_api_python_fallback_wraps_corrupt_json_as_cloud_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("unihome.core.native.get_native_core", lambda: SimpleNamespace())

    with pytest.raises(CloudError, match="device_list: undecodable reply"):
        CloudApi.parse_device_list_page_bytes(b"{not-valid-json")

    with pytest.raises(CloudError, match="prop/get: undecodable reply"):
        CloudApi._parse_prop_rows(b"{not-valid-json")


class _ScriptedWs:
    def __init__(self, init_msg: HCMessage, replies: dict[str, HCMessage] | None = None) -> None:
        self.closed = False
        self._q: asyncio.Queue[SimpleNamespace] = asyncio.Queue()
        self._replies = replies or {}
        self._q.put_nowait(SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=init_msg.dump()))

    async def send_str(self, data: str) -> None:
        req = json.loads(data)
        res = req.get("resource")
        if req.get("action") != "RESPONSE" and res in self._replies:
            tpl = self._replies[res]
            rsp = HCMessage(
                sid=req.get("sID"),
                msg_id=req.get("msgID"),
                resource=res,
                version=tpl.version,
                action="RESPONSE",
                data=tpl.data,
                code=tpl.code,
            )
            self._q.put_nowait(SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=rsp.dump()))

    async def send_bytes(self, _data: bytes) -> None:
        return None

    async def receive(self, timeout: float | None = None) -> SimpleNamespace:
        if timeout is None:
            return await self._q.get()
        return await asyncio.wait_for(self._q.get(), timeout=timeout)

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._q.put_nowait(SimpleNamespace(type=aiohttp.WSMsgType.CLOSED, data="closed"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_data",
    [
        ["not-a-dict"],
        [{"edMsgID": True}],
        [{"edMsgID": "not-an-int"}],
    ],
)
async def test_homeconnect_client_rejects_malformed_init_frame_with_protocol_error(
    bad_data: list[Any],
) -> None:
    init_msg = HCMessage(sid=1, msg_id=10, resource="/ei/initialValues", version=1, action="POST", data=bad_data)
    ws = _ScriptedWs(init_msg)

    async def _connect(_url: str, **_kwargs: Any) -> _ScriptedWs:
        return ws

    cfg = HomeConnectConfig(
        host="192.0.2.10",
        psk="00112233445566778899aabbccddeeff",
        timeout=1.0,
    )
    client = HomeConnectLanClient(cfg, ws_connect=_connect)
    with pytest.raises(HomeConnectProtocolError):
        await client.connect()
    assert ws.closed is True


@pytest.mark.asyncio
async def test_homeconnect_client_ignores_non_mapping_info_rows() -> None:
    init_msg = HCMessage(
        sid=42,
        msg_id=10,
        resource="/ei/initialValues",
        version=2,
        action="POST",
        data=[{"edMsgID": 100}],
    )
    replies = {
        "/ci/services": HCMessage(
            data=[
                {"service": "ci", "version": 2},
                {"service": "iz", "version": 1},
                {"service": "bad", "version": "nope"},
                {"service": "bool_ver", "version": True},
            ]
        ),
        "/ci/authentication": HCMessage(data=[]),
        "/iz/info": HCMessage(data=["not-a-mapping"]),
        "/ro/allMandatoryValues": HCMessage(data=[{"uid": 527, "value": 1}]),
    }
    ws = _ScriptedWs(init_msg, replies)

    async def _connect(_url: str, **_kwargs: Any) -> _ScriptedWs:
        return ws

    cfg = HomeConnectConfig(
        host="192.0.2.11",
        psk="00112233445566778899aabbccddeeff",
        timeout=1.0,
    )
    client = HomeConnectLanClient(cfg, ws_connect=_connect)
    try:
        vals = await client.connect()
        assert vals == [{"uid": 527, "value": 1}]
        assert client.service_versions == {"ci": 2, "iz": 1}
        assert client.device_info == {}
    finally:
        await client.close()


def test_homeconnect_profile_record_sanitizes_invalid_ports() -> None:
    base = {"haId": "DEV-1", "key": "00112233445566778899aabbccddeeff"}
    for bad_port in ("abc", True, 0, -5, 70000):
        rec_tls = _profile_record_from_json({**base, "port": bad_port})
        assert rec_tls is not None
        assert rec_tls["port"] == DEFAULT_TLS_PORT

        rec_aes = _profile_record_from_json({**base, "iv": "00112233445566778899aabbccddeeff", "port": bad_port})
        assert rec_aes is not None
        assert rec_aes["port"] == DEFAULT_AES_PORT

    rec_valid = _profile_record_from_json({**base, "port": "8443"})
    assert rec_valid is not None
    assert rec_valid["port"] == 8443


def test_homeconnect_parse_profile_upload_blocks_spoofed_zip_sizes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Shrink MAX_PROFILE_UPLOAD_BYTES so max_uncomp = 4096 bytes in this test.
    monkeypatch.setattr(hc_proto, "MAX_PROFILE_UPLOAD_BYTES", 1024)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("a.json", '{"haId":"A","key":"k","pad":"' + ("x" * 2500) + '"}')
        zf.writestr("b.json", '{"haId":"B","key":"k","pad":"' + ("y" * 2500) + '"}')
    raw_zip = buf.getvalue()
    assert len(raw_zip) < 1024

    with pytest.raises(HomeConnectProtocolError, match="uncompressed size exceeds limit"):
        parse_profile_upload(raw_zip, "profiles.zip")

    # Also verify crafted ZIP headers reporting file_size=0 cannot bypass cumulative cap.
    class _SpoofedZipFile:
        def __init__(self, _bio: Any) -> None:
            self._entries = {
                "a.json": b'{"haId":"A","key":"k","pad":"' + (b"x" * 2500) + b'"}',
                "b.json": b'{"haId":"B","key":"k","pad":"' + (b"y" * 2500) + b'"}',
            }

        def __enter__(self) -> _SpoofedZipFile:
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

        def infolist(self) -> list[SimpleNamespace]:
            return [SimpleNamespace(filename=name, file_size=0) for name in self._entries]

        def open(self, info: SimpleNamespace) -> io.BytesIO:
            return io.BytesIO(self._entries[info.filename])

    monkeypatch.setattr(hc_proto.zipfile, "ZipFile", _SpoofedZipFile)
    with pytest.raises(HomeConnectProtocolError, match="uncompressed size exceeds limit"):
        parse_profile_upload(raw_zip, "profiles.zip")
