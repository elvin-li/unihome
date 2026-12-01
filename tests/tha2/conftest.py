"""Lane tha2: unit harness for the HA platform entities.

``FakeRt`` stands in for ``UniHomeRuntime`` with only what ``UniHomeEntity`` reads: a value
table, value lists, spec value ranges, availability and a write log. Platform tests build
entities straight from an ``EntityDesc`` so every attribute combination is cheap to reach.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).parent
ROOT = HERE.parent.parent
for p in (str(ROOT / "tests" / "ha" / "stubs"), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from unihome.core.entities import ActionRef, EntityDesc, Platform, PropRef  # noqa: E402


class FakeSpec:
    def __init__(self, ranges: dict[tuple[int, int], tuple[float, float, float]]) -> None:
        self.ranges = ranges

    def prop(self, siid: int, piid: int) -> Any:
        r = self.ranges.get((siid, piid))
        if r is None:
            return SimpleNamespace(value_range=None)
        return SimpleNamespace(value_range=SimpleNamespace(min=r[0], max=r[1], step=r[2]))


class FakeHub:
    def __init__(self) -> None:
        self.spec: FakeSpec | None = None

    def spec_for(self, did: str) -> Any:
        return self.spec


class FakeRt:
    def __init__(self) -> None:
        self.values: dict[tuple[int, int], Any] = {}
        self.lists: dict[tuple[int, int], list[tuple[Any, str]]] = {}
        self.writes: list[dict[tuple[int, int], Any]] = []
        self.actions: list[tuple[int, int, tuple]] = []
        self.hub = FakeHub()
        self.is_available = True
        self.view: dict[str, Any] = {"dead_zone": 0, "reverse": False}

    def display(self, unique_id: str, platform: str) -> dict[str, Any]:
        return dict(self.view)

    def value(self, did: str, siid: int, piid: int) -> Any:
        return self.values.get((siid, piid))

    def value_list(self, did: str, siid: int, piid: int) -> list[tuple[Any, str]]:
        return list(self.lists.get((siid, piid), []))

    def available(self, did: str) -> bool:
        return self.is_available

    def device_info(self, info: Any) -> dict[str, Any]:
        return {"identifiers": {("unihome", info.did)}}

    def subscribe(self, did: str, cb: Any):
        return lambda: None

    async def async_set(self, did: str, values: dict[tuple[int, int], Any]) -> None:
        self.writes.append(dict(values))
        self.values.update(values)

    async def async_action(self, did: str, siid: int, aiid: int, params: tuple = ()) -> Any:
        self.actions.append((siid, aiid, tuple(params)))
        return {"code": 0}

    @property
    def last(self) -> dict[tuple[int, int], Any]:
        return self.writes[-1]


INFO = SimpleNamespace(did="9001", model="fake.model.v1", name="Thing")


def desc(platform: Platform, roles: dict[str, tuple[int, int]], *, actions: dict | None = None,
         unit: str | None = None, **options: Any) -> EntityDesc:
    return EntityDesc(platform=platform, key="k", name="Thing", siid=2,
                      props={r: PropRef(*ref) for r, ref in roles.items()},
                      actions={r: ActionRef(*ref) for r, ref in (actions or {}).items()},
                      unit=unit, options=options)


def make(cls: type, roles: dict[str, tuple[int, int]], *, rt: FakeRt | None = None, **kw: Any):
    rt = rt or FakeRt()
    platform = kw.pop("platform", Platform.SENSOR)
    return cls(rt, INFO, desc(platform, roles, **kw)), rt


async def registered_factory(module: Any) -> dict[str, Any]:
    """Run a platform's ``async_setup_entry`` against a recording manager."""
    seen: dict[str, Any] = {}

    class Mgr:
        def register(self, platform, add, factory):
            seen.update(platform=platform, factory=factory)

    entry = SimpleNamespace(runtime_data=SimpleNamespace(manager=Mgr()))
    await module.async_setup_entry(None, entry, lambda ents: None)
    return seen


# the integration harness of tests/ha (fake config entries, fake transports, real stack)
from tests.ha.conftest import harness, hass, spec_loader  # noqa: E402,F401
