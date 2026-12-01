"""Offline stand-in for the parts of homeassistant.core the integration uses."""
from __future__ import annotations

import asyncio
import enum
import os
from dataclasses import dataclass, field
from typing import Any


def callback(func):
    func._hass_callback = True
    return func


class SupportsResponse(enum.StrEnum):
    NONE = "none"
    OPTIONAL = "optional"
    ONLY = "only"


@dataclass
class Context:
    user_id: str | None = None


@dataclass
class ServiceCall:
    domain: str
    service: str
    data: dict[str, Any] = field(default_factory=dict)
    context: Context = field(default_factory=Context)
    return_response: bool = False


class ServiceRegistry:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.services: dict[tuple[str, str], dict[str, Any]] = {}

    def has_service(self, domain: str, service: str) -> bool:
        return (domain, service) in self.services

    def async_register(self, domain: str, service: str, func, schema=None,
                       supports_response: SupportsResponse = SupportsResponse.NONE) -> None:
        self.services[(domain, service)] = {"func": func, "schema": schema, "supports_response": supports_response}

    def async_remove(self, domain: str, service: str) -> None:
        self.services.pop((domain, service), None)

    async def async_call(self, domain: str, service: str, data: dict | None = None, *,
                         blocking: bool = True, return_response: bool = False,
                         context: Context | None = None) -> Any:
        svc = self.services[(domain, service)]
        if svc["supports_response"] == SupportsResponse.ONLY:
            return_response = True
        if return_response and svc["supports_response"] == SupportsResponse.NONE:
            raise ValueError("service does not return a response")
        call = ServiceCall(domain, service, dict(data or {}), context or Context(), return_response)
        return await svc["func"](call)


@dataclass
class User:
    id: str
    is_admin: bool = False


class Auth:
    def __init__(self) -> None:
        self.users: dict[str, User] = {}

    async def async_get_user(self, user_id: str) -> User | None:
        return self.users.get(user_id)


class Config:
    def __init__(self, config_dir: str) -> None:
        self.config_dir = config_dir

    def path(self, *parts: str) -> str:
        return os.path.join(self.config_dir, *parts)


class HomeAssistant:
    """Created by tests; see tests/ha/conftest.py."""

    def __init__(self, config_dir: str = "/nonexistent-ha-config") -> None:
        self.data: dict[str, Any] = {}
        self.loop = asyncio.get_running_loop()
        self.services = ServiceRegistry(self)
        self.auth = Auth()
        self.config = Config(config_dir)
        self.config_entries: Any = None
        self.http: Any = None
        self._tasks: set[asyncio.Task] = set()

    def async_create_task(self, coro, name: str | None = None, eager_start: bool = True):
        t = self.loop.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    async def async_block_till_done(self) -> None:
        me = asyncio.current_task()

        def pending() -> list[asyncio.Task]:
            return [t for t in self._tasks if not t.done() and t is not me]

        for _ in range(50):
            await asyncio.sleep(0)
            todo = pending()
            if not todo:
                await asyncio.sleep(0)
                if not pending():
                    return
                continue
            await asyncio.wait(todo, timeout=2)
