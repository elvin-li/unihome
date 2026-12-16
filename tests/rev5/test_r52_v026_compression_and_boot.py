"""Regression tests for UniHome v0.2.6: #86 boot race, bath-heater fallback, catalog compacting, and memory trim."""
from __future__ import annotations

import asyncio
import gzip
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from homeassistant.components.climate import HVACMode

from custom_components.unihome import runtime as rt_mod
from custom_components.unihome.climate import UniHomeClimate
from unihome.core.customizes import catalog, miio2miot, spec_patch, store
from unihome.core.entities import EntityDesc, Platform, PropRef
from unihome.core.spec import parse_spec
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
from unihome.transports.gateway_root.converters import catalog as xg3_catalog

_ROOT = Path(__file__).resolve().parents[2]


class _FakeRt:
    def __init__(self, spec, info: DeviceInfo, values: dict[tuple[int, int], object]) -> None:
        self.did = info.did
        self.values = dict(values)
        self.hub = SimpleNamespace(
            spec_for=lambda _d: spec,
            device=lambda _d: info,
        )

    def subscribe(self, _did, _cb):
        return lambda: None

    def value(self, _did, siid: int, piid: int):
        return self.values.get((siid, piid))

    def value_list(self, _did, siid: int, piid: int):
        spec = self.hub.spec_for(_did)
        p = spec.prop(siid, piid)
        return [(item.value, item.description) for item in p.value_list]

    def device_info(self, info: DeviceInfo):
        return {"identifiers": {("unihome", info.did)}, "name": info.name}

    def available(self, _did: str) -> bool:
        return True


def test_issue_86_bhf_light_v13_unmapped_mode_does_not_fabricate_active_hvac_mode() -> None:
    """yeelink.bhf_light.v13 (has OFF=Idle, no `on` prop) must return None on None or unmapped mode=5 (Other)."""
    spec = parse_spec(
        {
            "type": "urn:miot-spec-v2:device:bath-heater:0000A028:yeelink-v13:1",
            "description": "Bath Heater",
            "services": [
                {
                    "iid": 3,
                    "type": "urn:miot-spec-v2:service:ptc-bath-heater:0000783B:yeelink-v13:1",
                    "description": "PTC Bath Heater",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:mode:00000008:yeelink-v13:1",
                            "description": "Mode",
                            "format": "uint8",
                            "access": ["read", "write", "notify"],
                            "value-list": [
                                {"value": 0, "description": "Idle"},
                                {"value": 1, "description": "Dry"},
                                {"value": 4, "description": "Quick Heat"},
                                {"value": 5, "description": "Other"},
                            ],
                        }
                    ],
                }
            ],
        }
    )
    info = DeviceInfo(did="bhf13", model="yeelink.bhf_light.v13", name="Bath Heater Pro")
    desc = EntityDesc(
        platform=Platform.CLIMATE,
        key="climate_3",
        name="PTC Bath Heater",
        siid=3,
        primary=True,
        props={"mode": PropRef(3, 1)},
    )
    rt = _FakeRt(spec, info, {})
    ent = UniHomeClimate(rt, info, desc)

    assert ent.hvac_mode is None
    rt.values[(3, 1)] = 5  # Other (unmapped)
    assert ent.hvac_mode is None
    rt.values[(3, 1)] = 0  # Idle -> OFF
    assert ent.hvac_mode == HVACMode.OFF
    rt.values[(3, 1)] = 1  # Dry -> DRY
    assert ent.hvac_mode == HVACMode.DRY
    rt.values[(3, 1)] = 4  # Quick Heat -> HEAT
    assert ent.hvac_mode == HVACMode.HEAT


