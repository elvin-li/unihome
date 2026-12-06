"""Regression tests for GitHub Issue #64 (motion empty URN) and Issue #65 (CSG Southern Power Grid)."""
from __future__ import annotations

from base64 import b64decode
import datetime as dt
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "tests" / "ha" / "stubs"), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.ecosystems.sgcc_hub import SgccHub  # noqa: E402
from custom_components.unihome.ecosystems.sgcc_sensor import async_setup_sgcc_sensors  # noqa: E402
from custom_components.unihome.ws import COMMANDS  # noqa: E402
from tests.ha.conftest import hass  # noqa: E402,F401
from unihome.core.bus import EVENT, PROP, EventBus  # noqa: E402
from unihome.core.types import DeviceInfo, Event, PropValue  # noqa: E402
from unihome.platforms.sgcc import (  # noqa: E402
    CSGApi,
    GD_RESIDENT_SUMMER,
    GD_RESIDENT_WINTER,
    select_tariff,
)
from unihome.platforms.sgcc.csg_client import (  # noqa: E402
    PARAM_IV,
    PARAM_KEY,
    encrypt_credential,
    encrypt_params,
)
from unihome.transports.gateway_root.mqtt_bridge import GatewayRootConfig, MqttBridge  # noqa: E402


# ------------------------------------------------------------------ 1. Issue #64: empty URN motion


def test_issue_64_motion_v2_empty_urn_emits_miot_prop_and_event() -> None:
    bus = EventBus()
    props: list[PropValue] = []
    events: list[Event] = []
    bus.subscribe(PROP, props.append)
    bus.subscribe(EVENT, events.append)

    gw = DeviceInfo(did="290001", model="lumi.gateway.mgl03", ip="10.0.0.5", name="Gateway 3")
    m_v2 = DeviceInfo(did="lumi.158d000111", model="lumi.sensor_motion.v2", parent_did="290001", urn="")
    m_aq2 = DeviceInfo(did="lumi.158d000222", model="lumi.sensor_motion.aq2", parent_did="290001", urn="")

    class DummyClient:
        def on_message(self, _cb: Any) -> None:
            return None

    bridge = MqttBridge(bus, DummyClient(), GatewayRootConfig(host="10.0.0.5", devices=[gw, m_v2, m_aq2]))

    # lumi.sensor_motion.v2 with empty urn MUST emit (2, 1)=True, (3, 1)=65 and Event(2, 1)
    frame_v2 = json.dumps({
        "cmd": "report",
        "did": "lumi.158d000111",
        "params": [
            {"res_name": "3.1.85", "value": 1},
            {"res_name": "8.0.2008", "value": 3025},
        ],
    }).encode()
    bridge._handle_zigbee(frame_v2)

    assert any((p.key.did, p.key.siid, p.key.piid, p.value) == ("lumi.158d000111", 2, 1, True) for p in props)
    assert any((p.key.did, p.key.siid, p.key.piid, p.value) == ("lumi.158d000111", 3, 1, 65) for p in props)
    assert any((e.did, e.siid, e.eiid) == ("lumi.158d000111", 2, 1) for e in events)

    # Other motion models with empty urn keep existing behavior (raw 3/1/85 only, no MIoT (2, 1) mapping)
    props.clear()
    events.clear()
    frame_aq2 = json.dumps({
        "cmd": "report",
        "did": "lumi.158d000222",
        "params": [{"res_name": "3.1.85", "value": 1}],
    }).encode()
    bridge._handle_zigbee(frame_aq2)
    assert not any((p.key.did, p.key.siid, p.key.piid) == ("lumi.158d000222", 2, 1) for p in props)
    assert not events


# ------------------------------------------------------------------ 2. Issue #65: CSG Southern Power Grid


def test_csg_crypto_helpers_round_trip() -> None:
    src = {"areaCode": "030000", "acctId": "13800138000", "code": "123456"}
    token_b64 = encrypt_params(src)
    dec = Cipher(algorithms.AES(PARAM_KEY), modes.CBC(PARAM_IV)).decryptor()
    padded = dec.update(b64decode(token_b64)) + dec.finalize()
    unp = sym_padding.PKCS7(128).unpadder()
    plain = unp.update(padded) + unp.finalize()
    assert json.loads(plain.decode("utf-8")) == src

    rsa_b64 = encrypt_credential("my-secret")
    assert len(b64decode(rsa_b64)) == 128


