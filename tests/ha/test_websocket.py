"""WebSocket commands behind the panel (shapes per docs/ui.md), cloud login and the root wizard."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

import pytest

from unihome.core.types import DeviceInfo, TransportKind
from unihome.transports.cloud import AccountSnapshot, Home, Room

from .conftest import FAKE_TOKEN, FakeConnection, light_info, plug_info

FAKE_BINDKEY = "ffeeddccbbaa99887766554433221100"


@pytest.fixture
async def loaded(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(extra={"room": "Study"}), plug_info(),
                                          DeviceInfo(did="blt.9", model="fake.plug.v1", name="Thermo",
                                                     mac="a4:c1:38:00:00:09", protocol="ble")])
    harness.probe_open.add(("127.0.0.1", 1883))
    return await harness.setup()


async def test_devices_payload_matches_ui_doc(hass, loaded, ws):
    _, _, res = await ws("unihome/devices")
    by = {d["did"]: d for d in res["devices"]}
    lamp = by["1001"]
    for k in ("did", "name", "model", "room", "protocol", "online", "path", "kind", "p50_ms", "p95_ms",
              "circuit", "fallbacks", "pinned", "paths", "entities"):
        assert k in lamp, k
    assert lamp["name"] == "Desk Lamp" and lamp["room"] == "Study" and lamp["online"] is True
    assert lamp["path"] == "xiaomihub" and lamp["kind"] == "xiaomihub" and lamp["pinned"] is None
    assert lamp["paths"][0]["name"] == "xiaomihub" and lamp["paths"][0]["available"] is True
    assert lamp["ip"] == "192.0.2.11"
    ents = {e["key"]: e for e in lamp["entities"]}
    assert ents["light_2"]["primary"] is True and ents["light_2"]["entity_id"] == "light.1001_light_2"
    assert {"platform", "name", "device_class", "unit"} <= set(ents["light_2"])
    assert res["rooms"] == ["Study"]
    # BLE device: key state only, never the key
    assert by["blt.9"]["bindkey"] == "missing" and by["blt.9"]["mac"] == "A4:C1:38:00:00:09"
    assert "bindkey" not in lamp


async def test_status_payload_matches_ui_doc(hass, loaded, ws):
    _, _, st = await ws("unihome/status")
    assert st["counts"] == {"devices": 3, "online": 3, "offline": 0, "entities": st["counts"]["entities"]}
    assert st["counts"]["entities"] > 4
    xh = next(r for r in st["transports"] if r["name"] == "xiaomihub")
    assert xh["kind"] == "xiaomihub" and xh["connected"] and xh["rtt_ms"] == 4.0
    assert xh["state"] and xh["devices"] == 3 and xh["label"] == "xiaomihub"
    assert st["latency_history"]["xiaomihub"] == [4.0]
    assert st["cloud"] == {"logged_in": False, "user": "", "region": "cn", "devices": 0,
                           "last_sync": None, "methods": ["qr", "oauth"]}
    assert st["hubs"]["xiaomihub"]["found"] is True and st["hubs"]["xiaomihub"]["devices"] == 3
    assert st["hubs"]["central"] == [] and st["hubs"]["gateways"] == []
    assert isinstance(st["version"], str)


async def test_panel_commands_are_admin_only(hass, loaded, ws):
    for cmd, kw in (("unihome/devices", {}), ("unihome/status", {}), ("unihome/logs", {}),
                    ("unihome/settings_get", {}), ("unihome/subscribe", {}),
                    ("unihome/path_set", {"did": "1001", "path": None}),
                    ("unihome/settings_set", {"options": {"log_level": "debug"}})):
        _, _, err = await ws(cmd, admin=False, **kw)
        assert err[0] == "unauthorized", cmd


async def test_subscribe_pushes_coalesced_device_events(hass, loaded, ws, harness):
    conn = FakeConnection()
    _, iden, _ = await ws("unihome/subscribe", conn=conn)
    t = harness.transports[TransportKind.XIAOMIHUB]
    t.emit("1002", 2, 1, True)
    t.emit("1002", 3, 2, 3.0)

    def device_events() -> list:
        return [m["event"] for m in conn.messages if m["event"]["event"] == "device"]

    end = asyncio.get_running_loop().time() + 10
    while not device_events():
        assert asyncio.get_running_loop().time() < end, "no device event pushed"
        await asyncio.sleep(0.005)
    await asyncio.sleep(0.1)        # a second, uncoalesced event would arrive within this window
    dev = device_events()
    assert len(dev) == 1 and dev[0]["data"]["did"] == "1002"
    assert "paths" in dev[0]["data"]
    logging.getLogger("unihome.test").warning("hello panel")
    logs = [m["event"]["data"] for m in conn.messages if m["event"]["event"] == "log"]
    assert logs[-1]["msg"] == "hello panel" and logs[-1]["logger"] == "unihome.test"
    conn.subscriptions[iden]()
    t.emit("1002", 2, 1, False)
    await asyncio.sleep(0.4)
    assert len([m for m in conn.messages if m["event"]["event"] == "device"]) == 1


async def test_latency_sample_pushes_latency_and_status(hass, loaded, ws):
    conn = FakeConnection()
    await ws("unihome/subscribe", conn=conn)
    loaded.runtime_data._sample()
    evs = [m["event"] for m in conn.messages]
    lat = [e["data"] for e in evs if e["event"] == "latency"]
    assert {"path": "xiaomihub", "p50_ms": 4.0} in lat
    st = [e["data"] for e in evs if e["event"] == "status"]
    assert st and st[-1]["counts"]["devices"] == 3


async def test_logs_are_scrubbed(hass, loaded, ws):
    logging.getLogger("unihome.test").warning("token=%s seen", FAKE_TOKEN)
    _, _, res = await ws("unihome/logs", limit=50)
    assert res["lines"] and {"ts", "level", "logger", "msg"} <= set(res["lines"][-1])
    assert all(FAKE_TOKEN not in r["msg"] for r in res["lines"])


# ------------------------------------------------------------------ settings

async def test_settings_get_returns_flat_options_and_schema(hass, loaded, ws):
    _, _, got = await ws("unihome/settings_get")
    o, schema = got["options"], got["schema"]
    assert o["xiaomihub_enabled"] == "auto" and o["poll_interval"] == 0 and o["cloud_region"] == "cn"
    assert o["ble_bindkeys"] == {} and o["hide_non_standard"] is True
    keys = {f["key"] for f in schema}
    assert {"xiaomihub_enabled", "central_enabled", "poll_interval", "log_level", "ble_local_radio"} <= keys
    for f in schema:
        assert f["type"] in ("bool", "int", "float", "str", "select")
        assert {"zh", "en"} <= set(f["label"]) and {"zh", "en"} <= set(f["section_label"])
        assert "default" in f
    assert all(k in o for k in keys)


async def test_settings_roundtrip_masks_bindkeys_and_reloads(hass, loaded, ws):
    entry = loaded
    _, _, res = await ws("unihome/settings_set", options={
        "ble_bindkeys": {"a4:c1:38:00:00:09": FAKE_BINDKEY},
        "cloud_http_enabled": "off", "xiaomihub_enabled": "auto", "xiaomihub_port": 1883,
    })
    assert res["options"]["ble_bindkeys"] == {"A4:C1:38:00:00:09": "***"}
    await hass.async_block_till_done()
    assert hass.config_entries.reloads == 1
    assert entry.options["ble_bindkeys"] == {"A4:C1:38:00:00:09": FAKE_BINDKEY}
    assert entry.options["transports"]["cloud_http"] == {"enabled": False}
    assert entry.options["xiaomihub"]["mqtt_port"] == 1883
    _, _, got = await ws("unihome/settings_get")
    assert FAKE_BINDKEY not in str(got)
    assert got["options"]["cloud_http_enabled"] == "off"
    # the panel sends masked keys back: the stored key stays
    await ws("unihome/settings_set", options={"ble_bindkeys": {"A4:C1:38:00:00:09": "***"}})
    assert entry.options["ble_bindkeys"] == {"A4:C1:38:00:00:09": FAKE_BINDKEY}
    # the device shows "set" from a manual key, never the key itself
    _, _, devs = await ws("unihome/devices")
    ble = next(d for d in devs["devices"] if d["did"] == "blt.9")
    assert ble["bindkey"] == "set" and ble["bindkey_source"] == "manual"
    assert FAKE_BINDKEY not in str(devs)


async def test_toggle_sends_bool_for_tristate(hass, loaded, ws):
    entry = loaded
    await ws("unihome/settings_set", options={"central_enabled": False})
    assert entry.options["transports"]["central_mips"] == {"enabled": False}


async def test_legacy_bindkeys_option_is_migrated(hass, harness, ws):
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    await harness.setup(options={"bindkeys": {"A4:C1:38:00:00:01": FAKE_BINDKEY}})
    _, _, got = await ws("unihome/settings_get")
    assert got["options"]["ble_bindkeys"] == {"A4:C1:38:00:00:01": "***"}


@pytest.mark.parametrize("bad", [
    {"nope": 1},
    {"xiaomihub_enabled": "yes"},
    {"ble_bindkeys": {"zz": FAKE_BINDKEY}},
    {"ble_bindkeys": {"a4:c1:38:00:00:01": "short"}},
    {"ble_bindkeys": {"a4:c1:38:00:00:01": "***"}},
    {"xiaomihub_host": "bad host;rm"},
    {"xiaomihub_port": 70000},
    {"poll_interval": -1},
    {"poll_interval": True},
    {"cloud_region": "mars"},
    {"log_level": "loud"},
    {"ble_local_radio": "yes"},
])
async def test_settings_rejects_bad_input(hass, loaded, ws, bad):
    _, _, err = await ws("unihome/settings_set", options=bad)
    assert err[0] == "invalid_settings"


# ------------------------------------------------------------------ path pin

async def test_path_set_pins_through_router_without_reload(hass, loaded, ws):
    entry = loaded
    rt = entry.runtime_data
    router = rt.stack.router
    _, _, res = await ws("unihome/path_set", did="1001", path="xiaomihub")
    assert res == {"did": "1001", "path": "xiaomihub"}
    await hass.async_block_till_done()
    assert router.pinned("1001") == "xiaomihub"
    assert router.snapshot(["1001"])["1001"]["pinned"] == "xiaomihub"
    assert entry.options["pins"] == {"1001": "xiaomihub"}
    assert hass.config_entries.reloads == 0
    _, _, devs = await ws("unihome/devices")
    assert next(d for d in devs["devices"] if d["did"] == "1001")["pinned"] == "xiaomihub"
    _, _, res = await ws("unihome/path_set", did="1001", path=None)
    assert res == {"did": "1001", "path": None}
    assert router.pinned("1001") is None and entry.options["pins"] == {}
    _, _, devs = await ws("unihome/devices")
    assert next(d for d in devs["devices"] if d["did"] == "1001")["pinned"] is None
    _, _, err = await ws("unihome/path_set", did="1001", path="cloud_http")
    assert err[0] == "invalid_path"
    _, _, err = await ws("unihome/path_set", did="nope", path=None)
    assert err[0] == "not_found"


async def test_path_set_without_router_pin_is_not_supported(hass, loaded, ws):
    class NoPin:
        def __init__(self, router):
            self._r = router

        def __getattr__(self, name):
            if name == "pin":
                raise AttributeError(name)
            return getattr(self._r, name)

    rt = loaded.runtime_data
    rt.stack.router = NoPin(rt.stack.router)
    _, _, err = await ws("unihome/path_set", did="1001", path="xiaomihub")
    assert err[0] == "not_supported"


async def test_pins_are_reapplied_after_reload(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup(options={"pins": {"1001": "xiaomihub"}})
    router = entry.runtime_data.stack.router
    assert router.pinned("1001") == "xiaomihub"
    assert router.snapshot(["1001"])["1001"]["pinned"] == "xiaomihub"


# ------------------------------------------------------------------ cloud login

@dataclass
class _Start:
    flow_id: str
    method: str
    url: str
    qr_image_url: str = ""
    expires_in: float = 300.0


@dataclass
class _Status:
    flow_id: str
    method: str
    state: str
    error: str = ""


class FakeLogin:
    instances: list[FakeLogin] = []

    def __init__(self, region, store):
        self.region, self.store, self.state = region, store, "pending"
        FakeLogin.instances.append(self)

    async def start(self, method="qr"):
        return _Start("flow1", method, "https://account.example/qr-login",
                      "https://account.example/qr.png")

    async def poll(self, fid):
        if self.state == "done":   # the real LegacyAuth saves its session token on success
            await self.store.save({"kind": "legacy", "note": "fake session"})
        return _Status(fid, "qr", self.state)

    def take_api(self, fid):
        return FakeCloudApi()


class FakeCloudApi:
    style = "legacy"

    async def _call(self, path, payload):
        return {}


def fake_snapshot(region="cn") -> AccountSnapshot:
    devs = [
        DeviceInfo(did="1001", model="fake.light.v1", name="Desk Lamp", ip="192.0.2.11",
                   token=FAKE_TOKEN, protocol="wifi"),
        DeviceInfo(did="blt.1", model="fake.plug.v1", name="Thermo", mac="A4:C1:38:00:00:02",
                   protocol="ble"),
    ]
    homes = [Home(id="h1", name="Home", uid="42", rooms=[Room(id="r1", name="Study", home_id="h1",
                                                                dids=["1001"])])]
    return AccountSnapshot(region=region, auth_style="legacy", user_id="42", devices=devs, homes=homes,
                           miio_tokens={"1001": FAKE_TOKEN}, ble_bindkeys={"blt.1": FAKE_BINDKEY})


async def test_cloud_qr_login_fills_tokens_rooms_and_bindkeys(hass, harness, ws):
    FakeLogin.instances.clear()

    async def sync(api, region):
        return fake_snapshot(region)

    async def fetch_qr(url):
        return "data:image/png;base64,AAAA"

    harness.account_kw = {"login_factory": FakeLogin, "sync": sync, "fetch_qr": fetch_qr,
                          "restore": lambda region, store: FakeCloudApi()}
    harness.add(TransportKind.MIIO_LAN)
    harness.add(TransportKind.CLOUD_HTTP)
    entry = await harness.setup(mode="cloud")
    assert TransportKind.MIIO_LAN not in harness.transports    # no tokens yet

    conn = FakeConnection()
    await ws("unihome/subscribe", conn=conn)
    _, _, start = await ws("unihome/cloud_login_start", method="qr", region="de")
    assert start == {"flow_id": "flow1", "method": "qr", "url": "https://account.example/qr-login",
                     "qr_image_url": "data:image/png;base64,AAAA", "expires_in": 300.0}
    assert FakeLogin.instances[-1].region == "de"
    _, _, poll = await ws("unihome/cloud_login_poll", flow_id="flow1")
    assert poll == {"flow_id": "flow1", "method": "qr", "state": "pending", "error": ""}

    FakeLogin.instances[-1].state = "done"
    _, _, poll = await ws("unihome/cloud_login_poll", flow_id="flow1")
    assert poll == {"flow_id": "flow1", "method": "qr", "state": "done", "error": ""}
    cloud = [m["event"]["data"] for m in conn.messages if m["event"]["event"] == "cloud"]
    assert cloud and cloud[-1]["logged_in"] is True and cloud[-1]["devices"] == 2
    assert cloud[-1]["user"] == "4***" and FAKE_TOKEN not in str(conn.messages)
    await hass.async_block_till_done()

    # the entry reloaded with the new region; the stack now has miio + cloud transports
    assert entry.options["cloud_region"] == "de"
    rt = entry.runtime_data
    miio = harness.transports[TransportKind.MIIO_LAN]
    assert [d.did for d in miio.ctx_devices] == ["1001"]
    assert miio.ctx_devices[0].token == FAKE_TOKEN
    assert harness.transports[TransportKind.CLOUD_HTTP].ctx_options["session"]["api"] is not None
    st = rt.status_payload()
    assert st["cloud"]["logged_in"] is True and st["cloud"]["region"] == "de"
    assert st["cloud"]["last_sync"] > 0
    # rooms -> areas, seeded before any transport reported the device
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr

    from .conftest import DOMAIN

    dev = dr.async_get(hass).async_get_device({(DOMAIN, "1001")})
    assert ar.async_get(hass).areas[dev.area_id].name == "Study"
    assert "Study" in rt.devices_payload()["rooms"]
    # bindkeys reach the BLE adapter by MAC; the panel only sees "set" from the cloud
    info = rt.stack.ble.keys.lookup("A4:C1:38:00:00:02")
    assert info is not None and info.bindkey == bytes.fromhex(FAKE_BINDKEY)
    # secrets live only in the private store
    assert FAKE_TOKEN in str(harness.store_mem["unihome.cloud_account"])
    assert FAKE_TOKEN not in str(entry.options)


async def test_cloud_login_error_is_reported(hass, harness, ws):
    harness.account_kw = {"login_factory": FakeLogin, "restore": None}
    await harness.setup()
    await ws("unihome/cloud_login_start")
    FakeLogin.instances[-1].state = "expired"
    _, _, poll = await ws("unihome/cloud_login_poll", flow_id="flow1")
    assert poll["state"] == "expired" and poll["error"] == "expired"
    _, _, poll = await ws("unihome/cloud_login_poll", flow_id="unknown")
    assert poll["state"] == "expired"
    assert hass.config_entries.reloads == 0


async def test_cloud_oauth_needs_a_login_manager_that_offers_it(hass, harness, ws):
    harness.account_kw = {"login_factory": FakeLogin, "restore": None}
    await harness.setup()
    _, _, err = await ws("unihome/cloud_login_start", method="oauth")
    assert err[0] == "failed" and "oauth" in err[1]

    class OAuthLogin(FakeLogin):
        methods = ["qr", "oauth"]

    harness.account.__dict__["_login_factory"] = OAuthLogin
    _, _, res = await ws("unihome/cloud_login_start", method="oauth")
    assert res["method"] == "oauth" and res["qr_image_url"] == ""
    _, _, st = await ws("unihome/status")
    assert st["cloud"]["methods"] == ["qr", "oauth"]


async def test_cloud_login_admin_only(hass, loaded, ws):
    _, _, err = await ws("unihome/cloud_login_start", admin=False)
    assert err[0] == "unauthorized"


# ------------------------------------------------------------------ root wizard

class FakeRunner:
    def __init__(self):
        self.commands = []

    async def connect(self):
        pass

    async def run(self, command, *, timeout=15.0):
        from unihome.transports.gateway_root import ShellResult

        self.commands.append(command)
        return ShellResult(stdout="ok", exit_code=0)

    async def close(self):
        pass


async def test_root_wizard_detect_plan_execute(hass, harness, ws):
    gw = DeviceInfo(did="77", model="lumi.gateway.mgl03", name="Multimode GW", ip="192.0.2.50",
                    token=FAKE_TOKEN)
    harness.add(TransportKind.XIAOMIHUB, [gw, light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    runner = FakeRunner()
    entry.runtime_data.wizard._runner_factory = lambda method, host: runner
    from unihome.transports.gateway_root.shell import ShellResult

    class FakeHostRunner:
        def __init__(self):
            self.argvs = []

        async def run_argv(self, argv, timeout=30.0):
            self.argvs.append(tuple(argv))
            return ShellResult(stdout="ok", exit_code=0)

    host_runner = FakeHostRunner()
    entry.runtime_data.wizard._host_runner_factory = lambda: host_runner

    _, _, det = await ws("unihome/root_detect", host="192.0.2.50")
    assert det["host"] == "192.0.2.50" and det["model"] == "lumi.gateway.mgl03"
    assert det["profile"] == "multimode_gw1" and det["recognised"] is True and det["method"] == "telnet"
    _, _, plan = await ws("unihome/root_plan", host="192.0.2.50", profile=det)
    assert plan["dry_run"] is True and plan["method"] == "telnet" and plan["auto_runnable"] is True
    assert plan["confirm_token"] == "I-UNDERSTAND" and plan["steps"] and plan["model"] == "lumi.gateway.mgl03"
    assert FAKE_TOKEN not in str(plan) and FAKE_TOKEN not in str(det)
    assert runner.commands == []

    _, _, err = await ws("unihome/root_execute", plan=plan, confirm="yes")
    assert err[0] == "confirm_required"
    assert runner.commands == []
    _, _, err = await ws("unihome/root_execute", plan=plan, confirm="I-UNDERSTAND", admin=False)
    assert err[0] == "unauthorized"

    harness.add(TransportKind.GATEWAY_ROOT)
    # a tampered plan: its commands are ignored, the server rebuilds the plan
    evil = {**plan, "steps": [{"description": "x", "command": "rm -rf /", "manual": False}]}
    _, _, res = await ws("unihome/root_execute", plan=evil, confirm="I-UNDERSTAND")
    assert res["executed"] and res["ok"]
    assert "rm -rf /" not in runner.commands
    # real token goes only into the host-side miIO argv, never to the device shell
    assert host_runner.argvs and any(FAKE_TOKEN in a for argv in host_runner.argvs for a in argv)
    assert all(FAKE_TOKEN not in c for c in runner.commands)
    assert FAKE_TOKEN not in str(res)
    assert res["results"][0]["description"] and res["results"][0]["ok"] is True
    await hass.async_block_till_done()
    assert entry.options["gateways"][0]["host"] == "192.0.2.50"
    assert harness.transports[TransportKind.GATEWAY_ROOT].ctx_options["gateways"][0]["host"] == "192.0.2.50"
    _, _, st = await ws("unihome/status")
    assert st["hubs"]["gateways"][0]["host"] == "192.0.2.50" and st["hubs"]["gateways"][0]["rooted"]


async def test_root_detect_unknown_host_sends_nothing(hass, loaded, ws):
    _, _, det = await ws("unihome/root_detect", host="192.0.2.99")
    assert det["recognised"] is False and det["profile"] == "unknown"
    _, _, det = await ws("unihome/root_detect", host="192.0.2.99", model="lumi.gateway.mcn001")
    assert det["profile"] == "multimode_gw2"


async def test_root_manual_plan_is_refused(hass, loaded, ws):
    _, _, plan = await ws("unihome/root_plan", host="192.0.2.99", profile={"model": ""})
    assert plan["auto_runnable"] is False
    _, _, err = await ws("unihome/root_execute", plan=plan, confirm="I-UNDERSTAND")
    assert err[0] == "manual_only"


@pytest.mark.parametrize("host", ["127.0.0.1", "gw; reboot", "", "224.0.0.1", "169.254.1.1"])
async def test_root_rejects_bad_host(hass, loaded, ws, host):
    _, _, err = await ws("unihome/root_plan", host=host)
    assert err[0] == "invalid_host"
    _, _, err = await ws("unihome/root_detect", host=host)
    assert err[0] == "invalid_host"
    _, _, err = await ws("unihome/root_execute", plan={"host": host}, confirm="I-UNDERSTAND")
    assert err[0] == "invalid_host"


async def test_commands_when_not_loaded(hass, ws, harness):
    from custom_components.unihome.ws import async_register_commands

    async_register_commands(hass)
    _, _, err = await ws("unihome/status")
    assert err[0] == "not_loaded"


def test_command_set_matches_panel():
    import re
    from pathlib import Path

    from custom_components.unihome.ws import COMMANDS
    from custom_components.unihome.ws.ai import AI_COMMANDS

    js = (Path(__file__).parents[2] / "custom_components/unihome/frontend/unihome-panel.js").read_text()
    panel = set(re.findall(r'"(unihome/[a-z_]+)"', js))
    # strict again (ai2): the AI page uses every AI command, so panel and integration match exactly
    assert panel == {c._ws_command for c in COMMANDS}
    assert {c._ws_command for c in AI_COMMANDS} <= panel


async def test_cloud_login_poll_concurrent_sync_returns_pending_not_expired(hass):
    from custom_components.unihome.core.cloud import CloudAccountManager
    from tests.ha.conftest import MemStore

    gate = asyncio.Event()
    sync_started = asyncio.Event()

    class _DoneLogin:
        async def start(self, method="qr"):
            return _Start("f-race", method, "https://account.example/qr-login")

        async def poll(self, fid):
            return _Status(fid, "qr", "done")

        def take_api(self, fid):
            return FakeCloudApi()

        async def close(self):
            pass

    async def slow_sync(_api, region):
        sync_started.set()
        await gate.wait()
        return fake_snapshot(region)

    mem: dict = {}
    acc = CloudAccountManager(
        hass,
        store_factory=lambda k: MemStore(mem, k),
        login_factory=lambda r, s: _DoneLogin(),
        sync=slow_sync,
    )
    await acc.async_login_start("cn", "qr")
    t1 = asyncio.create_task(acc.async_login_poll("f-race"))
    await sync_started.wait()
    # Second poll while sync is in flight must return pending, never expired
    mid_res = await acc.async_login_poll("f-race")
    assert mid_res["state"] == "pending"
    gate.set()
    res1 = await t1
    assert res1["state"] == "done"
    # Logout stops renewer and clears cached done/auth state
    stopped = []

    class _FakeRenewer:
        async def stop(self):
            stopped.append(True)

    acc._renewer = _FakeRenewer()
    acc.auth_failed = True
    await acc.async_logout()
    assert stopped == [True]
    assert acc.auth_failed is False
    assert (await acc.async_login_poll("f-race"))["state"] == "expired"
    await acc.async_close()


async def test_ws_haier_probe_and_esphome_reject_invalid_numeric_inputs(hass, loaded, ws):
    _, _, err_port = await ws("unihome/haier_probe", host="192.0.2.10", port=0)
    assert err_port[0] == "invalid_args"
    _, _, err_ttl = await ws("unihome/esphome_action", action="save_config", idle_ttl_s=float("nan"))
    assert err_ttl[0] in ("invalid_args", "invalid_format")


async def test_ws_logs_and_live_debug_level_set(hass, loaded, ws):
    import logging

    logger = logging.getLogger("unihome")
    orig_lvl = logger.level
    try:
        logger.setLevel(logging.WARNING)
        _, _, res = await ws("unihome/logs", limit=50)
        assert res["backend_level"] == "WARNING"
        assert "ble_stats" in res

        _, _, res2 = await ws("unihome/log_level_set", level="DEBUG")
        assert res2["ok"] is True
        assert res2["backend_level"] == "DEBUG"
        assert logger.getEffectiveLevel() == logging.DEBUG

        _, _, res3 = await ws("unihome/log_level_set", level="RESET")
        assert res3["ok"] is True
        assert res3["backend_level"] == res3["configured_level"]
    finally:
        logger.setLevel(orig_lvl)
