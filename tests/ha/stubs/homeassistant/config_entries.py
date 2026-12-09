from __future__ import annotations

import enum
import itertools
import types
from typing import Any

from homeassistant.data_entry_flow import AbortFlow

_ids = itertools.count(1)
SOURCE_USER = "user"
SOURCE_ZEROCONF = "zeroconf"
SOURCE_REAUTH = "reauth"


class ConfigEntryDisabler(enum.StrEnum):
    USER = "user"
    INTEGRATION = "integration"


class ConfigEntry:
    __class_getitem__ = classmethod(types.GenericAlias)

    def __init__(self, domain: str, data: dict | None = None, options: dict | None = None,
                 title: str = "", unique_id: str | None = None) -> None:
        self.entry_id = f"e{next(_ids)}"
        self.domain = domain
        self.data = dict(data or {})
        self.options = dict(options or {})
        self.title = title
        self.unique_id = unique_id
        self.disabled_by: ConfigEntryDisabler | str | None = None
        self._on_unload: list = []
        self._update_listeners: list = []

    def async_on_unload(self, func) -> None:
        self._on_unload.append(func)

    def add_update_listener(self, listener):
        self._update_listeners.append(listener)
        return lambda: self._update_listeners.remove(listener)

    def async_start_reauth(self, hass, context: dict | None = None, data: dict | None = None) -> None:
        hass.data.setdefault("_reauth", []).append({"entry_id": self.entry_id, **(context or {})})


class ConfigFlow:
    VERSION = 1
    domain: str = ""

    def __init_subclass__(cls, domain: str | None = None, **kw: Any) -> None:
        super().__init_subclass__(**kw)
        if domain:
            cls.domain = domain

    # set by tests
    hass: Any = None
    context: dict

    def _async_current_entries(self) -> list[ConfigEntry]:
        return self.hass.config_entries.async_entries(self.domain)

    async def async_set_unique_id(self, uid: str) -> None:
        self.unique_id = uid

    def _abort_if_unique_id_configured(self) -> None:
        for e in self._async_current_entries():
            if e.unique_id == getattr(self, "unique_id", None):
                raise AbortFlow("already_configured")

    def async_show_form(self, *, step_id: str, data_schema: Any = None, errors: dict | None = None,
                        description_placeholders: dict | None = None) -> dict:
        return {"type": "form", "step_id": step_id, "data_schema": data_schema,
                "errors": errors or {}, "description_placeholders": description_placeholders}

    def async_create_entry(self, *, title: str, data: dict, options: dict | None = None) -> dict:
        return {"type": "create_entry", "title": title, "data": data, "options": options or {},
                "unique_id": getattr(self, "unique_id", None)}

    def async_abort(self, *, reason: str) -> dict:
        return {"type": "abort", "reason": reason}


ConfigFlowResult = dict


class OptionsFlow:
    hass: Any = None
    config_entry: Any = None

    def async_show_form(self, *, step_id: str, data_schema: Any = None, errors: dict | None = None,
                        description_placeholders: dict | None = None) -> dict:
        return {"type": "form", "step_id": step_id, "data_schema": data_schema,
                "errors": errors or {}, "description_placeholders": description_placeholders}

    def async_create_entry(self, *, title: str = "", data: dict) -> dict:
        return {"type": "create_entry", "title": title, "data": data}
