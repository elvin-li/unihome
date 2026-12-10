"""Scene platform: manual (tap-to-run) Mi Home cloud scenes."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from homeassistant.components.scene import Scene
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN


class UniHomeScene(Scene):
    """One manual Mi Home cloud scene synced from the user's Xiaomi account."""

    __slots__ = (
        "home_id",
        "rt",
        "scene_id",
    )

    _attr_should_poll = False
    _unrecorded_attributes = frozenset({"scene_id", "home_id"})

    def __init__(self, rt: Any, scene: Mapping[str, Any]) -> None:
        self.rt = rt
        self.scene_id = str(scene["id"])
        self.home_id = str(scene.get("home_id") or "")
        self._attr_unique_id = f"scene_{self.scene_id}"
        self._attr_name = str(scene.get("name") or self.scene_id)
        icon = str(scene.get("icon") or "")
        self._attr_icon = icon if icon.startswith("mdi:") else "mdi:play-circle-outline"
        self._attr_extra_state_attributes = {
            "scene_id": self.scene_id,
            "home_id": self.home_id,
        }
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"cloud_scenes_{rt.entry.entry_id}")},
            name="Mi Home Scenes",
            manufacturer="Xiaomi",
            model="Mi Home Cloud Scenes",
        )

    @property
    def available(self) -> bool:
        acc = getattr(self.rt, "account", None)
        return bool(acc is not None and getattr(acc, "api", None) is not None and not getattr(acc, "auth_failed", False))

    async def async_activate(self, **kwargs: Any) -> None:
        acc = getattr(self.rt, "account", None)
        if acc is None or not hasattr(acc, "async_run_scene"):
            raise HomeAssistantError("not logged in to the Xiaomi cloud")
        try:
            await acc.async_run_scene(self.scene_id, home_id=self.home_id)
        except Exception as exc:
            raise HomeAssistantError(f"UniHome: scene {self.name} failed: {exc}") from exc


async def async_setup_entry(hass: Any, entry: Any, async_add_entities: Callable[[list[Scene]], None]) -> None:
    rt = entry.runtime_data
    rt.register_scenes(async_add_entities)
    await rt.async_sync_scenes()
