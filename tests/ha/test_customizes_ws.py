"""Tests for runtime customizes WebSocket handlers and device payload groups."""

from __future__ import annotations

import pytest

from tests.ha.conftest import light_info
from unihome.core.customizes.store import get_user_customizes, set_user_customizes
from unihome.core.types import TransportKind


@pytest.fixture
async def loaded(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info(extra={"room": "Study"})])
    harness.probe_open.add(("127.0.0.1", 1883))
    try:
        return await harness.setup()
    finally:
        set_user_customizes({})


async def test_device_payload_includes_category_and_entity_groups(hass, loaded, ws) -> None:
    _, _, res = await ws("unihome/devices")
    assert res["devices"]
    dev = res["devices"][0]
    assert dev["category"] == "light"
    assert isinstance(dev["entity_groups"], dict)
    assert dev["entity_groups"]["control"] >= 1


async def test_customizes_get_and_set_roundtrip(hass, loaded, ws) -> None:
    _, _, got = await ws("unihome/customizes_get")
    assert got["shipped"]["model_count"] > 0
    assert got["market"]["model_count"] > 10000
    assert got["loaded_models"]
    model = got["loaded_models"][0]["model"]
    assert got["loaded_models"][0]["spec_url"].startswith("https://home.miot-spec.com/spec/")

    _, _, found = await ws("unihome/customizes_search", query="yeelink.light", limit=10)
    assert found["market_count"] > 10000
    assert found["total"] >= len(found["items"]) > 0
    first = found["items"][0]
    assert first["urn"].startswith("urn:miot-spec-v2:")
    assert first["category"] == "light"
    assert first["spec_url"].startswith("https://home.miot-spec.com/spec/")

    _, _, res = await ws(
        "unihome/customizes_set",
        customizes={model: {"sensor_properties": ["temperature"]}},
    )
    assert res["ok"] is True
    assert model in get_user_customizes()
    assert model in loaded.options.get("customizes", {})

    _, _, err = await ws("unihome/customizes_set", customizes={model: "not-a-dict"})
    assert err[0] == "invalid_settings"
