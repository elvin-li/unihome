# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import ecosystems as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


async def _handle_router_ble_action(
    hass: HomeAssistant,
    connection: Any,
    msg: Mapping[str, Any],
    rt: Any,
    action: str,
) -> bool:
    raw_cfg = msg.get("config") or {}
    cfg_dir = getattr(getattr(hass, "config", None), "config_dir", None)
    kh = central_ssh_known_hosts(cfg_dir)
    rows = [dict(r) for r in (rt.option("ble_ssh_proxies") or ()) if isinstance(r, Mapping)]
    raw_host = str(msg.get("host") or raw_cfg.get("host") or "").strip()
    pid = str(msg.get("proxy_id") or raw_cfg.get("proxy_id") or "").strip()
    existing = next(
        (
            r
            for r in rows
            if (pid and str(r.get("proxy_id") or "").strip() == pid)
            or (raw_host and str(r.get("host") or "").strip() == raw_host)
        ),
        None,
    )

    ws_mod = sys.modules[__name__]
    cfg_cls: Any = ws_mod.RouterBleProxyConfig

    def _merged_cfg(*, default_port: int = 22) -> RouterBleProxyConfig:
        base = dict(existing or {})
        raw_port = msg.get("port") if msg.get("port") is not None else raw_cfg.get("port")
        port = int(raw_port) if raw_port is not None else int(base.get("port") or default_port)
        raw_pw = msg.get("password") if "password" in msg else raw_cfg.get("password")
        pw = _resolve_masked_secret(raw_pw, base.get("password"), keep=True) or ""
        host = raw_host or str(base.get("host") or "").strip()
        eff_pid = pid or str(base.get("proxy_id") or (f"router_ble:{host}" if host else "")).strip()
        raw_mode = msg.get("mode") if msg.get("mode") is not None else raw_cfg.get("mode")
        mode = str(raw_mode if raw_mode is not None else (base.get("mode") or "ssh_tunnel")).strip() or "ssh_tunnel"
        raw_lan_port = msg.get("lan_port") if msg.get("lan_port") is not None else raw_cfg.get("lan_port")
        lan_port = int(raw_lan_port) if raw_lan_port is not None else int(base.get("lan_port") or 18890)
        return cfg_cls.from_dict(
            {
                "proxy_id": eff_pid,
                "host": host,
                "port": port,
                "user": str(msg.get("user") or raw_cfg.get("user") or base.get("user") or "root").strip(),
                "password": pw,
                "key_path": str(msg.get("key_path") or raw_cfg.get("key_path") or base.get("key_path") or "").strip(),
                "name": str(msg.get("friendly_name") or msg.get("name") or raw_cfg.get("name") or base.get("name") or eff_pid).strip(),
                "room": str(msg.get("room") or raw_cfg.get("room") or base.get("room") or "").strip(),
                "enabled": bool(msg["enabled"]) if "enabled" in msg else bool(raw_cfg.get("enabled", base.get("enabled", True))),
                "control_enabled": (
                    bool(msg["control_enabled"])
                    if "control_enabled" in msg
                    else bool(raw_cfg.get("control_enabled", base.get("control_enabled", True)))
                ),
                "mode": mode,
                "lan_port": lan_port,
            },
            known_hosts=kh,
        ).validated()

    def _snapshot() -> list[dict[str, Any]]:
        mgr = getattr(rt, "router_ble", None)
        if mgr is not None and callable(getattr(mgr, "snapshot", None)):
            return list(mgr.snapshot())
        return [cfg_cls.from_dict(r, known_hosts=kh).redacted_dict() for r in rows]

    if action == "probe_router_ble":
        cfg = _merged_cfg()
        probe = await ws_mod.probe_router_ble_ssh(cfg)
        connection.send_result(msg["id"], probe.to_dict())
        return True

    if action == "save_router_ble":
        cfg = _merged_cfg()
        row = {
            "proxy_id": cfg.effective_id,
            "host": cfg.host,
            "port": cfg.port,
            "user": cfg.user,
            "password": cfg.password,
            "key_path": cfg.key_path,
            "name": cfg.name or cfg.effective_id,
            "room": cfg.room,
            "enabled": cfg.enabled,
            "control_enabled": cfg.control_enabled,
            "mode": cfg.mode,
            "lan_port": cfg.lan_port,
        }
        if existing is not None:
            idx = rows.index(existing)
            rows[idx] = row
        else:
            rows.append(row)
        if isinstance(getattr(rt, "applied_options", None), dict):
            rt.applied_options["ble_ssh_proxies"] = [dict(r) for r in rows]
        update_entry_options(hass, rt.entry, ble_ssh_proxies=rows)
        reload_fn = getattr(rt, "async_reload_router_ble_proxies", None)
        if callable(reload_fn):
            await reload_fn(rows)
        connection.send_result(
            msg["id"],
            {"ok": True, "proxy": cfg.redacted_dict(), "router_ble_proxies": _snapshot()},
        )
        return True

    if action == "remove_router_ble":
        if not pid and not raw_host:
            raise ValueError("proxy_id or host is required")
        next_rows = [
            r
            for r in rows
            if not (
                (pid and str(r.get("proxy_id") or "").strip() == pid)
                or (raw_host and str(r.get("host") or "").strip() == raw_host)
            )
        ]
        if len(next_rows) != len(rows):
            if isinstance(getattr(rt, "applied_options", None), dict):
                rt.applied_options["ble_ssh_proxies"] = [dict(r) for r in next_rows]
            update_entry_options(hass, rt.entry, ble_ssh_proxies=next_rows)
            rows = next_rows
        reload_fn = getattr(rt, "async_reload_router_ble_proxies", None)
        if callable(reload_fn):
            await reload_fn(rows)
        connection.send_result(
            msg["id"],
            {"ok": True, "removed": pid or raw_host, "router_ble_proxies": _snapshot()},
        )
        return True

    # restore_router_ble: disable proxy in config and restore stock miio_bt on the router
    cfg = _merged_cfg()
    if existing is not None:
        existing["enabled"] = False
        if isinstance(getattr(rt, "applied_options", None), dict):
            rt.applied_options["ble_ssh_proxies"] = [dict(r) for r in rows]
        update_entry_options(hass, rt.entry, ble_ssh_proxies=rows)
        reload_fn = getattr(rt, "async_reload_router_ble_proxies", None)
        if callable(reload_fn):
            try:
                await reload_fn(rows, restore_removed=False)
            except TypeError:
                await reload_fn(rows)
    res = await ws_mod.restore_router_ble_ssh(cfg)
    connection.send_result(msg["id"], {**res, "router_ble_proxies": _snapshot()})
    return True
