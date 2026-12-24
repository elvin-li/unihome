# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import g2h as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


async def async_enable_g2h_ram_rtsp(
    host: str,
    *,
    user: str = "root",
    password: str = "",
    channel: str = "14",
    timeout: float = 25.0,
) -> dict[str, Any]:
    """Activate RTSP (:554) in G2H tmpfs RAM while keeping HomeKit & Aqara Cloud intact and flash untouched."""
    clean_host = _norm_host(host)
    if not clean_host:
        raise ValueError("G2H host is required")
    chan = str(channel or "14").lstrip("/") or "14"
    probe_url = f"rtsp://{clean_host}:554/{chan}"

    pre = await async_probe_rtsp(probe_url, timeout=1.0, method="OPTIONS")
    if pre.get("ok"):
        desc = await async_probe_rtsp(probe_url, timeout=1.5, method="DESCRIBE")
        return {
            "ok": True,
            "already_active": True,
            "host": clean_host,
            "rtsp_port": 554,
            "channel": chan,
            "codecs": desc.get("codecs") or [],
            "homekit_intact": True,
            "flash_written": False,
        }

    async with _G2HTelnetClient(clean_host, timeout=min(timeout, 8.0)) as cli:
        await cli.login(user=user, password=password)
        fs_chk = await cli.run("df /tmp/out | tail -n 1; [ -x /tmp/out/camera ] && echo BIN_OK")
        if "tmpfs" not in fs_chk or "BIN_OK" not in fs_chk:
            raise RuntimeError("G2H /tmp/out tmpfs layout check failed; aborting safely")

        await cli.run("[ -f /tmp/out/camera.orig ] || cp -p /tmp/out/camera /tmp/out/camera.orig")
        md5_out = await cli.run("md5sum /tmp/out/camera.orig | awk '{print $1}'")
        orig_md5 = md5_out.splitlines()[-1].strip() if md5_out else ""
        known = _G2H_KNOWN_OFFSETS.get(orig_md5)
        expected_md5 = ""

        verified_known = False
        if known is not None:
            task_off, irled_off, expected_md5 = known
            verify_cmd = (
                f"{_read_busybox_slice_cmd('/tmp/out/camera.orig', task_off - 16, 48, '/tmp/.uh_s1')}; "
                "echo __SEP__; "
                f"{_read_busybox_slice_cmd('/tmp/out/camera.orig', irled_off, 64, '/tmp/.uh_s2')}"
            )
            chunks = (await cli.run(verify_cmd, timeout=8.0)).split("__SEP__")
            if len(chunks) == 2:
                try:
                    w_task = base64.b64decode(re.sub(r"[^A-Za-z0-9+/=]", "", chunks[0]))
                    w_ir = base64.b64decode(re.sub(r"[^A-Za-z0-9+/=]", "", chunks[1]))
                    if (
                        len(w_task) == 48
                        and w_task[16 : 16 + len(_G2H_TASK_MIIO)] == _G2H_TASK_MIIO
                        and _G2H_TASK_BEFORE in w_task[:16]
                        and _G2H_TASK_AFTER in w_task[16 + len(_G2H_TASK_MIIO) :]
                        and len(w_ir) == 64
                        and w_ir[1 : 1 + len(_IRLED_ORIG_BODY)] == _IRLED_ORIG_BODY
                        and w_ir[_IRLED_TAIL_DELTA : _IRLED_TAIL_DELTA + len(_IRLED_TAIL_MARKER)] == _IRLED_TAIL_MARKER
                    ):
                        verified_known = True
                except Exception:
                    verified_known = False

        if not verified_known:
            b64_gz = await cli.run("busybox gzip -c /tmp/out/camera.orig | busybox base64", timeout=40.0)
            task_off, irled_off, expected_md5 = await run_blocking(None, _analyze_g2h_gz_b64, b64_gz)
            if orig_md5:
                _G2H_KNOWN_OFFSETS[orig_md5] = (task_off, irled_off, expected_md5)

        pre_ir = (await cli.run("cat /sys/class/gpio/gpio62/value 2>/dev/null")).strip()
        patch_cmd = build_g2h_busybox_patch_cmd(task_off, irled_off, expected_md5=expected_md5)
        await cli.run(patch_cmd, timeout=15.0)

        # G2H camera -M initializes DSP/HomeKit/sensors over ~5-10s before binding :554.
        rtsp_res: dict[str, Any] = {"ok": False}
        for _ in range(64):
            await asyncio.sleep(0.25)
            rtsp_res = await async_probe_rtsp(probe_url, timeout=1.0, method="OPTIONS")
            if rtsp_res.get("ok"):
                break

        if rtsp_res.get("ok") and pre_ir.endswith("1"):
            await cli.run(
                "echo out > /sys/class/gpio/gpio62/direction 2>/dev/null; "
                "echo 1 > /sys/class/gpio/gpio62/value 2>/dev/null"
            )

        ps_out = await cli.run("ps w | grep -E 'camera -M|ha_master|proxy_server|zigbee_agent' | grep -v grep")

    desc = await async_probe_rtsp(probe_url, timeout=2.0, method="DESCRIBE") if rtsp_res.get("ok") else rtsp_res
    return {
        "ok": bool(rtsp_res.get("ok")),
        "already_active": False,
        "host": clean_host,
        "rtsp_port": 554,
        "channel": chan,
        "orig_md5": orig_md5,
        "codecs": desc.get("codecs") or [],
        "homekit_intact": ("ha_master" in ps_out or "proxy_server" in ps_out) and "camera" in ps_out,
        "flash_written": False,
        "error": "" if rtsp_res.get("ok") else str(rtsp_res.get("error") or "RTSP port 554 did not open"),
    }
