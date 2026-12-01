"""Fuzz/property tests for cloud JSON: MIoT API results (props, devices, homes, bindkeys,
actions), the OAuth token/API bodies, the legacy account and RC4 replies, and cloud MQTT push."""
from __future__ import annotations

import asyncio
import json
import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.transports.base import TransportError
from unihome.transports.cloud import account as ACC
from unihome.transports.cloud import api as API
from unihome.transports.cloud import legacy as LEG
from unihome.transports.cloud import oauth as OA
from unihome.transports.cloud import rc4
from unihome.transports.cloud.mqtt_transport import CloudMqttTransport
from unihome.transports.cloud.regions import CloudEndpoints
from unihome.transports.cloud.tokens import MemoryTokenStore

from .strategies import HOSTILE_JSON, json_values

FAKE_ACCESS = "fake-access-token-0001"
FAKE_REFRESH = "fake-refresh-token-0001"

ids = st.one_of(st.integers(0, 4), json_values)
rows = st.fixed_dictionaries({}, optional={"did": st.one_of(st.just("1"), json_values), "siid": ids,
                                           "piid": ids, "value": json_values, "code": ids})
results = st.one_of(json_values, st.lists(st.one_of(rows, json_values), max_size=5))
bodies = st.one_of(json_values, st.fixed_dictionaries(
    {"code": st.one_of(st.just(0), json_values)}, optional={"result": results, "message": json_values}))


class FakeApi(API.CloudApi):
    style = "fake"
    path_prop_get = "/get"
    path_prop_set = "/set"
    path_action = "/action"

    def __init__(self, body):
        self.body = body

    async def _call(self, path, payload):
        return self.body

    async def device_list(self):
        return []


KEYS = [PropKey("1", 2, 1), PropKey("1", 2, 2), PropKey("2", 3, 1)]


def _run(coro):
    return asyncio.run(coro)


async def _cloud_or_error(coro):
    try:
        return await coro
    except API.CloudError:
        return None


@given(bodies)
def test_prop_get_and_set_never_raise(body):
    api = FakeApi(body)

    async def go():
        got = await _cloud_or_error(api.prop_get(KEYS, TransportKind.CLOUD_HTTP))
        if got is not None:
            assert [p.key for p in got] == KEYS and all(isinstance(p.code, int) for p in got)
        put = await _cloud_or_error(api.prop_set([PropValue(k, 1) for k in KEYS], TransportKind.CLOUD_HTTP))
        if put is not None:
            assert [p.key for p in put] == KEYS and all(isinstance(p.code, int) for p in put)
        homes = await _cloud_or_error(api.get_homes())
        assert homes is None or all(isinstance(h, dict) for h in homes)
        key = await _cloud_or_error(api.ble_bindkey("blt.1"))
        assert key is None or isinstance(key, str)
        act = await _cloud_or_error(api.action(ActionCall("1", 2, 1, [])))
        assert act is None or isinstance(act, dict)
        cert = await _cloud_or_error(api.central_cert(b"csr"))
        assert cert is None

    _run(go())


@pytest.mark.parametrize("result", [
    5, True, '"x"',
    '[{"did":"1","siid":Infinity,"piid":1,"value":1}]',
    '[{"did":"1","siid":2,"piid":1,"value":1,"code":"x"}]',
    '[{"did":"1","siid":2,"piid":1,"value":1,"code":-Infinity}]',
    '[{"did":"1","siid":2,"piid":1,"value":1,"code":[1]}]',
])
def test_prop_rows_with_bad_types_are_no_result(result):
    # regression: a non-list result raised TypeError; Infinity ids/codes raised OverflowError;
    # a bad "code" in prop/get raised ValueError/TypeError outside the per-row guard
    body = json.loads('{"code":0,"result":' + (result if isinstance(result, str) else json.dumps(result)) + "}")
    api = FakeApi(body)
    got = _run(api.prop_get(KEYS, TransportKind.CLOUD_HTTP))
    assert [p.code for p in got] == [API.CODE_NO_RESULT] * 3
    put = _run(api.prop_set([PropValue(k, 1) for k in KEYS], TransportKind.CLOUD_HTTP))
    assert [p.code for p in put] == [API.CODE_NO_RESULT] * 3


def test_good_rows_survive_bad_neighbours():
    body = json.loads('{"code":0,"result":[7,{"did":"1","siid":Infinity,"piid":1},'
                      '{"did":"1","siid":2,"piid":1,"value":5,"code":"x"},'
                      '{"did":"1","siid":2,"piid":2,"value":true,"code":0}]}')
    got = _run(FakeApi(body).prop_get(KEYS, TransportKind.CLOUD_HTTP))
    assert [(p.value, p.code) for p in got] == [(None, -1), (True, 0), (None, -1)]


def test_homelist_not_a_list():
    # regression: {"homelist": 5} raised TypeError from get_homes
    for hl in (5, True, "abc", {"a": 1}):
        assert _run(FakeApi({"code": 0, "result": {"homelist": hl}}).get_homes()) == []


