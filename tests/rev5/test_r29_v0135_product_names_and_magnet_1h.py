"""Regression tests for v0.1.35: product names in filters/catalog/UI + 1-hour Zigbee magnet stability."""
from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.core import filters as flt  # noqa: E402
from unihome.core.bus import PROP, EventBus  # noqa: E402
from unihome.core.customizes.catalog import clear_market_index_cache, search_market_models  # noqa: E402
from unihome.core.customizes.product_names import (  # noqa: E402
    async_fetch_product_names,
    clear_product_names_cache,
    disambiguate_model_names,
    product_name,
)
from unihome.core.spec import DeviceSpec, Urn  # noqa: E402
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind  # noqa: E402
from unihome.router import TransportRouter  # noqa: E402
from unihome.stack import Stack  # noqa: E402
from unihome.transports.cloud.api import CloudApi  # noqa: E402
from unihome.transports.cloud.http_transport import CloudHttpTransport  # noqa: E402
from unihome.transports.gateway_root.mqtt_bridge import (  # noqa: E402
    GatewayRootConfig,
    GatewayRootTransport,
    MqttBridge,
)


class _DummyMqtt:
    def __init__(self) -> None:
        self.cb = None
        self.published: list[tuple[str, bytes]] = []

    def on_message(self, cb: Any) -> None:
        self.cb = cb

    def on_close(self, _cb: Any) -> None:
        pass

    async def connect(self) -> None:
        pass

    async def subscribe(self, _topics: Any) -> None:
        pass

    async def publish(self, topic: str, payload: bytes, *, qos: int = 0) -> None:
        self.published.append((topic, payload))

    async def disconnect(self) -> None:
        pass


class _FakeCloudApi(CloudApi):
    style = "oauth"
    path_prop_get = "/v2/miotspec/prop/get"
    path_prop_set = "/v2/miotspec/prop/set"
    path_action = "/v2/miotspec/action"

    def __init__(self, rows: list[dict[str, Any]], devices: list[DeviceInfo] | None = None) -> None:
        self._rows = rows
        self._devs = list(devices or [])
        self.calls: int = 0

    async def _call(self, _path: str, _payload: dict[str, Any]) -> Any:
        self.calls += 1
        return {"code": 0, "result": self._rows}

    async def device_list(self) -> list[DeviceInfo]:
        self.register_device_models(self._devs)
        return list(self._devs)


def test_product_names_bundled_builtin_and_disambiguation() -> None:
    clear_product_names_cache()
    assert "路由器" in product_name("xiaomi.router.rd08")
    assert "净水器" in product_name("chunmi.waterpuri.600j6")
    assert "鱼缸" in product_name("hfjh.fishbowl.m100")
    assert product_name("zhonghong.vrf.indoor") == "中弘中央空调内机"
    assert product_name("zhonghong.vrf.indoor", lang="en") == "Zhonghong VRF Indoor Unit"
    # English fallback for XG3-covered Xiaomi models
    assert product_name("lumi.sensor_magnet.aq2", lang="en") == "Aqara Door/Window Sensor"
    # Runtime extra overrides & misses
    assert product_name("custom.new.model1", extra={"custom.new.model1": "测试新设备"}) == "测试新设备"
    assert product_name("nonexistent.unknown.xyz") == ""

    # Disambiguate colliding product names cleanly
    mapped = disambiguate_model_names(
        ["acme.light.v1", "acme.light.v2", "xiaomi.router.rd08"],
        extra={"acme.light.v1": "智能吸顶灯", "acme.light.v2": "智能吸顶灯"},
    )
    assert mapped["acme.light.v1"] == "智能吸顶灯 (v1)"
    assert mapped["acme.light.v2"] == "智能吸顶灯 (v2)"
    assert "BE6500" in mapped["xiaomi.router.rd08"]


@pytest.mark.asyncio
async def test_async_fetch_product_names_handles_hit_miss_and_error() -> None:
    class _Resp:
        def __init__(self, status: int, body: Any = None) -> None:
            self.status = status
            self._body = body

        async def __aenter__(self) -> _Resp:
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

        async def json(self, content_type: Any = None) -> Any:
            return self._body

    class _Session:
        def get(self, url: str, timeout: Any = None) -> _Resp:
            if "acme.plug.hit" in url:
                return _Resp(200, {"code": 0, "data": {"name": "智能插座测试版"}})
            if "acme.plug.empty" in url:
                return _Resp(200, {"code": 0, "data": {}})
            raise TimeoutError("network timeout")

    got = await async_fetch_product_names(
        _Session(),
        ["acme.plug.hit", "acme.plug.empty", "acme.plug.err", "zhonghong.vrf.indoor", "*.glob.*"],
    )
    assert got == {"acme.plug.hit": "智能插座测试版", "acme.plug.empty": ""}


