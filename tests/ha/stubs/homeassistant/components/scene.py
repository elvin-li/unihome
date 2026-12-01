from homeassistant.components._base import Entity


class Scene(Entity):
    async def async_activate(self, **kwargs) -> None:
        raise NotImplementedError
