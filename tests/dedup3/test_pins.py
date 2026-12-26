"""dedup3: behaviour pins for every group merged in R11 (written before the merges).

golden.json was produced by tests/dedup3/make_golden.py on main 433146e, before any merge.
"""
from __future__ import annotations

import asyncio
import json
import os
import ssl
import sys
import tempfile
from pathlib import Path

import pytest

from tests.dedup3 import make_golden

HERE = Path(__file__).parent
GOLDEN = json.loads((HERE / "golden.json").read_text(encoding="utf-8"))
sys.path.insert(0, str(HERE.parent / "ha" / "stubs"))


# ------------------------------------------------------------ gateway_root plans
def test_root_plans_match_golden():
    assert json.loads(json.dumps(make_golden._plans())) == GOLDEN["plans"]


# ------------------------------------------------------------ keyword mappers
@pytest.mark.parametrize("name", sorted(GOLDEN["mappers"]))
def test_keyword_mappers_match_golden(name):
    expected = dict(GOLDEN["mappers"][name])
    if name == "activity_word":
        # Station/mop washing states map to cleaning beyond the historical baseline.
        expected["Washing"] = "cleaning"
    elif name == "hvac_for":
        # Chinese MIoT HVAC mode descriptions align with hvac_mode_from_text.
        expected.update({
            "制冷": "cool",
            "制热": "heat",
            "送风": "fan_only",
            "除湿": "dry",
            "自动": "auto",
            "智能": "auto",
        })
    assert make_golden._mappers()[name] == expected


def test_predicates_match_golden():
    assert make_golden._predicates() == GOLDEN["predicates"]


def test_numeric_str_and_is_mac_keep_their_error_types():
    from unihome.ble.mibeacon import is_mac
    from unihome.core.values import _numeric_str

    with pytest.raises(TypeError):
        _numeric_str(None)  # type: ignore[arg-type]
    assert is_mac("AA:BB:CC:DD:EE:FF") is True and is_mac("x") is False


# ------------------------------------------------------------ PEM helpers
def _two_certs() -> bytes:
    from tests.central.fakes import Pki

    pki = Pki()
    b = pki.client_bundle()
    return b.cert_pem + b"junk line\n" + b.ca_pem, b


def test_pem_block_splitters_agree():
    from unihome import account_providers as ap
    from unihome.transports.central_mips import certs

    data, _ = _two_certs()
    for fn in (ap._pem_blocks, certs._pem_cert_blocks):
        blocks = fn(data)
        assert len(blocks) == 2
        assert all(b.startswith(b"-----BEGIN CERTIFICATE-----") and b.endswith(b"-----END CERTIFICATE-----\n")
                   for b in blocks)
        assert fn(b"") == [] and fn(b"-----BEGIN CERTIFICATE-----\nabc\n") == []
        assert fn("é".encode() + data) == blocks


def test_client_contexts_load_the_bundle_and_leave_no_temp_dir(monkeypatch):
    from unihome import account_providers as ap
    from unihome.transports.central_mips import certs

    _, bundle = _two_certs()
    made: list[str] = []
    real = tempfile.mkdtemp

    def spy(*a, **kw):
        p = real(*a, **kw)
        made.append(p)
        return p

    monkeypatch.setattr(tempfile, "mkdtemp", spy)
    ctx = ap._client_ctx_for_fetch(bundle)
    assert ctx.verify_mode == ssl.CERT_NONE and ctx.check_hostname is False
    ctx2, pin = certs.build_ssl_context_with_pin(bundle)
    assert ctx2.verify_mode == ssl.CERT_REQUIRED and pin is None
    names = [os.path.basename(p) for p in made]
    assert names[0].startswith("unihome-pin-") and names[1].startswith("unihome-mips-")
    assert not any(os.path.exists(p) for p in made)
    assert ap._client_ctx_for_fetch(None).verify_mode == ssl.CERT_NONE
    assert len(made) == 2                       # no bundle -> no temp dir

    class Bad:
        cert_pem, key_pem = b"x", b"y"

    with pytest.raises(ssl.SSLError):
        ap._client_ctx_for_fetch(Bad())
    assert len(made) == 3 and not os.path.exists(made[-1])


