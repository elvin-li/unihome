"""Tests for SSH router BLE proxy WS actions, room resolution, and redaction in ecosystems payload."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from custom_components.unihome.core.proximity_room import _esphome_proxy_room
from custom_components.unihome.ws import ecosystems as ws_eco
from unihome.ble.router_ssh_proxy import RouterBleProbe


async def test_router_ble_ws_probe_save_restore_and_remove(
    hass: Any,
    harness: Any,
    ws: Any,
    monkeypatch: Any,
) -> None:
    entry = await harness.setup()
    rt = entry.runtime_data

    probed_cfgs: list[Any] = []
    restored_cfgs: list[Any] = []

    class _FakeProc:
        def __init__(self) -> None:
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data(b"TAP_READY reused=0 pid=420 miio_bt=777\nUH\x00\x00")
            self.stderr = None
            self.returncode = None

        def terminate(self) -> None:
            self.returncode = 0
            self.stdout.feed_eof()

        def kill(self) -> None:
            self.returncode = -9
            self.stdout.feed_eof()

        async def wait(self) -> int:
            return 0 if self.returncode is None else self.returncode

    async def fake_spawn(_argv: Any, _env: Any) -> _FakeProc:
        return _FakeProc()

    async def fake_probe(cfg: Any) -> RouterBleProbe:
        probed_cfgs.append(cfg)
        return RouterBleProbe(
            reachable=True,
            host=cfg.host,
            model="xiaomi.router.rn01",
            arch="armv7l",
            miio_bt_pid=888,
            tty_device="/dev/ttyMSM1",
            has_lua_posix=True,
            supported=True,
        )

    async def fake_restore(cfg: Any) -> dict[str, Any]:
        restored_cfgs.append(cfg)
        return {"ok": True, "host": cfg.host, "miio_bt_pid": 889}

    rt.router_ble._spawn_fn = fake_spawn
    rt.router_ble._restore_fn = fake_restore
    monkeypatch.setattr(ws_eco, "probe_router_ble_ssh", fake_probe)
    monkeypatch.setattr(ws_eco, "restore_router_ble_ssh", fake_restore)

    # 1. Probe default port=22 when omitted
    _, _, probe_res = await ws(
        "unihome/esphome_action",
        action="probe_router_ble",
        host="10.0.0.38",
        user="root",
        password="pw-one",
    )
    assert probe_res["ok"] is True
    assert probe_res["tty_device"] == "/dev/ttyMSM1"
    assert probed_cfgs[-1].port == 22

    # 2. Save router proxy -> redacted response, password stored in options, live stream starts
    _, _, save_res = await ws(
        "unihome/esphome_action",
        action="save_router_ble",
        proxy_id="rn01",
        host="10.0.0.38",
        user="root",
        password="pw-one",
        name="RN01 走廊",
        room="走廊",
    )
    assert save_res["ok"] is True
    assert save_res["proxy"]["has_password"] is True
    assert "pw-one" not in json.dumps(save_res)
    await asyncio.sleep(0.05)
    assert rt.router_ble.snapshot()[0]["connected"] is True
    assert _esphome_proxy_room(rt, "rn01", None, None) == "走廊"

    # 3. Updating with masked password "***" keeps stored password and preserves live keys
    _, _, upd_res = await ws(
        "unihome/esphome_action",
        action="save_router_ble",
        proxy_id="rn01",
        host="10.0.0.38",
        password="***",
        room="新走廊",
    )
    assert upd_res["ok"] is True
    stored = entry.options["ble_ssh_proxies"][0]
    assert stored["password"] == "pw-one"
    assert stored["room"] == "新走廊"
    assert _esphome_proxy_room(rt, "rn01", None, None) == "新走廊"

    # 4. Ecosystems payload includes router_ble_proxies without leaking password
    _, _, eco_res = await ws("unihome/ecosystems")
    rb_rows = eco_res["mesh_pool"]["router_ble_proxies"]
    assert len(rb_rows) == 1
    assert rb_rows[0]["proxy_id"] == "rn01"
    assert "pw-one" not in json.dumps(eco_res)

    # 5. Restore disables and calls restore_router_ble_ssh once (reload passes restore_removed=False)
    restored_cfgs.clear()
    _, _, rst_res = await ws("unihome/esphome_action", action="restore_router_ble", proxy_id="rn01")
    assert rst_res["ok"] is True and rst_res["miio_bt_pid"] == 889
    assert len(restored_cfgs) == 1
    assert entry.options["ble_ssh_proxies"][0]["enabled"] is False

    # 6. Remove deletes from options and clears router_ble snapshot
    _, _, rm_res = await ws("unihome/esphome_action", action="remove_router_ble", proxy_id="rn01")
    assert rm_res["ok"] is True
    assert entry.options["ble_ssh_proxies"] == []
    assert rt.router_ble.snapshot() == []


async def test_router_ble_independent_control_toggle_and_status_payload(
    hass: Any,
    harness: Any,
    ws: Any,
    monkeypatch: Any,
) -> None:
    _ = hass
    entry = await harness.setup()
    rt = entry.runtime_data

    class _FakeProc:
        def __init__(self) -> None:
            self.stdout = asyncio.StreamReader()
            self.stdout.feed_data(b"TAP_READY reused=0 pid=1 miio_bt=99\n")
            self.stderr = None
            self.returncode = None

        def terminate(self) -> None:
            self.returncode = 0
            self.stdout.feed_eof()

        def kill(self) -> None:
            self.returncode = -9
            self.stdout.feed_eof()

        async def wait(self) -> int:
            return 0

    rt.router_ble._spawn_fn = lambda _a, _e: asyncio.sleep(0, result=_FakeProc())
    rt.router_ble._restore_fn = lambda _c: asyncio.sleep(0, result={"ok": True})
    monkeypatch.setattr(ws_eco, "restore_router_ble_ssh", rt.router_ble._restore_fn)

    _, _, res1 = await ws(
        "unihome/esphome_action",
        action="save_router_ble",
        proxy_id="rp03",
        host="10.0.0.30",
        password="secret",
        room="主卧",
        enabled=True,
        control_enabled=False,
    )
    assert res1["ok"] is True
    assert res1["proxy"]["control_enabled"] is False
    st = rt.status_payload()
    assert len(st["router_ble_proxies"]) == 1
    assert st["router_ble_proxies"][0]["control_enabled"] is False

    # Partial toggle of control_enabled=True & enabled=False preserves password and host
    _, _, res2 = await ws(
        "unihome/esphome_action",
        action="save_router_ble",
        proxy_id="rp03",
        enabled=False,
        control_enabled=True,
    )
    assert res2["ok"] is True
    opt_row = entry.options["ble_ssh_proxies"][0]
    assert opt_row["password"] == "secret"
    assert opt_row["enabled"] is False
    assert opt_row["control_enabled"] is True

    # MeshResetSelfHealer uses control_enabled (independent of enabled) and prioritizes preferred_room
    from custom_components.unihome.core.mesh_self_heal import MeshResetSelfHealer

    class _FakeOptRt:
        router_ble = rt.router_ble

        def option(self, key: str, default: Any = None) -> Any:
            if key == "ble_ssh_proxies":
                return [
                    {"host": "10.0.0.38", "room": "走廊", "enabled": True, "control_enabled": True},
                    {"host": "10.0.0.30", "room": "主卧", "enabled": False, "control_enabled": True},
                    {"host": "10.0.0.31", "room": "次卧", "enabled": True, "control_enabled": False},
                ]
            return default

    healer = MeshResetSelfHealer(_FakeOptRt())
    cfgs = healer._iter_router_rpc_configs(preferred_room="主卧")
    assert [c[1]["host"] for c in cfgs] == ["10.0.0.30", "10.0.0.38"]
