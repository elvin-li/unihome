"""WiZ Smart Lighting local UDP 38899 JSON protocol framing and discovery."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from unihome.platforms._lan_common import (
    SimpleDatagramProtocol,
    build_discovery_targets,
    norm_mac_compact,
)

DEFAULT_PORT = 38899

GET_SYSTEM_CONFIG_PAYLOAD: bytes = b'{"method":"getSystemConfig","params":{}}'
GET_PILOT_PAYLOAD: bytes = b'{"method":"getPilot","params":{}}'


class WizProtocolError(Exception):
    """Raised when a WiZ UDP frame is malformed or returns an error payload."""


@dataclass(slots=True)
class WizDiscoveryInfo:
    """Device summary aggregated from WiZ UDP ``getSystemConfig`` and ``getPilot`` replies."""

    host: str
    port: int = DEFAULT_PORT
    mac: str = ""
    model: str = ""
    module_name: str = ""
    fw_version: str = ""
    home_id: int | None = None
    room_id: int | None = None
    rssi: int | None = None
    pilot: dict[str, Any] = field(default_factory=dict)
    system_config: dict[str, Any] = field(default_factory=dict)


_DiscoveryProtocol = SimpleDatagramProtocol


def _opt_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def build_request(
    method: str,
    params: Mapping[str, Any] | None = None,
    *,
    req_id: int | None = None,
) -> bytes:
    """Serialize one compact WiZ UDP JSON request datagram."""
    if not params:
        if req_id is None:
            if method == "getPilot":
                return GET_PILOT_PAYLOAD
            if method == "getSystemConfig":
                return GET_SYSTEM_CONFIG_PAYLOAD
        m_json = f'"{method}"' if method.isalnum() else json.dumps(method)
        if req_id is None:
            return f'{{"method":{m_json},"params":{{}}}}'.encode()
        return f'{{"id":{int(req_id)},"method":{m_json},"params":{{}}}}'.encode()
    body: dict[str, Any] = {}
    if req_id is not None:
        body["id"] = int(req_id)
    body["method"] = method
    body["params"] = dict(params)
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def decode_json_message(raw: bytes | str) -> dict[str, Any]:
    """Decode a WiZ UDP JSON frame into a dict, raising :class:`WizProtocolError` on error."""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    if not text.strip():
        raise WizProtocolError("empty WiZ UDP response")
    try:
        msg = json.loads(text)
    except json.JSONDecodeError as exc:
        raise WizProtocolError(f"invalid WiZ JSON response: {exc}") from exc
    if not isinstance(msg, dict):
        raise WizProtocolError(f"expected WiZ JSON object, got {type(msg).__name__}")
    return msg


def validate_response(
    msg: Mapping[str, Any],
    *,
    expected_method: str | None = None,
) -> dict[str, Any]:
    """Validate a decoded WiZ JSON response dict and raise :class:`WizProtocolError` on errors."""
    err = msg.get("error")
    if isinstance(err, Mapping):
        code = err.get("code")
        desc = err.get("message") or str(err)
        raise WizProtocolError(f"WiZ error {code}: {desc}")
    if err is not None:
        raise WizProtocolError(f"WiZ error: {err}")
    method = msg.get("method")
    if expected_method is not None and method is not None and method != expected_method:
        raise WizProtocolError(
            f"unexpected WiZ method {method!r}, expected {expected_method!r}"
        )
    return msg if isinstance(msg, dict) else dict(msg)


def parse_response(
    raw: bytes | str | Mapping[str, Any],
    *,
    expected_method: str | None = None,
) -> dict[str, Any]:
    """Decode a WiZ UDP JSON response and raise :class:`WizProtocolError` on errors."""
    msg = raw if isinstance(raw, Mapping) else decode_json_message(raw)
    return validate_response(msg, expected_method=expected_method)


def _apply_reply(info: WizDiscoveryInfo, method: str, result: Mapping[str, Any]) -> None:
    raw_mac = result.get("mac")
    if raw_mac:
        info.mac = norm_mac_compact(raw_mac).lower()
    if method == "getSystemConfig":
        info.system_config = dict(result)
        module_name = str(result.get("moduleName") or "").strip()
        if module_name:
            info.module_name = module_name
            info.model = info.model or module_name
        fw_ver = str(result.get("fwVersion") or "").strip()
        if fw_ver:
            info.fw_version = fw_ver
        if "homeId" in result:
            info.home_id = _opt_int(result.get("homeId"))
        if "roomId" in result:
            info.room_id = _opt_int(result.get("roomId"))
    elif method == "getPilot":
        info.pilot = dict(result)
        if "rssi" in result:
            info.rssi = _opt_int(result.get("rssi"))


async def async_discover_wiz(
    hosts: Iterable[str] = (),
    port: int = DEFAULT_PORT,
    timeout: float = 1.4,
    *,
    create_datagram_endpoint: Callable[..., Awaitable[Any]] | None = None,
) -> list[WizDiscoveryInfo]:
    """Broadcast ``getSystemConfig`` and ``getPilot`` over UDP 38899 to discover WiZ lights."""
    loop = asyncio.get_running_loop()
    port_i = int(port)
    targets = build_discovery_targets(hosts)
    proto = _DiscoveryProtocol()
    endpoint_fn = create_datagram_endpoint or loop.create_datagram_endpoint
    transport, _ = await endpoint_fn(
        lambda: proto,
        local_addr=("0.0.0.0", 0),
        allow_broadcast=True,
    )
    try:
        for target in targets:
            with contextlib.suppress(OSError):
                transport.sendto(GET_SYSTEM_CONFIG_PAYLOAD, (target, port_i))
                transport.sendto(GET_PILOT_PAYLOAD, (target, port_i))
        await asyncio.sleep(max(0.02, float(timeout)))
    finally:
        transport.close()

    by_key: dict[str, WizDiscoveryInfo] = {}
    host_to_key: dict[str, str] = {}
    for raw, addr in proto.replies:
        try:
            msg = parse_response(raw)
        except WizProtocolError:
            continue
        method = str(msg.get("method") or "")
        result = msg.get("result")
        if method not in ("getSystemConfig", "getPilot") or not isinstance(result, Mapping):
            continue
        host = str(addr[0])
        reply_port = int(addr[1]) if len(addr) > 1 else port_i
        mac = norm_mac_compact(result.get("mac")).lower() if result.get("mac") else ""
        key = mac or host_to_key.get(host) or host
        info = by_key.get(key)
        if info is None and mac and host in host_to_key:
            prev_key = host_to_key[host]
            info = by_key.pop(prev_key, None)
        if info is None:
            info = WizDiscoveryInfo(host=host, port=reply_port, mac=mac)
        else:
            info.host = host
            if mac:
                info.mac = mac
        _apply_reply(info, method, result)
        final_key = info.mac or key
        by_key[final_key] = info
        host_to_key[host] = final_key
    return sorted(
        by_key.values(),
        key=lambda info: (info.host, info.port, info.mac),
    )
