"""Platform registry: built-ins, explicit registration and ``unihome.platforms`` entry points.

An entry point may name a :class:`~unihome.platforms.base.Platform` instance, a
``Platform`` subclass, or a zero-argument callable returning one::

    [project.entry-points."unihome.platforms"]
    aqara = "unihome.platforms.aqara:platform"

A plugin that fails to import or returns something else is skipped and reported in
:attr:`PlatformRegistry.errors`; it never stops the others from loading.
"""
from __future__ import annotations

import functools
import importlib
import logging
import re
import sys
from collections.abc import Callable, Iterable, Iterator
from importlib import metadata
from typing import Any

from .base import Converter, DeviceModel, Platform

_LOG = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "unihome.platforms"

#: Platforms shipped in this repo, ``"module:attribute"``. Imported lazily.
BUILTIN_PLATFORMS: tuple[str, ...] = (
    "unihome.platforms.aqara:platform",
    "unihome.platforms.haier:platform",
    "unihome.platforms.zhonghong:platform",
    "unihome.platforms.gree:platform",
    "unihome.platforms.midea:platform",
    "unihome.platforms.daikin:platform",
    "unihome.platforms.broadlink:platform",
    "unihome.platforms.tuya:platform",
    "unihome.platforms.homeconnect:platform",
    "unihome.platforms.tplink:platform",
    "unihome.platforms.shelly:platform",
    "unihome.platforms.yeelight:platform",
    "unihome.platforms.wiz:platform",
    "unihome.platforms.hue:platform",
)

_NAME_RE = re.compile(r"^[a-z0-9_]+$")


class PlatformError(ValueError):
    pass


def _coerce(obj: Any, origin: str) -> Platform:
    if (isinstance(obj, type) and issubclass(obj, Platform)) or (
        not isinstance(obj, Platform) and callable(obj)
    ):
        obj = obj()
    if not isinstance(obj, Platform):
        raise PlatformError(f"{origin}: not a Platform ({type(obj).__name__})")
    return obj


def _load_ref(ref: str) -> Any:
    mod, _, attr = ref.partition(":")
    obj: Any = sys.modules.get(mod)
    if obj is None:
        obj = importlib.import_module(mod)
    for part in filter(None, attr.split(".")):
        obj = getattr(obj, part)
    return obj


@functools.lru_cache(maxsize=4)
def _cached_entry_points(group: str) -> tuple[Any, ...]:
    return tuple(metadata.entry_points(group=group))


