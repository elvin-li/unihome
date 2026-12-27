"""Native Rust-backed ESPHome Native API (:6053) asyncio TCP client.

Replaces ``aioesphomeapi.APIClient`` using ``unihome_core`` framing/Noise ``NNpsk0``
and protobuf codecs together with ``EspHomeProxyClient``'s BLE proxy machinery.
"""
from __future__ import annotations



import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass
import json
import logging
import struct
import time
from typing import Any

from unihome.core.native import get_native_core
from unihome.transports.esphome_mesh.api import (
    _BLE_SUB_RAW_PAYLOAD,
    MSG_BLE_CONN_FREE_SUB_REQ,
    MSG_BLE_SUB_ADV_REQ,
    MSG_CONNECT_REQ,
    MSG_CONNECT_RESP,
    MSG_DEVICE_INFO_REQ,
    MSG_DEVICE_INFO_RESP,
    MSG_EXECUTE_SERVICE_REQ,
    MSG_LIST_ENTITIES_DONE,
    MSG_LIST_ENTITIES_REQ,
    MSG_LIST_ENTITIES_SERVICE_RESP,
    EspHomeApiError,
    EspHomeDeviceInfo as _BaseDeviceInfo,
    EspHomeProxyClient,
    pb_iter_views,
)

_LOG = logging.getLogger(__name__)
_NATIVE = get_native_core()

_DECODE_HELLO = _NATIVE.esphome_decode_hello
_DECODE_AUTH = _NATIVE.esphome_decode_auth
_DECODE_DEVICE_INFO = _NATIVE.esphome_decode_device_info
_DECODE_LIST_ENTITY = _NATIVE.esphome_decode_list_entity
_DECODE_ENTITY_STATE = _NATIVE.esphome_decode_entity_state

_ENCODE_HELLO = _NATIVE.esphome_encode_hello
_ENCODE_AUTH = _NATIVE.esphome_encode_auth
_ENCODE_GET_TIME_RESP = _NATIVE.esphome_encode_get_time_resp
_ENCODE_EXECUTE_SERVICE = _NATIVE.esphome_encode_execute_service
_ENCODE_SWITCH_CMD = _NATIVE.esphome_encode_switch_cmd
_ENCODE_NUMBER_CMD = _NATIVE.esphome_encode_number_cmd
_ENCODE_BUTTON_CMD = _NATIVE.esphome_encode_button_cmd
_ENCODE_SELECT_CMD = _NATIVE.esphome_encode_select_cmd
_ENCODE_TEXT_CMD = _NATIVE.esphome_encode_text_cmd
_ENCODE_LIGHT_CMD = _NATIVE.esphome_encode_light_cmd
_ENCODE_CLIMATE_CMD = _NATIVE.esphome_encode_climate_cmd
_ENCODE_COVER_CMD = _NATIVE.esphome_encode_cover_cmd
_ENCODE_FAN_CMD = _NATIVE.esphome_encode_fan_cmd
_ENCODE_LOCK_CMD = _NATIVE.esphome_encode_lock_cmd
_ENCODE_WATER_HEATER_CMD = _NATIVE.esphome_encode_water_heater_cmd

MSG_SUBSCRIBE_STATES_REQ = 20
MSG_BINARY_SENSOR_STATE_RESP = 21
MSG_COVER_STATE_RESP = 22
MSG_FAN_STATE_RESP = 23
MSG_LIGHT_STATE_RESP = 24
MSG_SENSOR_STATE_RESP = 25
MSG_SWITCH_STATE_RESP = 26
MSG_TEXT_SENSOR_STATE_RESP = 27
MSG_COVER_COMMAND_REQ = 30
MSG_FAN_COMMAND_REQ = 31
MSG_LIGHT_COMMAND_REQ = 32
MSG_SWITCH_COMMAND_REQ = 33
MSG_GET_TIME_REQ = 36
MSG_GET_TIME_RESP = 37
MSG_CLIMATE_STATE_RESP = 47
MSG_CLIMATE_COMMAND_REQ = 48
MSG_NUMBER_STATE_RESP = 50
MSG_NUMBER_COMMAND_REQ = 51
MSG_SELECT_STATE_RESP = 53
MSG_SELECT_COMMAND_REQ = 54
MSG_LOCK_STATE_RESP = 59
MSG_LOCK_COMMAND_REQ = 60
MSG_BUTTON_COMMAND_REQ = 62
MSG_TEXT_STATE_RESP = 98
MSG_TEXT_COMMAND_REQ = 99
MSG_EXECUTE_SERVICE_RESP = 131
MSG_WATER_HEATER_STATE_RESP = 133
MSG_WATER_HEATER_COMMAND_REQ = 134

_LIST_ENTITY_MSG_TYPES = frozenset({
    12, 13, 14, 15, 16, 17, 18,
    MSG_LIST_ENTITIES_SERVICE_RESP,
    46, 49, 52, 58, 61, 97, 132,
})

