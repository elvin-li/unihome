# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'mesh_provision' == '__init__' else _il.import_module('.mesh_provision', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class RouterMiioCloudRpc:
    """Persistent SSH -> Lua TCP bridge to router ``miio_client`` ``127.0.0.1:54322``."""

    def __init__(
        self,
        ssh_cfg: CentralSshConfig,
        *,
        connect_timeout: float = 10.0,
    ) -> None:
        self._cfg = ssh_cfg.validated()
        self._connect_timeout = max(3.0, float(connect_timeout))
        self._proc: asyncio.subprocess.Process | None = None
        self._askpass_path: str | None = None
        self._lock = asyncio.Lock()
        self._next_id = int(time.time() * 1000) & 0x0FFFFFFF

    @classmethod
    def from_router_config(cls, raw: Mapping[str, Any], **kwargs: Any) -> RouterMiioCloudRpc:
        """Build from a router proxy or central SSH config mapping."""
        timeout_raw = raw.get("connect_timeout")
        cfg_dict: dict[str, Any] = {
            "host": raw.get("host") or raw.get("ssh_host") or "",
            "port": raw.get("port") or raw.get("ssh_port") or 22,
            "user": raw.get("user") or raw.get("username") or raw.get("ssh_user") or "root",
            "password": raw.get("password") or raw.get("ssh_password") or "",
            "key_path": raw.get("key_path") or raw.get("key_file") or raw.get("ssh_key_file") or "",
            "known_hosts": raw.get("known_hosts") or "",
        }
        if timeout_raw is not None:
            cfg_dict["connect_timeout"] = timeout_raw
        elif "connect_timeout" in kwargs:
            cfg_dict["connect_timeout"] = kwargs["connect_timeout"]
        cfg = CentralSshConfig.from_dict(cfg_dict)
        return cls(cfg, **kwargs)

    async def __aenter__(self) -> RouterMiioCloudRpc:
        await self.connect()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()

    async def _cleanup_askpass(self) -> None:
        ap, self._askpass_path = self._askpass_path, None
        if ap:
            await asyncio.to_thread(_remove_askpass, ap)

    def _cleanup_askpass_sync(self) -> None:
        ap, self._askpass_path = self._askpass_path, None
        if ap:
            _remove_askpass(ap)

    async def _spawn_once(self, *, legacy_rsa: bool) -> asyncio.subprocess.Process:
        await self._cleanup_askpass()
        argv = _base_ssh_argv(self._cfg, legacy_rsa=legacy_rsa)
        argv.extend([f"{self._cfg.user}@{self._cfg.host}", f"lua -e {_shell_quote(_LUA_RPC_BRIDGE)}"])
        askpass_holder: list[str] = []
        askpass_cancel = threading.Event()
        try:
            env = await asyncio.to_thread(
                _prepare_ssh_env,
                self._cfg.password,
                self._cfg.known_hosts,
                askpass_holder,
                cancel_event=askpass_cancel,
            )
            self._askpass_path = askpass_holder[-1] if askpass_holder else None
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except BaseException:
            askpass_cancel.set()
            ap = self._askpass_path or (askpass_holder[-1] if askpass_holder else None)
            self._askpass_path = None
            if ap:
                await finish_cleanup(asyncio.to_thread(_remove_askpass, ap))
            raise
        return proc

    async def _connect_locked(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            return
        self._proc = await self._spawn_once(legacy_rsa=False)

    async def connect(self) -> None:
        async with self._lock:
            await self._connect_locked()

    async def _restart_legacy_rsa(self) -> None:
        await self._close_proc()
        self._proc = await self._spawn_once(legacy_rsa=True)

    async def _close_proc(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.stdin is not None and not proc.stdin.is_closing():
            with contextlib.suppress(Exception):
                proc.stdin.write_eof()
        await kill_process(proc, terminate_timeout=1.5)

    async def _close_resources(self) -> None:
        try:
            await self._close_proc()
        finally:
            await self._cleanup_askpass()

    async def close(self) -> None:
        async with self._lock:
            try:
                await finish_cleanup(self._close_resources(), grace=2.5)
            finally:
                self._cleanup_askpass_sync()

    async def call(self, method: str, params: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
        """Execute one Xiaomi Cloud JSON-RPC call via router ``127.0.0.1:54322``."""
        async with self._lock:
            last_err: Exception | None = None
            for attempt in range(2):
                await self._connect_locked()
                proc = self._proc
                if proc is None or proc.stdin is None or proc.stdout is None:
                    raise RuntimeError("router cloud RPC bridge unavailable")
                self._next_id += 1
                req_id = self._next_id
                wire = json.dumps({"id": req_id, "method": method, "params": params}, separators=(",", ":")) + "\n"
                try:
                    proc.stdin.write(wire.encode("utf-8"))
                    await asyncio.wait_for(proc.stdin.drain(), timeout=min(5.0, timeout))
                    while True:
                        raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=timeout)
                        if not raw_line:
                            err_bytes = b""
                            if proc.stderr is not None:
                                with contextlib.suppress(Exception):
                                    err_bytes = await asyncio.wait_for(proc.stderr.read(4096), timeout=1.0)
                            err_text = err_bytes.decode("utf-8", "replace").strip()
                            raise RuntimeError(err_text or f"router miio_client EOF on {method}")
                        line = raw_line.decode("utf-8", "replace").strip()
                        if not line:
                            continue
                        resp = json.loads(line)
                        if not isinstance(resp, dict):
                            continue
                        if resp.get("id") != req_id:
                            continue
                        await self._cleanup_askpass()
                        if "error" in resp and resp["error"] is not None:
                            raise RuntimeError(f"{method} cloud error: {resp['error']}")
                        res = resp.get("result")
                        if isinstance(res, dict):
                            return res
                        if method == "_sync.ble_mesh_provision_done" and res is not None:
                            return {"ok": True, "result": res}
                        raise RuntimeError(f"{method} invalid result: {res!r}")
                except asyncio.CancelledError:
                    self._cleanup_askpass_sync()
                    await finish_cleanup(self._close_resources(), grace=2.5)
                    raise
                except Exception as exc:
                    last_err = exc
                    if attempt == 0 and needs_legacy_rsa(str(exc)):
                        await self._restart_legacy_rsa()
                        continue
                    self._cleanup_askpass_sync()
                    await finish_cleanup(self._close_resources(), grace=2.5)
                    raise
            raise last_err or RuntimeError(f"router cloud RPC {method} failed")
def _shell_quote(arg: str) -> str:
    return "'" + arg.replace("'", "'\"'\"'") + "'"
def _find_cccd_handle(ch: Any) -> int:
    direct = int(getattr(ch, "cccd_handle", 0) or 0)
    if direct:
        return direct
    for desc in getattr(ch, "descriptors", ()) or ():
        if str(getattr(desc, "uuid", "")).lower() == CCCD_UUID:
            h = int(getattr(desc, "handle", 0) or 0)
            if h:
                return h
    return 0
class _GattNotifyDispatcher:
    """Central per-client GATT notify router keyed by ``addr_int``."""

    def __init__(self, orig_notify: Callable[[str, int, int, bytes], Any] | None) -> None:
        self.orig_notify = orig_notify
        self.sessions: dict[int, EspHomeGattSession] = {}

    def __call__(self, proxy_name: str, dev_addr: int, handle: int, data: bytes) -> None:
        sess = self.sessions.get(dev_addr)
        if sess is not None:
            sess._handle_notify(handle, data)
            return
        if callable(self.orig_notify):
            self.orig_notify(proxy_name, dev_addr, handle, data)
class EspHomeGattSession:
    """Managed GATT ``0xFE95`` session tunneled through an `EspHomeProxyPool` client."""

    def __init__(
        self,
        pool: Any,
        proxy_key: str,
        mac: str,
        *,
        address_type: int = 0,
        client: Any | None = None,
    ) -> None:
        self._pool = pool
        self.proxy_key = str(proxy_key)
        self.mac = _norm_mac(mac)
        self._addr_int = _mac_to_int(self.mac)
        self._address_type = int(address_type) & 0xFF
        self._client = client
        self.mtu: int = 23
        self._h_ctrl: int = 0
        self._h_auth: int = 0
        self._ctrl_cccd: int = 0
        self._auth_cccd: int = 0
        self._ctrl_with_rsp: bool = True
        self._auth_with_rsp: bool = False
        self._dispatcher: _GattNotifyDispatcher | None = None
        self._on_control: Callable[[bytes], None] | None = None
        self._on_auth: Callable[[bytes], None] | None = None
        self._on_disconnect: Callable[[], None] | None = None
        self._connected: bool = False

    def _resolve_client(self) -> Any:
        if self._client is not None:
            return self._client
        clients = getattr(self._pool, "_clients", None)
        if isinstance(clients, Mapping):
            self._client = clients.get(self.proxy_key)
        return self._client

    def _handle_notify(self, handle: int, data: bytes) -> None:
        if handle == 0 and not data:
            self._connected = False
            if self._on_disconnect is not None:
                with contextlib.suppress(Exception):
                    self._on_disconnect()
            return
        if handle == self._h_ctrl and self._on_control is not None:
            self._on_control(bytes(data))
        elif handle == self._h_auth and self._on_auth is not None:
            self._on_auth(bytes(data))

    def _dispatch_notify(self, _proxy_name: str, dev_addr: int, handle: int, data: bytes) -> None:
        if dev_addr == self._addr_int:
            self._handle_notify(handle, data)

    async def connect(self, *, timeout: float = 15.0) -> int:
        client = self._resolve_client()
        if client is None or not getattr(client, "connected", False):
            raise RuntimeError(f"ESPHome proxy {self.proxy_key} is not connected")
        if int(getattr(client, "connections_free", 0) or 0) <= 0:
            raise RuntimeError(f"ESPHome proxy {self.proxy_key} has no free BLE connection slots")

        lock = getattr(self._pool, "_connect_lock", None)
        if lock is not None:
            async with lock:
                return await self._connect_locked(client, timeout=timeout)
        return await self._connect_locked(client, timeout=timeout)

    async def _connect_locked(self, client: Any, *, timeout: float) -> int:
        mtu = await client.ble_connect(
            self._addr_int,
            address_type=self._address_type,
            use_cache=False,
            timeout=timeout,
        )
        self._connected = True
        try:
            self.mtu = max(23, int(mtu or 23))
            services = await client.ble_get_services(self._addr_int, timeout=10.0)
            h_ctrl = h_auth = ctrl_cccd = auth_cccd = 0
            ctrl_props = auth_props = 0
            for svc in services:
                if str(getattr(svc, "uuid", "")).lower() != MI_SERVICE_UUID:
                    continue
                for ch in getattr(svc, "characteristics", ()) or ():
                    cu = str(getattr(ch, "uuid", "")).lower()
                    props = int(getattr(ch, "properties", 0) or 0)
                    if cu == MI_CONTROL_UUID:
                        h_ctrl = int(getattr(ch, "handle", 0) or 0)
                        ctrl_cccd = _find_cccd_handle(ch)
                        ctrl_props = props
                    elif cu == MI_SECURE_AUTH_UUID:
                        h_auth = int(getattr(ch, "handle", 0) or 0)
                        auth_cccd = _find_cccd_handle(ch)
                        auth_props = props
            if not h_ctrl or not h_auth:
                raise RuntimeError(f"{self.mac} missing Mi Service 0xFE95 chars 0x0010/0x0016")
            self._h_ctrl = h_ctrl
            self._h_auth = h_auth
            self._ctrl_cccd = ctrl_cccd
            self._auth_cccd = auth_cccd
            self._ctrl_with_rsp = False if not ctrl_props else bool((ctrl_props & 0x08) and not (ctrl_props & 0x04))
            self._auth_with_rsp = False if not auth_props else bool((auth_props & 0x08) and not (auth_props & 0x04))

            cur = getattr(client, "_on_gatt_notify", None)
            dispatcher = cur if isinstance(cur, _GattNotifyDispatcher) else _GattNotifyDispatcher(cur)
            dispatcher.sessions[self._addr_int] = self
            client._on_gatt_notify = dispatcher
            self._dispatcher = dispatcher
            return self.mtu
        except Exception:
            await self.close()
            raise

    async def start_notify(
        self,
        on_control: Callable[[bytes], None],
        on_auth: Callable[[bytes], None],
        *,
        on_disconnect: Callable[[], None] | None = None,
    ) -> None:
        client = self._resolve_client()
        if client is None or not self._connected:
            raise RuntimeError("ESPHome GATT session not connected")
        self._on_control = on_control
        self._on_auth = on_auth
        self._on_disconnect = on_disconnect
        for handle, cccd in ((self._h_ctrl, self._ctrl_cccd), (self._h_auth, self._auth_cccd)):
            await client.ble_start_notify(self._addr_int, handle, enable=True, timeout=6.0)
            if cccd and getattr(client, "supports_remote_caching", True):
                with contextlib.suppress(Exception):
                    await client.ble_write_descriptor(self._addr_int, cccd, b"\x01\x00", timeout=4.0)

    async def write_control(self, data: bytes) -> None:
        client = self._resolve_client()
        if client is None or not self._connected:
            raise RuntimeError("ESPHome GATT session disconnected")
        await client.ble_write_gatt(
            self._addr_int,
            self._h_ctrl,
            data,
            response=self._ctrl_with_rsp,
            timeout=6.0,
        )

    async def write_auth(self, data: bytes) -> None:
        client = self._resolve_client()
        if client is None or not self._connected:
            raise RuntimeError("ESPHome GATT session disconnected")
        await client.ble_write_gatt(
            self._addr_int,
            self._h_auth,
            data,
            response=self._auth_with_rsp,
            timeout=6.0,
        )
        await asyncio.sleep(_GATT_WRITE_PACE_S)

    async def close(self) -> None:
        client = self._resolve_client()
        was_connected = self._connected
        self._connected = False
        try:
            if client is not None and was_connected and getattr(client, "connected", False):
                for h in (self._h_ctrl, self._h_auth):
                    if h:
                        with contextlib.suppress(Exception):
                            await finish_cleanup(
                                client.ble_start_notify(self._addr_int, h, enable=False, timeout=2.0),
                                grace=2.0,
                            )
                with contextlib.suppress(Exception):
                    await finish_cleanup(client.ble_disconnect(self._addr_int), grace=2.5)
        finally:
            disp, self._dispatcher = self._dispatcher, None
            if disp is not None:
                if disp.sessions.get(self._addr_int) is self:
                    disp.sessions.pop(self._addr_int, None)
                if not disp.sessions and client is not None and getattr(client, "_on_gatt_notify", None) is disp:
                    client._on_gatt_notify = disp.orig_notify
            self._on_control = None
            self._on_auth = None
            self._on_disconnect = None
class BleakGattSession:
    """Direct local Bluetooth GATT ``0xFE95`` fallback session using ``bleak``."""

    def __init__(self, mac: str, *, scan_timeout: float = 5.0) -> None:
        self.mac = _norm_mac(mac)
        self._scan_timeout = max(2.0, float(scan_timeout))
        self._client: Any = None
        self.mtu: int = 23
        self._ctrl_char: Any = MI_CONTROL_UUID
        self._auth_char: Any = MI_SECURE_AUTH_UUID
        self._ctrl_with_rsp: bool = False
        self._auth_with_rsp: bool = False
        self._on_control: Callable[[bytes], None] | None = None
        self._on_auth: Callable[[bytes], None] | None = None

    def _adv_matches_target(self, dev: Any, adv: Any, mac_rev: bytes) -> bool:
        if str(getattr(dev, "address", "") or "").upper() == self.mac:
            return True
        svc_data = getattr(adv, "service_data", None) or {}
        for k, raw in svc_data.items():
            ks = str(k).lower()
            if ks == MI_SERVICE_UUID or ks == "fe95" or "0000fe95-" in ks:
                if isinstance(raw, (bytes, bytearray)) and len(raw) >= 11 and bytes(raw[5:11]) == mac_rev:
                    return True
        return False

    async def _resolve_target(self) -> Any:
        if sys.platform != "darwin":
            return self.mac
        _, scanner_cls = _ensure_bleak()
        if scanner_cls is None:
            return self.mac
        mac_rev = bytes.fromhex(self.mac.replace(":", ""))[::-1]
        done = asyncio.Event()
        found: list[Any] = [None]

        def _on_detect(dev: Any, adv: Any) -> None:
            if not done.is_set() and self._adv_matches_target(dev, adv, mac_rev):
                found[0] = dev
                done.set()

        try:
            scanner = scanner_cls(detection_callback=_on_detect)
            async with scanner:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(done.wait(), timeout=self._scan_timeout)
        except TypeError:
            discovered = await scanner_cls.discover(timeout=self._scan_timeout, return_adv=True)
            for dev, adv in discovered.values():
                if self._adv_matches_target(dev, adv, mac_rev):
                    found[0] = dev
                    break

        if found[0] is not None:
            return found[0]
        raise RuntimeError(f"macOS CoreBluetooth could not discover {self.mac} advertising 0xFE95")

    @staticmethod
    def _prefer_write_with_response(ch: Any, *, default: bool) -> bool:
        props = {str(p).lower() for p in (getattr(ch, "properties", None) or ())}
        if not props:
            return default
        if "write-without-response" in props:
            return False
        if "write" in props:
            return True
        return default

    async def connect(self, *, timeout: float = 15.0) -> int:
        client_cls, _ = _ensure_bleak()
        if client_cls is None:
            raise RuntimeError("bleak is unavailable")
        target = await self._resolve_target()
        self._on_disconnect = None
        try:
            client = client_cls(
                target,
                timeout=timeout,
                disconnected_callback=lambda _c: callable(self._on_disconnect) and self._on_disconnect(),
            )
        except TypeError:
            client = client_cls(target, timeout=timeout)
        await client.connect()
        self._client = client
        self.mtu = max(23, int(getattr(client, "mtu_size", 23) or 23))
        self._ctrl_char = MI_CONTROL_UUID
        self._auth_char = MI_SECURE_AUTH_UUID
        self._ctrl_with_rsp = False
        self._auth_with_rsp = False
        services = getattr(client, "services", None) or ()
        for svc in services:
            if str(getattr(svc, "uuid", "")).lower() != MI_SERVICE_UUID:
                continue
            for ch in getattr(svc, "characteristics", ()) or ():
                cu = str(getattr(ch, "uuid", "")).lower()
                if cu == MI_CONTROL_UUID:
                    self._ctrl_char = ch
                    self._ctrl_with_rsp = self._prefer_write_with_response(ch, default=False)
                elif cu == MI_SECURE_AUTH_UUID:
                    self._auth_char = ch
                    self._auth_with_rsp = self._prefer_write_with_response(ch, default=False)
        return self.mtu

    async def start_notify(
        self,
        on_control: Callable[[bytes], None],
        on_auth: Callable[[bytes], None],
        *,
        on_disconnect: Callable[[], None] | None = None,
    ) -> None:
        self._on_disconnect = on_disconnect
        client = self._client
        if client is None:
            raise RuntimeError("bleak client not connected")
        self._on_control = on_control
        self._on_auth = on_auth
        await client.start_notify(self._ctrl_char, lambda _s, data: on_control(bytes(data)))
        await client.start_notify(self._auth_char, lambda _s, data: on_auth(bytes(data)))

    async def write_control(self, data: bytes) -> None:
        if self._client is None:
            raise RuntimeError("bleak client disconnected")
        await self._client.write_gatt_char(self._ctrl_char, data, response=self._ctrl_with_rsp)

    async def write_auth(self, data: bytes) -> None:
        if self._client is None:
            raise RuntimeError("bleak client disconnected")
        await self._client.write_gatt_char(self._auth_char, data, response=self._auth_with_rsp)
        await asyncio.sleep(_GATT_WRITE_PACE_S)

    async def close(self) -> None:
        client = self._client
        self._client = None
        if client is None:
            return
        with contextlib.suppress(Exception):
            await finish_cleanup(client.disconnect(), grace=2.5)
@dataclass(slots=True)
class ProvisionResult:
    """Outcome summary of one Xiaomi BLE Mesh 1.0 ``prov_mesh_secure`` run."""

    ok: bool
    did: str = ""
    mac: str = ""
    pdid: int = 0
    pri_address: int = 0
    ele_num: int = 1
    proxy_key: str = ""
    device_confirmed: bool = False
    cloud_done_confirmed: bool = False
    error: str = ""
async def _write_rdt_packets(session: Any, packets: list[bytes]) -> None:
    for pkt in packets:
        await session.write_auth(pkt)
async def _send_rdt_and_wait_ack(
    session: Any,
    rdt: MibleRdtChannel,
    auth_q: asyncio.Queue[bytes],
    data_type: int,
    payload: bytes,
    *,
    timeout: float,
) -> None:
    pkts = rdt.start_send(data_type, payload)
    if not pkts:
        raise RuntimeError(f"RDT outbound payload rejected for type 0x{data_type:02x}")
    await _write_rdt_packets(session, pkts)
    deadline = time.monotonic() + timeout
    while True:
        rem = max(0.1, deadline - time.monotonic())
        pkt = await asyncio.wait_for(auth_q.get(), timeout=rem)
        if not pkt:
            raise RuntimeError("peripheral disconnected during provisioning")
        tx_pkts, _rx_done, tx_done, err = rdt.feed(pkt)
        if tx_pkts:
            await _write_rdt_packets(session, tx_pkts)
        if err:
            raise RuntimeError(err)
        if tx_done:
            return
async def _recv_rdt_frame(
    session: Any,
    rdt: MibleRdtChannel,
    auth_q: asyncio.Queue[bytes],
    *,
    timeout: float,
) -> tuple[int, bytes]:
    deadline = time.monotonic() + timeout
    while True:
        rem = max(0.1, deadline - time.monotonic())
        pkt = await asyncio.wait_for(auth_q.get(), timeout=rem)
        if not pkt:
            raise RuntimeError("peripheral disconnected during provisioning")
        tx_pkts, rx_done, _tx_done, err = rdt.feed(pkt)
        if tx_pkts:
            await _write_rdt_packets(session, tx_pkts)
        if err:
            raise RuntimeError(err)
        if rx_done is not None:
            return rx_done
