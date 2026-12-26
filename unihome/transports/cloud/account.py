"""One-shot account sync: everything a single cloud login can fill in."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import secrets
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from unihome.ble.mibeacon import is_placeholder_bindkey
from unihome.core.types import DeviceInfo
from unihome.transports._common import is_strict_int
from unihome.transports.base import TransportError
from unihome.transports.central_mips.renew import cert_not_after
from unihome.transports.cloud.api import AuthError, CloudApi, _SPLIT_DID_RE, _rows, _str_list, fold_split_devices


def _extract_device_pdid(dev: DeviceInfo) -> int:
    extra = dev.extra if isinstance(dev.extra, dict) else {}
    inner = extra.get("extra") if isinstance(extra.get("extra"), dict) else {}
    for cand in (extra.get("pdid"), inner.get("pdid")):
        if is_strict_int(cand) and cand > 0:
            return cand
        if isinstance(cand, str) and cand.strip().isascii() and cand.strip().isdigit():
            val = int(cand.strip())
            if val > 0:
                return val
    return 0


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
    client_id: str = ""     # MQTT client id on the hub broker; the CN hashes this id

    def __repr__(self) -> str:
        return f"CentralCert(cn={self.cn!r})"


@dataclass(slots=True)
class CloudScene:
    """One manual (tap-to-run) Mi Home cloud scene."""
    id: str
    name: str
    home_id: str = ""
    icon: str = ""


@dataclass(slots=True)
class AccountSnapshot:
    region: str
    auth_style: str                     # "qr"/"legacy" or "oauth"
    user_id: str = ""
    devices: list[DeviceInfo] = field(default_factory=list)
    homes: list[Home] = field(default_factory=list)
    scenes: list[CloudScene] = field(default_factory=list)
    miio_tokens: dict[str, str] = field(default_factory=dict, repr=False)
    ble_bindkeys: dict[str, str] = field(default_factory=dict, repr=False)
    central_cert: CentralCert | None = None
    warnings: list[str] = field(default_factory=list)
    fetched_at: float = field(default_factory=time.time)
    _room_cache: tuple[tuple[tuple[int, int], ...], dict[str, Room]] | None = field(
        default=None, init=False, repr=False, compare=False
    )

    @property
    def rooms(self) -> list[Room]:
        return [r for h in self.homes for r in h.rooms]

    def room_of(self, did: str) -> Room | None:
        if not self.homes:
            return None
        sig = tuple((id(r), len(r.dids)) for h in self.homes for r in h.rooms)
        cache = self._room_cache
        if cache is None or cache[0] != sig:
            room_map: dict[str, Room] = {}
            for h in self.homes:
                for r in h.rooms:
                    for d in r.dids:
                        room_map.setdefault(d, r)
            self._room_cache = (sig, room_map)
        else:
            room_map = cache[1]
        return room_map.get(did)

    def __repr__(self) -> str:
        room_count = sum(len(h.rooms) for h in self.homes)
        return (f"AccountSnapshot(region={self.region!r}, devices={len(self.devices)}, "
                f"rooms={room_count}, scenes={len(self.scenes)}, "
                f"tokens={len(self.miio_tokens)}, "
                f"bindkeys={len(self.ble_bindkeys)}, central_cert={self.central_cert is not None})")


def _is_ble(d: DeviceInfo) -> bool:
    return d.did.startswith("blt.") or d.protocol in ("ble", "bt", "mesh", "ble_mesh")


def _parse_scenes(raw: list[dict[str, Any]], *, default_home_id: str = "") -> list[CloudScene]:
    out: list[CloudScene] = []
    for row in _rows(raw):
        if row.get("is_manual") is False:
            continue
        stype = str(row.get("scene_type") or "").strip().lower()
        if stype in ("automation", "auto"):
            continue
        sid = str(row.get("scene_id") or row.get("us_id") or row.get("id") or "").strip()
        name = str(row.get("name") or "").strip()
        if not sid or not name:
            continue
        hid = str(row.get("home_id") or default_home_id or "").strip()
        icon = str(row.get("icon") or "").strip()
        out.append(CloudScene(id=sid, name=name[:120], home_id=hid, icon=icon[:120]))
    return out


def _parse_homes(raw: list[dict[str, Any]]) -> list[Home]:
    homes = []
    for h in _rows(raw):
        hid = str(h.get("id", ""))
        rooms = [Room(id=str(r.get("id", "")), name=str(r.get("name") or ""), home_id=hid,
                      dids=_str_list(r.get("dids")))
                 for r in _rows(h.get("roomlist"))]
        homes.append(Home(id=hid, name=str(h.get("name") or ""), uid=str(h.get("uid") or ""),
                          rooms=rooms, dids=_str_list(h.get("dids"))))
    return homes


# Xiaomi central hub client identity specification:
# * subject CN is ``mips.<account uid>.<sha1 hex of the client id>.2`` (full 40 hex chars),
#   with C=CN and O=Mijia Device;
# * the key is Ed25519, the CSR is signed without a separate digest;
# * the client id is a random 64-bit number in decimal, made once per install and reused
#   as the MQTT client id on the hub broker;
# * the signed cert is renewed once less than 3 days of validity remain.
CENTRAL_CERT_RENEW_MARGIN = 3 * 24 * 3600
CENTRAL_CERT_ORG = "Mijia Device"
CENTRAL_CERT_COUNTRY = "CN"


def new_client_id() -> str:
    """Random 64-bit install id, decimal text. Persist it; never regenerate per run."""
    return str(int.from_bytes(secrets.token_bytes(8), "big"))


def default_central_cn(uid: str, device_id: str) -> str:
    digest = hashlib.sha1(device_id.encode("utf-8")).hexdigest()
    return f"mips.{uid}.{digest}.2"


def make_csr(cn: str) -> tuple[bytes, bytes]:
    """Fresh Ed25519 key + CSR, both PEM. The key stays in this process unless
    the caller stores it."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519
    from cryptography.x509.oid import NameOID

    key = ed25519.Ed25519PrivateKey.generate()
    subject = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, CENTRAL_CERT_COUNTRY),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, CENTRAL_CERT_ORG),
        x509.NameAttribute(NameOID.COMMON_NAME, cn),
    ])
    csr = x509.CertificateSigningRequestBuilder().subject_name(subject).sign(key, None)
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    return key_pem, csr.public_bytes(serialization.Encoding.PEM)