_STATE_MSG_TYPES = frozenset({
    MSG_BINARY_SENSOR_STATE_RESP,
    MSG_COVER_STATE_RESP,
    MSG_FAN_STATE_RESP,
    MSG_LIGHT_STATE_RESP,
    MSG_SENSOR_STATE_RESP,
    MSG_SWITCH_STATE_RESP,
    MSG_TEXT_SENSOR_STATE_RESP,
    MSG_CLIMATE_STATE_RESP,
    MSG_NUMBER_STATE_RESP,
    MSG_SELECT_STATE_RESP,
    MSG_LOCK_STATE_RESP,
    MSG_TEXT_STATE_RESP,
    MSG_WATER_HEATER_STATE_RESP,
})


@dataclass(frozen=True, slots=True)
class EspHomeDeviceInfo(_BaseDeviceInfo):
    """Full ESPHome DeviceInfoResponse metadata."""

    uses_password: bool = False
    compilation_time: str = ""
    model: str = ""
    has_deep_sleep: bool = False
    project_name: str = ""
    project_version: str = ""
    webserver_port: int = 0
    legacy_bluetooth_proxy_version: int = 0
    manufacturer: str = ""
    legacy_voice_assistant_version: int = 0
    suggested_area: str = ""
    voice_assistant_feature_flags: int = 0
    api_encryption_supported: bool = False


@dataclass(frozen=True, slots=True)
class UserServiceArg:
    """User service argument descriptor matching ``UserServiceArg`` contract."""

    name: str = ""
    type: int = 0


@dataclass(frozen=True, slots=True)
class UserService:
    """User service descriptor matching ``UserService`` contract."""

    name: str = ""
    key: int = 0
    args: tuple[UserServiceArg, ...] = ()
    supports_response: int = 0


@dataclass(slots=True)
class SensorInfo:
    object_id: str = ""
    key: int = 0
    name: str = ""
    icon: str = ""
    unit_of_measurement: str = ""
    accuracy_decimals: int = 0
    force_update: bool = False
    device_class: str = ""
    state_class: int = 0
    disabled_by_default: bool = False
    entity_category: int = 0
    device_id: int = 0


@dataclass(slots=True)
class TextSensorInfo:
    object_id: str = ""
    key: int = 0
    name: str = ""
    icon: str = ""
    disabled_by_default: bool = False
    entity_category: int = 0
    device_class: str = ""
    device_id: int = 0


@dataclass(slots=True)
class BinarySensorInfo:
    object_id: str = ""
    key: int = 0
    name: str = ""
    device_class: str = ""
    is_status_binary_sensor: bool = False
    disabled_by_default: bool = False
    icon: str = ""
    entity_category: int = 0
    device_id: int = 0


@dataclass(slots=True)
class SwitchInfo:
    object_id: str = ""
    key: int = 0
    name: str = ""
    icon: str = ""
    assumed_state: bool = False
    disabled_by_default: bool = False
    entity_category: int = 0
    device_class: str = ""
    device_id: int = 0


@dataclass(slots=True)
class NumberInfo:
    object_id: str = ""
    key: int = 0
    name: str = ""
    icon: str = ""
    min_value: float = 0.0
    max_value: float = 100.0
    step: float = 1.0
    disabled_by_default: bool = False
    entity_category: int = 0
    unit_of_measurement: str = ""
    mode: int = 0
    device_class: str = ""
    device_id: int = 0


@dataclass(slots=True)
class ButtonInfo:
    object_id: str = ""
    key: int = 0
    name: str = ""
    icon: str = ""
    disabled_by_default: bool = False
    entity_category: int = 0
    device_class: str = ""
    device_id: int = 0


@dataclass(slots=True)
class LightInfo:
    object_id: str = ""
    key: int = 0
    name: str = ""
    supported_color_modes: tuple[int, ...] = ()
    min_mireds: float = 0.0
    max_mireds: float = 0.0
    effects: tuple[str, ...] = ()
    disabled_by_default: bool = False
    icon: str = ""
    entity_category: int = 0
    device_id: int = 0


@dataclass(slots=True)
class SelectInfo:
    object_id: str = ""
    key: int = 0
    name: str = ""
    icon: str = ""
    options: tuple[str, ...] = ()
    disabled_by_default: bool = False
    entity_category: int = 0
    device_id: int = 0


@dataclass(slots=True)
class ClimateInfo:
    object_id: str = ""
    key: int = 0
    name: str = ""
    supports_current_temperature: bool = False
    supports_two_point_target_temperature: bool = False
    supported_modes: tuple[int, ...] = ()
    visual_min_temperature: float = 0.0
    visual_max_temperature: float = 0.0
    visual_target_temperature_step: float = 0.0
    supports_action: bool = False
    supported_fan_modes: tuple[int, ...] = ()
    supported_swing_modes: tuple[int, ...] = ()
    supported_custom_fan_modes: tuple[str, ...] = ()
    supported_presets: tuple[int, ...] = ()
    supported_custom_presets: tuple[str, ...] = ()
    disabled_by_default: bool = False
    icon: str = ""
    entity_category: int = 0
    visual_current_temperature_step: float = 0.0
    supports_current_humidity: bool = False
    supports_target_humidity: bool = False
    visual_min_humidity: float = 0.0
    visual_max_humidity: float = 0.0
    device_id: int = 0
    feature_flags: int = 0
    temperature_unit: int = 0


