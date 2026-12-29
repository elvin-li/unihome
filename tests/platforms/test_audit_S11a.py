"""Regression tests for audit slice S11a_plat_hvac (Round 1 + Round 2)."""
from __future__ import annotations

import asyncio
import importlib
import io
import json
import zipfile
from typing import Any

import pytest

from unihome.core.bus import DEVICES, PROP, EventBus
from unihome.core.types import DeviceInfo, PropKey, PropValue
from unihome.net.jsonwire import loads_object
from unihome.platforms import build_platform_transports, default_registry
from unihome.transports.base import TransportError


# ---------------------------------------------------------------------------
# R1[1], R1[69], R2[23]: Gree
# ---------------------------------------------------------------------------


async def test_r1_1_gree_poll_unbound_no_deadlock(monkeypatch) -> None:
    from unihome.platforms.gree import converter as C
    from unihome.platforms.gree.client import GreeConfig, GreeLanClient
    from unihome.platforms.gree.transport import GreeTransport

    bus = EventBus()
    tr = GreeTransport(bus, GreeConfig(host="127.0.0.1", mac="aabbccddeeff", key="secret_k"))
    dev = next(iter(tr._devices.values()))
    client: GreeLanClient = dev.meta["client"]

    async def _fake_connect(self) -> None:
        self.bound = True
        self.initial_statuses["aabbccddeeff"] = {"Pow": 1, "Mod": 1, "SetTem": 24}

    monkeypatch.setattr(GreeLanClient, "connect", _fake_connect)
    assert not client.bound
    # Previously deadlocked on re-acquiring client._connect_lock inside _poll_device.
    await asyncio.wait_for(tr._poll_device(dev), timeout=1.0)
    assert client.bound is True
    assert dev.values.get(C.PROP_ON) is True

    # Simulate _on_device_offline -> client.close() -> bound=False -> next poll reconnects without deadlock.
    await client.close()
    assert client.bound is False
    await asyncio.wait_for(tr._poll_device(dev), timeout=1.0)
    assert client.bound is True


def test_r2_23_gree_temsen_and_converter_nonfinite_and_huge_int() -> None:
    from unihome.platforms.gree import converter as C
    from unihome.platforms.gree import protocol as P

    assert P.decode_temsen(10**309, 40) == (None, 40)
    assert P.decode_temsen(float("inf"), 0) == (None, 0)
    assert P.decode_temsen(float("nan"), None) == (None, None)

    obj = loads_object(
        bytes.fromhex("7b2274223a22646174222c22636f6c73223a5b22506f77225d2c22646174223a5b496e66696e6974795d7d")
    )
    pvs, _ = C.CONVERTER.decode(P.parse_status_response(obj))
    assert pvs == []
    assert C.decode_status({"Pow": float("inf"), "SetTem": float("nan"), "InTem": 10**400}) == {}


# ---------------------------------------------------------------------------
# R1[69], R1[129]/DUP[1], R2[0], R2[22]: Daikin
# ---------------------------------------------------------------------------


