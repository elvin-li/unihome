"""Independent storage discovery for an existing Home Assistant ``xiaomi_home`` installation.

When UniHome is installed alongside (or replacing) an existing ``xiaomi_home`` integration in the
same Home Assistant instance, this module detects the stored OAuth2 token bundle and mutual-TLS
central-hub certificate under ``<config_dir>/.storage/xiaomi_home/`` so UniHome can onboard
without asking the user to scan a QR code or re-authenticate.

On-disk storage format (read-only):
* ``miot_config/<uid>_<region>.dict``: UTF-8 JSON followed by a trailing 32-byte SHA-256 digest of
  the JSON bytes, holding ``{"auth_info": {"access_token", "refresh_token", "device_id",
  "expires_ts", ...}}``.
* ``cert/<uid>_<region>.cert`` and ``cert/<uid>_<region>.key``: PEM client certificate and key
  for the Xiaomi central hub (CN ``mips.<uid>.<sha1(virtual_did)>.2``).
* ``cert/mihome_ca.cert``: Mijia Root CA verified via :func:`unihome.account_providers.mijia_root_from`.

Secrets are never logged and are excluded from ``repr``.
"""
from __future__ import annotations

import contextlib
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
from cryptography.hazmat.primitives import serialization

from unihome.account_providers import mijia_root_from
from unihome.transports.central_mips.certs import cert_common_name
from unihome.transports.cloud.regions import REGIONS

from .._util import run_blocking

_LOG = logging.getLogger(__name__)

# Public Xiaomi HA OAuth2 app id used by ha.api.io.mi.com (protocol fact, not a secret).
DEFAULT_HA_OAUTH_CLIENT_ID = "2882303761520251711"
DEFAULT_HA_OAUTH_REDIRECT = "http://homeassistant.local:8123"

_MAX_CONFIG_BYTES = 256 * 1024
_MAX_CERT_BYTES = 64 * 1024
_DICT_NAME_RE = re.compile(r"^([0-9]{4,20})_([a-z0-9]{2,8})\.dict$")
_UID_RE = re.compile(r"^[0-9]{4,20}$")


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
    nick_name: str = ""
    active: bool = False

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
        if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > max_bytes:
            return None
        chunks: list[bytes] = []
        total = 0
        while total <= max_bytes:
            chunk = os.read(fd, max_bytes + 1 - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        raw = b"".join(chunks)
    except OSError:
        return None
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)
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


def _load_xiaomi_home_storage_entries(config_dir: Path) -> list[dict[str, Any]]:
    """Read ``xiaomi_home`` config entry objects from ``.storage/core.config_entries``."""
    raw = _read_regular_capped(config_dir / ".storage" / "core.config_entries", 4 * 1024 * 1024)
    if raw is None or b"xiaomi_home" not in raw:
        return []
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return []
    entries = (doc.get("data") or {}).get("entries") if isinstance(doc, dict) else None
    if not isinstance(entries, list):
        return []
    return [e for e in entries if isinstance(e, dict) and e.get("domain") == "xiaomi_home"]


