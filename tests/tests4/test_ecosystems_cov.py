"""Coverage for custom_components.unihome.ecosystems: config validation, ESPHome spec sync and probes.

Probes only talk to loopback listeners started by the test; Aqara's fixed-port probes are faked."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_STUBS = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
if _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

from custom_components.unihome import ecosystems as eco  # noqa: E402
from unihome.platforms.esphome import EspHomeManager, EspHomeNodeSpec  # noqa: E402


def _hass(entries: dict[str, list[Any]] | None = None) -> SimpleNamespace:
    data = entries or {}
    return SimpleNamespace(config_entries=SimpleNamespace(async_entries=lambda domain=None, *a: data.get(domain, [])))


def test_tri_state_helpers_and_pairs() -> None:
    assert [eco._tri_name(v) for v in (True, "on", False, "off", None, "x")] == ["on", "on", "off", "off", "auto", "auto"]
    assert [eco._tri_value(v) for v in (True, "on", False, "off", None, "x")] == [True, True, False, False, None, None]
    assert list(eco._iter_pairs([("a", "b", "c"), ["d", "e"], ("f",), "gh", None])) == [("a", "b"), ("d", "e")]
    assert list(eco._iter_pairs(None)) == []


def test_clean_host_and_url_rules() -> None:
    assert eco._clean_host("") == "" and eco._clean_host(None) == ""
    assert eco._clean_host(" 10.0.0.5 ") == "10.0.0.5" and eco._clean_host("hub.local") == "hub.local"
    for bad in ("a b", "x" * 300, "198.18.0.9", "bad_host!", "http://x"):
        with pytest.raises(ValueError):
            eco._clean_host(bad)
    assert eco._clean_url("", ("http",), "u") == ""
    assert eco._clean_url("http://10.0.0.5:8081/", ("http",), "u") == "http://10.0.0.5:8081"
    for bad in ("ftp://10.0.0.5", "http://", "http://198.18.0.1/x", "http://10.0.0.5:99999"):
        with pytest.raises(ValueError):
            eco._clean_url(bad, ("http", "https"), "u")


def test_normalize_config_defaults_and_bad_values() -> None:
    d = eco.normalize_ecosystems_config(None)
    assert d["zigbee"]["backend"] == "auto" and d["lan_iot"]["mqtt_port"] == 1883 and d["aqara"]["enabled"] == "auto"
    n = eco.normalize_ecosystems_config({
        "ecosystems": {"zigbee": {"backend": "BOGUS", "enabled": False}, "lan_iot": {"mqtt_port": "oops"},
                       "thread": "not a mapping"},
        "aqara": {"enabled": True, "hosts": [" a ", "", "b"], "lan_password": "x"},
    })
    assert n["zigbee"]["backend"] == "auto" and n["zigbee"]["enabled"] is False
    assert n["lan_iot"]["mqtt_port"] == 1883 and n["thread"]["enabled"] is True
    assert n["aqara"] == {"enabled": "on", "hosts": ["a", "b"], "has_password": True}
    assert eco.normalize_ecosystems_config({"ecosystems": {"lan_iot": {"mqtt_port": 99999}}})["lan_iot"]["mqtt_port"] == 65535


def test_validate_protocol_config_for_each_protocol() -> None:
    v = eco.validate_protocol_config
    with pytest.raises(ValueError, match="unsupported"):
        v("aqara", {})
    with pytest.raises(ValueError, match="unsupported"):
        v("nope", {})
    assert v("thread", {"otbr_url": "http://10.0.0.2:8081/", "dataset_name": "N" * 100})["dataset_name"] == "N" * 64
    assert v("zigbee", {"backend": "ZHA", "mqtt_topic": "zb"}, {"ecosystems": {"zigbee": {"enabled": False}}}) == {
        "enabled": False, "backend": "zha", "z2m_url": "", "mqtt_topic": "zb"}
    with pytest.raises(ValueError, match="backend"):
        v("zigbee", {"backend": "xyz"})
    for topic in ("has space", "t" * 65):
        with pytest.raises(ValueError, match="mqtt_topic"):
            v("zigbee", {"mqtt_topic": topic})
    assert v("matter", {"server_url": "ws://10.0.0.3:5580/ws"})["server_url"] == "ws://10.0.0.3:5580/ws"
    assert v("homekit", {"include_bridges": False})["include_bridges"] is False
    assert v("ble", {"enabled": False}) == {"enabled": False}
    assert v("lan_iot", {"mqtt_host": "broker.lan", "mqtt_port": "1884"}) == {
        "enabled": True, "mqtt_host": "broker.lan", "mqtt_port": 1884}
    for port in ("x", 0, 70000):
        with pytest.raises(ValueError, match="mqtt_port"):
            v("lan_iot", {"mqtt_port": port})
    assert v("lan_iot", {"mqtt_port": ""})["mqtt_port"] == 1883


def test_apply_aqara_update_merges_without_leaking() -> None:
    f = eco.apply_aqara_update
    cur = {"enabled": True, "hosts": ["10.0.0.1"], "lan_password": "secret"}
    assert f(cur, {}) == {"enabled": True, "hosts": ["10.0.0.1"], "lan_password": "secret"}
    assert f(cur, {"enabled": "off"})["enabled"] is False
    assert f(cur, {"enabled": "off"}, enabled_override="on", has_enabled_override=True)["enabled"] is True
    assert f(None, {"hosts": "10.0.0.2, 10.0.0.3;10.0.0.2 ", "lan_password": eco.MASK})["hosts"] == ["10.0.0.2", "10.0.0.3"]
    assert f(cur, {"hosts": ["10.0.0.9", ""]})["hosts"] == ["10.0.0.9"]
    with pytest.raises(ValueError, match="invalid aqara hosts"):
        f(cur, {"hosts": 5})
    many = [f"10.0.{i // 250}.{i % 250 + 1}" for i in range(60)]
    assert len(f(cur, {"hosts": many})["hosts"]) == 32
    assert f(cur, {"lan_password": eco.MASK})["lan_password"] == "secret"
    assert f(cur, {"lan_password": ""})["lan_password"] == "secret"
    assert f(cur, {"lan_password": "", "keep_password": False})["lan_password"] == ""
    assert f(cur, {"lan_password": "new"})["lan_password"] == "new"


def test_sync_esphome_specs_merges_ha_entries(tmp_path: Path) -> None:
    mgr = EspHomeManager()
    yaml_specs = [
        EspHomeNodeSpec("plug", "plug", "Plug", "old.local"),
        EspHomeNodeSpec("by-host", "by-host", "Hosty", "10.0.0.7"),
    ]
    entries = [
        SimpleNamespace(source="ignore", disabled_by=None, data={"host": "x"}, title="x", entry_id="0"),
        SimpleNamespace(source="user", disabled_by="user", data={"host": "x", "device_name": "dis_keep"}, title="dis_keep", entry_id="0b"),
        SimpleNamespace(source="user", disabled_by=None, entry_id="e1", title="Plug",
                        data={"host": "10.0.0.20", "port": 6054, "noise_psk": "k", "password": "pw", "device_name": "plug"}),
        SimpleNamespace(source="user", disabled_by=None, entry_id="e2", title="Other",
                        data={"host": "10.0.0.7", "device_name": "something"}),
        SimpleNamespace(source="user", disabled_by=None, entry_id="e3", title="Brand New",
                        data={"host": "10.0.0.30", "noise_psk": "z", "device_name": "brand_new"}),
        SimpleNamespace(source="user", disabled_by=None, entry_id="e4", title="NoHost", data={"device_name": "nohost"}),
    ]
    hass = _hass({"esphome": entries, "unihome": [SimpleNamespace(options={"esphome": {}})]})
    specs = {s.node_id: s for s in eco.sync_esphome_specs(hass, mgr, yaml_specs=yaml_specs)}
    assert specs["dis_keep"].ha_entry_id == "0b" and specs["dis_keep"].host == "x"
    assert specs["plug"].host == "10.0.0.20" and specs["plug"].port == 6054 and specs["plug"].noise_psk == "k"
    assert specs["plug"].password == "pw" and specs["plug"].ha_entry_id == "e1"
    assert specs["by-host"].ha_entry_id == "e2"
    assert specs["brand_new"].noise_psk == "z" and specs["brand_new"].friendly_name == "Brand New"
    assert "nohost" not in specs
    assert sorted(mgr.node_ids()) == sorted(specs)

    def explode(*_a: Any) -> list[Any]:
        raise RuntimeError("registry down")

    broken = SimpleNamespace(config_entries=SimpleNamespace(async_entries=explode))
    assert eco.sync_esphome_specs(broken, EspHomeManager(), yaml_specs=[]) == []
    assert eco.sync_esphome_specs(None, EspHomeManager(), yaml_specs=yaml_specs) != []
    assert eco._match_spec_id({}, "x", "") is None


async def test_scan_yaml_offload_and_async_sync(tmp_path: Path) -> None:
    (tmp_path / "n1.yaml").write_text("esphome:\n  name: n1\n", encoding="utf-8")
    assert await eco._scan_yaml_offload(SimpleNamespace(), "") == []
    assert [s.node_id for s in await eco._scan_yaml_offload(SimpleNamespace(), str(tmp_path))] == ["n1"]
    seen: list[str] = []

    async def exec_job(fn: Any, *args: Any) -> Any:
        seen.append("hass")
        return fn(*args)

    assert await eco._scan_yaml_offload(SimpleNamespace(async_add_executor_job=exec_job), str(tmp_path))
    assert seen == ["hass"]
    mgr = EspHomeManager()
    specs = await eco.async_sync_esphome_specs(_hass(), mgr, str(tmp_path))
    assert [s.node_id for s in specs] == ["n1"] and mgr.node_ids() == ["n1"]


async def _serve(reply: bytes, status_line: bytes = b"HTTP/1.1 200 OK") -> tuple[Any, int]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read(2048)
        writer.write(status_line + b"\r\nContent-Length: %d\r\n\r\n" % len(reply) + reply)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def test_http_and_tcp_probes_against_loopback_listener() -> None:
    server, port = await _serve(b'{"State": "leader"}')
    try:
        res = await eco._http_get_probe(f"http://127.0.0.1:{port}/api?x=1")
        assert res["reachable"] and res["status"] == 200 and res["body"] == '{"State": "leader"}' and res["error"] == ""
        res = await eco._http_get_probe(f"http://127.0.0.1:{port}", "/node/state")
        assert res["status"] == 200
        ok, rtt, err = await eco._tcp_probe("127.0.0.1", port)
        assert ok and err == "" and rtt >= 0
    finally:
        server.close()
        await server.wait_closed()
    bad, _port = await _serve(b"nope", b"HTTP/1.1 503 Busy")
    try:
        res = await eco._http_get_probe(f"http://127.0.0.1:{_port}")
        assert res["reachable"] is False and res["status"] == 503 and res["error"] == "HTTP 503"
    finally:
        bad.close()
        await bad.wait_closed()
    junk, jport = await _serve(b"", b"garbage")
    try:
        res = await eco._http_get_probe(f"http://127.0.0.1:{jport}")
        assert res["status"] == 0 and res["reachable"] is False and "invalid" in res["error"]
    finally:
        junk.close()
        await junk.wait_closed()
    res = await eco._http_get_probe(f"http://127.0.0.1:{port}")           # listener is gone
    assert res["reachable"] is False and res["error"]
    ok, _rtt, err = await eco._tcp_probe("127.0.0.1", port)
    assert ok is False and err
    with pytest.raises(ValueError):
        await eco._tcp_probe("198.18.0.4", 80)


async def test_aqara_udp_whois_with_local_responder(monkeypatch: pytest.MonkeyPatch) -> None:
    class Responder(asyncio.DatagramProtocol):
        def connection_made(self, transport: Any) -> None:
            self.t = transport

        def datagram_received(self, data: bytes, addr: Any) -> None:
            self.t.sendto(b'{"cmd":"iam"}', addr)

    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(Responder, local_addr=("127.0.0.1", 0))
    port = transport.get_extra_info("sockname")[1]
    real = loop.create_datagram_endpoint

    async def redirect(factory: Any, remote_addr: Any = None, **kw: Any) -> Any:
        return await real(factory, remote_addr=(remote_addr[0], port), **kw)

    monkeypatch.setattr(loop, "create_datagram_endpoint", redirect)
    try:
        ok, rtt = await eco._aqara_udp_whois("127.0.0.1", timeout=2.0)
        assert ok and rtt >= 0
    finally:
        transport.close()
    transport2, _ = await real(asyncio.DatagramProtocol, local_addr=("127.0.0.1", 0))
    silent_port = transport2.get_extra_info("sockname")[1]

    async def redirect2(factory: Any, remote_addr: Any = None, **kw: Any) -> Any:
        return await real(factory, remote_addr=(remote_addr[0], silent_port), **kw)

    monkeypatch.setattr(loop, "create_datagram_endpoint", redirect2)
    try:
        assert (await eco._aqara_udp_whois("127.0.0.1", timeout=0.2))[0] is False
    finally:
        transport2.close()


async def test_probe_protocol_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    hass = _hass()
    with pytest.raises(ValueError, match="unsupported"):
        await eco.async_probe_protocol(hass, "nope")
    res = await eco.async_probe_protocol(hass, "ble", options={"ecosystems": {"ble": {"enabled": False}}})
    assert res["error"] == "protocol_disabled"
    assert (await eco.async_probe_protocol(hass, "aqara", options={"aqara": {"enabled": "off"}}))["error"] == "protocol_disabled"

    for proto, err in (("thread", "no_otbr_url"), ("zigbee", "no_zigbee_detected"), ("aqara", "no_aqara_hub"),
                       ("matter", "no_matter_server"), ("homekit", "no_homekit_detected"),
                       ("ble", "no_ble_detected"), ("lan_iot", "no_lan_iot_detected")):
        res = await eco.async_probe_protocol(hass, proto)
        assert res["protocol"] == proto and res["reachable"] is False and res["error"] == err, proto

    server, port = await _serve(b'{"State": "leader"}')
    try:
        base = f"http://127.0.0.1:{port}"
        thread = await eco.async_probe_protocol(hass, "thread", {"otbr_url": base})
        assert thread["reachable"] and thread["state"] == "leader" and "OTBR" in thread["detail"]
        zb = await eco.async_probe_protocol(hass, "zigbee", {"z2m_url": base})
        assert zb["reachable"] and "Zigbee2MQTT" in zb["detail"]
        lan = await eco.async_probe_protocol(hass, "lan_iot", {"mqtt_host": "127.0.0.1", "mqtt_port": port})
        assert lan["reachable"] and "MQTT 127.0.0.1" in lan["detail"]
        matter = await eco.async_probe_protocol(hass, "matter", {"server_url": f"ws://127.0.0.1:{port}"})
        assert matter["reachable"] and str(port) in matter["detail"]
    finally:
        server.close()
        await server.wait_closed()
    down = await eco.async_probe_protocol(hass, "matter", {"server_url": f"ws://127.0.0.1:{port}"})
    assert down["reachable"] is False and down["error"]
    default_port = await eco.async_probe_protocol(hass, "matter", {"server_url": "wss://127.0.0.1"})
    assert "443" in default_port["detail"]

    plain = await _serve(b"leader")
    try:
        th = await eco.async_probe_protocol(hass, "thread", {"otbr_url": f"http://127.0.0.1:{plain[1]}"})
        assert th["state"] == "leader"
    finally:
        plain[0].close()
        await plain[0].wait_closed()

    async def fake_tcp(host: str, port: int, timeout: float = 1.0) -> tuple[bool, float, str]:
        return port == 1883, 2.5, ""

    async def fake_udp(host: str, timeout: float = 1.2) -> tuple[bool, float]:
        return True, 1.5

    monkeypatch.setattr(eco, "_tcp_probe", fake_tcp)
    monkeypatch.setattr(eco, "_aqara_udp_whois", fake_udp)
    aq = await eco.async_probe_protocol(hass, "aqara", {"hosts": "10.0.0.8, 10.0.0.9"})
    assert aq["ports"] == ["mqtt:1883", "lumi:9898"] and aq["rtt_ms"] == 1.5 and aq["reachable"]
    aq2 = await eco.async_probe_protocol(hass, "aqara", options={"aqara": {"hosts": ["10.0.0.8"]}})
    assert "10.0.0.8" in aq2["detail"]

    async def all_down(host: str, port: int, timeout: float = 1.0) -> tuple[bool, float, str]:
        return False, 0.0, "x"

    async def udp_down(host: str, timeout: float = 1.2) -> tuple[bool, float]:
        return False, 0.0

    monkeypatch.setattr(eco, "_tcp_probe", all_down)
    monkeypatch.setattr(eco, "_aqara_udp_whois", udp_down)
    dead = await eco.async_probe_protocol(hass, "aqara", {"hosts": "10.0.0.8"})
    assert dead["error"] == "hub_unreachable" and dead["rtt_ms"] == 0.0


async def test_async_build_payload_skips_esphome_work_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    mgr = EspHomeManager()
    called: list[str] = []

    async def fake_versions(force: bool = False) -> dict[str, Any]:
        called.append("versions")
        return {}

    monkeypatch.setattr(eco, "get_esphome_versions", fake_versions)
    off = {"esphome": {"enabled": False}}
    payload = await eco.async_build_ecosystems_payload(_hass(), mgr, off)
    assert called == [] and isinstance(payload, dict)
    on = await eco.async_build_ecosystems_payload(_hass(), mgr, {"esphome": {"enabled": True, "yaml_dir": ""}})
    assert called == ["versions"] and isinstance(on, dict)
