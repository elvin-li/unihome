"""WebSocket commands for SmartCore Omni-Gateway (HAP + Matter Bridge + Gemini Home)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant

from .common import _answer, make_ws_cmd


def _smartcore_mgr(rt: Any) -> Any:
    sc = getattr(rt, "smartcore", None)
    if sc is None:
        raise ValueError("smartcore manager unavailable")
    return sc


def _int_in_range(val: Any, name: str, lo: int, hi: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{name} must be an integer")
    if not (lo <= val <= hi):
        raise ValueError(f"{name} must be {lo}..{hi}")
    return val


@make_ws_cmd("unihome/smartcore_status", pass_rt=True)
async def ws_smartcore_status(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Return SmartCore status plus read-only legacy bridge & port probe info."""

    async def _work() -> dict[str, Any]:
        sc = _smartcore_mgr(rt)
        await sc.hap._async_load_store()
        await sc.matter._async_load_store()
        await sc.gemini._async_load_store()
        legacy_hap = await sc.hap.async_scan_legacy()
        hamh_installs = await sc.matter.async_scan_hamh()
        port_probe = await sc.matter.async_check_port(installations=hamh_installs)
        return {
            **sc.status(),
            "legacy_hap": legacy_hap,
            "hamh_installs": hamh_installs,
            "port_conflict": port_probe,
        }

    await _answer(connection, msg, _work, ((ValueError, "invalid_args"),))


