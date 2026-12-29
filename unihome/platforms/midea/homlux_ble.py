"""Midea HomLux BLE local fan / fan-light protocol codec and controller.

Implements the exact BLE GAP advertisement TX/RX protocol documented in
``xxcccccccdswvbna/esp32-wroom-32e-2`` (``midea_ble_controller.h``):

TX GAP frame (31 bytes total / 62 hex chars):
    Bytes  0..2  : ``02 01 02`` (AD Flags: LE General Discoverable, BR/EDR Not Supported)
    Bytes  3..4  : ``1B FF`` (Manufacturer-Specific AD length=27, type=0xFF)
    Bytes  5..7  : ``11 4D 19`` (HomLux protocol magic header)
    Byte   8     : ``0x10 | (flag & 0x0F)`` (rolling / command sequence nibble)
    Bytes  9..14 : 6-byte device MAC (big-endian)
    Byte   15    : ``0x01`` (frame marker)
    Bytes 16..30 : 15 encrypted bytes ``p[i] ^ tb[(flag + i - 1) % 16]`` for ``i in 1..15``

Plaintext ``p`` (16 bytes):
    ``p[0]``      = ``0x01`` (channel)
    ``p[1]``      = ``0x01`` (version)
    ``p[2]``      = ``0x01`` if ``len(values) > 1`` else ``0x00`` (cmd_type)
    ``p[3..3+k]`` = ``values`` (zero-padded through ``p[14]``)
    ``p[15]``     = ``sum(p[0..14]) & 0xFF`` (checksum)

Key table ``tb`` (16 bytes from ``hx[0..5]``):
    ``tb[0..14]`` = ``(hx[l] + hx[r]) & 0xFF`` for ``0 <= l < r < 6`` (lexicographic)
    ``tb[15]``    = ``sum(hx[0..5]) & 0xFF``

RX passive state advertisement (20 bytes anchored at ``81 53 01``, Company ID ``0x06A8``):
    ``[0..2]``   : ``81 53 01``
    ``[3..8]``   : 6-byte HomLux device MAC matching ``devices.yaml`` / ``dev.mac``
    ``[11]``     : mode byte (``light_on = bool(mode & 0x01)``,
                   ``fan_on = mode not in (0x10, 0x11)``,
                   ``reverse = bool(mode & 0x20)``)
    ``[12]``     : fan mode byte (``nature = (b == 0x02)``)
    ``[14]``     : brightness raw (``>=0xF0`` -> ``明亮``, ``0x70..0x8F`` -> ``柔和``, else ``自定义``)
    ``[15]``     : color temperature raw (``0xFF`` = invalid/placeholder; else
                   ``kelvin = 2700 + (3800 * raw) // 255``)
    ``[16..17]`` : timer minutes (big-endian uint16)
    ``[18]``     : fan speed zero-based (``speed = payload[18] + 1``)
"""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

HOMLUX_ADV_PREFIX = bytes.fromhex("0201021BFF114D19")
HOMLUX_ADV_PREFIX_HEX = "0201021BFF114D19"
HOMLUX_STATE_ANCHOR = bytes((0x81, 0x53, 0x01))
HOMLUX_COMPANY_ID = 0x06A8

HOMLUX_TX_CTRL_DURATION_MS = 500
HOMLUX_TX_GAP_MS = 150
HOMLUX_TX_END_DURATION_MS = 300
HOMLUX_TX_POST_JOB_GAP_MS = 200
HOMLUX_TX_RETRIES = 2
HOMLUX_TX_QUEUE_DEPTH = 24
HOMLUX_TX_POWER_LEVEL = 7

MODEL_HOMLUX_FAN_LIGHT = "midea.fan.homlux_ble"
URN_HOMLUX_FAN_LIGHT = "urn:miot-spec-v2:device:fan:0000A005:midea-homlux-ble:1"

FAN_SPEED_CMD_TABLE: dict[int, tuple[int, int, int]] = {
    1: (0x19, 10, 7),
    2: (0x1A, 0, 5),
    3: (0x81, 13, 5),
    4: (0x88, 8, 12),
    5: (0x85, 10, 12),
    6: (0x86, 5, 1),
}