@dataclass(slots=True)
class CoverInfo:
    object_id: str = ""
    key: int = 0
    name: str = ""
    assumed_state: bool = False
    supports_position: bool = False
    supports_tilt: bool = False
    device_class: str = ""
    disabled_by_default: bool = False
    icon: str = ""
    entity_category: int = 0
    supports_stop: bool = False
    device_id: int = 0
    supports_stop_tilt: bool = False
    supports_toggle: bool = False


@dataclass(slots=True)
class FanInfo:
    object_id: str = ""
    key: int = 0
    name: str = ""
    supports_oscillation: bool = False
    supports_speed: bool = False
    supports_direction: bool = False
    supported_speed_count: int = 0
    disabled_by_default: bool = False
    icon: str = ""
    entity_category: int = 0
    supported_preset_modes: tuple[str, ...] = ()
    device_id: int = 0


@dataclass(slots=True)
class LockInfo:
    object_id: str = ""
    key: int = 0
    name: str = ""
    icon: str = ""
    disabled_by_default: bool = False
    entity_category: int = 0
    assumed_state: bool = False
    supports_open: bool = False
    requires_code: bool = False
    code_format: str = ""
    device_id: int = 0


@dataclass(slots=True)
class TextInfo:
    object_id: str = ""
    key: int = 0
    name: str = ""
    icon: str = ""
    disabled_by_default: bool = False
    entity_category: int = 0
    min_length: int = 0
    max_length: int = 255
    pattern: str = ""
    mode: int = 0
    device_id: int = 0


@dataclass(slots=True)
class WaterHeaterInfo:
    object_id: str = ""
    key: int = 0
    name: str = ""
    icon: str = ""
    disabled_by_default: bool = False
    entity_category: int = 0
    device_id: int = 0
    min_temperature: float = 0.0
    max_temperature: float = 0.0
    target_temperature_step: float = 0.0
    supported_modes: tuple[int, ...] = ()
    supported_features: int = 0
    temperature_unit: int = 0


@dataclass(slots=True)
class BinarySensorState:
    key: int = 0
    state: bool = False
    missing_state: bool = False
    device_id: int = 0


@dataclass(slots=True)
class CoverState:
    key: int = 0
    legacy_state: int = 0
    position: float = 0.0
    tilt: float = 0.0
    current_operation: int = 0
    device_id: int = 0


@dataclass(slots=True)
class FanState:
    key: int = 0
    state: bool = False
    oscillating: bool = False
    speed: int = 0
    direction: int = 0
    speed_level: int = 0
    preset_mode: str = ""
    device_id: int = 0


@dataclass(slots=True)
class LightState:
    key: int = 0
    state: bool = False
    brightness: float = 0.0
    color_mode: int = 0
    color_brightness: float = 0.0
    red: float = 0.0
    green: float = 0.0
    blue: float = 0.0
    white: float = 0.0
    color_temperature: float = 0.0
    cold_white: float = 0.0
    warm_white: float = 0.0
    effect: str = ""
    device_id: int = 0


@dataclass(slots=True)
class SensorState:
    key: int = 0
    state: float = 0.0
    missing_state: bool = False
    device_id: int = 0


@dataclass(slots=True)
class SwitchState:
    key: int = 0
    state: bool = False
    missing_state: bool = False
    device_id: int = 0


@dataclass(slots=True)
class TextSensorState:
    key: int = 0
    state: str = ""
    missing_state: bool = False
    device_id: int = 0


@dataclass(slots=True)
class ClimateState:
    key: int = 0
    mode: int = 0
    current_temperature: float = 0.0
    target_temperature: float = 0.0
    target_temperature_low: float = 0.0
    target_temperature_high: float = 0.0
    unused_legacy_away: bool = False
    action: int = 0
    fan_mode: int = 0
    swing_mode: int = 0
    custom_fan_mode: str = ""
    preset: int = 0
    custom_preset: str = ""
    current_humidity: float = 0.0
    target_humidity: float = 0.0
    device_id: int = 0
    missing_state: bool = False


@dataclass(slots=True)
class NumberState:
    key: int = 0
    state: float = 0.0
    missing_state: bool = False
    device_id: int = 0


@dataclass(slots=True)
class SelectState:
    key: int = 0
    state: str = ""
    missing_state: bool = False
    device_id: int = 0


@dataclass(slots=True)
class LockState:
    key: int = 0
    state: int = 0
    device_id: int = 0


@dataclass(slots=True)
class TextState:
    key: int = 0
    state: str = ""
    missing_state: bool = False
    device_id: int = 0


@dataclass(slots=True)
class WaterHeaterState:
    key: int = 0
    current_temperature: float = 0.0
    target_temperature: float = 0.0
    mode: int = 0
    device_id: int = 0
    state: int = 0
    target_temperature_low: float = 0.0
    target_temperature_high: float = 0.0
    missing_state: bool = False