def test_filters_and_market_search_use_product_names() -> None:
    clear_market_index_cache()
    devs = [
        DeviceInfo(did="1", model="xiaomi.router.rd08", name="客厅路由", protocol="wifi"),
        DeviceInfo(did="2", model="zhonghong.vrf.indoor", name="主卧空调", protocol="wifi"),
        DeviceInfo(did="3", model="zimi.plug.zncz01", name="茶几插座", protocol="wifi"),
    ]
    ch = flt.choices(devs)
    assert [m["value"] for m in ch["models"]] == [
        "xiaomi.router.rd08",
        "zhonghong.vrf.indoor",
        "zimi.plug.zncz01",
    ]
    assert "BE6500" in ch["model_names"]["xiaomi.router.rd08"]
    assert ch["model_names"]["zhonghong.vrf.indoor"] == "中弘中央空调内机"
    assert ch["model_names"]["zimi.plug.zncz01"]

    res = search_market_models("净水器Q600", limit=10)
    assert any(it["model"] == "chunmi.waterpuri.600j6" and "净水器" in it["name"] for it in res["items"])


@pytest.mark.asyncio
async def test_ws_filters_customizes_and_device_payload_expose_product_names(tmp_path) -> None:
    from tests.ha.conftest import FakeConnection, light_info as _light_info
    from tests.helpers import light_plug_harness

    hass, harness = light_plug_harness(str(tmp_path / "ws_names"))
    harness.spec_loader.add(
        {
            "type": "urn:miot-spec-v2:device:router:0000A036:xiaomi-rd08:1",
            "description": "Router",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:router:00007801:xiaomi-rd08:1",
                    "description": "Router",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:on:00000006:xiaomi-rd08:1",
                            "description": "Switch",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        }
                    ],
                }
            ],
        },
        model="xiaomi.router.rd08",
    )
    d_router = DeviceInfo(
        did="r_1",
        model="xiaomi.router.rd08",
        name="Router",
        urn="urn:miot-spec-v2:device:router:0000A036:xiaomi-rd08:1",
        protocol="wifi",
    )
    d_light = _light_info(extra={"room": "Study"})
    harness.add(TransportKind.XIAOMIHUB, [d_router, d_light])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    async def _ws(msg_type: str, **payload: Any) -> Any:
        conn = FakeConnection(True)
        hass.data["_ws"][msg_type](hass, conn, {"id": 1, "type": msg_type, **payload})
        for t in list(conn.tasks):
            await t
        return conn.results.get(1)

    flt_res = await _ws("unihome/filters_get")
    assert "BE6500" in flt_res["choices"]["model_names"]["xiaomi.router.rd08"]

    # Filter persistence still uses raw model identifier as value
    pv = await _ws("unihome/filters_preview", filters={"models": {"mode": "include", "items": ["xiaomi.router.rd08"]}})
    assert pv["included_dids"] == ["r_1"]

    devs_res = await _ws("unihome/devices")
    by_did = {d["did"]: d for d in devs_res["devices"]}
    assert "BE6500" in by_did["r_1"]["model_name"]
    assert "BE6500" in rt.device_info(d_router)["model"]

    cz_get = await _ws("unihome/customizes_get")
    by_mod = {m["model"]: m for m in cz_get["loaded_models"]}
    assert "BE6500" in by_mod["xiaomi.router.rd08"]["name"]


def test_frontend_import_models_use_product_names_and_bundle_budget() -> None:
    front = _ROOT / "custom_components" / "unihome" / "frontend"
    panel_js = (front / "unihome-panel.js").read_text(encoding="utf-8")
    root_js = (front / "root-view.js").read_text(encoding="utf-8")
    dev_js = (front / "device-view.js").read_text(encoding="utf-8")
    all_js = panel_js + "\n" + root_js
    assert 'ch.model_names?.[x.value]' in all_js
    assert 'title="${esc(v)}"' in all_js
    assert "dev.model_name" in dev_js
    core_gz = sum(
        len(gzip.compress((front / fn).read_bytes(), compresslevel=9))
        for fn in ("unihome-panel.js", "i18n.js", "mdi-icons.js")
    )
    assert core_gz < 52_850, f"Core bundle gz9 {core_gz} >= 52,850 B"


