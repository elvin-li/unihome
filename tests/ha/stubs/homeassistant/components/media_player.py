from homeassistant.components._base import Entity, IntFlag, StrEnum


class MediaPlayerState(StrEnum):
    OFF = "off"
    ON = "on"
    IDLE = "idle"
    PLAYING = "playing"
    PAUSED = "paused"


class MediaPlayerDeviceClass(StrEnum):
    TV = "tv"
    SPEAKER = "speaker"
    RECEIVER = "receiver"


class MediaPlayerEntityFeature(IntFlag):
    PAUSE = 1
    VOLUME_SET = 4
    VOLUME_MUTE = 8
    PREVIOUS_TRACK = 16
    NEXT_TRACK = 32
    TURN_ON = 128
    TURN_OFF = 256
    STOP = 4096
    PLAY = 16384


class MediaPlayerEntity(Entity):
    pass