_ESPHOME_PROXY_MESH_ACTIONS = frozenset({
    "scan_proxies",
    "enable_proxy",
    "add_proxy",
    "update_proxy",
    "remove_proxy",
    "test_proxy",
    "mesh_sync_keys",
    "ble_discover_join",
    "ble_discover",
    "ble_self_heal",
    "mesh_rotate_addr",
    "mesh_reconnect_gatt",
    "probe_router_ble",
    "save_router_ble",
    "remove_router_ble",
    "restore_router_ble",
})
_HA_CORE_CONFIG_NAMES = frozenset({
    "configuration.yaml",
    "automations.yaml",
    "scripts.yaml",
    "scenes.yaml",
    "customize.yaml",
    "secrets.yaml",
    "secrets.yml",
    "known_devices.yaml",
    "ui-lovelace.yaml",
})
_HA_RESERVED_SUBDIRS = frozenset({
    ".storage",
    "custom_components",
    "blueprints",
    "deps",
    "tts",
    "www",
})
_FORBIDDEN_EXTERNAL_YAML_ROOTS = (
    "/etc",
    "/private/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/System",
    "/proc",
    "/sys",
    "/dev",
    "/boot",
    "/root",
)
_FORBIDDEN_HOME_SUBDIRS = (".ssh", ".gnupg", ".aws", ".kube")
_RESOLVED_FORBIDDEN_ROOTS_CACHE: tuple[Path, ...] | None = None
def _resolved_forbidden_yaml_roots() -> tuple[Path, ...]:
    global _RESOLVED_FORBIDDEN_ROOTS_CACHE
    if _RESOLVED_FORBIDDEN_ROOTS_CACHE is not None:
        return _RESOLVED_FORBIDDEN_ROOTS_CACHE
    roots: list[Path] = []
    seen: set[Path] = set()
    for raw_root in _FORBIDDEN_EXTERNAL_YAML_ROOTS:
        lit = Path(raw_root)
        if lit not in seen:
            seen.add(lit)
            roots.append(lit)
        try:
            if lit.exists():
                res_root = lit.resolve()
                if res_root not in seen:
                    seen.add(res_root)
                    roots.append(res_root)
        except (OSError, RuntimeError):
            continue
    _RESOLVED_FORBIDDEN_ROOTS_CACHE = tuple(roots)
    return _RESOLVED_FORBIDDEN_ROOTS_CACHE
def _check_external_yaml_dir_safe(resolved: Path) -> None:
    if resolved == resolved.parent:
        raise ValueError("yaml_dir_outside_config_dir")
    try:
        home_resolved = Path.home().resolve()
    except (OSError, RuntimeError):
        home_resolved = None
    if home_resolved is not None:
        if resolved == home_resolved:
            raise ValueError("yaml_dir_outside_config_dir")
        for sub in _FORBIDDEN_HOME_SUBDIRS:
            forbidden_sub = (home_resolved / sub).resolve()
            if resolved == forbidden_sub or resolved.is_relative_to(forbidden_sub):
                raise ValueError("yaml_dir_outside_config_dir")
    for root in _resolved_forbidden_yaml_roots():
        if resolved == root or resolved.is_relative_to(root):
            raise ValueError("yaml_dir_outside_config_dir")
