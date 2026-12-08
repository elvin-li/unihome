"""Update platform: ESPHome firmware OTA entities managed by UniHome."""
from __future__ import annotations

from ._platform_helpers import make_esphome_platform_setup

async_setup_entry = make_esphome_platform_setup("update")
