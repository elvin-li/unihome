"""P215: ECHONET dropped writes must not report success; cloud devices go
offline after the account session has been unavailable for a while."""

from __future__ import annotations

from typing import Any

from unihome.core.bus import AVAILABILITY, EventBus
from unihome.core.types import PropKey, PropValue
from unihome.platforms.panasonic import converter as PC
from unihome.platforms.panasonic.china_cloud import PanasonicChinaCredentials
from unihome.platforms.panasonic.transport import (
    SESSION_OFFLINE_GRACE_S,
    PanasonicChinaCloudTransport,
    PanasonicCloudDeviceConfig,
    PanasonicLanConfig,
    PanasonicLanTransport,
)

# --- (a) ECHONET writes -----------------------------------------------------


def _lan(eoj: tuple[int, int, int], model: str) -> tuple[PanasonicLanTransport, Any, list[list[tuple[int, bytes]]]]:
    tr = PanasonicLanTransport(
        EventBus(),
        PanasonicLanConfig(host="127.0.0.1", protocol="echonet", eoj=eoj, model=model, device_id="p215"),
    )
    dev = next(iter(tr._devices.values()))
    sent: list[list[tuple[int, bytes]]] = []

    async def _set(pairs: list[tuple[int, bytes]]) -> bool:
        sent.append(list(pairs))
        return True

    dev.meta["client"].set_properties = _set
    return tr, dev, sent


def _pv(dev: Any, siid: int, piid: int, value: Any) -> PropValue:
    return PropValue(PropKey(dev.info.did, siid, piid), value)


async def test_purifier_unknown_fan_level_returns_error_code() -> None:
    tr, dev, sent = _lan((0x01, 0x35, 0x01), PC.MODEL_PURIFIER_LAN)
    codes = await tr._write_props(dev, [_pv(dev, 2, 2, "turbo-x")])
    assert sent == []
    assert codes[(2, 2)] not in (0, None)


async def test_water_heater_unknown_mode_returns_error_code() -> None:
    tr, dev, sent = _lan((0x02, 0x72, 0x01), PC.MODEL_WATER_HEATER_LAN)
    codes = await tr._write_props(dev, [_pv(dev, 2, 4, "bogus")])
    assert sent == []
    assert codes[(2, 4)] not in (0, None)


async def test_mixed_write_flags_only_dropped_item() -> None:
    tr, dev, sent = _lan((0x01, 0x35, 0x01), PC.MODEL_PURIFIER_LAN)
    codes = await tr._write_props(dev, [_pv(dev, 2, 1, True), _pv(dev, 2, 2, "turbo-x")])
    assert sent == [[(0x80, b"\x30")]]
    assert codes[(2, 1)] == 0
    assert codes[(2, 2)] not in (0, None)


async def test_unmapped_prop_alone_returns_error_code() -> None:
    tr, dev, sent = _lan((0x01, 0x35, 0x01), PC.MODEL_PURIFIER_LAN)
    codes = await tr._write_props(dev, [_pv(dev, 9, 9, 1)])
    assert sent == []
    assert codes[(9, 9)] not in (0, None)


async def test_unmapped_prop_next_to_sent_prop_returns_error_code() -> None:
    tr, dev, sent = _lan((0x01, 0x35, 0x01), PC.MODEL_PURIFIER_LAN)
    codes = await tr._write_props(dev, [_pv(dev, 2, 1, True), _pv(dev, 9, 9, 1)])
    assert sent == [[(0x80, b"\x30")]]
    assert codes[(2, 1)] == 0
    assert codes[(9, 9)] not in (0, None)


async def test_supported_write_still_succeeds() -> None:
    tr, dev, sent = _lan((0x01, 0x35, 0x01), PC.MODEL_PURIFIER_LAN)
    codes = await tr._write_props(dev, [_pv(dev, 2, 1, False), _pv(dev, 2, 2, "3")])
    assert sent and dict(sent[0]) == {0x80: b"\x31", 0xA0: b"\x33"}
    assert codes == {(2, 1): 0, (2, 2): 0}


async def test_set_props_rolls_back_dropped_item() -> None:
    tr, dev, sent = _lan((0x02, 0x72, 0x01), PC.MODEL_WATER_HEATER_LAN)
    tr._started = True
    out = await tr.set_props([_pv(dev, 2, 4, "bogus")])
    assert sent == []
    assert all(pv.code for pv in out)


# --- (b) cloud session unavailable ----------------------------------------

DEV = "AA_0900_01"


class _Sess:
    def __init__(self) -> None:
        self.creds = PanasonicChinaCredentials(device_tokens={DEV: "t1"})

    async def async_fetch_device_status(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
        return {"runStatus": 49, "runMode": 66, "setTemperature": 50, "windSet": 65}


def _cloud(provider_result: list[Any]) -> tuple[PanasonicChinaCloudTransport, list[float], list[Any], str]:
    bus = EventBus()
    avail: list[Any] = []
    bus.subscribe(AVAILABILITY, lambda ev: avail.append(ev))
    sess = _Sess()

    async def _provider() -> Any:
        res = provider_result[0]
        if isinstance(res, Exception):
            raise res
        return None if res is None else (sess, sess.creds.device_tokens)

    tr = PanasonicChinaCloudTransport(
        bus,
        [PanasonicCloudDeviceConfig(device_id=DEV, subtype="AC_SPLIT_0900", model=PC.MODEL_AC_CLOUD)],
        session_provider=_provider,
    )
    now = [1000.0]
    tr._clock = lambda: now[0]
    return tr, now, avail, PC.make_did(DEV)


async def _assert_goes_offline_after_grace(failure: Any) -> None:
    state: list[Any] = ["ok"]
    tr, now, avail, did = _cloud(state)
    await tr.poll_once()
    assert tr._devs[did].online is True

    state[0] = failure
    await tr.poll_once()
    assert tr._devs[did].online is True  # first failure: keep state
    now[0] += SESSION_OFFLINE_GRACE_S / 2
    await tr.poll_once()
    assert tr._devs[did].online is True
    now[0] += SESSION_OFFLINE_GRACE_S
    await tr.poll_once()
    assert tr._devs[did].online is False
    assert avail[-1][1] is False
    assert tr.health.connected is False

    # Session recovers: device comes back and the grace timer resets.
    state[0] = "ok"
    await tr.poll_once()
    assert tr._devs[did].online is True
    state[0] = failure
    now[0] += 1.0
    await tr.poll_once()
    assert tr._devs[did].online is True


async def test_cloud_offline_after_session_none_for_grace() -> None:
    await _assert_goes_offline_after_grace(None)


async def test_cloud_offline_after_session_raises_for_grace() -> None:
    await _assert_goes_offline_after_grace(RuntimeError("token expired"))
