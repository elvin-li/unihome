"""Small async helpers for the t-e2e tests."""
from __future__ import annotations

import asyncio
import time


async def until(pred, timeout: float = 3.0, step: float = 0.01) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(step)
    return bool(pred())
