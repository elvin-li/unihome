"""One-time SingleKey ID OAuth2 PKCE flow to download local Home Connect keys & XML profiles."""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import aiohttp

from .protocol import (
    HomeConnectAuthError,
    HomeConnectProtocolError,
    _profile_record_from_json,
)

CLIENT_ID = "9B75AC9EC512F36C84256AC47D813E2C1DD0D6520DF774B020E1E6E2EB29B1F3"
REDIRECT_URI = "hcauth://auth/prod"
OAUTH_SCOPE = (
    "Control DeleteAppliance IdentifyAppliance Images Monitor "
    "ReadAccount ReadOrigApi Settings WriteAppliance WriteOrigApi"
)

REGIONS: dict[str, tuple[str, str]] = {
    "CN": ("https://api.home-connect.cn", "https://cn.services.home-connect.cn"),
    "EU": ("https://api.home-connect.com", "https://eu.services.home-connect.com"),
    "NA": ("https://api-rna.home-connect.com", "https://na.services.home-connect.com"),
}


def normalize_region(region: str | None) -> str:
    reg = str(region or "CN").strip().upper()
    return reg if reg in REGIONS else "CN"


def start_oauth_pkce(region: str = "CN") -> dict[str, str]:
    """Build SingleKey ID PKCE OAuth2 authorize URL for China / EU / NA."""
    reg = normalize_region(region)
    api_base, _ = REGIONS[reg]
    code_verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    state = secrets.token_urlsafe(16)
    nonce = secrets.token_urlsafe(16)
    params = {
        "redirect_url": REDIRECT_URI,
        "client_id": CLIENT_ID,
        "response_type": "code",
        "prompt": "login",
        "code_challenge_method": "S256",
        "code_challenge": code_challenge,
        "state": state,
        "nonce": nonce,
        "scope": OAUTH_SCOPE,
    }
    return {
        "region": reg,
        "authorize_url": f"{api_base}/security/oauth/authorize?{urlencode(params)}",
        "code_verifier": code_verifier,
        "state": state,
    }


def extract_oauth_code(code_or_url: str) -> str:
    """Extract authorization code from a ``hcauth://auth/prod?code=...`` redirect URL or raw code."""
    raw = str(code_or_url or "").strip()
    if not raw:
        raise HomeConnectAuthError("authorization code or redirect URL is required")
    if "://" in raw or raw.startswith("?"):
        parsed = urlsplit(raw)
        qs = parse_qs(parsed.query)
        code = (qs.get("code") or [""])[0].strip()
        if not code:
            raise HomeConnectAuthError("missing ?code= parameter in redirect URL")
        return code
    return raw


