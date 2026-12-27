"""Bundled and on-demand Mi Home product names (``model -> human product name``)."""
from __future__ import annotations

import asyncio
import gzip
import json
import logging
import sys
import threading
import urllib.parse
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any

from unihome.core.spec_store import is_rodata_available

_LOG = logging.getLogger(__name__)

PRODUCT_NAMES_FILE = Path(__file__).with_name("data") / "product_names.json.gz"
_DEFAULT_PRODUCT_NAMES_FILE = PRODUCT_NAMES_FILE
_LOCK = threading.RLock()

BAIKE_URL_TEMPLATE = "https://home.mi.com/cgi-op/api/v1/baike/v2/product?model={model}"

BUILTIN_NAMES: dict[str, tuple[str, str]] = {
    "zhonghong.vrf.indoor": ("中弘中央空调内机", "Zhonghong VRF Indoor Unit"),
    "zhonghong.vrf.gateway": ("中弘中央空调网关", "Zhonghong VRF Gateway"),
    "sgcc.electricity.account": ("国家电网户号", "SGCC Electricity Account"),
    "csg.electricity.account": ("南方电网户号", "CSG Electricity Account"),
    "gree.ac.lan": ("格力空调（局域网直连）", "Gree Air Conditioner (LAN)"),
    "midea.ac.lan": ("美的空调（局域网直连）", "Midea Air Conditioner (LAN)"),
    "midea.cc.lan": ("美的中央空调线控器（直连）", "Midea VRF Wired Controller (LAN)"),
    "daikin.ac.lan": ("大金空调（局域网直连）", "Daikin Air Conditioner (LAN)"),
    "aux.ac.lan": ("奥克斯/博联空调（直连）", "AUX / Broadlink AC (LAN)"),
    "broadlink.plug.lan": ("博联智能插座（直连）", "Broadlink Smart Plug (LAN)"),
    "tuya.switch.lan": ("涂鸦智能开关/插座（直连）", "Tuya Local Switch / Plug"),
    "tuya.climate.lan": ("涂鸦空调/温控器（直连）", "Tuya Local Climate"),
    "tuya.cover.lan": ("涂鸦智能窗帘（直连）", "Tuya Local Cover"),
    "panasonic.ac.lan": ("松下空调（局域网直连）", "Panasonic Air Conditioner (LAN)"),
    "panasonic.dehumidifier.lan": ("松下除湿机（局域网直连）", "Panasonic Dehumidifier (LAN)"),
    "panasonic.purifier.lan": ("松下空气净化器（局域网直连）", "Panasonic Air Purifier (LAN)"),
    "panasonic.erv.lan": ("松下新风机（局域网直连）", "Panasonic ERV (LAN)"),
    "panasonic.humidifier.lan": ("松下加湿器（局域网直连）", "Panasonic Humidifier (LAN)"),
    "panasonic.water_heater.lan": ("松下 EcoCute 热泵热水器（直连）", "Panasonic EcoCute Water Heater (LAN)"),
    "panasonic.fridge.lan": ("松下冰箱（局域网直连）", "Panasonic Refrigerator (LAN)"),
    "panasonic.washer.lan": ("松下洗烘一体机（局域网直连）", "Panasonic Washer/Dryer (LAN)"),
    "panasonic.ac.cloud": ("松下空调（中国云端）", "Panasonic AC (China Cloud)"),
    "panasonic.erv.cloud": ("松下新风机（中国云端）", "Panasonic ERV (China Cloud)"),
    "panasonic.yuba.cloud": ("松下风暖浴霸（中国云端）", "Panasonic Bath Heater (China Cloud)"),
    "panasonic.purifier.cloud": ("松下空气净化器（中国云端）", "Panasonic Air Purifier (China Cloud)"),
    "panasonic.humidifier.cloud": ("松下加湿器（中国云端）", "Panasonic Humidifier (China Cloud)"),
    "panasonic.fridge.cloud": ("松下冰箱（中国云端）", "Panasonic Refrigerator (China Cloud)"),
    "panasonic.washer.cloud": ("松下洗衣机（中国云端）", "Panasonic Washer (China Cloud)"),
    "panasonic.dryer.cloud": ("松下烘护干衣机（中国云端）", "Panasonic Dryer (China Cloud)"),
    "panasonic.knob.cloud": ("松下智能投放旋钮（中国云端）", "Panasonic Smart Knob (China Cloud)"),
}

