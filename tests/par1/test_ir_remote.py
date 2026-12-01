"""Tests for par1 item 3: IR remote entity (learn, store, delete, send via LAN + cloud fallback)."""
from __future__ import annotations

from typing import Any

import pytest

from custom_components.unihome.remote import UniHomeRemote
from unihome.core.types import DeviceInfo, TransportKind


class _MemIrStore:
    def __init__(self) -> None:
        self.data: Any = None

    async def async_load(self) -> Any:
        return self.data

    async def async_save(self, data: Any) -> None:
        self.data = data


class _FakeCloudApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def _call(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((path, dict(payload)))
        return {"code": 0, "result": "ok"}


@pytest.mark.asyncio
async def test_ir_remote_learn_send_lan_delete_and_cloud_fallback(hass, harness):
    from homeassistant.exceptions import HomeAssistantError

    ir_dev = DeviceInfo(
        did="5501",
        model="chuangmi.remote.v2",
        name="Living IR Hub",
        ip="192.0.2.55",
        token="00112233445566778899aabbccddeeff",
        protocol="wifi",
    )
    mem_store = _MemIrStore()
    hass.data.setdefault("unihome", {})["ir_store"] = mem_store

    harness.add(TransportKind.MIIO_LAN, [ir_dev])
    entry = await harness.setup(options={"transports": {"miio_lan": {"enabled": True}}})
    ents = harness.entities(entry)
    assert "5501_ir_remote" in ents
    remote: UniHomeRemote = ents["5501_ir_remote"]
    remote._poll_interval = 0.01

    # Mock miio_lan transport request() to handle ir_learn, ir_read, ir_play
    miio = harness.transports[TransportKind.MIIO_LAN]
    lan_calls: list[tuple[str, str, Any]] = []
    read_attempt = 0

    async def fake_lan_request(did: str, method: str, params: Any = None) -> Any:
        nonlocal read_attempt
        lan_calls.append((did, method, params))
        if method == "miIO.ir_learn":
            return ["ok"]
        if method == "miIO.ir_read":
            read_attempt += 1
            if read_attempt < 2:
                return {"code": ""}  # still waiting
            return {"code": "FE01AB22CD33", "freq": 38000}
        if method == "miIO.ir_play":
            return ["ok"]
        raise AssertionError(f"unexpected method {method}")

    miio.request = fake_lan_request  # type: ignore[method-assign]

    # Learn command -> polls until code captured -> saved to store
    await remote.async_learn_command(device="tv", command=["power"], timeout=1.0)
    assert any(m == "miIO.ir_learn" for _, m, _ in lan_calls)
    assert remote.extra_state_attributes == {"stored_devices": ["tv"], "stored_commands": 1}

    # Send stored command over local LAN with repeats
    lan_calls.clear()
    await remote.async_send_command(["power"], device="tv", num_repeats=2, delay_secs=0.0)
    assert len(lan_calls) == 2
    assert lan_calls[0] == ("5501", "miIO.ir_play", {"freq": 38000, "code": "FE01AB22CD33"})

    # Send raw: command directly
    lan_calls.clear()
    await remote.async_send_command(["raw:AABBCCDD"])
    assert lan_calls == [("5501", "miIO.ir_play", {"freq": 38400, "code": "AABBCCDD"})]

    # Local LAN failure falls back to Xiaomi cloud /home/rpc/5501
    async def failing_lan(did: str, method: str, params: Any = None) -> Any:
        raise TimeoutError("lan down")

    miio.request = failing_lan  # type: ignore[method-assign]
    cloud_api = _FakeCloudApi()
    entry.runtime_data.account.api = cloud_api
    await remote.async_send_command(["power"], device="tv")
    assert cloud_api.calls == [(
        "/home/rpc/5501",
        {"method": "miIO.ir_play", "params": {"freq": 38000, "code": "FE01AB22CD33"}},
    )]

    # Delete stored command -> sending it raises HomeAssistantError
    await remote.async_delete_command(["power"], device="tv")
    assert remote.extra_state_attributes == {"stored_devices": [], "stored_commands": 0}
    with pytest.raises(HomeAssistantError):
        await remote.async_send_command(["power"], device="tv")
