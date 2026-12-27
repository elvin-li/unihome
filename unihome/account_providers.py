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
import ipaddress
import logging
import math
import os
import ssl
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

from unihome.core.types import DeviceInfo

try:
    from unihome.transports.central_mips.certs import CertsUnavailable as _CertsUnavailable
except ImportError:
    class _CertsUnavailable(Exception):  # type: ignore[no-redef]
        pass

# one PEM splitter and one in-memory chain loader for the hub certs (shared with central_mips)
from unihome.transports.central_mips.certs import (
    MIJIA_ROOT_DER_SHA256,
    MIOT_CENTRAL_GW_DER_SHA256,
    _pem_cert_blocks as _pem_blocks,
    load_cert_chain_pem,
)


class CertPinMismatchError(_CertsUnavailable):
    """Stored TOFU pin for a central hub does not match the live leaf certificate."""

    def __init__(
        self,
        hub_key: str,
        expected_sha256: str,
        actual_sha256: str,
        message: str | None = None,
    ) -> None:
        self.hub_key = hub_key
        self.expected_sha256 = expected_sha256
        self.actual_sha256 = actual_sha256
        super().__init__(
            message
            or f"central hub {hub_key} certificate pin mismatch: expected {expected_sha256}, got {actual_sha256}"
        )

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
        home_list = list(getattr(snap, "homes", None) or ())
        homes = {h.id: h.name for h in home_list}
        home_of_did: dict[str, str] = {}
        room_by_did: dict[str, Any] = {}
        for h in home_list:
            hname = getattr(h, "name", None)
            if hname:
                for did in (getattr(h, "dids", None) or ()):
                    home_of_did[did] = hname
            for r in (getattr(h, "rooms", None) or ()):
                for did in (getattr(r, "dids", None) or ()):
                    room_by_did.setdefault(did, r)
        use_room_fn = not room_by_did and callable(room_of)
        out = []
        for d in getattr(snap, "devices", None) or ():
            extra = dict(d.extra or {})
            room = room_of(d.did) if use_room_fn else room_by_did.get(d.did)
            if room is not None:
                extra.setdefault("room", room.name)
                if homes.get(room.home_id):
                    extra.setdefault("home", homes[room.home_id])
            elif home_of_did.get(d.did):
                extra.setdefault("home", home_of_did[d.did])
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
        from unihome.ble.mibeacon import is_placeholder_bindkey

        keys = dict(getattr(self._snap, "ble_bindkeys", None) or {}) if self._snap is not None else {}
        out = []
        for d in self._devices:
            if not d.mac:
                continue
            has_key = d.did in keys
            is_ble = has_key or d.did.startswith("blt.") or str(d.protocol or "").strip().lower() in ("ble", "bt")
            if not is_ble:
                continue
            raw_bk = str(keys.get(d.did) or "").strip() if has_key else ""
            bk = "" if is_placeholder_bindkey(raw_bk) else raw_bk
            try:
                out.append(BleKeyInfo.from_hex(d.mac, bk, did=d.did, model=d.model, name=d.name))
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


_FETCH_CTX_CACHE: tuple[tuple[Any, Any], ssl.SSLContext] | None = None


def _client_ctx_for_fetch(bundle: Any) -> ssl.SSLContext:
    # Reads the hub certificate for pinning; only the TLS handshake runs
    # before closing. The real connection verifies against the pin.
    global _FETCH_CTX_CACHE
    cert_pem = getattr(bundle, "cert_pem", b"") if bundle is not None else b""
    key_pem = getattr(bundle, "key_pem", b"") if bundle is not None else b""
    if cert_pem and key_pem:
        key = (cert_pem, key_pem)
        cached = _FETCH_CTX_CACHE
        if cached is not None and cached[0] == key:
            return cached[1]
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    if cert_pem and key_pem:
        load_cert_chain_pem(ctx, cert_pem, key_pem, prefix="unihome-pin-")
        _FETCH_CTX_CACHE = (key, ctx)
    return ctx


