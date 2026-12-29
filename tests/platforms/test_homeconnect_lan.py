"""Tests for native Bosch / Siemens Home Connect LAN protocol, OAuth PKCE, converter & transport."""
from __future__ import annotations



import asyncio
import base64
import io
import json
import ssl
import zipfile
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import aiohttp
import pytest

from unihome.core.bus import EventBus, PROP
from unihome.core.types import ActionCall, PropKey, PropValue
from unihome.platforms.homeconnect import converter as hc_conv
from unihome.platforms.homeconnect.client import HomeConnectConfig, HomeConnectLanClient
from unihome.platforms.homeconnect.cloud import decode_jwt_sub, extract_oauth_code, start_oauth_pkce
from unihome.platforms.homeconnect.protocol import (
    DECRYPT_DIRECTION,
    ENCRYPT_DIRECTION,
    HCAesCipher,
    HCMessage,
    HomeConnectAuthError,
    build_psk_ssl_context,
    decode_b64_key,
    parse_hc_message,
    parse_profile_upload,
)
from unihome.platforms.homeconnect.transport import HomeConnectTransport
class _PairCipher:
    """Test double that swaps E/C directions so client encrypts match server decrypts."""

    def __init__(self, psk64: str, iv64: str) -> None:
        self.tx_to_client = HCAesCipher(psk64, iv64)
        self.rx_from_client = HCAesCipher(psk64, iv64)
        # Swap cipher direction constants manually? HCAesCipher uses ENCRYPT_DIRECTION on encrypt().
        # Use direct HMAC matching ENCRYPT_DIRECTION on rx verification and DECRYPT_DIRECTION on tx.
        import hmac as _hmac
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        psk = decode_b64_key(psk64)
        iv = decode_b64_key(iv64)
        enckey = _hmac.digest(psk, b"ENC", "sha256")
        self._iv = iv
        self._mackey = _hmac.digest(psk, b"MAC", "sha256")
        self._enc = Cipher(algorithms.AES(enckey), modes.CBC(iv)).encryptor()
        self._dec = Cipher(algorithms.AES(enckey), modes.CBC(iv)).decryptor()
        self._last_tx = bytes(16)
        self._last_rx = bytes(16)

    def server_decrypt(self, buf: bytes) -> str:
        import hmac as _hmac

        enc_msg, mac = buf[:-16], buf[-16:]
        expected = _hmac.digest(self._mackey, self._iv + ENCRYPT_DIRECTION + self._last_rx + enc_msg, "sha256")[:16]
        assert _hmac.compare_digest(mac, expected)
        self._last_rx = mac
        plain = self._dec.update(enc_msg)
        pad_len = plain[-1]
        return plain[:-pad_len].decode("utf-8")

    def server_encrypt(self, msg: str) -> bytes:
        import hmac as _hmac

        raw = msg.encode("utf-8")
        pad_len = 16 - (len(raw) % 16)
        if pad_len == 1:
            pad_len += 16
        padded = raw + b"\x00" + (b"\x42" * (pad_len - 2)) + bytes([pad_len])
        enc_msg = self._enc.update(padded)
        mac = _hmac.digest(self._mackey, self._iv + DECRYPT_DIRECTION + self._last_tx + enc_msg, "sha256")[:16]
        self._last_tx = mac
        return enc_msg + mac
class _FakeWebSocket:
    def __init__(self, *, aes_pair: _PairCipher | None = None) -> None:
        self.closed = False
        self.sent_msgs: list[HCMessage] = []
        self._rx_queue: asyncio.Queue[Any] = asyncio.Queue()
        self._aes = aes_pair

    def push_server_msg(self, msg: HCMessage) -> None:
        text = msg.dump()
        if self._aes is not None:
            data = self._aes.server_encrypt(text)
            self._rx_queue.put_nowait(SimpleNamespace(type=aiohttp.WSMsgType.BINARY, data=data))
        else:
            self._rx_queue.put_nowait(SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=text))

    async def send_str(self, data: str) -> None:
        self._handle_client_out(parse_hc_message(data))

    async def send_bytes(self, data: bytes) -> None:
        assert self._aes is not None
        self._handle_client_out(parse_hc_message(self._aes.server_decrypt(data)))

    def _handle_client_out(self, m: HCMessage) -> None:
        self.sent_msgs.append(m)
        if m.resource == "/ci/services":
            self.push_server_msg(
                m.respond([{"service": "ei", "version": 2}, {"service": "ro", "version": 1}, {"service": "iz", "version": 1}])
            )
        elif m.resource == "/iz/info":
            self.push_server_msg(m.respond({"brand": "Bosch", "vib": "SJS4HMB99C", "haId": "294050535841001629"}))
        elif m.resource == "/ci/pairableDevices":
            self.push_server_msg(m.respond([]))
        elif m.resource == "/ro/allMandatoryValues":
            self.push_server_msg(
                m.respond([
                    {"uid": 539, "value": 2},     # Power: On
                    {"uid": 552, "value": 3},     # OperationState: Run
                    {"uid": 256, "value": 8196},  # ActiveProgram: Eco50
                    {"uid": 542, "value": 89},    # Progress: 89%
                    {"uid": 544, "value": 720},   # Remaining: 720s
                    {"uid": 527, "value": 1},     # Door: Closed
                ])
            )
        elif m.action in ("POST", "GET"):
            self.push_server_msg(m.respond([]))

    def __aiter__(self):
        return self

    async def receive(self, timeout: float | None = None):
        if timeout is not None:
            return await asyncio.wait_for(self._rx_queue.get(), timeout=timeout)
        return await self._rx_queue.get()

    async def __anext__(self):
        item = await self._rx_queue.get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def close(self) -> None:
        self.closed = True
        self._rx_queue.put_nowait(None)

    async def ping(self, data: bytes = b"") -> None:
        self._rx_queue.put_nowait(SimpleNamespace(type=aiohttp.WSMsgType.PONG, data=data))