class PlatformRegistry:
    __slots__ = ("_lazy_builtins", "_platforms", "errors")

    def __init__(self) -> None:
        self._platforms: dict[str, Platform] = {}
        self._lazy_builtins: dict[str, str] = {}
        self.errors: dict[str, str] = {}

    # -- registration ------------------------------------------------------
    def register(self, platform: Platform | type[Platform], *, replace: bool = False) -> Platform:
        p = _coerce(platform, repr(platform))
        if not p.name or not _NAME_RE.match(p.name):
            raise PlatformError(f"invalid platform name {p.name!r}")
        if (p.name in self._platforms or p.name in self._lazy_builtins) and not replace:
            raise PlatformError(f"platform {p.name!r} already registered")
        names = [s.name for s in p.transports()]
        if len(names) != len(set(names)):
            raise PlatformError(f"{p.name}: duplicate transport names {names}")
        known = set(names)
        convs = p.converters()
        for m in p.catalog():
            bad = [t for t in m.transports if t not in known]
            if bad:
                raise PlatformError(f"{p.name}: model {m.model} names unknown transports {bad}")
            if m.converter is not None and m.converter not in convs:
                raise PlatformError(f"{p.name}: model {m.model} names unknown converter {m.converter!r}")
        self._platforms[p.name] = p
        self._lazy_builtins.pop(p.name, None)
        self.errors.pop(p.name, None)
        return p

    def load_builtins(self, refs: Iterable[str] = BUILTIN_PLATFORMS) -> list[str]:
        if refs is BUILTIN_PLATFORMS:
            loaded: list[str] = []
            for ref in refs:
                name = ref.partition(":")[0].rsplit(".", 1)[-1]
                if name in self._platforms or name in self._lazy_builtins:
                    self.errors[ref] = f"PlatformError: platform {name!r} already registered"
                    continue
                self._lazy_builtins[name] = ref
                loaded.append(name)
            return loaded
        loaded = []
        for ref in refs:
            try:
                p = self.register(_load_ref(ref))
            except Exception as exc:  # a broken plugin must not break the registry
                self.errors[ref] = f"{type(exc).__name__}: {exc}"
                _LOG.warning("platform %s not loaded: %s", ref, exc)
                continue
            loaded.append(p.name)
        return loaded

    def load_entry_points(
        self,
        group: str = ENTRY_POINT_GROUP,
        *,
        entry_points: Callable[..., Iterable[Any]] | None = None,
    ) -> list[str]:
        """Load plugins from installed distributions. Already-registered names are kept."""
        try:
            eps = list(
                _cached_entry_points(group)
                if entry_points is None
                else entry_points(group=group)
            )
        except Exception as exc:
            self.errors[group] = f"{type(exc).__name__}: {exc}"
            return []
        loaded: list[str] = []
        for ep in eps:
            label = getattr(ep, "name", repr(ep))
            if label in self._platforms or label in self._lazy_builtins:
                continue
            try:
                p = _coerce(ep.load(), f"entry point {label}")
                if p.name in self._platforms or p.name in self._lazy_builtins:
                    continue
                self.register(p)
            except Exception as exc:
                self.errors[label] = f"{type(exc).__name__}: {exc}"
                _LOG.warning("platform entry point %s not loaded: %s", label, exc)
                continue
            loaded.append(p.name)
        return loaded

    # -- lookup ------------------------------------------------------------
    def _materialize(self, name: str) -> Platform | None:
        p = self._platforms.get(name)
        if p is not None:
            return p
        ref = self._lazy_builtins.pop(name, None)
        if ref is None:
            return None
        try:
            return self.register(_load_ref(ref))
        except Exception as exc:
            self.errors[ref] = f"{type(exc).__name__}: {exc}"
            _LOG.warning("platform %s not loaded: %s", ref, exc)
            return None

    def _materialize_all(self) -> None:
        if not self._lazy_builtins:
            return
        for name in list(self._lazy_builtins):
            self._materialize(name)

    def get(self, name: str) -> Platform:
        p = self._materialize(name)
        if p is None:
            raise KeyError(f"unknown platform {name!r}")
        return p

    def names(self) -> list[str]:
        return sorted(self._platforms.keys() | self._lazy_builtins.keys())

    def __contains__(self, name: object) -> bool:
        return name in self._platforms or name in self._lazy_builtins

    def __iter__(self) -> Iterator[Platform]:
        self._materialize_all()
        return iter(self._platforms.values())

    def __len__(self) -> int:
        return len(self._platforms) + len(self._lazy_builtins)

    def for_model(self, model: str) -> tuple[Platform, DeviceModel] | None:
        self._materialize_all()
        for p in self._platforms.values():
            entry = p.catalog().get(model)
            if entry is not None:
                return p, entry
        return None

    def converter_for(self, model: str) -> Converter | None:
        hit = self.for_model(model)
        return hit[0].converter_for(model) if hit else None

    def describe(self) -> dict[str, Any]:
        self._materialize_all()
        return {"platforms": [p.describe() for p in self._platforms.values()],
                "errors": dict(self.errors)}


def default_registry(*, entry_points: Callable[..., Iterable[Any]] | None = None) -> PlatformRegistry:
    """Fresh registry with built-ins plus installed plugins."""
    reg = PlatformRegistry()
    reg.load_builtins()
    reg.load_entry_points(entry_points=entry_points)
    return reg
