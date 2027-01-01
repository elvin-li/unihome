"""Panel status hot-path allocation regressions."""
from __future__ import annotations

import ast
import inspect
import textwrap
from types import SimpleNamespace

from custom_components.unihome.runtime_domains.panel_status import PanelStatusMixin


class _Runtime(PanelStatusMixin):
    pass


def test_counts_streams_devices_without_intermediate_list() -> None:
    runtime = _Runtime()
    runtime.excluded = {"device.b"}
    runtime.hub = SimpleNamespace(
        devices={
            "device.a": SimpleNamespace(did="device.a"),
            "device.b": SimpleNamespace(did="device.b"),
            "device.c": SimpleNamespace(did="device.c"),
        }
    )
    runtime.manager = SimpleNamespace(known={"entity.1", "entity.2"})
    runtime.available = lambda did: did == "device.a"

    assert runtime.counts() == {
        "devices": 2,
        "online": 1,
        "offline": 1,
        "entities": 2,
    }

    tree = ast.parse(textwrap.dedent(inspect.getsource(PanelStatusMixin.counts)))
    assert not any(isinstance(node, ast.ListComp) for node in ast.walk(tree))