FAN_DELAY_CMD_TABLE: dict[int, int] = {
    0: 0x50,
    1: 0x52,
    2: 0x53,
    3: 0x54,
    4: 0x55,
    5: 0x57,
    6: 0x58,
}

SPEC_DOC_HOMLUX_FAN_LIGHT: dict[str, Any] = {
    "type": URN_HOMLUX_FAN_LIGHT,
    "description": "Midea HomLux BLE Fan Light",
    "services": [
        {
            "iid": 1,
            "type": "urn:miot-spec-v2:service:device-information:00007801:midea-homlux-ble:1",
            "description": "Device Information",
            "properties": [
                {
                    "iid": 1,
                    "type": "urn:miot-spec-v2:property:manufacturer:00000001:midea-homlux-ble:1",
                    "description": "Manufacturer",
                    "format": "string",
                    "access": ["read"],
                },
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:property:model:00000002:midea-homlux-ble:1",
                    "description": "Model",
                    "format": "string",
                    "access": ["read"],
                },
            ],
        },
        {
            "iid": 2,
            "type": "urn:miot-spec-v2:service:fan:00007808:midea-homlux-ble:1",
            "description": "Fan",
            "properties": [
                {
                    "iid": 1,
                    "type": "urn:miot-spec-v2:property:on:00000006:midea-homlux-ble:1",
                    "description": "Switch Status",
                    "format": "bool",
                    "access": ["read", "write", "notify"],
                },
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:property:fan-level:00000016:midea-homlux-ble:1",
                    "description": "Fan Level",
                    "format": "uint8",
                    "access": ["read", "write", "notify"],
                    "value-range": [1, 6, 1],
                },
                {
                    "iid": 3,
                    "type": "urn:miot-spec-v2:property:mode:00000008:midea-homlux-ble:1",
                    "description": "Mode",
                    "format": "uint8",
                    "access": ["read", "write", "notify"],
                    "value-list": [
                        {"value": 0, "description": "Normal"},
                        {"value": 1, "description": "Natural Wind"},
                    ],
                },
                {
                    "iid": 4,
                    "type": "urn:miot-spec-v2:property:air-direction:0000010A:midea-homlux-ble:1",
                    "description": "Reverse Direction",
                    "format": "bool",
                    "access": ["read", "write", "notify"],
                },
                {
                    "iid": 5,
                    "type": "urn:miot-spec-v2:property:off-delay-time:00000053:midea-homlux-ble:1",
                    "description": "Off Delay Timer",
                    "format": "uint8",
                    "access": ["read", "write", "notify"],
                    "unit": "hours",
                    "value-range": [0, 6, 1],
                },
            ],
        },
        {
            "iid": 3,
            "type": "urn:miot-spec-v2:service:light:00007802:midea-homlux-ble:1",
            "description": "Light",
            "properties": [
                {
                    "iid": 1,
                    "type": "urn:miot-spec-v2:property:on:00000006:midea-homlux-ble:1",
                    "description": "Switch Status",
                    "format": "bool",
                    "access": ["read", "write", "notify"],
                },
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:property:brightness:0000000D:midea-homlux-ble:1",
                    "description": "Brightness",
                    "format": "uint8",
                    "access": ["read", "write", "notify"],
                    "unit": "percentage",
                    "value-range": [1, 100, 1],
                },
                {
                    "iid": 3,
                    "type": "urn:miot-spec-v2:property:color-temperature:0000000F:midea-homlux-ble:1",
                    "description": "Color Temperature",
                    "format": "uint32",
                    "access": ["read", "write", "notify"],
                    "unit": "kelvin",
                    "value-range": [2700, 6500, 1],
                },
                {
                    "iid": 4,
                    "type": "urn:miot-spec-v2:property:mode:00000008:midea-homlux-ble:1",
                    "description": "Light Scene",
                    "format": "uint8",
                    "access": ["read", "write", "notify"],
                    "value-list": [
                        {"value": 0, "description": "自定义"},
                        {"value": 1, "description": "明亮"},
                        {"value": 2, "description": "柔和"},
                    ],
                },
            ],
        },
        {
            "iid": 4,
            "type": "urn:miot-spec-v2:service:customized-service-for-ble:000078B4:midea-homlux-ble:1",
            "description": "Pairing",
            "actions": [
                {
                    "iid": 1,
                    "type": "urn:miot-spec-v2:action:pair:00002801:midea-homlux-ble:1",
                    "description": "Pair Remote",
                    "in": [],
                    "out": [],
                }
            ],
        },
    ],
}