def _entry_map_from_storage(config_dir: Path) -> dict[tuple[str, str], dict[str, Any]]:
    """Read non-secret ``xiaomi_home`` entry metadata keyed by ``(uid, region)``."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in _load_xiaomi_home_storage_entries(config_dir):
        data = entry.get("data")
        if isinstance(data, dict):
            uid = str(data.get("uid") or "").strip()
            region = str(data.get("cloud_server") or "").strip().lower()
            if uid and region:
                meta = dict(data)
                if entry.get("title") and not meta.get("nick_name"):
                    meta["nick_name"] = str(entry.get("title") or "")
                meta["_disabled"] = bool(entry.get("disabled_by"))
                out.setdefault((uid, region), meta)
    return out


def _entry_data_from_storage(config_dir: Path) -> dict[str, Any]:
    """Read non-secret ``xiaomi_home`` entry metadata from ``.storage/core.config_entries``."""
    for entry in _load_xiaomi_home_storage_entries(config_dir):
        data = entry.get("data")
        if isinstance(data, dict):
            return dict(data)
    return {}


def _extract_cn(cert_pem: bytes, *, cert: x509.Certificate | None = None) -> str:
    try:
        loaded = cert if cert is not None else x509.load_pem_x509_certificate(cert_pem)
        attrs = loaded.subject.get_attributes_for_oid(x509.oid.NameOID.COMMON_NAME)
        return str(attrs[0].value) if attrs else ""
    except ValueError:
        return cert_common_name(cert_pem)
    except Exception:
        return ""


def _cert_key_pair(cert_pem: bytes, key_pem: bytes) -> bool:
    """True when the PEM private key belongs to the PEM certificate."""
    return _verify_cert_and_extract_cn(cert_pem, key_pem) is not None


def _verify_cert_and_extract_cn(cert_pem: bytes, key_pem: bytes) -> str | None:
    """Verify PEM cert/key pairing in a single X.509 parse and return CN (or ``None`` on mismatch)."""
    try:
        cert = x509.load_pem_x509_certificate(cert_pem)
        key = serialization.load_pem_private_key(key_pem, password=None)
        fmt = (serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        if cert.public_key().public_bytes(*fmt) != key.public_key().public_bytes(*fmt):
            return None
        return _extract_cn(cert_pem, cert=cert)
    except Exception:
        return None


def discover_all_xiaomi_home_storage(
    config_dir: str | Path,
    *,
    entry_data: Mapping[str, Any] | None = None,
    entry_map: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
    user_id: str = "",
    region: str = "",
) -> list[ImportedXiaomiHome]:
    """Detect and parse all valid OAuth credentials and central certs under ``<config_dir>/.storage/xiaomi_home``."""
    base = Path(config_dir)
    xh_dir = base / ".storage" / "xiaomi_home"
    cfg_dir = xh_dir / "miot_config"
    if not cfg_dir.is_dir():
        return []

    want_uid = str(user_id or "").strip()
    want_region = str(region or "").strip().lower()
    if want_uid and not _UID_RE.fullmatch(want_uid):
        return []
    if want_region and want_region not in REGIONS:
        return []

    dict_files: list[Path] | None = None
    meta_map: Mapping[tuple[str, str], Mapping[str, Any]]
    if isinstance(entry_map, Mapping):
        meta_map = entry_map
    elif isinstance(entry_data, Mapping):
        hint_uid = str(entry_data.get("uid") or "").strip()
        hint_region = str(entry_data.get("cloud_server") or "").strip().lower()
        meta_map = {(hint_uid, hint_region): entry_data} if hint_uid and hint_region else {}
    else:
        dict_files = sorted(cfg_dir.glob("*.dict"))
        if not dict_files:
            return []
        meta_map = _entry_map_from_storage(base)

    candidates: list[tuple[str, str, Path]] = []
    seen_paths: set[Path] = set()
    if isinstance(entry_data, Mapping):
        hint_uid = str(entry_data.get("uid") or "").strip()
        hint_region = str(entry_data.get("cloud_server") or "").strip().lower()
        if _UID_RE.fullmatch(hint_uid) and hint_region in REGIONS:
            p = cfg_dir / f"{hint_uid}_{hint_region}.dict"
            if p.is_file():
                candidates.append((hint_uid, hint_region, p))
                seen_paths.add(p)
    elif meta_map:
        for (h_uid, h_reg) in meta_map:
            if _UID_RE.fullmatch(h_uid) and h_reg in REGIONS:
                p = cfg_dir / f"{h_uid}_{h_reg}.dict"
                if p.is_file() and p not in seen_paths:
                    candidates.append((h_uid, h_reg, p))
                    seen_paths.add(p)

    for p in (dict_files if dict_files is not None else sorted(cfg_dir.glob("*.dict"))):
        if p in seen_paths:
            continue
        m = _DICT_NAME_RE.match(p.name)
        if m and m.group(2) in REGIONS:
            candidates.append((m.group(1), m.group(2), p))

    if not candidates:
        return []

    cert_dir = xh_dir / "cert"
    central_ca_pem = ""
    ca_raw = _read_regular_capped(cert_dir / "mihome_ca.cert", _MAX_CERT_BYTES)
    if ca_raw:
        root = mijia_root_from(ca_raw)
        if root:
            central_ca_pem = root.decode("ascii", "ignore")

    results: list[ImportedXiaomiHome] = []
    for uid, reg, path in candidates:
        if want_uid and uid != want_uid:
            continue
        if want_region and reg != want_region:
            continue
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
        meta = meta_map.get((uid, reg), {})
        device_id = str(ai.get("device_id") or "").strip()
        redirect_uri = str(meta.get("oauth_redirect_url") or DEFAULT_HA_OAUTH_REDIRECT).strip()
        virtual_did = str(meta.get("virtual_did") or "").strip()
        nick_name = str(meta.get("nick_name") or ai.get("user_name") or "").strip()
        is_active = (uid, reg) in meta_map and not bool(meta.get("_disabled"))

        cert_raw = _read_regular_capped(cert_dir / f"{uid}_{reg}.cert", _MAX_CERT_BYTES)
        key_raw = _read_regular_capped(cert_dir / f"{uid}_{reg}.key", _MAX_CERT_BYTES)

        central_cert_pem = ""
        central_key_pem = ""
        central_cn = ""
        central_client_id = virtual_did

        if cert_raw and key_raw:
            cn = _verify_cert_and_extract_cn(cert_raw, key_raw)
            if cn is None:
                _LOG.debug("ignoring xiaomi_home central cert: the key does not belong to the certificate")
                cert_raw = key_raw = None
            elif cn:
                central_cn = cn
                central_cert_pem = cert_raw.decode("ascii", "ignore")
                central_key_pem = key_raw.decode("ascii", "ignore")
                # Only keep virtual_did as central_client_id if it matches the cert CN hash (when mips CN)
                parts = cn.split(".")
                if len(parts) >= 4 and parts[0] == "mips" and virtual_did:
                    expected = hashlib.sha1(virtual_did.encode("utf-8")).hexdigest()
                    if parts[2] != expected:
                        central_client_id = ""

        results.append(ImportedXiaomiHome(
            region=reg,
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
            nick_name=nick_name,
            active=is_active,
        ))
    results.sort(key=lambda item: (0 if item.active else 1))
    return results


def discover_xiaomi_home_storage(
    config_dir: str | Path,
    *,
    entry_data: Mapping[str, Any] | None = None,
    entry_map: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
    user_id: str = "",
    region: str = "",
) -> ImportedXiaomiHome | None:
    """Detect and parse valid OAuth credentials and central cert under ``<config_dir>/.storage/xiaomi_home``."""
    items = discover_all_xiaomi_home_storage(
        config_dir,
        entry_data=entry_data,
        entry_map=entry_map,
        user_id=user_id,
        region=region,
    )
    return items[0] if items else None


def _ha_entry_map(hass: Any) -> dict[tuple[str, str], dict[str, Any]]:
    entry_map: dict[tuple[str, str], dict[str, Any]] = {}
    entries_mgr = getattr(hass, "config_entries", None)
    if entries_mgr is not None and callable(getattr(entries_mgr, "async_entries", None)):
        entries = list(entries_mgr.async_entries("xiaomi_home"))
        entries.sort(key=lambda e: 0 if getattr(e, "disabled_by", None) is None else 1)
        for entry in entries:
            data = getattr(entry, "data", None)
            if isinstance(data, Mapping):
                uid = str(data.get("uid") or "").strip()
                region = str(data.get("cloud_server") or "").strip().lower()
                if uid and region:
                    meta = dict(data)
                    title = getattr(entry, "title", None)
                    if title and not meta.get("nick_name"):
                        meta["nick_name"] = str(title)
                    meta["_disabled"] = getattr(entry, "disabled_by", None) is not None
                    entry_map.setdefault((uid, region), meta)
    return entry_map


async def async_discover_all_from_ha(hass: Any) -> list[ImportedXiaomiHome]:
    """Locate and parse all existing ``xiaomi_home`` credentials off the HA event loop."""
    cfg = getattr(hass, "config", None)
    config_dir = getattr(cfg, "config_dir", None)
    if not config_dir:
        return []
    entry_map = _ha_entry_map(hass)
    return await run_blocking(
        hass,
        discover_all_xiaomi_home_storage,
        config_dir,
        entry_map=entry_map or None,
    )


async def async_import_from_ha(
    hass: Any,
    *,
    user_id: str = "",
    region: str = "",
) -> ImportedXiaomiHome | None:
    """Locate and import existing ``xiaomi_home`` credentials off the HA event loop."""
    cfg = getattr(hass, "config", None)
    config_dir = getattr(cfg, "config_dir", None)
    if not config_dir:
        return None
    entry_map = _ha_entry_map(hass)
    return await run_blocking(
        hass,
        discover_xiaomi_home_storage,
        config_dir,
        entry_map=entry_map or None,
        user_id=user_id,
        region=region,
    )