def test_bsh_aes_cipher_and_profile_zip_parser():
    psk64 = base64.urlsafe_b64encode(b"A" * 32).decode("ascii").rstrip("=")
    iv64 = base64.urlsafe_b64encode(b"B" * 16).decode("ascii").rstrip("=")
    pair = _PairCipher(psk64, iv64)
    cli_cipher = HCAesCipher(psk64, iv64)

    wire_tx = cli_cipher.encrypt('{"resource":"/ei/initialValues"}', rng=lambda n: b"\x11" * n)
    assert pair.server_decrypt(wire_tx) == '{"resource":"/ei/initialValues"}'

    wire_rx = pair.server_encrypt('{"resource":"/ro/values","action":"NOTIFY"}')
    assert cli_cipher.decrypt(wire_rx) == '{"resource":"/ro/values","action":"NOTIFY"}'

    with pytest.raises(HomeConnectAuthError):
        cli_cipher.decrypt(wire_rx[:-1] + bytes([wire_rx[-1] ^ 0xFF]))

    # Parse namespaced ZIP profile containing FeatureMapping, DeviceDescription, and JSON credentials
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "294050535841001629.json",
            json.dumps({
                "haId": "294050535841001629",
                "brand": "BOSCH",
                "type": "Dishwasher",
                "vib": "SJS4HMB99C",
                "mac": "C8-D7-78-EC-81-EF",
                "connectionType": "TLS",
                "key": psk64,
            }),
        )
        zf.writestr(
            "294050535841001629_FeatureMapping.xml",
            '<featureMappingFile xmlns="http://www.home-connect.com/schemas/FeatureMapping/20140417"><featureDescription><feature refUID="0228">BSH.Common.Status.OperationState</feature><feature refUID="2018">Dishcare.Dishwasher.Program.SteamFresh</feature></featureDescription></featureMappingFile>',
        )
        zf.writestr(
            "294050535841001629_DeviceDescription.xml",
            '<device xmlns="http://www.home-connect.com/schemas/DeviceDescription/20140417"><description><brand>Bosch</brand><vib>SJS4HMB99C</vib></description><status uid="0228" access="read"/><programList><program uid="2018"/></programList></device>',
        )
    parsed = parse_profile_upload(buf.getvalue())
    assert len(parsed) == 1
    rec = parsed[0]
    assert rec["ha_id"] == "294050535841001629"
    assert rec["mac"].upper() == "C8:D7:78:EC:81:EF"
    assert rec["tls"] is True
    assert rec["port"] == 443
    assert rec["features"]["552"]["name"] == "BSH.Common.Status.OperationState"
    assert rec["features"]["8216"]["name"] == "Dishcare.Dishwasher.Program.SteamFresh"
def test_psk_ssl_context_capability():
    psk = b"S" * 32
    if hasattr(ssl.SSLContext, "set_psk_client_callback"):
        ctx = build_psk_ssl_context(psk)
        assert ctx.maximum_version == ssl.TLSVersion.TLSv1_2
    else:
        with pytest.raises(HomeConnectAuthError, match="3.13"):
            build_psk_ssl_context(psk)
def test_singlekey_oauth_pkce_regions_and_jwt():
    cn = start_oauth_pkce("CN")
    assert cn["region"] == "CN"
    assert cn["authorize_url"].startswith("https://api.home-connect.cn/security/oauth/authorize?")
    eu = start_oauth_pkce("EU")
    assert eu["authorize_url"].startswith("https://api.home-connect.com/security/oauth/authorize?")
    assert extract_oauth_code("hcauth://auth/prod?code=abc123&state=xyz") == "abc123"
    assert extract_oauth_code("raw_code") == "raw_code"

    payload = base64.urlsafe_b64encode(json.dumps({"sub": "hc-user-42"}).encode()).decode().rstrip("=")
    assert decode_jwt_sub(f"hdr.{payload}.sig") == "hc-user-42"
