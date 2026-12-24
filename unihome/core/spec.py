# ruff: noqa: E402, F401, F811, F821, F822
"""MIoT spec engine: parse miot-spec-v2 instance JSON and load it with a disk cache.

The instance document layout is the public miot-spec format:
``{"type": urn, "description": str, "services": [{"iid", "type", "description",
"properties": [...], "actions": [...], "events": [...]}]}``.

Network access is injected (``SpecFetcher``), so the engine itself never does I/O
other than reading and writing its cache directory (off the event loop).
"""
from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part


import asyncio
import contextlib
import logging
import math
import os
import re
import sys
import threading
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import quote as _url_quote

from unihome.core._io import atomic_write_json
from unihome.net.engine import read_bounded_response
from unihome.net.jsonwire import loads as _json_loads

_MAX_SPEC_BYTES = 8 * 1024 * 1024
_MAX_INDEX_BYTES = 32 * 1024 * 1024

if TYPE_CHECKING:
    from pathlib import Path
_load_split_part('_spec_part_2', globals())
_load_split_part('_spec_part_3', globals())


def parse_spec(doc: dict[str, Any]) -> DeviceSpec:
    """Parse one miot-spec instance document."""
    if not isinstance(doc, dict) or not isinstance(doc.get("services"), list):
        raise SpecError("spec document has no services list")
    dev_urn = Urn.parse(_resolve_doc_urn(doc))
    spec = DeviceSpec(
        urn=dev_urn,
        description=_norm_desc(doc.get("description"), dev_urn.name),
    )
    for sd in doc["services"]:
        sd = _obj(sd, "service")
        siid = _int(sd.get("iid"), "siid")
        svc_urn = Urn.parse(str(sd.get("type") or ""))
        svc = SpecService(
            siid=siid,
            urn=svc_urn,
            description=_norm_desc(sd.get("description"), svc_urn.name),
        )
        sname = svc.name
        for pd in _seq(sd.get("properties"), "properties"):
            p = _parse_property(siid, sname, pd, dev_urn_raw=dev_urn.raw)
            svc.properties[p.piid] = p
        for ad in _seq(sd.get("actions"), "actions"):
            ad = _obj(ad, "action")
            aiid = _int(ad.get("iid"), "aiid")
            raw_in = _seq(ad.get("in"), "action in")
            raw_out = _seq(ad.get("out"), "action out")
            act_urn = Urn.parse(str(ad.get("type") or ""))
            svc.actions[aiid] = SpecAction(
                siid=siid,
                aiid=aiid,
                urn=act_urn,
                description=_norm_desc(ad.get("description"), act_urn.name),
                in_=tuple(_int(x, "action in") for x in raw_in) if raw_in else (),
                out=tuple(_int(x, "action out") for x in raw_out) if raw_out else (),
                service_name=sname,
            )
        for ed in _seq(sd.get("events"), "events"):
            ed = _obj(ed, "event")
            eiid = _int(ed.get("iid"), "eiid")
            raw_args = _seq(ed.get("arguments"), "event arguments")
            evt_urn = Urn.parse(str(ed.get("type") or ""))
            svc.events[eiid] = SpecEvent(
                siid=siid,
                eiid=eiid,
                urn=evt_urn,
                description=_norm_desc(ed.get("description"), evt_urn.name),
                arguments=tuple(
                    _int(x["piid"], "event argument") if isinstance(x, dict) and "piid" in x else _int(x, "event argument")
                    for x in raw_args
                ) if raw_args else (),
                service_name=sname,
            )
        spec.services[siid] = svc
    return spec


# ------------------------------------------------------------------ loader


class SpecFetcher(Protocol):
    """Injected network side. Implementations live in transports / daemon."""

    async def fetch_instance(self, urn: str) -> dict[str, Any]:
        """Return the instance JSON document for ``urn``."""

    async def fetch_index(self) -> list[dict[str, Any]]:
        """Return released instances: ``[{"model", "version", "type", "status"?}]``."""

    # Optional hook: fetch_translations(urn) -> {lang: {"service:002:property:001": text, ...}}.


