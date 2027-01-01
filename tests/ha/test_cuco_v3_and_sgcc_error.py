"""Regression tests for cuco.plug.v3 electric_power ratio and ws_sgcc_sync ValueError handling."""
from __future__ import annotations

import asyncio
import json
import pathlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from unihome.core.customizes.apply import build_entities_for_model
from unihome.core.spec import DeviceSpec, SpecProperty, SpecService, Urn, ValueRange


def test_cuco_plug_v3_electric_power_pins_value_ratio_1() -> None:
    data_path = pathlib.Path("unihome/core/customizes/data/miot_customizes.json")
    data = json.loads(data_path.read_text(encoding="utf-8"))
    ep_opt = data["entities"]["cuco.plug.v3"]["electric_power"]
    assert ep_opt["unit_of_measurement"] == "W"
    assert ep_opt["value_ratio"] == 1

    dev_urn = Urn.parse("urn:miot-spec-v2:device:outlet:0000A002:cuco-v3:1")
    svc_urn = Urn.parse("urn:miot-spec-v2:service:power-consumption:0000780E:cuco-v3:1")
    prop = SpecProperty(
        siid=11,
        piid=2,
        urn=Urn.parse("urn:miot-spec-v2:property:electric-power:00000066:cuco-v3:1"),
        description="Electric Power",
        format="uint32",
        access=("read", "notify"),
        unit="watt",
        value_range=ValueRange(min=0, max=250000, step=1),
    )
    spec = DeviceSpec(
        urn=dev_urn,
        description="Mi Smart Plug 3",
        services={11: SpecService(siid=11, urn=svc_urn, description="Power", properties={2: prop})},
    )
    out = build_entities_for_model(spec, "cuco.plug.v3")
    ep = next(d for d in out if "electric_power" in d.key or d.device_class == "power")
    assert ep.options.get("value_ratio", 1) == 1


@pytest.mark.asyncio
async def test_ws_sgcc_sync_surfaces_value_error_cleanly() -> None:
    from custom_components.unihome.ws import ecosystems as eco_ws

    async def _raise_val(force: bool = False):
        del force
        raise ValueError("sgcc account and password must be configured first")

    rt = SimpleNamespace(sgcc=SimpleNamespace(async_sync=_raise_val))
    entry = SimpleNamespace(runtime_data=rt)
    tasks = []
    hass = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(async_entries=lambda _d: [entry]),
        async_create_task=lambda coro, *_a, **_kw: (t := asyncio.create_task(coro), tasks.append(t))[0],
        async_create_background_task=lambda coro, *_a, **_kw: (t := asyncio.create_task(coro), tasks.append(t))[0],
    )
    conn = MagicMock()
    conn.user = SimpleNamespace(is_admin=True)
    conn.tasks = []
    eco_ws.ws_sgcc_sync(hass, conn, {"id": 42, "type": "unihome/sgcc_sync", "force": True})
    if conn.tasks:
        await asyncio.gather(*conn.tasks)
    if tasks:
        await asyncio.gather(*tasks)
    conn.send_error.assert_called_once()
    call_id, code, msg = conn.send_error.call_args.args
    assert call_id == 42
    assert code == "sgcc_sync_failed"
    assert "configured first" in msg