@pytest.mark.asyncio
async def test_homeconnect_client_and_transport_tls_and_aes():
    psk64 = base64.urlsafe_b64encode(b"K" * 32).decode("ascii").rstrip("=")
    iv64 = base64.urlsafe_b64encode(b"I" * 16).decode("ascii").rstrip("=")

    # 1. TLS-PSK (:443) Transport lifecycle + push + set_props + call_action
    ws_tls = _FakeWebSocket()
    ws_tls.push_server_msg(HCMessage(sid=77, msg_id=1, resource="/ei/initialValues", version=2, action="POST", data=[{"edMsgID": 100}]))

    async def fake_connect_tls(_url, **_kw):
        return ws_tls

    bus = EventBus()
    props_seen: list[PropValue] = []
    bus.subscribe(PROP, props_seen.append)

    loader = MagicMock()
    loader.prime_doc = MagicMock()
    cfg = HomeConnectConfig(
        host="10.0.0.244",
        port=443,
        psk=psk64,
        tls=True,
        ha_id="294050535841001629",
        mac="C8:D7:78:EC:81:EF",
        name="BOSCH SJS4HMB99C",
        vib="SJS4HMB99C",
    )
    tr = HomeConnectTransport(bus, cfg, spec_loader=loader, ws_connect=fake_connect_tls)
    await tr.start()
    try:
        # Initial poll fetches mandatory values via HomeConnectLanClient.connect()
        await asyncio.sleep(0.05)
        did = "homeconnect:294050535841001629"
        got = { (pv.key.siid, pv.key.piid): pv.value for pv in props_seen if pv.key.did == did }
        assert got[hc_conv.POWER] is True
        assert got[hc_conv.OPERATION_STATE] == "run"
        assert got[hc_conv.PROGRAM] == "Dishcare.Dishwasher.Program.Eco50"
        assert got[hc_conv.PROGRESS] == 89
        assert got[hc_conv.REMAINING_TIME] == 12
        assert got[hc_conv.DOOR_OPEN] is True

        # First request msgID must equal edMsgID (100) per BSH EI v2 header rules
        svc_req = next(m for m in ws_tls.sent_msgs if m.resource == "/ci/services")
        assert svc_req.msg_id == 100
        # Redundant /ci/info, /ni/info, and /ro/allDescriptionChanges skipped when iz is present
        assert not any(m.resource in ("/ci/info", "/ni/info", "/ro/allDescriptionChanges") for m in ws_tls.sent_msgs)
        assert tr.health.rtt_ms_ewma is not None and tr.health.rtt_ms_ewma < 50.0
        ping_ms = await tr.ping(did)
        assert ping_ms < 50.0

        # Control write & action call
        res_set = await tr.set_props([PropValue(PropKey(did, 2, 1), False)])
        assert res_set[0].code == 0
        assert any(m.resource == "/ro/values" and m.action == "POST" for m in ws_tls.sent_msgs)

        act_res = await tr.call_action(ActionCall(did, 2, 1, params=["Dishcare.Dishwasher.Program.Kurz60"]))
        assert act_res["ok"] is True
        assert any(m.resource == "/ro/activeProgram" and m.action == "POST" for m in ws_tls.sent_msgs)

        # Unsolicited NOTIFY push updates Progress to 100 & OperationState to Finished
        ws_tls.push_server_msg(
            HCMessage(
                sid=77,
                msg_id=99,
                resource="/ro/values",
                action="NOTIFY",
                data=[{"uid": 542, "value": 100}, {"uid": 552, "value": 6}],
            )
        )
        await asyncio.sleep(0.05)
        latest = { (pv.key.siid, pv.key.piid): pv.value for pv in props_seen if pv.key.did == did }
        assert latest[hc_conv.PROGRESS] == 100
        assert latest[hc_conv.OPERATION_STATE] == "finished"
    finally:
        await tr.stop()

    # 2. Port-80 AES-CBC WebSocket handshake & encrypted frame flow
    pair = _PairCipher(psk64, iv64)
    ws_aes = _FakeWebSocket(aes_pair=pair)
    ws_aes.push_server_msg(HCMessage(sid=88, msg_id=1, resource="/ei/initialValues", version=1, action="POST", data=[{"edMsgID": 55}]))

    cli_aes = HomeConnectLanClient(
        HomeConnectConfig(host="10.0.0.245", port=80, psk=psk64, iv=iv64, tls=False),
        ws_connect=lambda _u, **_kw: asyncio.sleep(0, result=ws_aes),
    )
    vals = await cli_aes.connect()
    assert any(r["uid"] == 542 and r["value"] == 89 for r in vals)
    await cli_aes.close()