def normalize_mac(mac: str) -> str:
    """Normalize a 6-byte MAC string to 12 uppercase hex characters."""
    cleaned = mac.strip().replace(":", "").replace("-", "").replace(".", "").upper()
    if len(cleaned) != 12:
        raise ValueError(f"HomLux MAC must be 12 hex characters, got {mac!r}")
    bytes.fromhex(cleaned)
    return cleaned


def midea_encode_table(mac: str) -> bytes:
    """Compute the 16-byte HomLux XOR key table from a 6-byte device MAC."""
    hx = bytes.fromhex(normalize_mac(mac))
    tb = bytearray(16)
    l_idx, r_idx = 0, 1
    for i in range(15):
        tb[i] = (hx[l_idx] + hx[r_idx]) & 0xFF
        r_idx += 1
        if r_idx == 6:
            l_idx += 1
            r_idx = l_idx + 1
    tb[15] = sum(hx) & 0xFF
    return bytes(tb)


def midea_kelvin_to_val(kelvin: int) -> int:
    """Map Kelvin ``[2700, 6500]`` to HomLux raw CCT byte ``[0, 254]``.

    Caps at ``0xFE`` because ``0xFF`` is reserved by the lamp as a placeholder /
    "no valid CCT" marker.
    """
    k = max(2700, min(6500, int(kelvin)))
    return max(0, min(254, int(round((k - 2700.0) * 255.0 / 3800.0))))


def midea_pct_to_val(pct: int) -> int:
    """Map brightness percentage ``[1, 100]`` to HomLux raw byte ``[3, 255]``."""
    p = max(1, min(100, int(pct)))
    return int(round(p * 255.0 / 100.0))


def raw_to_percent(raw: int) -> int:
    """Convert HomLux raw brightness byte ``0..255`` to percentage ``0..100``."""
    return max(0, min(100, int(raw / 255.0 * 100.0)))


def raw_to_kelvin(raw: int) -> int:
    """Convert HomLux raw CCT byte ``0..254`` to Kelvin ``2700..6485``."""
    return 2700 + (3800 * int(raw)) // 255


def midea_make_packet(mac: str, values: Sequence[int], flag: int) -> str:
    """Encode a single 31-byte HomLux BLE GAP advertisement packet as uppercase hex."""
    norm_mac = normalize_mac(mac)
    tb = midea_encode_table(norm_mac)
    vals = [int(v) & 0xFF for v in values]
    if len(vals) > 12:
        raise ValueError(f"HomLux payload exceeds 12 bytes: {len(vals)}")
    ch = 0x01
    ver = 0x01
    cmd_type = 0x01 if len(vals) > 1 else 0x00
    chk = (ch + ver + cmd_type + sum(vals)) & 0xFF
    p = bytearray([ch, ver, cmd_type, *vals])
    while len(p) < 15:
        p.append(0x00)
    p.append(chk)
    flag_n = int(flag) & 0x0F
    enc = bytes(p[i] ^ tb[(flag_n + i - 1) % 16] for i in range(1, 16))
    return f"{HOMLUX_ADV_PREFIX_HEX}{0x10 | flag_n:02X}{norm_mac}01{enc.hex().upper()}"


def midea_end_packet(mac: str, flag: int) -> str:
    """Encode a HomLux END/release packet (``values=[0x00]``)."""
    return midea_make_packet(mac, (0x00,), flag)


def midea_build_cmd(mac: str, values: Sequence[int], ctrl_flag: int, end_flag: int) -> str:
    """Encode a ``CTRL_HEX|END_HEX`` command pair."""
    return f"{midea_make_packet(mac, values, ctrl_flag)}|{midea_end_packet(mac, end_flag)}"


def encode_homlux_adv_frame(mac: str, values: Sequence[int], flag: int) -> bytes:
    """Encode a single HomLux TX GAP advertisement frame to raw 31-byte ``bytes``."""
    return bytes.fromhex(midea_make_packet(mac, values, flag))


