"""PARITY P1-12 / backlog P2-5: system health shows cloud state, paths up and devices online."""
from __future__ import annotations

from custom_components.unihome import system_health as sh
from unihome.core.types import TransportKind

from .conftest import light_info, plug_info


class Reg:
    def __init__(self) -> None:
        self.fn = None

    def async_register_info(self, fn) -> None:
        self.fn = fn


async def test_not_loaded(hass):
    assert await sh.system_health_info(hass) == {"loaded": False}


async def test_counts(hass, harness):
    reg = Reg()
    sh.async_register(hass, reg)
    assert reg.fn is sh.system_health_info
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info(online=False)],
                state={("1001", 2, 1): True})
    harness.probe_open.add(("127.0.0.1", 1883))
    await harness.setup()
    info = await reg.fn(hass)
    assert info["cloud"] == "not signed in"
    assert info["paths_up"] == "1/1" and info["paths"] == "xiaomihub"
    assert info["devices_online"] == "1/2"
    assert info["entities"] > 0 and info["version"]
