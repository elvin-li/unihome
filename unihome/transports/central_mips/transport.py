"""CENTRAL_MIPS transport: control through a Xiaomi central hub's LAN TLS MQTT broker."""
from __future__ import annotations



import asyncio
import contextlib
import hashlib
import inspect
import logging
import random
import ssl as _ssl
import statistics
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, fields, replace
from typing import Any

from unihome.core import bus as B
from unihome.core.bus import EventBus
from unihome.core.device_classify import NON_MIOT_DID_PREFIXES, is_sleepy_device_info
from unihome.core.native import get_native_core
from unihome.core.types import (
    ActionCall,
    DeviceInfo,
    Event,
    PropKey,
    PropValue,
    TransportKind,
    is_write_ok,
)
from unihome.net.backoff import Backoff, capped_doubling, extended_delay, stable_after
from unihome.net.engine import (
    cancel_tasks,
    chunked,
    finish_cleanup,
    format_host_port,
    record_connected,
    spawn_bg_task,
    tcp_probe,
)
from unihome.platforms._lan_common import coerce_port
from unihome.transports._common import (
    is_presence_model,
    is_strict_int,
    normalize_excluded,
    should_emit_prop,
)
from unihome.transports.base import AmbiguousTransportError, NotSupported, Transport, TransportError

from . import mdns, protocol as P
from .browser import OneShotBrowser
from .certs import (
    CertProvider,
    CertSlot,
    CertsUnavailable,
    _classify_cert_blocks,
    build_ssl_context_with_pin,
    cert_common_name,
    cert_der_sha256_all,
    cert_pins_for_bundle,
    load_cert_chain_pem,
    peer_common_name,
    peer_common_name_der,
    uid_from_cn,
)
from .mqtt import MqttClient, MqttError
from .renew import cert_not_after
from .ssh_bridge import (
    CentralSshBridge,
    CentralSshConfig,
    CentralSshError,
    CentralSshProbe,
    probe_central_ssh,
)

_LOG = logging.getLogger(__name__)
_PROP_DIFF_CACHE_CLS = get_native_core().PropDiffCache

CODE_TIMEOUT = -704001   # request timed out (local code, not from the hub)
CODE_NO_RESULT = -704002  # hub reply did not mention this property

_SUB_CHUNK = 32
# consecutive hub-session RPC failures over one working SSH channel before falling back to mTLS
_SSH_HUB_RPC_FAILS_FALLBACK = 2
_CONFIRMED_ONLINE_TTL_S = 1800.0
_REFRESH_RETRY_MIN = 0.5   # s, first retry of a failed devListChange re-read
_REFRESH_RETRY_MAX = 30.0
_NON_MIOT_PREFIXES = NON_MIOT_DID_PREFIXES
_NON_MIOT_PROTOCOLS = frozenset(p.rstrip(":") for p in _NON_MIOT_PREFIXES)
_ORIG_BUILD_SSL = build_ssl_context_with_pin


def _build_ssl_context_and_pins(bundle: Any) -> tuple[_ssl.SSLContext, frozenset[str] | None]:
    """Single-pass mTLS context + acceptable peer leaf pin set for *bundle*."""
    ctx = _ssl.SSLContext(_ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = _ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    pins: frozenset[str] | None = None
    ca_blocks, leaf_blocks, leaf_ders = _classify_cert_blocks(bundle.ca_pem)
    if ca_blocks and not leaf_blocks:
        ctx.verify_mode = _ssl.CERT_REQUIRED
        ctx.verify_flags |= getattr(_ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
        ctx.load_verify_locations(cadata=b"".join(ca_blocks).decode("ascii"))
    else:
        ctx.verify_mode = _ssl.CERT_NONE
        if leaf_ders:
            pins = frozenset(hashlib.sha256(der).hexdigest() for der in leaf_ders)
        else:
            pins = frozenset(cert_der_sha256_all(bundle.ca_pem)) or None
            if not pins:
                raise ValueError("no PEM certificate found")
    load_cert_chain_pem(ctx, bundle.cert_pem, bundle.key_pem, prefix="unihome-mips-")
    return ctx, pins


def _select_cert_client_id(
    bundle: Any,
    cfg_cid: str | None,
    cur_cid: str | None,
    *,
    cn: str | None = None,
) -> str:
    bundle_cid = str(getattr(bundle, "client_id", "") or "").strip() if bundle is not None else ""
    candidates = [c for c in (bundle_cid, str(cfg_cid or "").strip(), str(cur_cid or "").strip()) if c]
    if bundle is not None:
        if cn is None:
            cn = cert_common_name(bundle.cert_pem)
        parts = cn.split(".")
        if len(parts) >= 4 and parts[0] == "mips" and len(parts[2]) == 40:
            cn_hash = parts[2].lower()
            for cand in candidates:
                if hashlib.sha1(cand.encode("utf-8")).hexdigest() == cn_hash:
                    return cand
    return (
        str(cfg_cid or "").strip()
        or bundle_cid
        or str(cur_cid or "").strip()
        or _fallback_client_id()
    )


@dataclass(slots=True)
class CentralMipsConfig:
    """Every field has a default; an empty dict is a working config.

    `host`/`port` pin the hub (else mDNS browse picks it each connect);
    `client_id` overrides the id that comes with the cert bundle.
    """
    enabled: bool = True
    host: str | None = None
    port: int | None = None
    client_id: str | None = None
    home_mid_hex: str | None = None
    group_id: str | None = None       # cloud home group_id; picks this home's hub
    expected_uid: str | None = None
    # Hub protocol fact (docs/central-protocol.md): timing as the hub path uses it
    request_timeout: float = P.REQUEST_TIMEOUT
    connect_timeout: float = 5.0
    keepalive: int = P.KEEPALIVE
    reconnect_min: float = P.RECONNECT_MIN
    reconnect_max: float = P.RECONNECT_MAX
    discover_timeout: float = 2.0
    rediscover_interval: float = 30.0
    cert_check_interval: float = 300.0  # while connected: pick up a renewed cert this often
    ssh_upgrade_interval: float = 60.0  # background SSH fast-link upgrade probe while on mTLS
    devlist_timeout: float | None = None
    ssh: dict[str, Any] | None = None   # optional CentralSshConfig dict for SSH fast-link
    hubs: list[dict[str, Any]] = field(default_factory=list)
    _hubs_seeded: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> CentralMipsConfig:
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in names and v is not None})


