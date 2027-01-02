"""Offline tests verifying xiaomihub defaults to Link-only (UDS/TCP) with MQTT fallback off."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.stack import Providers, Stack, StackParts, normalize_options
from unihome.transports.xiaomihub.config import XhubConfig
from unihome.transports.xiaomihub.link.config import LinkConfig
from unihome.transports.xiaomihub.link.transport import LinkedXiaomiHubTransport


def test_link_config_defaults_disable_mqtt_fallback() -> None:
    cfg = LinkConfig()
    assert cfg.enabled is True
    assert cfg.mqtt_fallback is False
    assert cfg.follow_mqtt_host is False

    opt_in = LinkConfig.from_dict({"link_mqtt_fallback": True}, auto_discover=False)
    assert opt_in.mqtt_fallback is True


@pytest.mark.asyncio
async def test_linked_transport_never_spawns_mqtt_fallback_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = EventBus()
    tr = LinkedXiaomiHubTransport(
        bus,
        XhubConfig(enabled=True),
        LinkConfig(enabled=True, first_wait_s=0.02, reconnect_min_s=0.05, reconnect_max_s=0.1),
    )
    monkeypatch.setattr(LinkedXiaomiHubTransport, "_connect_link", AsyncMock(return_value=None))

    await tr.start()
    try:
        await asyncio.sleep(0.04)
        assert tr._mqtt_fallback_enabled() is False
        assert tr._fallback is None
        assert tr._fb_task is None
        assert tr._ibus is None
        assert tr.status()["mqtt"] is None

        tr._link_lost()
        assert tr._active is None
        assert tr._fallback is None
        assert tr._fb_task is None

        # Outer bus DEVICES broadcast must not raise when _ibus is lazily uninitialized (None)
        from unihome.core import bus as busmod
        from unihome.core.types import DeviceInfo

        bus.publish(busmod.DEVICES, (TransportKind.CLOUD_HTTP, [DeviceInfo(did="999001", model="m")]))
        assert "999001" in tr._known_dids
        assert tr._ibus is None
    finally:
        await tr.stop()


def test_linked_transport_allows_explicit_mqtt_fallback_opt_in() -> None:
    bus = EventBus()
    opt_in = LinkedXiaomiHubTransport(bus, XhubConfig(), LinkConfig(enabled=True, mqtt_fallback=True))
    assert opt_in._mqtt_fallback_enabled() is True

    link_off = LinkedXiaomiHubTransport(bus, XhubConfig(), LinkConfig(enabled=False))
    assert link_off._mqtt_fallback_enabled() is True


@pytest.mark.asyncio
async def test_stack_detect_xiaomihub_prefers_link_and_skips_mqtt_by_default() -> None:
    probed: list[tuple[str, int]] = []

    async def fake_probe(host: str, port: int, _timeout: float) -> bool:
        probed.append((host, port))
        return port == 1883

    opts, _ = normalize_options({"xiaomihub": {"host": "127.0.0.1", "port": 1883}})
    stack = Stack(
        options=opts,
        bus=EventBus(),
        providers=Providers(probe=fake_probe, socket_present=lambda _p: False),
        parts=StackParts(),
    )
    ok, reason, _extra, _devs = await stack._detect(TransportKind.XIAOMIHUB)
    assert ok is False
    assert "no xiaomihub link listening" in reason
    assert ("127.0.0.1", 18089) in probed
    assert ("127.0.0.1", 1883) not in probed

    probed.clear()
    stack_uds = Stack(
        options=opts,
        bus=EventBus(),
        providers=Providers(
            probe=fake_probe,
            socket_present=lambda p: p == "/tmp/xiaomihub/link.sock",
        ),
        parts=StackParts(),
    )
    ok_uds, reason_uds, _extra_uds, _devs_uds = await stack_uds._detect(TransportKind.XIAOMIHUB)
    assert ok_uds is True
    assert "link socket /tmp/xiaomihub/link.sock" in reason_uds
    assert probed == []

    probed.clear()
    opts_mqtt, _ = normalize_options(
        {
            "xiaomihub": {"host": "127.0.0.1", "port": 1883},
            "transports": {
                "xiaomihub": {"enabled": None, "options": {"link_mqtt_fallback": True}},
            },
        }
    )
    stack_mqtt = Stack(
        options=opts_mqtt,
        bus=EventBus(),
        providers=Providers(probe=fake_probe, socket_present=lambda _p: False),
        parts=StackParts(),
    )
    ok_mqtt, reason_mqtt, _extra_mqtt, _devs_mqtt = await stack_mqtt._detect(TransportKind.XIAOMIHUB)
    assert ok_mqtt is True
    assert "MQTT port open" in reason_mqtt
    assert ("127.0.0.1", 1883) in probed
