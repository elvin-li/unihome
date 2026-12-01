from __future__ import annotations

from enum import Enum
from typing import Any


class SelectSelectorMode(str, Enum):
    LIST = "list"
    DROPDOWN = "dropdown"


class SelectSelectorConfig(dict):
    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)


class SelectSelector:
    def __init__(self, config: SelectSelectorConfig) -> None:
        self.config = config
