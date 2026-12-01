from homeassistant.helpers.entity import Entity


class EventEntity(Entity):
    def _trigger_event(self, event_type, event_attributes=None):
        if event_type not in self._attr_event_types:
            raise ValueError(event_type)
        self.__dict__["last_event"] = (event_type, dict(event_attributes or {}))
