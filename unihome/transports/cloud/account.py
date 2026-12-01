"""One-shot account sync: everything a single cloud login can fill in."""
from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from unihome.core.types import DeviceInfo
from unihome.transports.base import TransportError
from unihome.transports.cloud.api import CloudApi


@dataclass(slots=True)
class Room:
    id: str
    name: str
    home_id: str
    dids: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Home:
    id: str
    name: str
    uid: str = ""
    rooms: list[Room] = field(default_factory=list)
    dids: list[str] = field(default_factory=list)   # devices not in any room


@dataclass(slots=True)
class CentralCert:
    """Client identity for the central hub's local TLS MQTT. Secret: never logged."""
    cn: str
    key_pem: bytes = field(repr=False)
    cert_pem: str = field(repr=False)

    def __repr__(self) -> str:
        return f"CentralCert(cn={self.cn!r})"


@dataclass(slots=True)
class AccountSnapshot:
    region: str
    auth_style: str                     # "qr"/"legacy" or "oauth"
    user_id: str = ""
    devices: list[DeviceInfo] = field(default_factory=list)
    homes: list[Home] = field(default_factory=list)
    miio_tokens: dict[str, str] = field(default_factory=dict, repr=False)
    ble_bindkeys: dict[str, str] = field(default_factory=dict, repr=False)
    central_cert: CentralCert | None = None
    warnings: list[str] = field(default_factory=list)
    fetched_at: float = field(default_factory=time.time)

    @property
    def rooms(self) -> list[Room]:
        return [r for h in self.homes for r in h.rooms]

    def room_of(self, did: str) -> Room | None:
        for r in self.rooms:
            if did in r.dids:
                return r
        return None

    def __repr__(self) -> str:
        return (f"AccountSnapshot(region={self.region!r}, devices={len(self.devices)}, "
                f"rooms={len(self.rooms)}, tokens={len(self.miio_tokens)}, "
                f"bindkeys={len(self.ble_bindkeys)}, central_cert={self.central_cert is not None})")


def _is_ble(d: DeviceInfo) -> bool:
    return d.did.startswith("blt.") or d.protocol in ("ble", "bt")


def _parse_homes(raw: list[dict[str, Any]]) -> list[Home]:
    homes = []
    for h in raw:
        hid = str(h.get("id", ""))
        rooms = [Room(id=str(r.get("id", "")), name=str(r.get("name") or ""), home_id=hid,
                      dids=[str(x) for x in r.get("dids") or []])
                 for r in h.get("roomlist") or [] if isinstance(r, dict)]
        homes.append(Home(id=hid, name=str(h.get("name") or ""), uid=str(h.get("uid") or ""),
                          rooms=rooms, dids=[str(x) for x in h.get("dids") or []]))
    return homes


def default_central_cn(uid: str, device_id: str) -> str:
    return f"mips.{uid}.{hashlib.sha1(device_id.encode()).hexdigest()[:16]}.2"


def make_csr(cn: str) -> tuple[bytes, bytes]:
    """Fresh P-256 key + CSR, both PEM. The key never leaves this process unless
    the caller persists it."""
    key = ec.generate_private_key(ec.SECP256R1())
    csr = (x509.CertificateSigningRequestBuilder()
           .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
           .sign(key, hashes.SHA256()))
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    return key_pem, csr.public_bytes(serialization.Encoding.PEM)


class CloudAccount:
    """Wraps a logged-in :class:`CloudApi` (from :class:`LoginManager.take_api`
    or a restored token) and pulls the whole account in one call."""

    def __init__(
        self,
        api: CloudApi,
        *,
        region: str,
        user_id: str = "",
        device_id: str = "unihome",
        want_central_cert: bool = True,
        central_cn: Callable[[str, str], str] = default_central_cn,
        bindkey_concurrency: int = 4,
    ) -> None:
        self.api = api
        self.region = region
        self.user_id = user_id
        self.device_id = device_id
        self.want_central_cert = want_central_cert
        self._central_cn = central_cn
        self._sem = asyncio.Semaphore(max(1, bindkey_concurrency))

    async def _bindkey(self, did: str, warnings: list[str]) -> tuple[str, str | None]:
        async with self._sem:
            try:
                return did, await self.api.ble_bindkey(did)
            except TransportError as e:
                warnings.append(f"bindkey {did}: {e}")
                return did, None

    async def sync_account(self) -> AccountSnapshot:
        """Devices are required; rooms, bindkeys and the central cert are best
        effort and reported in ``warnings`` when they fail."""
        snap = AccountSnapshot(region=self.region, auth_style=self.api.style,
                               user_id=self.user_id or self.api.account_uid())
        snap.devices = await self.api.device_list()
        snap.miio_tokens = {d.did: d.token for d in snap.devices if d.token}

        try:
            snap.homes = _parse_homes(await self.api.get_homes())
        except TransportError as e:
            snap.warnings.append(f"rooms: {e}")
        if not snap.user_id:
            snap.user_id = next((h.uid for h in snap.homes if h.uid), "")

        ble = [d.did for d in snap.devices if _is_ble(d)]
        for did, key in await asyncio.gather(*(self._bindkey(d, snap.warnings) for d in ble)):
            if key:
                snap.ble_bindkeys[did] = key

        if self.want_central_cert:
            if self.api.style != "oauth":
                snap.warnings.append("central cert: needs the OAuth login")
            elif not snap.user_id:
                snap.warnings.append("central cert: account uid unknown")
            else:
                cn = self._central_cn(snap.user_id, self.device_id)
                key_pem, csr_pem = make_csr(cn)
                try:
                    cert = await self.api.central_cert(csr_pem)
                except TransportError as e:
                    cert = None
                    snap.warnings.append(f"central cert: {e}")
                if cert:
                    snap.central_cert = CentralCert(cn=cn, key_pem=key_pem, cert_pem=cert)
        return snap


async def sync_account(api: CloudApi, *, region: str, **kw: Any) -> AccountSnapshot:
    return await CloudAccount(api, region=region, **kw).sync_account()