# ------------------------------------------------------------ MQTT packet constants
def test_mqtt_nibble_constants_and_helpers():
    from unihome.daemon import mqtt as d
    from unihome.transports.cloud import mqtt_client as c

    want = {"CONNECT": 1, "CONNACK": 2, "PUBLISH": 3, "PUBACK": 4, "SUBSCRIBE": 8, "SUBACK": 9,
            "UNSUBSCRIBE": 10, "UNSUBACK": 11, "PINGREQ": 12, "PINGRESP": 13, "DISCONNECT": 14}
    for mod in (d, c):
        assert {k: getattr(mod, k) for k in want} == want
        assert mod.MAX_PACKET == 1 << 20
        assert mod.packet(3, 1, b"ab") == bytes([0x31, 2]) + b"ab"
    assert (c.PUBREC, c.PUBREL, c.PUBCOMP) == (5, 6, 7)

    async def go():
        for mod in (d, c):
            r = asyncio.StreamReader()
            r.feed_data(mod.packet(9, 0, b"\x00\x01\x00"))
            r.feed_eof()
            assert await mod.read_packet(r) == (9, 0, b"\x00\x01\x00")

    asyncio.run(go())


# ------------------------------------------------------------ cloud token load
@pytest.mark.parametrize("kind", ["legacy", "oauth"])
def test_cloud_token_load_takes_only_its_kind_once(kind):
    from unihome.transports.cloud.legacy import LegacyAuth
    from unihome.transports.cloud.oauth import OAuthClient
    from unihome.transports.cloud.regions import CloudEndpoints

    class Store:
        def __init__(self, data):
            self.data, self.loads = data, 0

        async def load(self):
            self.loads += 1
            return self.data

    def make(store):
        if kind == "legacy":
            return LegacyAuth(CloudEndpoints.for_region("cn"), store, username="u", password="p")
        return OAuthClient(CloudEndpoints.for_region("cn"), store, client_id="1", redirect_uri="x",
                           device_id="d")

    async def go():
        for data, expect in (({"kind": kind, "a": 1}, {"kind": kind, "a": 1}),
                             ({"kind": "other"}, None), (None, None), ({}, None)):
            s = Store(data)
            obj = make(s)
            await obj._load()
            await obj._load()
            assert obj._token == expect and s.loads == 1 and obj._loaded is True

    asyncio.run(go())


# ------------------------------------------------------------ copied tables
def test_lock_action_tables():
    from unihome.ble import objects
    from unihome.transports.gateway_root.converters import semantics

    want = {0: "unlock_outside", 1: "lock", 2: "anti_lock_on", 3: "anti_lock_off", 4: "unlock_inside",
            5: "lock_inside", 6: "child_lock_on", 7: "child_lock_off", 8: "lock_outside", 15: "abnormal"}
    assert objects.LOCK_ACTIONS == want and semantics.LOCK_ACTIONS == want


def test_action_error_code_tables():
    from unihome.router import router
    from unihome.transports.miio_lan import transport

    amb = frozenset({-10006, -4020, -704220043, -704030013, -704040002, -705201013})
    uns = frozenset({-4003, -4004, -32601, -4001, -704042011, -704083036})
    assert router._AMBIGUOUS_ACTION_CODES == amb == transport._ACTION_AMBIGUOUS_CODES
    assert router._ACTION_UNSUPPORTED_CODES == uns == transport._ACTION_UNSUPPORTED_CODES
    assert router._UNSUPPORTED_CODES == frozenset({-4003, -4004, -32601, -4001})


def test_cloud_regions():
    from custom_components.unihome import const
    from unihome.transports.cloud import regions

    assert const.CLOUD_REGIONS == regions.REGIONS == ("cn", "de", "sg", "us", "ru", "i2")


def test_ai_lock_words():
    from unihome.ai import catalog, plan

    want = ("unlock", "open", "unlatch", "release", "disarm")
    assert catalog._LOCK_OPEN_WORDS == want and plan._UNLOCKING == want and plan._LOCKING == ("lock",)


