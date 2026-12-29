"""Regression: transient ac_info failures must not disable ambient-temp polling."""

from __future__ import annotations

import pytest

from unihome.platforms.broadlink import BroadlinkConfig, BroadlinkLanClient
from unihome.platforms.broadlink.protocol import (
    AuxAcInfo,
    AuxHvacState,
    BroadlinkProtocolError,
    HvacMode,
    HvacSpeed,
)


class _ScriptedClient(BroadlinkLanClient):
    __slots__ = ("ac_info_calls", "script")

    def __init__(self, script: list[BaseException | None]) -> None:
        super().__init__(
            BroadlinkConfig(host="127.0.0.1", port=0, mac="34:EA:34:B1:22:33", devtype=0x4E2A)
        )
        self.script = list(script)
        self.ac_info_calls = 0

    async def get_ac_state(self) -> AuxHvacState:
        return AuxHvacState(power=True, target_temp=24.0, mode=HvacMode.COOL, speed=HvacSpeed.AUTO)

    async def get_ac_info(self) -> AuxAcInfo:
        self.ac_info_calls += 1
        step = self.script.pop(0) if self.script else None
        if step is not None:
            raise step
        return AuxAcInfo(power=True, ambient_temp=26.0)


@pytest.mark.parametrize("exc", [TimeoutError(), OSError("net down")])
async def test_transient_error_keeps_ac_info_polling(exc: BaseException) -> None:
    client = _ScriptedClient([exc, exc, exc, exc])
    for _ in range(4):
        result = await client.refresh()
        assert result["ac_info"] is None
    assert client.ac_info_calls == 4
    result = await client.refresh()
    assert client.ac_info_calls == 5
    assert result["ac_info"].ambient_temp == 26.0


async def test_consecutive_protocol_errors_disable_ac_info() -> None:
    err = BroadlinkProtocolError("unsupported")
    client = _ScriptedClient([err, err, err])
    for _ in range(3):
        await client.refresh()
    assert client.ac_info_calls == 3
    result = await client.refresh()
    assert client.ac_info_calls == 3
    assert result["ac_info"] is None


async def test_protocol_error_streak_reset_by_success_not_by_timeout() -> None:
    err = BroadlinkProtocolError("bad frame")
    client = _ScriptedClient([err, err, None, err, err, TimeoutError(), err])
    for _ in range(7):
        await client.refresh()
    assert client.ac_info_calls == 7
    await client.refresh()
    assert client.ac_info_calls == 7
