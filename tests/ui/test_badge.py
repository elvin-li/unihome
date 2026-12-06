"""Per-device path badge ("本地" / "云端") and its reason, from router.explain() or the snapshot."""
from __future__ import annotations

import pytest

from custom_components.unihome.core.badge import locality, normalize_explain, route_badge
from tests.ha.conftest import light_info
from unihome.core.types import DeviceInfo, TransportKind


def row(path="xiaomihub", kind="xiaomihub", paths=(("xiaomihub", "xiaomihub"),), **kw):
    r = {"path": path, "kind": kind, "p50_ms": 4.0, "fallbacks": [n for n, _ in paths if n != path],
         "pinned": None, "circuit": "closed", "paths": [{"name": n, "kind": k} for n, k in paths]}
    r.update(kw)
    return r


@pytest.mark.parametrize("kind,want", [("xiaomihub", "local"), ("miio_lan", "local"), ("ble", "local"),
                                       ("central_mips", "local"), ("gateway_root", "local"),
                                       ("cloud_mqtt", "cloud"), ("cloud_http", "cloud"), (None, "none")])
def test_locality(kind, want):
    assert locality(kind) == want


def test_reason_codes_from_snapshot():
    assert route_badge(row())["code"] == "only_path"
    two = (("xiaomihub", "xiaomihub"), ("cloud_http", "cloud_http"))
    b = route_badge(row(paths=two))
    assert b == {"locality": "local", "code": "best", "why": None, "order": ["xiaomihub", "cloud_http"], "p50_ms": 4.0}
    assert route_badge(row(paths=two, pinned="xiaomihub"))["code"] == "pinned"
    assert route_badge(row(paths=two, circuit="open"))["code"] == "circuit_open"
    cloud = route_badge(row(path="cloud_http", kind="cloud_http", paths=two))
    assert cloud["locality"] == "cloud" and cloud["code"] == "local_down"
    assert route_badge(row(path="cloud_http", kind="cloud_http", paths=(("cloud_http", "cloud_http"),)))["code"] == "only_path"
    none = route_badge(row(path=None, kind=None, paths=()))
    assert none["locality"] == "none" and none["code"] == "no_path" and none["order"] == []


def test_explain_shapes():
    assert normalize_explain(None) is None
    assert normalize_explain("fastest p95") == {"order": [], "why": "fastest p95"}
    assert normalize_explain([{"path": "a", "why": "w"}, {"path": "b"}]) == {"order": ["a", "b"], "why": "w"}
    assert normalize_explain({"order": ["a", {"name": "b"}], "reason": "r"}) == {"order": ["a", "b"], "why": "r"}
    got = normalize_explain({"ops": {"read": {"order": ["a"], "why": ["push path", "p50 3 ms"]}}})
    assert got == {"order": ["a"], "why": "push path; p50 3 ms"}
    assert normalize_explain({"why": "x" * 999})["why"] == "x" * 300


def test_explain_order_wins_and_text_is_kept():
    two = (("xiaomihub", "xiaomihub"), ("cloud_mqtt", "cloud_mqtt"))
    b = route_badge(row(paths=two), {"order": ["cloud_mqtt", "xiaomihub"], "why": "xiaomihub timed out 3x"})
    assert b["locality"] == "cloud" and b["order"] == ["cloud_mqtt", "xiaomihub"]
    assert b["why"] == "xiaomihub timed out 3x" and b["code"] == "local_down"
    b = route_badge(row(paths=two), {"order": ["xiaomihub", "cloud_mqtt"], "why": "push, p50 4 ms"})
    assert b["code"] == "router" and b["locality"] == "local"

    reason_obj = {"code": "local_first", "text_en": "Local path xiaomihub, 2.5 ms.", "text_zh": "本地路径本地中枢,通常 2.5 毫秒。"}
    assert normalize_explain({"order": ["xiaomihub"], "reason": reason_obj}, lang="zh-Hans")["why"] == "本地路径本地中枢,通常 2.5 毫秒。"
    assert normalize_explain({"order": ["xiaomihub"], "reason": reason_obj}, lang="en")["why"] == "Local path xiaomihub, 2.5 ms."
    assert route_badge(row(paths=two), {"ops": {"read": {"order": ["xiaomihub"], "reason": reason_obj}}}, lang="zh")["why"] == "本地路径本地中枢,通常 2.5 毫秒。"


@pytest.fixture
async def loaded(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(extra={"room": "Study"}),
                                          DeviceInfo(did="blt.9", model="fake.plug.v1", name="T", protocol="ble")])
    harness.probe_open.add(("127.0.0.1", 1883))
    return await harness.setup()


async def test_devices_rows_carry_badge(hass, loaded, ws):
    _, _, res = await ws("unihome/devices")
    lamp = next(d for d in res["devices"] if d["did"] == "1001")
    assert lamp["badge"]["locality"] == "local" and lamp["badge"]["code"] in ("only_path", "best")
    assert lamp["badge"]["order"][0] == "xiaomihub"


async def test_devices_rows_use_router_explain(hass, loaded, ws):
    rt = loaded.runtime_data

    class WithExplain:
        def __init__(self, r):
            self._r = r

        def explain(self, did):
            if did == "blt.9":
                raise RuntimeError("boom")   # a failing explain never breaks the list
            return {"order": ["xiaomihub"], "why": "push path, p50 4 ms"}

        def __getattr__(self, name):
            return getattr(self._r, name)

    rt.stack.router = WithExplain(rt.stack.router)
    _, _, res = await ws("unihome/devices")
    by = {d["did"]: d for d in res["devices"]}
    assert by["1001"]["badge"]["why"] == "push path, p50 4 ms"
    assert by["blt.9"]["badge"]["why"] is None
