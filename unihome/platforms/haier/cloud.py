# ruff: noqa: E402, F401, F811, F821, F822
"""Clean-room Haier China SmartHome cloud auth, inventory, and uSDK localKey client.

No Home Assistant imports. Never logs passwords, access tokens, refresh tokens, or localKeys.
"""
from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part


from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
import hashlib
import inspect
import json
import re
import logging
import secrets
import time
from typing import Any
from unihome.core.native import get_native_core
from urllib.parse import urlsplit
import asyncio
import base64
import contextlib
import zlib

from unihome.net.engine import read_bounded_response
from unihome.platforms._lan_common import norm_mac_compact
from unihome.platforms.haier.protocol import HaierProtocolError
from unihome.platforms.haier.uss import CHINA_GW_HOST, CHINA_GW_PORT, fetch_china_local_key
_load_split_part('_cloud_part_1', globals())
_load_split_part('_cloud_part_2', globals())
_load_split_part('_cloud_part_3', globals())


__all__ = [
    "APP_SOURCES",
    "APP_SOURCE_APP",
    "APP_SOURCE_OAUTH",
    "APP_SOURCE_WXAPP",
    "DEFAULT_APP_ID",
    "DEFAULT_APP_SOURCE",
    "HAIER_OAUTH_HOST",
    "HAIER_UWS_HOST",
    "HAIER_ZJ_HOST",
    "HaierCloudClient",
    "HaierCloudDevice",
    "HaierCloudError",
    "HaierCloudWsSession",
    "HaierCredentials",
]
