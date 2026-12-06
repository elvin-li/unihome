"""Xiaomi cloud regions and the endpoint set used by each auth style.

Every URL is injectable through :class:`CloudEndpoints` so tests can point the
whole stack at a loopback fake.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from unihome.core.codes import CLOUD_REGIONS

REGIONS: tuple[str, ...] = CLOUD_REGIONS

ACCOUNT_BASE = "https://account.xiaomi.com"


class UnknownRegion(ValueError):
    pass


_SMARTCAMERA_REGION_MAP: dict[str, str] = {"tw": "sg", "i2": "in"}
_SMARTCAMERA_REGIONS: frozenset[str] = frozenset({"cn", "de", "sg", "us", "ru", "in"})


def check_region(region: str) -> str:
    r = (region or "").strip().lower()
    if r not in REGIONS:
        raise UnknownRegion(f"unknown cloud region {region!r}; expected one of {', '.join(REGIONS)}")
    return r


def _prefixed(region: str, host: str, sep: str = ".") -> str:
    return host if region == "cn" else f"{region}{sep}{host}"


def smartcamera_host(region: str) -> str:
    """Return the regional Xiaomi smart-camera API host, avoiding NXDOMAIN aliases."""
    raw = (region or "").strip().lower()
    mapped = _SMARTCAMERA_REGION_MAP.get(raw, raw)
    if mapped not in _SMARTCAMERA_REGIONS:
        check_region(region)
    return _prefixed(mapped, "smartcamera.api.io.mi.com")


@dataclass(frozen=True, slots=True)
class CloudEndpoints:
    region: str
    account_base: str          # account login + OAuth2 authorize page
    legacy_api_base: str       # RC4-signed api.io.mi.com/app
    oauth_api_base: str        # bearer-token API (also hosts the token endpoint)
    mqtt_host: str
    mqtt_port: int = 8883
    mqtt_tls: bool = True

    @property
    def smartcamera_api_base(self) -> str:
        """HTTPS base URL for regional smart-camera endpoints."""
        return f"https://{smartcamera_host(self.region)}"

    @classmethod
    def for_region(cls, region: str) -> CloudEndpoints:
        r = check_region(region)
        return cls(
            region=r,
            account_base=ACCOUNT_BASE,
            legacy_api_base=f"https://{_prefixed(r, 'api.io.mi.com')}/app",
            oauth_api_base=f"https://{_prefixed(r, 'ha.api.io.mi.com')}/app",
            mqtt_host=f"{r}-ha.mqtt.io.mi.com",
        )

    def with_overrides(self, **kw) -> CloudEndpoints:
        return replace(self, **kw)