@dataclass(frozen=True, slots=True)
class DecodedHomluxTxFrame:
    """Decoded HomLux TX control/end GAP advertisement frame."""

    mac: str
    flag: int
    ver: int
    cmd_type: int
    payload: bytes
    checksum: int
    checksum_valid: bool


def decode_homlux_adv_frame(frame: bytes | str) -> DecodedHomluxTxFrame | None:
    """Decode a 31-byte HomLux TX GAP advertisement frame (bytes or hex string)."""
    if isinstance(frame, str):
        try:
            raw = bytes.fromhex(frame.strip().replace(" ", ""))
        except ValueError:
            return None
    else:
        raw = bytes(frame)
    if len(raw) != 31:
        return None
    if raw[:8] != HOMLUX_ADV_PREFIX or raw[15] != 0x01:
        return None
    if (raw[8] & 0xF0) != 0x10:
        return None
    flag = raw[8] & 0x0F
    mac = raw[9:15].hex().upper()
    tb = midea_encode_table(mac)
    dec = bytes(raw[16 + (i - 1)] ^ tb[(flag + i - 1) % 16] for i in range(1, 16))
    p = bytes((0x01,)) + dec
    expected_chk = sum(p[:15]) & 0xFF
    actual_chk = p[15]
    return DecodedHomluxTxFrame(
        mac=mac,
        flag=flag,
        ver=p[1],
        cmd_type=p[2],
        payload=p[3:15],
        checksum=actual_chk,
        checksum_valid=(actual_chk == expected_chk),
    )


@dataclass(frozen=True, slots=True)
class HomluxState:
    """Decoded passive RX state broadcast from a Midea HomLux fan-light."""

    mac: str
    light_on: bool
    fan_on: bool
    fan_speed: int
    fan_reverse: bool
    fan_nature: bool
    brightness: int
    brightness_raw: int
    color_temp: int | None
    color_temp_raw: int
    timer_minutes: int
    scene: str
    mode_byte: int


def decode_homlux_state_adv(data: bytes) -> HomluxState | None:
    """Decode a passive RX manufacturer payload anchored at ``81 53 01``."""
    idx = data.find(HOMLUX_STATE_ANCHOR)
    if idx < 0 or len(data) - idx < 20:
        return None
    p = data[idx:]
    mac = p[3:9].hex().upper()
    mode = p[11]
    light_on = bool(mode & 0x01)
    fan_on = mode not in (0x10, 0x11)
    fan_reverse = bool(mode & 0x20)
    fan_nature = p[12] == 0x02
    brt_raw = p[14]
    if brt_raw >= 0xF0:
        scene = "明亮"
    elif 0x70 <= brt_raw <= 0x8F:
        scene = "柔和"
    else:
        scene = "自定义"
    ct_raw = p[15]
    color_temp: int | None = None if ct_raw == 0xFF else raw_to_kelvin(ct_raw)
    timer_minutes = (p[16] << 8) | p[17]
    fan_speed = p[18] + 1
    return HomluxState(
        mac=mac,
        light_on=light_on,
        fan_on=fan_on,
        fan_speed=fan_speed,
        fan_reverse=fan_reverse,
        fan_nature=fan_nature,
        brightness=raw_to_percent(brt_raw),
        brightness_raw=brt_raw,
        color_temp=color_temp,
        color_temp_raw=ct_raw,
        timer_minutes=timer_minutes,
        scene=scene,
        mode_byte=mode,
    )


def midea_light_on(mac: str, pct: int = 100, kelvin: int = 4600) -> str:
    """Build HomLux light toggle/on command pair (``0x06``)."""
    del pct, kelvin
    return midea_build_cmd(mac, (0x06,), 2, 4)


def midea_light_off(mac: str) -> str:
    """Build HomLux light toggle/off command pair (``0x06``)."""
    return midea_build_cmd(mac, (0x06,), 2, 4)


def midea_light_brightness(mac: str, pct: int, current_ct: int = 4600) -> str:
    """Build hardware-proven ``0x5B`` brightness + current CCT command pair."""
    return midea_build_cmd(mac, (0x5B, midea_pct_to_val(pct), midea_kelvin_to_val(current_ct)), 2, 4)