def _ha_allowlisted_external_dirs(hass: HomeAssistant) -> tuple[Path, ...]:
    raw = getattr(getattr(hass, "config", None), "allowlist_external_dirs", None)
    if not isinstance(raw, (set, frozenset, list, tuple)):
        return ()
    allowed: list[Path] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text:
            continue
        try:
            allowed.append(Path(text).resolve())
        except (OSError, RuntimeError):
            continue
    return tuple(allowed)
def _validate_esphome_yaml_dir(hass: HomeAssistant, raw_dir: str) -> str:
    raw = str(raw_dir or "").strip()
    if not raw:
        return ""
    cfg_dir = ha_config_dir(hass)
    if cfg_dir is None:
        raise ValueError("ha_config_dir_unavailable")
    root_resolved = cfg_dir.resolve()
    cand = Path(raw)
    resolved = cand.resolve() if cand.is_absolute() else (root_resolved / cand).resolve()
    if resolved == root_resolved:
        raise ValueError("yaml_dir_outside_config_dir")
    if not resolved.is_relative_to(root_resolved):
        allowed = _ha_allowlisted_external_dirs(hass)
        if not (
            cand.is_absolute()
            and any(resolved == p or resolved.is_relative_to(p) for p in allowed)
        ):
            raise ValueError("yaml_dir_outside_config_dir")
        _check_external_yaml_dir_safe(resolved)
        return str(resolved)
    rel = resolved.relative_to(root_resolved)
    if rel.parts and rel.parts[0] in _HA_RESERVED_SUBDIRS:
        raise ValueError("yaml_dir_reserved_ha_dir")
    return str(resolved)
def _validate_saved_esphome_yaml_dir(hass: HomeAssistant, raw_saved: str) -> str:
    """Validate an already-persisted ``esphome.yaml_dir``, permitting safe external dirs."""
    try:
        return _validate_esphome_yaml_dir(hass, raw_saved)
    except ValueError as err:
        if str(err) != "yaml_dir_outside_config_dir":
            raise
    raw = str(raw_saved or "").strip()
    cand = Path(raw)
    if not cand.is_absolute():
        raise ValueError("yaml_dir_outside_config_dir")
    cfg_dir = ha_config_dir(hass)
    if cfg_dir is None:
        raise ValueError("ha_config_dir_unavailable")
    root_resolved = cfg_dir.resolve()
    resolved = cand.resolve()
    if resolved == root_resolved or resolved.is_relative_to(root_resolved) or not resolved.is_dir():
        raise ValueError("yaml_dir_outside_config_dir")
    _check_external_yaml_dir_safe(resolved)
    return str(resolved)
def _resolve_esphome_yaml_action_dir(hass: HomeAssistant, esp_opt: Mapping[str, Any], raw_msg_dir: str) -> str:
    raw_saved = str(esp_opt.get("yaml_dir") or "").strip()
    saved_dir = ""
    saved_in_cfg = True
    if raw_saved:
        try:
            saved_dir = _validate_esphome_yaml_dir(hass, raw_saved)
        except ValueError as err:
            if str(err) != "yaml_dir_outside_config_dir":
                raise
            saved_dir = _validate_saved_esphome_yaml_dir(hass, raw_saved)
            saved_in_cfg = False
    req_raw = str(raw_msg_dir or "").strip()
    if saved_dir:
        if not req_raw:
            return saved_dir
        if saved_in_cfg:
            req_dir = _validate_esphome_yaml_dir(hass, req_raw)
            if not Path(req_dir).resolve().is_relative_to(Path(saved_dir).resolve()):
                raise ValueError("yaml_dir_outside_configured_dir")
            return req_dir
        cand = Path(req_raw)
        saved_resolved = Path(saved_dir).resolve()
        req_resolved = cand.resolve() if cand.is_absolute() else (saved_resolved / cand).resolve()
        if not req_resolved.is_relative_to(saved_resolved):
            raise ValueError("yaml_dir_outside_configured_dir")
        return str(req_resolved)
    yaml_dir = _validate_esphome_yaml_dir(hass, req_raw)
    if not yaml_dir:
        raise ValueError("yaml_dir_missing")
    return yaml_dir
def _reject_ha_core_yaml_filename(filename: str) -> None:
    name = Path(str(filename or "").strip()).name.lower()
    if name in _HA_CORE_CONFIG_NAMES:
        raise ValueError("ha_core_config_forbidden")