@pytest.mark.asyncio
async def test_homeconnect_entry_options_spec_and_probe_ping() -> None:
    from unihome.core.spec import SpecLoader
    from unihome.platforms.homeconnect import entry_platform_options, probe_homeconnect_lan

    opts = {
        "homeconnect": {
            "enabled": True,
            "devices": [
                {
                    "device_id": "294050535841001629",
                    "host": "192.0.2.244",
                    "psk": base64.b64encode(b"k" * 32).decode("ascii"),
                    "mac": "c8:d7:78:ec:81:ef",
                    "model": "SJS4HMB99C",
                    "brand": "Bosch",
                    "type": "Dishwasher",
                    "name": "Bosch SJS4HMB99C",
                    "features": {"8196": {"name": "Dishcare.Dishwasher.Program.Eco50", "kind": "program"}},
                }
            ],
        }
    }
    norm = entry_platform_options(opts)
    assert norm is not None
    d = norm["transports"]["lan"][0]
    assert d["ha_id"] == "294050535841001629"
    assert d["vib"] == "SJS4HMB99C"
    assert d["brand_name"] == "Bosch"
    assert d["appliance_type"] == "Dishwasher"

    loader = SpecLoader(fetcher=None)
    cfg = HomeConnectConfig(
        host="192.0.2.244",
        psk=d["psk"],
        ha_id=d["ha_id"],
        mac=d["mac"],
        vib=d["vib"],
        brand=d["brand_name"],
        appliance_type=d["appliance_type"],
        features=d["features"],
    )
    tr = HomeConnectTransport(EventBus(), cfg, spec_loader=loader)
    dev_info = (await tr.list_devices())[0]
    assert dev_info.did == "homeconnect:294050535841001629"
    assert dev_info.model == "bosch.dishwasher.sjs4hmb99c"
    resolved = await loader.resolve(dev_info.urn, dev_info.model)
    assert resolved.service(2) is not None

    # probe_homeconnect_lan measures client.ping() RTT rather than slow cold handshake
    class _SlowHandshakeWs(_FakeWebSocket):
        async def send_str(self, payload: str) -> None:
            raw = json.loads(payload)
            if raw.get("resource") == "/ci/services":
                await asyncio.sleep(0.08)
            await super().send_str(payload)

    ws_probe = _SlowHandshakeWs()
    ws_probe.push_server_msg(
        HCMessage(sid=77, msg_id=1, resource="/ei/initialValues", version=2, action="POST", data=[{"edMsgID": 100}])
    )
    res = await probe_homeconnect_lan(
        host="192.0.2.244",
        psk=d["psk"],
        timeout=2.0,
        ws_connect=lambda _u, **_kw: asyncio.sleep(0, result=ws_probe),
    )
    assert res["reachable"] is True and res["authenticated"] is True
    assert res["handshake_ms"] >= 60.0
    assert res["rtt_ms"] < 40.0
@pytest.mark.asyncio
async def test_homeconnect_concurrent_poll_and_write_single_connection() -> None:
    psk64 = base64.urlsafe_b64encode(b"K" * 32).decode("ascii").rstrip("=")
    connect_calls = 0
    sockets: list[_FakeWebSocket] = []

    async def slow_ws_connect(_url: str, **_kw: Any) -> _FakeWebSocket:
        nonlocal connect_calls
        connect_calls += 1
        await asyncio.sleep(0.04)
        ws = _FakeWebSocket()
        ws.push_server_msg(
            HCMessage(sid=77, msg_id=1, resource="/ei/initialValues", version=2, action="POST", data=[{"edMsgID": 100}])
        )
        sockets.append(ws)
        return ws

    cfg = HomeConnectConfig(
        host="192.0.2.244",
        port=443,
        psk=psk64,
        tls=True,
        ha_id="294050535841001629",
        mac="C8:D7:78:EC:81:EF",
        name="BOSCH SJS4HMB99C",
        vib="SJS4HMB99C",
    )
    tr = HomeConnectTransport(EventBus(), cfg, ws_connect=slow_ws_connect)
    did = "homeconnect:294050535841001629"
    dev = tr._devices[did]
    tr._started = True

    try:
        _, res_set, act_res = await asyncio.gather(
            tr._poll_device(dev),
            tr.set_props([PropValue(PropKey(did, 2, 1), False)]),
            tr.call_action(ActionCall(did, 2, 1, params=["Dishcare.Dishwasher.Program.Kurz60"])),
        )
        assert connect_calls == 1
        assert len(sockets) == 1
        assert res_set[0].code == 0
        assert act_res["ok"] is True
        assert any(m.resource == "/ro/values" and m.action == "POST" for m in sockets[0].sent_msgs)
        assert any(m.resource == "/ro/activeProgram" and m.action == "POST" for m in sockets[0].sent_msgs)
    finally:
        await tr.stop()
@pytest.mark.asyncio
async def test_homeconnect_warm_ping_skips_psm_wakeup_spike() -> None:
    psk64 = base64.urlsafe_b64encode(b"K" * 32).decode("ascii").rstrip("=")

    class _PsmWakeupWs(_FakeWebSocket):
        def __init__(self) -> None:
            super().__init__()
            self.ping_calls = 0
            self.delays = [0.055, 0.002, 0.002]

        async def ping(self, data: bytes = b"") -> None:
            idx = self.ping_calls
            self.ping_calls += 1
            delay = self.delays[idx] if idx < len(self.delays) else 0.002
            await asyncio.sleep(delay)
            self._rx_queue.put_nowait(SimpleNamespace(type=aiohttp.WSMsgType.PONG, data=data))

    ws = _PsmWakeupWs()
    ws.push_server_msg(
        HCMessage(sid=77, msg_id=1, resource="/ei/initialValues", version=2, action="POST", data=[{"edMsgID": 100}])
    )
    cli = HomeConnectLanClient(
        HomeConnectConfig(host="192.0.2.244", port=443, psk=psk64, tls=True),
        ws_connect=lambda _u, **_kw: asyncio.sleep(0, result=ws),
    )
    await cli.connect()
    try:
        # Simulate idle link (or cold wakeup spike >= 40 ms): triggers immediate warm follow-up ping
        cli._last_rx_mono -= 5.0
        rtt_ms = await cli.ping(timeout=2.0)
        assert ws.ping_calls == 2
        assert rtt_ms < 25.0

        # Recently active link with fast response only sends 1 ping
        ws.ping_calls = 0
        ws.delays = [0.002]
        cli._last_rx_mono = 1e12  # future monotonic avoids idle trigger
        rtt_warm = await cli.ping(timeout=2.0)
        assert ws.ping_calls == 1
        assert rtt_warm < 25.0
    finally:
        await cli.close()