dev_rows = st.fixed_dictionaries({}, optional={
    k: st.one_of(st.text(max_size=5), json_values)
    for k in ("did", "model", "name", "spec_type", "urn", "token", "localip", "mac", "parent_id", "isOnline")})
dev_results = st.one_of(json_values, st.fixed_dictionaries({}, optional={
    "list": st.one_of(json_values, st.lists(st.one_of(dev_rows, json_values), max_size=4)),
    "has_more": json_values, "next_start_did": json_values}))


@given(st.one_of(json_values, dev_rows))
def test_parse_device_never_raises(d):
    dev = API.parse_device(d)
    assert dev is None or (isinstance(dev, DeviceInfo) and dev.did and dev.model)


class _OAuthApiFake(OA.OAuthApi):
    def __init__(self, bodies):
        self.page_size = 10
        self.bodies = list(bodies)

    async def _call(self, path, payload):
        return self.bodies.pop(0) if len(self.bodies) > 1 else self.bodies[0]


class _LegacyApiFake(LEG.LegacyApi):
    def __init__(self, body):
        self.body = body

    async def _call(self, path, payload):
        return self.body


@given(st.lists(st.one_of(dev_results.map(lambda r: {"code": 0, "result": r}), bodies), min_size=1, max_size=3))
def test_device_list_raises_only_cloud_error(pages):
    for api in (_OAuthApiFake(pages), _LegacyApiFake(pages[0])):
        out = _run(_cloud_or_error(api.device_list()))
        assert out is None or all(isinstance(d, DeviceInfo) for d in out)


@pytest.mark.parametrize("result", ['{"list":5}', '{"list":[5,"x",null]}', '[1,2]', '"abc"', "null", "0"])
def test_device_list_wrong_types(result):
    # regression: a non-object result or non-list "list" raised AttributeError/TypeError
    body = json.loads('{"code":0,"result":' + result + "}")
    for api in (_OAuthApiFake([body]), _LegacyApiFake(body)):
        out = _run(_cloud_or_error(api.device_list()))
        assert out in (None, [])


@given(st.lists(st.one_of(json_values, st.fixed_dictionaries({}, optional={
    "id": json_values, "name": json_values, "uid": json_values, "dids": json_values,
    "roomlist": st.one_of(json_values, st.lists(st.fixed_dictionaries({}, optional={
        "id": json_values, "name": json_values, "dids": json_values}), max_size=3))})), max_size=3))
def test_parse_homes_never_raises(raw):
    for h in ACC._parse_homes(raw):
        assert all(isinstance(d, str) for d in h.dids)
        assert all(isinstance(d, str) for r in h.rooms for d in r.dids)


def test_parse_homes_non_list_dids():
    # regression: "dids": 5 raised TypeError; "dids": "abc" became ["a", "b", "c"]
    [h] = ACC._parse_homes([{"id": 1, "dids": 5, "roomlist": [{"id": 2, "dids": "abc"}, 3]}])
    assert h.dids == [] and [r.dids for r in h.rooms] == [[]]


# ---- OAuth HTTP bodies ----------------------------------------------------------

class _Resp:
    def __init__(self, status, text):
        self.status, self._text = status, text

    async def json(self, content_type=None):
        return json.loads(self._text)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    closed = False

    def __init__(self, text, status=200):
        self.text, self.status = text, status

    def get(self, url, **kw):
        return _Resp(self.status, self.text)

    post = get


class _Clock:
    t = 1_000_000.0

    def __call__(self):
        return self.t


# loopback-only endpoints; the fake session never opens a socket anyway
FAKE_EP = CloudEndpoints("cn", "http://127.0.0.1:9", "http://127.0.0.1:9/app", "http://127.0.0.1:9/app",
                         "127.0.0.1", 9, False)


def _oauth(text, status=200, token=None):
    store = MemoryTokenStore(token)
    return OA.OAuthClient(FAKE_EP, store, client_id="fake-client", redirect_uri="http://127.0.0.1/cb",
                          device_id="unihome.test", session=_Session(text, status), clock=_Clock())


TOKEN = {"kind": "oauth", "access_token": FAKE_ACCESS, "refresh_token": FAKE_REFRESH, "expires_at": 0.0}
token_bodies = st.one_of(json_values, st.fixed_dictionaries({"code": st.just(0), "result": st.one_of(
    json_values, st.fixed_dictionaries({"access_token": st.just("fake-new-access"),
                                        "refresh_token": st.just("fake-new-refresh")},
                                       optional={"expires_in": json_values}))}))


@given(st.one_of(token_bodies.map(json.dumps), st.sampled_from([d.decode("latin-1") for d in HOSTILE_JSON])))
def test_token_refresh_raises_only_cloud_errors(text):
    c = _oauth(text, token=dict(TOKEN))

    async def go():
        try:
            tok = await c.access_token()
        except API.CloudError:
            return
        assert tok == "fake-new-access"
        exp = c._token["expires_at"]
        assert math.isfinite(exp) and exp > _Clock.t

    _run(go())


