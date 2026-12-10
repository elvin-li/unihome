"""Async TCP 9999 (Kasa XOR) and HTTP KLAP v2 (Tapo) LAN client for TP-Link devices."""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable, Mapping
import contextlib
from dataclasses import dataclass
from typing import Any

import aiohttp

from unihome.net.engine import configure_tcp_socket, safe_close_writer
from unihome.platforms._lan_common import (
    format_http_base_url,
    make_lan_http_session,
    norm_mac_compact,
)

from . import protocol as P


@dataclass(slots=True)
class TpLinkConfig:
    """Connection and polling configuration for one TP-Link Kasa or Tapo LAN device."""

    host: str
    port: int = P.DEFAULT_PORT
    username: str = ""
    password: str = ""
    mac: str = ""
    device_id: str = ""
    model: str = ""
    name: str = ""
    protocol: str = ""
    timeout: float = 4.0
    poll_interval: float = 4.0
    confirm_window: float = 6.0


def _decode_nickname(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        decoded = base64.b64decode(text, validate=True).decode("utf-8")
        if decoded and decoded.isprintable():
            return decoded
    except Exception:
        pass
    return text


def _check_err_code(section: Mapping[str, Any], context: str) -> None:
    if "err_code" in section and int(section["err_code"]) != 0:
        msg = section.get("err_msg") or f"err_code={section['err_code']}"
        raise P.TpLinkProtocolError(f"TP-Link {context} failed: {msg}")
    if "error_code" in section and int(section["error_code"]) != 0:
        raise P.TpLinkProtocolError(f"TP-Link {context} failed: error_code={section['error_code']}")


class TpLinkLanClient:
    """Async local LAN client for TP-Link Kasa (XOR TCP 9999) and Tapo (KLAP v2 HTTP)."""

    __slots__ = (
        "_base",
        "_klap_lock",
        "_klap_session",
        "_open_connection",
        "_owns_session",
        "_session",
        "_supports_emeter",
        "cfg",
        "device_id",
        "mac",
        "model",
        "name",
        "sysinfo",
    )

    def __init__(
        self,
        cfg: TpLinkConfig,
        *,
        open_connection: Callable[..., Any] | None = None,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self.cfg = cfg
        self._open_connection = open_connection or asyncio.open_connection
        self._session = session
        self._owns_session = session is None
        self._base = format_http_base_url(cfg.host, cfg.port)
        self._klap_session: P.KlapSession | None = None
        self._klap_lock = asyncio.Lock()
        self._supports_emeter: bool | None = None
        self.sysinfo: dict[str, Any] = {}
        self.mac = norm_mac_compact(cfg.mac) if cfg.mac else ""
        self.device_id = cfg.device_id
        self.model = cfg.model
        self.name = cfg.name

    @property
    def protocol(self) -> str:
        proto = self.cfg.protocol.strip().lower()
        if proto in ("klap", "tapo"):
            return "klap"
        if proto in ("kasa", "xor"):
            return "kasa"
        if self.cfg.port == P.KLAP_PORT and (self.cfg.username or self.cfg.password):
            return "klap"
        return "kasa"

    def _base_url(self) -> str:
        return self._base

    def _is_bulb(self) -> bool:
        return P.is_bulb_sysinfo(self.sysinfo, model_hint=self.model or self.cfg.model)

    async def _send_kasa_frame(self, frame: bytes) -> dict[str, Any]:
        reader, writer = await asyncio.wait_for(
            self._open_connection(self.cfg.host, self.cfg.port),
            timeout=self.cfg.timeout,
        )
        try:
            if hasattr(writer, "get_extra_info"):
                configure_tcp_socket(writer)
            writer.write(frame)
            await asyncio.wait_for(writer.drain(), timeout=self.cfg.timeout)
            raw = await asyncio.wait_for(
                P.read_tcp_frame(reader),
                timeout=self.cfg.timeout,
            )
        finally:
            await safe_close_writer(writer, timeout=0.5)
        return P.decode_json_response(raw)

    async def _send_kasa(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return await self._send_kasa_frame(P.pack_tcp_frame(P.encode_json_command(payload)))

    async def _klap_handshake(self, session: aiohttp.ClientSession) -> P.KlapSession:
        auth_hash = P.klap_auth_hash(self.cfg.username, self.cfg.password)
        klap = P.KlapSession(auth_hash=auth_hash)
        base = self._base_url()

        async with session.post(
            f"{base}/app/handshake1",
            data=klap.handshake1_payload(),
        ) as resp1:
            if resp1.status in (401, 403):
                raise P.TpLinkAuthError(f"KLAP handshake1 rejected with HTTP {resp1.status}")
            if resp1.status != 200:
                raise P.TpLinkProtocolError(f"KLAP handshake1 HTTP {resp1.status}")
            body1 = await resp1.read()
            cookie_val = ""
            if "TP_SESSIONID" in resp1.cookies:
                cookie_val = resp1.cookies["TP_SESSIONID"].value
            hs2_body = klap.verify_handshake1(body1, session_id=cookie_val)

        cookies = {"TP_SESSIONID": klap.session_id} if klap.session_id else None
        async with session.post(
            f"{base}/app/handshake2",
            data=hs2_body,
            cookies=cookies,
        ) as resp2:
            if resp2.status in (401, 403):
                raise P.TpLinkAuthError("KLAP handshake2 rejected (check username/password)")
            if resp2.status != 200:
                raise P.TpLinkProtocolError(f"KLAP handshake2 HTTP {resp2.status}")
        self._klap_session = klap
        return klap

    async def _send_klap_once(
        self,
        session: aiohttp.ClientSession,
        payload: Mapping[str, Any],
    ) -> tuple[int, bytes, int, P.KlapSession]:
        klap = self._klap_session
        if klap is None:
            klap = await self._klap_handshake(session)
        enc_body, seq = klap.encrypt(P.encode_json_command(payload))
        cookies = {"TP_SESSIONID": klap.session_id} if klap.session_id else None
        async with session.post(
            f"{self._base_url()}/app/request",
            params={"seq": str(seq)},
            data=enc_body,
            cookies=cookies,
        ) as resp:
            raw = await resp.read()
            return resp.status, raw, seq, klap

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = make_lan_http_session(timeout=self.cfg.timeout)
            self._owns_session = True
        return self._session

    async def close(self) -> None:
        """Close owned HTTP session if created for Tapo KLAP requests."""
        if self._owns_session and self._session is not None and not self._session.closed:
            await self._session.close()
        if self._owns_session:
            self._session = None

    async def _send_klap(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        session = self._get_session()
        async with self._klap_lock:
            status, raw, seq, klap = await self._send_klap_once(session, payload)
            if status in (401, 403):
                self._klap_session = None
                status, raw, seq, klap = await self._send_klap_once(session, payload)
            if status in (401, 403):
                raise P.TpLinkAuthError(f"KLAP request rejected with HTTP {status}")
            if status != 200:
                raise P.TpLinkProtocolError(f"KLAP request HTTP {status}")
            plain = klap.decrypt(raw, seq=seq)
            decoded = P.decode_json_response(plain)
            _check_err_code(decoded, "klap")
            return decoded

    async def send_command(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Send one JSON command over Kasa XOR TCP or Tapo KLAP v2 HTTP."""
        if self.protocol == "klap":
            return await self._send_klap(payload)
        return await self._send_kasa(payload)

    def _update_identity(self, info: Mapping[str, Any]) -> None:
        raw_mac = info.get("mac") or info.get("mic_mac") or info.get("ethernet_mac")
        if raw_mac:
            self.mac = norm_mac_compact(raw_mac)
        dev_id = info.get("deviceId") or info.get("device_id")
        if dev_id:
            self.device_id = str(dev_id).strip()
        model = info.get("model")
        if model:
            self.model = str(model).strip()
        alias = info.get("alias") or info.get("dev_name")
        if alias:
            self.name = str(alias).strip()
        elif "nickname" in info:
            nick = _decode_nickname(info.get("nickname"))
            if nick:
                self.name = nick

    async def _query_kasa_status(self) -> dict[str, Any]:
        resp = await self._send_kasa_frame(P.GET_SYSINFO_FRAME)
        sys_sec = resp.get("system")
        sysinfo = sys_sec.get("get_sysinfo") if isinstance(sys_sec, Mapping) else None
        if not isinstance(sysinfo, Mapping):
            raise P.TpLinkProtocolError("missing system.get_sysinfo in Kasa response")
        _check_err_code(sysinfo, "get_sysinfo")
        sysinfo_dict = sysinfo if isinstance(sysinfo, dict) else dict(sysinfo)
        self.sysinfo = sysinfo_dict
        self._update_identity(sysinfo_dict)

        is_bulb = P.is_bulb_sysinfo(sysinfo_dict, model_hint=self.cfg.model)
        feature = str(sysinfo_dict.get("feature") or "").upper()
        has_emeter = "ENE" in feature

        light_state: dict[str, Any] = {}
        emeter: dict[str, Any] = {}

        if is_bulb:
            raw_ls = sysinfo_dict.get("light_state")
            if isinstance(raw_ls, Mapping):
                light_state = raw_ls if isinstance(raw_ls, dict) else dict(raw_ls)
            else:
                with contextlib.suppress(P.TpLinkProtocolError, OSError, TimeoutError):
                    ls_resp = await self._send_kasa_frame(P.GET_LIGHT_STATE_FRAME)
                    ls_sec = ls_resp.get("smartlife.iot.smartbulb.lightingservice", {})
                    if isinstance(ls_sec, Mapping) and isinstance(ls_sec.get("get_light_state"), Mapping):
                        gt = ls_sec["get_light_state"]
                        if gt.get("err_code", 0) == 0:
                            light_state = gt if isinstance(gt, dict) else dict(gt)
        elif has_emeter:
            with contextlib.suppress(P.TpLinkProtocolError, OSError, TimeoutError):
                em_resp = await self._send_kasa_frame(P.GET_EMETER_FRAME)
                em_sec = em_resp.get("emeter")
                if isinstance(em_sec, Mapping) and isinstance(em_sec.get("get_realtime"), Mapping):
                    rt = em_sec["get_realtime"]
                    if rt.get("err_code", 0) == 0:
                        emeter = rt if isinstance(rt, dict) else dict(rt)

        return {
            "protocol": "kasa",
            "is_bulb": is_bulb,
            "has_emeter": has_emeter or bool(emeter),
            "sysinfo": sysinfo_dict,
            "emeter": emeter,
            "light_state": light_state,
        }

    async def _query_klap_status(self) -> dict[str, Any]:
        resp = await self._send_klap({"method": "get_device_info"})
        info = resp.get("result")
        if not isinstance(info, Mapping):
            raise P.TpLinkProtocolError("missing result in Tapo get_device_info response")
        info_dict = info if isinstance(info, dict) else dict(info)
        self.sysinfo = info_dict
        self._update_identity(info_dict)

        is_bulb = P.is_bulb_sysinfo(info_dict, model_hint=self.cfg.model)
        emeter: dict[str, Any] = {}
        if not is_bulb and self._supports_emeter is not False:
            try:
                em_resp = await self._send_klap({"method": "get_energy_usage"})
            except P.TpLinkAuthError:
                pass
            except P.TpLinkProtocolError:
                self._supports_emeter = False
            except (OSError, TimeoutError, aiohttp.ClientError):
                pass
            else:
                res = em_resp.get("result")
                if isinstance(res, Mapping):
                    self._supports_emeter = True
                    emeter = res if isinstance(res, dict) else dict(res)
                else:
                    self._supports_emeter = False

        return {
            "protocol": "klap",
            "is_bulb": is_bulb,
            "has_emeter": bool(emeter),
            "sysinfo": info_dict,
            "emeter": emeter,
            "light_state": info_dict if is_bulb else {},
        }

    async def query_status(self) -> dict[str, Any]:
        """Fetch sysinfo/device info plus emeter or light state when supported."""
        if self.protocol == "klap":
            return await self._query_klap_status()
        return await self._query_kasa_status()

    async def set_relay_state(self, on: bool) -> dict[str, Any]:
        """Switch a plug relay (or bulb power when targeted at a bulb) on or off."""
        if self._is_bulb():
            return await self.set_light_state(on=on)
        if self.protocol == "klap":
            return await self._send_klap({"method": "set_device_info", "params": {"device_on": bool(on)}})
        resp = await self._send_kasa({"system": {"set_relay_state": {"state": 1 if on else 0}}})
        sys_sec = resp.get("system")
        if isinstance(sys_sec, Mapping) and isinstance(sys_sec.get("set_relay_state"), Mapping):
            _check_err_code(sys_sec["set_relay_state"], "set_relay_state")
        return resp

    async def set_brightness(self, brightness: int) -> dict[str, Any]:
        """Set smart bulb brightness (1..100; 0 turns the bulb off)."""
        return await self.set_light_state(brightness=brightness)

    async def set_light_state(
        self,
        *,
        on: bool | None = None,
        brightness: int | None = None,
        color_temp: int | None = None,
        hue: int | None = None,
        saturation: int | None = None,
        transition_period: int | None = None,
    ) -> dict[str, Any]:
        """Update one or more smart bulb light parameters."""
        params: dict[str, Any] = {}
        if on is not None:
            params["on_off"] = 1 if on else 0
        if brightness is not None:
            level = int(brightness)
            if level <= 0:
                params.setdefault("on_off", 0)
            else:
                params["brightness"] = max(1, min(100, level))
        if color_temp is not None:
            ct = int(color_temp)
            params["color_temp"] = 0 if ct <= 0 else max(2500, min(9000, ct))
        if hue is not None:
            params["hue"] = int(hue) % 360
        if saturation is not None:
            params["saturation"] = max(0, min(100, int(saturation)))
        if (hue is not None or saturation is not None) and "color_temp" not in params:
            params["color_temp"] = 0
        if transition_period is not None:
            params["transition_period"] = max(0, int(transition_period))

        if not params:
            raise ValueError("at least one light state field must be provided")

        if self.protocol == "klap":
            klap_params: dict[str, Any] = {}
            if "on_off" in params:
                klap_params["device_on"] = bool(params["on_off"])
            for k in ("brightness", "color_temp", "hue", "saturation"):
                if k in params:
                    klap_params[k] = params[k]
            return await self._send_klap({"method": "set_device_info", "params": klap_params})

        resp = await self._send_kasa(
            {"smartlife.iot.smartbulb.lightingservice": {"transition_light_state": params}}
        )
        ls_sec = resp.get("smartlife.iot.smartbulb.lightingservice")
        if isinstance(ls_sec, Mapping) and isinstance(ls_sec.get("transition_light_state"), Mapping):
            _check_err_code(ls_sec["transition_light_state"], "transition_light_state")
        return resp


async def probe_tplink_lan(
    host: str,
    port: int = P.DEFAULT_PORT,
    username: str = "",
    password: str = "",
    timeout: float = 3.0,
    *,
    protocol: str = "",
    open_connection: Callable[..., Any] | None = None,
    session: aiohttp.ClientSession | None = None,
) -> dict[str, Any]:
    """Probe a TP-Link Kasa/Tapo LAN device and return normalized metadata."""
    cfg = TpLinkConfig(
        host=host,
        port=port,
        username=username,
        password=password,
        protocol=protocol,
        timeout=timeout,
    )
    client = TpLinkLanClient(cfg, open_connection=open_connection, session=session)
    try:
        status = await client.query_status()
    except Exception as exc:
        return {
            "reachable": False,
            "host": host,
            "port": port,
            "error": str(exc),
        }
    finally:
        with contextlib.suppress(Exception):
            await client.close()

    return {
        "reachable": True,
        "host": host,
        "port": port,
        "protocol": client.protocol,
        "mac": norm_mac_compact(client.mac),
        "device_id": client.device_id,
        "model": client.model,
        "name": client.name,
        "device_type": "bulb" if status.get("is_bulb") else "plug",
        "has_emeter": bool(status.get("has_emeter")),
        "status": status,
    }
