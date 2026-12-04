from __future__ import annotations

from homeassistant.components._base import Entity, IntFlag


class CameraEntityFeature(IntFlag):
    ON_OFF = 1
    STREAM = 2


class Camera(Entity):
    _attr_is_on: bool | None = None
    _attr_is_recording: bool = False
    _attr_is_streaming: bool = False
    _attr_motion_detection_enabled: bool = False
    _attr_supported_features: CameraEntityFeature = CameraEntityFeature(0)

    def __init__(self) -> None:
        self.stream = None
        self.stream_options: dict = {}

    async def async_camera_image(self, width: int | None = None, height: int | None = None) -> bytes | None:
        return None

    async def stream_source(self) -> str | None:
        return None

    async def async_turn_on(self) -> None:
        pass

    async def async_turn_off(self) -> None:
        pass

    async def async_enable_motion_detection(self) -> None:
        pass

    async def async_disable_motion_detection(self) -> None:
        pass