_INFO_CLASS_MAP: dict[str, type[Any]] = {
    "sensor": SensorInfo,
    "text_sensor": TextSensorInfo,
    "binary_sensor": BinarySensorInfo,
    "switch": SwitchInfo,
    "number": NumberInfo,
    "button": ButtonInfo,
    "light": LightInfo,
    "select": SelectInfo,
    "climate": ClimateInfo,
    "cover": CoverInfo,
    "fan": FanInfo,
    "lock": LockInfo,
    "text": TextInfo,
    "water_heater": WaterHeaterInfo,
}

_STATE_CLASS_MAP: dict[str, type[Any]] = {
    "binary_sensor": BinarySensorState,
    "cover": CoverState,
    "fan": FanState,
    "light": LightState,
    "sensor": SensorState,
    "switch": SwitchState,
    "text_sensor": TextSensorState,
    "climate": ClimateState,
    "number": NumberState,
    "select": SelectState,
    "lock": LockState,
    "text": TextState,
    "water_heater": WaterHeaterState,
}


def _build_dc_from_dict(cls: type[Any], data: dict[str, Any]) -> Any:
    kw = {name: data[name] for name in cls.__dataclass_fields__ if name in data}
    return cls(**kw)


def _infer_service_arg_specs(data: dict[str, Any]) -> list[tuple[str, int]]:
    specs: list[tuple[str, int]] = []
    for k, v in data.items():
        if isinstance(v, bool):
            specs.append((k, 0))
        elif isinstance(v, int):
            specs.append((k, 1))
        elif isinstance(v, float):
            specs.append((k, 2))
        elif isinstance(v, str):
            specs.append((k, 3))
        elif isinstance(v, (list, tuple)) and v:
            first = v[0]
            if isinstance(first, bool):
                specs.append((k, 4))
            elif isinstance(first, int):
                specs.append((k, 5))
            elif isinstance(first, float):
                specs.append((k, 6))
            elif isinstance(first, str):
                specs.append((k, 7))
    return specs