def _is_self_signed_ca_pem(pem_bytes: bytes) -> bool:
    from unihome.transports.central_mips.certs import is_ca_cert

    if not is_ca_cert(pem_bytes):
        return False
    try:
        from cryptography import x509

        cert = x509.load_pem_x509_certificate(pem_bytes)
        return cert.subject == cert.issuer
    except Exception:
        return False


def _select_peer_ca(chain_ders: list[bytes]) -> bytes:
    from unihome.transports.central_mips.certs import is_ca_cert

    chain_pems = [ssl.DER_cert_to_PEM_cert(der).encode("ascii") for der in chain_ders]
    all_pem = b"".join(chain_pems)
    known_root = mijia_root_from(all_pem)
    if known_root:
        return known_root
    if getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0):
        known_ca = mijia_ca_bundle_from(all_pem)
        if known_ca:
            return known_ca
    for pem_b in chain_pems:
        if _is_self_signed_ca_pem(pem_b):
            return pem_b
    for pem_b in chain_pems:
        if not is_ca_cert(pem_b):
            return pem_b
    return chain_pems[0]


async def fetch_peer_ca(host: str, port: int, bundle: Any, timeout: float = 5.0) -> bytes:
    """PEM of the hub's root CA (when sent) or leaf cert for TOFU pinning."""
    ctx = await asyncio.to_thread(_client_ctx_for_fetch, bundle)
    der: bytes | None = None
    w: asyncio.StreamWriter | None = None
    t_val = float(timeout)
    close_timeout = min(max(t_val, 0.0), 2.0) if math.isfinite(t_val) else 2.0
    try:
        async with asyncio.timeout(timeout):
            _r, w = await asyncio.open_connection(host, port, ssl=ctx)
            sslobj = w.get_extra_info("ssl_object")
            if sslobj is None:
                raise ssl.SSLError("hub sent no certificate")
            chain_fn = getattr(sslobj, "get_unverified_chain", None)    # Python 3.13+
            chain = chain_fn() if callable(chain_fn) else None
            if chain:
                enc_der = getattr(ssl, "ENCODING_DER", 2)
                chain_ders = [
                    c if isinstance(c, bytes) else c.public_bytes(enc_der)
                    for c in chain
                ]
                return await asyncio.to_thread(_select_peer_ca, chain_ders)
            der = sslobj.getpeercert(binary_form=True)
    finally:
        if w is not None:
            w.close()
            try:
                async with asyncio.timeout(close_timeout):
                    await w.wait_closed()
            except TimeoutError:
                transport = getattr(w, "transport", None)
                abort = getattr(transport, "abort", None)
                if callable(abort):
                    abort()
            except Exception:
                pass
    if not der:
        raise ssl.SSLError("hub sent no certificate")
    return ssl.DER_cert_to_PEM_cert(der).encode("ascii")


def _extract_known_ca_blocks(data: bytes | str | None, *, require_root: bool) -> bytes:
    if not data:
        return b""
    raw = data.encode("ascii", "ignore") if isinstance(data, str) else data
    kept: list[bytes] = []
    has_root = False
    allowed = (MIJIA_ROOT_DER_SHA256, MIOT_CENTRAL_GW_DER_SHA256)
    for block in _pem_blocks(raw):
        try:
            der = ssl.PEM_cert_to_DER_cert(block.decode("ascii"))
        except ValueError:
            continue
        digest = hashlib.sha256(der).hexdigest()
        if digest in allowed:
            kept.append(block)
            if digest == MIJIA_ROOT_DER_SHA256:
                has_root = True
    if require_root and not has_root:
        return b""
    return b"".join(kept)


def mijia_ca_bundle_from(data: bytes | str | None) -> bytes:
    """Return all Mijia Root / MIOT CENTRAL GATEWAY PEM blocks present in ``data``, else b""."""
    return _extract_known_ca_blocks(data, require_root=False)