_SKIP_PREFIXES = (
    "zhonghong.",
    "sgcc.",
    "csg.",
    "haier.",
    "gree.",
    "midea.",
    "daikin.",
    "aux.",
    "broadlink.",
    "tuya.",
    "panasonic.",
    "esphome.",
    "fake.",
    "test.",
    "toy.",
    "miot.ble.",
    "xiaomi.pdid.",
)

_BUILTIN_ZH: Mapping[str, str] = MappingProxyType(
    {sys.intern(m): pair[0] for m, pair in BUILTIN_NAMES.items() if pair[0]}
)
_BUILTIN_EN: Mapping[str, str] = MappingProxyType(
    {sys.intern(m): pair[1] for m, pair in BUILTIN_NAMES.items() if pair[1]}
)


@lru_cache(maxsize=1)
def _load_product_names_cached() -> tuple[Mapping[str, str], Mapping[str, str]]:
    zh: dict[str, str] = dict(_BUILTIN_ZH)
    en: dict[str, str] = dict(_BUILTIN_EN)
    try:
        with gzip.open(PRODUCT_NAMES_FILE, "rb") as f:
            doc = json.load(f)
    except FileNotFoundError:
        return MappingProxyType(zh), MappingProxyType(en)
    except (OSError, ValueError) as exc:
        _LOG.warning("unreadable bundled product names %s: %s", PRODUCT_NAMES_FILE.name, type(exc).__name__)
        return MappingProxyType(zh), MappingProxyType(en)
    if not isinstance(doc, dict):
        return MappingProxyType(zh), MappingProxyType(en)
    is_v2 = doc.get("v") == 2

    def _fill(src: Any, dst: dict[str, str]) -> None:
        if not isinstance(src, dict):
            return
        if is_v2:
            for prefix, group in src.items():
                if not isinstance(prefix, str) or not isinstance(group, dict):
                    continue
                for sub, val in group.items():
                    if isinstance(sub, str) and isinstance(val, str):
                        sval = val.strip()
                        if sval:
                            model = sys.intern(f"{prefix}.{sub}" if prefix else sub)
                            dst[model] = sval
        else:
            for k, v in src.items():
                if isinstance(k, str) and isinstance(v, str):
                    sval = v.strip()
                    if sval:
                        dst[sys.intern(k)] = sval

    _fill(doc.get("zh"), zh)
    _fill(doc.get("en"), en)
    return MappingProxyType(zh), MappingProxyType(en)


def load_product_names(*, allow_io: bool = True) -> tuple[Mapping[str, str], Mapping[str, str]]:
    """Thread-safe cached loader returning ``(zh_map, en_map)``."""
    with _LOCK:
        if not allow_io and _load_product_names_cached.cache_info().currsize == 0:
            return _BUILTIN_ZH, _BUILTIN_EN
        return _load_product_names_cached()


def is_product_names_cached() -> bool:
    """Return True if the compressed bundled product-name table is already in RAM."""
    return _load_product_names_cached.cache_info().currsize > 0


load_product_names.cache_info = _load_product_names_cached.cache_info  # type: ignore[attr-defined]
load_product_names.cache_clear = _load_product_names_cached.cache_clear  # type: ignore[attr-defined]


def clear_product_names_cache() -> None:
    """Release the cached product-name tables."""
    with _LOCK:
        _load_product_names_cached.cache_clear()


def _use_rodata_product_names() -> bool:
    return (
        PRODUCT_NAMES_FILE == _DEFAULT_PRODUCT_NAMES_FILE
        and _load_product_names_cached.cache_info().currsize == 0
        and is_rodata_available()
    )


def _lookup_single_product_name(m: str, *, is_zh: bool, allow_io: bool) -> str:
    if _use_rodata_product_names():
        if is_zh:
            hit = _BUILTIN_ZH.get(m) or _BUILTIN_EN.get(m)
        else:
            hit = _BUILTIN_EN.get(m) or _BUILTIN_ZH.get(m)
        if hit:
            return hit
        from unihome.core.spec_store import get_spec_store

        pair = get_spec_store().product_name_pair(m)
        if pair is None:
            return ""
        zh_n, en_n = pair
        return (zh_n or en_n) if is_zh else (en_n or zh_n)
    zh_map, en_map = load_product_names(allow_io=allow_io)
    if is_zh:
        return zh_map.get(m) or en_map.get(m) or ""
    return en_map.get(m) or zh_map.get(m) or ""


