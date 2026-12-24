# ruff: noqa: E402, F401, F811, F821, F822
"""BLE/Mesh room assignment, discovery, router SSH BLE proxies, and reset self-healing."""
from __future__ import annotations

from .._split_loader import load_split_part as _load_split_part


import contextlib
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .. import _util

from ..bridges.esphome import EspHomeHaBridge
from ..core import proximity_room as _proximity_room, stack_adapter as sa
from . import _base


_load_split_part('_ble_mesh_blemeshopsmixin_1_1', globals())
_load_split_part('_ble_mesh_blemeshopsmixin_2_2', globals())
class BleMeshOpsMixin(_BleMeshOpsMixinSplitMixin1, _BleMeshOpsMixinSplitMixin2):
    pass