TRANSLATION_RETRY_S = 3600.0     # a failed translation fetch is retried after this long
_TRANS_CACHE_MAX = 64


_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


@lru_cache(maxsize=2048)
def _safe_name(urn: str) -> str:
    return _SAFE_NAME_RE.sub("_", urn).strip("_") or "_"


_load_split_part('_spec_specloader_1_1', globals())
class SpecLoader(_SpecLoaderSplitMixin1):
    """Async spec loader with an in-memory and on-disk cache.

    * ``get(urn)`` / ``get_by_model(model)`` share in-flight loads.
    * Cache files: ``<cache_dir>/instances/<urn>.json`` and ``<cache_dir>/index.json``.
      Instances are immutable per urn version so they never expire; the index
      expires after ``index_ttl`` seconds (a stale index is still used when the
      fetcher fails).
    """
    __slots__ = (
        "_dir",
        "_direct_specs",
        "_fetcher",
        "_generation",
        "_has_disk_index",
        "_index_disk_checked",
        "_index_loaded_at",
        "_index_lock",
        "_index_ttl",
        "_inflight",
        "_inline_docs",
        "_loop",
        "_model_urn",
        "_specs",
        "_stale_index_doc",
        "_trans",
        "_trans_failed",
        "_trans_gen",
        "_trans_inflight",
        "_trans_picked",
        "_urn_gen",
        "__dict__",
        "patch_paths",
        "patches",
    )
    def __init__(
        self,
        fetcher: SpecFetcher | None,
        cache_dir: str | os.PathLike[str] | None = None,
        *,
        index_ttl: float = 7 * 86400,
        patches: Any = None,
    ) -> None:
        #: :class:`unihome.core.customizes.spec_patch.SpecPatches` applied to every instance
        #: document before it is parsed (cached documents stay unpatched on disk)
        self.patches = patches
        self.patch_paths: tuple[str, ...] = ()
        self._fetcher = fetcher
        if cache_dir:
            from pathlib import Path

            self._dir: Path | None = Path(cache_dir)
        else:
            self._dir = None
        self._index_ttl = index_ttl
        self._specs: dict[str, DeviceSpec] = {}
        self._inline_docs: dict[str, tuple[dict[str, Any], str | None]] = {}
        self._direct_specs: dict[str, DeviceSpec] = {}
        self._inflight: dict[str, asyncio.Future[DeviceSpec]] = {}
        self._model_urn: dict[str, str] = {}
        self._index_loaded_at: float | None = None
        self._index_disk_checked: bool = False
        self._has_disk_index: bool = False
        self._stale_index_doc: dict[str, Any] | None = None
        self._index_lock = asyncio.Lock()
        self._trans: dict[str, Mapping[str, dict[str, str]]] = {}     # urn -> raw {lang: {tag: text}}
        self._trans_picked: dict[tuple[str, tuple[str, ...]], tuple[int, dict[str, str]]] = {}
        self._trans_failed: dict[str, float] = {}
        self._trans_gen: dict[str, int] = {}
        self._trans_inflight: dict[str, asyncio.Future[dict[str, dict[str, str]]]] = {}
        self._urn_gen: dict[str, int] = {}
        self._generation = 0
        self._loop: asyncio.AbstractEventLoop | None = None


def _best_models_from_items(items: list[dict[str, Any]] | dict[str, str]) -> dict[str, str]:
    if isinstance(items, dict):
        return {
            model: urn
            for model, urn in items.items()
            if model and urn and isinstance(model, str) and isinstance(urn, str)
        }
    best: dict[str, tuple[int, str]] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        model, urn = it.get("model"), it.get("type")
        if not model or not urn or not isinstance(model, str) or not isinstance(urn, str):
            continue
        status = it.get("status", "released")
        if status not in ("released", None):
            continue
        raw_ver = it.get("version")
        if not raw_ver:
            parts = urn.split(":")
            raw_ver = parts[6] if len(parts) > 6 and parts[0] == "urn" and parts[6].isdigit() else 0
        try:
            ver = int(raw_ver)
        except (TypeError, ValueError, OverflowError):
            ver = 0
        if model not in best or ver > best[model][0]:
            best[model] = (ver, urn)
    return {model: urn for model, (_, urn) in best.items()}


