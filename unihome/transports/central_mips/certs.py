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

# Well-known Xiaomi central-hub CA DER SHA-256 fingerprints ("Mijia Root" and
# "MIOT CENTRAL GATEWAY"). Mijia Root carries an ECDSA AlgorithmIdentifier with
# trailing ASN.1 NULL parameters that cryptography's strict parser rejects.
MIJIA_ROOT_DER_SHA256 = "0efa59bd969170149136a494c735d2fabad3bddf28345c0d3435e9b337be8bbe"
MIOT_CENTRAL_GW_DER_SHA256 = "6f8610da31b4ab668c30517bcc12bac49d714481721fbd690e4c415a38353ae3"
_KNOWN_CA_DER_SHA256 = frozenset({MIJIA_ROOT_DER_SHA256, MIOT_CENTRAL_GW_DER_SHA256})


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


def _der_read_tlv(buf: bytes, off: int) -> tuple[int, int, int]:
    if off >= len(buf):
        raise ValueError("truncated TLV")
    tag = buf[off]
    off += 1
    if off >= len(buf):
        raise ValueError("truncated TLV length")
    lbyte = buf[off]
    off += 1
    if lbyte < 0x80:
        length = lbyte
    elif lbyte == 0x80:
        raise ValueError("indefinite TLV length")
    else:
        n = lbyte & 0x7F
        if off + n > len(buf):
            raise ValueError("truncated TLV length bytes")
        length = int.from_bytes(buf[off : off + n], "big")
        off += n
    end = off + length
    if end > len(buf):
        raise ValueError("TLV overruns buffer")
    return tag, off, end


def _der_common_name(der: bytes) -> str:
    """Extract Subject CommonName (OID 2.5.4.3) from DER when cryptography rejects ASN.1 quirks."""
    try:
        tag, c_start, _c_end = _der_read_tlv(der, 0)
        if tag != 0x30:
            return ""
        tag, tbs_start, tbs_end = _der_read_tlv(der, c_start)
        if tag != 0x30:
            return ""
        pos = tbs_start
        if pos < tbs_end and der[pos] == 0xA0:
            _, _, pos = _der_read_tlv(der, pos)
        for _ in range(4):  # serialNumber, signature, issuer, validity
            _, _, pos = _der_read_tlv(der, pos)
        tag, subj_start, subj_end = _der_read_tlv(der, pos)
        if tag != 0x30:
            return ""
        p = subj_start
        while p < subj_end:
            r_tag, r_start, r_end = _der_read_tlv(der, p)
            p = r_end
            if r_tag != 0x31:
                continue
            rp = r_start
            while rp < r_end:
                a_tag, a_start, a_end = _der_read_tlv(der, rp)
                rp = a_end
                if a_tag != 0x30:
                    continue
                oid_tag, oid_s, oid_e = _der_read_tlv(der, a_start)
                if oid_tag != 0x06 or der[oid_s:oid_e] != b"\x55\x04\x03":
                    continue
                val_tag, val_s, val_e = _der_read_tlv(der, oid_e)
                raw = der[val_s:val_e]
                if val_tag == 0x1E:
                    return raw.decode("utf-16-be", "replace")
                return raw.decode("utf-8", "replace")
        return ""
    except Exception:
        return ""


def cert_common_name(cert_pem: bytes) -> str:
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID

        cert = x509.load_pem_x509_certificate(cert_pem)
        attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        return str(attrs[0].value) if attrs else ""
    except ValueError:
        blocks = _pem_cert_blocks(cert_pem)
        if not blocks:
            return ""
        try:
            der = ssl.PEM_cert_to_DER_cert(blocks[0].decode("ascii"))
        except (ValueError, UnicodeDecodeError):
            return ""
        return _der_common_name(der)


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
    except ValueError:
        return _der_common_name(der)
    except Exception:
        return ""


def _pem_cert_blocks(data: bytes | str) -> list[bytes]:
    """Every ``BEGIN/END CERTIFICATE`` block of a PEM bundle, each ending in a newline."""
    text = data if isinstance(data, str) else data.decode("ascii", "ignore")
    out, cur = [], []
    for line in text.splitlines():
        if "BEGIN CERTIFICATE" in line:
            cur = [line]
        elif cur:
            cur.append(line)
            if "END CERTIFICATE" in line:
                out.append(("\n".join(cur) + "\n").encode("ascii"))
                cur = []
    return out


def load_cert_chain_pem(ctx: ssl.SSLContext, cert_pem: bytes | str, key_pem: bytes | str, *, prefix: str) -> None:
    """``ctx.load_cert_chain`` from PEM bytes: written to a private temp dir (0700, files 0600)
    that is removed again whatever happens (ssl only loads a chain from files)."""
    tmp = tempfile.mkdtemp(prefix=prefix)
    try:
        os.chmod(tmp, 0o700)
        cpath, kpath = os.path.join(tmp, "c.pem"), os.path.join(tmp, "k.pem")
        for path, data in ((cpath, cert_pem), (kpath, key_pem)):
            raw = data.encode("ascii") if isinstance(data, str) else data
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
        ctx.load_cert_chain(cpath, kpath)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def is_ca_cert(pem: bytes | str) -> bool:
    """Return True when *pem* contains a CA certificate (known Xiaomi CA or BasicConstraints ca=True)."""
    from cryptography import x509

    for block in _pem_cert_blocks(pem):
        try:
            der = ssl.PEM_cert_to_DER_cert(block.decode("ascii"))
            if hashlib.sha256(der).hexdigest() in _KNOWN_CA_DER_SHA256:
                return True
        except (ValueError, UnicodeDecodeError):
            pass
        try:
            cert = x509.load_pem_x509_certificate(block)
        except Exception:
            # Recent cryptography rejects Mijia Root's trailing ASN.1 NULL parameter;
            # fall back to OpenSSL's CA store verdict when x509 parsing raises.
            try:
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                ctx.load_verify_locations(cadata=block.decode("ascii"))
                if ctx.cert_store_stats().get("x509_ca", 0) > 0:
                    return True
            except Exception:
                pass
            continue
        try:
            bc = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
            if bc.ca:
                return True
        except x509.ExtensionNotFound:
            continue
        except Exception:
            continue
    return False


def cert_der_sha256(pem: bytes) -> str:
    """SHA-256 hex digest of the DER bytes of the first PEM certificate."""
    blocks = _pem_cert_blocks(pem)
    if not blocks:
        raise ValueError("no PEM certificate found")
    der = ssl.PEM_cert_to_DER_cert(blocks[0].decode("ascii"))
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
        ctx.verify_flags |= getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
        cadata = bundle.ca_pem if isinstance(bundle.ca_pem, str) else bundle.ca_pem.decode("ascii")
        ctx.load_verify_locations(cadata=cadata)
    else:
        pin_sha256 = cert_der_sha256(bundle.ca_pem)
        ctx.verify_mode = ssl.CERT_NONE
    load_cert_chain_pem(ctx, bundle.cert_pem, bundle.key_pem, prefix="unihome-mips-")
    return ctx, pin_sha256


def build_ssl_context(bundle: CertBundle) -> ssl.SSLContext:
    """Client context: verify the hub against the home CA, present our cert.

    `ssl` can only load a private key from a file, so the key is written to a
    private (0700) temp dir and removed before this returns.
    """
    ctx, _pin = build_ssl_context_with_pin(bundle)
    return ctx
