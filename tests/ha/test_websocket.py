"""WebSocket commands behind the panel, including cloud QR login and the root wizard."""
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
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    return await harness.setup()


async def test_devices_and_status(hass, loaded, ws):
    _, _, res = await ws("unihome/devices")
    by = {d["did"]: d for d in res["devices"]}
    assert by["1001"]["name"] == "Desk Lamp"
    assert by["1001"]["sources"] == ["xiaomihub"]
    assert by["1001"]["path"][0] == "xiaomihub"
    assert by["1001"]["entities"] >= 4
    _, _, st = await ws("unihome/status")
    assert st["devices"] == 2
    assert st["cloud_logged_in"] is False
    xh = next(r for r in st["transports"] if r["kind"] == "xiaomihub")
    assert xh["enabled"] and xh["connected"] and xh["rtt_ms"] == 4.0


async def test_subscribe_pushes_coalesced_device_updates(hass, loaded, ws, harness):
    conn = FakeConnection()
    _, iden, _ = await ws("unihome/subscribe", conn=conn)
    assert conn.messages[0]["event"]["type"] == "snapshot"
    t = harness.transports[TransportKind.XIAOMIHUB]
    t.emit("1002", 2, 1, True)
    t.emit("1002", 3, 2, 3.0)
    await asyncio.sleep(0.4)
    dev_msgs = [m for m in conn.messages if m["event"]["type"] == "devices"]
    assert len(dev_msgs) == 1
    assert [d["did"] for d in dev_msgs[0]["event"]["devices"]] == ["1002"]
    conn.subscriptions[iden]()
    t.emit("1002", 2, 1, False)
    await asyncio.sleep(0.4)
    assert len([m for m in conn.messages if m["event"]["type"] == "devices"]) == 1


async def test_logs_are_scrubbed_and_admin_only(hass, loaded, ws):
    logging.getLogger("unihome.test").warning("token=%s seen", FAKE_TOKEN)
    _, _, res = await ws("unihome/logs")
    assert res["logs"]
    assert all(FAKE_TOKEN not in r["msg"] for r in res["logs"])
    _, _, err = await ws("unihome/logs", admin=False)
    assert err[0] == "unauthorized"


async def test_settings_roundtrip_masks_bindkeys_and_reloads(hass, loaded, ws):
    entry = loaded
    _, _, res = await ws("unihome/settings_set", settings={
        "bindkeys": {"a4:c1:38:00:00:01": FAKE_BINDKEY},
        "transports": {"cloud_http": {"enabled": False}, "xiaomihub": {"enabled": None}},
    })
    assert res["settings"]["bindkeys"] == {"A4:C1:38:00:00:01": "***"}
    await hass.async_block_till_done()
    assert hass.config_entries.reloads == 1
    assert entry.options["bindkeys"] == {"A4:C1:38:00:00:01": FAKE_BINDKEY}
    _, _, got = await ws("unihome/settings_get")
    assert FAKE_BINDKEY not in str(got)
    assert got["settings"]["transports"]["cloud_http"] == {"enabled": False}
    # masked value keeps the stored key
    await ws("unihome/settings_set", settings={"bindkeys": {"A4:C1:38:00:00:01": "***"}})
    assert entry.options["bindkeys"] == {"A4:C1:38:00:00:01": FAKE_BINDKEY}


@pytest.mark.parametrize("bad", [
    {"nope": 1},
    {"transports": {"xiaomihub": {"enabled": "yes"}}},
    {"bindkeys": {"zz": FAKE_BINDKEY}},
    {"bindkeys": {"a4:c1:38:00:00:01": "short"}},
    {"xiaomihub": {"host": "bad host;rm", "mqtt_port": 1}},
    {"gateways": [{"host": ""}]},
    {"poll_interval": -1},
])
async def test_settings_rejects_bad_input(hass, loaded, ws, bad):
    _, _, err = await ws("unihome/settings_set", settings=bad)
    assert err[0] == "invalid_settings"


