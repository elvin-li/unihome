"""Regression tests for v0.1.38 (Hassbian #133: never block event loop opening product_names.json.gz)."""
from __future__ import annotations

import asyncio
import gzip
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.core import filters as flt  # noqa: E402
from custom_components.unihome.runtime import UniHomeRuntime, _trim_all_caches  # noqa: E402
from tests.ha.conftest import hass  # noqa: E402, F401
from unihome.core.customizes.catalog import clear_market_index_cache  # noqa: E402
from unihome.core.customizes.product_names import (  # noqa: E402
    clear_product_names_cache,
    is_product_names_cached,
    load_product_names,
)
from unihome.core.customizes.store import clear_shipped_cache  # noqa: E402
from unihome.core.types import DeviceInfo  # noqa: E402


@pytest.mark.asyncio
async def test_trim_all_caches_preserves_product_names_and_never_opens_on_event_loop(hass, monkeypatch) -> None:
    """After startup preload + _trim_all_caches, ws_devices/ws_filters never re-open gzip on loop."""
    load_product_names()
    assert is_product_names_cached()

    _trim_all_caches(SimpleNamespace(trim_caches=clear_market_index_cache))
    clear_market_index_cache()
    clear_shipped_cache()
    assert is_product_names_cached()

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("blocking gzip.open called on event loop after _trim_all_caches!")

    monkeypatch.setattr(gzip, "open", _boom)

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = hass
    rt._product_names = {}
    rt._tasks = set()

    assert "BE6500" in rt.product_name("xiaomi.router.rd08")
    mapped = rt.model_names_map(["xiaomi.router.rd08", "zhonghong.vrf.indoor"])
    assert "BE6500" in mapped["xiaomi.router.rd08"]
    assert mapped["zhonghong.vrf.indoor"] == "中弘中央空调内机"

    ch = flt.choices(
        [DeviceInfo(did="1", model="xiaomi.router.rd08", name="客厅路由", protocol="wifi")],
        model_names=mapped,
    )
    assert "BE6500" in ch["model_names"]["xiaomi.router.rd08"]


@pytest.mark.asyncio
async def test_cold_cache_on_event_loop_offloads_to_executor_without_blocking(hass, monkeypatch) -> None:
    """Even if cache is cleared manually, calling product_name on event loop never opens files on loop thread."""
    clear_product_names_cache()
    assert not is_product_names_cached()

    loop_tid = threading.get_ident()
    orig_open = gzip.open
    open_threads: list[int] = []

    def _guarded_open(*args: Any, **kwargs: Any) -> Any:
        tid = threading.get_ident()
        open_threads.append(tid)
        if tid == loop_tid:
            raise AssertionError("blocking gzip.open called on event loop thread!")
        return orig_open(*args, **kwargs)

    monkeypatch.setattr(gzip, "open", _guarded_open)

    async def _executor_job(fn: Any, *args: Any) -> Any:
        return await asyncio.to_thread(fn, *args)

    hass.async_add_executor_job = _executor_job

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = hass
    rt._product_names = {}
    rt._tasks = set()

    # Sync call on cold cache must NOT touch gzip.open on event loop; schedules executor preload
    assert rt.product_name("zhonghong.vrf.indoor") == "中弘中央空调内机"
    assert rt.product_name("xiaomi.router.rd08") == ""
    assert rt._product_names_preload_task is not None

    await rt._product_names_preload_task
    assert is_product_names_cached()
    assert open_threads and all(tid != loop_tid for tid in open_threads)
    assert "BE6500" in rt.product_name("xiaomi.router.rd08")