async def async_get_g2h_ir_led(
    host: str,
    *,
    user: str = "root",
    password: str = "",
    timeout: float = 4.0,
) -> dict[str, Any]:
    """Read G2H 940nm IR night-vision illuminator GPIO (``gpio62``) & IR-cut (``gpio78``)."""
    clean_host = _norm_host(host)
    if not clean_host:
        raise ValueError("G2H host is required")
    async with _G2HTelnetClient(clean_host, timeout=timeout) as cli:
        await cli.login(user=user, password=password)
        out = await cli.run(
            "echo ir=$(cat /sys/class/gpio/gpio62/value 2>/dev/null) "
            "cut=$(cat /sys/class/gpio/gpio78/value 2>/dev/null)",
            timeout=timeout,
        )
    return {
        "ok": True,
        "host": clean_host,
        "ir_on": "ir=1" in out,
        "night_mode": "cut=1" in out,
    }
async def async_set_g2h_ir_led(
    host: str,
    enabled: bool,
    *,
    user: str = "root",
    password: str = "",
    timeout: float = 4.0,
) -> dict[str, Any]:
    """Toggle G2H 940nm IR night-vision illuminator LEDs (``gpio62``) over Telnet."""
    clean_host = _norm_host(host)
    if not clean_host:
        raise ValueError("G2H host is required")
    val = "1" if enabled else "0"
    async with _G2HTelnetClient(clean_host, timeout=timeout) as cli:
        await cli.login(user=user, password=password)
        out = await cli.run(
            f"[ -d /sys/class/gpio/gpio62 ] || echo 62 > /sys/class/gpio/export 2>/dev/null; "
            f"echo out > /sys/class/gpio/gpio62/direction 2>/dev/null; "
            f"echo {val} > /sys/class/gpio/gpio62/value && "
            f"echo ir=$(cat /sys/class/gpio/gpio62/value 2>/dev/null) "
            f"cut=$(cat /sys/class/gpio/gpio78/value 2>/dev/null)",
            timeout=timeout,
        )
    return {
        "ok": True,
        "host": clean_host,
        "ir_on": "ir=1" in out,
        "night_mode": "cut=1" in out,
    }