@pytest.mark.asyncio
async def test_homeconnect_reconnect_uses_v1_for_ci_services() -> None:
    psk64 = base64.urlsafe_b64encode(b"K" * 32).decode("ascii").rstrip("=")
    sockets: list[_FakeWebSocket] = []

    class _V1ServicesWs(_FakeWebSocket):
        def _handle_client_out(self, m: HCMessage) -> None:
            self.sent_msgs.append(m)
            if m.resource == "/ci/services":
                if m.version != 1:
                    self.push_server_msg(
                        HCMessage(
                            sid=m.sid,
                            msg_id=m.msg_id,
                            resource=m.resource,
                            version=m.version,
                            action="RESPONSE",
                            code=404,
                        )
                    )
                    return
                self.push_server_msg(
                    m.respond([
                        {"service": "ci", "version": 3},
                        {"service": "ei", "version": 2},
                        {"service": "ro", "version": 1},
                    ])
                )
                return
            self.sent_msgs.pop()
            super()._handle_client_out(m)

    async def ws_connect(_url: str, **_kw: Any) -> _FakeWebSocket:
        ws = _V1ServicesWs()
        ws.push_server_msg(
            HCMessage(sid=77, msg_id=1, resource="/ei/initialValues", version=2, action="POST", data=[{"edMsgID": 100}])
        )
        sockets.append(ws)
        return ws

    cli = HomeConnectLanClient(
        HomeConnectConfig(host="192.0.2.244", port=443, psk=psk64, tls=True),
        ws_connect=ws_connect,
    )
    try:
        vals1 = await cli.connect()
        assert vals1
        assert cli.service_versions["ci"] == 3

        await cli.close()
        assert cli.service_versions == {}

        vals2 = await cli.connect()
        assert vals2
        assert len(sockets) == 2
        svc_msgs2 = [m for m in sockets[1].sent_msgs if m.resource == "/ci/services"]
        assert len(svc_msgs2) == 1
        assert svc_msgs2[0].version == 1
    finally:
        await cli.close()
@pytest.mark.asyncio
async def test_homeconnect_sleep_friendly_background_keepalive() -> None:
    psk64 = base64.urlsafe_b64encode(b"K" * 32).decode("ascii").rstrip("=")

    class _PsmWs(_FakeWebSocket):
        def __init__(self) -> None:
            super().__init__()
            self.ping_calls = 0
            self.delay = 0.002

        async def ping(self, data: bytes = b"") -> None:
            self.ping_calls += 1
            await asyncio.sleep(self.delay)
            self._rx_queue.put_nowait(SimpleNamespace(type=aiohttp.WSMsgType.PONG, data=data))

    cfg = HomeConnectConfig(host="192.0.2.244", port=443, psk=psk64, tls=True, ha_id="294050535841001629")
    assert cfg.poll_interval == 120.0

    ws = _PsmWs()
    ws.push_server_msg(
        HCMessage(sid=77, msg_id=1, resource="/ei/initialValues", version=2, action="POST", data=[{"edMsgID": 100}])
    )
    tr = HomeConnectTransport(EventBus(), cfg, ws_connect=lambda _u, **_kw: asyncio.sleep(0, result=ws))
    did = "homeconnect:294050535841001629"
    dev = tr._devices[did]
    cli = dev.meta["client"]
    tr._started = True
    try:
        # First poll connects while appliance is awake and records true awake RTT (<25ms)
        await tr._poll_device(dev)
        assert ws.ping_calls == 1
        assert tr.health.rtt_ms_ewma is not None and tr.health.rtt_ms_ewma < 25.0

        # Recent push/traffic skips background keepalive PING completely
        ws.ping_calls = 0
        await tr._poll_device(dev)
        assert ws.ping_calls == 0

        # Idle past threshold sends only 1 PING (warm_probe=False) and does not pollute awake EWMA with PSM spike
        cli._last_rx_mono -= 130.0
        ws.delay = 0.06
        await tr._poll_device(dev)
        assert ws.ping_calls == 1
        assert tr.health.rtt_ms_ewma < 25.0
    finally:
        await tr.stop()
def test_homeconnect_pause_does_not_fallback_to_child_lock_uid524() -> None:
    conv = hc_conv.HomeConnectConverter(features={})
    dev = hc_conv.device_info("homeconnect:1", host="192.0.2.244")
    assert conv.encode_action(ActionCall("homeconnect:1", *hc_conv.ACT_PAUSE_PROGRAM), device=dev) is None
