"""Xiaomi cloud transports: CLOUD_HTTP (request/response) and CLOUD_MQTT (push),
plus the one-login account sync used by the web panel."""
from unihome.transports.cloud.account import (
    AccountSnapshot,
    CentralCert,
    CloudAccount,
    CloudScene,
    Home,
    Room,
    sync_account,
)
from unihome.transports.cloud.api import AuthError, CloudApi, CloudError, TwoFactorRequired
from unihome.transports.cloud.http_transport import CloudHttpTransport
from unihome.transports.cloud.legacy import LegacyApi, LegacyAuth
from unihome.transports.cloud.login import LoginManager, LoginStart, LoginStatus
from unihome.transports.cloud.mqtt_client import ConnectRefused, MqttClient, MqttError
from unihome.transports.cloud.mqtt_transport import CloudMqttTransport
from unihome.transports.cloud.oauth import OAuthApi, OAuthClient
from unihome.transports.cloud.regions import REGIONS, CloudEndpoints
from unihome.transports.cloud.tokens import JsonFileTokenStore, MemoryTokenStore, TokenStore

def create_transport(kind, bus, options=None, providers=None):
    """CLOUD_HTTP or CLOUD_MQTT from a cloud session.

    The session is ``options["session"]`` (set by the stack's detection) or
    ``providers.tokens.cloud()``: ``{"api": CloudApi, "oauth": OAuthApi|None, "region": str}``.
    Cloud push needs the OAuth login; a QR (legacy) login only gives the HTTP API."""
    from collections.abc import Mapping

    from unihome.core.types import TransportKind

    kind = TransportKind(kind)
    tokens = getattr(providers, "tokens", None)
    session = (options or {}).get("session")
    if not session and tokens is not None:
        session = tokens.cloud()
    if not isinstance(session, Mapping):
        raise LookupError("not logged in to the cloud")
    if kind is TransportKind.CLOUD_HTTP:
        api = session.get("api")
        if api is None:
            raise LookupError("cloud session has no API object")
        initial_devices = list(tokens.devices() or ()) if tokens is not None else ()
        return CloudHttpTransport(bus, api, initial_devices=initial_devices)
    if kind is TransportKind.CLOUD_MQTT:
        oauth = session.get("oauth")
        if oauth is None:
            raise LookupError("cloud push needs an OAuth login")
        dids: list[str] = []
        if tokens is not None:
            dids.extend(
                str(d.did) for d in tokens.devices() or () if getattr(d, "did", None)
            )
        return CloudMqttTransport(
            bus,
            oauth,
            initial_dids=dids,
            client_uuid=session.get("mqtt_client_uuid") or None,
            on_auth_error=session.get("on_auth_error"),
        )
    raise ValueError(f"cloud cannot build {kind}")


__all__ = [
    "REGIONS",
    "AccountSnapshot",
    "AuthError",
    "CentralCert",
    "CloudAccount",
    "CloudApi",
    "CloudEndpoints",
    "CloudError",
    "CloudHttpTransport",
    "CloudMqttTransport",
    "CloudScene",
    "ConnectRefused",
    "Home",
    "JsonFileTokenStore",
    "LegacyApi",
    "LegacyAuth",
    "LoginManager",
    "LoginStart",
    "LoginStatus",
    "MemoryTokenStore",
    "MqttClient",
    "MqttError",
    "OAuthApi",
    "OAuthClient",
    "Room",
    "TokenStore",
    "TwoFactorRequired",
    "create_transport",
    "sync_account",
]
