"""Clean-room credential import from an existing Home Assistant ``xiaomi_home`` storage folder.

When UniHome is installed alongside (or replacing) an existing ``xiaomi_home`` integration in the
same Home Assistant instance, this module detects the stored OAuth2 token bundle and mutual-TLS
central-hub certificate under ``<config_dir>/.storage/xiaomi_home/`` so UniHome can take over
without asking the user to scan a QR code or re-authenticate.

Storage format facts verified on disk (read-only):
* ``miot_config/<uid>_<region>.dict``: UTF-8 JSON followed by a raw 32-byte SHA-256 digest of
  the JSON bytes, holding ``{"auth_info": {"access_token", "refresh_token", "device_id",
  "expires_ts", ...}}``.
* ``cert/<uid>_<region>.cert`` and ``cert/<uid>_<region>.key``: PEM client certificate and key
  for the Xiaomi central hub (CN ``mips.<uid>.<sha1(virtual_did)>.2``).
* ``cert/mihome_ca.cert``: Mijia Root CA verified by :data:`MIJIA_ROOT_DER_SHA256`.

Secrets are never logged and are excluded from ``repr``.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography import x509

from unihome.account_providers import mijia_root_from
from unihome.transports.cloud.regions import REGIONS

_LOG = logging.getLogger(__name__)

# Public Xiaomi HA OAuth2 app id used by ha.api.io.mi.com (protocol fact, not a secret).
DEFAULT_HA_OAUTH_CLIENT_ID = "2882303761520251711"
DEFAULT_HA_OAUTH_REDIRECT = "http://homeassistant.local:8123"

_MAX_CONFIG_BYTES = 256 * 1024
_MAX_CERT_BYTES = 64 * 1024
_DICT_NAME_RE = re.compile(r"^([0-9]{4,20})_([a-z0-9]{2,8})\.dict$")


@dataclass(slots=True)
class ImportedXiaomiHome:
    """Validated credentials imported from ``.storage/xiaomi_home/``."""

    region: str
    user_id: str
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: float
    device_id: str = ""
    client_id: str = DEFAULT_HA_OAUTH_CLIENT_ID
    redirect_uri: str = DEFAULT_HA_OAUTH_REDIRECT
    central_client_id: str = ""
    central_cn: str = ""
    central_cert_pem: str = field(default="", repr=False)
    central_key_pem: str = field(default="", repr=False)
    central_ca_pem: str = field(default="", repr=False)

    def token_record(self) -> dict[str, Any]:
        return {
            "kind": "oauth",
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": float(self.expires_at),
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "device_id": self.device_id,
            "user_id": self.user_id,
            "region": self.region,
        }

    def central_record(self) -> dict[str, str] | None:
        if not self.central_cert_pem or not self.central_key_pem:
            return None
        return {
            "cn": self.central_cn,
            "cert_pem": self.central_cert_pem,
            "key_pem": self.central_key_pem,
            "ca_pem": self.central_ca_pem,
            "client_id": self.central_client_id,
        }


def _read_regular_capped(path: Path, max_bytes: int) -> bytes | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        raw = os.read(fd, max_bytes + 1)
    except OSError:
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    if not raw or len(raw) > max_bytes:
        return None
    return raw


def _read_sha256_json(path: Path) -> dict[str, Any] | None:
    raw = _read_regular_capped(path, _MAX_CONFIG_BYTES)
    if raw is None or len(raw) <= 32:
        return None
    body, digest = raw[:-32], raw[-32:]
    if hashlib.sha256(body).digest() != digest:
        _LOG.debug("ignoring xiaomi_home storage file with invalid checksum: %s", path.name)
        return None
    try:
        doc = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return doc if isinstance(doc, dict) else None


def _entry_data_from_storage(config_dir: Path) -> dict[str, Any]:
    """Read non-secret ``xiaomi_home`` entry metadata from ``.storage/core.config_entries``."""
    raw = _read_regular_capped(config_dir / ".storage" / "core.config_entries", 4 * 1024 * 1024)
    if raw is None:
        return {}
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return {}
    entries = (doc.get("data") or {}).get("entries") if isinstance(doc, dict) else None
    if not isinstance(entries, list):
        return {}
    for entry in entries:
        if isinstance(entry, dict) and entry.get("domain") == "xiaomi_home":
            data = entry.get("data")
            if isinstance(data, dict):
                return dict(data)
    return {}


def _extract_cn(cert_pem: bytes) -> str:
    try:
        cert = x509.load_pem_x509_certificate(cert_pem)
        attrs = cert.subject.get_attributes_for_oid(x509.oid.NameOID.COMMON_NAME)
        return str(attrs[0].value) if attrs else ""
    except Exception:
        return ""


def discover_xiaomi_home_storage(
    config_dir: str | Path,
    *,
    entry_data: Mapping[str, Any] | None = None,
) -> ImportedXiaomiHome | None:
    """Detect and parse valid OAuth credentials and central cert under ``<config_dir>/.storage/xiaomi_home``."""
    base = Path(config_dir)
    xh_dir = base / ".storage" / "xiaomi_home"
    cfg_dir = xh_dir / "miot_config"
    if not cfg_dir.is_dir():
        return None

    meta: dict[str, Any] = dict(entry_data) if isinstance(entry_data, Mapping) else {}
    if not meta:
        meta = _entry_data_from_storage(base)

    candidates: list[tuple[str, str, Path]] = []
    hint_uid = str(meta.get("uid") or "").strip()
    hint_region = str(meta.get("cloud_server") or "").strip().lower()
    if hint_uid and hint_region in REGIONS:
        p = cfg_dir / f"{hint_uid}_{hint_region}.dict"
        if p.is_file():
            candidates.append((hint_uid, hint_region, p))

    if not candidates:
        for p in sorted(cfg_dir.glob("*.dict")):
            m = _DICT_NAME_RE.match(p.name)
            if m and m.group(2) in REGIONS:
                candidates.append((m.group(1), m.group(2), p))

    for uid, region, path in candidates:
        doc = _read_sha256_json(path)
        if not doc:
            continue
        ai = doc.get("auth_info")
        if not isinstance(ai, dict):
            continue
        access = str(ai.get("access_token") or "").strip()
        refresh = str(ai.get("refresh_token") or "").strip()
        if not access or not refresh:
            continue
        try:
            expires_at = float(ai.get("expires_ts") or 0)
        except (TypeError, ValueError):
            expires_at = 0.0
        device_id = str(ai.get("device_id") or "").strip()
        redirect_uri = str(meta.get("oauth_redirect_url") or DEFAULT_HA_OAUTH_REDIRECT).strip()
        virtual_did = str(meta.get("virtual_did") or "").strip()

        cert_dir = xh_dir / "cert"
        cert_raw = _read_regular_capped(cert_dir / f"{uid}_{region}.cert", _MAX_CERT_BYTES)
        key_raw = _read_regular_capped(cert_dir / f"{uid}_{region}.key", _MAX_CERT_BYTES)
        ca_raw = _read_regular_capped(cert_dir / "mihome_ca.cert", _MAX_CERT_BYTES)

        central_cert_pem = ""
        central_key_pem = ""
        central_ca_pem = ""
        central_cn = ""
        central_client_id = virtual_did

        if cert_raw and key_raw:
            cn = _extract_cn(cert_raw)
            if cn:
                central_cn = cn
                central_cert_pem = cert_raw.decode("ascii", "ignore")
                central_key_pem = key_raw.decode("ascii", "ignore")
                # Only keep virtual_did as central_client_id if it matches the cert CN hash (when mips CN)
                parts = cn.split(".")
                if len(parts) >= 4 and parts[0] == "mips" and virtual_did:
                    expected = hashlib.sha1(virtual_did.encode("utf-8")).hexdigest()
                    if parts[2] != expected:
                        central_client_id = ""
        if ca_raw:
            root = mijia_root_from(ca_raw)
            if root:
                central_ca_pem = root.decode("ascii")

        return ImportedXiaomiHome(
            region=region,
            user_id=uid,
            access_token=access,
            refresh_token=refresh,
            expires_at=expires_at,
            device_id=device_id,
            client_id=DEFAULT_HA_OAUTH_CLIENT_ID,
            redirect_uri=redirect_uri or DEFAULT_HA_OAUTH_REDIRECT,
            central_client_id=central_client_id,
            central_cn=central_cn,
            central_cert_pem=central_cert_pem,
            central_key_pem=central_key_pem,
            central_ca_pem=central_ca_pem,
        )
    return None


async def async_import_from_ha(hass: Any) -> ImportedXiaomiHome | None:
    """Locate and import existing ``xiaomi_home`` credentials off the HA event loop."""
    cfg = getattr(hass, "config", None)
    config_dir = getattr(cfg, "config_dir", None)
    if not config_dir:
        return None
    entry_data: dict[str, Any] | None = None
    entries_mgr = getattr(hass, "config_entries", None)
    if entries_mgr is not None and callable(getattr(entries_mgr, "async_entries", None)):
        for entry in entries_mgr.async_entries("xiaomi_home"):
            if isinstance(getattr(entry, "data", None), Mapping):
                entry_data = dict(entry.data)
                break
    return await asyncio.to_thread(discover_xiaomi_home_storage, config_dir, entry_data=entry_data)