@make_ws_cmd(
    "unihome/smartcore_hap_action",
    {
        vol.Required("action"): vol.In((
            "scan",
            "takeover",
            "rollback",
            "start",
            "stop",
            "create_bridge",
            "remove_bridge",
            "set_room_bridges",
            "sync_room_bridges",
            "plan_shards",
            "qr",
        )),
        vol.Optional("entry_id", default=""): str,
        vol.Optional("source", default="homeassistant_homekit"): vol.In((
            "homeassistant_homekit",
            "homebridge",
        )),
        vol.Optional("homebridge_dir", default=""): str,
        vol.Optional("bridge_name", default="UniHome SmartCore Bridge"): str,
        vol.Optional("port"): vol.Any(int, None),
        vol.Optional("pincode", default=""): str,
        vol.Optional("bridge_id", default=""): str,
        vol.Optional("room", default=""): str,
        vol.Optional("as_sub_bridge", default=False): bool,
        vol.Optional("enabled"): bool,
        vol.Optional("pause_primary"): vol.Any(bool, None),
    },
    pass_rt=True,
)
async def ws_smartcore_hap_action(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Control or migrate the SmartCore HAP bridge."""
    action = str(msg["action"])

    async def _work() -> dict[str, Any]:
        sc = _smartcore_mgr(rt)
        if action == "scan":
            return await sc.hap.async_scan_legacy(msg.get("homebridge_dir") or None)
        if action == "takeover":
            raw_port = msg.get("port")
            port_override = _int_in_range(raw_port, "port", 0, 65535) if raw_port is not None else None
            return await sc.hap.async_takeover(
                entry_id=(msg.get("entry_id") or "").strip() or None,
                source=str(msg.get("source") or "homeassistant_homekit"),
                homebridge_dir=(msg.get("homebridge_dir") or "").strip() or None,
                port_override=port_override,
            )
        if action == "rollback":
            return await sc.hap.async_rollback((msg.get("entry_id") or "").strip() or None)
        if action == "create_bridge":
            raw_port = msg.get("port")
            port = None if raw_port is None else _int_in_range(raw_port, "port", 0, 65535)
            if port == 0 and raw_port in ("", 0) and not msg.get("as_sub_bridge", False):
                port = None
            return await sc.hap.async_create_bridge(
                bridge_name=str(msg.get("bridge_name") or "UniHome SmartCore Bridge"),
                port=port,
                pincode=str(msg.get("pincode") or ""),
                room=str(msg.get("room") or ""),
                as_sub_bridge=bool(msg.get("as_sub_bridge", False)),
            )
        if action == "remove_bridge":
            return await sc.hap.async_remove_bridge(str(msg.get("bridge_id") or ""))
        if action == "set_room_bridges":
            enabled = bool(msg.get("enabled", False))
            raw_pause = msg.get("pause_primary")
            pause_primary = None if raw_pause is None else bool(raw_pause)
            return await sc.hap.async_set_room_bridges(
                enabled=enabled,
                pause_primary=pause_primary,
            )
        if action == "sync_room_bridges":
            return await sc.hap.async_set_room_bridges(enabled=True)
        if action == "start":
            return await sc.hap.async_ensure_started()
        if action == "stop":
            await sc.hap.async_user_stop()
            return {"ok": True, **sc.hap.status()}
        if action == "plan_shards":
            return await sc.hap.async_plan_auto_shards()
        if action == "qr":
            await sc.hap._async_load_store()
            st = sc.hap.status()
            return {
                "ok": True,
                "setup_uri": st.get("setup_uri", ""),
                "setup_qr_svg": st.get("setup_qr_svg", ""),
            }
        raise ValueError(f"unsupported hap action {action}")

    await _answer(connection, msg, _work, ((ValueError, "invalid_args"),))


@make_ws_cmd(
    "unihome/smartcore_matter_action",
    {
        vol.Required("action"): vol.In((
            "scan_hamh",
            "import_hamh",
            "check_port",
            "start",
            "stop",
            "open_commissioning",
            "revoke_commissioning",
            "remove_fabric",
            "update_filter",
            "qr",
        )),
        vol.Optional("bridge_id", default=""): str,
        vol.Optional("storage_path", default=""): str,
        vol.Optional("port"): vol.Any(int, None),
        vol.Optional("http_port", default=8482): int,
        vol.Optional("timeout_secs", default=300): int,
        vol.Optional("passcode"): vol.Any(int, None),
        vol.Optional("discriminator"): vol.Any(int, None),
        vol.Optional("fabric_index"): vol.Any(int, None),
        vol.Optional("strip_global_ipv6"): vol.Any(bool, None),
        vol.Optional("node_label", default=""): str,
        vol.Optional("filter", default=dict): dict,
    },
    pass_rt=True,
)
async def ws_smartcore_matter_action(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Configure, migrate from HAMH, or inspect SmartCore Matter Bridge."""
    action = str(msg["action"])

    async def _work() -> dict[str, Any]:
        sc = _smartcore_mgr(rt)
        extras = [str(msg["storage_path"])] if str(msg.get("storage_path") or "").strip() else ()
        if action == "scan_hamh":
            installs = await sc.matter.async_scan_hamh(extras)
            return {"ok": True, "installs": installs}
        if action == "import_hamh":
            return await sc.matter.async_import_hamh(
                bridge_id=str(msg.get("bridge_id") or "").strip(),
                storage_path=str(msg.get("storage_path") or "").strip(),
            )
        if action == "check_port":
            raw_port = msg.get("port")
            raw_http = msg.get("http_port")
            return await sc.matter.async_check_port(
                port=_int_in_range(raw_port, "port", 0, 65535) if raw_port is not None else None,
                http_port=_int_in_range(8482 if raw_http is None else raw_http, "http_port", 1, 65535),
                extra_paths=extras,
            )
        if action == "start":
            overrides: dict[str, Any] = {}
            if msg.get("port") is not None:
                overrides["listen_port"] = _int_in_range(msg["port"], "port", 0, 65535)
            if str(msg.get("node_label") or "").strip():
                overrides["node_label"] = str(msg["node_label"]).strip()
            if msg.get("strip_global_ipv6") is not None:
                overrides["strip_global_ipv6"] = bool(msg["strip_global_ipv6"])
            if msg.get("passcode") is not None:
                overrides["passcode"] = _int_in_range(msg["passcode"], "passcode", 1, 99_999_998)
            if msg.get("discriminator") is not None:
                overrides["discriminator"] = _int_in_range(msg["discriminator"], "discriminator", 0, 4095)
            return await sc.matter.async_start(overrides or None)
        if action == "stop":
            await sc.matter.async_user_stop()
            return {"ok": True, **sc.matter.status()}
        if action == "open_commissioning":
            raw_to = msg.get("timeout_secs")
            raw_pin = msg.get("passcode")
            raw_disc = msg.get("discriminator")
            return await sc.matter.async_open_commissioning_window(
                timeout_secs=_int_in_range(300 if raw_to is None else raw_to, "timeout_secs", 1, 65535),
                passcode=_int_in_range(raw_pin, "passcode", 1, 99_999_998) if raw_pin is not None else None,
                discriminator=_int_in_range(raw_disc, "discriminator", 0, 4095) if raw_disc is not None else None,
            )
        if action == "revoke_commissioning":
            return await sc.matter.async_revoke_commissioning_window()
        if action == "remove_fabric":
            fidx = msg.get("fabric_index")
            if fidx is None:
                raise ValueError("fabric_index is required")
            return await sc.matter.async_remove_fabric(_int_in_range(fidx, "fabric_index", 1, 254))
        if action == "update_filter":
            raw_f = msg.get("filter")
            if not isinstance(raw_f, Mapping):
                raise ValueError("filter must be an object")
            return await sc.matter.async_update_filter(raw_f)
        if action == "qr":
            await sc.matter._async_load_store()
            return {"ok": True, "pairing": sc.matter.status().get("pairing") or {}}
        raise ValueError(f"unsupported matter action {action}")

    await _answer(connection, msg, _work, ((ValueError, "invalid_args"),))


@make_ws_cmd(
    "unihome/smartcore_gemini_action",
    {
        vol.Required("action"): vol.In((
            "status",
            "save",
            "sync_graph",
            "test_fast_intent",
            "command",
            "undo",
        )),
        vol.Optional("config", default=dict): dict,
        vol.Optional("text", default=""): str,
        vol.Optional("lang", default="zh"): str,
        vol.Optional("dry_run", default=False): bool,
        vol.Optional("undo_token", default=""): str,
    },
    pass_rt=True,
)
async def ws_smartcore_gemini_action(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Configure and query the Rust SmartCore Gemini Home semantic hub."""
    action = str(msg["action"])

    async def _work() -> dict[str, Any]:
        sc = _smartcore_mgr(rt)
        if action == "status":
            await sc.gemini._async_load_store()
            return {"ok": True, **sc.gemini.status()}
        if action == "save":
            cfg = msg.get("config") or {}
            if not isinstance(cfg, Mapping):
                raise ValueError("config must be a mapping")
            res = await sc.gemini.async_save_config(cfg)
            return {"ok": True, **res}
        if action == "sync_graph":
            return {"ok": True, **(await sc.gemini.async_sync_graph())}
        if action == "test_fast_intent":
            txt = str(msg.get("text") or "").strip()
            if not txt:
                raise ValueError("text is required")
            if len(txt) > 2000:
                raise ValueError("text exceeds maximum length (2000)")
            res = await sc.gemini.async_process_command(
                txt, lang=str(msg.get("lang") or "zh"), skip_llm=True, dry_run=True
            )
            return {"ok": True, **res}
        if action == "command":
            txt = str(msg.get("text") or "").strip()
            if not txt:
                raise ValueError("text is required")
            if len(txt) > 2000:
                raise ValueError("text exceeds maximum length (2000)")
            res = await sc.gemini.async_process_command(
                txt,
                lang=str(msg.get("lang") or "zh"),
                skip_llm=False,
                dry_run=bool(msg.get("dry_run", False)),
            )
            return {"ok": True, **res}
        if action == "undo":
            return await sc.gemini.async_undo_last(str(msg.get("undo_token") or ""))
        raise ValueError(f"unsupported gemini action {action}")

    await _answer(connection, msg, _work, ((ValueError, "invalid_args"),))


SMARTCORE_COMMANDS = (
    ws_smartcore_status,
    ws_smartcore_hap_action,
    ws_smartcore_matter_action,
    ws_smartcore_gemini_action,
)

__all__ = [
    "SMARTCORE_COMMANDS",
    "ws_smartcore_gemini_action",
    "ws_smartcore_hap_action",
    "ws_smartcore_matter_action",
    "ws_smartcore_status",
]