def _parse_index_models_bytes(raw: bytes) -> dict[str, str]:
    doc = _json_loads(raw)
    items = doc.get("instances") if isinstance(doc, dict) else None
    if items is not None and not isinstance(items, list):
        raise SpecError("spec index reply has no instance list")
    return _best_models_from_items(items or [])


def _clean_translations(data: Any) -> dict[str, dict[str, str]]:
    """``{lang: {tag: text}}`` with every other shape dropped."""
    if not isinstance(data, dict):
        return {}
    return {str(k): {str(t): v for t, v in body.items() if isinstance(v, str)}
            for k, body in data.items() if isinstance(body, dict)}


def _index_doc(doc: Any) -> dict[str, Any] | None:
    """A cached ``index.json`` as ``{"fetched_at": float, "models"|"instances": ...}``, or None when it
    does not have that shape."""
    if not isinstance(doc, dict):
        return None
    at = doc.get("fetched_at", 0)
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
        return None
    if "models" in doc:
        models = doc.get("models")
        if models is None:
            return {"fetched_at": float(at), "models": {}}
        if isinstance(models, dict):
            return {"fetched_at": float(at), "models": models}
        return None
    instances = doc.get("instances")
    if instances is None:
        return {"fetched_at": float(at), "instances": []}
    if isinstance(instances, list):
        return {"fetched_at": float(at), "instances": instances}
    return None


