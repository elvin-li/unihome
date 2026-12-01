"""Xiaomi cloud regions and the endpoint set used by each auth style.

Every URL is injectable through :class:`CloudEndpoints` so tests can point the
whole stack at a loopback fake.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

REGIONS: tuple[str, ...] = ("cn", "de", "sg", "us", "ru", "i2")

ACCOUNT_BASE = "https://account.xiaomi.com"


class UnknownRegion(ValueError):
    pass


def check_region(region: str) -> str:
    r = (region or "").strip().lower()
    if r not in REGIONS:
        raise UnknownRegion(f"unknown cloud region {region!r}; expected one of {', '.join(REGIONS)}")
    return r


def _prefixed(region: str, host: str, sep: str = ".") -> str:
    return host if region == "cn" else f"{region}{sep}{host}"


@dataclass(frozen=True, slots=True)
class CloudEndpoints:
    region: str
    account_base: str          # account login + OAuth2 authorize page
    legacy_api_base: str       # RC4-signed api.io.mi.com/app
    oauth_api_base: str        # bearer-token API (also hosts the token endpoint)
    mqtt_host: str
    mqtt_port: int = 8883
    mqtt_tls: bool = True

    @classmethod
    def for_region(cls, region: str) -> "CloudEndpoints":
        r = check_region(region)
        return cls(
            region=r,
            account_base=ACCOUNT_BASE,
            legacy_api_base=f"https://{_prefixed(r, 'api.io.mi.com')}/app",
            oauth_api_base=f"https://{_prefixed(r, 'ha.api.io.mi.com')}/app",
            mqtt_host=f"{r}-ha.mqtt.io.mi.com",
        )

    def with_overrides(self, **kw) -> "CloudEndpoints":
        return replace(self, **kw)