def test_homeconnect_entry_platform_options_dedups_ip_and_mdns_same_ha_id() -> None:
    from unihome.platforms.homeconnect import entry_platform_options

    psk64 = base64.b64encode(b"k" * 32).decode("ascii")
    opts = {
        "homeconnect": {
            "enabled": True,
            "devices": [
                {
                    "host": "192.0.2.244",
                    "psk": psk64,
                    "device_id": "294050535841001629",
                    "mac": "c8:d7:78:ec:81:ef",
                    "tls": True,
                },
                {
                    "host": "bosch-dishwasher-294050535841001629.local",
                    "psk": psk64,
                    "ha_id": "294050535841001629",
                    "device_id": "294050535841001629",
                    "mac": "c8:d7:78:ec:81:ef",
                    "vib": "SJS4HMB99C",
                    "appliance_type": "Dishwasher",
                    "brand": "Bosch",
                    "tls": True,
                },
                {
                    "host": "192.0.2.245",
                    "psk": psk64,
                    "ha_id": "294050535841009999",
                    "vib": "SJS4HMB99C",
                    "appliance_type": "Dishwasher",
                    "brand": "Bosch",
                    "tls": True,
                },
            ],
        }
    }
    norm = entry_platform_options(opts)
    assert norm is not None
    lan = norm["transports"]["lan"]
    assert len(lan) == 2
    assert lan[0]["host"] == "192.0.2.244"
    assert lan[0]["ha_id"] == "294050535841001629"
    assert lan[0]["vib"] == "SJS4HMB99C"
    assert lan[1]["ha_id"] == "294050535841009999"
    assert lan[1]["host"] == "192.0.2.245"
@pytest.mark.asyncio
async def test_homeconnect_client_connect_uses_threaded_resolver_and_strips_ssl_repr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UNIHOME_DISABLE_IO_HUB", "1")
    psk64 = base64.b64encode(b"k" * 32).decode("ascii")
    captured_connectors: list[aiohttp.TCPConnector] = []

    class _FakeSession:
        def __init__(self, *, connector: aiohttp.TCPConnector | None = None, **_kw: Any) -> None:
            if connector is not None:
                captured_connectors.append(connector)
            self._connector = connector

        async def ws_connect(self, _url: str, **_kw: Any) -> Any:
            raise OSError(
                "Cannot connect to host bosch-dishwasher-294050535841001629.local:443 "
                "ssl:<ssl.SSLContext object at 0x120422090> [Domain name not found]"
            )

        async def close(self) -> None:
            if self._connector is not None:
                await self._connector.close()

    monkeypatch.setattr(aiohttp, "ClientSession", _FakeSession)
    monkeypatch.setattr(
        "unihome.platforms.homeconnect.client.build_psk_ssl_context",
        lambda _psk: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
    )
    cli = HomeConnectLanClient(
        HomeConnectConfig(
            host="bosch-dishwasher-294050535841001629.local",
            port=443,
            psk=psk64,
            tls=True,
        )
    )
    with pytest.raises(ConnectionError) as exc_info:
        await cli.connect()
    await cli.close()

    assert captured_connectors
    assert isinstance(captured_connectors[0]._resolver, aiohttp.ThreadedResolver)
    msg = str(exc_info.value)
    assert "[Domain name not found]" in msg
    assert "SSLContext object at" not in msg


def test_parse_mdns_homeconnect_packet_valid_compression_and_malformed() -> None:
    import socket
    import struct
    from unihome.platforms.homeconnect.protocol import (
        SERVICE_TYPE,
        parse_mdns_homeconnect_packet,
    )

    def _dns_label(name: str) -> bytes:
        out = bytearray()
        for part in name.rstrip(".").split("."):
            b = part.encode("ascii")
            out.append(len(b))
            out.extend(b)
        out.append(0)
        return bytes(out)

    def _txt_rdata(items: list[str]) -> bytes:
        out = bytearray()
        for it in items:
            b = it.encode("utf-8")
            out.append(len(b))
            out.extend(b)
        return bytes(out)

    svc = SERVICE_TYPE.rstrip(".")
    inst = f"Bosch-Dishwasher-010203040506.{svc}"
    host = "bosch-010203040506.local"

    # Build packet with compression pointer in PTR target and SRV/TXT/A records.
    pkt = bytearray(struct.pack("!HHHHHH", 0, 0x8400, 1, 4, 0, 0))
    # Question: _homeconnect._tcp.local. PTR IN
    qname_off = len(pkt)
    pkt.extend(_dns_label(svc))
    pkt.extend(struct.pack("!HH", 12, 1))
    # PTR: _homeconnect._tcp.local. (ptr to qname_off) -> inst
    pkt.extend(struct.pack("!H", 0xC000 | qname_off))
    inst_bytes = _dns_label(inst)
    pkt.extend(struct.pack("!HHIH", 12, 1, 120, len(inst_bytes)))
    inst_off = len(pkt)
    pkt.extend(inst_bytes)
    # SRV: inst (ptr to inst_off) -> port 443, host
    srv_rdata = struct.pack("!HHH", 0, 0, 443) + _dns_label(host)
    pkt.extend(struct.pack("!H", 0xC000 | inst_off))
    pkt.extend(struct.pack("!HHIH", 33, 1, 120, len(srv_rdata)))
    host_off = len(pkt) + 6
    pkt.extend(srv_rdata)
    # TXT: inst (ptr to inst_off)
    txt_rdata = _txt_rdata(["id=010203040506", "mac=AA-BB-CC-DD-EE-FF", "brand=BOSCH", "type=Dishwasher", "vib=SMS6", "tls=1", "vers=1.0"])
    pkt.extend(struct.pack("!H", 0xC000 | inst_off))
    pkt.extend(struct.pack("!HHIH", 16, 1, 120, len(txt_rdata)))
    pkt.extend(txt_rdata)
    # A: host (ptr to host_off) -> 192.168.1.44
    pkt.extend(struct.pack("!H", 0xC000 | host_off))
    pkt.extend(struct.pack("!HHIH", 1, 1, 120, 4))
    pkt.extend(socket.inet_aton("192.168.1.44"))

    devs = parse_mdns_homeconnect_packet(bytes(pkt))
    assert len(devs) == 1
    d = devs[0]
    assert d.host == "192.168.1.44"
    assert d.port == 443
    assert d.tls is True
    assert d.ha_id == "010203040506"
    assert d.mac == "aa:bb:cc:dd:ee:ff"
    assert d.brand == "Bosch"
    assert d.appliance_type == "Dishwasher"
    assert d.vib == "SMS6"

    # Without A record -> falls back to sender_ip; port 80 / tls=0 -> tls=False.
    pkt_no_a = bytearray(struct.pack("!HHHHHH", 0, 0x8400, 0, 2, 0, 0))
    pkt_no_a.extend(_dns_label(inst))
    srv_aes = struct.pack("!HHH", 0, 0, 80) + _dns_label(host)
    pkt_no_a.extend(struct.pack("!HHIH", 33, 1, 120, len(srv_aes)))
    pkt_no_a.extend(srv_aes)
    txt_aes = _txt_rdata(["id=HC_AES_1", "tls=0"])
    pkt_no_a.extend(_dns_label(inst))
    pkt_no_a.extend(struct.pack("!HHIH", 16, 1, 120, len(txt_aes)))
    pkt_no_a.extend(txt_aes)
    aes_devs = parse_mdns_homeconnect_packet(bytes(pkt_no_a), sender_ip="10.0.0.77")
    assert len(aes_devs) == 1 and aes_devs[0].host == "10.0.0.77" and aes_devs[0].tls is False

    # Short / query / truncated packets safely return []
    assert parse_mdns_homeconnect_packet(b"\x00\x01") == []
    assert parse_mdns_homeconnect_packet(struct.pack("!HHHHHH", 0, 0x0000, 0, 0, 0, 0)) == []
    assert parse_mdns_homeconnect_packet(bytes(pkt)[:20]) == []


