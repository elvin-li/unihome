"""Tests for the native Gree Wi-Fi LAN platform (V1/V2 ciphers, 5HP panels, sub-units, transport)."""
from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

import pytest

from unihome.core.bus import DEVICES, PROP, EventBus
from unihome.core.entities import Platform as EntityPlatform, build_entities
from unihome.core.spec import SpecLoader
from unihome.core.types import PropKey, PropValue
from unihome.platforms.builder import build_platform_transports
from unihome.platforms.gree import (
    CORE_COLS,
    MODEL,
    SPEC_DOC,
    URN,
    CipherV1,
    CipherV2,
    GreeConfig,
    GreeConverter,
    GreeLanClient,
    GreePlatform,
    GreeTransport,
    async_discover_gree,
    decode_status,
    encode_commands,
    entry_platform_options,
    probe_gree_lan,
)
from unihome.platforms.gree.converter import (
    PROP_CURRENT_TEMP,
    PROP_ECO,
    PROP_FAN,
    PROP_LIGHT,
    PROP_MODE,
    PROP_ON,
    PROP_QUIET,
    PROP_SWING_VERT,
    PROP_TARGET_TEMP,
    PROP_TURBO,
)
from unihome.platforms.gree.protocol import decode_temsen
from unihome.platforms.registry import PlatformRegistry