def test_csg_api_auth_and_sync_flow(tmp_path) -> None:
    seen_reqs: list[tuple[str, dict[str, Any] | None]] = []

    class _FakeResp:
        def __init__(self, body: dict[str, Any], headers: dict[str, str] | None = None) -> None:
            self._raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.headers = headers or {}

        def read(self) -> bytes:
            return self._raw

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

    poll_calls = 0

    class _FakeOpener:
        def open(self, req: Any, timeout: float = 25.0) -> _FakeResp:
            nonlocal poll_calls
            url = req.full_url
            body = json.loads(req.data.decode("utf-8")) if req.data else None
            path = url.split("/ucs/ma/", 1)[1]
            seen_reqs.append((path, body))
            if path == "wt/center/createLoginQrcode":
                return _FakeResp({"sta": "00", "data": "https://95598.csg.cn/qr/abc"})
            if path == "wt/center/getLoginInfo":
                poll_calls += 1
                if poll_calls == 1:
                    return _FakeResp({"sta": "09"})
                return _FakeResp({"sta": "00"}, headers={"x-auth-token": "tok_qr_1"})
            if path == "zt/center/sendMsg":
                return _FakeResp({"sta": "00", "data": True})
            if path == "zt/center/login":
                return _FakeResp({"sta": "00"}, headers={"x-auth-token": "tok_sms_2"})
            if path == "zt/user/getUserInfo":
                return _FakeResp({"sta": "00", "data": {"custNumber": "cust_88"}})
            if path == "zt/eleCustNumber/queryBindEleUsers":
                return _FakeResp({
                    "sta": "00",
                    "data": [{
                        "areaCode": "030000",
                        "bindingId": "bind_1",
                        "eleCustNumber": "440100123456",
                        "eleAddress": "Guangzhou",
                        "userName": "Alice",
                    }],
                })
            if path == "zt/charge/queryMeteringPoint":
                return _FakeResp({"sta": "00", "data": [{"meteringPointId": "mp_9", "meteringPointNumber": "1009"}]})
            if path == "zt/charge/queryUserAccountNumberSurplus":
                return _FakeResp({"sta": "00", "data": [{"balance": "188.50", "arrears": "0.00"}]})
            if path == "zt/charge/getAnalyzeFeeDetails":
                return _FakeResp({
                    "sta": "00",
                    "data": {
                        "totalBillingElectricity": 240,
                        "totalActualAmount": 148.2,
                        "electricAndChargeList": [
                            {"yearMonth": "202611", "billingElectricity": 150, "actualTotalAmount": 90.0},
                        ],
                    },
                })
            if path == "zt/charge/queryDayElectricByMPoint":
                return _FakeResp({
                    "sta": "00",
                    "data": {
                        "totalPower": "12.5",
                        "result": [{"date": "2026-12-03", "power": "6.5"}],
                    },
                })
            raise AssertionError(f"unexpected CSG endpoint {path}")

    api = CSGApi(state_path=tmp_path / "csg.json", opener=_FakeOpener())
    qr = api.create_login_qr("wechat")
    assert qr["qr_url"] == "https://95598.csg.cn/qr/abc"
    assert api.poll_login_qr(qr["login_id"]) == (False, "")
    assert api.poll_login_qr(qr["login_id"]) == (True, "tok_qr_1")

    assert api.send_login_sms("13800138000") is True
    assert api.login_with_sms("13800138000", "654321") == "tok_sms_2"

    # Reload via state_path and verify full SGCCApi-compatible sync contract
    api2 = CSGApi(state_path=tmp_path / "csg.json", opener=_FakeOpener())
    api2.connect()
    assert api2.customer_number == "cust_88"
    accts = api2.accounts()
    assert len(accts) == 1
    assert accts[0]["consNo_dst"] == "440100123456"
    assert accts[0]["proNo"] == "csg_030000"
    assert "广东" in accts[0]["orgName"]

    bal = api2.balance(accts[0])
    assert bal["sumMoney"] == "188.50"
    mb = api2.month_bills(accts[0], 2026)
    assert mb["mothEleList"][0]["month"] == "202611"
    daily = api2.daily(accts[0], "2026-12-01", "2026-12-04")
    assert daily == [{"day": "2026-12-03", "dayElePq": "6.5"}]


