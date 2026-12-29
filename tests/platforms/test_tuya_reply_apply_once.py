"""Regression: a Tuya dp_query/set_dps reply is applied once, not twice (F17)."""
from __future__ import annotations

from typing import Any

from unihome.core.bus import PROP, EventBus
from unihome.core.spec import SpecLoader
from unihome.core.types import PropKey, PropValue
from unihome.platforms.tuya import MODEL_SWITCH, TuyaDeviceConfig, TuyaTransport

TEST_LOCAL_KEY = "0123456789abcdef"  # 16-byte fake test key
DID = "tuya:sw001"
ON = (2, 1)


class _StubClient:
    """Mimics TuyaLanClient: the read loop's on_dps fires before the awaiter resumes."""

    def __init__(self, tr: TuyaTransport, cfg: TuyaDeviceConfig) -> None:
        self.tr = tr
        self.cfg = cfg
        self.connected = True
        self.reply: dict[str, Any] = {}
        self.push_after: dict[str, Any] = {}

    def _deliver(self) -> dict[str, Any]:
        dev = self.tr._devices[DID]
        if self.reply:
            self.tr._on_client_dps(dev, dict(self.reply), False)
        if self.push_after:
            self.tr._on_client_dps(dev, dict(self.push_after), True)
        return dict(self.reply)

    async def set_dps(self, dps: dict[str, Any]) -> dict[str, Any]:
        return self._deliver()

    async def dp_query(self) -> dict[str, Any]:
        return self._deliver()

    async def wait_ready(self, _timeout: float) -> bool:
        return True


def _make() -> tuple[TuyaTransport, _StubClient, list[PropValue], list[int]]:
    bus = EventBus()
    cfg = TuyaDeviceConfig(
        host="127.0.0.1",
        device_id="sw001",
        local_key=TEST_LOCAL_KEY,
        port=0,
        version="3.3",
        model=MODEL_SWITCH,
        heartbeat_interval=0.0,
    )
    tr = TuyaTransport(bus, [cfg], spec_loader=SpecLoader(fetcher=None))
    stub = _StubClient(tr, cfg)
    tr._clients[DID] = stub  # type: ignore[assignment]
    props: list[PropValue] = []
    bus.subscribe(PROP, props.append)
    applied: list[int] = []
    orig = tr._apply_dps

    def _spy(dev: Any, dps: Any) -> None:
        applied.append(len(dps))
        orig(dev, dps)

    tr._apply_dps = _spy  # type: ignore[method-assign]
    return tr, stub, props, applied


def _on_events(props: list[PropValue]) -> list[Any]:
    return [p.value for p in props if (p.key.siid, p.key.piid) == ON]


async def test_set_dps_reply_publishes_prop_once() -> None:
    tr, stub, props, applied = _make()
    dev = tr._devices[DID]
    stub.reply = {"1": True}
    await tr._write_props(dev, [PropValue(PropKey(DID, *ON), True)])
    assert applied == [1]
    assert _on_events(props) == [True]
    assert dev.values[ON] is True


async def test_set_dps_reply_not_reapplied_over_newer_push() -> None:
    tr, stub, props, applied = _make()
    dev = tr._devices[DID]
    stub.reply = {"1": True}
    stub.push_after = {"1": False}
    await tr._write_props(dev, [PropValue(PropKey(DID, *ON), True)])
    assert _on_events(props) == [True, False]
    assert dev.values[ON] is False


async def test_dp_query_reply_applied_once_and_empty_reply_marks_online() -> None:
    tr, stub, props, applied = _make()
    dev = tr._devices[DID]
    stub.reply = {"1": True}
    await tr._poll_device(dev)
    assert applied == [1]
    assert _on_events(props) == [True]

    stub.reply = {}
    dev.online = None
    await tr._poll_device(dev)
    assert dev.online is True