def midea_light_brightness_only(mac: str, pct: int) -> str:
    """Build standalone ``0x51`` brightness command pair (kept for reference)."""
    return midea_build_cmd(mac, (0x51, midea_pct_to_val(pct)), 2, 4)


def midea_light_color_temp(mac: str, kelvin: int) -> str:
    """Build ``0x55`` color temperature command pair."""
    return midea_build_cmd(mac, (0x55, midea_kelvin_to_val(kelvin)), 7, 12)


def midea_light_scene(mac: str, scene: str, current_ct: int = 4600) -> str:
    """Build ``0x5B`` preset scene command pair (``明亮`` or ``柔和``)."""
    ct = midea_kelvin_to_val(current_ct)
    if scene == "明亮":
        return midea_build_cmd(mac, (0x5B, 0xFF, ct), 2, 4)
    if scene == "柔和":
        return midea_build_cmd(mac, (0x5B, 0x7F, ct), 2, 4)
    return ""


def midea_fan_on(mac: str, speed: int) -> str:
    """Build fan speed command pair for speeds ``1..6``."""
    spec = FAN_SPEED_CMD_TABLE.get(int(speed))
    if spec is None:
        return ""
    cmd, cf, ef = spec
    return midea_build_cmd(mac, (cmd,), cf, ef)


def midea_fan_off(mac: str) -> str:
    """Build fan power-off command pair (``0x09``)."""
    return midea_build_cmd(mac, (0x09,), 8, 15)


def midea_fan_nature(mac: str) -> str:
    """Build natural wind toggle command pair (``0x1B``)."""
    return midea_build_cmd(mac, (0x1B,), 3, 9)


def midea_fan_reverse(mac: str) -> str:
    """Build fan reverse-direction toggle command pair (``0x1C``)."""
    return midea_build_cmd(mac, (0x1C,), 6, 10)


def midea_fan_delay(mac: str, hours: int) -> str:
    """Build fan off-delay timer command pair for ``0..6`` hours."""
    cmd = FAN_DELAY_CMD_TABLE.get(int(hours))
    if cmd is None:
        return ""
    return midea_build_cmd(mac, (cmd,), 4, 8)


TxCallback = Callable[[str], Awaitable[None]]


SCENE_TO_CODE: dict[str, int] = {"自定义": 0, "明亮": 1, "柔和": 2}
CODE_TO_SCENE: dict[int, str] = {0: "自定义", 1: "明亮", 2: "柔和"}
_PENDING_KELVIN_WINDOW_S = 15.0
# A device with no passive ``81 53 01`` broadcast for this long is treated as offline.
HOMLUX_STALE_AFTER_S = 300.0
# Opcodes whose effect flips device state (light ``0x06``, nature ``0x1B``, reverse ``0x1C``):
# sending them twice cancels out, so an uncertain TX must not be retried on another node.
HOMLUX_TOGGLE_OPCODES = frozenset((0x06, 0x1B, 0x1C))


def is_homlux_toggle_cmd(cmd_pair: str) -> bool:
    """Return True when the CTRL frame of ``cmd_pair`` carries a toggle opcode."""
    dec = decode_homlux_adv_frame(cmd_pair.split("|", 1)[0])
    return dec is not None and dec.payload[0] in HOMLUX_TOGGLE_OPCODES


