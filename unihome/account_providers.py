"""Cloud account sync -> stack providers (miio tokens, central-hub cert, BLE bindkeys, session).

:class:`AccountProviders` holds the latest :class:`~unihome.transports.cloud.AccountSnapshot`
and serves it, cached and non-blocking, through the provider protocols of
:mod:`unihome.stack`:

* ``devices()`` / ``cloud()``  -> :class:`unihome.stack.TokenProvider` (miio LAN tokens, rooms)
* ``central_cert()``           -> :class:`unihome.stack.CertProvider`
* ``key_provider()``           -> :class:`unihome.ble.KeyProvider` (one object, refreshed in place)

After a new sync call :meth:`update`, then ``Stack.apply_account`` (or ``Stack.rescan``) so
transports whose source just appeared are added.

The central hub's CA is not part of the account. :class:`PinningCertProvider` takes it from
the options (``central.ca_pem``) or, failing that, pins the hub's certificate on first contact
(trust on first use) and stores the pin through ``Providers.persist``. TLS verification of the
real connection is never turned off; a hub whose certificate changes later fails closed.

Nothing here logs a token, a key or a certificate (only SHA-256 fingerprints).
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import os
import shutil
import ssl
import tempfile
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

from unihome.core.types import DeviceInfo

_LOG = logging.getLogger(__name__)


def _b(v: Any) -> bytes:
    if v is None:
        return b""
    return v if isinstance(v, bytes) else str(v).encode("ascii")


class AccountProviders:
    """Token, certificate and BLE-key provider backed by the last account snapshot."""

    def __init__(self, snapshot: Any = None, session: Mapping[str, Any] | None = None, *,
                 ca_pem: str | bytes | None = None) -> None:
        self._snap: Any = None
        self._session: Mapping[str, Any] | None = None
        self._devices: list[DeviceInfo] = []
        self.ca_pem = _b(ca_pem)
        self._keys: Any = None
        self.generation = 0
        self.update(snapshot, session)

    # -- refresh ----------------------------------------------------------
    def update(self, snapshot: Any, session: Mapping[str, Any] | None = None) -> None:
        """Replace the snapshot (and the cloud session when given). Cheap, no I/O."""
        self._snap = snapshot
        if session is not None:
            self._session = session
        self._devices = self._build_devices(snapshot)
        if self._keys is not None:
            self._keys.replace(self.key_entries())
        self.generation += 1

    def logout(self) -> None:
        self._session = None
        self.update(None)

    @staticmethod
    def _build_devices(snap: Any) -> list[DeviceInfo]:
        if snap is None:
            return []
        tokens = dict(getattr(snap, "miio_tokens", None) or {})
        room_of = getattr(snap, "room_of", None)
        homes = {h.id: h.name for h in getattr(snap, "homes", None) or ()}
        out = []
        for d in getattr(snap, "devices", None) or ():
            extra = dict(d.extra or {})
            room = room_of(d.did) if callable(room_of) else None
            if room is not None:
                extra.setdefault("room", room.name)
                if homes.get(room.home_id):
                    extra.setdefault("home", homes[room.home_id])
            token = d.token or tokens.get(d.did)
            out.append(DeviceInfo(did=d.did, model=d.model, name=d.name, urn=d.urn, token=token,
                                  ip=d.ip, mac=d.mac, parent_did=d.parent_did,
                                  protocol=d.protocol, online=d.online, extra=extra))
        return out

    # -- TokenProvider ----------------------------------------------------
    def devices(self) -> list[DeviceInfo]:
        return list(self._devices)

    def cloud(self) -> Mapping[str, Any] | None:
        return self._session

    # -- CertProvider -----------------------------------------------------
    def central_cert(self) -> Any | None:
        """Client cert for the central hub. ``ca_pem`` may be empty: the stack's
        :class:`PinningCertProvider` fills it from the options or a TOFU pin."""
        cert = getattr(self._snap, "central_cert", None) if self._snap is not None else None
        if cert is None:
            return None
        from unihome.transports.central_mips import CertBundle

        # the MQTT client id is the install id the CN hashes, not the CN itself
        return CertBundle(ca_pem=self.ca_pem, cert_pem=_b(cert.cert_pem), key_pem=_b(cert.key_pem),
                          client_id=str(getattr(cert, "client_id", "") or ""))

    # -- BLE KeyProvider --------------------------------------------------
    def key_entries(self) -> list[Any]:
        from unihome.ble import BleKeyInfo

        keys = dict(getattr(self._snap, "ble_bindkeys", None) or {}) if self._snap is not None else {}
        out = []
        for d in self._devices:
            if not d.mac or d.did not in keys:
                continue
            try:
                out.append(BleKeyInfo.from_hex(d.mac, keys[d.did], did=d.did, model=d.model, name=d.name))
            except ValueError:
                _LOG.debug("skipping a malformed bindkey")
        return out

    def key_provider(self) -> Any:
        """One :class:`~unihome.ble.CachedKeyProvider`, refreshed in place on :meth:`update`."""
        if self._keys is None:
            from unihome.ble import CachedKeyProvider

            self._keys = CachedKeyProvider(self.key_entries())
        return self._keys

    def __repr__(self) -> str:
        return f"AccountProviders(devices={len(self._devices)}, logged_in={self._session is not None})"


# ---- central hub CA: options or trust on first use ---------------------------------------

FetchFn = Callable[[str, int, Any, float], Awaitable[bytes]]


def fingerprint(pem: bytes) -> str:
    der = ssl.PEM_cert_to_DER_cert(pem.decode("ascii"))
    return hashlib.sha256(der).hexdigest()


def _client_ctx_for_fetch(bundle: Any) -> ssl.SSLContext:
    # Only used to READ the hub's certificate for pinning; nothing but the handshake is sent
    # and the connection is closed at once. The real connection verifies against the pin.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    if bundle is not None and getattr(bundle, "cert_pem", b"") and getattr(bundle, "key_pem", b""):
        tmp = tempfile.mkdtemp(prefix="unihome-pin-")
        try:
            os.chmod(tmp, 0o700)
            cpath, kpath = os.path.join(tmp, "c.pem"), os.path.join(tmp, "k.pem")
            for path, data in ((cpath, bundle.cert_pem), (kpath, bundle.key_pem)):
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
            ctx.load_cert_chain(cpath, kpath)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return ctx


async def fetch_peer_ca(host: str, port: int, bundle: Any, timeout: float = 5.0) -> bytes:
    """PEM of the top certificate the hub presents (its root when the chain is sent)."""
    ctx = await asyncio.to_thread(_client_ctx_for_fetch, bundle)
    _r, w = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=ctx), timeout)
    try:
        sslobj = w.get_extra_info("ssl_object")
        chain_fn = getattr(sslobj, "get_unverified_chain", None)    # Python 3.13+
        chain = chain_fn() if callable(chain_fn) else None
        if chain:
            top = chain[-1]
            der = top if isinstance(top, bytes) else top.public_bytes(getattr(ssl, "ENCODING_DER", 2))
        else:
            der = sslobj.getpeercert(binary_form=True)
    finally:
        w.close()
        try:
            await w.wait_closed()
        except Exception:
            pass
    if not der:
        raise ssl.SSLError("hub sent no certificate")
    return ssl.DER_cert_to_PEM_cert(der).encode("ascii")


# The hub broker's client and server certs chain to one fixed Xiaomi root ("Mijia Root",
# C=CN, EC P-256, valid 2016-2066). We do not ship it; we recognise it by the SHA-256 of
# its DER bytes and accept it from any local source that holds it.
MIJIA_ROOT_DER_SHA256 = "0efa59bd969170149136a494c735d2fabad3bddf28345c0d3435e9b337be8bbe"


def _pem_blocks(data: bytes) -> list[bytes]:
    out, cur = [], []
    for line in data.decode("ascii", "ignore").splitlines():
        if "BEGIN CERTIFICATE" in line:
            cur = [line]
        elif cur:
            cur.append(line)
            if "END CERTIFICATE" in line:
                out.append(("\n".join(cur) + "\n").encode("ascii"))
                cur = []
    return out


def mijia_root_from(data: bytes | str | None) -> bytes:
    """The Mijia Root PEM if ``data`` (one PEM or a bundle) contains it, else b""."""
    if not data:
        return b""
    raw = data.encode("ascii", "ignore") if isinstance(data, str) else data
    for block in _pem_blocks(raw):
        try:
            der = ssl.PEM_cert_to_DER_cert(block.decode("ascii"))
        except ValueError:
            continue
        if hashlib.sha256(der).hexdigest() == MIJIA_ROOT_DER_SHA256:
            return block
    return b""


def _read_small(path: str, limit: int = 64 * 1024) -> bytes:
    with open(path, "rb") as f:
        return f.read(limit)


def ha_xiaomi_home_ca_paths(config_dir: str) -> list[str]:
    """Where an existing official integration on the same HA keeps its copy of the root."""
    return [os.path.join(config_dir, ".storage", "xiaomi_home", "cert", "mihome_ca.cert")]


class PinningCertProvider:
    """Async ``get_certs()`` for the central transport: client cert from ``base``, CA from
    ``ca_pem`` (options) or the stored pin for the hub, else pinned on first contact."""

    def __init__(self, base: Any, *, hubs: Iterable[Mapping[str, Any]] = (), ca_pem: str | bytes | None = None,
                 pins: dict[str, dict[str, str]] | None = None,
                 persist: Callable[[str, Any], Any] | None = None,
                 fetch: FetchFn | None = None, timeout: float = 5.0,
                 root_paths: Iterable[str] = ()) -> None:
        self._base = base
        self._root_paths = [str(p) for p in root_paths]
        self._hubs = [dict(h) for h in hubs if h.get("host")]
        self._ca = _b(ca_pem)
        self.pins = pins if pins is not None else {}
        self._persist = persist
        self._fetch = fetch or fetch_peer_ca
        self._timeout = timeout
        self._lock = asyncio.Lock()

    async def _bundle(self) -> Any:
        from unihome.transports.central_mips import CertsUnavailable

        b = self._base
        if b is None:
            raise CertsUnavailable("no central-hub client certificate yet")
        if hasattr(b, "get_certs"):
            return await b.get_certs()
        bundle = b.central_cert()
        if bundle is None:
            raise CertsUnavailable("no central-hub client certificate yet")
        return bundle

    async def get_certs(self) -> Any:
        from unihome.transports.central_mips import CertBundle, CertsUnavailable

        bundle = await self._bundle()
        ca = self._ca or _b(getattr(bundle, "ca_pem", b""))
        if not ca:
            ca = await self._known_root()
        if not ca:
            ca = await self._pinned_ca(bundle)
        if not ca:
            raise CertsUnavailable("central hub CA unknown and no hub to pin")
        return CertBundle(ca_pem=ca, cert_pem=bundle.cert_pem, key_pem=bundle.key_pem,
                          client_id=getattr(bundle, "client_id", ""))

    async def _known_root(self) -> bytes:
        """The pinned Mijia Root from a local file (e.g. the official integration's copy)."""
        for path in self._root_paths:
            try:
                data = await asyncio.to_thread(_read_small, path)
            except OSError:
                continue
            pem = mijia_root_from(data)
            if pem:
                _LOG.info("central hub CA: Mijia Root found in a local file")
                return pem
        return b""

    async def _pinned_ca(self, bundle: Any) -> bytes:
        async with self._lock:
            for hub in self._hubs:
                pin = self.pins.get(str(hub["host"]))
                if pin and pin.get("ca_pem"):
                    return _b(pin["ca_pem"])
            for hub in self._hubs:
                host = str(hub["host"])
                raw_port = hub.get("port")
                first_port = int(raw_port or 18883)
                cand_ports = [first_port]
                if not raw_port and 8883 not in cand_ports:
                    cand_ports.append(8883)
                elif first_port in (8883, 18883):
                    alt = 18883 if first_port == 8883 else 8883
                    if alt not in cand_ports:
                        cand_ports.append(alt)
                pem = b""
                for port in cand_ports:
                    try:
                        pem = await self._fetch(host, port, bundle, self._timeout)
                        break
                    except (TimeoutError, OSError, ssl.SSLError) as exc:
                        _LOG.info("central hub %s:%s: certificate not fetched (%s)", host, port, type(exc).__name__)
                        continue
                if not pem:
                    continue
                root = mijia_root_from(pem)
                if root:   # the hub sent the known root: no trust-on-first-use needed
                    return root
                fp = fingerprint(pem)
                self.pins[host] = {"ca_pem": pem.decode("ascii"), "sha256": fp}
                _LOG.warning("central hub %s: pinned certificate sha256=%s (trust on first use)", host, fp)
                if self._persist is not None:
                    res = self._persist("central_pins", dict(self.pins))
                    if inspect.isawaitable(res):
                        await res
                return pem
        return b""

    def report_auth_failure(self) -> Any:
        """The hub refused the client cert: let the cert's owner renew it."""
        hook = getattr(self._base, "report_auth_failure", None)
        return hook() if callable(hook) else None

    def __repr__(self) -> str:
        return f"PinningCertProvider(pins={sorted(self.pins)})"
