from homeassistant.components._base import Entity, IntFlag


class RemoteEntityFeature(IntFlag):
    LEARN_COMMAND = 1
    DELETE_COMMAND = 2
    ACTIVITY = 4


class RemoteEntity(Entity):
    _attr_is_on: bool | None = None

    @property
    def is_on(self) -> bool | None:
        return self._attr_is_on

    async def async_turn_on(self, **kwargs) -> None:
        pass

    async def async_turn_off(self, **kwargs) -> None:
        pass

    async def async_send_command(self, command, **kwargs) -> None:
        raise NotImplementedError

    async def async_learn_command(self, **kwargs) -> None:
        raise NotImplementedError

    async def async_delete_command(self, **kwargs) -> None:
        raise NotImplementedError
