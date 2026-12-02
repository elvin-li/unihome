"""Tests for bundled market MIoT catalog loading and search ranking."""
from __future__ import annotations

import time
from unittest.mock import patch

from unihome.core.customizes.catalog import (
    _market_search_rows,
    bundled_model_urn,
    clear_market_index_cache,
    load_market_index,
    market_catalog_summary,
    search_market_models,
)


def test_market_index_load_summary_urn_and_clear_cache() -> None:
    clear_market_index_cache()
    assert load_market_index.cache_info().currsize == 0
    assert _market_search_rows.cache_info().currsize == 0

    models, meta = load_market_index()
    assert len(models) > 10000
    assert isinstance(meta, dict)
    assert load_market_index.cache_info().currsize == 1

    sample_model, sample_urn = next(iter(models.items()))
    assert bundled_model_urn(sample_model) == sample_urn
    assert bundled_model_urn("") is None
    assert bundled_model_urn("nonexistent.device.xyz123") is None

    summary = market_catalog_summary()
    assert summary["model_count"] == len(models)
    assert isinstance(summary["meta"], dict)

    _market_search_rows()
    assert _market_search_rows.cache_info().currsize == 1

    clear_market_index_cache()
    assert load_market_index.cache_info().currsize == 0
    assert _market_search_rows.cache_info().currsize == 0


def test_search_market_models_ranking_order() -> None:
    fake_models = {
        "acme.light.alpha": "urn:miot-spec-v2:device:light:0000A001:acme-alpha:1",
        "acme.light.beta": "urn:miot-spec-v2:device:light:0000A001:acme-beta:1",
        "acme.light.gamma": "urn:miot-spec-v2:device:light:0000A001:acme-gamma:1",
        "acme.light": "urn:miot-spec-v2:device:light:0000A001:acme-base:1",
        "other.acme.light": "urn:miot-spec-v2:device:light:0000A001:other-acme:1",
        "other.acme.shipped": "urn:miot-spec-v2:device:light:0000A001:other-shipped:1",
        "other.acme.user": "urn:miot-spec-v2:device:light:0000A001:other-user:1",
        "other.acme.loaded": "urn:miot-spec-v2:device:light:0000A001:other-loaded:1",
    }
    clear_market_index_cache()
    with patch(
        "unihome.core.customizes.catalog.load_market_index",
        return_value=(fake_models, {"source": "test"}),
    ):
        _market_search_rows.cache_clear()
        res = search_market_models(
            "acme.light",
            limit=20,
            shipped_models=["acme.light.gamma", "other.acme.shipped"],
            user_models=["acme.light.beta", "other.acme.user"],
            loaded={"acme.light.alpha": {"count": 2, "name": "Desk Lamp"}},
        )
        ordered = [item["model"] for item in res["items"]]
        # Exact match first, then prefix matches (loaded > user > shipped), then remaining matches
        assert ordered == [
            "acme.light",
            "acme.light.alpha",
            "acme.light.beta",
            "acme.light.gamma",
            "other.acme.light",
        ]

        # Equal prefix ("other.acme"): loaded > user > shipped > alpha
        res_all = search_market_models(
            "other.acme",
            limit=20,
            shipped_models=["other.acme.shipped"],
            user_models=["other.acme.user"],
            loaded={"other.acme.loaded": {"count": 1, "name": "Hallway"}},
        )
        ordered_all = [item["model"] for item in res_all["items"]]
        assert ordered_all == [
            "other.acme.loaded",
            "other.acme.user",
            "other.acme.shipped",
            "other.acme.light",
        ]
    clear_market_index_cache()


def test_search_market_models_multi_token_and_non_miot_extras() -> None:
    fake_models = {
        "yeelink.light.color1": "urn:miot-spec-v2:device:light:0000A001:yeelink-color1:1",
        "yeelink.switch.sw1": "urn:miot-spec-v2:device:switch:0000A003:yeelink-sw1:1",
    }
    clear_market_index_cache()
    with patch(
        "unihome.core.customizes.catalog.load_market_index",
        return_value=(fake_models, {}),
    ):
        _market_search_rows.cache_clear()
        # Multi-token across model + category + loaded name
        res = search_market_models(
            "yeelink light bedroom",
            loaded={"yeelink.light.color1": {"count": 1, "name": "Bedroom Bulb"}},
        )
        assert res["total"] == 1
        assert res["items"][0]["model"] == "yeelink.light.color1"
        assert res["items"][0]["category"] == "light"
        assert res["items"][0]["name"] == "Bedroom Bulb"

        # Non-MIoT-spec shipped & loaded models appear cleanly
        res_extra = search_market_models(
            "custom",
            shipped_models=["custom.ir.remote"],
            loaded={"custom.ble.sensor": {"count": 3, "name": "Balcony Sensor"}},
        )
        assert res_extra["total"] == 2
        by_model = {item["model"]: item for item in res_extra["items"]}
        assert by_model["custom.ble.sensor"]["urn"] == ""
        assert by_model["custom.ble.sensor"]["category"] == ""
        assert by_model["custom.ble.sensor"]["count"] == 3
        assert by_model["custom.ble.sensor"]["spec_url"] == "https://home.miot-spec.com/spec/custom.ble.sensor"
        assert by_model["custom.ir.remote"]["has_shipped"] is True
        assert by_model["custom.ir.remote"]["urn"] == ""
    clear_market_index_cache()


def test_search_market_models_empty_query_pagination_and_timing() -> None:
    clear_market_index_cache()
    _market_search_rows()

    t0 = time.perf_counter()
    res_empty = search_market_models("", limit=60)
    dt_empty_ms = (time.perf_counter() - t0) * 1000

    t1 = time.perf_counter()
    res_yeelink = search_market_models("yeelink", limit=60)
    dt_yeelink_ms = (time.perf_counter() - t1) * 1000

    print(f"warm search('', limit=60): {dt_empty_ms:.2f} ms (total={res_empty['total']})")
    print(f"warm search('yeelink', limit=60): {dt_yeelink_ms:.2f} ms (total={res_yeelink['total']})")

    assert res_empty["query"] == ""
    assert res_empty["limit"] == 60
    assert res_empty["total"] == res_empty["market_count"]
    assert len(res_empty["items"]) == 60

    # Limit clamping
    assert search_market_models("", limit=0)["limit"] == 1
    assert len(search_market_models("", limit=500)["items"]) == 200

    assert res_yeelink["total"] > 60
    assert len(res_yeelink["items"]) == 60
    assert dt_empty_ms < 50.0
    assert dt_yeelink_ms < 50.0
