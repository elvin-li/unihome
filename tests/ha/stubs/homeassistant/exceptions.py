class HomeAssistantError(Exception):
    pass


class ConfigEntryNotReady(HomeAssistantError):
    pass


class Unauthorized(HomeAssistantError):
    pass