@pytest.mark.parametrize("expires_in,want", [
    ('"x"', 3600.0), ("null", 3600.0), ("[1]", 3600.0), ("Infinity", 3600.0), ("NaN", 3600.0),
    ("-5", 3600.0), ("0", 3600.0), ("7200", 7200.0), ('"600"', 600.0)])
def test_token_expires_in_is_sanitised(expires_in, want):
    # regression: "x"/null/[1] raised ValueError/TypeError; NaN never compared stale and
    # Infinity never expired, so the token was never refreshed
    text = '{"code":0,"result":{"access_token":"fake-a","refresh_token":"fake-r","expires_in":' + expires_in + "}}"
    c = _oauth(text, token=dict(TOKEN))
    assert _run(c.access_token()) == "fake-a"
    assert c._token["expires_at"] == _Clock.t + want


@pytest.mark.parametrize("text", ["not json", "<html>502</html>", "", "[" * 100_000])
def test_api_body_that_is_not_json_is_cloud_error(text):
    # regression: a 200 reply that is not JSON raised JSONDecodeError/RecursionError, not CloudError
    c = _oauth(text, token={**TOKEN, "expires_at": 1e12})
    api = OA.OAuthApi(c)
    with pytest.raises(API.CloudError):
        _run(api.prop_get(KEYS, TransportKind.CLOUD_HTTP))
    c2 = _oauth(text, token=dict(TOKEN))
    with pytest.raises(API.CloudError):
        _run(c2.access_token())


def test_oauth_repr_has_no_tokens():
    c = _oauth("{}", token=dict(TOKEN))
    _run(c._load())
    assert FAKE_ACCESS not in repr(c) and FAKE_REFRESH not in repr(c)


# ---- legacy account + RC4 --------------------------------------------------------

@given(st.one_of(json_values.map(json.dumps), st.text(max_size=30),
                 st.sampled_from([d.decode("latin-1") for d in HOSTILE_JSON])),
       st.booleans())
def test_legacy_strip_raises_only_cloud_error(text, prefix):
    try:
        out = LEG._strip(("&&&START&&&" if prefix else "") + text)
    except API.CloudError:
        return
    assert isinstance(out, dict)


SN = rc4.sign_nonce("AAECAwQFBgcICQoLDA0ODw==", rc4.make_nonce(1_700_000_000.0, lambda n: b"\x01" * n))


@given(st.text(max_size=80))
def test_rc4_round_trip(text):
    assert rc4.decrypt(SN, rc4.encrypt(SN, text)) == text.encode()


@given(st.binary(max_size=60))
def test_rc4_decrypt_raises_only_value_error(raw):
    try:
        rc4.decrypt(SN, raw)
    except ValueError:   # binascii.Error
        pass


# ---- cloud MQTT push -------------------------------------------------------------

class _NullClient:
    def __init__(self, *a, **kw):
        pass


def _mqtt():
    bus = EventBus()
    seen = []
    for t in (topics.PROP, topics.EVENT, topics.AVAILABILITY):
        bus.subscribe(t, seen.append)
    c = _oauth("{}", token=dict(TOKEN))
    return CloudMqttTransport(bus, c, client_factory=_NullClient), seen


push_params = st.fixed_dictionaries({}, optional={
    "did": json_values, "siid": ids, "piid": ids, "eiid": ids, "value": json_values,
    "arguments": json_values, "args": json_values})
push_topics = st.one_of(
    st.tuples(st.sampled_from(["properties_changed", "event_occured"]),
              st.sampled_from(["2", "x", "-1", "99999999999999999999"]), st.sampled_from(["1", "y"])
              ).map(lambda t: f"device/1/up/{t[0]}/{t[1]}/{t[2]}"),
    st.just("device/1/state/x"), st.text(max_size=20))


@given(push_topics, st.one_of(
    st.fixed_dictionaries({}, optional={"params": st.one_of(push_params, st.lists(push_params, max_size=2),
                                                            json_values),
                                        "event": json_values}).map(lambda d: json.dumps(d).encode()),
    st.sampled_from(HOSTILE_JSON), st.binary(max_size=30)))
def test_cloud_mqtt_on_message_never_raises(topic, payload):
    t, seen = _mqtt()
    t._on_message(topic, payload, 0, False)
    for m in seen:
        if isinstance(m, PropValue):
            assert isinstance(m.key.siid, int) and isinstance(m.key.piid, int)
        elif isinstance(m, Event):
            assert isinstance(m.args, list) and all(isinstance(a, dict) for a in m.args)


@pytest.mark.parametrize("payload", [
    b'{"params":{"siid":Infinity,"piid":1,"value":1}}',
    b'{"params":{"siid":2,"eiid":-Infinity}}',
    b"[" * 100_000,
])
def test_cloud_mqtt_overflow_and_depth(payload):
    # regression: Infinity ids raised OverflowError and deep JSON RecursionError out of the
    # MQTT reader callback
    t, seen = _mqtt()
    t._on_message("device/1/up/properties_changed/2/1", payload, 0, False)
    t._on_message("device/1/up/event_occured/2/1", payload, 0, False)
    assert seen == []


def test_transport_error_is_base_of_cloud_error():
    assert issubclass(API.CloudError, TransportError)
