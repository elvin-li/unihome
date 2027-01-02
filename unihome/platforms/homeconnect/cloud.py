"""One-time SingleKey ID OAuth2 PKCE flow to download local Home Connect keys & XML profiles."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import aiohttp

from unihome.net.engine import read_bounded_response

from .protocol import (
    MAX_PROFILE_UPLOAD_BYTES,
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


async def _read_json_mapping(resp: aiohttp.ClientResponse, label: str) -> Mapping[str, Any]:
    try:
        doc = await resp.json(content_type=None)
    except (aiohttp.ContentTypeError, json.JSONDecodeError, ValueError, TypeError) as exc:
        raise HomeConnectProtocolError(f"{label} returned invalid JSON: {exc}") from exc
    if not isinstance(doc, Mapping):
        raise HomeConnectProtocolError(f"{label} returned non-object JSON")
    return doc


async def _fetch_appliance_xml_features(
    session: aiohttp.ClientSession,
    asset_base: str,
    ha_id: str,
    headers: Mapping[str, str],
    *,
    timeout: aiohttp.ClientTimeout | None = None,
) -> dict[str, Any]:
    """Fetch per-appliance IDDF XML archive and return parsed feature table (or ``{}``)."""
    url = f"{asset_base}/api/iddf/v1/iddf/{quote(ha_id, safe='')}"
    try:
        async with session.get(url, headers=headers, timeout=timeout) as resp:
            if resp.status != 200:
                return {}
            zip_bytes = await read_bounded_response(resp, MAX_PROFILE_UPLOAD_BYTES)
    except Exception:
        return {}
    if not zip_bytes or len(zip_bytes) > MAX_PROFILE_UPLOAD_BYTES:
        return {}
    def _extract_features_sync(payload: bytes) -> dict[str, Any]:
        import io
        import zipfile
        from .protocol import parse_feature_and_description_xml

        max_total = MAX_PROFILE_UPLOAD_BYTES * 4
        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            actual_total = 0
            fxml = ""
            dxml = ""
            for info in zf.infolist():
                name = info.filename
                if not name.endswith(("_FeatureMapping.xml", "_DeviceDescription.xml")):
                    continue
                remaining = max_total - actual_total
                if remaining < 0:
                    return {}
                with zf.open(info, "r") as member:
                    raw = member.read(remaining + 1)
                actual_total += len(raw)
                if actual_total > max_total:
                    return {}
                if name.endswith("_FeatureMapping.xml"):
                    fxml = raw.decode("utf-8", errors="replace")
                elif name.endswith("_DeviceDescription.xml"):
                    dxml = raw.decode("utf-8", errors="replace")
        if fxml and dxml:
            return parse_feature_and_description_xml(fxml, dxml).get("features", {})
        return {}

    try:
        if len(zip_bytes) >= 8192:
            return await asyncio.to_thread(_extract_features_sync, zip_bytes)
        return _extract_features_sync(zip_bytes)
    except Exception:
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
    req_timeout = aiohttp.ClientTimeout(total=max(0.5, float(timeout)))
    owned = session is None
    if session is None:
        session = aiohttp.ClientSession(timeout=req_timeout)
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
            timeout=req_timeout,
        ) as resp:
            if resp.status in (400, 401, 403):
                raise HomeConnectAuthError(f"OAuth token exchange rejected (HTTP {resp.status})")
            if resp.status != 200:
                raise HomeConnectProtocolError(f"OAuth token exchange HTTP {resp.status}")
            tok = await _read_json_mapping(resp, "OAuth token exchange")

        access_token = str(tok.get("access_token") or "").strip()
        if not access_token:
            raise HomeConnectAuthError("token response missing access_token")
        hc_id = decode_jwt_sub(access_token)
        headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}

        async with session.get(
            f"{asset_base}/api/account/v2/accounts/{quote(hc_id, safe='')}/paired-appliances",
            headers=headers,
            timeout=req_timeout,
        ) as resp:
            if resp.status == 401:
                raise HomeConnectAuthError(f"Wrong Home Connect region ({reg})")
            if resp.status != 200:
                raise HomeConnectProtocolError(f"paired-appliances HTTP {resp.status}")
            app_doc = await _read_json_mapping(resp, "paired-appliances")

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
                f"{asset_base}/api/appliance/v2/appliances/{quote(ha_id, safe='')}/encryption-information",
                headers=headers,
                timeout=req_timeout,
            ) as enc_resp:
                if enc_resp.status != 200:
                    continue
                enc_doc = await _read_json_mapping(enc_resp, "encryption-information")
            tls_raw = enc_doc.get("tls")
            aes_raw = enc_doc.get("aes")
            tls_info: Mapping[str, Any] = tls_raw if isinstance(tls_raw, Mapping) else {}
            aes_info: Mapping[str, Any] = aes_raw if isinstance(aes_raw, Mapping) else {}
            key = str(tls_info.get("key") or aes_info.get("key") or "").strip()
            iv = str(aes_info.get("iv") or "").strip() if not tls_info.get("key") else ""
            if not key:
                continue
            feats = await _fetch_appliance_xml_features(
                session, asset_base, ha_id, headers, timeout=req_timeout
            )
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
