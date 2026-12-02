"""Client certificates for the central hub broker (mutual TLS).

The hub's broker presents a cert signed by the home's MIoT CA and requires a
client cert signed by the same CA. The transport never fetches certs itself:
a `CertProvider` is injected (cloud lane, files on disk, a secret store).

Hub certs have CN `mips.<uid>.<hash>.<type>`, not a hostname, so hostname
checking is off; the chain is still verified against the home CA.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import ssl
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class CertBundle:
    ca_pem: bytes
    cert_pem: bytes
    key_pem: bytes = field(repr=False)
    client_id: str = ""  # MQTT client id bound to this cert (filled by account sync)

    def __repr__(self) -> str:
        return "CertBundle(<redacted>)"


class CertsUnavailable(Exception):
    """No client cert yet (e.g. the user has not logged in to the cloud)."""


class CertProvider(Protocol):
    async def get_certs(self) -> CertBundle:
        """Current bundle; raise CertsUnavailable when there is none yet."""


class CertSlot:
    """Default provider: empty until the cloud lane's account sync calls `set()`.

    The transport waits on `changed` so a login brings the link up at once,
    with no restart and no user field.
    """

    def __init__(self, bundle: CertBundle | None = None) -> None:
        self._bundle = bundle
        self._waiters: list = []
        self._gen = 0

    def set(self, bundle: CertBundle | None) -> None:
        self._bundle = bundle
        self._gen += 1
        for fut in self._waiters:
            if not fut.done():
                fut.set_result(None)
        self._waiters.clear()

    @property
    def has_certs(self) -> bool:
        return self._bundle is not None

    async def get_certs(self) -> CertBundle:
        if self._bundle is None:
            raise CertsUnavailable("central hub client cert not provisioned yet")
        return self._bundle

    @property
    def generation(self) -> int:
        return self._gen

    async def wait_changed(self, timeout: float | None = None, since: int | None = None) -> bool:
        """Wait for the next `set()`; returns at once if one happened after `since`."""
        import asyncio
        if since is not None and since != self._gen:
            return True
        fut = asyncio.get_running_loop().create_future()
        self._waiters.append(fut)
        try:
            await asyncio.wait_for(fut, timeout)
            return True
        except TimeoutError:
            return False
        finally:
            if fut in self._waiters:
                self._waiters.remove(fut)


class StaticCertProvider:
    def __init__(self, bundle: CertBundle) -> None:
        self._bundle = bundle

    async def get_certs(self) -> CertBundle:
        return self._bundle


class FileCertProvider:
    """Reads PEM files on every call (so a renewed cert is picked up on reconnect)."""

    def __init__(self, ca: str | Path, cert: str | Path, key: str | Path) -> None:
        self._paths = (Path(ca), Path(cert), Path(key))

    async def get_certs(self) -> CertBundle:
        import asyncio
        ca, cert, key = await asyncio.to_thread(lambda: [p.read_bytes() for p in self._paths])
        return CertBundle(ca, cert, key)


def cert_common_name(cert_pem: bytes) -> str:
    from cryptography import x509
    from cryptography.x509.oid import NameOID

    cert = x509.load_pem_x509_certificate(cert_pem)
    attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return str(attrs[0].value) if attrs else ""


def uid_from_cn(cn: str) -> str:
    """`mips.<uid>.<hash>.<type>` -> uid, else ''."""
    parts = (cn or "").split(".")
    if len(parts) == 4 and parts[0] == "mips" and parts[1].isascii() and parts[1].isdigit():
        return parts[1]
    return ""


def peer_common_name(peercert: dict | None) -> str:
    for rdn in (peercert or {}).get("subject", ()):
        for k, v in rdn:
            if k == "commonName":
                return str(v)
    return ""


def peer_common_name_der(der: bytes | None) -> str:
    if not der:
        return ""
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID

        cert = x509.load_der_x509_certificate(der)
        attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        return str(attrs[0].value) if attrs else ""
    except Exception:
        return ""


def _pem_cert_blocks(data: bytes) -> list[bytes]:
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


def is_ca_cert(pem: bytes) -> bool:
    """Return True when *pem* contains a certificate marked ``BasicConstraints(ca=True)``."""
    from cryptography import x509

    for block in _pem_cert_blocks(pem):
        try:
            cert = x509.load_pem_x509_certificate(block)
            bc = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
            if bc.ca:
                return True
        except Exception:
            continue
    return False


def cert_der_sha256(pem: bytes) -> str:
    """SHA-256 hex digest of the DER bytes of the first PEM certificate."""
    der = ssl.PEM_cert_to_DER_cert(pem.decode("ascii"))
    return hashlib.sha256(der).hexdigest()


def build_ssl_context_with_pin(bundle: CertBundle) -> tuple[ssl.SSLContext, str | None]:
    """Build client mTLS SSLContext plus optional pinned leaf SHA-256 fingerprint.

    When ``bundle.ca_pem`` is a real CA (``BasicConstraints.ca=True``), OpenSSL
    verifies the chain via ``CERT_REQUIRED`` and ``pin_sha256`` is ``None``.
    When ``bundle.ca_pem`` is a TOFU-pinned leaf server certificate (no ``CA:TRUE``),
    OpenSSL 3 rejects it as an invalid CA; we verify the peer via exact DER SHA-256
    pinning in the transport immediately after handshake instead.
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    pin_sha256: str | None = None
    if is_ca_cert(bundle.ca_pem):
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_verify_locations(cadata=bundle.ca_pem.decode("ascii"))
    else:
        pin_sha256 = cert_der_sha256(bundle.ca_pem)
        ctx.verify_mode = ssl.CERT_NONE
    tmp = tempfile.mkdtemp(prefix="unihome-mips-")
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
    return ctx, pin_sha256


def build_ssl_context(bundle: CertBundle) -> ssl.SSLContext:
    """Client context: verify the hub against the home CA, present our cert.

    `ssl` can only load a private key from a file, so the key is written to a
    private (0700) temp dir and removed before this returns.
    """
    ctx, _pin = build_ssl_context_with_pin(bundle)
    return ctx