def cert_needs_renewal(cert_pem: str | bytes | None, now: float | None = None) -> bool:
    if not cert_pem:
        return True
    end = cert_not_after(cert_pem)
    if end is None:
        return True
    return (end - (time.time() if now is None else now)) <= CENTRAL_CERT_RENEW_MARGIN


async def issue_central_cert(api: Any, uid: str, client_id: str, *,
                             central_cn: Callable[[str, str], str] | None = None) -> CentralCert | None:
    """Fresh key + CSR for ``client_id``, signed by the cloud. Used by account sync
    and renewal. Raises TransportError on a cloud failure; None when the cloud
    returned no cert."""
    cn = (central_cn or default_central_cn)(uid, client_id)
    key_pem, csr_pem = make_csr(cn)
    cert = await api.central_cert(csr_pem)
    if not cert:
        return None
    return CentralCert(cn=cn, key_pem=key_pem, cert_pem=cert, client_id=client_id)


class CloudAccount:
    """Wraps a logged-in :class:`CloudApi` (from :class:`LoginManager.take_api`
    or a restored token) and pulls the whole account in one call."""

    __slots__ = (
        "_bindkey_dids",
        "_central_cn",
        "_existing_central_cert",
        "_known_bindkeys",
        "_known_dids",
        "_sem",
        "api",
        "device_id",
        "region",
        "user_id",
        "want_central_cert",
    )

    def __init__(
        self,
        api: CloudApi,
        *,
        region: str,
        user_id: str = "",
        device_id: str = "unihome",
        want_central_cert: bool = True,
        existing_central_cert: CentralCert | None = None,
        central_cn: Callable[[str, str], str] = default_central_cn,
        bindkey_concurrency: int = 4,
        known_bindkeys: Mapping[str, str] | None = None,
        known_dids: Collection[str] | None = None,
        bindkey_dids: Iterable[str] | None = None,
    ) -> None:
        self.api = api
        self.region = region
        self.user_id = user_id
        self.device_id = device_id
        self.want_central_cert = want_central_cert
        self._existing_central_cert = existing_central_cert
        self._central_cn = central_cn
        self._sem = asyncio.Semaphore(max(1, bindkey_concurrency))
        self._known_bindkeys: dict[str, str] | None = (
            {
                str(k): str(v)
                for k, v in known_bindkeys.items()
                if k and v and not is_placeholder_bindkey(str(v))
            }
            if known_bindkeys is not None
            else None
        )
        self._known_dids: set[str] | None = (
            {str(d).strip() for d in known_dids if str(d).strip()}
            if known_dids is not None
            else None
        )
        self._bindkey_dids: set[str] | None = (
            {str(d).strip() for d in bindkey_dids if str(d).strip()}
            if bindkey_dids is not None
            else None
        )

    async def _call_ble_bindkey(self, did: str, pdid: int = 0) -> str | None:
        key = await self.api.ble_bindkey(did)
        if key and not is_placeholder_bindkey(key):
            return key
        if pdid > 1:
            try:
                retry_key = await self.api.ble_bindkey(did, pdid=pdid)
            except TypeError:
                return None
            if retry_key and not is_placeholder_bindkey(retry_key):
                return retry_key
        return None

    async def _bindkey(
        self,
        did: str,
        warnings: list[str],
        pdid: int = 0,
        abort_event: asyncio.Event | None = None,
    ) -> tuple[str, str | None]:
        if abort_event is not None and abort_event.is_set():
            return did, None
        async with self._sem:
            if abort_event is not None and abort_event.is_set():
                return did, None
            try:
                return did, await self._call_ble_bindkey(did, pdid=pdid)
            except TransportError as e:
                status = getattr(e, "status", None)
                if abort_event is not None and (status in (401, 403, 404) or isinstance(e, AuthError)):
                    abort_event.set()
                if status not in (403, 404):
                    warnings.append(f"bindkey {did}: {e}")
                return did, None

    async def sync_account(self, *, bindkey_budget_s: float = 25.0) -> AccountSnapshot:
        """Devices are required; rooms, bindkeys and the central cert are best
        effort and reported in ``warnings`` when they fail."""
        snap = AccountSnapshot(region=self.region, auth_style=self.api.style,
                               user_id=self.user_id or self.api.account_uid())
        snap.devices = await self.api.device_list()

        try:
            snap.homes = _parse_homes(await self.api.get_homes())
        except TransportError as e:
            snap.warnings.append(f"rooms: {e}")

        home_devices_fn = getattr(self.api, "home_devices", None)
        if snap.homes and callable(home_devices_fn):
            try:
                h_devs = await home_devices_fn(snap.homes)
            except TransportError:
                h_devs = []
            if h_devs:
                by_did_h = {d.did: d for d in snap.devices}
                merged_h = list(snap.devices)
                for d in h_devs:
                    if d.did not in by_did_h:
                        by_did_h[d.did] = d
                        merged_h.append(d)
                snap.devices = fold_split_devices(merged_h)

        devices_by_dids = getattr(self.api, "devices_by_dids", None)
        if snap.homes and callable(devices_by_dids):
            by_did = {d.did: d for d in snap.devices}
            missing_dids: list[str] = []
            seen_missing: set[str] = set()
            for h in snap.homes:
                for did in [*h.dids, *(d for r in h.rooms for d in r.dids)]:
                    if not did or did in by_did or did in seen_missing or did.startswith("miwifi."):
                        continue
                    m = _SPLIT_DID_RE.match(did)
                    if m:
                        parent = by_did.get(m.group(1))
                        if parent is not None and int(m.group(2)) in (parent.extra.get("split_names") or {}):
                            continue
                    seen_missing.add(did)
                    missing_dids.append(did)
            if missing_dids:
                try:
                    extra_devs = await devices_by_dids(missing_dids)
                except TransportError as e:
                    if self.api.style != "legacy":
                        snap.warnings.append(f"shared_devices: {e}")
                else:
                    merged_devs = list(snap.devices)
                    for d in extra_devs:
                        if d.did not in by_did:
                            by_did[d.did] = d
                            merged_devs.append(d)
                    snap.devices = fold_split_devices(merged_devs)

        snap.miio_tokens = {d.did: d.token for d in snap.devices if d.token}
        if not snap.user_id:
            snap.user_id = self.api.account_uid()
        if not snap.user_id:
            snap.user_id = next((h.uid for h in snap.homes if h.uid), "")
        if not snap.user_id:
            snap.user_id = next(
                (str(d.extra["uid"]) for d in snap.devices
                 if d.extra.get("uid") and not d.extra.get("owner")),
                "",
            )

        list_scenes = getattr(self.api, "list_scenes", None)
        if callable(list_scenes):
            seen_scenes: dict[str, CloudScene] = {}
            home_ids: list[str | None] = [h.id for h in snap.homes if h.id] or [None]
            for hid in home_ids:
                try:
                    raw_scenes = await list_scenes(hid)
                except TransportError as e:
                    if getattr(e, "status", None) not in (403, 404):
                        snap.warnings.append(f"scenes: {e}")
                    break
                for sc in _parse_scenes(raw_scenes, default_home_id=hid or ""):
                    seen_scenes.setdefault(sc.id, sc)
            snap.scenes = list(seen_scenes.values())

        if self._known_bindkeys:
            cur_dids = {d.did for d in snap.devices if d.did}
            for did_k, bk_v in self._known_bindkeys.items():
                if did_k in cur_dids:
                    snap.ble_bindkeys[did_k] = bk_v
        if self._bindkey_dids is not None:
            ble_devs = [
                d
                for d in snap.devices
                if _is_ble(d)
                and (
                    d.did in self._bindkey_dids
                    or (self._known_dids is not None and d.did not in self._known_dids)
                )
            ]
        elif self._known_bindkeys is not None:
            ble_devs = [d for d in snap.devices if _is_ble(d) and d.did not in snap.ble_bindkeys]
        else:
            ble_devs = [d for d in snap.devices if _is_ble(d)]
        if ble_devs:
            # Probe the first BLE device alone so an HTTP 403/404 (or non-auth OAuth CloudError)
            # stops immediately instead of firing N parallel requests.
            stop_ble = False
            first_dev = ble_devs[0]
            try:
                first_key = await self._call_ble_bindkey(
                    first_dev.did,
                    pdid=_extract_device_pdid(first_dev),
                )
                if first_key:
                    snap.ble_bindkeys[first_dev.did] = first_key
            except TransportError as e:
                status = getattr(e, "status", None)
                if status in (403, 404):
                    stop_ble = True
                elif isinstance(e, AuthError) or status == 401:
                    snap.warnings.append(f"bindkey {first_dev.did}: {e}")
                    stop_ble = True
                else:
                    snap.warnings.append(f"bindkey {first_dev.did}: {e}")
                    if self.api.style == "oauth":
                        stop_ble = True
            if not stop_ble and len(ble_devs) > 1:
                abort_event = asyncio.Event()
                tasks = [
                    asyncio.create_task(
                        self._bindkey(
                            d.did,
                            snap.warnings,
                            pdid=_extract_device_pdid(d),
                            abort_event=abort_event,
                        )
                    )
                    for d in ble_devs[1:]
                ]
                budget = max(0.05, float(bindkey_budget_s))
                completed = 0
                try:
                    async with asyncio.timeout(budget):
                        for fut in asyncio.as_completed(tasks):
                            did, key = await fut
                            completed += 1
                            if key:
                                snap.ble_bindkeys[did] = key
                except TimeoutError:
                    for t in tasks:
                        if not t.done():
                            t.cancel()
                        elif not t.cancelled():
                            with contextlib.suppress(Exception):
                                did, key = t.result()
                                if key and did not in snap.ble_bindkeys:
                                    snap.ble_bindkeys[did] = key
                    await asyncio.gather(*tasks, return_exceptions=True)
                    snap.warnings.append(
                        f"ble bindkeys partial ({completed}/{len(tasks)} fetched within {budget:.1f}s budget)"
                    )
                except BaseException:
                    for t in tasks:
                        if not t.done():
                            t.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    raise

        if self.want_central_cert:
            if self.api.style != "oauth":
                snap.warnings.append("central cert: needs the OAuth login")
            elif not snap.user_id:
                snap.warnings.append("central cert: account uid unknown")
            else:
                existing = self._existing_central_cert
                reusable = False
                if (
                    existing is not None
                    and existing.key_pem
                    and existing.cert_pem
                    and (not existing.client_id or existing.client_id == self.device_id)
                    and not cert_needs_renewal(existing.cert_pem)
                ):
                    cn_parts = (existing.cn or "").split(".")
                    reusable = not (
                        len(cn_parts) >= 2 and cn_parts[0] == "mips" and cn_parts[1] != snap.user_id
                    )
                if reusable and existing is not None:
                    snap.central_cert = (
                        existing
                        if existing.client_id
                        else CentralCert(
                            cn=existing.cn,
                            key_pem=existing.key_pem,
                            cert_pem=existing.cert_pem,
                            client_id=self.device_id,
                        )
                    )
                else:
                    try:
                        snap.central_cert = await issue_central_cert(
                            self.api, snap.user_id, self.device_id, central_cn=self._central_cn)
                    except TransportError as e:
                        snap.warnings.append(f"central cert: {e}")
        return snap


async def sync_account(api: CloudApi, *, region: str, **kw: Any) -> AccountSnapshot:
    return await CloudAccount(api, region=region, **kw).sync_account()