async def test_r1_69_and_r2_0_r2_22_daikin_security_http_and_converter(monkeypatch) -> None:
    from unihome.platforms.daikin import converter as DC
    from unihome.platforms.daikin import protocol as DP
    from unihome.platforms.daikin.client import DaikinConfig, DaikinLanClient
    from unihome.platforms.gree.client import GreeConfig

    # R1[69]: repr hides secrets; register_terminal does not leak key/uuid in errors.
    dcfg = DaikinConfig(host="10.0.0.2", uuid="secret-uuid-123", key="secret-key-456")
    gcfg = GreeConfig(host="10.0.0.3", key="gree-secret-789")
    assert "secret-uuid-123" not in repr(dcfg)
    assert "secret-key-456" not in repr(dcfg)
    assert "gree-secret-789" not in repr(gcfg)

    cli = DaikinLanClient(dcfg)
    monkeypatch.setattr(DaikinLanClient, "_http_get", lambda _self, _path: asyncio.sleep(0, result=(403, {}, b"")))
    with pytest.raises(DP.DaikinProtocolError) as exc_info:
        await cli.register_terminal()
    assert "secret-key-456" not in str(exc_info.value)
    assert "secret-uuid-123" not in str(exc_info.value)
    assert DP.PATH_REGISTER_TERMINAL in str(exc_info.value)

    # R2[0]: negative/signed chunk size raises immediately instead of looping forever.
    with pytest.raises(DP.DaikinProtocolError, match="chunk"):
        DP._decode_chunked(bytes.fromhex("2d360d0a"))
    with pytest.raises(DP.DaikinProtocolError, match="chunk"):
        DP._decode_chunked(b"+6\r\nabcdef\r\n0\r\n\r\n")

    # R1[129] / DUP[1]: IncompleteReadError converted to DaikinProtocolError.
    r = asyncio.StreamReader()
    r.feed_data(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\nabc")
    r.feed_eof()
    with pytest.raises(DP.DaikinProtocolError, match="incomplete HTTP response body"):
        await DP.read_http_response(r)

    # R2[22]: NaN / Inf in shum/stemp safely ignored.
    for raw in (b"ret=OK,shum=NaN", b"ret=OK,shum=Inf", b"ret=OK,shum=1e309,stemp=NaN"):
        d = DP.parse_daikin_response(raw, strict=True)
        pvs, _ = DC.CONVERTER.decode(d)
        assert pvs == []


# ---------------------------------------------------------------------------
# R1[28], R1[46], R1[133], R1[202]: Midea
# ---------------------------------------------------------------------------


async def test_r1_28_r1_46_r1_133_r1_202_midea(monkeypatch) -> None:
    from unihome.platforms._lan_common import CODE_TIMEOUT
    from unihome.platforms.midea import MideaPlatform
    from unihome.platforms.midea import converter as MC
    from unihome.platforms.midea import protocol as MP
    from unihome.platforms.midea.client import MideaConfig, MideaLanClient
    from unihome.platforms.midea.transport import MideaTransport

    # R1[28]: failed baseline query_state must abort write instead of sending default COOL frame.
    bus = EventBus()
    tr = MideaTransport(bus, [MideaConfig(host="127.0.0.1", device_id=101)])
    dev = next(iter(tr._devices.values()))
    sent_frames: list[bytes] = []

    async def _fail_query(_self):
        raise TimeoutError("poll timeout")

    async def _capture_send(_self, frame: bytes):
        sent_frames.append(frame)
        return []

    monkeypatch.setattr(MideaLanClient, "query_state", _fail_query)
    monkeypatch.setattr(MideaLanClient, "send_frame", _capture_send)
    res = await tr.set_props([PropValue(PropKey(dev.info.did, *MC.ON), True)])
    assert res[0].code == CODE_TIMEOUT
    assert sent_frames == []
    monkeypatch.undo()

    # R1[46]: CancelledError during send_frame closes socket & clears _local_key.
    closed_calls = 0

    class _DummyWriter:
        def is_closing(self) -> bool:
            return False

        def write(self, _data: bytes) -> None:
            return None

        async def drain(self) -> None:
            raise asyncio.CancelledError()

        def close(self) -> None:
            nonlocal closed_calls
            closed_calls += 1

        async def wait_closed(self) -> None:
            return None

    c2 = MideaLanClient("127.0.0.1", version=3, token="00" * 32, key="11" * 32)
    c2._writer = _DummyWriter()  # type: ignore[assignment]
    c2._reader = asyncio.StreamReader()
    c2._local_key = b"k" * 32
    with pytest.raises(asyncio.CancelledError):
        await c2.send_frame(MP.build_ac_query())
    assert c2._writer is None and c2._local_key is None and closed_calls >= 1

    # R1[133]: 12.0 clamps to 13.0 (never becomes 16.0); 13.0..43.5 including 16.0 round-trip.
    assert MC.SPEC_DOC_AC["services"][1]["properties"][2]["value-range"][0] == 13.0

    def _ac_set_to_c0_decoded(tgt: float) -> float:
        frame = MP.build_ac_set(target_temperature=tgt)
        _, _, body = MP.validate_uart_frame(frame, expected_device_type=MP.DeviceType.AIR_CONDITIONER)
        c0_raw = bytearray(18)
        c0_raw[0] = 0xC0
        c0_raw[2] = body[2]
        c0_raw[13] = body[18]
        return MP.decode_ac_state(bytes(c0_raw)).target_temperature

    for tgt in (13.0, 13.5, 16.0, 16.5, 25.0, 30.5, 31.0, 43.5):
        assert _ac_set_to_c0_decoded(tgt) == tgt
    assert _ac_set_to_c0_decoded(12.0) == 13.0

    # R1[202]: hex device_id string accepted in MideaPlatform._make_lan.
    plat = MideaPlatform()
    tr_hex = plat._make_lan(bus, {"host": "127.0.0.1", "device_id": "0x1234"}, None)
    assert next(iter(tr_hex._devices.values())).meta["config"].device_id == 0x1234


# ---------------------------------------------------------------------------
# R1[29, 30, 31, 134, 135, 136, 177, 202] & DUP[6]: Panasonic
# ---------------------------------------------------------------------------


async def test_panasonic_audit_fixes() -> None:
    from unihome.platforms.panasonic import china_protocols as CP
    from unihome.platforms.panasonic import converter as PC
    from unihome.platforms.panasonic import taiseia as PT
    from unihome.platforms.panasonic.china_cloud import PanasonicChinaCredentials, PanasonicChinaSession
    from unihome.platforms.panasonic.transport import (
        CODE_TIMEOUT,
        PanasonicChinaCloudTransport,
        PanasonicCloudDeviceConfig,
        PanasonicLanConfig,
        PanasonicLanTransport,
    )

    # R1[29]: _switch_device_model updates urn & emits DEVICES event when started.
    bus = EventBus()
    dev_events: list[list[DeviceInfo]] = []
    bus.subscribe(DEVICES, lambda ev: dev_events.append(list(ev[1])))
    lan_tr = PanasonicLanTransport(bus, [PanasonicLanConfig(host="127.0.0.1", mac="AABBCCDDEEFF")])
    lan_tr._started = True
    ldev = next(iter(lan_tr._devices.values()))
    assert ldev.info.urn == PC.URN_BY_MODEL[PC.MODEL_AC_LAN]
    lan_tr._switch_device_model(ldev, PC.MODEL_PURIFIER_LAN)
    assert ldev.info.model == PC.MODEL_PURIFIER_LAN
    assert ldev.info.urn == PC.URN_BY_MODEL[PC.MODEL_PURIFIER_LAN]
    assert dev_events and dev_events[-1][0].urn == PC.URN_BY_MODEL[PC.MODEL_PURIFIER_LAN]

    # R1[30], R1[31], R1[134], R1[202], DUP[6]: China cloud transport & converter robustness.
    assert PC.CONVERTERS[PC.MODEL_HUMIDIFIER_CLOUD].decode({"humidSet": []}, device=DeviceInfo(did="panasonic:1", model=PC.MODEL_HUMIDIFIER_CLOUD, name="H")) == ([], [])
    assert PC.CONVERTERS[PC.MODEL_ERV_CLOUD].decode({"raHumC": "", "raTeC": 1e400, "runSta": None}, device=DeviceInfo(did="panasonic:1", model=PC.MODEL_ERV_CLOUD, name="E")) == ([], [])
    assert PC.CONVERTERS[PC.MODEL_FRIDGE_LAN].decode({"fridge_temp": None, "freezer_temp": [], "mode": 123}, device=DeviceInfo(did="panasonic:1", model=PC.MODEL_FRIDGE_LAN, name="F")) == ([], [])
    with pytest.raises(ValueError):
        CP.build_control_request(CP.CHINA_PROTOCOLS["AC_SPLIT_0900"], usr_id="u", device_id="d", token="t", changes={})

    class _FakeSess:
        def __init__(self) -> None:
            self.creds = PanasonicChinaCredentials(device_tokens={"AA_0900_01": "t1", "AA_0900_02": "t2"})
            self.poll_states: dict[str, dict[str, Any]] = {
                "AA_0900_01": {"runStatus": 48, "runMode": 66, "setTemperature": 50, "windSet": 65},
                "AA_0900_02": {"runStatus": 1, "runMode": 3, "setTemperature": 48, "windSet": 10},
            }
            self.sent: list[dict[str, Any]] = []

        async def async_fetch_device_status(self, did: str, *_a, **_kw) -> dict[str, Any]:
            return dict(self.poll_states[did])

        async def async_send_device_command(self, did: str, _tok: str, proto: Any, changes: dict[str, Any], **kw: Any) -> dict[str, Any]:
            req, applied = CP.build_control_request(
                proto, usr_id="u", device_id=did, token="t", changes=changes,
                current_state=kw.get("current_state"), command_cache=kw.get("command_cache"),
            )
            self.sent.append(req)
            return applied

    fake_sess = _FakeSess()
    ctr = PanasonicChinaCloudTransport(
        bus,
        [
            PanasonicCloudDeviceConfig(device_id="AA_0900_01", subtype="AC_SPLIT_0900", model=PC.MODEL_AC_CLOUD),
            PanasonicCloudDeviceConfig(device_id="AA_0900_02", subtype="AC_DUCTED_0900", model=PC.MODEL_AC_CLOUD),
        ],
        session=fake_sess,  # type: ignore[arg-type]
    )
    await ctr.poll_once()
    did1 = PC.make_did("AA_0900_01")
    # Write power ON -> populates command_cache
    await ctr.set_props([PropValue(PropKey(did1, 2, 1), True)])
    assert ctr._devs[did1].command_cache["runStatus"] == 48
    # External remote turns AC OFF after the confirm window: poll wins and clears command_cache
    from unihome.platforms.panasonic.transport import COMMAND_CONFIRM_WINDOW_S

    _real_clock = ctr._clock
    ctr._clock = lambda: _real_clock() + COMMAND_CONFIRM_WINDOW_S + 1.0
    fake_sess.poll_states["AA_0900_01"]["runStatus"] = 49
    await ctr.poll_once()
    assert ctr._devs[did1].command_cache == {}
    # Write target_temp -> must NOT replay stale runStatus=48 over polled 49!
    await ctr.set_props([PropValue(PropKey(did1, 2, 3), 24.0)])
    assert fake_sess.sent[-1]["params"]["runStatus"] == 49

    # R1[31]: decode/protocol exception on one device does not crash poll_once or _poll_loop.
    orig_decode = PC.PanasonicConverter.decode

    def _boom_on_02(self, payload, *, device=None):
        if device is not None and device.did.endswith("AA_0900_02"):
            raise RuntimeError("boom")
        return orig_decode(self, payload, device=device)

    PC.PanasonicConverter.decode = _boom_on_02  # type: ignore[method-assign]
    try:
        await ctr.poll_once()
        assert ctr._devs[did1].online is True
        assert ctr._devs[PC.make_did("AA_0900_02")].online is False
    finally:
        PC.PanasonicConverter.decode = orig_decode  # type: ignore[method-assign]

    # R1[202]: invalid encode_set value returns CODE_TIMEOUT without aborting batch.
    batch_res = await ctr.set_props([
        PropValue(PropKey(did1, 2, 3), "not-a-number"),
        PropValue(PropKey(PC.make_did("AA_0900_02"), 3, 1), 2),
    ])
    assert batch_res[0].code == CODE_TIMEOUT
    assert batch_res[1].code == 0

    # R1[177]: PanasonicChinaCloudTransport.stop() closes owned PanasonicChinaSession + async with works.
    class _ClosableHttp:
        def __init__(self) -> None:
            self.closed = False

        async def close(self) -> None:
            self.closed = True

    owned_sess = PanasonicChinaSession()
    dummy_http = _ClosableHttp()
    owned_sess._session = dummy_http
    owned_sess._owns_session = True
    ctr_owned = PanasonicChinaCloudTransport(bus, [], session=owned_sess)
    await ctr_owned.stop()
    assert dummy_http.closed is True

    async with PanasonicChinaSession() as ctx_sess:
        d2 = _ClosableHttp()
        ctx_sess._session = d2
        ctx_sess._owns_session = True
    assert d2.closed is True

    # R1[135], R1[136], R1[202] (TaiSEIA): timeout without headers raises TimeoutError; malformed level_ ignored; malformed SSDP LOCATION safe.
    assert PT.encode_taiseia_commands(PT.TYPE_ID_AC, {"fan_level": "level_bad"}) == [(0x02, 0)]

    class _SilentReader:
        async def read(self, _n: int) -> bytes:
            await asyncio.sleep(1.0)
            return b""

    class _SilentWriter:
        def write(self, _b: bytes) -> None:
            return None

        async def drain(self) -> None:
            return None

        def close(self) -> None:
            return None

        async def wait_closed(self) -> None:
            return None

    tcli = PT.TaiseiaClient(
        "127.0.0.1",
        timeout=0.05,
        open_connection=lambda _h, _p: asyncio.sleep(0, result=(_SilentReader(), _SilentWriter())),
    )
    with pytest.raises(TimeoutError):
        await tcli.get_device_xml()

    # R1[136]: malformed SSDP LOCATION port must not raise in datagram_received.
    captured_proto: list[asyncio.DatagramProtocol] = []

    class _FakeDatagramTransport:
        def sendto(self, _d: bytes, _a: Any) -> None:
            return None

        def close(self) -> None:
            return None

    async def _fake_ep(factory, **_kw):
        p = factory()
        captured_proto.append(p)
        p.datagram_received(
            b"NOTIFY * HTTP/1.1\r\nST: urn:schemas-upnp-org:device:airconditonDevice:1\r\nLOCATION: http://10.0.0.9:badport/device.xml\r\n\r\n",
            ("10.0.0.9", 1900),
        )
        return _FakeDatagramTransport(), p

    found = await PT.async_discover_taiseia(timeout=0.05, create_datagram_endpoint=_fake_ep, probe_locations=False)
    assert len(found) == 1 and found[0].host == "10.0.0.9" and found[0].port == PT.TAISEIA_PORT


# ---------------------------------------------------------------------------
# R1[45], R1[165], R1[230]: Haier
# ---------------------------------------------------------------------------


async def test_haier_cloud_ws_auth_stop_and_uss_wait_ready_and_rollback() -> None:
    from unihome.platforms.haier.cloud import HaierCloudError, HaierCloudWsSession, HaierCredentials
    from unihome.platforms.haier.protocol import HaierProtocolError
    from unihome.platforms.haier.transport import HaierLanConfig, HaierLanTransport, _USS_WRITABLE_ATTRS
    from unihome.platforms.haier.uss import HaierUssSession

    # R1[45] + R1[230]: haier_auth stops reconnect loop immediately; on_creds_updated persists refreshed creds;
    # HTTP fallback does NOT falsely call on_online(did, True).
    attempts = 0
    persisted: list[HaierCredentials] = []
    online_events: list[tuple[str, bool]] = []

    class _AuthFailClient:
        async def ensure_access_token(self, creds: HaierCredentials):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                upd = HaierCredentials(access_token="new_tok", refresh_token="r2", expires_at=creds.expires_at, client_id="c1")
                return "new_tok", upd, True
            raise HaierCloudError("haier_auth", "refresh rejected")

        async def fetch_wss_gateway(self, _creds: HaierCredentials) -> str:
            raise RuntimeError("ws blocked")

        async def fetch_digital_model(self, _creds: HaierCredentials, _did: str) -> list[dict[str, Any]]:
            return [{"name": "onOffStatus", "value": "true"}]

    ws = HaierCloudWsSession(
        lambda: asyncio.sleep(0, result=(_AuthFailClient(), HaierCredentials(access_token="old", client_id="c1"))),
        ["AA11BB22CC33"],
        on_online=lambda did, on: online_events.append((did, on)),
        on_creds_updated=lambda c: persisted.append(c),
    )
    # First _connect_once fails on WSS -> persists new creds, runs fallback without marking online.
    with pytest.raises(RuntimeError, match="ws blocked"):
        await ws._connect_once()
    assert len(persisted) == 1 and persisted[0].access_token == "new_tok"
    assert online_events == []

    # P203: HaierCloudError("haier_auth") no longer ends the loop; it waits on the long auth backoff.
    run_task = asyncio.create_task(ws._run())
    for _ in range(100):
        if attempts >= 2:
            break
        await asyncio.sleep(0.01)
    assert attempts == 2 and not run_task.done()
    ws._task = run_task
    await asyncio.wait_for(ws.stop(), timeout=1.0)
    assert run_task.done()

    # R1[165]: HaierUssSession.stop() wakes wait_ready() immediately.
    sess = HaierUssSession("127.0.0.1", 56800, "0123456789abcdef")

    async def _stop_soon() -> None:
        await asyncio.sleep(0.02)
        await sess.stop()

    asyncio.create_task(_stop_soon())
    with pytest.raises(HaierProtocolError, match="closed"):
        await asyncio.wait_for(sess.wait_ready(timeout=5.0), timeout=0.5)

    # R1[165]: HaierLanTransport.set_props checks cloud WS before emitting optimistic PROP on non-USS attr.
    bus = EventBus()
    props_seen: list[PropValue] = []
    bus.subscribe(PROP, props_seen.append)
    htr = HaierLanTransport(bus, [HaierLanConfig(host="127.0.0.1", mac="AA11BB22CC33", model="LHPA200-1.0HU1")])
    htr._started = True
    hdev = next(iter(htr._devs.values()))
    hdev.session = sess
    prof = htr._profile_for_dev(hdev)
    cloud_only_idx, _cloud_spec = next(
        (i + 1, a)
        for i, a in enumerate(prof.attrs)
        if a.writable and a.platform == "switch" and a.key not in _USS_WRITABLE_ATTRS and a.cloud_key
    )
    with pytest.raises(TransportError, match="not connected"):
        await htr.set_props([PropValue(PropKey(hdev.info.did, 2, cloud_only_idx), True)])
    assert hdev.pending == {} and props_seen == []


# ---------------------------------------------------------------------------
# R1[130], R2[24]: Home Connect
# ---------------------------------------------------------------------------


def test_r1_130_r2_24_homeconnect_protocol_and_requires() -> None:
    from unihome.platforms.homeconnect.protocol import HCAesCipher, HomeConnectProtocolError, parse_hc_message, parse_profile_upload

    # R2[24]: JSON, numeric, OverflowError, and UTF-8 errors wrapped into HomeConnectProtocolError.
    with pytest.raises(HomeConnectProtocolError, match="JSON"):
        parse_hc_message("{bad")
    with pytest.raises(HomeConnectProtocolError, match="header"):
        parse_hc_message('{"sID":1,"msgID":2,"resource":"x","action":"GET","code":""}')
    with pytest.raises(HomeConnectProtocolError, match="header"):
        parse_hc_message({"sID": 1, "msgID": 2, "resource": "x", "action": "GET", "code": float("inf")})

    import base64
    import hmac as _hmac
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    psk64 = base64.urlsafe_b64encode(b"\x01" * 32).decode("ascii").rstrip("=")
    iv64 = base64.urlsafe_b64encode(b"\x02" * 16).decode("ascii").rstrip("=")
    rx = HCAesCipher(psk64, iv64)
    # Build valid-HMAC frame with invalid UTF-8 byte 0x80 matching rx's DECRYPT_DIRECTION (0x43)
    c_enc = Cipher(algorithms.AES(_hmac.digest(base64.urlsafe_b64decode(psk64 + "=="), b"ENC", "sha256")), modes.CBC(rx._iv)).encryptor()
    ct = c_enc.update(b"\x80\x00" + b"\x00" * 13 + bytes([15]))
    tag = _hmac.digest(rx._mackey, rx._iv + b"\x43" + bytes(16) + ct, "sha256")[:16]
    with pytest.raises(HomeConnectProtocolError, match="UTF-8"):
        rx.decrypt(ct + tag)

    # R1[130]: Multi-device ZIP must NOT cross-assign another appliance's XML when one is missing.
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr("DEV1.json", json.dumps({"haId": "DEV1", "connectionType": "TLS", "key": psk64}))
        zf.writestr("DEV2.json", json.dumps({"haId": "DEV2", "connectionType": "TLS", "key": psk64}))
        zf.writestr("DEV1_FeatureMapping.xml", "<featureMapping><feature refUID='10'>X</feature></featureMapping>")
        zf.writestr("DEV1_DeviceDescription.xml", "<deviceDescription><status uid='10' access='read'/></deviceDescription>")
    recs = parse_profile_upload(zbuf.getvalue(), "multi.zip")
    by_id = {r["ha_id"]: r for r in recs}
    assert "features" in by_id["DEV1"]
    assert "features" not in by_id["DEV2"]

    # R1[130]: "key" alias accepted by build_platform_transports without missing "psk" rejection.
    reg = default_registry(entry_points=lambda _g: [])
    rep = build_platform_transports(
        reg,
        {"homeconnect": {"transports": {"lan": [{"host": "127.0.0.1", "key": psk64}]}}},
        EventBus(),
    )
    assert len(rep.transports) == 1 and not rep.errors


# ---------------------------------------------------------------------------
# R1[137], R1[202]: SGCC
# ---------------------------------------------------------------------------


def test_r1_137_and_r1_202_sgcc(tmp_path, monkeypatch) -> None:
    from unihome.platforms.sgcc.app_client import SGCCAppApi
    from unihome.platforms.sgcc.client import (
        ApiAuthError,
        ApiError,
        ApiNeedsHuman,
        ApiRateLimited,
        ApiSessionDead,
        SGCCApi,
    )

    api = SGCCAppApi(state_path=tmp_path / "app.json")
    acct = {"consNo": "123", "proNo": "35", "sumMoney": "99.50", "totalPq": "10"}

    for exc_cls in (ApiSessionDead, ApiRateLimited, ApiNeedsHuman, ApiAuthError):
        monkeypatch.setattr(SGCCAppApi, "_call_auth", lambda *_a, _cls=exc_cls, **_kw: (_ for _ in ()).throw(_cls("boom")))
        with pytest.raises(exc_cls):
            api.balance(acct)

    # Generic ApiError still falls back to acct cached balance.
    monkeypatch.setattr(SGCCAppApi, "_call_auth", lambda *_a, **_kw: (_ for _ in ()).throw(ApiError("transient")))
    assert api.balance(acct) == {"sumMoney": "99.50", "totalPq": "10"}

    # R1[202]: load_state tolerates corrupt floats; OAuth code uses parse_qs for arbitrary length.
    sp = tmp_path / "sgcc_state.json"
    sp.write_text(json.dumps({"account": "a1", "bearerDeadline": "bad", "cooldownUntil": "x", "tokenAt": "y"}), encoding="utf-8")
    wapi = SGCCApi("a1", "pw", state_path=sp)
    assert wapi.bearer_deadline == 0.0 and wapi.cooldown_until == 0.0 and wapi.token_at == 0.0

    captured_codes: list[str] = []
    monkeypatch.setattr(SGCCApi, "_authorize", lambda _self, _s, _t: ({"code": "0"}, "https://example.invalid/cb?foo=1&code=CUSTOM_LEN_CODE_42_CHARS_LONG&bar=2"))

    def _fake_post(_self, _url: str, body: dict[str, Any], _ts: int, **_kw: Any) -> dict[str, Any]:
        captured_codes.append(body["code"])
        return {"data": {"access_token": "tok_ok", "expiresIn": 1800}}

    monkeypatch.setattr(SGCCApi, "_post", _fake_post)
    wapi.key_code = "kc"
    wapi.token = "tk"
    assert wapi._renew_bearer() is True
    assert captured_codes == ["CUSTOM_LEN_CODE_42_CHARS_LONG"]


# ---------------------------------------------------------------------------
# R1[141]: ZhongHong null/0 config + SWING round-trip
# ---------------------------------------------------------------------------


def test_r1_141_zhonghong_config_validation_and_swing() -> None:
    from unihome.platforms.zhonghong import ZhongHongPlatform
    from unihome.platforms.zhonghong import converter as ZC
    from unihome.platforms.zhonghong import protocol as ZP

    plat = ZhongHongPlatform()
    bus = EventBus()
    tr = plat._make_tcp(bus, {"host": "127.0.0.1", "gateway_addr": None}, None)
    assert tr.cfg.gateway_addr == ZP.DEFAULT_GATEWAY_ADDR

    with pytest.raises(ValueError, match="out of range"):
        plat._make_tcp(bus, {"host": "127.0.0.1", "port": 0}, None)

    st = ZP.UnitStatus(1, 1, True, 22, 0x01, 0x02, 24, 0, swing=0x0F)
    vals = ZC.status_values(st)
    assert vals[ZC.SWING] == 0x0F


# ---------------------------------------------------------------------------
# R2[33]: Static relative imports in all 8 platform __init__.py (no importlib.import_module)
# ---------------------------------------------------------------------------


async def test_r2_33_no_importlib_in_event_loop_for_s11a_platforms(monkeypatch) -> None:
    import sys

    targets = (
        ("unihome.platforms.panasonic", "EchonetClient"),
        ("unihome.platforms.midea", "MideaConfig"),
        ("unihome.platforms.gree", "GreeConfig"),
        ("unihome.platforms.daikin", "DaikinConfig"),
        ("unihome.platforms.haier", "HaierLanConfig"),
        ("unihome.platforms.homeconnect", "HomeConnectConfig"),
        ("unihome.platforms.zhonghong", "ZhongHongConfig"),
        ("unihome.platforms.sgcc", "SGCCAppApi"),
    )
    # Remove cached exported symbols from package globals so __getattr__ executes inside the event loop.
    for pkg_name, sym in targets:
        mod = importlib.import_module(pkg_name)
        mod.__dict__.pop(sym, None)

    calls: list[tuple[Any, ...]] = []
    orig_import_module = importlib.import_module

    def _spy(name: str, package: str | None = None):
        calls.append((name, package))
        return orig_import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", _spy)
    for pkg_name, sym in targets:
        mod = sys.modules[pkg_name]
        assert getattr(mod, sym) is not None
    assert calls == []