@pytest.mark.asyncio
async def test_1h_silence_poll_and_zigbee_heartbeat_keep_magnet_closed(tmp_path) -> None:
    """Hassbian follow-up: 0.1.32 flipped closed magnet sensors at 3600s (SILENCE_NO_HISTORY_S).

    Verify both:
    1) After Stack._on_hub_spec URN backfill, hourly zigbee/send cmd='heartbeat' (3.1.85=0,
       8.0.2008 battery) keeps local (2, 1)=True & (3, 1) battery warm.
    2) After SILENCE_NO_HISTORY_S (3600s) with <3 push samples, ReadScheduler.check_silence()
       fallback (-4001 -> cloud_http with >3600s old updateTime) preserves HA binary_sensor is_on=False.
    """
    import time

    from custom_components.unihome.core.supervisor import SILENCE_NO_HISTORY_S
    from tests.helpers import light_plug_harness
    from tests.xa.conftest import Clock

    now_wall = int(time.time())
    bus = EventBus()
    props: list[PropValue] = []
    bus.subscribe(PROP, props.append)

    gw = DeviceInfo(did="gw1", model="lumi.gateway.mgl03", protocol="wifi")
    mag = DeviceInfo(
        did="lumi.158d0001h",
        model="lumi.sensor_magnet.aq2",
        name="Door Contact",
        protocol="zigbee",
        parent_did="gw1",
        urn="",
    )
    mqtt = _DummyMqtt()
    cfg = GatewayRootConfig(host="10.0.0.10", gateway_did="gw1", devices=[gw, mag], get_timeout=1.0)
    bridge = MqttBridge(bus, mqtt, cfg)
    gw_tr = GatewayRootTransport(bus, cfg, bridge=bridge)
    cloud_api = _FakeCloudApi(
        [{"did": mag.did, "siid": 2, "piid": 1, "code": 0, "value": True, "updateTime": now_wall - 3700}],
        devices=[mag],
    )
    cloud_tr = CloudHttpTransport(bus, cloud_api, list_on_start=False, initial_devices=[mag])
    router = TransportRouter([gw_tr, cloud_tr], bus)

    await gw_tr.start()
    try:
        stack = Stack.__new__(Stack)
        stack.transports = [gw_tr]
        stack._on_hub_spec(
            mag.did,
            DeviceSpec(urn=Urn.parse("urn:miot-spec-v2:device:magnet-sensor:0000A016:lumi-aq2:1")),
        )
        assert bridge.devices[mag.did].urn.endswith(":lumi-aq2:1")

        # 1. Hourly zigbee/send cmd='heartbeat' warms (2, 1)=True (closed) and (3, 1) battery
        bridge._handle_zigbee(
            json.dumps({
                "cmd": "heartbeat",
                "params": [{
                    "did": mag.did,
                    "res_list": [
                        {"res_name": "3.1.85", "value": 0},
                        {"res_name": "8.0.2008", "value": 3050},
                    ],
                }],
            }).encode()
        )
        assert bridge.cache[(mag.did, 2, 1)].value is True
        assert bridge.cache[(mag.did, 3, 1)].value == 70

        # 2. If cache expired, -4001 -> cloud_http after 3600s (>1h old updateTime) still keeps True (closed)
        bridge.cache.clear()
        bridge.cache_ts.clear()
        res = await router.get_props([PropKey(mag.did, 2, 1)])
        assert res[0].code == 0 and res[0].value is True
        assert cloud_api.calls == 1
    finally:
        await gw_tr.stop()

    # 3. HA supervisor ReadScheduler at SILENCE_NO_HISTORY_S (3600s) + Door binary_sensor stays OFF (closed)
    hass, harness = light_plug_harness(str(tmp_path / "mag_1h"))
    mag_urn = "urn:miot-spec-v2:device:magnet-sensor:0000A016:lumi-aq2:1"
    harness.spec_loader.add(
        {
            "type": mag_urn,
            "description": "Magnet Sensor",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:magnet-sensor:00007827:lumi-aq2:1",
                    "description": "Magnet Sensor",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:contact-state:0000007C:lumi-aq2:1",
                            "description": "Contact State",
                            "format": "bool",
                            "access": ["read", "notify"],
                        }
                    ],
                }
            ],
        },
        model="lumi.sensor_magnet.aq2",
    )
    mag_ha = DeviceInfo(
        did="lumi.158d0001ha",
        model="lumi.sensor_magnet.aq2",
        name="入户门",
        protocol="zigbee",
        urn=mag_urn,
    )
    harness.add(TransportKind.XIAOMIHUB, [mag_ha], state={("lumi.158d0001ha", 2, 1): True})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    reads = rt.supervisor.reads
    clock = Clock(1000.0)
    reads.clock = clock
    reads.boot_read[mag_ha.did] = 1000.0
    assert reads.silence_limit(mag_ha.did) == SILENCE_NO_HISTORY_S == 3600.0

    clock.t = 1000.0 + 3601.0
    reads._next_silence = 0.0
    quiet = reads.check_silence([mag_ha.did])
    assert quiet == [mag_ha.did]
    await reads.flush()
    await hass.async_block_till_done()

    door_ent = next(
        e for e in harness.entities(entry).values()
        if e.did == mag_ha.did and getattr(e.desc, "device_class", None) == "door"
    )
    assert rt.value(mag_ha.did, 2, 1) is True
    assert door_ent.is_on is False

