from __future__ import annotations

import asyncio
from typing import Any

from unihome.core.bus import PROP, EventBus
from unihome.core.types import PropKey, PropValue
from unihome.platforms.panasonic import china_protocols as CP
from unihome.platforms.panasonic import converter as PC
from unihome.platforms.panasonic.china_cloud import PanasonicChinaCredentials
from unihome.platforms.panasonic.transport import (
    COMMAND_CONFIRM_WINDOW_S,
    PanasonicChinaCloudTransport,
    PanasonicCloudDeviceConfig,
)

DEV = "AA_0900_01"


class _LaggingSess:
    def __init__(self) -> None:
        self.creds = PanasonicChinaCredentials(device_tokens={DEV: "t1"})
        self.state: dict[str, Any] = {"runStatus": 49, "runMode": 66, "setTemperature": 50, "windSet": 65}
        self.sent: list[dict[str, Any]] = []
        self.gate: asyncio.Event | None = None
        self.fetch_started = asyncio.Event()

    async def async_fetch_device_status(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
        snap = dict(self.state)
        self.fetch_started.set()
        if self.gate is not None:
            await self.gate.wait()
        return snap

    async def async_send_device_command(
        self, did: str, _tok: str, proto: Any, changes: dict[str, Any], **kw: Any
    ) -> dict[str, Any]:
        req, applied = CP.build_control_request(
            proto, usr_id="u", device_id=did, token="t", changes=changes,
            current_state=kw.get("current_state"), command_cache=kw.get("command_cache"),
        )
        self.sent.append(req)
        return applied


def _make() -> tuple[PanasonicChinaCloudTransport, _LaggingSess, list[float], list[PropValue], str]:
    bus = EventBus()
    props: list[PropValue] = []
    bus.subscribe(PROP, lambda ev: props.append(ev))
    sess = _LaggingSess()
    tr = PanasonicChinaCloudTransport(
        bus,
        [PanasonicCloudDeviceConfig(device_id=DEV, subtype="AC_SPLIT_0900", model=PC.MODEL_AC_CLOUD)],
        session=sess,  # type: ignore[arg-type]
    )
    now = [1000.0]
    tr._clock = lambda: now[0]
    return tr, sess, now, props, PC.make_did(DEV)


async def test_stale_poll_inside_window_keeps_commanded_power() -> None:
    tr, sess, now, props, did = _make()
    await tr.poll_once()
    assert (await tr.get_props([PropKey(did, 2, 1)]))[0].value is False

    await tr.set_props([PropValue(PropKey(did, 2, 1), True)])
    props.clear()
    # Cloud still reports the old "off" a few seconds later.
    now[0] += 5.0
    await tr.poll_once()
    assert (await tr.get_props([PropKey(did, 2, 1)]))[0].value is True
    assert not [p for p in props if (p.key.siid, p.key.piid) == (2, 1)]

    now[0] += 5.0
    await tr.set_props([PropValue(PropKey(did, 2, 3), 23.0)])
    assert sess.sent[-1]["params"]["runStatus"] == 48


async def test_poll_after_window_wins() -> None:
    tr, sess, now, props, did = _make()
    await tr.poll_once()
    await tr.set_props([PropValue(PropKey(did, 2, 1), True)])
    props.clear()

    now[0] += COMMAND_CONFIRM_WINDOW_S + 1.0
    await tr.poll_once()
    assert (await tr.get_props([PropKey(did, 2, 1)]))[0].value is False
    assert any((p.key.siid, p.key.piid) == (2, 1) and p.value is False for p in props)
    assert tr._devs[did].command_cache == {}

    await tr.set_props([PropValue(PropKey(did, 2, 3), 23.0)])
    assert sess.sent[-1]["params"]["runStatus"] == 49


async def test_confirming_poll_clears_cache_then_external_change_wins() -> None:
    tr, sess, now, _props, did = _make()
    await tr.poll_once()
    await tr.set_props([PropValue(PropKey(did, 2, 1), True)])
    sess.state["runStatus"] = 48
    now[0] += 3.0
    await tr.poll_once()
    assert tr._devs[did].command_cache == {}
    # Remote turns it off right after: no pending entry, so polled value applies.
    sess.state["runStatus"] = 49
    now[0] += 3.0
    await tr.poll_once()
    assert (await tr.get_props([PropKey(did, 2, 1)]))[0].value is False


async def test_inflight_fetch_landing_after_command_is_ignored() -> None:
    tr, sess, now, props, did = _make()
    await tr.poll_once()
    sess.gate = asyncio.Event()
    sess.fetch_started.clear()
    poll = asyncio.create_task(tr.poll_once())
    await sess.fetch_started.wait()  # fetch snapshot (off) taken before the command
    await tr.set_props([PropValue(PropKey(did, 2, 1), True)])
    props.clear()
    now[0] += 1.0
    sess.gate.set()
    await poll
    assert (await tr.get_props([PropKey(did, 2, 1)]))[0].value is True
    assert not [p for p in props if (p.key.siid, p.key.piid) == (2, 1)]
    assert tr._devs[did].raw_state["runStatus"] == 48