class EspHomeNativeClient(EspHomeProxyClient):
    """Full ESPHome Native API client backed by Rust ``unihome_core`` codecs."""
    def __init__(
        self,
        host: str = "",
        port: int = 6053,
        *,
        address: str | None = None,
        password: str | None = None,
        noise_psk: str | None = None,
        name: str = "",
        client_info: str = "UniHome",
        on_raw_adv: Callable[[str, Any], None] | None = None,
        on_gatt_notify: Callable[[str, int, int, bytes], None] | None = None,
        on_disconnect: Callable[[str, str], None] | None = None,
        on_scanner_state: Callable[[str, int, int, int], None] | None = None,
        tracked_addrs: set[int] | frozenset[int] | Callable[[], set[int] | frozenset[int]] | None = None,
    ) -> None:
        eff_host = str(host or address or "").strip()
        super().__init__(
            eff_host,
            port,
            noise_psk=str(noise_psk or ""),
            name=name,
            client_info=client_info,
            on_raw_adv=on_raw_adv,
            on_gatt_notify=on_gatt_notify,
            on_disconnect=on_disconnect,
            on_scanner_state=on_scanner_state,
            tracked_addrs=tracked_addrs,
        )
        self.password = str(password or "")
        self.device_info_obj = EspHomeDeviceInfo(name=self.name, friendly_name=self.name)
        self._entities: list[Any] = []
        self._state_listeners: list[Callable[[Any], Any]] = []
        self._states_subscribed = False
        self._ble_adv_subscribed = False
        self._conn_free_subscribed = False
        self._pending_list_entities: asyncio.Future[tuple[list[Any], list[UserService]]] | None = None
        self._pending_exec_resp: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._exec_call_seq = 0
        self._api_major = 1
        self._api_minor = 10
        try:
            _gate_cls = getattr(get_native_core(), "NativeEsphomeEntityStateGate", None)
        except Exception:
            _gate_cls = None
        self._state_gate: Any = _gate_cls(1e-5, 2048) if callable(_gate_cls) else None
    def subscribe_bluetooth_le_raw_advertisements(
        self, cb: Callable[[Any], None]
    ) -> Callable[[], None]:
        unsub = super().subscribe_bluetooth_le_raw_advertisements(cb)
        if self._connected and not self._ble_adv_subscribed:
            self._ble_adv_subscribed = True
            self._send_packet(MSG_BLE_SUB_ADV_REQ, _BLE_SUB_RAW_PAYLOAD)
            self._arm_subscription_watchdog()
        return unsub
    def subscribe_bluetooth_connections_free(
        self, cb: Callable[[int, int], None]
    ) -> Callable[[], None]:
        unsub = super().subscribe_bluetooth_connections_free(cb)
        if self._connected and not self._conn_free_subscribed:
            self._conn_free_subscribed = True
            self._send_packet(MSG_BLE_CONN_FREE_SUB_REQ, b"")
        if self.connections_reported:
            with contextlib.suppress(Exception):
                cb(self.connections_free, self.connections_limit)
        return unsub
    # ---- packet dispatch & lifecycle ---------------------------------------

    def _dispatch_packet(self, msg_type: int, payload: bytes | memoryview) -> None:
        if msg_type == MSG_GET_TIME_REQ:
            resp = _ENCODE_GET_TIME_RESP(int(time.time()), "")
            self._spawn_bg(
                self._send_control_reply(MSG_GET_TIME_RESP, resp),
                name=f"esphome-time-{self.name}",
            )
            return

        if msg_type in _STATE_MSG_TYPES:
            if not self._state_listeners:
                return
            raw_bytes = payload if isinstance(payload, bytes) else bytes(payload)
            gate = getattr(self, "_state_gate", None)
            try:
                if gate is not None:
                    decoded = gate.decode_and_filter(msg_type, raw_bytes)
                else:
                    decoded = _DECODE_ENTITY_STATE(msg_type, raw_bytes)
            except ValueError:
                return
            if decoded is not None:
                cls = _STATE_CLASS_MAP.get(str(decoded.get("kind") or ""))
                if cls is not None:
                    st_obj = _build_dc_from_dict(cls, decoded)
                    for cb in tuple(self._state_listeners):
                        with contextlib.suppress(Exception):
                            cb(st_obj)
            return

        if msg_type in _LIST_ENTITY_MSG_TYPES:
            raw_bytes = payload if isinstance(payload, bytes) else bytes(payload)
            try:
                decoded = _DECODE_LIST_ENTITY(msg_type, raw_bytes, self._api_major, self._api_minor)
            except ValueError:
                return
            if decoded is None:
                return
            kind = str(decoded.get("kind") or "")
            if kind == "service":
                args = tuple(
                    UserServiceArg(name=str(a.get("name") or ""), type=int(a.get("type") or 0))
                    for a in (decoded.get("args") or ())
                )
                svc = UserService(
                    name=str(decoded.get("name") or ""),
                    key=int(decoded.get("key") or 0),
                    args=args,
                    supports_response=int(decoded.get("supports_response") or 0),
                )
                if svc.name:
                    self.services[svc.name] = svc
            else:
                cls = _INFO_CLASS_MAP.get(kind)
                if cls is not None:
                    self._entities.append(_build_dc_from_dict(cls, decoded))
            return

        if msg_type == MSG_LIST_ENTITIES_DONE:
            if self._pending_list_entities is not None and not self._pending_list_entities.done():
                self._pending_list_entities.set_result((list(self._entities), list(self.services.values())))
            if self._pending_list_services is not None and not self._pending_list_services.done():
                self._pending_list_services.set_result(True)
            return

        if msg_type == MSG_EXECUTE_SERVICE_RESP:
            call_id = 0
            success = True
            err_msg = ""
            resp_data = b""
            try:
                for fnum, wtype, val in pb_iter_views(payload):
                    if fnum == 1 and wtype == 0:
                        call_id = int(val)  # type: ignore[arg-type]
                    elif fnum == 2 and wtype == 0:
                        success = bool(val)
                    elif fnum == 3 and wtype == 2:
                        err_msg = bytes(val).decode("utf-8", "replace")  # type: ignore[arg-type]
                    elif fnum == 4 and wtype == 2:
                        resp_data = bytes(val)  # type: ignore[arg-type]
            except (ValueError, struct.error) as exc:
                _LOG.warning("esphome %s: dropping malformed EXECUTE_SERVICE_RESP: %s", self.name, exc)
                return
            fut = self._pending_exec_resp.pop(call_id, None)
            if fut is not None and not fut.done():
                if not success:
                    fut.set_exception(EspHomeApiError(err_msg or "service execution failed"))
                else:
                    fut.set_result({"call_id": call_id, "success": success, "response_data": resp_data})
            return

        super()._dispatch_packet(msg_type, payload)
    def _fail_pending(self, exc: Exception) -> None:
        if self._pending_list_entities is not None and not self._pending_list_entities.done():
            self._pending_list_entities.set_exception(exc)
        for fut in list(self._pending_exec_resp.values()):
            if not fut.done():
                fut.set_exception(exc)
        self._pending_exec_resp.clear()
        super()._fail_pending(exc)
    async def _close_impl(self, *, caller: asyncio.Task[Any] | None = None) -> None:
        self._states_subscribed = False
        self._ble_adv_subscribed = False
        self._conn_free_subscribed = False
        gate = getattr(self, "_state_gate", None)
        if gate is not None:
            gate.clear()
        await super()._close_impl(caller=caller)

    @property
    def _connection(self) -> Any:
        """Expose active transport handle for ``EspHomeManager.get_client`` liveness check."""
        return (self._writer if self._writer is not None else self._native_conn_id) if self._connected else None
    async def connect(self, timeout: float = 10.0, *, login: bool = True) -> EspHomeDeviceInfo:
        async with self._connect_lock:
            if (
                self._writer is not None
                or self._native_conn_id
                or self._connected
                or self._rx_task is not None
                or self._ping_task is not None
            ):
                await self._close_impl()
            self._session_gen += 1
            gen = self._session_gen
            self._reset_conn_fields()
            self._entities.clear()
            self.services.clear()
            self._states_subscribed = False
            self._ble_adv_subscribed = False
            self._conn_free_subscribed = False
            gate = getattr(self, "_state_gate", None)
            if gate is not None:
                gate.clear()
            try:
                hello_pb = _ENCODE_HELLO(self.client_info, 1, 10)
                hello_resp = await self._open_and_hello(hello_pb, timeout=timeout, gen=gen)
                hello = _DECODE_HELLO(hello_resp)
                api_maj = int(hello.get("api_version_major", 1))
                api_min = int(hello.get("api_version_minor", 10))
                server_name = str(hello.get("name") or self.name)
                for fnum, wtype, val in pb_iter_views(hello_resp):
                    if fnum == 5 and wtype == 0:
                        self.server_keepalive_interval = int(val)  # type: ignore[arg-type]
                self._api_major = api_maj
                self._api_minor = api_min

                authed = False
                if login and (api_maj, api_min) < (1, 10):
                    await self._authenticate(timeout=min(timeout, 5.0))
                    authed = True

                t_info = time.monotonic()
                info_raw = await self._request_one(MSG_DEVICE_INFO_REQ, b"", MSG_DEVICE_INFO_RESP, timeout=timeout)
                self._record_rtt((time.monotonic() - t_info) * 1000.0)
                dinfo = _DECODE_DEVICE_INFO(info_raw, api_maj, api_min)
                if login and not authed and bool(dinfo.get("uses_password")):
                    await self._authenticate(timeout=min(timeout, 5.0))

                dev_name = str(dinfo.get("name") or server_name or self.name)
                self.name = dev_name
                self.device_info_obj = EspHomeDeviceInfo(
                    uses_password=bool(dinfo.get("uses_password", False)),
                    name=dev_name,
                    friendly_name=str(dinfo.get("friendly_name") or dev_name),
                    mac_address=str(dinfo.get("mac_address") or ""),
                    esphome_version=str(dinfo.get("esphome_version") or ""),
                    compilation_time=str(dinfo.get("compilation_time") or ""),
                    model=str(dinfo.get("model") or ""),
                    has_deep_sleep=bool(dinfo.get("has_deep_sleep", False)),
                    project_name=str(dinfo.get("project_name") or ""),
                    project_version=str(dinfo.get("project_version") or ""),
                    webserver_port=int(dinfo.get("webserver_port") or 0),
                    legacy_bluetooth_proxy_version=int(dinfo.get("legacy_bluetooth_proxy_version") or 0),
                    manufacturer=str(dinfo.get("manufacturer") or ""),
                    legacy_voice_assistant_version=int(dinfo.get("legacy_voice_assistant_version") or 0),
                    bluetooth_proxy_feature_flags=int(
                        dinfo.get("bluetooth_proxy_feature_flags_compat")
                        or dinfo.get("bluetooth_proxy_feature_flags")
                        or 0
                    ),
                    suggested_area=str(dinfo.get("suggested_area") or ""),
                    voice_assistant_feature_flags=int(dinfo.get("voice_assistant_feature_flags") or 0),
                    bluetooth_mac_address=str(dinfo.get("bluetooth_mac_address") or ""),
                    api_encryption_supported=bool(dinfo.get("api_encryption_supported", False)),
                    api_version_major=api_maj,
                    api_version_minor=api_min,
                )
                if not self._native_conn_id:
                    self._ping_task = asyncio.create_task(self._ping_loop(gen), name=f"esphome-ping-{self.name}")
                self.last_error = ""
                return self.device_info_obj
            except Exception as exc:
                self.last_error = str(exc)
                await self._close_impl()
                raise EspHomeApiError(f"{self.name}: {exc}") from exc
            except BaseException:
                await self._close_impl()
                raise
    async def _authenticate(self, *, timeout: float = 5.0) -> None:
        auth_req = _ENCODE_AUTH(self.password)
        auth_resp = await self._request_one(MSG_CONNECT_REQ, auth_req, MSG_CONNECT_RESP, timeout=timeout)
        if _DECODE_AUTH(auth_resp):
            raise EspHomeApiError("invalid password")
    async def device_info(self) -> EspHomeDeviceInfo:
        return self.device_info_obj
    async def list_entities_services(self, timeout: float = 10.0) -> tuple[list[Any], list[UserService]]:
        self._entities.clear()
        self.services.clear()
        fut: asyncio.Future[tuple[list[Any], list[UserService]]] = asyncio.get_running_loop().create_future()
        self._supersede_future(self._pending_list_entities)
        self._pending_list_entities = fut
        try:
            await self._write_and_drain([(MSG_LIST_ENTITIES_REQ, b"")], timeout=timeout)
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            if self._pending_list_entities is fut:
                self._pending_list_entities = None
            if fut.done() and not fut.cancelled():
                fut.exception()
    def subscribe_states(self, on_state: Callable[[Any], Any]) -> Callable[[], None]:
        self._state_listeners.append(on_state)
        if self._connected and not self._states_subscribed:
            self._states_subscribed = True
            self._send_packet(MSG_SUBSCRIBE_STATES_REQ, b"")

        def _unsub() -> None:
            if on_state in self._state_listeners:
                self._state_listeners.remove(on_state)

        return _unsub
    # ---- synchronous non-blocking entity commands --------------------------

    def _invalidate_state_gate(self, key: int) -> None:
        gate = getattr(self, "_state_gate", None)
        if gate is not None:
            gate.invalidate_key(int(key) & 0xFFFFFFFF)

    def switch_command(self, key: int, state: bool) -> None:
        self._invalidate_state_gate(key)
        self._send_packet(MSG_SWITCH_COMMAND_REQ, _ENCODE_SWITCH_CMD(int(key), bool(state)))

    def number_command(self, key: int, state: float) -> None:
        self._invalidate_state_gate(key)
        self._send_packet(MSG_NUMBER_COMMAND_REQ, _ENCODE_NUMBER_CMD(int(key), float(state)))

    def button_command(self, key: int) -> None:
        self._send_packet(MSG_BUTTON_COMMAND_REQ, _ENCODE_BUTTON_CMD(int(key)))

    def select_command(self, key: int, state: str) -> None:
        self._invalidate_state_gate(key)
        self._send_packet(MSG_SELECT_COMMAND_REQ, _ENCODE_SELECT_CMD(int(key), str(state)))

    def text_command(self, key: int, state: str) -> None:
        self._invalidate_state_gate(key)
        self._send_packet(MSG_TEXT_COMMAND_REQ, _ENCODE_TEXT_CMD(int(key), str(state)))

    def light_command(
        self,
        key: int,
        *,
        state: bool | None = None,
        brightness: float | None = None,
        color_mode: int | None = None,
        color_brightness: float | None = None,
        rgb: tuple[float, float, float] | None = None,
        white: float | None = None,
        color_temperature: float | None = None,
        cold_white: float | None = None,
        warm_white: float | None = None,
        transition_length: float | int | None = None,
        flash_length: float | int | None = None,
        effect: str | None = None,
        device_id: int | None = None,
    ) -> None:
        self._invalidate_state_gate(key)
        params: dict[str, Any] = {}
        if state is not None:
            params["state"] = bool(state)
        for name, val in (
            ("brightness", brightness),
            ("color_brightness", color_brightness),
            ("white", white),
            ("color_temperature", color_temperature),
            ("cold_white", cold_white),
            ("warm_white", warm_white),
        ):
            if val is not None:
                params[name] = float(val)
        if rgb is not None:
            params["rgb"] = (float(rgb[0]), float(rgb[1]), float(rgb[2]))
        if color_mode is not None:
            params["color_mode"] = int(color_mode)
        if transition_length is not None:
            params["transition_length"] = (
                int(round(transition_length * 1000))
                if isinstance(transition_length, float)
                else int(transition_length)
            )
        if flash_length is not None:
            params["flash_length"] = (
                int(round(flash_length * 1000))
                if isinstance(flash_length, float)
                else int(flash_length)
            )
        if effect is not None:
            params["effect"] = str(effect)
        if device_id is not None:
            params["device_id"] = int(device_id)
        self._send_packet(MSG_LIGHT_COMMAND_REQ, _ENCODE_LIGHT_CMD(int(key), params))

    def climate_command(
        self,
        key: int,
        *,
        mode: int | None = None,
        target_temperature: float | None = None,
        target_temperature_low: float | None = None,
        target_temperature_high: float | None = None,
        fan_mode: int | None = None,
        swing_mode: int | None = None,
        custom_fan_mode: str | None = None,
        preset: int | None = None,
        custom_preset: str | None = None,
        target_humidity: float | None = None,
        device_id: int | None = None,
    ) -> None:
        self._invalidate_state_gate(key)
        params: dict[str, Any] = {}
        for name, val in (
            ("mode", mode),
            ("fan_mode", fan_mode),
            ("swing_mode", swing_mode),
            ("preset", preset),
            ("device_id", device_id),
        ):
            if val is not None:
                params[name] = int(val)
        for name, val in (
            ("target_temperature", target_temperature),
            ("target_temperature_low", target_temperature_low),
            ("target_temperature_high", target_temperature_high),
            ("target_humidity", target_humidity),
        ):
            if val is not None:
                params[name] = float(val)
        if custom_fan_mode is not None:
            params["custom_fan_mode"] = str(custom_fan_mode)
        if custom_preset is not None:
            params["custom_preset"] = str(custom_preset)
        self._send_packet(MSG_CLIMATE_COMMAND_REQ, _ENCODE_CLIMATE_CMD(int(key), params))

    def cover_command(
        self,
        key: int,
        *,
        legacy_command: int | None = None,
        position: float | None = None,
        tilt: float | None = None,
        stop: bool = False,
        stop_tilt: bool = False,
        toggle: bool = False,
        device_id: int | None = None,
    ) -> None:
        self._invalidate_state_gate(key)
        params: dict[str, Any] = {
            "stop": bool(stop),
            "stop_tilt": bool(stop_tilt),
            "toggle": bool(toggle),
        }
        if legacy_command is not None:
            params["legacy_command"] = int(legacy_command)
        if position is not None:
            params["position"] = float(position)
        if tilt is not None:
            params["tilt"] = float(tilt)
        if device_id is not None:
            params["device_id"] = int(device_id)
        self._send_packet(MSG_COVER_COMMAND_REQ, _ENCODE_COVER_CMD(int(key), params))

    def fan_command(
        self,
        key: int,
        *,
        state: bool | None = None,
        speed: int | None = None,
        oscillating: bool | None = None,
        direction: int | None = None,
        speed_level: int | None = None,
        preset_mode: str | None = None,
        device_id: int | None = None,
    ) -> None:
        self._invalidate_state_gate(key)
        params: dict[str, Any] = {}
        if state is not None:
            params["state"] = bool(state)
        if oscillating is not None:
            params["oscillating"] = bool(oscillating)
        for name, val in (
            ("speed", speed),
            ("direction", direction),
            ("speed_level", speed_level),
            ("device_id", device_id),
        ):
            if val is not None:
                params[name] = int(val)
        if preset_mode is not None:
            params["preset_mode"] = str(preset_mode)
        self._send_packet(MSG_FAN_COMMAND_REQ, _ENCODE_FAN_CMD(int(key), params))

    def lock_command(
        self,
        key: int,
        command: int,
        *,
        code: str | None = None,
        device_id: int | None = None,
    ) -> None:
        self._invalidate_state_gate(key)
        payload = _ENCODE_LOCK_CMD(
            int(key),
            int(command),
            str(code) if code is not None else None,
            int(device_id) if device_id is not None else None,
        )
        self._send_packet(MSG_LOCK_COMMAND_REQ, payload)

    def water_heater_command(
        self,
        key: int,
        *,
        mode: int | None = None,
        target_temperature: float | None = None,
        target_temperature_low: float | None = None,
        target_temperature_high: float | None = None,
        on: bool | None = None,
        away: bool | None = None,
        device_id: int | None = None,
    ) -> None:
        self._invalidate_state_gate(key)
        params: dict[str, Any] = {}
        if mode is not None:
            params["mode"] = int(mode)
        if device_id is not None:
            params["device_id"] = int(device_id)
        for name, val in (
            ("target_temperature", target_temperature),
            ("target_temperature_low", target_temperature_low),
            ("target_temperature_high", target_temperature_high),
        ):
            if val is not None:
                params[name] = float(val)
        if on is not None:
            params["on"] = bool(on)
        if away is not None:
            params["away"] = bool(away)
        self._send_packet(MSG_WATER_HEATER_COMMAND_REQ, _ENCODE_WATER_HEATER_CMD(int(key), params))

    async def execute_service(
        self,
        service: UserService | Any | str,
        data: dict[str, Any] | None = None,
        *,
        return_response: bool = False,
        timeout: float = 5.0,
    ) -> Any:
        svc = self.services.get(service) if isinstance(service, str) else service
        if svc is None or not self._connected:
            return False
        if svc.name == "send_mesh_pdu" and data:
            pdus = data.get("net_pdus")
            if isinstance(pdus, (list, tuple)) and pdus:
                return await self.send_adv_mesh_pdu(pdus)
            pdu = data.get("net_pdu")
            if isinstance(pdu, (bytes, bytearray)):
                return await self.send_adv_mesh_pdu(pdu)
            pdu_hex = str(data.get("pdu_hex") or "")
            if pdu_hex:
                return await self.send_adv_mesh_pdu(bytes.fromhex(pdu_hex))

        payload_dict = dict(data) if data else {}
        svc_args = getattr(svc, "args", None) or ()
        if svc_args:
            arg_specs = [(str(a.name), int(a.type)) for a in svc_args]
        else:
            arg_specs = _infer_service_arg_specs(payload_dict)

        call_id: int | None = None
        fut: asyncio.Future[dict[str, Any]] | None = None
        if return_response:
            self._exec_call_seq += 1
            call_id = self._exec_call_seq
            fut = asyncio.get_running_loop().create_future()
            self._pending_exec_resp[call_id] = fut

        req_pb = _ENCODE_EXECUTE_SERVICE(
            int(svc.key),
            arg_specs,
            json.dumps(payload_dict),
            call_id=call_id,
            return_response=bool(return_response),
            api_major=self._api_major,
            api_minor=self._api_minor,
        )
        try:
            await self._write_and_drain([(MSG_EXECUTE_SERVICE_REQ, req_pb)], timeout=timeout)
            if fut is not None:
                return await asyncio.wait_for(fut, timeout=timeout)
            return True
        finally:
            if call_id is not None:
                self._pending_exec_resp.pop(call_id, None)