def product_name(
    model: str | None,
    *,
    lang: str = "zh",
    extra: Mapping[str, str] | None = None,
    allow_io: bool = True,
) -> str:
    """Resolve human-readable product name for *model*, or ``""`` when unknown."""
    m = (model or "").strip()
    if not m:
        return ""
    if extra is not None:
        ev = extra.get(m)
        if isinstance(ev, str):
            ev_s = ev.strip()
            if ev_s:
                return ev_s
    is_zh = str(lang or "zh").strip().lower().startswith("zh")
    return _lookup_single_product_name(m, is_zh=is_zh, allow_io=allow_io)


def disambiguate_model_names(
    models: Iterable[str],
    *,
    lang: str = "zh",
    extra: Mapping[str, str] | None = None,
    allow_io: bool = True,
) -> dict[str, str]:
    """Return ``{model: display_name}`` with short suffixes when 2+ models share a name."""
    distinct = sorted({str(m).strip() for m in models if isinstance(m, str) and m.strip()})
    if not distinct:
        return {}
    is_zh = str(lang or "zh").strip().lower().startswith("zh")
    use_rodata = _use_rodata_product_names()
    primary_map: Mapping[str, str] = {}
    fallback_map: Mapping[str, str] = {}
    if not use_rodata:
        zh_map, en_map = load_product_names(allow_io=allow_io)
        primary_map, fallback_map = (zh_map, en_map) if is_zh else (en_map, zh_map)
    resolved: dict[str, str] = {}
    counts: dict[str, int] = {}
    for m in distinct:
        nm = ""
        if extra is not None:
            ev = extra.get(m)
            if isinstance(ev, str):
                ev_s = ev.strip()
                if ev_s:
                    nm = ev_s
        if not nm:
            if use_rodata:
                nm = _lookup_single_product_name(m, is_zh=is_zh, allow_io=allow_io)
            else:
                nm = primary_map.get(m) or fallback_map.get(m) or ""
        if not nm:
            continue
        resolved[m] = nm
        k = nm.lower()
        counts[k] = counts.get(k, 0) + 1
    if not resolved or all(c == 1 for c in counts.values()):
        return resolved

    out: dict[str, str] = {}
    suffix_counts: dict[tuple[str, str], int] = {}
    for m, nm in resolved.items():
        if counts[nm.lower()] > 1:
            suf = m.rsplit(".", 1)[-1]
            key = (nm.lower(), suf.lower())
            suffix_counts[key] = suffix_counts.get(key, 0) + 1
    for m, nm in resolved.items():
        if counts[nm.lower()] > 1:
            suf = m.rsplit(".", 1)[-1]
            tag = suf if suffix_counts.get((nm.lower(), suf.lower()), 0) == 1 and suf != m else m
            out[m] = f"{nm} ({tag})"
        else:
            out[m] = nm
    return out


def is_queryable_miot_model(model: str | None) -> bool:
    """True when *model* is a MIoT model string safe/useful to query on Xiaomi Baike."""
    m = (model or "").strip()
    if not m or "." not in m:
        return False
    if any(ch in m for ch in "*?[] \t\r\n"):
        return False
    return not m.lower().startswith(_SKIP_PREFIXES)


async def async_fetch_product_names(
    session: Any,
    models: Iterable[str],
    *,
    timeout: float = 4.0,
) -> dict[str, str]:
    """Query Xiaomi Baike for unknown models; returns ``{model: name_or_empty}``.

    HTTP 200 replies without a product name map to ``""`` (safe negative cache);
    network errors or non-200 replies are omitted so later startups can retry.
    """
    targets = sorted({str(m).strip() for m in models if is_queryable_miot_model(m)})
    if not targets or session is None:
        return {}

    try:
        import aiohttp

        req_timeout: Any = aiohttp.ClientTimeout(total=timeout)
    except Exception:
        req_timeout = timeout

    sem = asyncio.Semaphore(6)
    out: dict[str, str] = {}

    async def _one(m: str) -> None:
        url = BAIKE_URL_TEMPLATE.format(model=urllib.parse.quote(m, safe="._-"))
        async with sem:
            try:
                async with session.get(url, timeout=req_timeout) as resp:
                    if getattr(resp, "status", 0) != 200:
                        return
                    body = await resp.json(content_type=None)
            except asyncio.CancelledError:
                raise
            except Exception:
                return
        if isinstance(body, dict) and body.get("code") in (0, None):
            data = body.get("data")
            name = str(data.get("name") or "").strip() if isinstance(data, dict) else ""
            out[m] = name

    await asyncio.gather(*(_one(m) for m in targets))
    return out
