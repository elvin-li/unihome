# ruff: noqa: E402, F401, F811, F821, F822
"""Localization, cloud stats, display options, spec refresh, filters, and bus dispatch."""
from __future__ import annotations

from .._split_loader import load_split_part as _load_split_part


import contextlib
import copy
import logging
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from homeassistant.core import callback

from ..const import DOMAIN, PUSH_COALESCE_S
from ..core import display as disp
from ..core import filters as flt
from ..core import proximity_room as _proximity_room
from ..core import stack_adapter as sa
from ..core import vrf_poll as _vrf_poll
from ..entity import effective_platform
from . import _base


_load_split_part('_catalog_filters_catalogfiltersbusmixin_1_1', globals())
_load_split_part('_catalog_filters_catalogfiltersbusmixin_2_2', globals())
_load_split_part('_catalog_filters_catalogfiltersbusmixin_3_3', globals())
class CatalogFiltersBusMixin(_CatalogFiltersBusMixinSplitMixin1, _CatalogFiltersBusMixinSplitMixin2, _CatalogFiltersBusMixinSplitMixin3):
    _LOCAL_BOOT_WAIT_WINDOW_S = 10.0
    _NON_XIAOMI_LOCAL_PREFIXES = (
        "haier:", "gree:", "midea:", "daikin:", "broadlink:", "tuya:", "homeconnect:",
        "tplink:", "shelly:", "yeelight:", "wiz:", "hue:", "sgcc:", "csg:", "esphome:",
    )