def test_gd_tariff_presets_selected_for_guangdong() -> None:
    t = select_tariff({"province": "csg_030000"}, [])
    assert t in (GD_RESIDENT_SUMMER, GD_RESIDENT_WINTER)
    assert select_tariff({"province": "csg_030000"}, [], override="gd_resident_summer") is GD_RESIDENT_SUMMER
    assert select_tariff({"province": "csg_030000"}, [], override="gd_resident_winter") is GD_RESIDENT_WINTER


async def test_csg_hub_and_sensors_and_ws_registered(hass, tmp_path) -> None:
    yday = dt.date.today() - dt.timedelta(days=1)
    day_str = yday.strftime("%Y-%m-%d")
    month_ym = yday.strftime("%Y%m")

    class _FakeCsgApi:
        cooldown_until = 0.0

        def connect(self) -> None:
            return None

        def accounts(self) -> list[dict[str, Any]]:
            return [{"consNo_dst": "440100999888", "orgName": "南方电网 · 广东", "proNo": "csg_030000"}]

        def balance(self, _acct: Any) -> dict[str, Any]:
            return {"sumMoney": "210.50", "historyOwe": "0", "amtTime": "2026-12-04 10:00:00"}

        def month_bills(self, _acct: Any, _year: int) -> dict[str, Any]:
            return {"mothEleList": [{"month": month_ym, "monthEleNum": "200", "monthEleCost": "120.00"}]}

        def daily(self, _acct: Any, _s: str, _e: str) -> list[dict[str, Any]]:
            return [{"day": day_str, "dayElePq": "7.2"}]

        def close(self) -> None:
            return None

    cfg = {"enabled": True, "provider": "csg", "auth_token": "tok_secret"}
    hub = SgccHub(
        hass,
        SimpleNamespace(option=lambda k: cfg if k == "sgcc" else {}),
        data_dir=tmp_path,
        api_factory=lambda **_kw: _FakeCsgApi(),
        stats_importer=lambda _h, _m, _r: None,
    )
    entry = SimpleNamespace(entry_id="e_csg", runtime_data=SimpleNamespace(sgcc=hub, hass=hass))
    added: list[Any] = []

    def _add(ents: list[Any]) -> None:
        for ent in ents:
            ent.hass = hass
            ent.async_write_ha_state = lambda: None  # type: ignore[method-assign]
        added.extend(ents)

    await async_setup_sgcc_sensors(hass, entry, _add)
    res = await hub.async_sync(force=True)
    await hass.async_block_till_done()
    assert res["accounts"] == 1
    assert len(added) == 6
    dev_info = added[0].device_info
    assert "Southern Power Grid" in dev_info["name"]
    assert dev_info["manufacturer"] == "China Southern Power Grid (CSG)"

    st = hub.status_payload()
    assert st["provider"] == "csg"
    assert st["has_token"] is True
    assert "tok_secret" not in json.dumps(st)

    cmds = {c._ws_command for c in COMMANDS}
    assert {
        "unihome/csg_qr_start",
        "unihome/csg_qr_poll",
        "unihome/csg_sms_send",
        "unihome/csg_sms_login",
    } <= cmds
    await hub.async_close()


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_energy_view_renders_csg_provider_and_actions() -> None:
    fe = ROOT / "custom_components" / "unihome" / "frontend"
    shim = ROOT / "tests" / "panel" / "dom_shim.mjs"
    script = f"""
import assert from "node:assert/strict";
const Eng = await import("{fe.as_uri()}/energy-view.js");
const html = Eng.render({{
  data: {{ provider: "csg", enabled: true, has_token: true, accounts: [] }},
  busy: new Set(),
  icon: (n) => `<i data-i="${{n}}"></i>`,
  lang: "zh",
  draft: {{ provider: "csg", csg_qr: {{ login_id: "lid1", qr_url: "https://95598.csg.cn/qr/1" }} }},
}});
assert.ok(html.includes("南方电网"), "shows CSG provider tab");
assert.ok(html.includes("csg_qr_poll"), "renders QR poll button");
assert.ok(html.includes("csg_sms_login"), "renders SMS login button");
assert.ok(html.includes("gd_resident_summer"), "renders Guangdong summer tariff option");
console.log("CSG_UI_OK");
"""
    proc = subprocess.run(
        ["node", "--import", str(shim), "--input-type=module", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"{proc.stderr}\n{proc.stdout}"
    assert "CSG_UI_OK" in proc.stdout