def _read_json(path: Path) -> Any:
    try:
        return _json_loads(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        _LOG.warning("unreadable cache file %s", path.name)
        return None


def _unlink(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        path.unlink()


def _write_json(path: Path, doc: Any) -> None:
    atomic_write_json(
        path,
        doc,
        mode=0o644,
        indent=None,
        ensure_ascii=False,
        trailing_newline=False,
        fsync=False,
        separators=(",", ":"),
    )


def _read_index_cached(index_path: Path) -> dict[str, Any] | None:
    cached = _index_doc(_read_json(index_path))
    if cached is None:
        return None
    meta_path = index_path.with_name("index.meta.json")
    meta = _read_json(meta_path) if meta_path.is_file() else None
    if isinstance(meta, dict):
        with contextlib.suppress(OSError):
            st = index_path.stat()
            eff = meta.get("fetched_at")
            if (
                isinstance(eff, (int, float))
                and not isinstance(eff, bool)
                and math.isfinite(eff)
                and meta.get("json_fetched_at") == cached["fetched_at"]
                and meta.get("mtime_ns") == st.st_mtime_ns
                and meta.get("size") == st.st_size
            ):
                cached["_raw_fetched_at"] = cached["fetched_at"]
                cached["fetched_at"] = float(eff)
    return cached


def _touch_index_meta(index_path: Path, now: float, raw_fetched_at: float) -> None:
    os.utime(index_path, (now, now))
    st = index_path.stat()
    _write_json(
        index_path.with_name("index.meta.json"),
        {
            "fetched_at": now,
            "json_fetched_at": raw_fetched_at,
            "mtime_ns": st.st_mtime_ns,
            "size": st.st_size,
        },
    )


def _write_index_file(index_path: Path, doc: dict[str, Any]) -> None:
    _write_json(index_path, doc)
    _unlink(index_path.with_name("index.meta.json"))


class HttpSpecFetcher:
    """aiohttp fetcher for the public miot-spec site. Not used by tests."""

    __slots__ = ("_base", "_session", "_timeout")
    BASE = "https://miot-spec.org/miot-spec-v2"

    def __init__(self, session: Any, base: str | None = None, timeout: float = 15.0) -> None:
        self._session = session  # aiohttp.ClientSession, owned by the caller
        self._base = (base or self.BASE).rstrip("/")
        self._timeout = timeout

    async def _read_json_resp(self, resp: Any, *, max_bytes: int = _MAX_SPEC_BYTES) -> Any:
        raw = await read_bounded_response(resp, max_bytes)
        if raw is not None:
            if len(raw) > max_bytes:
                raise SpecError(f"spec response exceeds {max_bytes} bytes")
            return await asyncio.to_thread(_json_loads, raw)
        return await resp.json(content_type=None)

    async def _get(
        self, path: str, params: dict[str, str], *, max_bytes: int = _MAX_SPEC_BYTES
    ) -> Any:
        import aiohttp

        async with self._session.get(
            f"{self._base}/{path}",
            params=params,
            timeout=aiohttp.ClientTimeout(total=self._timeout),
        ) as resp:
            resp.raise_for_status()
            return await self._read_json_resp(resp, max_bytes=max_bytes)

    async def fetch_instance(self, urn: str) -> dict[str, Any]:
        doc = await self._get("instance", {"type": urn})
        if not isinstance(doc, dict):
            raise SpecError("spec instance reply is not an object")
        return doc

    async def fetch_index(self) -> list[dict[str, Any]]:
        doc = await self._get("instances", {"status": "released"}, max_bytes=_MAX_INDEX_BYTES)
        items = doc.get("instances") if isinstance(doc, dict) else None
        if items is not None and not isinstance(items, list):
            raise SpecError("spec index reply has no instance list")
        return items or []

    async def fetch_index_models(self) -> dict[str, str]:
        """Fetch the global spec index and compact it to ``{model: urn}`` off the event loop."""
        import aiohttp

        async with self._session.get(
            f"{self._base}/instances",
            params={"status": "released"},
            timeout=aiohttp.ClientTimeout(total=self._timeout),
        ) as resp:
            resp.raise_for_status()
            raw = await read_bounded_response(resp, _MAX_INDEX_BYTES)
            if raw is not None:
                if len(raw) > _MAX_INDEX_BYTES:
                    raise SpecError(f"spec index response exceeds {_MAX_INDEX_BYTES} bytes")
                return await asyncio.to_thread(_parse_index_models_bytes, raw)
            doc = await resp.json(content_type=None)
        items = doc.get("instances") if isinstance(doc, dict) else None
        if items is not None and not isinstance(items, list):
            raise SpecError("spec index reply has no instance list")
        return _best_models_from_items(items or [])

    async def fetch_catalog_entry(
        self, model: str, *, cache_dir: Path | None = None
    ) -> dict[str, Any] | None:
        """O(1) fallback lookup via public ``elvin-li/miot-catalog`` 256-way shards."""
        from unihome.core.customizes.remote_catalog import async_fetch_remote_model_entry

        return await async_fetch_remote_model_entry(
            model, self._session, cache_dir=cache_dir, timeout=min(self._timeout, 8.0)
        )

    TRANSLATIONS_URL = "https://miot-spec.org/instance/v2/multiLanguage"

    async def fetch_translations(self, urn: str) -> dict[str, dict[str, str]]:
        import aiohttp

        async with self._session.get(
            self.TRANSLATIONS_URL, params={"urn": urn},
            timeout=aiohttp.ClientTimeout(total=self._timeout),
        ) as resp:
            resp.raise_for_status()
            doc = await self._read_json_resp(resp)
        data = doc.get("data") if isinstance(doc, dict) else None
        if not isinstance(data, dict):
            raise SpecError("translation reply has no data")
        return data


SPEC_SITE_BASE = "https://home.miot-spec.com"
_PLACEHOLDER_SPEC_PREFIXES = ("miot.ble", "miot.mesh", "xiaomi.pdid.", "xiaomi.ble.", "xiaomi.mesh.")


def spec_page_url(model: str | None = None, urn: str | None = None) -> str | None:
    """Public https://home.miot-spec.com/ reference URL for a MIoT model or URN."""
    m = (model or "").strip()
    low = m.lower()
    if m and "." in m and low != "xiaomi.unknown" and not low.startswith(_PLACEHOLDER_SPEC_PREFIXES):
        return f"{SPEC_SITE_BASE}/spec/{_url_quote(m, safe='._-')}"
    u = (urn or "").strip()
    if u.startswith("urn:"):
        return f"{SPEC_SITE_BASE}/spec?type={_url_quote(u, safe=':._-')}"
    return None