@dataclass(slots=True)
class HomluxBleFanLightController:
    """High-level controller for one Midea HomLux BLE fan-light device.

    Supports both active TX (via an ESPHome ``ble_tx`` / ``send_raw_hex`` callback)
    and passive RX synchronization from ``decode_homlux_state_adv``, preserving
    ``midea_ble_controller.h`` toggle-idempotence and ``pending_kelvin`` CCT guards.
    """

    mac: str
    name: str = ""
    tx_callback: TxCallback | None = None
    clock: Callable[[], float] = time.monotonic
    light_on: bool = False
    brightness: int = 50
    color_temp: int = 4600
    color_temp_valid: bool = False
    fan_on: bool = False
    fan_speed: int = 1
    fan_reverse: bool = False
    fan_nature: bool = False
    timer_minutes: int = 0
    scene: str = "自定义"
    ever_seen: bool = False
    last_seen_mono: float = 0.0
    pending_kelvin: int = 0
    pending_kelvin_mono: float = 0.0
    _norm_mac: str = field(init=False)

    def __post_init__(self) -> None:
        self._norm_mac = normalize_mac(self.mac)

    @property
    def normalized_mac(self) -> str:
        return self._norm_mac

    def is_live(self, max_age: float = HOMLUX_STALE_AFTER_S) -> bool:
        """True when a passive broadcast was received within ``max_age`` seconds."""
        return self.ever_seen and (self.clock() - self.last_seen_mono) <= max_age

    def effective_color_temp(self) -> int:
        if self.pending_kelvin > 0 and (self.clock() - self.pending_kelvin_mono) < _PENDING_KELVIN_WINDOW_S:
            return self.pending_kelvin
        return self.color_temp if self.color_temp_valid else 4600

    async def _send(self, cmd_pair: str) -> str:
        if cmd_pair and self.tx_callback is not None:
            await self.tx_callback(cmd_pair)
        return cmd_pair

    async def set_light_on(self, on: bool, *, force: bool = False) -> str:
        target = bool(on)
        if not target:
            self.pending_kelvin = 0
        if not force and self.ever_seen and self.light_on == target:
            return ""
        self.light_on = target
        cmd = midea_light_on(self._norm_mac) if target else midea_light_off(self._norm_mac)
        return await self._send(cmd)

    async def set_brightness(self, pct: int) -> str:
        self.brightness = max(1, min(100, int(pct)))
        return await self._send(midea_light_brightness(self._norm_mac, self.brightness, self.effective_color_temp()))

    async def set_color_temp(self, kelvin: int) -> str:
        clamped = max(2700, min(6500, int(kelvin)))
        self.pending_kelvin = clamped
        self.pending_kelvin_mono = self.clock()
        self.color_temp = clamped
        self.color_temp_valid = True
        return await self._send(midea_light_color_temp(self._norm_mac, clamped))

    async def set_scene(self, scene: str | int) -> str:
        scene_name = CODE_TO_SCENE.get(scene, "自定义") if isinstance(scene, int) and not isinstance(scene, bool) else str(scene)
        if scene_name == "自定义":
            self.scene = "自定义"
            return ""
        cmd = midea_light_scene(self._norm_mac, scene_name, self.effective_color_temp())
        if cmd:
            self.scene = scene_name
        return await self._send(cmd)

    async def set_fan_on(self, on: bool, speed: int | None = None) -> str:
        if speed is not None:
            self.fan_speed = max(1, min(6, int(speed)))
        self.fan_on = bool(on)
        cmd = midea_fan_on(self._norm_mac, self.fan_speed) if on else midea_fan_off(self._norm_mac)
        return await self._send(cmd)

    async def set_fan_speed(self, speed: int) -> str:
        self.fan_speed = max(1, min(6, int(speed)))
        self.fan_on = True
        return await self._send(midea_fan_on(self._norm_mac, self.fan_speed))

    async def set_fan_nature(self, nature: bool, *, force: bool = False) -> str:
        target = bool(nature)
        if not force and self.ever_seen and self.fan_nature == target:
            return ""
        self.fan_nature = target
        return await self._send(midea_fan_nature(self._norm_mac))

    async def set_fan_reverse(self, reverse: bool, *, force: bool = False) -> str:
        target = bool(reverse)
        if not force and self.ever_seen and self.fan_reverse == target:
            return ""
        self.fan_reverse = target
        return await self._send(midea_fan_reverse(self._norm_mac))

    async def set_fan_delay_hours(self, hours: int) -> str:
        h = max(0, min(6, int(hours)))
        self.timer_minutes = h * 60
        return await self._send(midea_fan_delay(self._norm_mac, h))

    def to_miot_props(self) -> dict[tuple[int, int], Any]:
        """Map current controller state onto ``SPEC_DOC_HOMLUX_FAN_LIGHT`` ``(siid, piid)``."""
        return homlux_state_to_props(self)

    def apply_state_adv(self, raw: bytes) -> HomluxState | None:
        """Update cached state if ``raw`` is a matching passive HomLux broadcast."""
        st = decode_homlux_state_adv(raw)
        if st is None or st.mac != self._norm_mac:
            return None
        self.ever_seen = True
        self.last_seen_mono = self.clock()
        self.light_on = st.light_on
        self.fan_on = st.fan_on
        self.fan_speed = max(1, min(6, int(st.fan_speed)))
        self.fan_reverse = st.fan_reverse
        self.fan_nature = st.fan_nature
        self.brightness = st.brightness
        self.scene = st.scene
        self.timer_minutes = st.timer_minutes
        if st.color_temp is not None:
            self.color_temp = st.color_temp
            self.color_temp_valid = True
            self.pending_kelvin = 0
        return st