async def test_homeconnect_cloud_pkce_profiles_and_error_paths() -> None:
    from aiohttp import web
    from unihome.platforms.homeconnect.cloud import async_fetch_cloud_profiles
    from unihome.platforms.homeconnect.protocol import HomeConnectProtocolError

    def _make_jwt(sub: str) -> str:
        hdr = base64.urlsafe_b64encode(b'{"alg":"none"}').decode("ascii").rstrip("=")
        pay = base64.urlsafe_b64encode(json.dumps({"sub": sub}).encode("utf-8")).decode("ascii").rstrip("=")
        return f"{hdr}.{pay}.sig"

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr(
            "HA1_FeatureMapping.xml",
            "<featureMapping><feature refUID='200'>BSH.Common.Status.OperationState</feature></featureMapping>",
        )
        zf.writestr(
            "HA1_DeviceDescription.xml",
            "<deviceDescription><status uid='200' access='read'/></deviceDescription>",
        )
    iddf_zip = zip_buf.getvalue()

    mode = {"case": "ok"}

    async def handle_token(request: web.Request) -> web.Response:
        if mode["case"] == "oauth_401":
            return web.Response(status=401, text="denied")
        if mode["case"] == "token_non_json":
            return web.Response(status=200, text="not-json", content_type="text/html")
        return web.json_response({"access_token": _make_jwt("hc_user_1")})

    async def handle_paired(request: web.Request) -> web.Response:
        if mode["case"] == "region_401":
            return web.Response(status=401, text="wrong region")
        return web.json_response({
            "appliances": [
                {"haId": "DEMO1", "isDemo": True},
                {"haId": "HA1", "mac": "112233445566", "brand": "Bosch", "haType": "Dishwasher", "vib": "SMS8"},
            ]
        })

    async def handle_enc(request: web.Request) -> web.Response:
        return web.json_response({"tls": {"key": base64.urlsafe_b64encode(b"k" * 32).decode("ascii").rstrip("=")}})

    async def handle_iddf(request: web.Request) -> web.Response:
        if mode["case"] == "bad_zip":
            return web.Response(status=200, body=b"not a zip")
        return web.Response(status=200, body=iddf_zip)

    app = web.Application()
    app.router.add_post("/security/oauth/token", handle_token)
    app.router.add_get("/api/account/v2/accounts/{hc_id}/paired-appliances", handle_paired)
    app.router.add_get("/api/appliance/v2/appliances/{ha_id}/encryption-information", handle_enc)
    app.router.add_get("/api/iddf/v1/iddf/{ha_id}", handle_iddf)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    from unihome.platforms.homeconnect import cloud as hc_cloud
    orig_regions = dict(hc_cloud.REGIONS)
    hc_cloud.REGIONS["CN"] = (f"http://127.0.0.1:{port}", f"http://127.0.0.1:{port}")
    try:
        async with aiohttp.ClientSession() as sess:
            recs = await async_fetch_cloud_profiles("hcauth://auth/prod?code=abc123", "ver1", "CN", session=sess)
            assert len(recs) == 1
            assert recs[0]["ha_id"] == "HA1"
            assert recs[0]["tls"] is True
            assert "512" in recs[0]["features"] or 512 in recs[0]["features"]

            mode["case"] = "bad_zip"
            recs_no_xml = await async_fetch_cloud_profiles("abc123", "ver1", "CN", session=sess)
            assert len(recs_no_xml) == 1 and "features" not in recs_no_xml[0]

            mode["case"] = "oauth_401"
            with pytest.raises(HomeConnectAuthError, match="401"):
                await async_fetch_cloud_profiles("abc123", "ver1", "CN", session=sess)

            mode["case"] = "token_non_json"
            with pytest.raises(HomeConnectProtocolError, match="invalid JSON"):
                await async_fetch_cloud_profiles("abc123", "ver1", "CN", session=sess)

            mode["case"] = "region_401"
            with pytest.raises(HomeConnectAuthError, match="Wrong Home Connect region"):
                await async_fetch_cloud_profiles("abc123", "ver1", "CN", session=sess)
    finally:
        hc_cloud.REGIONS.clear()
        hc_cloud.REGIONS.update(orig_regions)
        await runner.cleanup()


