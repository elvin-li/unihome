"""P1-5: a new user reaches devices in at most 3 clicks plus one scan, without the panel."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry

from custom_components.unihome.config_flow import UniHomeConfigFlow
from unihome.core.types import DeviceInfo, TransportKind
from unihome.transports.cloud import AccountSnapshot

from .conftest import DOMAIN

PLUG_URN = "urn:miot-spec-v2:device:outlet:0000A002:fake-plug1:2"


@dataclass
class _Start:
    flow_id: str
    method: str
    url: str
    qr_image_url: str
    expires_in: float = 300.0


@dataclass
class _Status:
    flow_id: str
    method: str
    state: str
    error: str = ""


class FakeSession:
    style = "legacy"

    async def close(self) -> None:
        pass


class QrLogin:
    """Fake account login: ``scanned`` flips once the user "scans"."""

    regions: list[str] = []
    scanned = False

    def __init__(self, region, store) -> None:
        self.region, self.store, self.n = region, store, 0
        QrLogin.regions.append(region)

    async def start(self, method="qr"):
        self.n += 1
        return _Start(f"{self.region}-{self.n}", method, "https://account.example/qr-login",
                      "https://account.example/qr.png")

    async def poll(self, fid):
        return _Status(fid, "qr", "done" if QrLogin.scanned else "pending")

    def take_api(self, fid):
        return FakeSession()


def cloud_plug() -> DeviceInfo:
    return DeviceInfo(did="2001", model="fake.plug.v1", name="Cloud Plug", urn=PLUG_URN, protocol="wifi")


def _harness(harness):
    QrLogin.regions, QrLogin.scanned = [], False
    seen: dict = {}

    async def sync(api, region, client_id=""):
        seen["client_id"] = client_id
        return AccountSnapshot(region=region, auth_style="legacy", user_id="4242",
                               devices=[cloud_plug()], homes=[])

    async def fetch_qr(url):
        return "data:image/png;base64,QUFB"

    harness.account_kw = {"login_factory": QrLogin, "sync": sync, "fetch_qr": fetch_qr,
                          "restore": lambda region, store: FakeSession()}
    harness.add(TransportKind.CLOUD_HTTP, [cloud_plug()], push=False,
                state={("2001", 2, 1): True})
    harness.install()
    return seen


def _flow(hass) -> UniHomeConfigFlow:
    flow = UniHomeConfigFlow()
    flow.hass = hass
    flow.context = {"source": "user"}
    return flow


async def _add(hass, res) -> ConfigEntry:
    entry = ConfigEntry(DOMAIN, data=res["data"], options={"poll_interval": 0, **res["options"]},
                        title=res["title"], unique_id=res["unique_id"])
    assert await hass.config_entries.async_add(entry)
    return entry


async def test_three_clicks_and_one_scan_reach_devices(hass, harness):
    seen = _harness(harness)
    flow = _flow(hass)
    clicks = 0

    res = await flow.async_step_user()                       # the integration's first form
    res = await flow.async_step_user({"mode": "cloud"})      # click 1: Submit
    clicks += 1
    assert res["step_id"] == "cloud_qr"
    assert res["description_placeholders"]["qr"].startswith("data:image/png;base64,")
    assert res["description_placeholders"]["url"].startswith("https://")

    QrLogin.scanned = True                                   # the scan, confirmed in Mi Home
    res = await flow.async_step_cloud_qr({"region": "cn"})   # click 2: Submit
    clicks += 1
    assert res["type"] == "create_entry", res
    assert clicks <= 3
    assert res["data"] == {"mode": "cloud"}
    cid = res["options"]["central_client_id"]
    assert cid and seen["client_id"] == cid                  # cert CN input stays the same id

    entry = await _add(hass, res)
    rt = entry.runtime_data
    assert rt.account.logged_in and rt.account.summary()["devices"] == 1
    assert "2001" in rt.hub.devices
    assert any(u.startswith("2001_") for u in harness.entities(entry))
    assert entry.options["central_client_id"] == cid          # not regenerated at setup


async def test_submit_before_scan_keeps_the_same_code(hass, harness):
    _harness(harness)
    flow = _flow(hass)
    await flow.async_step_user({"mode": "cloud"})
    res = await flow.async_step_cloud_qr({"region": "cn"})
    assert res["errors"] == {"base": "scan_pending"}
    assert flow._login_flow == "cn-1"


async def test_region_change_shows_a_new_code_for_that_region(hass, harness):
    _harness(harness)
    flow = _flow(hass)
    await flow.async_step_user({"mode": "cloud"})
    res = await flow.async_step_cloud_qr({"region": "de"})
    assert res["type"] == "form" and res["errors"] == {}
    assert list(dict.fromkeys(QrLogin.regions)) == ["cn", "de"]
    QrLogin.scanned = True
    res = await flow.async_step_cloud_qr({"region": "de"})
    assert res["type"] == "create_entry" and res["options"]["cloud_region"] == "de"


async def test_sign_in_later_creates_cloud_entry_without_login(hass, harness):
    _harness(harness)
    flow = _flow(hass)
    await flow.async_step_user({"mode": "cloud"})
    res = await flow.async_step_cloud_qr({"region": "cn", "skip_login": True})
    assert res["type"] == "create_entry" and res["data"] == {"mode": "cloud"}
    assert harness.store_mem.get("unihome.cloud_account") in (None, {})