def homlux_state_to_props(src: HomluxState | HomluxBleFanLightController) -> dict[tuple[int, int], Any]:
    """Convert :class:`HomluxState` or :class:`HomluxBleFanLightController` to MIoT ``(siid, piid)`` values."""
    ct = src.color_temp
    if ct is None:
        ct = 4600
    delay_h = max(0, min(6, round(int(src.timer_minutes) / 60)))
    return {
        (1, 1): "Midea",
        (1, 2): MODEL_HOMLUX_FAN_LIGHT,
        (2, 1): bool(src.fan_on),
        (2, 2): max(1, min(6, int(src.fan_speed))),
        (2, 3): 1 if src.fan_nature else 0,
        (2, 4): bool(src.fan_reverse),
        (2, 5): delay_h,
        (3, 1): bool(src.light_on),
        (3, 2): max(1, min(100, int(src.brightness) if int(src.brightness) > 0 else 1)),
        (3, 3): max(2700, min(6500, int(ct))),
        (3, 4): SCENE_TO_CODE.get(src.scene, 0),
    }


def esphome_service_payload_for_command(
    service: str,
    device_name: str,
    value: Any = None,
) -> dict[str, Any]:
    """Build an ESPHome native API service call payload matching ``ble_gateway.yaml.j2``."""
    mapping: Mapping[str, str] = {
        "onoff": "midea_onoff",
        "brightness": "midea_brightness",
        "color_temp": "midea_color_temp",
        "scene": "midea_scene",
        "fan": "midea_fan",
        "fan_reverse": "midea_fan_reverse",
        "fan_nature": "midea_fan_nature",
        "fan_timer": "midea_fan_timer",
        "raw_cmd": "midea_raw_cmd",
    }
    svc = mapping.get(service, service)
    payload: dict[str, Any] = {"name": device_name}
    if value is not None:
        payload["value"] = value
    return {"service": svc, "data": payload}


__all__ = [
    "FAN_DELAY_CMD_TABLE",
    "FAN_SPEED_CMD_TABLE",
    "HOMLUX_ADV_PREFIX",
    "HOMLUX_ADV_PREFIX_HEX",
    "HOMLUX_COMPANY_ID",
    "HOMLUX_STATE_ANCHOR",
    "HOMLUX_TX_CTRL_DURATION_MS",
    "HOMLUX_TX_END_DURATION_MS",
    "HOMLUX_TX_GAP_MS",
    "HOMLUX_TX_POST_JOB_GAP_MS",
    "HOMLUX_TX_POWER_LEVEL",
    "HOMLUX_TX_QUEUE_DEPTH",
    "HOMLUX_TX_RETRIES",
    "MODEL_HOMLUX_FAN_LIGHT",
    "SPEC_DOC_HOMLUX_FAN_LIGHT",
    "URN_HOMLUX_FAN_LIGHT",
    "DecodedHomluxTxFrame",
    "HomluxBleFanLightController",
    "HomluxState",
    "decode_homlux_adv_frame",
    "decode_homlux_state_adv",
    "encode_homlux_adv_frame",
    "CODE_TO_SCENE",
    "SCENE_TO_CODE",
    "esphome_service_payload_for_command",
    "homlux_state_to_props",
    "midea_build_cmd",
    "midea_encode_table",
    "midea_end_packet",
    "midea_fan_delay",
    "midea_fan_nature",
    "midea_fan_off",
    "midea_fan_on",
    "midea_fan_reverse",
    "midea_kelvin_to_val",
    "midea_light_brightness",
    "midea_light_brightness_only",
    "midea_light_color_temp",
    "midea_light_off",
    "midea_light_on",
    "midea_light_scene",
    "midea_make_packet",
    "midea_pct_to_val",
    "normalize_mac",
    "raw_to_kelvin",
    "raw_to_percent",
]