def _hc_reconnect_transport(ws_connect: Any) -> tuple[HomeConnectTransport, Any, list[float]]:
    psk64 = base64.urlsafe_b64encode(b"K" * 32).decode("ascii").rstrip("=")
    now = [1000.0]
    cfg = HomeConnectConfig(host="192.0.2.244", port=443, psk=psk64, tls=True, ha_id="294050535841001629")
    tr = HomeConnectTransport(EventBus(), cfg, ws_connect=ws_connect, clock=lambda: now[0])
    dev = tr._devices["homeconnect:294050535841001629"]
    tr._started = True
    tr._wake_poll = asyncio.Event()
    return tr, dev, now


def _hc_ws() -> _FakeWebSocket:
    ws = _FakeWebSocket()
    ws.push_server_msg(
        HCMessage(sid=77, msg_id=1, resource="/ei/initialValues", version=2, action="POST", data=[{"edMsgID": 100}])
    )
    return ws


@pytest.mark.asyncio
async def test_homeconnect_ws_disconnect_schedules_fast_reconnect() -> None:
    sockets: list[_FakeWebSocket] = []

    async def ws_connect(_url: str, **_kw: Any) -> _FakeWebSocket:
        ws = _hc_ws()
        sockets.append(ws)
        return ws

    tr, dev, now = _hc_reconnect_transport(ws_connect)
    cli = dev.meta["client"]
    try:
        await tr._poll_one(dev)
        assert cli.connected and len(sockets) == 1
        # Idle back-off parked the next poll minutes away.
        dev.next_poll_at = now[0] + 240.0
        tr._wake_poll.clear()
        await sockets[0].close()  # appliance drops the WebSocket
        for _ in range(50):
            if dev.online is False:
                break
            await asyncio.sleep(0)
        assert dev.online is False
        assert tr._wake_poll.is_set()
        delay = dev.next_poll_at - now[0]
        assert 0.5 <= delay <= 5.0
        now[0] += 5.0
        await tr._poll_one(dev)
        assert len(sockets) == 2 and cli.connected and dev.online is True
    finally:
        tr._started = False
        await cli.close()


@pytest.mark.asyncio
async def test_homeconnect_repeated_disconnects_back_off_with_jitter() -> None:
    sockets: list[_FakeWebSocket] = []

    async def ws_connect(_url: str, **_kw: Any) -> _FakeWebSocket:
        ws = _hc_ws()
        sockets.append(ws)
        return ws

    tr, dev, now = _hc_reconnect_transport(ws_connect)
    cli = dev.meta["client"]
    delays = []
    try:
        for _ in range(4):
            await tr._poll_one(dev, force=True)
            await sockets[-1].close()
            for _ in range(50):
                if dev.online is False:
                    break
                await asyncio.sleep(0)
            delays.append(dev.next_poll_at - now[0])
            now[0] += 1.0  # flapping: each session is short-lived
        assert all(d > 0 for d in delays)
        assert delays[-1] > delays[0]
        assert all(d <= tr._poll_interval for d in delays)
    finally:
        tr._started = False
        await cli.close()


@pytest.mark.asyncio
async def test_homeconnect_connect_failure_backoff_is_jittered_and_capped() -> None:
    async def ws_connect(_url: str, **_kw: Any) -> Any:
        raise ConnectionRefusedError("appliance asleep")

    def run(rng_value: float) -> list[float]:
        async def _go() -> list[float]:
            tr, dev, now = _hc_reconnect_transport(ws_connect)
            tr._reconnect_rng = lambda: rng_value
            out = []
            for _ in range(7):
                await tr._poll_one(dev, force=True)
                out.append(dev.next_poll_at - now[0])
            tr._started = False
            return out
        return _go()

    low = await run(0.0)
    high = await run(1.0)
    assert low != high
    assert all(d <= 720.0 for d in low + high)
    assert low[0] < 120.0 < high[0]
    assert max(high) == 720.0