def mijia_root_from(data: bytes | str | None) -> bytes:
    """Return Mijia Root (plus MIOT CENTRAL GATEWAY if bundled alongside it) when ``data``
    contains Mijia Root, else b""."""
    return _extract_known_ca_blocks(data, require_root=True)


def _read_small(path: str, limit: int = 64 * 1024) -> bytes:
    with open(path, "rb") as f:
        return f.read(limit)


def ha_xiaomi_home_ca_paths(config_dir: str) -> list[str]:
    """Where an existing official integration on the same HA keeps its copy of the root."""
    return [os.path.join(config_dir, ".storage", "xiaomi_home", "cert", "mihome_ca.cert")]


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def _hub_key(hub: Mapping[str, Any]) -> str:
    """Stable hub key: hub_id -> non-IP name -> host:port (or host)."""
    hub_id = str(hub.get("hub_id") or "").strip()
    if hub_id:
        return hub_id
    name = str(hub.get("name") or "").strip()
    if name and not _is_ip(name):
        return name
    host = str(hub.get("host") or "").strip()
    port = hub.get("port")
    return f"{host}:{int(port)}" if port else host


class PinningCertProvider:
    """Async ``get_certs()`` for the central transport: client cert from ``base``, CA from
    ``ca_pem`` (options) or the stored pin for the hub, else pinned on first contact."""

    def __init__(self, base: Any, *, hubs: Iterable[Mapping[str, Any]] = (), ca_pem: str | bytes | None = None,
                 pins: dict[str, dict[str, Any]] | None = None,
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
        self._persist_lock = asyncio.Lock()
        self._persist_gen = 0
        self._persisted_gen = 0
        self._known_ca: bytes | None = None
        self._root_miss_until: float = 0.0
        self._bg_tasks: set[asyncio.Task[Any]] = set()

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
        from unihome.transports.central_mips.certs import is_ca_cert

        bundle = await self._bundle()
        bundle_ca = _b(getattr(bundle, "ca_pem", b""))
        ca = self._ca or (bundle_ca if bundle_ca and is_ca_cert(bundle_ca) else b"")
        if not ca:
            ca = self._known_ca or b""
        if not ca:
            ca = await self._known_root()
        if not ca:
            ca = await self._pinned_ca(bundle)
        if not ca and bundle_ca:
            ca = bundle_ca
        if not ca:
            raise CertsUnavailable("central hub CA unknown and no hub to pin")
        return CertBundle(ca_pem=ca, cert_pem=bundle.cert_pem, key_pem=bundle.key_pem,
                          client_id=getattr(bundle, "client_id", ""))

    def _select_hub_entry(self, host: str, port: int | None = None) -> dict[str, Any]:
        target_host = str(host or "").strip()
        target_port = int(port) if port else None
        host_match: dict[str, Any] | None = None
        for hub in self._hubs:
            h_host = str(hub.get("host") or "").strip()
            if h_host != target_host:
                continue
            raw_port = hub.get("port")
            h_port = int(raw_port) if raw_port else None
            if target_port is not None and h_port == target_port:
                return dict(hub)
            if host_match is None:
                host_match = dict(hub)
        if host_match is not None:
            if target_port is not None and not host_match.get("port"):
                host_match["port"] = target_port
            return host_match
        entry: dict[str, Any] = {"host": target_host}
        if target_port is not None:
            entry["port"] = target_port
        return entry

    async def get_certs_for_hub(self, host: str, port: int | None = None) -> Any:
        """Return ``CertBundle`` whose ``ca_pem`` matches the specific ``(host, port)`` hub."""
        from unihome.transports.central_mips import CertBundle, CertsUnavailable
        from unihome.transports.central_mips.certs import is_ca_cert

        bundle = await self._bundle()
        bundle_ca = _b(getattr(bundle, "ca_pem", b""))
        ca = self._ca or (bundle_ca if bundle_ca and is_ca_cert(bundle_ca) else b"")
        if not ca:
            ca = self._known_ca or b""
        if not ca:
            ca = await self._known_root()
        if not ca:
            target_hub = self._select_hub_entry(host, port)
            async with self._lock:
                _k, pin = self._lookup_pin(target_hub)
                if pin and pin.get("ca_pem"):
                    ca = _b(pin["ca_pem"])
                else:
                    pem, actual_port = await self._fetch_hub_pem(target_hub, bundle)
                    if pem:
                        root = mijia_ca_bundle_from(pem)
                        if root:
                            self._known_ca = root
                            ca = root
                        else:
                            hub_with_port = {**target_hub, "port": actual_port} if actual_port else dict(target_hub)
                            rec = self._record_pin(hub_with_port, pem)
                            _LOG.warning(
                                "central hub %s: pinned certificate sha256=%s (trust on first use)",
                                rec["hub_key"],
                                rec["sha256"],
                            )
                            await self._persist_pins()
                            ca = pem
        if not ca and bundle_ca:
            ca = bundle_ca
        if not ca:
            raise CertsUnavailable(f"central hub {host}:{port or 18883} CA unknown and fetch failed")
        return CertBundle(ca_pem=ca, cert_pem=bundle.cert_pem, key_pem=bundle.key_pem,
                          client_id=getattr(bundle, "client_id", ""))

    async def _known_root(self) -> bytes:
        """The pinned Mijia CA bundle from a local file (e.g. the official integration's copy)."""
        if self._known_ca:
            return self._known_ca
        if not self._root_paths:
            return b""
        now = time.monotonic()
        if now < self._root_miss_until:
            return b""
        for path in self._root_paths:
            try:
                data = await asyncio.to_thread(_read_small, path)
            except OSError:
                continue
            pem = mijia_ca_bundle_from(data)
            if pem:
                _LOG.info("central hub CA: Mijia Root found in a local file")
                self._known_ca = pem
                self._root_miss_until = 0.0
                return pem
        self._root_miss_until = now + 60.0
        return b""

    def _lookup_pin(self, hub: Mapping[str, Any]) -> tuple[str | None, Mapping[str, Any] | None]:
        key = _hub_key(hub)
        pin = self.pins.get(key)
        if isinstance(pin, Mapping) and pin.get("ca_pem"):
            return key, pin
        host = str(hub.get("host") or "").strip()
        raw_port = hub.get("port")
        port = int(raw_port) if raw_port else None
        hp = f"{host}:{port}" if host and port else ""
        alt_port = (18883 if port == 8883 else 8883) if port in (8883, 18883) else None
        alt_hp = f"{host}:{alt_port}" if host and alt_port else ""
        if hp and hp != key:
            pin = self.pins.get(hp)
            if isinstance(pin, Mapping) and pin.get("ca_pem") and pin.get("hub_key") in (None, "", key):
                return hp, pin
        if alt_hp:
            pin = self.pins.get(alt_hp)
            acceptable_keys = (None, "", key, alt_hp) if key == hp else (None, "", key)
            if isinstance(pin, Mapping) and pin.get("ca_pem") and pin.get("hub_key") in acceptable_keys:
                p_port = pin.get("port")
                if p_port is None or int(p_port) in (8883, 18883):
                    return alt_hp, pin
        if host and host not in (key, hp):
            pin = self.pins.get(host)
            if isinstance(pin, Mapping) and pin.get("ca_pem"):
                p_key = pin.get("hub_key")
                p_port = pin.get("port")
                acceptable_keys = (None, "", key, alt_hp) if alt_hp and key == hp else (None, "", key)
                if p_key not in acceptable_keys:
                    return None, None
                if p_port is not None and port is not None and int(p_port) != port:
                    if not (port in (8883, 18883) and int(p_port) in (8883, 18883)):
                        return None, None
                return host, pin
        return None, None

    def _record_pin(self, hub: Mapping[str, Any], pem: bytes) -> dict[str, Any]:
        key = _hub_key(hub)
        host = str(hub.get("host") or "").strip()
        raw_port = hub.get("port")
        fp = fingerprint(pem)
        rec: dict[str, Any] = {"ca_pem": pem.decode("ascii"), "sha256": fp, "hub_key": key, "host": host}
        if raw_port:
            rec["port"] = int(raw_port)
        self.pins[key] = rec
        if host and host != key:
            existing_host = self.pins.get(host)
            if existing_host is None or (isinstance(existing_host, Mapping) and existing_host.get("hub_key") == key):
                self.pins[host] = dict(rec)
        self._persist_gen += 1
        return rec

    async def _persist_pins(self) -> None:
        if self._persist is None:
            return
        while pending := [t for t in self._bg_tasks if not t.done()]:
            await asyncio.gather(*pending, return_exceptions=True)
        async with self._persist_lock:
            gen = self._persist_gen
            if gen <= self._persisted_gen:
                return
            res = self._persist("central_pins", dict(self.pins))
            if res is not None and inspect.isawaitable(res):
                await res
            if gen > self._persisted_gen:
                self._persisted_gen = gen

    async def _fetch_hub_pem(self, hub: Mapping[str, Any], bundle: Any) -> tuple[bytes, int]:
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
        for port in cand_ports:
            try:
                res = await self._fetch(host, port, bundle, self._timeout)
                if isinstance(res, tuple):
                    pem, actual_port = res
                else:
                    pem, actual_port = res, port
                if pem:
                    return pem, int(actual_port or port)
            except (TimeoutError, OSError, ssl.SSLError) as exc:
                _LOG.info("central hub %s:%s: certificate not fetched (%s)", host, port, type(exc).__name__)
                continue
        return b"", 0

    async def _pinned_ca(self, bundle: Any) -> bytes:
        async with self._lock:
            for hub in self._hubs:
                _k, pin = self._lookup_pin(hub)
                if pin and pin.get("ca_pem"):
                    return _b(pin["ca_pem"])
            for hub in self._hubs:
                pem, actual_port = await self._fetch_hub_pem(hub, bundle)
                if not pem:
                    continue
                root = mijia_ca_bundle_from(pem)
                if root:   # the hub sent the known root: no trust-on-first-use needed
                    self._known_ca = root
                    return root
                hub_with_port = {**hub, "port": actual_port} if actual_port else dict(hub)
                rec = self._record_pin(hub_with_port, pem)
                _LOG.warning("central hub %s: pinned certificate sha256=%s (trust on first use)",
                             rec["hub_key"], rec["sha256"])
                await self._persist_pins()
                return pem
        return b""

    async def verify_or_pin(
        self,
        hub: Mapping[str, Any] | str | None = None,
        port: int | None = None,
        *,
        pem: bytes | None = None,
        bundle: Any = None,
    ) -> bytes:
        """Verify a live hub certificate against the stored pin, or pin on first contact.

        Raises :class:`CertPinMismatchError` if a non-root leaf certificate differs from an
        existing pin for the same hub identity instead of silently overwriting it."""
        if isinstance(hub, str):
            hub_dict: dict[str, Any] = {"host": hub}
            if port:
                hub_dict["port"] = int(port)
        elif isinstance(hub, Mapping):
            hub_dict = dict(hub)
        elif self._hubs:
            hub_dict = dict(self._hubs[0])
        else:
            raise _CertsUnavailable("central hub CA unknown and no hub to pin")

        async with self._lock:
            if pem is None:
                if bundle is None and self._base is not None:
                    try:
                        bundle = await self._bundle()
                    except _CertsUnavailable:
                        bundle = None
                pem, actual_port = await self._fetch_hub_pem(hub_dict, bundle)
                if not pem:
                    raise _CertsUnavailable(f"central hub {_hub_key(hub_dict)}: certificate not fetched")
                if actual_port:
                    hub_dict["port"] = actual_port
            root = mijia_ca_bundle_from(pem)
            if root:
                self._known_ca = root
                return root
            actual_fp = fingerprint(pem)
            key = _hub_key(hub_dict)
            _pin_key, existing = self._lookup_pin(hub_dict)
            if existing is not None:
                expected_fp = str(existing.get("sha256") or "")
                if not expected_fp and existing.get("ca_pem"):
                    expected_fp = fingerprint(_b(existing["ca_pem"]))
                if expected_fp and actual_fp != expected_fp:
                    raise CertPinMismatchError(key, expected_fp, actual_fp)
                return _b(existing.get("ca_pem")) or pem
            rec = self._record_pin(hub_dict, pem)
            _LOG.warning("central hub %s: pinned certificate sha256=%s (trust on first use)",
                         rec["hub_key"], actual_fp)
            await self._persist_pins()
            return pem

    def retrust(self, hub_key: str | None = None) -> bool:
        """Explicitly clear stored pin(s) so the hub can be re-pinned on next contact."""
        self._known_ca = None
        self._root_miss_until = 0.0
        removed = False
        if hub_key is not None:
            target = str(hub_key).strip()
            for k in list(self.pins):
                v = self.pins.get(k)
                if k == target or (isinstance(v, Mapping) and v.get("hub_key") == target):
                    del self.pins[k]
                    removed = True
        elif self._hubs:
            targets = {_hub_key(h) for h in self._hubs}
            for k in list(self.pins):
                v = self.pins.get(k)
                if k in targets or (isinstance(v, Mapping) and v.get("hub_key") in targets):
                    del self.pins[k]
                    removed = True
        elif self.pins:
            self.pins.clear()
            removed = True
        if removed:
            self._persist_gen += 1
            if self._persist is not None:
                target_gen = self._persist_gen
                if self._persist_lock.locked() or any(not t.done() for t in self._bg_tasks):
                    prev_tasks = [t for t in self._bg_tasks if not t.done()]
                    try:
                        loop = asyncio.get_running_loop()
                    except RuntimeError:
                        return removed

                    async def _run_deferred(wait_for: list[asyncio.Task[Any]], min_gen: int) -> None:
                        if wait_for:
                            await asyncio.gather(*wait_for, return_exceptions=True)
                        async with self._persist_lock:
                            if self._persist is None or self._persisted_gen >= min_gen:
                                return
                            write_gen = self._persist_gen
                            res2 = self._persist("central_pins", dict(self.pins))
                            if res2 is not None and inspect.isawaitable(res2):
                                await res2
                            if write_gen > self._persisted_gen:
                                self._persisted_gen = write_gen

                    task = loop.create_task(_run_deferred(prev_tasks, target_gen))
                    self._bg_tasks.add(task)
                    task.add_done_callback(self._on_persist_done)
                else:
                    res = self._persist("central_pins", dict(self.pins))
                    if res is not None and inspect.isawaitable(res):
                        async def _run_persist(aw: Any, write_gen: int) -> None:
                            async with self._persist_lock:
                                await aw
                                if write_gen > self._persisted_gen:
                                    self._persisted_gen = write_gen

                        try:
                            loop = asyncio.get_running_loop()
                        except RuntimeError:
                            close = getattr(res, "close", None)
                            if callable(close):
                                close()
                        else:
                            task = loop.create_task(_run_persist(res, target_gen))
                            self._bg_tasks.add(task)
                            task.add_done_callback(self._on_persist_done)
                    elif target_gen > self._persisted_gen:
                        self._persisted_gen = target_gen
        return removed

    def _on_persist_done(self, task: asyncio.Task[Any]) -> None:
        self._bg_tasks.discard(task)
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                _LOG.warning("persisting central_pins failed: %s", type(exc).__name__)

    def report_auth_failure(self) -> Any:
        """The hub refused the client cert: let the cert's owner renew it."""
        hook = getattr(self._base, "report_auth_failure", None)
        return hook() if callable(hook) else None

    def __repr__(self) -> str:
        return f"PinningCertProvider(pins={sorted(self.pins)})"