async def async_restore_g2h_ram_binary(
    host: str,
    *,
    user: str = "root",
    password: str = "",
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Restore stock /tmp/out/camera.orig in G2H tmpfs RAM without touching flash."""
    clean_host = _norm_host(host)
    if not clean_host:
        raise ValueError("G2H host is required")
    async with _G2HTelnetClient(clean_host, timeout=min(timeout, 8.0)) as cli:
        await cli.login(user=user, password=password)
        out = await cli.run(
            "if [ -f /tmp/out/camera.orig ]; then "
            "cp -p /tmp/out/camera.orig /tmp/out/camera.restore && "
            "chmod +x /tmp/out/camera.restore && "
            "mv /tmp/out/camera.restore /tmp/out/camera && "
            "killall -9 camera && echo RESTORED; "
            "else echo NO_BACKUP; fi",
            timeout=8.0,
        )
        await asyncio.sleep(1.0)
        ps_out = await cli.run("ps w | grep -E 'camera -M|ha_master' | grep -v grep")
    restored = "RESTORED" in out or "NO_BACKUP" in out
    return {
        "ok": restored and "camera" in ps_out,
        "restored": "RESTORED" in out,
        "homekit_intact": "ha_master" in ps_out or "camera" in ps_out,
    }
def build_rtsp_url(
    *,
    host: str,
    port: int,
    path: str,
    username: str = "",
    password: str = "",
    scheme: str = "rtsp",
) -> str:
    """Build an RTSP/ONVIF URL with URL-escaped optional credentials."""
    clean_host = _norm_host(host)
    clean_path = "/" + str(path or "").lstrip("/") if path else ""
    auth = ""
    if username or password:
        auth = f"{quote(str(username), safe='')}:{quote(str(password), safe='')}@"
    return f"{scheme}://{auth}{clean_host}:{int(port)}{clean_path}"
async def async_fetch_aqara_pro_rtsp_urls(
    host: str,
    *,
    user: str = "root",
    password: str = "",
    channel: str = "1080p",
    timeout: float = 4.5,
) -> list[str]:
    """Read live per-boot RTSP Digest URLs from a Telnet-enabled G2H Pro / G3 without writing anything."""
    clean_host = _norm_host(host)
    if not clean_host:
        return []
    async with _G2HTelnetClient(clean_host, timeout=min(timeout, 4.5)) as cli:
        await cli.login(user=user, password=password)
        raw = await cli.run(
            "agetprop sys.camera_rtsp_url 2>/dev/null || getprop sys.camera_rtsp_url 2>/dev/null",
            timeout=4.0,
        )
    if not raw:
        return []

    urls: list[str] = []
    parsed: Any = None
    m_json = re.search(r"\{.*\}", raw, re.S)
    if m_json:
        with contextlib.suppress(Exception):
            parsed = json.loads(m_json.group(0))
    cand_map: dict[str, str] = {}
    if isinstance(parsed, Mapping):
        for k, v in parsed.items():
            if isinstance(v, str) and v.startswith("rtsp://"):
                cand_map[str(k).lower()] = v
    else:
        for u in re.findall(r"rtsp://[^\s\"']+", raw):
            seg = urlsplit(u).path.lstrip("/").lower() or "1080p"
            cand_map.setdefault(seg, u)

    def _rewrite(u: str) -> str:
        parts = urlsplit(u)
        path = parts.path or "/1080p"
        if parts.query:
            path = f"{path}?{parts.query}"
        return build_rtsp_url(
            host=clean_host,
            port=int(parts.port or 8554),
            path=path,
            username=parts.username or "",
            password=parts.password or "",
        )

    want_key = str(channel or "1080p").lstrip("/").lower()
    ordered_keys = [want_key, "1080p", "720p", "360p"]
    seen: set[str] = set()
    for k in ordered_keys + list(cand_map):
        if k in cand_map and k not in seen:
            seen.add(k)
            urls.append(_rewrite(cand_map[k]))
    return urls
def _extract_host(val: Any) -> str:
    if not isinstance(val, str):
        return ""
    text = val.strip()
    if "://" in text:
        parsed = urlsplit(text)
        if parsed.hostname:
            return parsed.hostname
    m = _IP_HOST_RE.search(text)
    return m.group(0) if m else ""
def _mac_from_dev(dev: Any) -> str:
    for c_kind, c_val in iter_pairs(getattr(dev, "connections", ())):
        if c_kind == "mac" and c_val:
            return _norm_mac_colon(c_val)
    return ""
def _mac_from_aqara_id(raw_id: str) -> str:
    m = _LUMI_ID_MAC_RE.match(str(raw_id or "").strip())
    if not m:
        return ""
    hex12 = m.group(1).upper()
    return ":".join(hex12[i : i + 2] for i in range(0, 12, 2))
def extract_g2h_hex4(
    row: Mapping[str, Any] | None = None,
    *,
    mac: str = "",
    name: str = "",
    sid: str = "",
) -> str:
    """Return lowercase 4-hex MAC tail from MAC, Aqara G2H name suffix, or source ID."""
    norm_mac = _norm_mac_colon(mac or str((row or {}).get("mac") or ""))
    if norm_mac:
        hex12 = norm_mac.replace(":", "")
        if len(hex12) == 12:
            return hex12[-4:].lower()
    raw_name = name or str((row or {}).get("name") or "")
    if raw_name and (hm := _HEX4_SUFFIX_RE.search(raw_name)):
        return hm.group(1).lower()
    raw_sid = sid or str((row or {}).get("id") or "")
    if raw_sid and (sm := _SLUG_MAC12_RE.search(raw_sid)):
        return sm.group(1).replace("_", "")[-4:].lower()
    return ""
def clean_camera_name(raw: str, *, kind: str = "", mac: str = "", model: str = "") -> str:
    """Return a clean user-facing camera name free of trailing MAC or raw mDNS suffixes."""
    cleaned = _STRIP_MAC_SUFFIX_RE.sub("", str(raw or "").strip()).strip()
    suffix = ""
    norm_mac = _norm_mac_colon(mac)
    if norm_mac:
        suffix = norm_mac.replace(":", "")[-4:].upper()
    if not suffix:
        hm = _HEX4_SUFFIX_RE.search(cleaned)
        if hm:
            suffix = hm.group(1).upper()
    model_low = str(model or "").lower()
    is_pro = kind == "aqara_rtsp" or model_low in _G2H_PRO_MODELS or "g2hpro" in cleaned.lower().replace("-", "").replace(" ", "")
    is_g2h = kind == "g2h_ram" or model_low in _G2H_MODELS or ("g2h" in cleaned.lower() and not is_pro)
    if not cleaned or _RAW_G2H_NAME_RE.match(cleaned):
        if is_pro:
            return f"Aqara G2H Pro ({suffix})" if suffix else "Aqara G2H Pro"
        if is_g2h:
            return f"Aqara G2H ({suffix})" if suffix else "Aqara G2H"
    return cleaned or "Camera"
async def async_probe_host_ports_with_liveness(
    host: str,
    ports: tuple[int, ...] = (23, 554, 8554),
    *,
    timeout: float = 0.45,
) -> tuple[set[int], bool]:
    """Return ``(open_ports, host_alive)`` on *host* (TCP RST proves Wi-Fi IP stack is online)."""
    clean = _norm_host(host)
    if not clean:
        return set(), False
    alive = False
    open_ports: set[int] = set()

    async def _chk(port: int) -> None:
        nonlocal alive
        p = int(port)
        try:
            async with asyncio.timeout(timeout):
                _reader, writer = await asyncio.open_connection(clean, p)
        except ConnectionRefusedError:
            alive = True
            return
        except (OSError, TimeoutError, RuntimeError):
            return
        alive = True
        open_ports.add(p)
        await safe_close_writer(writer)

    await asyncio.gather(*(_chk(p) for p in ports), return_exceptions=True)
    return open_ports, alive
async def async_probe_host_ports(
    host: str,
    ports: tuple[int, ...] = (23, 554, 8554),
    *,
    timeout: float = 0.45,
) -> set[int]:
    """Return subset of *ports* accepting TCP connections on *host*."""
    clean = _norm_host(host)
    if not clean:
        return set()

    async def _chk(port: int) -> int | None:
        p = int(port)
        return p if (await tcp_probe(clean, p, timeout=timeout)) is not None else None

    res = await asyncio.gather(*(_chk(p) for p in ports), return_exceptions=True)
    return {p for p in res if isinstance(p, int)}
_CAMERA_MDNS_TOKENS = (
    "g2h",
    "g3",
    "camera",
    "cam",
    "aqara",
    "ezviz",
    "hikvision",
    "rtsp",
    "cs-c",
    "ds-2cd",
)
def _is_likely_camera_mdns(stype: str, name: str, md_raw: str = "") -> bool:
    if stype in ("_rtsp._tcp.local.", "_ezviz._tcp.local."):
        return True
    hay = f"{name} {md_raw}".lower()
    compact = hay.replace("-", "").replace(" ", "")
    return any(tok in hay or tok in compact for tok in _CAMERA_MDNS_TOKENS)
def _decode_mdns_props(info: Any) -> dict[str, str]:
    raw_props = getattr(info, "properties", None) or {}
    return {
        (k.decode("utf-8", "ignore") if isinstance(k, (bytes, bytearray)) else str(k)): (
            v.decode("utf-8", "ignore") if isinstance(v, (bytes, bytearray)) else str(v)
        )
        for k, v in raw_props.items()
        if v is not None
    }
def _info_to_mdns_row(stype: str, name: str, info: Any) -> dict[str, Any] | None:
    if info is None:
        return None
    addrs = [socket.inet_ntoa(a) for a in (getattr(info, "addresses", ()) or ()) if len(a) == 4]
    if not addrs:
        return None
    props = _decode_mdns_props(info)
    return {
        "service_type": stype,
        "name": name.removesuffix(f".{stype}").rstrip("."),
        "server": str(getattr(info, "server", "") or "").rstrip("."),
        "port": int(getattr(info, "port", 0) or 0),
        "host": addrs[0],
        "props": props,
    }
def _collect_mdns_sync(zc: Any, service_types: tuple[str, ...], wait_s: float) -> list[dict[str, Any]]:
    import zeroconf as _zc_mod

    ServiceBrowser = _zc_mod.ServiceBrowser
    ServiceInfoCls = getattr(_zc_mod, "ServiceInfo", None)

    found: list[tuple[str, str]] = []

    class _Listener:
        def add_service(self, _zc: Any, stype: str, name: str) -> None:
            found.append((stype, name))

        def update_service(self, _zc: Any, stype: str, name: str) -> None:
            pass

        def remove_service(self, _zc: Any, stype: str, name: str) -> None:
            pass

    listener = _Listener()
    browsers = [ServiceBrowser(zc, st, listener) for st in service_types]
    try:
        time.sleep(wait_s)
    finally:
        for br in browsers:
            with contextlib.suppress(Exception):
                br.cancel()

    unique_found: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for stype, name in found:
        if (stype, name) not in seen:
            seen.add((stype, name))
            unique_found.append((stype, name))

    rows: list[dict[str, Any]] = []
    uncached: list[tuple[str, str]] = []
    has_cache = ServiceInfoCls is not None and getattr(zc, "cache", None) is not None
    for stype, name in unique_found:
        if has_cache:
            cached_info = None
            with contextlib.suppress(Exception):
                cand_info = ServiceInfoCls(stype, name)
                if cand_info.load_from_cache(zc):
                    cached_info = cand_info
            if cached_info is not None:
                props = _decode_mdns_props(cached_info)
                md_raw = str(props.get("md") or props.get("model") or "").strip()
                if stype in ("_hap._tcp.local.", "_aqara-setup._tcp.local.") and md_raw and not _is_likely_camera_mdns(stype, name, md_raw):
                    continue
                row = _info_to_mdns_row(stype, name, cached_info)
                if row is not None:
                    rows.append(row)
                    continue
        uncached.append((stype, name))

    if uncached:
        uncached.sort(key=lambda item: 0 if _is_likely_camera_mdns(item[0], item[1]) else 1)
        uncached = uncached[:24]
        deadline = time.monotonic() + min(2.0, max(0.8, float(wait_s)))
        executor = ThreadPoolExecutor(max_workers=min(6, len(uncached)))
        try:
            futs = {
                executor.submit(zc.get_service_info, stype, name, timeout=250): (stype, name)
                for stype, name in uncached
            }
            rem = max(0.05, deadline - time.monotonic())
            done, _ = wait_futures(futs.keys(), timeout=rem)
            for fut in done:
                stype, name = futs[fut]
                with contextlib.suppress(Exception):
                    row = _info_to_mdns_row(stype, name, fut.result())
                    if row is not None:
                        rows.append(row)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
    return rows