# ------------------------------------------------------------ system health runtime lookup
def test_system_health_runtime_lookup():
    from custom_components.unihome import system_health
    from custom_components.unihome.ws import common as ws_common

    class Entry:
        def __init__(self, rt):
            self.runtime_data = rt

    class CE:
        def __init__(self, entries):
            self.entries = entries

        def async_entries(self, domain):
            assert domain == "unihome"
            return self.entries

    class Hass:
        def __init__(self, entries):
            self.config_entries = CE(entries)

    rt = object()
    for fn in (system_health._runtime, ws_common._runtime):
        assert fn(Hass([])) is None
        assert fn(Hass([Entry(None), Entry(rt), Entry(object())])) is rt
        assert fn(Hass([object()])) is None


# ------------------------------------------------------------ bench result shape
BENCH_KEYS = {
    "xiaomihub": ["set_confirmed", "get_cached", "action_publish", "push_to_bus", "start_ms", "idle_1s"],
    "gateway_root": ["get_cold", "get_cached", "set_echoed", "action_publish", "push_to_bus", "start_ms",
                     "idle_1s"],
    "central_mips": ["get_1", "get_2", "set_1", "action", "push_to_bus", "idle_1s", "start_ms",
                     "test_pki_gen_ms", "tls"],
    "miio_lan": ["get_1", "get_16_one_packet", "get_40_three_packets", "set_1", "action", "udp_requests_sent",
                 "get_40_parallel_2", "get_40_rtt5ms_sequential", "get_40_rtt5ms_parallel_2",
                 "first_request_with_handshake_ms", "start_ms", "idle_1s"],
    "cloud_http": ["get_1", "get_2", "set_1", "action", "start_ms", "note", "idle_1s"],
    "cloud_mqtt": ["push_to_bus", "start_ms", "idle_1s"],
}


async def test_bench_transport_result_keys_and_order():
    from bench import common, transports

    with common.loopback_only():
        res = await transports.run(quick=True)
    assert {k: list(v) for k, v in res.items()} == BENCH_KEYS
    for r in res.values():
        assert set(r["idle_1s"]) and all(set(r[k]) >= {"p50"} for k in r
                                         if isinstance(r[k], dict) and k != "idle_1s")


# ------------------------------------------------------------ miio one-call-per-value writes
async def test_miio_write_plans_codes_order_and_laziness():
    from unihome.core.types import PropKey, PropValue
    from unihome.transports.base import TransportError
    from unihome.transports.miio_lan import transport as T

    t = T.MiioLanTransport.__new__(T.MiioLanTransport)
    sent: list[str] = []
    replies = {"a": "ok", "b": ["ok", 1], "c": 0, "d": "busy", "e": TransportError("x"), "f": None}

    async def request(dev, method, params):
        sent.append(method)
        r = replies[method]
        if isinstance(r, Exception):
            raise r
        return r

    t._request = request
    vals = [PropValue(PropKey("1", 2, i), i) for i in range(8)]
    plans = [("a", []), ("b", []), ("c", []), ("d", []), ("e", []), None, ("f", []), ("e", [])]
    seen: list[int] = []

    def lazy():
        for v, p in zip(vals, plans):
            seen.append(len(sent))
            yield v, p

    replies["e"].code = -77
    res = await t._write_plans(object(), lazy())
    assert [r.code for r in res] == [0, 0, 0, -1, -77, T.CODE_UNMAPPED, -1, -77]
    assert [r.value for r in res] == list(range(8)) and all(r.source == t.kind for r in res)
    assert seen == [0, 1, 2, 3, 4, 5, 5, 6]                # each plan is read after the previous call
    assert sent == ["a", "b", "c", "d", "e", "f", "e"]


# ------------------------------------------------------------ SGCC statistics series
def test_sgcc_statistics_match_golden():
    from tests.dedup3 import sgcc_cases

    want = json.loads((HERE / "golden_sgcc.json").read_text(encoding="utf-8"))
    assert json.loads(json.dumps(sgcc_cases.build(), ensure_ascii=False)) == want
