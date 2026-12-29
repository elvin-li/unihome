"""ESPHome bridged entities route commands to their sub-device (device_id) when they have one."""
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

from homeassistant.components.climate import HVACMode  # noqa: E402

from custom_components.unihome.bridges import esphome as eb  # noqa: E402
from custom_components.unihome.bridges.esphome import EspHomeHaBridge  # noqa: E402

MAC = "AA:BB:CC:DD:EE:01"
KEY = 7


class _Client:
    """Records every aioesphomeapi *_command call with its full arguments."""

    def __init__(self, log: list[tuple]) -> None:
        self._log = log

    def __getattr__(self, name: str) -> Any:
        if not name.endswith("_command"):
            raise AttributeError(name)

        def _cmd(*args: Any, **kwargs: Any) -> None:
            self._log.append((name, args, kwargs))

        return _cmd


class _Mgr:
    """Records manager send_* calls; `_run_client_cmd` runs the lambda on a recording client."""

    def __init__(self) -> None:
        self.sent: list[tuple] = []
        self.client_calls: list[tuple] = []

    def add_state_listener(self, cb: Any) -> Any:
        return lambda: None

    def add_node_listener(self, cb: Any) -> Any:
        return lambda: None

    def raw_states(self, nid: str) -> dict[int, Any]:
        return {}

    def raw_infos(self, nid: str) -> dict[int, Any]:
        return {}

    def device_info(self, nid: str) -> dict[str, Any]:
        return {}

    def get_spec(self, nid: str) -> Any:
        return None

    def snapshot_node(self, nid: str) -> dict[str, Any]:
        return {"connected": True}

    async def _run_client_cmd(self, nid: str, fn: Any) -> None:
        fn(_Client(self.client_calls))

    def __getattr__(self, name: str) -> Any:
        if not name.startswith("send_"):
            raise AttributeError(name)

        async def _send(nid: str, key: int, *args: Any, **kwargs: Any) -> None:
            self.sent.append((name, key, args, kwargs))

        return _send


def _entity(cls: type, sub: int, **info_kw: Any) -> tuple[Any, _Mgr]:
    mgr = _Mgr()
    bridge = EspHomeHaBridge(SimpleNamespace(esphome=mgr))
    info = SimpleNamespace(key=KEY, name="Thing", device_id=sub, **info_kw)
    return cls(bridge, "n1", MAC, info, "x"), mgr


# (class, info kwargs, coroutine factory, manager send_* name, expected args, expected kwargs, client method)
_CASES = [
    (eb.UniHomeEspSwitch, {}, lambda e: e.async_turn_on(), "send_switch", (True,), {}, "switch_command"),
    (eb.UniHomeEspSwitch, {}, lambda e: e.async_turn_off(), "send_switch", (False,), {}, "switch_command"),
    (eb.UniHomeEspNumber, {}, lambda e: e.async_set_native_value(3), "send_number", (3.0,), {}, "number_command"),
    (eb.UniHomeEspButton, {}, lambda e: e.async_press(), "send_button", (), {}, "button_command"),
    (eb.UniHomeEspSelect, {"options": ["a", "b"]}, lambda e: e.async_select_option("b"), "send_select", ("b",), {},
     "select_command"),
    (eb.UniHomeEspText, {}, lambda e: e.async_set_value("hi"), "send_text", ("hi",), {}, "text_command"),
    (eb.UniHomeEspCover, {}, lambda e: e.async_open_cover(), "send_cover", (), {"position": 1.0}, None),
    (eb.UniHomeEspCover, {}, lambda e: e.async_stop_cover(), "send_cover", (), {"stop": True}, None),
    (eb.UniHomeEspFan, {}, lambda e: e.async_turn_off(), "send_fan", (), {"state": False}, None),
    (eb.UniHomeEspFan, {}, lambda e: e.async_oscillate(True), "send_fan", (), {"oscillating": True}, None),
    (eb.UniHomeEspWaterHeater, {}, lambda e: e.async_turn_on(), "send_water_heater", (), {"on": True}, None),
    (eb.UniHomeEspWaterHeater, {}, lambda e: e.async_set_temperature(temperature=50), "send_water_heater", (),
     {"target_temperature": 50.0}, None),
    (eb.UniHomeEspClimate, {}, lambda e: e.async_set_humidity(40), "send_climate", (), {"target_humidity": 40.0},
     None),
    (eb.UniHomeEspClimate, {}, lambda e: e.async_set_temperature(temperature=21), "send_climate", (),
     {"target_temperature": 21.0}, None),
]


@pytest.mark.parametrize("case", _CASES, ids=lambda c: c[0].__name__)
def test_no_subdevice_args_unchanged(case: tuple) -> None:
    cls, ikw, call, send_name, args, kwargs, _client = case
    ent, mgr = _entity(cls, 0, **ikw)
    asyncio.run(call(ent))
    assert mgr.sent == [(send_name, KEY, args, kwargs)]
    assert mgr.client_calls == []


@pytest.mark.parametrize("case", _CASES, ids=lambda c: c[0].__name__)
def test_subdevice_command_carries_device_id(case: tuple) -> None:
    cls, ikw, call, send_name, args, kwargs, client = case
    ent, mgr = _entity(cls, 5, **ikw)
    asyncio.run(call(ent))
    if client is None:
        assert mgr.sent == [(send_name, KEY, args, {**kwargs, "device_id": 5})]
        assert mgr.client_calls == []
    else:
        assert mgr.sent == []
        assert mgr.client_calls == [(client, (KEY, *args), {"device_id": 5})]


def test_climate_hvac_mode_with_subdevice() -> None:
    ent, mgr = _entity(eb.UniHomeEspClimate, 3)
    asyncio.run(ent.async_set_hvac_mode(HVACMode.OFF))
    assert len(mgr.sent) == 1 and mgr.sent[0][0] == "send_climate" and mgr.sent[0][3]["device_id"] == 3


@pytest.mark.parametrize("sub", [0, 4])
def test_lock_commands(sub: int) -> None:
    ent, mgr = _entity(eb.UniHomeEspLock, sub)
    asyncio.run(ent.async_lock(code="1234"))
    asyncio.run(ent.async_unlock())
    asyncio.run(ent.async_open())
    if not sub:
        assert [s[0] for s in mgr.sent] == ["send_lock"] * 3
        assert mgr.sent[0][3] == {"code": "1234"} and mgr.sent[1][3] == {"code": None}
        assert mgr.client_calls == []
    else:
        assert mgr.sent == []
        assert [c[0] for c in mgr.client_calls] == ["lock_command"] * 3
        assert mgr.client_calls[0][2] == {"code": "1234", "device_id": 4}
        assert mgr.client_calls[1][2] == {"code": None, "device_id": 4}
        assert all(c[1][0] == KEY and len(c[1]) == 2 for c in mgr.client_calls)


@pytest.mark.parametrize("sub", [0, 2])
def test_light_still_carries_device_id(sub: int) -> None:
    ent, mgr = _entity(eb.UniHomeEspLight, sub, supported_color_modes=[1])
    asyncio.run(ent.async_turn_off())
    kw = mgr.sent[0][3]
    assert ("device_id" in kw) is bool(sub)
    if sub:
        assert kw["device_id"] == sub