async def test_settings_set_is_admin_only(hass, loaded, ws):
    _, _, err = await ws("unihome/settings_set", admin=False, settings={"log_level": "debug"})
    assert err[0] == "unauthorized"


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
    instances: list["FakeLogin"] = []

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

    _, _, start = await ws("unihome/cloud_login_start", region="de")
    assert start["session"] == "flow1"
    assert start["qr"].startswith("data:image/png")
    assert FakeLogin.instances[-1].region == "de"
    _, _, poll = await ws("unihome/cloud_login_poll", session="flow1")
    assert poll == {"done": False, "error": None, "state": "pending"}

    FakeLogin.instances[-1].state = "done"
    _, _, poll = await ws("unihome/cloud_login_poll", session="flow1")
    assert poll["done"] is True and poll["account"]["devices"] == 2
    assert FAKE_TOKEN not in str(poll)
    await hass.async_block_till_done()

    # the entry reloaded with the new region; the stack now has miio + cloud transports
    assert entry.options["cloud_region"] == "de"
    rt = entry.runtime_data
    miio = harness.transports[TransportKind.MIIO_LAN]
    assert [d.did for d in miio.ctx_devices] == ["1001"]
    assert miio.ctx_devices[0].token == FAKE_TOKEN
    assert harness.transports[TransportKind.CLOUD_HTTP].ctx_options["session"]["api"] is not None
    assert rt.status()["cloud_logged_in"] is True
    # rooms -> areas, seeded before any transport reported the device
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr

    from .conftest import DOMAIN

    dev = dr.async_get(hass).async_get_device({(DOMAIN, "1001")})
    assert ar.async_get(hass).areas[dev.area_id].name == "Study"
    # bindkeys reach the BLE adapter by MAC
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
    _, _, poll = await ws("unihome/cloud_login_poll", session="flow1")
    assert poll["done"] is False and poll["error"] == "expired"
    _, _, poll = await ws("unihome/cloud_login_poll", session="unknown")
    assert poll["state"] == "expired"
    assert hass.config_entries.reloads == 0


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

    _, _, det = await ws("unihome/root_detect")
    assert det["gateways"] == [{"did": "77", "host": "192.0.2.50", "model": "lumi.gateway.mgl03",
                                "name": "Multimode GW", "model_class": "multimode_gw1", "has_token": True}]
    _, _, plan = await ws("unihome/root_plan", host="192.0.2.50")
    assert plan["dry_run"] is True and plan["method"] == "telnet"
    assert FAKE_TOKEN not in str(plan)
    assert runner.commands == []

    _, _, err = await ws("unihome/root_execute", host="192.0.2.50", confirm="yes")
    assert err[0] == "confirm_required"
    assert runner.commands == []
    _, _, err = await ws("unihome/root_execute", host="192.0.2.50", confirm="I-UNDERSTAND", admin=False)
    assert err[0] == "unauthorized"

    harness.add(TransportKind.GATEWAY_ROOT)
    _, _, res = await ws("unihome/root_execute", host="192.0.2.50", confirm="I-UNDERSTAND")
    assert res["executed"] and res["ok"], res
    # real token goes only into the host-side miIO argv, never to the device shell
    assert host_runner.argvs and any(FAKE_TOKEN in a for argv in host_runner.argvs for a in argv)
    assert all(FAKE_TOKEN not in c for c in runner.commands)
    assert FAKE_TOKEN not in str(res)
    await hass.async_block_till_done()
    assert entry.options["gateways"][0]["host"] == "192.0.2.50"
    assert harness.transports[TransportKind.GATEWAY_ROOT].ctx_options["gateways"][0]["host"] == "192.0.2.50"


async def test_root_plan_rejects_bad_host(hass, loaded, ws):
    _, _, err = await ws("unihome/root_plan", host="127.0.0.1")
    assert err[0] == "invalid_host"
    _, _, err = await ws("unihome/root_plan", host="gw; reboot")
    assert err[0] == "invalid_host"


async def test_commands_when_not_loaded(hass, ws, harness):
    from custom_components.unihome.websocket import async_register_commands

    async_register_commands(hass)
    _, _, err = await ws("unihome/status")
    assert err[0] == "not_loaded"