@pytest.mark.asyncio
async def test_issue_86_initial_refresh_waits_briefly_for_pending_local_boot_and_skips_cloud_only() -> None:
    """_initial_refresh wakes as soon as local transport comes online, while cloud-only devices have 0ms wait."""
    loop = asyncio.get_running_loop()
    rt = rt_mod.UniHomeRuntime.__new__(rt_mod.UniHomeRuntime)
    rt._stopped = False
    rt._started_at = time.monotonic()
    rt._local_ready_ev = None
    rt._init_sem = asyncio.Semaphore(4)
    rt._seeds_loaded = True
    rt._refreshed = set()
    rt._refreshing = set()
    rt._refresh_failed_at = {}
    rt._poll_backoff = {}
    rt.pending_pins = {}
    rt.excluded = set()
    rt._ent_listeners = {}
    rt._listeners = {}
    rt._panel_subs = []
    rt._tasks = set()
    rt.hass = SimpleNamespace(loop=loop, async_create_task=loop.create_task)
    rt.supervisor = SimpleNamespace(
        reads=SimpleNamespace(mark_read=lambda _d: None, has_only_cloud_state=lambda _d: False),
        wake=lambda: None,
    )

    dev_state = SimpleNamespace(online=None, last_seen=0.0)
    miio_tr = SimpleNamespace(
        kind=TransportKind.MIIO_LAN,
        _devs={"bhf13": dev_state},
        _children={},
        can_reach=lambda d: d == "bhf13" and dev_state.online is True,
    )
    cloud_tr = SimpleNamespace(kind=TransportKind.CLOUD_HTTP, can_reach=lambda _d: True)
    refresh_calls: list[str] = []

    async def fake_refresh(did: str):
        refresh_calls.append(did)
        return [PropValue(key=PropKey(did, 2, 1), value=False, code=0, source=TransportKind.MIIO_LAN)]

    rt.stack = SimpleNamespace(router=SimpleNamespace(transports=[miio_tr, cloud_tr]))
    rt.hub = SimpleNamespace(refresh=fake_refresh, spec_for=lambda _d: object())

    # Cloud-only device does not wait at all.
    t0 = time.monotonic()
    await rt._await_local_boot_ready("cloud_only_dev", timeout=1.0)
    assert (time.monotonic() - t0) < 0.05

    # Local miio device waits until _on_avail fires online=True.
    rt._refreshing.add("bhf13")
    task = asyncio.create_task(rt._initial_refresh("bhf13"))
    await asyncio.sleep(0.05)
    assert refresh_calls == []
    dev_state.online = True
    dev_state.last_seen = time.monotonic()
    rt._on_avail(("bhf13", True, TransportKind.MIIO_LAN))
    await asyncio.wait_for(task, timeout=1.0)
    assert refresh_calls == ["bhf13"]
    assert "bhf13" in rt._refreshed


def test_compact_market_catalog_and_gz_fallback_loaders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Compact grouped miot_models.json.gz and loaders handle .json.gz transparently."""
    gz_file = _ROOT / "unihome" / "core" / "customizes" / "data" / "miot_models.json.gz"
    assert gz_file.is_file() and gz_file.stat().st_size > 0
    catalog.clear_market_index_cache()
    models, meta = catalog.load_market_index()
    assert len(models) == int(meta["model_count"])
    assert models["yeelink.bhf_light.v13"].startswith("urn:miot-spec-v2:device:bath-heater:")

    # Synthetic .json.gz-only data dir verifies store, miio2miot, and spec_patch without plain .json.
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    cust_doc = json.loads((_ROOT / "unihome" / "core" / "customizes" / "data" / "miot_customizes.json").read_text("utf-8"))
    (data_dir / "miot_customizes.json.gz").write_bytes(gzip.compress(json.dumps(cust_doc).encode("utf-8")))
    m2m_doc = json.loads((_ROOT / "unihome" / "core" / "customizes" / "data" / "miio2miot.json").read_text("utf-8"))
    (data_dir / "miio2miot.json.gz").write_bytes(gzip.compress(json.dumps(m2m_doc).encode("utf-8")))
    sp_doc = json.loads((_ROOT / "unihome" / "core" / "customizes" / "data" / "spec_patches.json").read_text("utf-8"))
    (data_dir / "spec_patches.json.gz").write_bytes(gzip.compress(json.dumps(sp_doc).encode("utf-8")))

    monkeypatch.setattr(store, "DATA_FILE", data_dir / "miot_customizes.json")
    monkeypatch.setattr(miio2miot, "DATA", data_dir / "miio2miot.json")
    monkeypatch.setattr(spec_patch, "SHIPPED", data_dir / "spec_patches.json")
    store.clear_shipped_cache()
    miio2miot.clear_cache()

    assert "yl_bath_heater" in (store.load_customizes().model_options("yeelink.bhf_light.v13").get("exclude_miot_services") or ())
    assert miio2miot.for_model("zhimi.fan.v3") is not None
    assert spec_patch.load_patches().patches

    store.clear_shipped_cache()
    miio2miot.clear_cache()


def test_trim_all_caches_retains_event_loop_catalog_and_shipped_customizes() -> None:
    xg3_catalog.load()
    assert xg3_catalog.load.cache_info().currsize == 1
    store.set_user_customizes({"fake.model.v1": {"chunk_properties": 1}})
    layered = store.load_customizes()
    assert store._LAYERED is not None
    assert layered.model_options("fake.model.v1").get("chunk_properties") == 1
    rt_mod._trim_all_caches(SimpleNamespace(trim_caches=lambda: 0))
    assert xg3_catalog.load.cache_info().currsize == 1
    assert store._shipped.cache_info().currsize == 1
    assert store._LAYERED is not None
    store.set_user_customizes({})
    assert sys.version_info >= (3, 11)