def decode_jwt_sub(token: str) -> str:
    """Extract ``sub`` (``hcId``) claim from JWT without verifying external signature."""
    parts = str(token or "").split(".")
    if len(parts) < 2:
        raise HomeConnectAuthError("access_token is not a valid JWT")
    seg = parts[1] + ("=" * (-len(parts[1]) % 4))
    try:
        claims = json.loads(base64.urlsafe_b64decode(seg.encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise HomeConnectAuthError(f"failed to decode JWT claims: {exc}") from exc
    sub = str(claims.get("sub") or "").strip()
    if not sub:
        raise HomeConnectAuthError("JWT access_token missing 'sub' claim")
    return sub


async def _fetch_appliance_xml_features(
    session: aiohttp.ClientSession,
    asset_base: str,
    ha_id: str,
    headers: Mapping[str, str],
) -> dict[str, Any]:
    """Fetch per-appliance IDDF XML archive and return parsed feature table (or ``{}``)."""
    url = f"{asset_base}/api/iddf/v1/iddf/{ha_id}"
    try:
        async with session.get(url, headers=headers) as resp:
            if resp.status != 200:
                return {}
            zip_bytes = await resp.read()
    except Exception:
        return {}
    try:
        # Synthesize dummy JSON metadata inside a tiny zip only if needed; reuse xml extraction.
        import io
        import zipfile
        from .protocol import parse_feature_and_description_xml

        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            fxml = ""
            dxml = ""
            for name in zf.namelist():
                if name.endswith("_FeatureMapping.xml"):
                    fxml = zf.read(name).decode("utf-8", errors="replace")
                elif name.endswith("_DeviceDescription.xml"):
                    dxml = zf.read(name).decode("utf-8", errors="replace")
        if fxml and dxml:
            return parse_feature_and_description_xml(fxml, dxml).get("features", {})
    except Exception:
        return {}
    return {}


async def async_fetch_cloud_profiles(
    code_or_url: str,
    code_verifier: str,
    region: str = "CN",
    *,
    session: aiohttp.ClientSession | None = None,
    timeout: float = 20.0,
) -> list[dict[str, Any]]:
    """Exchange PKCE auth code once to download local TLS/AES keys and feature XMLs."""
    reg = normalize_region(region)
    api_base, asset_base = REGIONS[reg]
    code = extract_oauth_code(code_or_url)
    owned = session is None
    if session is None:
        session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout))
    try:
        token_body = urlencode({
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "code_verifier": code_verifier,
            "code": code,
            "redirect_uri": REDIRECT_URI,
        })
        async with session.post(
            f"{api_base}/security/oauth/token",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data=token_body,
        ) as resp:
            if resp.status in (400, 401, 403):
                raise HomeConnectAuthError(f"OAuth token exchange rejected (HTTP {resp.status})")
            if resp.status != 200:
                raise HomeConnectProtocolError(f"OAuth token exchange HTTP {resp.status}")
            tok = await resp.json()

        access_token = str(tok.get("access_token") or "").strip()
        if not access_token:
            raise HomeConnectAuthError("token response missing access_token")
        hc_id = decode_jwt_sub(access_token)
        headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}

        async with session.get(
            f"{asset_base}/api/account/v2/accounts/{hc_id}/paired-appliances",
            headers=headers,
        ) as resp:
            if resp.status == 401:
                raise HomeConnectAuthError(f"Wrong Home Connect region ({reg})")
            if resp.status != 200:
                raise HomeConnectProtocolError(f"paired-appliances HTTP {resp.status}")
            app_doc = await resp.json()

        appliances = [
            a for a in (app_doc.get("appliances") or ())
            if isinstance(a, Mapping) and not a.get("isDemo")
        ]
        if not appliances:
            raise HomeConnectProtocolError("no paired Home Connect appliances found on this account")

        out: list[dict[str, Any]] = []
        for app in appliances:
            ha_id = str(app.get("haId") or "").strip()
            if not ha_id:
                continue
            async with session.get(
                f"{asset_base}/api/appliance/v2/appliances/{ha_id}/encryption-information",
                headers=headers,
            ) as enc_resp:
                if enc_resp.status != 200:
                    continue
                enc_doc = await enc_resp.json()
            tls_info = enc_doc.get("tls") if isinstance(enc_doc.get("tls"), Mapping) else {}
            aes_info = enc_doc.get("aes") if isinstance(enc_doc.get("aes"), Mapping) else {}
            key = str(tls_info.get("key") or aes_info.get("key") or "").strip()
            iv = str(aes_info.get("iv") or "").strip() if not tls_info.get("key") else ""
            if not key:
                continue
            feats = await _fetch_appliance_xml_features(session, asset_base, ha_id, headers)
            rec = _profile_record_from_json(
                {
                    "haId": ha_id,
                    "mac": app.get("mac") or "",
                    "brand": app.get("brand") or "Bosch",
                    "type": app.get("haType") or "Appliance",
                    "vib": app.get("vib") or "",
                    "connectionType": "TLS" if not iv else "AES",
                    "key": key,
                    **({"iv": iv} if iv else {}),
                },
                feats or None,
            )
            if rec is not None:
                out.append(rec)
        if not out:
            raise HomeConnectProtocolError("appliances found, but none returned TLS/AES local keys")
        return out
    finally:
        if owned:
            await session.close()