class CentralMipsTransport(Transport):
    kind = TransportKind.CENTRAL_MIPS
    # One key per get_props call in a full refresh: the hub reads a device one key per round
    # trip (serialised per device), so batching a whole device only adds up round trips under
    # one attempt timeout and causes slow Mesh/BLE devices to time out.
    read_batch = 1
    def __init__(
        self,
        bus: EventBus,
        config: CentralMipsConfig | dict[str, Any] | None = None,
        *,
        cert_provider: CertProvider | None = None,
        browser: mdns.Browser | None = None,
        ssh_bridge_factory: Callable[[CentralSshConfig], CentralSshBridge] | None = None,
        seed_devices: Callable[[], Iterable[DeviceInfo]] | None = None,
    ) -> None:
        super().__init__(bus)
        cfg = config if isinstance(config, CentralMipsConfig) else CentralMipsConfig.from_dict(config)
        self.config = cfg
        # default provider is an empty slot the cloud account sync fills later
        self.cert_provider: CertProvider = cert_provider if cert_provider is not None else CertSlot()
        self._browser: mdns.Browser = browser if browser is not None else OneShotBrowser()
        self._ssh_bridge_factory = ssh_bridge_factory
        self._seed_devices = seed_devices
        self._ssh_bridge: CentralSshBridge | None = None
        self._starting_bridge: CentralSshBridge | None = None
        self._ssh_warned: bool = False
        # SSH fast-link retry backoff; kept across sessions, reset only once a session runs over SSH
        ssh_base = cfg.ssh_upgrade_interval if cfg.ssh_upgrade_interval > 0 else 60.0
        self._ssh_backoff = Backoff(ssh_base, max(600.0, ssh_base), jitter="spread")
        self._ssh_retry_at: float = 0.0
        # set when the last attempt had no mTLS certs while SSH was in backoff: SSH is the only
        # viable path, so the supervisor waits out the SSH backoff and retries SSH
        self._ssh_wait_retry: bool = False
        self._ssh_bridge_up: bool = False
        self._ssh_hub_session_fail: bool = False
        # consecutive hub RPC failures over the SSH channel keyed by _ssh_hub_rpc_key
        self._ssh_hub_rpc_fails: int = 0
        self._ssh_hub_rpc_key: tuple[str, str] | None = None
        self._ssh_attempt_key: tuple[str, str] | None = None
        self.channel: str | None = None
        self._host, self._port = cfg.host, cfg.port
        self._home_mid = bytes.fromhex(cfg.home_mid_hex) if cfg.home_mid_hex else None
        self._expected_uid = cfg.expected_uid
        self.client_id = cfg.client_id or ""
        self.request_timeout = cfg.request_timeout
        self.connect_timeout = cfg.connect_timeout
        self.keepalive = cfg.keepalive
        self._rmin, self._rmax = cfg.reconnect_min, cfg.reconnect_max
        self._discover_timeout = cfg.discover_timeout
        self._rediscover = cfg.rediscover_interval
        self._no_hub_backoff = Backoff(self._rediscover, max(self._rediscover, 600.0), jitter="spread")
        self._topic_cid: str | None = None
        self._reply_topic: str = ""
        self._devlist_topics: tuple[str, str] = ("", "")
        self._update_topic_cache()
        self._cert_gen: int | None = None
        self._ssl_cache: tuple[Any, Any, Any, Any, str, str, float | None] | None = None
        self._upgraded_ssh_probe: CentralSshProbe | None = None
        self._last_ssh_probe: tuple[tuple[str, int, str], CentralSshProbe] | None = None
        self._drop_task: asyncio.Task | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        # idle | waiting_certs | cert_rejected | no_hub | connecting | connected | disabled
        self.state = "idle"
        self._cert_pem: bytes | None = None
        self.cert_expires_at: float | None = None
        self._cert_poke = asyncio.Event()

        self._mqtt: MqttClient | None = None
        self._supervisor: asyncio.Task | None = None
        self._lost: asyncio.Event = asyncio.Event()
        self._stopping = False
        self._req_id = random.randint(0, P.U32_MAX - 1)
        self._did_locks: dict[str, asyncio.Lock] = {}
        self._pending: dict[int, asyncio.Future] = {}
        self._inflight = asyncio.Semaphore(16)
        self._read_inflight = asyncio.Semaphore(3)
        self._last_op_rtt_ms: dict[str, float] = {}
        self._rtt_seed = False
        self._rtt_spike_pending: bool = False
        self._deferred_devices: tuple[dict[str, DeviceInfo], dict[str, DeviceInfo]] | None = None
        self._devices: dict[str, DeviceInfo] = {}
        self._confirmed_online_dids: dict[str, float] = {}
        self._demoted_wifi_dids: set[str] = set()
        self._demoted_wifi_unavail_spec: set[str] = set()
        self._native_prop_sync_pending: bool = False
        self._subscribed: set[str] = set()
        self._pushed_keys: dict[str, dict[tuple[int, int], float]] = {}
        self._prop_diff = _PROP_DIFF_CACHE_CLS(32768)
        self._unsub_prop: Callable[[], None] | None = self.bus.subscribe(B.PROP, self._on_bus_prop)
        self._excluded: set[str] = set()
        self._devlist_known = False
        self._seeded_fallback_active = False
        self._refresh_task: asyncio.Task | None = None
        self._changed: set[str] = set()
        self._devlist_timeouts: int = 0
        self._ever_connected: bool = False
        self._initial_setup: bool = False
        self._local_bus: bool = False
        self._consec_fails: int = 0
        self.idle_hub: bool = False
        self.endpoint: tuple[str, int] | None = None
        self._last_good_endpoint: tuple[str, int] | None = None
        self._last_failed_endpoint: tuple[str, int] | None = None
        self._hubs_seeded: bool = bool(cfg._hubs_seeded)
        self._hub_pool: list[tuple[str, int]] = []
        for h in cfg.hubs:
            if isinstance(h, dict) and h.get("host"):
                ep = (str(h["host"]), coerce_port(h.get("port"), mdns.DEFAULT_PORT))
                if ep not in self._hub_pool:
                    self._hub_pool.append(ep)
        if self._host and (self._host, self._port or mdns.DEFAULT_PORT) not in self._hub_pool and self._hubs_seeded:
            self._hub_pool.insert(0, (self._host, self._port or mdns.DEFAULT_PORT))
        self._connected_at: float = 0.0
        if self._host:
            self.health.instance_id = format_host_port(self._host, self._port or 18883)
        elif cfg.ssh and cfg.ssh.get("host"):
            self.health.instance_id = f"ssh:{cfg.ssh['host']}"
        elif cfg.group_id:
            self.health.instance_id = str(cfg.group_id)
        elif self.client_id:
            self.health.instance_id = self.client_id
        else:
            self.health.instance_id = f"central_mips:{id(self):x}"

    @property
    def state(self) -> str:
        return self._state

    @state.setter
    def state(self, value: str) -> None:
        self._state = value
        self.health.state = value
    # ------------------------------------------------------------------ lifecycle
    @property
    def supports_push(self) -> bool:
        return True
    @property
    def connected(self) -> bool:
        # True only while connected with session setup (subscriptions + device list) complete.
        return self.state == "connected" and self._mqtt is not None and self._mqtt.connected
    def pop_op_rtt_ms(self, did: str) -> float | None:
        """Return and clear the latest per-RPC wire RTT (ms) measured for ``did``."""
        return self._last_op_rtt_ms.pop(did, None)
    def _update_topic_cache(self) -> None:
        cid = self.client_id
        self._topic_cid = cid
        self._reply_topic = P.reply_topic(cid)
        self._devlist_topics = (
            P.devlist_change_topic(cid),
            P.devlist_change_topic(cid, local_bus=True),
        )
    def _on_connect_success(self) -> None:
        if self._consec_fails >= 3:
            _LOG.info("central_mips recovered after %d consecutive failures", self._consec_fails)
        self._consec_fails = 0
        self._no_hub_backoff.reset()
    def _on_connect_failure(self, context: str, exc: Exception) -> None:
        self._consec_fails += 1
        n = self._consec_fails
        if n <= 3 or n % 10 == 0:
            _LOG.warning("central_mips %s (%d): %s", context, n, exc)
        else:
            _LOG.debug("central_mips %s (%d): %s", context, n, exc)
    def _do_connect(self, err_ctx: str) -> Any:
        async def _run() -> bool:
            try:
                await self._connect_once()
                self._connected_at = time.monotonic()
                self._on_connect_success()
                return True
            except Exception as exc:
                self._on_connect_failure(err_ctx, exc)
                return False

        return _run()
    async def start(self) -> None:
        """Make one connection attempt, then keep the link up in the background."""
        self._stopping = False
        if self._unsub_prop is None:
            self._unsub_prop = self.bus.subscribe(B.PROP, self._on_bus_prop)
        if not self.config.enabled:
            self.state = "disabled"
            return
        await self._do_connect("first connect failed")
        if not self._stopping and (self._supervisor is None or self._supervisor.done()):
            self._supervisor = asyncio.create_task(self._supervise(), name="central-mips-supervisor")
    async def stop(self) -> None:
        await finish_cleanup(self._stop())
    async def _stop(self) -> None:
        self._stopping = True
        if self._unsub_prop is not None:
            self._unsub_prop()
            self._unsub_prop = None
        bg = list(self._bg_tasks)
        self._bg_tasks.clear()
        await cancel_tasks((self._supervisor, self._refresh_task, self._drop_task, *bg), exclude_current=False)
        self._supervisor = self._refresh_task = self._drop_task = None
        self._changed.clear()           # drop pending devlist re-reads so stop leaves no residue
        await self._drop("stopped", publish=True)
    async def _supervise(self) -> None:
        backoff = Backoff(self._rmin, self._rmax, jitter="spread")
        stable_s = stable_after(self._rmax)
        while not self._stopping:
            if self.connected:
                upgrade = await self._wait_lost_or_cert()
                if upgrade:
                    label = "SSH fast-link ready" if upgrade == "ssh" else "certificate renewed"
                    await self._drop(label, publish=False)
                    self.state = "idle"
                    if not await self._do_connect(f"reconnect ({label}) failed"):
                        backoff.failed()
                    continue
                session_s = max(0.0, time.monotonic() - self._connected_at) if self._connected_at else 0.0
                if session_s >= stable_s:
                    backoff.reset()
                elif session_s > 0.0:
                    backoff.failed()
                continue
            wait_cert = True
            if self.state == "idle" and self._ssh_wait_retry:
                wait = max(self._rmin, self._ssh_retry_at - time.monotonic())
            elif self.state == "no_hub":
                wait = self._no_hub_backoff.next()
            elif self.state in ("waiting_certs", "cert_rejected"):
                wait = {"cert_rejected": self._rmax}.get(self.state)
            elif self.idle_hub:
                wait = 300.0
            elif self._devlist_timeouts >= 2:
                wait = capped_doubling(self._rmax, 600.0, self._devlist_timeouts - 1)
            else:
                wait = extended_delay(backoff, self._consec_fails)
                wait_cert = False
            waiter = getattr(self.cert_provider, "wait_changed", None) if wait_cert else None
            if waiter is not None:
                if await waiter(wait, since=self._cert_gen):
                    self._no_hub_backoff.reset()
            elif wait_cert:
                delay = wait if wait is not None else self._rmax
                try:
                    await asyncio.wait_for(self._cert_poke.wait(), timeout=delay)
                    self._cert_poke.clear()
                    self._no_hub_backoff.reset()
                except TimeoutError:
                    pass
            else:
                await asyncio.sleep(wait if wait is not None else self._rmax)
            if not await self._do_connect("reconnect failed"):
                backoff.failed()
    async def _probe_ssh_upgrade(self) -> bool:
        """Check whether a configured SSH fast-link has become reachable while connected on mTLS."""
        if not self._ssh_enabled() or self._ssh_bridge is not None:
            return False
        ssh_cfg = CentralSshConfig.from_dict(self.config.ssh) if self.config.ssh else None
        if ssh_cfg is None or not ssh_cfg.host:
            return False
        if self._ssh_bridge_factory is not None:
            bridge = self._ssh_bridge_factory(ssh_cfg)
            try:
                await bridge.start()
                return True
            except (CentralSshError, TimeoutError, ValueError, OSError):
                return False
            finally:
                with contextlib.suppress(Exception):
                    await bridge.stop()
        try:
            cfg = ssh_cfg.validated()
            if cfg.mode == "lan_direct" and cfg.plaintext and cfg.lan_port > 0:
                if await tcp_probe(cfg.host, cfg.lan_port, timeout=min(0.6, cfg.connect_timeout)) is not None:
                    self._upgraded_ssh_probe = CentralSshProbe(
                        reachable=True,
                        host=cfg.host,
                        local_mips_port=cfg.lan_port,
                        plaintext_available=True,
                        central_running=True,
                        lan_direct_open=True,
                        recommended_mode="lan_direct",
                    )
                    return True
            if await tcp_probe(cfg.host, cfg.port, timeout=min(1.5, cfg.connect_timeout)) is None:
                return False
            probe = await probe_central_ssh(cfg)
            if probe.reachable and probe.recommended_mode:
                self._upgraded_ssh_probe = probe
                return True
            return False
        except (CentralSshError, TimeoutError, ValueError, OSError):
            return False
    async def _wait_lost_or_cert(self) -> str | bool:
        """Wait while connected. Returns truthy reason when cert changed or SSH fast-link is ready."""
        last_ssh_probe = time.monotonic()
        ssh_interval = self.config.ssh_upgrade_interval
        next_ssh_probe = max(last_ssh_probe + ssh_interval, self._ssh_retry_at)
        while not self._lost.is_set() and not self._stopping:
            lost = asyncio.ensure_future(self._lost.wait())
            poke = asyncio.ensure_future(self._cert_poke.wait())
            waiters = {lost, poke}
            slot_wait = getattr(self.cert_provider, "wait_changed", None)
            if slot_wait is not None:
                waiters.add(asyncio.ensure_future(slot_wait(None, since=self._cert_gen)))
            wait_s = self.config.cert_check_interval
            can_probe_ssh = (
                self._ssh_bridge is None
                and self._ssh_enabled()
                and self.config.ssh_upgrade_interval > 0
            )
            if can_probe_ssh:
                wait_s = min(wait_s, max(0.0, next_ssh_probe - time.monotonic()))
            try:
                await asyncio.wait(waiters, timeout=wait_s, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for w in waiters:
                    w.cancel()
                await asyncio.gather(*waiters, return_exceptions=True)
            self._cert_poke.clear()
            self._cert_gen = getattr(self.cert_provider, "generation", None)
            if self._lost.is_set() or self._stopping:
                return False
            if await self._cert_changed():
                return True
            if can_probe_ssh and time.monotonic() >= next_ssh_probe:
                if await self._probe_ssh_upgrade():
                    return "ssh"
                self._note_ssh_failure()
                next_ssh_probe = self._ssh_retry_at
        return False
    async def _ssh_hub_rpc_gives_up(self) -> bool:
        """Count a hub RPC failure on this SSH channel; True once the streak should fall back
        to LAN mTLS, which needs certs the provider can actually hand out."""
        key = self._ssh_attempt_key
        if key != self._ssh_hub_rpc_key:
            self._ssh_hub_rpc_key, self._ssh_hub_rpc_fails = key, 0
        self._ssh_hub_rpc_fails += 1
        if self._ssh_hub_rpc_fails < _SSH_HUB_RPC_FAILS_FALLBACK:
            return False
        try:
            await self.cert_provider.get_certs()
        except Exception:
            return False
        self._ssh_hub_rpc_fails = 0
        return True

    def _note_ssh_failure(self) -> None:
        """Push the next SSH fast-link try (connect or upgrade probe) out on the shared backoff."""
        self._last_ssh_probe = None
        self._ssh_retry_at = time.monotonic() + self._ssh_backoff.next()
    def _no_cert_wait_error(self) -> str:
        if self._ssh_wait_retry:
            wait = max(0.0, self._ssh_retry_at - time.monotonic())
            return f"SSH fast-link retry in {wait:.0f} s (no central hub cert)"
        return "waiting for cloud login (central hub cert)"

    async def _cert_changed(self) -> bool:
        try:
            bundle = await self.cert_provider.get_certs()
        except Exception:
            return False
        return self._cert_pem is not None and bundle.cert_pem != self._cert_pem
    def notify_cert_changed(self) -> None:
        """Called after a renewal so the link moves to the new cert now."""
        self._no_hub_backoff.reset()
        self._cert_poke.set()
    def _report_auth_failure(self) -> None:
        report = getattr(self.cert_provider, "report_auth_failure", None)
        if report is None:
            return
        try:
            res = report()
            if inspect.isawaitable(res):
                async def _run_auth_hook(aw: Any = res) -> None:
                    await aw

                spawn_bg_task(
                    self._bg_tasks,
                    _run_auth_hook(),
                    name="central-mips-auth-failure",
                    log=_LOG,
                    label="central_mips cert provider auth-failure hook",
                )
        except Exception:
            _LOG.exception("central_mips: cert provider auth-failure hook failed")
    def _rotate_hub_pool(self, failed_ep: tuple[str, int]) -> None:
        self._last_failed_endpoint = failed_ep
        if failed_ep in self._hub_pool and len(self._hub_pool) > 1:
            self._hub_pool = [ep for ep in self._hub_pool if ep != failed_ep] + [failed_ep]
    async def _resolve(self) -> tuple[str, int]:
        if self._host and not self._hubs_seeded:
            return self._host, self._port or mdns.DEFAULT_PORT
        if (
            self._hubs_seeded
            and not self._ever_connected
            and self._last_failed_endpoint is None
            and self._hub_pool
        ):
            return self._hub_pool[0]
        services: list[mdns.CentralService] = []
        discover_exc: Exception | None = None
        try:
            services = await mdns.discover(self._browser, self._discover_timeout)
        except Exception as exc:  # injected browser failure
            discover_exc = exc
        ranked = (
            mdns.rank_hubs(services, uid_mid=self._home_mid, group_id=self.config.group_id)
            if services
            else []
        )
        if ranked:
            ranked_eps: list[tuple[str, int]] = []
            ranked_seen: set[tuple[str, int]] = set()
            for svc in ranked:
                ep = (
                    svc.address,
                    self._port or svc.port if self._host and not self._hubs_seeded else svc.port,
                )
                if ep not in ranked_seen:
                    ranked_seen.add(ep)
                    ranked_eps.append(ep)
            self._hub_pool = ranked_eps + [ep for ep in self._hub_pool if ep not in ranked_seen]
            for ep in ranked_eps:
                if ep != self._last_failed_endpoint:
                    return ep
            for ep in self._hub_pool:
                if ep != self._last_failed_endpoint:
                    return ep
            return ranked_eps[0]
        if self._hub_pool:
            for ep in self._hub_pool:
                if ep != self._last_failed_endpoint:
                    return ep
            return self._hub_pool[0]
        if discover_exc is not None:
            self.state = "no_hub"
            raise TransportError(f"mDNS browse failed: {type(discover_exc).__name__}") from discover_exc
        if self._ever_connected and self._last_good_endpoint is not None:
            _LOG.debug(
                "central_mips: mDNS returned no hub; keeping last known endpoint %s:%d",
                self._last_good_endpoint[0],
                self._last_good_endpoint[1],
            )
            return self._last_good_endpoint
        self.state = "no_hub"
        raise TransportError("no _miot-central._tcp hub found")
    async def _connect_once(self) -> None:
        """One connection attempt. Stops any SSH fast-link started here if the attempt
        fails or cancels before handover so its ssh/socat child does not outlive the transport."""
        self._starting_bridge = None
        try:
            try:
                await self._connect_attempt()
            except TransportError as exc:
                if not self._ssh_bridge_up or isinstance(exc.__cause__, CertsUnavailable):
                    # a TLS bridge with no certs is not an SSH fault
                    raise
                if self._ssh_hub_session_fail and not await self._ssh_hub_rpc_gives_up():
                    # hub session RPC failed over a working tunnel: not an SSH fault (yet)
                    raise
                # The SSH bridge came up but MQTT/session setup over it failed: back the SSH
                # path off and retry this attempt over LAN mTLS instead of repeating SSH.
                self._ssh_bridge_up = False
                self._note_ssh_failure()
                bridge, self._starting_bridge = self._starting_bridge, None
                if bridge is not None and bridge is not self._ssh_bridge:
                    with contextlib.suppress(Exception):
                        await bridge.stop()
                _LOG.info("central_mips SSH fast-link session failed (%s); falling back to LAN mTLS", exc)
                await self._connect_attempt(skip_ssh=True)
        except BaseException:
            if self.state == "connecting":
                self.state = "idle"
            bridge, self._starting_bridge = self._starting_bridge, None
            if bridge is not None and bridge is not self._ssh_bridge:
                with contextlib.suppress(Exception):
                    await bridge.stop()
            raise
        self._starting_bridge = None

    async def _connect_attempt(self, *, skip_ssh: bool = False) -> None:
        self._cert_gen = getattr(self.cert_provider, "generation", None)
        self._ssh_bridge_up = False
        self._ssh_hub_session_fail = False
        self._ssh_wait_retry = False
        self._ssh_attempt_key = None
        ssh_cfg = CentralSshConfig.from_dict(self.config.ssh) if self.config.ssh else None
        ssh_on = bool(ssh_cfg and ssh_cfg.enabled and ssh_cfg.host)
        use_ssh = ssh_on and not skip_ssh and time.monotonic() >= self._ssh_retry_at
        bridge: CentralSshBridge | None = None
        ssh_err: str | None = None
        host: str | None = None
        port: int | None = None
        use_tls = True
        channel: str | None = None

        cached_probe, self._upgraded_ssh_probe = self._upgraded_ssh_probe, None
        if use_ssh and ssh_cfg is not None:
            probe_key = (ssh_cfg.host, ssh_cfg.port, ssh_cfg.user)
            if cached_probe is None and self._last_ssh_probe is not None and self._last_ssh_probe[0] == probe_key:
                cached_probe = self._last_ssh_probe[1]
            self.state = "connecting"
            try:
                if self._ssh_bridge_factory is not None:
                    bridge = self._ssh_bridge_factory(ssh_cfg)
                elif cached_probe is not None and cached_probe.host == ssh_cfg.host:
                    async def _cached_probe(_cfg: CentralSshConfig, _p: CentralSshProbe = cached_probe) -> CentralSshProbe:
                        return _p

                    bridge = CentralSshBridge(ssh_cfg, probe_fn=_cached_probe)
                else:
                    bridge = CentralSshBridge(ssh_cfg)
                self._starting_bridge = bridge
                host, port = await bridge.start()
                if getattr(bridge, "last_probe", None) is not None:
                    self._last_ssh_probe = (probe_key, bridge.last_probe)
                self._ssh_bridge_up = True
                use_tls = bridge.use_tls
                channel = bridge.active_mode or "ssh_tunnel"
                self._ssh_attempt_key = (ssh_cfg.host, channel)
            except (CentralSshError, TimeoutError, ValueError, OSError, RuntimeError) as exc:
                ssh_err = str(exc) or type(exc).__name__
                if not self._ssh_warned:
                    self._ssh_warned = True
                    _LOG.warning("central_mips SSH fast-link failed (%s); falling back to LAN mTLS", ssh_err)
                else:
                    _LOG.debug("central_mips SSH fast-link failed (%s); falling back to LAN mTLS", ssh_err)
                self._note_ssh_failure()
                if bridge is not None:
                    await bridge.stop()
                    bridge = None

        bundle = None
        if use_tls:
            try:
                bundle = await self.cert_provider.get_certs()
            except CertsUnavailable as exc:
                if bridge is not None:
                    await bridge.stop()
                self._ssh_wait_retry = ssh_on and time.monotonic() < self._ssh_retry_at
                self.state = "idle" if (ssh_err or self._ssh_wait_retry) else "waiting_certs"
                self.health.last_error = (
                    f"SSH failed ({ssh_err}); waiting for central hub cert"
                    if ssh_err
                    else self._no_cert_wait_error()
                )
                raise TransportError(str(exc)) from exc
            except Exception as exc:
                if bridge is not None:
                    await bridge.stop()
                self.state = "waiting_certs"
                self._record_error(f"certs: {type(exc).__name__}")
                raise TransportError(f"cert provider failed: {type(exc).__name__}") from exc
        else:
            if not (self.config.client_id or self.client_id):
                try:
                    bundle = await self.cert_provider.get_certs()
                except Exception:
                    bundle = None

        if host is None or port is None:
            try:
                host, port = await self._resolve()
            except TransportError:
                if use_ssh and ssh_cfg is not None and ssh_cfg.host:
                    host, port = ssh_cfg.host, self._port or 18883
                else:
                    raise

        if use_tls and host is not None:
            per_hub_fn = getattr(self.cert_provider, "get_certs_for_hub", None)
            if callable(per_hub_fn):
                try:
                    bundle = await per_hub_fn(host, port)
                except CertsUnavailable as exc:
                    if bridge is not None:
                        await bridge.stop()
                    self._ssh_wait_retry = ssh_on and time.monotonic() < self._ssh_retry_at
                    self.state = "idle" if (ssh_err or self._ssh_wait_retry) else "waiting_certs"
                    self.health.last_error = (
                        f"SSH failed ({ssh_err}); waiting for central hub cert"
                        if ssh_err
                        else self._no_cert_wait_error()
                    )
                    raise TransportError(f"{format_host_port(host, port)}: {exc}") from exc
                except Exception as exc:
                    if bridge is not None:
                        await bridge.stop()
                    self.state = "waiting_certs"
                    self._record_error(f"certs: {type(exc).__name__}")
                    raise TransportError(
                        f"{format_host_port(host, port)}: cert provider failed: {type(exc).__name__}"
                    ) from exc

        self.state = "connecting"
        ctx = None
        expected_pin: Any = None
        own_uid = ""
        cached_expires_at: float | None = None
        if use_tls and bundle is not None:
            try:
                cache = self._ssl_cache
                if cache is not None and cache[0] == bundle and cache[1] is build_ssl_context_with_pin:
                    _b, _fn, ctx, expected_pin, cn, own_uid, cached_expires_at = cache
                else:
                    def _build_tls() -> tuple[Any, Any, str, str, float | None]:
                        if build_ssl_context_with_pin is _ORIG_BUILD_SSL:
                            built_ctx, exp_pin = _build_ssl_context_and_pins(bundle)
                        else:
                            built_ctx, pin_first = build_ssl_context_with_pin(bundle)
                            exp_pin = (cert_pins_for_bundle(bundle) or pin_first) if pin_first is not None else None
                        leaf_cn = cert_common_name(bundle.cert_pem)
                        return built_ctx, exp_pin, leaf_cn, uid_from_cn(leaf_cn), cert_not_after(bundle.cert_pem)

                    ctx, expected_pin, cn, own_uid, cached_expires_at = await asyncio.to_thread(_build_tls)
                    self._ssl_cache = (bundle, build_ssl_context_with_pin, ctx, expected_pin, cn, own_uid, cached_expires_at)
            except Exception as exc:
                if bridge is not None:
                    await bridge.stop()
                self._record_error(f"certs: {type(exc).__name__}")
                raise TransportError(f"client certs unusable: {type(exc).__name__}") from exc
            client_id = _select_cert_client_id(bundle, self.config.client_id, self.client_id, cn=cn)
        else:
            client_id = (
                self.config.client_id
                or (bundle.client_id if bundle is not None else "")
                or self.client_id
                or _fallback_client_id()
            )
        self.client_id = client_id
        self._update_topic_cache()

        ports = [port]
        if bridge is None and use_tls and port in (8883, 18883):
            alt = 18883 if port == 8883 else 8883
            if alt not in ports:
                ports.append(alt)

        client: MqttClient | None = None
        first_exc: MqttError | None = None
        last_exc: MqttError | None = None
        connected_port = port
        use_native_pinned_mtls = bool(
            use_tls and bundle is not None and ctx is not None and expected_pin
        )
        for cand_port in ports:
            cand_client = MqttClient(
                self.client_id, keepalive=self.keepalive,
                on_message=self._on_message, on_close=self._on_close,
                on_ping=self._on_ping_rtt,
                ping_tick=max(15.0, self.keepalive / 2) if self.keepalive else 15.0,
                ack_timeout=self.request_timeout, version=P.MQTT_VERSION,
            )
            try:
                await cand_client.connect(
                    host,
                    cand_port,
                    ssl_ctx=ctx,
                    timeout=self.connect_timeout,
                    expected_peer_sha256=expected_pin,
                    native_tls="pinned_mtls" if use_native_pinned_mtls else None,
                    native_cert_pem=bundle.cert_pem if (use_native_pinned_mtls and bundle is not None) else None,
                    native_key_pem=bundle.key_pem if (use_native_pinned_mtls and bundle is not None) else None,
                )
                client = cand_client
                connected_port = cand_port
                break
            except MqttError as exc:
                if first_exc is None:
                    first_exc = exc
                if cand_port == port or not isinstance(exc.__cause__, ConnectionRefusedError):
                    last_exc = exc
                elif last_exc is None:
                    last_exc = first_exc
                if exc.auth and use_tls:
                    break
        if client is None:
            if self._last_good_endpoint == (host, port):
                self._last_good_endpoint = None
            if bridge is None:
                self._rotate_hub_pool((host, port))
            exc = last_exc or MqttError("connect failed")
            if bridge is not None:
                await bridge.stop()
            if exc.auth and use_tls:
                # A refused cert triggers immediate renewal instead of blind retries.
                self.state = "cert_rejected"
                self._record_error("hub rejected the client certificate; renewing")
                self._report_auth_failure()
            else:
                self.state = "idle"
                self._record_error(str(exc))
            raise TransportError(f"{format_host_port(host, port)}: {exc}") from exc
        self._last_failed_endpoint = None
        resolved_ep = (host, port)
        if bridge is None and self._host is not None and not self._hubs_seeded:
            self._port = connected_port
        port = connected_port
        if use_tls and bundle is not None:
            self._cert_pem = bundle.cert_pem
            self.cert_expires_at = cached_expires_at
            want_uid = self._expected_uid or own_uid
            peer_uid = uid_from_cn(
                peer_common_name(client.peer_cert) or peer_common_name_der(client.peer_cert_der)
            )
            if want_uid and peer_uid and peer_uid != want_uid:
                self._last_good_endpoint = None
                if bridge is None:
                    self._rotate_hub_pool(resolved_ep if resolved_ep in self._hub_pool else (host, port))
                await client.disconnect()
                if bridge is not None:
                    await bridge.stop()
                self.state = "no_hub"
                self._record_error("hub belongs to another home")
                raise TransportError("hub cert uid does not match this home")
        else:
            self._cert_pem = None
            self.cert_expires_at = None
        self._ssh_bridge = bridge
        self.channel = channel
        self._local_bus = bool(
            bridge is not None
            and not use_tls
            and (getattr(bridge, "remote_port", 0) == 8884 or channel == "lan_direct")
        )
        self._mqtt = client
        rmax = getattr(client, "receive_maximum", 65535)
        self._inflight = asyncio.Semaphore(min(16, max(1, int(rmax) - 2)))
        self._lost = asyncio.Event()
        self._subscribed.clear()
        self._deferred_devices = None
        self.endpoint = (host, port)
        self.health.instance_id = format_host_port(host, port)
        try:
            await client.subscribe([(f, P.QOS) for f in P.base_filters(self.client_id, local_bus=self._local_bus)])
            self._initial_setup = True
            seeded_fallback = False
            try:
                try:
                    await self.list_devices()
                except TransportError as exc:
                    if bridge is not None and not use_tls:
                        self._local_bus = not self._local_bus
                        await client.subscribe([(f, P.QOS) for f in P.base_filters(self.client_id, local_bus=self._local_bus)])
                        await self.list_devices()
                    elif self._ever_connected and self._devices and "timed out" in str(exc):
                        _LOG.info(
                            "central_mips: getDevList timed out on reconnect; keeping %d cached devices",
                            len(self._devices),
                        )
                        await self._sync_subscriptions()
                    elif use_tls and "timed out" in str(exc) and self._seed_devices is not None:
                        can_seed = len(self._hub_pool) <= 1 or self._devlist_timeouts >= len(self._hub_pool)
                        seeded = self._seed_from_cloud() if can_seed else {}
                        if seeded:
                            await client.ping(timeout=2.0)
                            seeded_fallback = True
                            _LOG.info(
                                "central_mips: hub %s:%d timed out on proxy/getDevList; "
                                "keeping mTLS link active with %d cloud-seeded devices",
                                host, port, len(seeded),
                            )
                            old_devs = self._devices
                            self._devices = seeded
                            self._devlist_known = False
                            self._seeded_fallback_active = True
                            self._deferred_devices = (old_devs, seeded)
                            await self._sync_subscriptions()
                        else:
                            raise
                    else:
                        raise
            finally:
                self._initial_setup = False
            if not seeded_fallback:
                with contextlib.suppress(Exception):
                    await client.ping(timeout=2.0)
        except asyncio.CancelledError:
            self._deferred_devices = None
            await self._drop("cancelled", publish=False)
            self.state = "idle"
            raise
        except (MqttError, TransportError, TimeoutError, OSError) as exc:
            self._deferred_devices = None
            self._ssh_hub_session_fail = bool(
                bridge is not None and client.connected and _is_hub_rpc_failure(exc)
            )
            await self._drop(str(exc), publish=False)
            self.state = "idle"
            raise TransportError(f"session setup failed: {exc}") from exc
        self.state = "connected"
        self._ssh_bridge_up = False
        if bridge is not None:
            self._ssh_backoff.reset()
            self._ssh_retry_at = 0.0
            self._ssh_hub_rpc_fails = 0
        self._sync_native_prop_diff()
        record_connected(self.health, state="connected")
        self._ever_connected = True
        self._last_good_endpoint = (host, port)
        self.idle_hub = False
        deferred, self._deferred_devices = self._deferred_devices, None
        if deferred is not None:
            self._publish_devices(*deferred)
        if seeded_fallback:
            self._schedule_devlist_retry()
        _LOG.info(
            "central_mips connected to %s:%d via %s (%d devices)",
            host, port, channel or "mtls", len(self._devices),
        )
    def _on_close(self, exc: BaseException | None) -> None:
        self._record_error(f"link lost: {type(exc).__name__ if exc else 'closed'}")
        if self._stopping:
            return
        if self._drop_task is None or self._drop_task.done():
            self._drop_task = asyncio.get_running_loop().create_task(self._drop("link lost", publish=True))
    async def _drop(self, reason: str, *, publish: bool) -> None:
        client, self._mqtt = self._mqtt, None
        bridge, self._ssh_bridge = self._ssh_bridge, None
        self.channel = None
        self._local_bus = False
        self._seeded_fallback_active = False
        self.health.connected = False
        if self.state == "connected":
            self.state = "idle"
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(AmbiguousTransportError(f"central_mips: {reason}"))
        self._pending.clear()
        self._subscribed.clear()
        self._pushed_keys.clear()
        self._prop_diff.clear()
        self._confirmed_online_dids.clear()
        sess = getattr(client, "_s", None)
        clear_fn: Any = getattr(sess, "clear_prop_diff", None)
        if callable(clear_fn):
            clear_fn()
        self._deferred_devices = None
        self._last_op_rtt_ms.clear()
        self._rtt_spike_pending = False
        for did in [d for d, lock in self._did_locks.items() if not lock.locked()]:
            self._did_locks.pop(did, None)
        # both are detached now: a cancelled wait must not leave the SSH child running
        await finish_cleanup(self._close_link(client, bridge))
        if publish:
            offline = {}
            for did, dev in self._devices.items():
                if dev.online is not False:
                    self.bus.publish(B.AVAILABILITY, B.AvailEvent(did, False, self.kind, origin=self))
                # Remember the device as offline (copy: the original is shared
                # on the bus) so the next list_devices() re-announces it online.
                offline[did] = replace(dev, online=False)
            self._devices = offline
        self._lost.set()
    @staticmethod
    async def _close_link(client: Any, bridge: Any) -> None:
        try:
            if client is not None:
                await client.disconnect()
        finally:
            if bridge is not None:
                await bridge.stop()
    def _ssh_enabled(self) -> bool:
        return bool(self.config.ssh and self.config.ssh.get("enabled") and self.config.ssh.get("host"))
    def _on_ping_rtt(self, rtt_ms: float) -> None:
        if self._rtt_seed:
            self._rtt_seed = False
            self._rtt_spike_pending = False
            self.health.rtt_ms_ewma = None
            self._record_rtt(rtt_ms)
            return
        cur = self.health.rtt_ms_ewma
        if cur is not None and rtt_ms > max(cur * 5.0, 50.0) and not self._rtt_spike_pending:
            self._rtt_spike_pending = True
            self._record_rtt(min(rtt_ms, max(cur * 2.5, 25.0)))
            return
        self._rtt_spike_pending = False
        self._record_rtt(rtt_ms)
    # ------------------------------------------------------------------ requests
    def _drain_stale_pending(self, rids: Iterable[int] | None = None) -> None:
        """Drop already-finished entries and cancel any remaining pending futures in *rids*."""
        for done_rid in [k for k, f in self._pending.items() if f.done()]:
            self._pending.pop(done_rid, None)
        if rids is not None:
            for rid in rids:
                fut = self._pending.pop(rid, None)
                if fut is not None and not fut.done():
                    fut.cancel()
    async def _request(self, method: str, payload: dict[str, Any],
                       timeout: float | None = None, *, count_error: bool = True,
                       rtt_out: list[float] | None = None,
                       rid_sink: set[int] | None = None) -> Any:
        client = self._mqtt
        if client is None or not client.connected:
            raise TransportError("central_mips not connected")
        if len(self._pending) > 32:
            self._drain_stale_pending()
        rid = self._next_rpc_id()
        sent = False
        try:
            async with self._inflight:
                t_wire = time.monotonic()
                fut = asyncio.get_running_loop().create_future()
                prev_fut = self._pending.pop(rid, None)
                if prev_fut is not None:
                    if not prev_fut.done():
                        prev_fut.cancel()
                    elif not prev_fut.cancelled():
                        prev_fut.exception()
                self._pending[rid] = fut
                if rid_sink is not None:
                    rid_sink.add(rid)
                try:
                    await client.publish(
                        P.request_topic(method, local_bus=self._local_bus),
                        P.encode_request(rid, self.client_id, payload),
                        qos=P.QOS,
                    )
                    sent = True
                    result = await asyncio.wait_for(fut, timeout or self.request_timeout)
                    wire_ms = (time.monotonic() - t_wire) * 1000.0
                    if rtt_out is not None:
                        rtt_out.append(wire_ms)
                finally:
                    stale = self._pending.pop(rid, None)
                    if stale is not None and not stale.done():
                        stale.cancel()
                    elif fut.done() and not fut.cancelled():
                        fut.exception()
        except TimeoutError as exc:
            if count_error:
                self._record_error(f"{method} timeout")
            if sent:
                raise AmbiguousTransportError(f"{method} timed out") from exc
            raise TransportError(f"{method} timed out") from exc
        except MqttError as exc:
            if count_error:
                self._record_error(str(exc))
            if sent or "ack timeout" in str(exc).lower() or isinstance(exc.__cause__, TimeoutError):
                raise AmbiguousTransportError(str(exc)) from exc
            raise TransportError(str(exc)) from exc
        # Only seed RTT when ping hasn't populated it yet; ongoing link RTT comes from MQTT PING.
        if self.health.rtt_ms_ewma is None:
            self._rtt_seed = True          # a request time, not a link time: the first ping replaces it
        self._record_rtt(wire_ms, alpha=1.0, preserve_existing=True)
        return result
    def _check(self, did: str) -> None:
        if not self.connected:
            raise TransportError("central_mips not connected")
        if self._devlist_known and did not in self._devices:
            raise NotSupported(f"{did} not on this central hub")
    # ------------------------------------------------------------------ discovery
    def _next_rpc_id(self) -> int:
        rid = self._req_id
        self._req_id = (self._req_id + 1) % P.U32_MAX
        return rid
    def _seed_from_cloud(self) -> dict[str, DeviceInfo]:
        if self._seed_devices is None:
            return {}
        try:
            raw = list(self._seed_devices() or ())
        except Exception:
            return {}
        out: dict[str, DeviceInfo] = {}
        for d in raw:
            did = str(getattr(d, "did", "") or "").strip()
            if not _is_safe_mips_topic_did(did) or did.startswith(_NON_MIOT_PREFIXES) or ":" in did:
                continue
            proto = str(getattr(d, "protocol", "") or "").strip().lower()
            if proto in _NON_MIOT_PROTOCOLS:
                continue
            extra = dict(getattr(d, "extra", None) or {})
            extra.setdefault("specV2Access", True)
            extra.setdefault("pushAvailable", True)
            out[did] = replace(
                d,
                online=False if d.online is False else None,
                extra=extra,
            )
        return out
    def _schedule_devlist_retry(self) -> None:
        async def _retry() -> None:
            await asyncio.sleep(5.0)
            if self._stopping or not self.connected or self._devlist_known:
                return
            with contextlib.suppress(TransportError, MqttError, TimeoutError, OSError):
                await self.list_devices()

        spawn_bg_task(
            self._bg_tasks,
            _retry(),
            name="central-mips-devlist-retry",
            log=_LOG,
            label="central_mips devlist retry",
        )
    async def list_devices(self) -> list[DeviceInfo]:
        quiet_idle_probe = self._initial_setup and not self._ever_connected and not self._ssh_enabled()
        timeout = (
            self.config.devlist_timeout
            if self.config.devlist_timeout is not None
            else (
                (
                    min(
                        self.request_timeout,
                        3.5 if self._devlist_timeouts == 0 and self._seed_devices is None else 8.0,
                    )
                )
                if quiet_idle_probe
                else (max(self.request_timeout, 15.0) if self.request_timeout >= 5.0 else self.request_timeout)
            )
        )
        try:
            result = await self._request(
                P.M_DEVLIST, P.devlist_payload(), timeout=timeout, count_error=not quiet_idle_probe,
            )
        except TransportError as exc:
            if "timed out" in str(exc):
                self._devlist_timeouts += 1
                if quiet_idle_probe:
                    if self._devlist_timeouts >= 2:
                        self.idle_hub = True
                        self.health.last_error = ""
                        _LOG.info(
                            "central_mips: hub %s ignored external proxy/getDevList twice; "
                            "parking idle until SSH fast-link is configured",
                            self.endpoint,
                        )
                elif self._devlist_timeouts >= 2:
                    self.health.last_error = "proxy/getDevList timeout (idle hub or needs SSH fast-link)"
            raise
        result = self._unwrap_devlist(result)
        self._devlist_timeouts = 0
        self.idle_hub = False
        devs = _parse_devlist(result)
        old = self._devices
        new_map = {d.did: d for d in devs}
        self._apply_devices(new_map, publish=False)
        await self._sync_subscriptions()
        if self._initial_setup:
            self._deferred_devices = (old, new_map)
        else:
            self._publish_devices(old, new_map)
        return list(self._devices.values())
    @staticmethod
    def _unwrap_devlist(result: Any) -> dict[str, Any]:
        if isinstance(result, dict) and "devList" not in result and isinstance(result.get("result"), dict):
            result = result["result"]
        if not isinstance(result, dict) or "devList" not in result:
            raise TransportError("getDevList: reply has no devList")
        return result
    async def _refresh_changed(self, dids: list[str]) -> None:
        """Re-read only the devices a devListChange push named."""
        result = self._unwrap_devlist(await self._request(P.M_DEVLIST, P.devlist_payload(dids)))
        fresh = {d.did: d for d in _parse_devlist(result)}
        old = self._devices
        did_set = set(dids)
        merged = {did: d for did, d in old.items() if did not in did_set}
        merged.update(fresh)  # a named did missing from the answer has left the hub
        self._apply_devices(merged, publish=False)
        await self._sync_subscriptions()
        self._publish_devices(old, merged)
    def _schedule_native_prop_sync(self) -> None:
        """Coalesce prop-diff syncs requested within one loop tick into a single native push."""
        if self._native_prop_sync_pending:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._sync_native_prop_diff()
            return
        self._native_prop_sync_pending = True
        loop.call_soon(self._flush_native_prop_sync)
    def _flush_native_prop_sync(self) -> None:
        if self._native_prop_sync_pending:
            self._sync_native_prop_diff()
    def _sync_native_prop_diff(self) -> None:
        self._native_prop_sync_pending = False
        sess = getattr(self._mqtt, "_s", None)
        setter = getattr(sess, "set_prop_diff", None)
        if not callable(setter):
            return
        eligible = [
            did
            for did, d in self._devices.items()
            if did not in self._excluded
            and did not in self._demoted_wifi_dids
            and did not in self._demoted_wifi_unavail_spec
            and getattr(d, "model", None)
            and not is_presence_model(getattr(d, "model", None))
        ]
        mode = "off" if _LOG.isEnabledFor(logging.DEBUG) else "central_mips"
        setter(
            mode,
            client_id=self.client_id,
            local_bus=self._local_bus,
            eligible_dids=eligible,
            excluded_dids=self._excluded,
        )
    def _invalidate_native_prop(self, did: str, siid: int, piid: int) -> None:
        sess = getattr(self._mqtt, "_s", None)
        inv = getattr(sess, "invalidate_prop", None)
        if callable(inv):
            inv(did, siid, piid)
    def _apply_devices(self, new: dict[str, DeviceInfo], *, publish: bool = True) -> None:
        old = self._devices
        if self._demoted_wifi_dids or self._demoted_wifi_unavail_spec:
            for did, d in new.items():
                if not self._is_top_level_wifi(d) or self.is_device_confirmed_online(did):
                    continue
                if did in self._demoted_wifi_dids and d.online is True:
                    d.online = False
                if did in self._demoted_wifi_unavail_spec:
                    d.extra["specV2Access"] = False
        self._devices = new
        self._devlist_known = True
        self._seeded_fallback_active = False
        for did in old.keys() - self._devices.keys():
            self._last_op_rtt_ms.pop(did, None)
            self._pushed_keys.pop(did, None)
            self._confirmed_online_dids.pop(did, None)
            self._demoted_wifi_dids.discard(did)
            self._demoted_wifi_unavail_spec.discard(did)
            lock = self._did_locks.get(did)
            if lock is not None and not lock.locked():
                self._did_locks.pop(did, None)
        self._sync_native_prop_diff()
        if publish:
            self._publish_devices(old, new)
    def is_device_confirmed_online(self, did: str) -> bool:
        """Return True once *did* has live push/read/write/action confirmation within TTL."""
        ts = self._confirmed_online_dids.get(did)
        return ts is not None and (time.monotonic() - ts) < _CONFIRMED_ONLINE_TTL_S
    def is_device_offline_authoritative(self, did: str) -> bool:
        """Return False when link is down or *did* is passive BLE, proxy, absent, unmanaged, or sleepy."""
        if not self.connected or did.startswith(("blt.", "proxy.")):
            return False
        dev = self._devices.get(did)
        if dev is None:
            return False
        if not _flag_enabled(dev.extra.get("specV2Access")) and not _flag_enabled(dev.extra.get("pushAvailable")):
            return False
        if is_sleepy_device_info(dev):
            return False
        return True

    def _mark_confirmed_online(self, did: str, *, emit: bool = True) -> bool:
        if not did:
            return False
        now = time.monotonic()
        dev = self._devices.get(did)
        was_demoted = did in self._demoted_wifi_dids or did in self._demoted_wifi_unavail_spec
        self._demoted_wifi_dids.discard(did)
        if did in self._demoted_wifi_unavail_spec:
            self._demoted_wifi_unavail_spec.discard(did)
            if dev is not None:
                dev.extra["specV2Access"] = True
        if was_demoted:
            # native dedup was off for this did while demoted; drop its stale values, re-enable it
            for siid, piid in list(self._pushed_keys.get(did, ())):
                self._invalidate_native_prop(did, siid, piid)
            self._schedule_native_prop_sync()
        was_offline = dev is not None and dev.online is False
        was_confirmed = self.is_device_confirmed_online(did)
        if len(self._confirmed_online_dids) >= 8192 and did not in self._confirmed_online_dids:
            self._confirmed_online_dids.clear()
        self._confirmed_online_dids[did] = now
        if was_offline and dev is not None:
            dev.online = True
        if was_confirmed and not was_offline:
            return False
        if emit and did not in self._excluded and dev is not None:
            self.bus.publish(B.AVAILABILITY, B.AvailEvent(did, True, self.kind, origin=self))
        return True
    def _publish_devices(self, old: dict[str, DeviceInfo], new: dict[str, DeviceInfo]) -> None:
        devs = list(new.values())
        for d in devs:
            prev = old.get(d.did)
            if d.online is False:
                self._confirmed_online_dids.pop(d.did, None)
            elif (
                prev is not None
                and prev.online is False
                and d.online is True
                and not self._is_top_level_wifi(d)
            ):
                self._mark_confirmed_online(d.did, emit=False)
            if d.online is not None and (prev is None or prev.online != d.online):
                self.bus.publish(B.AVAILABILITY, B.AvailEvent(d.did, d.online, self.kind, origin=self))
        for did in old.keys() - new.keys():
            self._confirmed_online_dids.pop(did, None)
            self._demoted_wifi_dids.discard(did)
            self._demoted_wifi_unavail_spec.discard(did)
            self.bus.publish(B.AVAILABILITY, B.AvailEvent(did, False, self.kind, origin=self))
        self.bus.publish(B.DEVICES, B.DevicesEvent(self.kind, list(devs), origin=self))
    async def set_excluded(self, excluded: Iterable[str]) -> None:
        """Stop MQTT subscriptions for excluded DIDs and re-subscribe newly included ones."""
        self._excluded = normalize_excluded(excluded)
        self._sync_native_prop_diff()
        if self._mqtt is not None and self.connected:
            try:
                await self._sync_subscriptions()
            except (TransportError, MqttError) as exc:
                _LOG.debug("central_mips exclusion sync deferred: %s", exc)
    async def _sync_subscriptions(self) -> None:
        client = self._mqtt
        if client is None:
            return
        # push only for non-excluded devices the hub says it can push for
        want = {
            did for did, d in self._devices.items()
            if _is_safe_mips_topic_did(did)
            and did not in self._excluded
            and _flag_enabled(d.extra.get("pushAvailable"))
        }
        new = [did for did in want if did not in self._subscribed]
        for chunk in chunked(new, max(1, _SUB_CHUNK // 2)):
            filters = []
            for did in chunk:
                filters += [
                    (P.prop_filter(did, local_bus=self._local_bus), P.QOS),
                    (P.event_filter(did, local_bus=self._local_bus), P.QOS),
                ]
            try:
                await client.subscribe(filters)
            except MqttError:
                if len(chunk) <= 1 or client is not self._mqtt:
                    raise
                for did in chunk:
                    per_did = [
                        (P.prop_filter(did, local_bus=self._local_bus), P.QOS),
                        (P.event_filter(did, local_bus=self._local_bus), P.QOS),
                    ]
                    try:
                        await client.subscribe(per_did)
                        self._subscribed.add(did)
                    except MqttError as exc:
                        _LOG.debug("central_mips: skipped rejected push subscription for %s (%s)", did, exc)
                continue
            self._subscribed.update(chunk)
        gone = [did for did in self._subscribed if did not in want]
        for chunk in chunked(gone, max(1, _SUB_CHUNK // 2)):
            filters = []
            for did in chunk:
                filters += [
                    P.prop_filter(did, local_bus=self._local_bus),
                    P.event_filter(did, local_bus=self._local_bus),
                ]
            await client.unsubscribe(filters)
            self._subscribed.difference_update(chunk)
    def has_push(self, did: str) -> bool:
        """Push is live for this device now: link up, its push subscribed, device online.
        A device the hub cannot push for (``pushAvailable: false``) still needs polling."""
        if not self.connected or did not in self._subscribed:
            return False
        dev = self._devices.get(did)
        return dev is not None and dev.online is not False
    def is_local_mips_push(self, did: str) -> bool:
        """True when *did* is actively covered by local MIPS push on this central hub."""
        return self.has_push(did)
    def has_pushed_key(
        self,
        did: str,
        siid: int,
        piid: int,
        *,
        max_age_s: float | None = None,
    ) -> bool:
        """Return True if a live MIPS property push for ``(did, siid, piid)`` was observed."""
        if not self.has_push(did):
            return False
        kmap = self._pushed_keys.get(did)
        if not kmap:
            return False
        ts = kmap.get((siid, piid))
        if ts is None:
            return False
        if max_age_s is not None and (time.monotonic() - ts) > float(max_age_s):
            return False
        return True
    def can_reach(self, did: str) -> bool:
        if not self.connected or did in self._excluded:
            return False
        dev = self._devices.get(did)
        # the hub controls a device only when it is online and spec-v2 capable
        return (dev is not None and dev.online is not False
                and _flag_enabled(dev.extra.get("specV2Access")))
    @staticmethod
    def _is_top_level_wifi(dev: DeviceInfo | None) -> bool:
        return (
            dev is not None
            and not dev.parent_did
            and str(dev.protocol or "").strip().lower() == "wifi"
        )

    def is_standby_for(self, did: str) -> bool:
        """Keep unconfirmed cloud-seeded or top-level Wi-Fi entries behind live direct LAN."""
        if self.is_device_confirmed_online(did):
            return False
        if self._seeded_fallback_active and not self._devlist_known:
            return True
        return did not in self._last_op_rtt_ms and self._is_top_level_wifi(self._devices.get(did))

    def _demote_unreachable_dids(
        self,
        dids: Iterable[str],
        *,
        unsupported: bool = False,
        unbound_write: bool = False,
        all_offline_codes: bool = False,
    ) -> None:
        seeded_unverified = self._seeded_fallback_active and not self._devlist_known
        native_dirty = False
        for did in set(dids):
            was_confirmed = self.is_device_confirmed_online(did)
            dev = self._devices.get(did)
            is_wifi = self._is_top_level_wifi(dev)
            if unsupported:
                if not was_confirmed and dev is not None and (seeded_unverified or unbound_write or is_wifi):
                    had_spec = _flag_enabled(dev.extra.get("specV2Access"))
                    dev.extra["specV2Access"] = False
                    if is_wifi and had_spec and len(self._demoted_wifi_unavail_spec) < 8192:
                        self._demoted_wifi_unavail_spec.add(did)
                        native_dirty = True
                continue
            self._confirmed_online_dids.pop(did, None)
            if all_offline_codes or (not was_confirmed and (seeded_unverified or is_wifi)):
                was_online = dev.online if dev is not None else None
                if dev is not None:
                    dev.online = False
                if is_wifi and len(self._demoted_wifi_dids) < 8192:
                    native_dirty = native_dirty or did not in self._demoted_wifi_dids
                    self._demoted_wifi_dids.add(did)
                if was_online is not False and did not in self._excluded:
                    self.bus.publish(B.AVAILABILITY, B.AvailEvent(did, False, self.kind, origin=self))
        if native_dirty:
            # let repeated values reach _on_message so a live push can restore the device
            self._sync_native_prop_diff()
    def _record_did_rtts(self, rtt_by_did: dict[str, list[float]]) -> None:
        link_ms = (
            float(self.health.rtt_ms_ewma)
            if self.health.rtt_ms_ewma is not None and not self._rtt_seed
            else None
        )
        for did, samples in rtt_by_did.items():
            med_ms = statistics.median(samples)
            dev_info = self._devices.get(did)
            if link_ms is not None and dev_info is not None and dev_info.parent_did:
                self._last_op_rtt_ms[did] = min(med_ms, link_ms)
            else:
                self._last_op_rtt_ms[did] = med_ms
    # ------------------------------------------------------------------ control
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        for k in keys:
            self._check(k.did)

        rtt_by_did: dict[str, list[float]] = {}
        batch_rids: set[int] = set()
        countable_errs: list[BaseException] = []

        async def one(k: PropKey) -> PropValue | BaseException:
            # Hub protocol fact (docs/central-protocol.md): reads are serialised per device
            lock = self._did_locks.setdefault(k.did, asyncio.Lock())
            is_ble_passive = k.did.startswith("blt.") or k.piid >= 1000
            to = min(self.request_timeout, 1.2) if is_ble_passive else None
            rtt_box: list[float] = []
            try:
                # Acquire device lock first so waiting for a single device does not occupy
                # a hub-wide read slot during full refresh.
                async with lock, self._read_inflight:
                    res = await self._request(
                        P.M_GET, P.get_payload(k.did, k.siid, k.piid, local_bus=self._local_bus),
                        timeout=to, count_error=False, rtt_out=rtt_box,
                        rid_sink=batch_rids,
                    )
            except TransportError as exc:
                if not is_ble_passive:
                    countable_errs.append(exc)
                return exc
            finally:
                if self._devlist_known and k.did not in self._devices and not lock.locked():
                    self._did_locks.pop(k.did, None)
            if not isinstance(res, dict):
                return PropValue(key=k, value=None, code=CODE_NO_RESULT, source=self.kind)
            item = _unwrap_get_item(res, k)
            code = P.result_code(item) if item is not res else 0
            if code == 0:
                code = P.result_code(res)
            if code == 0 and rtt_box:
                rtt_by_did.setdefault(k.did, []).append(rtt_box[0])
            value = item.get("value") if code == 0 and isinstance(item, dict) else None
            return PropValue(key=k, value=value, code=code, source=self.kind)

        try:
            results = await asyncio.gather(*(one(k) for k in keys))
        finally:
            self._drain_stale_pending(batch_rids)
        self._record_did_rtts(rtt_by_did)
        if keys and all(isinstance(r, BaseException) for r in results):
            if any("timed out" in str(r).lower() or "timeout" in str(r).lower() for r in results):
                self._demote_unreachable_dids(k.did for k in keys)
            if countable_errs:
                first_msg = str(countable_errs[0])
                self._record_error(f"{P.M_GET} timeout" if "timed out" in first_msg else first_msg)
            first_err = results[0]
            if isinstance(first_err, BaseException):
                raise TransportError(f"get_props failed: {first_err}") from first_err
            raise TransportError(f"get_props failed: {first_err}")
        out = [
            r if isinstance(r, PropValue)
            else PropValue(key=k, value=None, code=CODE_TIMEOUT, source=self.kind)
            for k, r in zip(keys, results, strict=True)
        ]
        if out and all(o.code in (-4003, -4004) for o in out):
            self._demote_unreachable_dids((o.key.did for o in out), unsupported=True)
            raise NotSupported("central_mips: property not supported on hub")
        if out and all(o.code in (CODE_TIMEOUT, P.CODE_HUB_TIMEOUT, -704042011, -704083036) for o in out):
            all_offline_codes = all(o.code in (-704042011, -704083036) for o in out)
            self._demote_unreachable_dids((o.key.did for o in out), all_offline_codes=all_offline_codes)
            if countable_errs:
                raise TransportError("get_props failed: hub could not reach device") from countable_errs[0]
            raise TransportError("get_props failed: hub could not reach device")
        for pv in out:
            if pv.code == 0:
                self._prop_diff.invalidate_key(pv.key.did, pv.key.siid, pv.key.piid)
                self._invalidate_native_prop(pv.key.did, pv.key.siid, pv.key.piid)
                self._mark_confirmed_online(pv.key.did)
        return out
    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        values = list(values)
        if not values:
            return []
        for v in values:
            self._check(v.key.did)
            self._prop_diff.invalidate_key(v.key.did, v.key.siid, v.key.piid)
            self._invalidate_native_prop(v.key.did, v.key.siid, v.key.piid)

        rtt_by_did: dict[str, list[float]] = {}
        batch_rids: set[int] = set()
        errs: list[BaseException] = []

        async def one(v: PropValue) -> PropValue:
            k = v.key
            rtt_box: list[float] = []
            try:
                res = await self._request(
                    P.M_SET,
                    P.set_payload(k.did, k.siid, k.piid, v.value, self._next_rpc_id(),
                                  local_bus=self._local_bus),
                    count_error=False,
                    rtt_out=rtt_box,
                    rid_sink=batch_rids,
                )
            except TransportError as exc:
                errs.append(exc)
                return PropValue(key=k, value=v.value, code=CODE_TIMEOUT, source=self.kind)
            code = _set_code(res, k.did)
            if code == 0 and rtt_box:
                rtt_by_did.setdefault(k.did, []).append(rtt_box[0])
            return PropValue(key=k, value=v.value, code=code, source=self.kind)

        try:
            out = list(await asyncio.gather(*(one(v) for v in values)))
        finally:
            self._drain_stale_pending(batch_rids)
        if values and len(errs) == len(values):
            first_msg = str(errs[0])
            self._record_error(f"{P.M_SET} timeout" if "timed out" in first_msg else first_msg)
        self._record_did_rtts(rtt_by_did)
        if out and all(o.code in (-4003, -4004) for o in out):
            self._demote_unreachable_dids(
                (o.key.did for o in out), unsupported=True, unbound_write=True
            )
            raise NotSupported("central_mips: device not bound to hub")
        if out and all(o.code in (CODE_TIMEOUT, P.CODE_HUB_TIMEOUT, -704042011, -704083036) for o in out):
            all_offline_codes = all(o.code in (-704042011, -704083036) for o in out)
            self._demote_unreachable_dids((o.key.did for o in out), all_offline_codes=all_offline_codes)
            if errs:
                ambig = next((e for e in errs if isinstance(e, AmbiguousTransportError)), None)
                cause = ambig or errs[0]
                msg = str(cause)
                is_to = "timeout" in msg.lower() or "timed out" in msg.lower()
                if ambig is not None:
                    raise AmbiguousTransportError(
                        f"set_props {'timed out' if is_to else 'failed'}: {msg}"
                    ) from cause
                if is_to:
                    raise TransportError(f"set_props timed out: {msg}") from cause
                raise TransportError(f"set_props failed: {msg}") from cause
            raise TransportError("set_props timed out: hub could not reach device")
        for pv in out:
            if pv.code in (0, 1):
                self._mark_confirmed_online(pv.key.did)
        return out
    async def call_action(self, call: ActionCall) -> dict:
        self._check(call.did)
        dev = self._devices.get(call.did)
        if dev is not None and any(isinstance(p, str) for p in call.params):
            model_low = str(dev.model or "").strip().lower()
            if ".wifispeaker." in model_low or model_low.startswith("xiaomi.wifispeaker"):
                # Speaker TTS / NLP text directives depend on Xiaomi Cloud MiBrain synthesis;
                # local Central Hub MIPS action either returns a silent no-op or times out (-10006).
                raise NotSupported("central_mips: speaker text action requires cloud MiBrain")
        try:
            res = await self._request(
                P.M_RPC,
                P.action_payload(call.did, call.siid, call.aiid, list(call.params),
                                 self._next_rpc_id(), local_bus=self._local_bus),
            )
        except Exception as exc:
            if "timed out" in str(exc).lower() or "timeout" in str(exc).lower():
                self._demote_unreachable_dids((call.did,))
            raise
        if isinstance(res, dict) and isinstance(res.get("result"), dict) and "code" in res["result"]:
            body = dict(res["result"])
            code = body.get("code")
            if code == 0:
                self._mark_confirmed_online(call.did)
            elif code in (-4003, -4004):
                self._demote_unreachable_dids((call.did,), unsupported=True, unbound_write=(code == -4003))
            elif code in (CODE_TIMEOUT, P.CODE_HUB_TIMEOUT, -704042011, -704083036):
                self._demote_unreachable_dids(
                    (call.did,), all_offline_codes=code in (-704042011, -704083036)
                )
            return body
        if isinstance(res, dict) and isinstance(res.get("error"), dict):
            err = dict(res["error"])
            err.setdefault("code", CODE_NO_RESULT)
            code = err.get("code")
            if code in (-4003, -4004):
                self._demote_unreachable_dids((call.did,), unsupported=True, unbound_write=(code == -4003))
            elif code in (CODE_TIMEOUT, P.CODE_HUB_TIMEOUT, -704042011, -704083036):
                self._demote_unreachable_dids(
                    (call.did,), all_offline_codes=code in (-704042011, -704083036)
                )
            return err
        return {"code": CODE_NO_RESULT, "message": "invalid result"}
    # ------------------------------------------------------------------ scenes
    async def list_scenes(self) -> list[Any]:
        """Hub-local scenes (Mijia action groups)."""
        res = await self._request(P.M_SCENES, {})
        if not isinstance(res, dict) or "result" not in res:
            raise TransportError("getMijiaActionGroupList: invalid result")
        return res["result"] if isinstance(res["result"], list) else []
    async def run_scene(self, scene_id: str) -> dict:
        res = await self._request(P.M_SCENE_RUN, P.scene_run_payload(scene_id))
        if isinstance(res, dict):
            for k in ("result", "error"):
                if k in res:
                    body = res[k]
                    return dict(body) if isinstance(body, dict) else {"code": 0, "result": body}
        return {"code": CODE_NO_RESULT, "message": "invalid result"}
    def _on_bus_prop(self, pv: Any) -> None:
        if isinstance(pv, PropValue) and pv.code == 0 and pv.source is not self.kind:
            self._prop_diff.invalidate_key(pv.key.did, pv.key.siid, pv.key.piid)
            self._invalidate_native_prop(pv.key.did, pv.key.siid, pv.key.piid)
    # ------------------------------------------------------------------ push
    def _on_message(self, topic: str, payload: bytes) -> None:
        if self._topic_cid != self.client_id:
            self._update_topic_cache()
        if topic == self._reply_topic:
            rep = P.decode_reply(payload)
            if rep is None:
                return
            fut = self._pending.pop(rep[0], None)
            if fut is not None and not fut.done():
                fut.set_result(rep[1])
            return
        if topic in self._devlist_topics:
            dids = P.parse_devlist_change(payload)
            if dids:
                self._schedule_refresh(dids)
            return
        for n in P.parse_notifies(self.client_id, topic, payload, local_bus=self._local_bus):
            if n.did in self._excluded:
                continue
            if n.kind == "property":
                raw_code = n.body.get("code")
                if is_strict_int(raw_code) and raw_code != 0:
                    continue
                kmap = self._pushed_keys.setdefault(n.did, {})
                if len(kmap) >= 128 and (n.siid, n.iid) not in kmap:
                    kmap.pop(next(iter(kmap)), None)
                kmap[(n.siid, n.iid)] = time.monotonic()
                val = n.body["value"]
                dev = self._devices.get(n.did)
                if not should_emit_prop(
                    self._prop_diff,
                    n.did,
                    n.siid,
                    n.iid,
                    val,
                    model=dev.model if dev is not None else None,
                    allow_none=True,
                ):
                    # duplicate value: no PROP, but the device was heard
                    self._mark_confirmed_online(n.did)
                    continue
                self.bus.publish(B.PROP, PropValue(key=PropKey(n.did, n.siid, n.iid),
                                                   value=val, source=self.kind))
                self._mark_confirmed_online(n.did)
            else:
                args = n.body.get("arguments", [])
                self.bus.publish(B.EVENT, Event(did=n.did, siid=n.siid, eiid=n.iid,
                                                args=args if isinstance(args, list) else [],
                                                source=self.kind,
                                                origin=self.health.instance_id))
                self._mark_confirmed_online(n.did)
    def _schedule_refresh(self, dids: list[str]) -> None:
        self._changed.update(dids)
        if self._refresh_task is not None and not self._refresh_task.done():
            return

        async def run() -> None:
            await asyncio.sleep(0.2)  # coalesce bursts
            fails = 0
            while self._changed and not self._stopping:
                batch, self._changed = sorted(self._changed), set()
                try:
                    await self._refresh_changed(batch)
                    fails = 0
                except (TransportError, MqttError, TimeoutError, OSError) as exc:
                    if not self.connected:
                        # the reconnect reads the whole list (and subscribes) anyway
                        self._changed.clear()
                        return
                    # keep the change: a device added now would otherwise stay unsubscribed
                    # (no push, never polled) until the next reconnect
                    self._changed.update(batch)
                    fails += 1
                    if fails == 1:
                        _LOG.debug("central_mips device list refresh failed: %s", exc)
                    else:
                        _LOG.debug("central_mips device list refresh failed (%d): %s", fails, exc)
                    await asyncio.sleep(capped_doubling(_REFRESH_RETRY_MIN, _REFRESH_RETRY_MAX, fails - 1))

        rtask = asyncio.get_running_loop().create_task(run(), name="central-mips-devlist-refresh")
        self._refresh_task = rtask

        def _on_refresh_done(t: asyncio.Task[None]) -> None:
            if self._refresh_task is t:
                self._refresh_task = None
            if not t.cancelled():
                with contextlib.suppress(BaseException):
                    exc = t.exception()
                    if exc is not None:
                        _LOG.debug("central_mips device list refresh task failed: %s", exc)

        rtask.add_done_callback(_on_refresh_done)


_FALLBACK_ID: str | None = None


def _is_hub_rpc_failure(exc: BaseException) -> bool:
    """True for a hub-side session RPC failure (reply timeout, bad reply), not an MQTT/socket fault."""
    if not isinstance(exc, TransportError) or isinstance(exc, MqttError):
        return False
    cur: BaseException | None = exc.__cause__
    while cur is not None:
        if isinstance(cur, MqttError) or (isinstance(cur, OSError) and not isinstance(cur, TimeoutError)):
            return False
        cur = cur.__cause__
    return True


def _fallback_client_id() -> str:
    """Numeric per-process id, used only when neither config nor cert supplies one."""
    global _FALLBACK_ID
    if _FALLBACK_ID is None:
        _FALLBACK_ID = str(random.SystemRandom().randint(10**11, 10**12 - 1))
    return _FALLBACK_ID


def _flag_enabled(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str):
        return v.strip().lower() not in ("false", "0", "no")
    return bool(v)


def _unwrap_get_item(res: dict[str, Any], k: PropKey) -> dict[str, Any]:
    if "value" in res or "result" not in res:
        return res
    inner = res["result"]
    if isinstance(inner, dict):
        return inner
    if isinstance(inner, list):
        dicts = [x for x in inner if isinstance(x, dict)]
        for item in dicts:
            if (
                item.get("siid") == k.siid
                and item.get("piid") == k.piid
                and (item.get("did") in (None, "", k.did) or str(item.get("did")) == k.did)
            ):
                return item
        if len(dicts) == 1:
            return dicts[0]
    return res


def _int_code(v: Any) -> int | None:
    return v if is_strict_int(v) else None


def _set_code(res: Any, did: str) -> int:
    """Code of a single set_properties rpc reply."""
    if isinstance(res, dict):
        items = res.get("result")
        if isinstance(items, list):
            matched: dict[str, Any] | None = None
            dicts = [it for it in items if isinstance(it, dict)]
            for it in dicts:
                item_did = it.get("did")
                if item_did not in (None, "") and str(item_did) == did:
                    matched = it
                    break
            if matched is None and len(dicts) == 1 and dicts[0].get("did") in (None, ""):
                matched = dicts[0]
            if matched is not None:
                code = _int_code(matched.get("code"))
                if code is not None:
                    return 0 if is_write_ok(code) else code
            if items in (["ok"], [0]):
                return 0
        elif isinstance(items, dict):
            code = _int_code(items.get("code"))
            if code is not None:
                return 0 if is_write_ok(code) else code
        elif items == "ok" or (is_strict_int(items) and items == 0):
            return 0
        if isinstance(res.get("error"), dict):
            code = _int_code(res["error"].get("code"))
            return code if code is not None and code != 0 else CODE_NO_RESULT
        top_code = _int_code(res.get("code"))
        if top_code is not None:
            return 0 if is_write_ok(top_code) else top_code
    return CODE_NO_RESULT


def _is_safe_mips_topic_did(did: str) -> bool:
    """Return True when *did* is a single safe MQTT topic token with no wildcards or whitespace."""
    return (
        bool(did)
        and did.strip() == did
        and not any(ch in did for ch in ("+", "#", "/", "\x00"))
        and not any(ch.isspace() for ch in did)
    )


def _parse_devlist(result: Any) -> list[DeviceInfo]:
    raw = result.get("devList", result) if isinstance(result, dict) else result
    items: list[tuple[str, dict]] = []
    if isinstance(raw, dict):
        items = [(str(k), v) for k, v in raw.items() if isinstance(v, dict)]
    elif isinstance(raw, list):
        items = [(str(v.get("did", "")), v) for v in raw if isinstance(v, dict)]
    out = []
    for did, v in items:
        if not _is_safe_mips_topic_did(did):
            continue
        raw_urn = v.get("urn") if v.get("urn") is not None else v.get("spec_type")
        # Hub protocol fact (docs/central-protocol.md): an entry without name/urn/model is not usable
        if raw_urn is None or v.get("name") is None or v.get("model") is None:
            continue
        online = v.get("online")
        extra = {k: v[k] for k in ("specV2Access", "pushAvailable", "fw_version") if k in v}
        out.append(DeviceInfo(
            did=did,
            model=str(v.get("model", "")),
            name=str(v.get("name", "")),
            urn=str(raw_urn),
            parent_did=str(v["parent_did"]) if v.get("parent_did") else None,
            protocol=str(v.get("protocol", "")),
            online=bool(online) if online is not None else None,
            extra=extra,
        ))
    return out


__all__ = ["CODE_NO_RESULT", "CODE_TIMEOUT", "CentralMipsConfig", "CentralMipsTransport"]