class _FakeGreeUdpServer:
    """In-process async UDP emulator for Gree V1/V2 AC units, commercial panels, and gateways."""

    def __init__(
        self,
        *,
        cipher_ver: int = 1,
        mac: str = "aabbccddeeff",
        name: str = "Gree Living Room",
        model: str = "gree-ac",
        mid: str = "10001",
        ver: str = "V1.21",
        session_key: str = "0123456789abcdef",
        sub_cnt: int = 0,
        sub_units: dict[str, dict[str, Any]] | None = None,
        initial_state: dict[str, Any] | None = None,
        drop_wide_cols_over: int | None = None,
        mismatch_inner_mac: str | None = None,
        supported_cols: set[str] | None = None,
    ) -> None:
        self.cipher_ver = cipher_ver
        self.mac = mac
        self.name = name
        self.model = model
        self.mid = mid
        self.ver = ver
        self.session_key = session_key
        self.sub_cnt = sub_cnt
        self.sub_units: dict[str, dict[str, Any]] = sub_units or {}
        self.state: dict[str, Any] = dict(
            initial_state
            or {
                "Pow": 1,
                "Mod": 1,
                "SetTem": 25,
                "TemRec": 0,
                "TemUn": 0,
                "WdSpd": 3,
                "TemSen": 27,
                "SwUpDn": 1,
                "SwingLfRig": 0,
                "Quiet": 0,
                "Tur": 0,
                "SvSt": 0,
                "Lig": 1,
                "Blo": 0,
                "Health": 0,
            }
        )
        self.drop_wide_cols_over = drop_wide_cols_over
        self.mismatch_inner_mac = mismatch_inner_mac
        self.supported_cols = supported_cols

        self.queried_cols: list[list[str]] = []
        self.commands_received: list[dict[str, Any]] = []
        self.transport: asyncio.DatagramTransport | None = None
        self.port: int = 0

    def _make_cipher(self, *, session: bool) -> CipherV1 | CipherV2:
        key = self.session_key if session else None
        return CipherV2(key) if self.cipher_ver == 2 else CipherV1(key)

    def _wrap(self, inner: dict[str, Any], *, session: bool, cid: str = "") -> bytes:
        cipher = self._make_cipher(session=session)
        pack_b64, tag_b64 = cipher.encrypt(inner)
        outer: dict[str, Any] = {
            "t": "pack",
            "i": 1 if inner.get("t") in ("dev", "bindok") else 0,
            "uid": 0,
            "cid": cid or self.mac,
            "tcid": "app",
            "pack": pack_b64,
        }
        if tag_b64 is not None:
            outer["tag"] = tag_b64
        return json.dumps(outer, separators=(",", ":")).encode("utf-8")

    def _handle_datagram(self, data: bytes, addr: tuple[str, int]) -> None:
        assert self.transport is not None
        outer = json.loads(data.decode("utf-8"))
        if outer.get("t") == "scan":
            dev_pack = {
                "t": "dev",
                "cid": self.mac,
                "mac": self.mac,
                "name": self.name,
                "brand": "gree",
                "model": self.model,
                "mid": self.mid,
                "ver": self.ver,
                "subCnt": self.sub_cnt,
            }
            self.transport.sendto(self._wrap(dev_pack, session=False), addr)
            return

        if outer.get("t") != "pack":
            return
        pack_b64 = outer["pack"]
        tag_b64 = outer.get("tag")

        # Try generic key first (bind), then session key
        inner: dict[str, Any] | None = None
        for use_session in (False, True):
            c = self._make_cipher(session=use_session)
            try:
                inner = c.decrypt(pack_b64, tag=tag_b64)
                break
            except Exception:
                continue
        if inner is None:
            return

        msg_t = inner.get("t")
        if msg_t == "bind":
            rsp = {"t": "bindok", "mac": self.mac, "key": self.session_key, "r": 200}
            self.transport.sendto(self._wrap(rsp, session=False), addr)
            return

        if msg_t == "subDev":
            offset = int(inner.get("i") or 0)
            items = [
                {
                    "mac": smac,
                    "name": info.get("name", f"Sub {smac}"),
                    "model": info.get("model", "gree-vrf"),
                    "mid": info.get("mid", self.mid),
                    "ver": info.get("ver", self.ver),
                }
                for smac, info in self.sub_units.items()
            ]
            page = items[offset : offset + 1]  # paginate 1 per response to test paging
            rsp = {"t": "subList", "mac": self.mac, "c": len(items), "list": page}
            self.transport.sendto(self._wrap(rsp, session=True), addr)
            return

        if msg_t == "status":
            cols = list(inner.get("cols") or [])
            self.queried_cols.append(cols)
            if self.drop_wide_cols_over is not None and len(cols) > self.drop_wide_cols_over:
                return
            req_mac = str(inner.get("mac") or self.mac)
            unit_state = (
                self.sub_units[req_mac]["state"]
                if req_mac in self.sub_units
                else self.state
            )
            dat = []
            for col in cols:
                if self.supported_cols is not None and col not in self.supported_cols:
                    dat.append(None)
                else:
                    dat.append(unit_state.get(col))
            rsp_mac = self.mismatch_inner_mac or req_mac
            rsp = {"t": "dat", "mac": rsp_mac, "cols": cols, "dat": dat}
            self.transport.sendto(self._wrap(rsp, session=True, cid=self.mac), addr)
            return

        if msg_t == "cmd":
            self.commands_received.append(dict(inner))
            sub_mac = inner.get("sub")
            unit_state = (
                self.sub_units[sub_mac]["state"]
                if sub_mac and sub_mac in self.sub_units
                else self.state
            )
            opts = list(inner.get("opt") or [])
            vals = list(inner.get("p") or [])
            for k, v in zip(opts, vals):
                unit_state[k] = v
            rsp = {
                "t": "res",
                "mac": self.mismatch_inner_mac or (sub_mac or self.mac),
                "r": 200,
                "opt": opts,
                "val": vals,
            }
            self.transport.sendto(self._wrap(rsp, session=True, cid=self.mac), addr)

    async def start(self) -> int:
        loop = asyncio.get_running_loop()
        server = self

        class _Proto(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
                server._handle_datagram(data, addr)

        transport, _ = await loop.create_datagram_endpoint(
            _Proto,
            local_addr=("127.0.0.1", 0),
        )
        self.transport = transport
        self.port = int(transport.get_extra_info("sockname")[1])
        return self.port

    async def stop(self) -> None:
        if self.transport is not None:
            self.transport.close()
            self.transport = None


def test_cipher_v1_trailing_bytes_and_v2_gcm() -> None:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    c1 = CipherV1()
    payload = {"t": "status", "mac": "aabbccddeeff", "cols": ["Pow", "Mod"]}
    pack_b64, tag = c1.encrypt(payload)
    assert tag is None
    assert c1.decrypt(pack_b64) == payload

    # Uneven firmware trailing garbage / null padding after '}' inside ciphertext
    raw_json = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    dirty_plain = raw_json + b"\x00\xff\xfe\x00"
    pad_len = (-len(dirty_plain)) % 16
    dirty_padded = dirty_plain + b"\x00" * pad_len
    enc = Cipher(algorithms.AES(c1.key), modes.ECB()).encryptor()
    dirty_ct = enc.update(dirty_padded) + enc.finalize()
    dirty_b64 = base64.b64encode(dirty_ct + b"\xab").decode("ascii")
    assert c1.decrypt(dirty_b64) == payload

    c1.set_key("sessionkey123456")
    p2, _ = c1.encrypt({"ok": 1})
    assert c1.decrypt(p2) == {"ok": 1}

    # V2 AES-128-GCM
    c2 = CipherV2()
    p_v2, t_v2 = c2.encrypt(payload)
    assert isinstance(t_v2, str) and len(base64.b64decode(t_v2)) == 16
    assert c2.decrypt(p_v2, tag=t_v2) == payload
    with pytest.raises(ValueError):
        c2.decrypt(p_v2, tag=None)

    c2.set_key("v2sessionkey0000")
    p_v2_sess, t_v2_sess = c2.encrypt({"t": "bindok", "r": 200})
    assert c2.decrypt(p_v2_sess, tag=t_v2_sess) == {"t": "bindok", "r": 200}


def test_temsen_offset_calibration_and_pure_converter() -> None:
    # Auto-detect +40 offset when raw > 45 and preserve learned 40 when raw drops <= 45
    temp, off = decode_temsen(65, None)
    assert (temp, off) == (25.0, 40)
    temp2, off2 = decode_temsen(44, off)
    assert (temp2, off2) == (4.0, 40)

    # Zero offset when -20 <= raw <= 45 and raw != 0
    temp3, off3 = decode_temsen(24, None)
    assert (temp3, off3) == (24.0, 0)

    # raw == 0 does not yield 0.0 or learn 0 offset
    temp4, off4 = decode_temsen(0, None)
    assert (temp4, off4) == (None, None)

    # Pure decode_status & encode_commands
    decoded = decode_status(
        {
            "Pow": 1,
            "Mod": 4,
            "SetTem": 25,
            "TemRec": 1,
            "TemUn": 0,
            "WdSpd": 2,
            "TemSen": 64,
            "SwUpDn": 1,
            "Lig": 0,
            "Quiet": 1,
            "Tur": 1,
            "SvSt": 1,
        }
    )
    assert decoded[PROP_ON] is True
    assert decoded[PROP_MODE] == 4
    assert decoded[PROP_TARGET_TEMP] == 25.5
    assert decoded[PROP_FAN] == 2
    assert decoded[PROP_CURRENT_TEMP] == 24.0
    assert decoded[PROP_SWING_VERT] is True
    assert decoded[PROP_LIGHT] is False
    assert decoded[PROP_QUIET] is True
    assert decoded[PROP_TURBO] is True
    assert decoded[PROP_ECO] is True

    opts, vals = encode_commands({PROP_TARGET_TEMP: 25.5, PROP_ON: True})
    assert dict(zip(opts, vals)) == {"SetTem": 25, "TemRec": 1, "Pow": 1}

    opts_deci, vals_deci = encode_commands(
        {PROP_TARGET_TEMP: 26.5},
        active_cols=("Pow", "Mod", "SetDeciTem", "InTem"),
    )
    assert (opts_deci, vals_deci) == (["SetDeciTem"], [265])

    opts_st, vals_st = encode_commands(
        {PROP_TARGET_TEMP: 23.0},
        active_cols=("Pow", "Mod", "StTem", "InTem"),
    )
    assert (opts_st, vals_st) == (["StTem"], [23])


@pytest.mark.asyncio
@pytest.mark.parametrize("cipher_ver", [1, 2])
async def test_scan_probe_bind_status_cmd_v1_and_v2(cipher_ver: int) -> None:
    srv = _FakeGreeUdpServer(cipher_ver=cipher_ver, mac="112233445566", model="Gree-KFR")
    port = await srv.start()
    try:
        discovered = await async_discover_gree(hosts=["127.0.0.1"], timeout=0.15, port=port)
        assert len(discovered) == 1
        assert discovered[0].mac == "112233445566"
        assert discovered[0].cipher_ver == cipher_ver

        probe = await probe_gree_lan("127.0.0.1", port=port, timeout=1.0)
        assert probe["ok"] is True
        assert probe["reachable"] is True
        assert probe["mac"] == "112233445566"
        assert probe["cipher"] == cipher_ver
        assert isinstance(probe["rtt_ms"], float)

        cfg = GreeConfig(host="127.0.0.1", port=port, timeout=1.0)
        client = GreeLanClient(cfg)
        await client.connect()
        assert client.bound is True
        assert client.cipher is not None
        assert client.cipher.key == srv.session_key.encode("utf-8")

        st = await client.get_status()
        assert st["Pow"] == 1
        assert st["SetTem"] == 25

        await client.send_command(["Pow", "SetTem", "TemRec"], [1, 22, 1])
        assert srv.state["Pow"] == 1
        assert srv.state["SetTem"] == 22
        assert srv.state["TemRec"] == 1
        await client.close()
    finally:
        await srv.stop()

    # Probe on closed port never crashes
    dead = await probe_gree_lan("127.0.0.1", port=port, timeout=0.2)
    assert dead["ok"] is False
    assert dead["reachable"] is False


@pytest.mark.asyncio
async def test_commercial_5hp_panel_adaptive_probe_and_no_hid_fallback() -> None:
    srv = _FakeGreeUdpServer(
        cipher_ver=1,
        mac="a0b1c2d3e4f5",
        name="5HP Ducted Panel",
        model="GMV-5HP",
        mid="16899",  # unknown commercial mid
        drop_wide_cols_over=6,  # wide batches time out, mini-batches succeed
        supported_cols={"Pow", "Mod", "WdSpd", "SetDeciTem", "InTem", "TemSen", "SwUpDn", "Quiet"},
        initial_state={
            "Pow": 1,
            "Mod": 1,
            "WdSpd": 4,
            "SetDeciTem": 260,
            "InTem": 24.5,
            "TemSen": 0,  # placeholder 0 when InTem carries actual indoor temp
            "SwUpDn": 0,
            "Quiet": 1,
        },
    )
    port = await srv.start()
    try:
        bus = EventBus()
        tr = GreeTransport(
            bus,
            GreeConfig(host="127.0.0.1", port=port, timeout=0.15),
            poll_interval=4.0,
            confirm_delay=0.1,
        )
        await tr.start()
        try:
            did = "gree:a0b1c2d3e4f5"
            assert tr.can_reach(did)
            assert all(cols != ["hid"] for cols in srv.queried_cols)
            assert any(len(cols) <= 5 for cols in srv.queried_cols)

            pvs = await tr.get_props(
                [
                    PropKey(did, *PROP_ON),
                    PropKey(did, *PROP_TARGET_TEMP),
                    PropKey(did, *PROP_CURRENT_TEMP),
                    PropKey(did, *PROP_QUIET),
                ]
            )
            assert [p.value for p in pvs] == [True, 26.0, 24.5, True]

            # Writing target temp encodes SetDeciTem in tenths (23.5 -> 235)
            res = await tr.set_props([PropValue(PropKey(did, *PROP_TARGET_TEMP), 23.5)])
            assert res[0].code == 0
            assert srv.state["SetDeciTem"] == 235
            assert srv.commands_received[-1]["opt"] == ["SetDeciTem"]
            assert srv.commands_received[-1]["p"] == [235]
        finally:
            await tr.stop()
    finally:
        await srv.stop()


@pytest.mark.asyncio
async def test_commercial_sttem_panel_and_empty_probe_fallback_to_core_cols() -> None:
    srv_st = _FakeGreeUdpServer(
        cipher_ver=1,
        mac="a0b1c2d3e4f6",
        mid="16801",
        supported_cols={"Pow", "Mod", "StTem", "InTem", "WdSpd"},
        initial_state={"Pow": 1, "Mod": 4, "StTem": 25, "InTem": 22, "WdSpd": 2},
    )
    port_st = await srv_st.start()
    try:
        bus = EventBus()
        tr = GreeTransport(
            bus,
            GreeConfig(host="127.0.0.1", port=port_st, timeout=0.4),
            confirm_delay=0.05,
        )
        await tr.start()
        try:
            did = "gree:a0b1c2d3e4f6"
            pvs = await tr.get_props([PropKey(did, *PROP_TARGET_TEMP), PropKey(did, *PROP_CURRENT_TEMP)])
            assert [p.value for p in pvs] == [25.0, 22.0]
            await tr.set_props([PropValue(PropKey(did, *PROP_TARGET_TEMP), 22.0)])
            assert srv_st.state["StTem"] == 22
            assert srv_st.commands_received[-1]["opt"] == ["StTem"]
        finally:
            await tr.stop()
    finally:
        await srv_st.stop()

    # When all probe batches return None/empty, fallback is CORE_COLS (never ["hid"])
    srv_empty = _FakeGreeUdpServer(
        cipher_ver=1,
        mac="a0b1c2d3e4f7",
        mid="16802",
        supported_cols=set(),
    )
    port_empty = await srv_empty.start()
    try:
        client = GreeLanClient(GreeConfig(host="127.0.0.1", port=port_empty, timeout=0.15))
        await client.connect()
        assert client.active_cols["a0b1c2d3e4f7"] == CORE_COLS
        assert all(cols != ["hid"] for cols in srv_empty.queried_cols)
        await client.close()
    finally:
        await srv_empty.stop()


@pytest.mark.asyncio
async def test_physical_panel_mutation_sync_and_temsen_calibration_in_transport() -> None:
    srv = _FakeGreeUdpServer(
        cipher_ver=2,
        mac="223344556677",
        initial_state={
            "Pow": 1,
            "Mod": 1,
            "SetTem": 24,
            "TemRec": 0,
            "TemUn": 0,
            "WdSpd": 1,
            "TemSen": 66,  # +40 offset -> 26.0 C
        },
    )
    port = await srv.start()
    try:
        bus = EventBus()
        prop_events: list[PropValue] = []
        bus.subscribe(PROP, prop_events.append)

        tr = GreeTransport(
            bus,
            GreeConfig(host="127.0.0.1", port=port, timeout=0.5),
            confirm_window=0.2,
            poll_interval=0.25,
            confirm_delay=0.1,
        )
        await tr.start()
        try:
            did = "gree:223344556677"
            pvs = await tr.get_props([PropKey(did, *PROP_CURRENT_TEMP), PropKey(did, *PROP_TARGET_TEMP)])
            assert [p.value for p in pvs] == [26.0, 24.0]

            # Physical wall panel changes target temp and room cools to 5.0 C (raw 45 with +40 offset)
            srv.state["SetTem"] = 21
            srv.state["TemSen"] = 45
            await asyncio.sleep(0.4)

            pvs_after = await tr.get_props([PropKey(did, *PROP_CURRENT_TEMP), PropKey(did, *PROP_TARGET_TEMP)])
            assert [p.value for p in pvs_after] == [5.0, 21.0]
            assert any(pv.key == PropKey(did, *PROP_TARGET_TEMP) and pv.value == 21.0 for pv in prop_events)
            assert any(pv.key == PropKey(did, *PROP_CURRENT_TEMP) and pv.value == 5.0 for pv in prop_events)

            # Fast post-write confirmation readback confirms write & clears pending, then catches panel edit
            await tr.set_props([PropValue(PropKey(did, *PROP_FAN), 5)])
            await asyncio.sleep(0.18)
            assert not tr._devices[did].pending

            srv.state["WdSpd"] = 4  # wall panel steps fan to 4
            await asyncio.sleep(0.3)
            fan_pv = await tr.get_props([PropKey(did, *PROP_FAN)])
            assert fan_pv[0].value == 4
        finally:
            await tr.stop()
    finally:
        await srv.stop()


@pytest.mark.asyncio
async def test_subunit_discovery_poll_command_and_mismatched_inner_mac() -> None:
    sub_units = {
        "cc0000000001": {
            "name": "Master Bedroom",
            "model": "GMV-IDU",
            "mid": "80300",
            "ver": "1.0",
            "state": {
                "Pow": 1,
                "Mod": 1,
                "SetTem": 25,
                "TemRec": 0,
                "TemUn": 0,
                "WdSpd": 2,
                "TemSen": 64,
            },
        },
        "cc0000000002": {
            "name": "Study Room",
            "model": "GMV-IDU",
            "mid": "80300",
            "ver": "1.0",
            "state": {
                "Pow": 0,
                "Mod": 4,
                "SetTem": 21,
                "TemRec": 0,
                "TemUn": 0,
                "WdSpd": 1,
                "TemSen": 60,
            },
        },
    }
    srv = _FakeGreeUdpServer(
        cipher_ver=1,
        mac="aa0000000000",
        mid="80300",
        sub_cnt=2,
        sub_units=sub_units,
        mismatch_inner_mac="998877665544",  # inner pack["mac"] differs from outer cid
    )
    port = await srv.start()
    try:
        bus = EventBus()
        dev_events: list[Any] = []
        bus.subscribe(DEVICES, dev_events.append)

        tr = GreeTransport(
            bus,
            GreeConfig(host="127.0.0.1", port=port, timeout=0.5),
            poll_interval=4.0,
            confirm_delay=0.1,
        )
        await tr.start()
        try:
            devs = await tr.list_devices()
            dids = {d.did: d for d in devs}
            assert set(dids) == {"gree:cc0000000001", "gree:cc0000000002"}
            assert dids["gree:cc0000000001"].parent_did == "gree:aa0000000000"
            assert dids["gree:cc0000000002"].parent_did == "gree:aa0000000000"
            assert len(dev_events) == 1

            pvs = await tr.get_props(
                [
                    PropKey("gree:cc0000000001", *PROP_CURRENT_TEMP),
                    PropKey("gree:cc0000000002", *PROP_ON),
                ]
            )
            assert [p.value for p in pvs] == [24.0, False]

            # Command to sub-unit must include "sub": sub_mac
            await tr.set_props([PropValue(PropKey("gree:cc0000000002", *PROP_ON), True)])
            assert sub_units["cc0000000002"]["state"]["Pow"] == 1
            assert srv.commands_received[-1]["sub"] == "cc0000000002"
        finally:
            await tr.stop()
    finally:
        await srv.stop()


def test_platform_registry_spec_entities_and_entry_options() -> None:
    reg = PlatformRegistry()
    loaded = reg.load_builtins(["unihome.platforms.gree:platform"])
    assert loaded == ["gree"]
    plat = reg.get("gree")
    assert isinstance(plat, GreePlatform)
    assert plat.name == "gree"
    assert plat.title == "Gree"
    assert plat.catalog().get(MODEL) is not None
    assert isinstance(plat.converter_for(MODEL), GreeConverter)

    # Spec builds climate + extra switches cleanly
    loader = SpecLoader(fetcher=None)
    loader.add(SPEC_DOC, model=MODEL)
    spec = loader.cached(URN)
    assert spec is not None
    ents = build_entities(spec, MODEL, hide_non_standard=True)
    climates = [e for e in ents if e.platform is EntityPlatform.CLIMATE]
    switches = [e for e in ents if e.platform is EntityPlatform.SWITCH]
    assert len(climates) == 1
    assert "swing" in climates[0].props
    assert "swing_horizontal" in climates[0].props
    assert len(switches) == 6
    assert all(not e.disabled for e in switches)

    # entry_platform_options returns None when disabled or empty
    assert entry_platform_options({}) is None
    assert entry_platform_options({"gree": {}}) is None
    assert entry_platform_options({"gree": {"host": ""}}) is None
    assert entry_platform_options({"gree": {"enabled": False, "host": "192.0.2.10"}}) is None
    assert entry_platform_options({"gree": {"enabled": True, "devices": []}}) is None
    assert entry_platform_options({"gree": {"devices": [{"host": "192.0.2.10", "enabled": False}]}}) is None

    opts = entry_platform_options({"gree": {"host": "192.0.2.10", "mac": "aabbccddeeff"}})
    assert opts == {
        "enabled": True,
        "transports": {"lan": [{"host": "192.0.2.10", "port": 7000, "mac": "aabbccddeeff"}]},
    }
    rep = build_platform_transports(reg, {"gree": opts}, EventBus())
    assert not rep.errors
    assert len(rep.transports) == 1
    assert isinstance(rep.transports[0].transport, GreeTransport)
