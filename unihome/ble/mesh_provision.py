# ruff: noqa: E402, F401, F811, F821, F822
"""Xiaomi BLE Mesh 1.0/2.0 Secure GATT ``0xFE95`` Provisioner (``pb_type = 2``).

Implements Xiaomi's ``prov_mesh_secure`` (``auth_mode = 1, pb_type = 2``) handshake
over GATT ``0xFE95`` using either an ESPHome Bluetooth Proxy (`EspHomeProxyPool`) or
``bleak``, paired with a router ``miio_client`` loopback JSON-RPC channel
(``127.0.0.1:54322`` over SSH) for Xiaomi Cloud ``_sync.ble_mesh_*`` calls.

Protocol details match Xiaomi ``miio_bt`` binary behavior:
  * Base64 fields (``dev_mesh_pub``, ``dev_cert``, ``sign``, ``server_cert``,
    ``pub``) use URL-safe Base64 (``-``/``_``) while preserving ``=`` padding.
  * RDT ``0x03`` device payload splits into ``dev_info = [0:12].hex()``,
    ``manu_cert_id = [12:20][::-1].hex()``, and ``dev_mesh_pub = b64url([20:])``.
  * TLV ``0x04`` encodes each element/model entry as 8 bytes ``<HHHH``
    (``ele_num, model_hi16, model_lo16, app_key_index``).
  * TLV plaintext is encrypted with AES-128-CCM (``key=static_oob``,
    ``nonce=static_oob[:8]``, ``tag=4``).
  * ``_sync.ble_mesh_provision_done`` ``auth`` is ``sha256(static_oob)[:16].hex()``.

All cryptographic keys, certificates, and signatures stay strictly in RAM and
are scrubbed when provisioning completes or fails.
"""
from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part


import asyncio
import base64
import binascii
import contextlib
import hashlib
import inspect
import json
import logging
import re
import secrets
import struct
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from unihome.core.native import NativeKernelUnavailableError, get_native_core
from unihome.net.engine import finish_cleanup, kill_process
from unihome.transports.central_mips.ssh_bridge import (
    CentralSshConfig,
    _base_ssh_argv,
    _prepare_ssh_env,
    _remove_askpass,
    needs_legacy_rsa,
)

try:
    _mpc = get_native_core()
    _NATIVE_PROV_AUTH = getattr(_mpc, "compute_provision_auth", None)
    _NATIVE_PROV_DEVKEY = getattr(_mpc, "derive_provision_device_key", None)
    _NATIVE_PROV_ENC = getattr(_mpc, "encrypt_provision_data", None)
    _NATIVE_PROV_DEC = getattr(_mpc, "decrypt_provision_data", None)
except NativeKernelUnavailableError:
    _NATIVE_PROV_AUTH = None
    _NATIVE_PROV_DEVKEY = None
    _NATIVE_PROV_ENC = None
    _NATIVE_PROV_DEC = None
_load_split_part('_mesh_provision_part_1', globals())
_load_split_part('_mesh_provision_part_2', globals())
_load_split_part('_mesh_provision_part_3', globals())


async def async_provision_mesh_secure(
    *,
    session: Any,
    cloud_rpc: Any,
    mac: str,
    pdid: int,
    net_key: bytes,
    net_key_index: int = 0,
    iv_index: int = 0,
    default_app_key: bytes = b"",
    default_app_key_index: int = 0,
    connect_timeout: float | None = None,
    step_timeout: float = 15.0,
    total_timeout: float = 45.0,
) -> ProvisionResult:
    """Execute Xiaomi Mesh 1.0/2.0 Secure GATT ``0xFE95`` provisioning for one device."""
    norm_mac = _norm_mac(mac)
    if len(net_key) != 16:
        raise ValueError("net_key must be 16 bytes")
    if isinstance(pdid, bool) or int(pdid) <= 0:
        raise ValueError(f"invalid pdid: {pdid!r}")

    proxy_key = str(getattr(session, "proxy_key", "") or "")
    rdt = MibleRdtChannel(dmtu=18)
    ctrl_q: asyncio.Queue[bytes] = asyncio.Queue()
    auth_q: asyncio.Queue[bytes] = asyncio.Queue()

    did = ""
    device_confirmed = False
    dev_cert_buf = bytearray()
    dev_pub_buf = bytearray()
    server_cert_buf = bytearray()
    cloud_pub_buf = bytearray()
    cloud_sign_buf = bytearray()
    dev_sign_buf = bytearray()
    static_oob_buf = bytearray()
    dev_key_buf = bytearray()
    app_key_buf = bytearray()
    tlv_buf = bytearray()
    cipher_buf = bytearray()

    async def _run_protocol() -> ProvisionResult:
        nonlocal did, device_confirmed
        await session.connect(timeout=step_timeout if connect_timeout is None else connect_timeout)

        def _on_disc() -> None:
            ctrl_q.put_nowait(b"")
            auth_q.put_nowait(b"")

        sn_params = inspect.signature(session.start_notify).parameters
        if "on_disconnect" in sn_params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sn_params.values()
        ):
            await session.start_notify(ctrl_q.put_nowait, auth_q.put_nowait, on_disconnect=_on_disc)
        else:
            await session.start_notify(ctrl_q.put_nowait, auth_q.put_nowait)

        # 1. Start registration & receive device cert (0x01) + pubkey blob (0x03)
        _LOG.debug("Mesh prov tx control mac=%s stage=start_reg code=0x%08x", norm_mac, CTRL_START_REG)
        await session.write_control(_ST_U32.pack(CTRL_START_REG))
        while not dev_cert_buf or not dev_pub_buf:
            rtype, payload = await _recv_rdt_frame(session, rdt, auth_q, timeout=step_timeout)
            _LOG.debug("Mesh prov rx rdt mac=%s stage=wait_reg rtype=0x%02x len=%d", norm_mac, rtype, len(payload))
            if rtype == RDT_TYPE_DEV_CERT:
                dev_cert_buf[:] = payload
            elif rtype == RDT_TYPE_PUBKEY:
                dev_pub_buf[:] = payload

        # 2. Authenticate device against Xiaomi Cloud
        dev_info, manu_cert_id, dev_mesh_pub = split_dev_mesh_pub(bytes(dev_pub_buf))
        auth_res = await cloud_rpc.call(
            "_sync.ble_mesh_device_auth",
            {
                "pdid": int(pdid),
                "dev_mesh_pub": dev_mesh_pub,
                "dev_cert": b64url_encode(bytes(dev_cert_buf)),
                "manu_cert_id": manu_cert_id,
                "dev_info": dev_info,
                "oob": 0,
                "code": "",
            },
            timeout=step_timeout,
        )
        did = str(auth_res.get("did") or "").strip()
        server_cert_buf[:] = b64url_decode(str(auth_res.get("server_cert") or ""))
        cloud_pub_buf[:] = b64url_decode(str(auth_res.get("pub") or ""))
        cloud_sign_buf[:] = b64url_decode(str(auth_res.get("sign") or ""))
        if not did or not server_cert_buf or not cloud_pub_buf or not cloud_sign_buf:
            raise RuntimeError("incomplete _sync.ble_mesh_device_auth response")

        # 3. Relay cloud cert / pub / sign to peripheral & read device signature
        _LOG.debug("Mesh prov tx rdt mac=%s stage=server_auth rtype=0x%02x len=%d", norm_mac, RDT_TYPE_CLOUD_CERT, len(server_cert_buf))
        await _send_rdt_and_wait_ack(
            session, rdt, auth_q, RDT_TYPE_CLOUD_CERT, bytes(server_cert_buf), timeout=step_timeout
        )
        _LOG.debug("Mesh prov tx rdt mac=%s stage=server_auth rtype=0x%02x len=%d", norm_mac, RDT_TYPE_PUBKEY, len(cloud_pub_buf))
        await _send_rdt_and_wait_ack(
            session, rdt, auth_q, RDT_TYPE_PUBKEY, bytes(cloud_pub_buf), timeout=step_timeout
        )
        _LOG.debug("Mesh prov tx rdt mac=%s stage=server_auth rtype=0x%02x len=%d", norm_mac, RDT_TYPE_SERVER_SIGN, len(cloud_sign_buf))
        await _send_rdt_and_wait_ack(
            session, rdt, auth_q, RDT_TYPE_SERVER_SIGN, bytes(cloud_sign_buf), timeout=step_timeout
        )

        while not dev_sign_buf:
            rtype, payload = await _recv_rdt_frame(session, rdt, auth_q, timeout=step_timeout)
            _LOG.debug("Mesh prov rx rdt mac=%s stage=wait_dev_sign rtype=0x%02x len=%d", norm_mac, rtype, len(payload))
            if rtype in (RDT_TYPE_DEV_SIGN, RDT_TYPE_SERVER_SIGN):
                dev_sign_buf[:] = payload

        # 4. Bind device in cloud & retrieve static_oob, unicast address, appkey & model list
        bind_res = await cloud_rpc.call(
            "_sync.ble_mesh_device_bind",
            {
                "auth_only": False,
                "did": did,
                "token": "",
                "mac": norm_mac,
                "pdid": int(pdid),
                "sign": b64url_encode(bytes(dev_sign_buf)),
            },
            timeout=step_timeout,
        )
        static_oob_buf[:] = bytes.fromhex(str(bind_res.get("static_oob") or "").strip())
        if len(static_oob_buf) != 16:
            raise RuntimeError("invalid 16-byte static_oob from cloud device_bind")

        raw_addr = bind_res.get("address")
        if raw_addr is None:
            raw_addr = bind_res.get("pri_address")
        if isinstance(raw_addr, bool) or not isinstance(raw_addr, int) or not (1 <= raw_addr <= 0x7FFF):
            raise RuntimeError(f"invalid unicast address from cloud device_bind: {raw_addr!r}")

        ak, ak_idx, nk_idx = _resolve_bind_keys(
            bind_res,
            default_net_key_index=net_key_index,
            default_app_key=default_app_key,
            default_app_key_index=default_app_key_index,
        )
        app_key_buf[:] = ak

        elements = bind_res.get("elements")
        if not isinstance(elements, list) or not elements:
            q_res = await cloud_rpc.call("_sync.ble_mesh_query_model", {"pdid": int(pdid)}, timeout=step_timeout)
            elements = q_res.get("elements")
        ele_num = len(elements) if isinstance(elements, list) and 1 <= len(elements) <= 16 else 1
        model_bind_bytes = pack_model_bind_list(elements, app_key_index=ak_idx)
        if not model_bind_bytes:
            raise RuntimeError(f"empty model bind list for pdid={pdid}")

        dk_hex = str(bind_res.get("device_key") or "").strip()
        if len(dk_hex) == 32:
            dev_key_buf[:] = bytes.fromhex(dk_hex)
        if len(dev_key_buf) != 16:
            dev_key_buf[:] = derive_device_key(bytes(static_oob_buf))

        # 5. Send START_BIND and AES-CCM encrypted provisioning TLV over RDT 0x09
        tlv_buf[:] = compose_provision_tlv(
            device_key=bytes(dev_key_buf),
            net_key=net_key,
            net_key_index=nk_idx,
            flags=0,
            iv_index=iv_index,
            pri_address=raw_addr,
            app_key=bytes(app_key_buf),
            app_key_index=ak_idx,
            model_bind_bytes=model_bind_bytes,
        )
        cipher_buf[:] = encrypt_provision_data(bytes(static_oob_buf), bytes(tlv_buf))

        await session.write_control(_ST_U32.pack(CTRL_START_BIND))
        await _send_rdt_and_wait_ack(
            session, rdt, auth_q, RDT_TYPE_PROV_DATA, bytes(cipher_buf), timeout=step_timeout
        )

        # 6. Wait for Control Point PROV_SUCCESS (0x00000041)
        ctrl_deadline = time.monotonic() + min(10.0, step_timeout)
        while True:
            rem = max(0.1, ctrl_deadline - time.monotonic())
            pkt = await asyncio.wait_for(ctrl_q.get(), timeout=rem)
            if not pkt:
                raise RuntimeError("peripheral disconnected before CTRL_PROV_SUCCESS")
            if len(pkt) < 4:
                continue
            code = _ST_U32.unpack_from(pkt, 0)[0]
            _LOG.debug("Mesh prov rx control mac=%s stage=wait_result code=0x%08x", norm_mac, code)
            if code == CTRL_PROV_SUCCESS:
                device_confirmed = True
                break
            if code == CTRL_PROV_FAILED:
                raise RuntimeError("device reported CTRL_PROV_FAILED (0x00000042)")

        # 7. Notify Xiaomi Cloud provision_done (never send failure result once device_confirmed is True)
        cloud_done_ok = False
        cloud_done_err = ""
        dev_key_hex = bytes(dev_key_buf).hex()
        auth_hex = compute_provision_auth(bytes(static_oob_buf))
        try:
            await cloud_rpc.call(
                "_sync.ble_mesh_provision_done",
                {"result": 0, "did": did, "from": 1, "device_key": dev_key_hex, "auth": auth_hex},
                timeout=step_timeout,
            )
            cloud_done_ok = True
        except Exception as done_exc:
            cloud_done_err = f"provision_done_pending: {done_exc}"
            _LOG.warning(
                "Mesh prov device confirmed (%s) but cloud provision_done failed: %s",
                norm_mac,
                done_exc,
            )
        finally:
            dev_key_hex = ""
            auth_hex = ""

        return ProvisionResult(
            ok=True,
            did=did,
            mac=norm_mac,
            pdid=int(pdid),
            pri_address=raw_addr,
            ele_num=ele_num,
            proxy_key=proxy_key,
            device_confirmed=True,
            cloud_done_confirmed=cloud_done_ok,
            error=cloud_done_err,
        )

    try:
        return await asyncio.wait_for(_run_protocol(), timeout=total_timeout)
    except Exception as exc:
        if did and not device_confirmed:
            fail_dev_key = bytes(dev_key_buf) if len(dev_key_buf) == 16 else bytes(16)
            fail_oob = bytes(static_oob_buf) if len(static_oob_buf) == 16 else bytes(16)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    cloud_rpc.call(
                        "_sync.ble_mesh_provision_done",
                        {
                            "result": 1,
                            "did": did,
                            "from": 1,
                            "device_key": fail_dev_key.hex(),
                            "auth": compute_provision_auth(fail_oob),
                        },
                        timeout=5.0,
                    ),
                    timeout=5.0,
                )
        return ProvisionResult(
            ok=False,
            did=did,
            mac=norm_mac,
            pdid=int(pdid),
            proxy_key=proxy_key,
            device_confirmed=device_confirmed,
            cloud_done_confirmed=False,
            error=str(exc) or exc.__class__.__name__,
        )
    finally:
        rdt.reset()
        for buf in (
            dev_cert_buf,
            dev_pub_buf,
            server_cert_buf,
            cloud_pub_buf,
            cloud_sign_buf,
            dev_sign_buf,
            static_oob_buf,
            dev_key_buf,
            app_key_buf,
            tlv_buf,
            cipher_buf,
        ):
            _zero_bytearray(buf)
        with contextlib.suppress(Exception):
            await finish_cleanup(session.close(), grace=3.0)


def _sample_rssi(sample: Any) -> int | None:
    if isinstance(sample, (int, float)) and not isinstance(sample, bool):
        return int(round(sample))
    for attr in ("ema_rssi", "rssi_ewma", "rssi"):
        val = getattr(sample, attr, None)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return int(round(val))
    return None


def select_best_esphome_proxies(
    pool: Any,
    mac: str,
    *,
    did: str = "",
    ble_adapter: Any | None = None,
) -> list[tuple[str, int, int]]:
    """Return ``[(proxy_key, rssi, address_type), ...]`` sorted best-first with free slots."""
    clients = getattr(pool, "_clients", None)
    resolve = getattr(pool, "_resolve_device_rssi_map", None)
    if not isinstance(clients, Mapping):
        return []
    norm_mac = _norm_mac(mac)
    rssi_map: Mapping[str, Any] = {}
    if callable(resolve):
        rssi_map = resolve(target_did=str(did or ""), target_mac=norm_mac) or {}

    cands = getattr(pool, "_candidates", None)
    cand_atype = 0
    if isinstance(cands, Mapping):
        for cand in cands.values():
            if str(getattr(cand, "ble_mac", "") or "").upper() == norm_mac:
                cand_atype = int(getattr(cand, "address_type", 0) or 0)
                break

    eligible: list[tuple[int, int, str, int]] = []
    seen_keys: set[str] = set()
    for pkey, sample in rssi_map.items():
        cl = clients.get(pkey)
        if cl is None or not getattr(cl, "connected", False):
            continue
        free = int(getattr(cl, "connections_free", 0) or 0)
        if free <= 0:
            continue
        rssi_val = _sample_rssi(sample)
        if rssi_val is None:
            continue
        seen_keys.add(str(pkey))
        eligible.append((rssi_val, free, str(pkey), cand_atype))

    if not eligible:
        adapter = ble_adapter if ble_adapter is not None else getattr(pool, "adapter", None)
        obs_fn = getattr(adapter, "proxy_observations", None) if adapter is not None else None
        if callable(obs_fn):
            obs = obs_fn(norm_mac) or {}
            if isinstance(obs, Mapping):
                for pkey, cl in clients.items():
                    if str(pkey) in seen_keys or not getattr(cl, "connected", False):
                        continue
                    free = int(getattr(cl, "connections_free", 0) or 0)
                    if free <= 0:
                        continue
                    obs_entry = obs.get(pkey)
                    if obs_entry is None:
                        obs_entry = obs.get(f"esphome:{pkey}")
                    rssi_val = _sample_rssi(obs_entry)
                    if rssi_val is None:
                        continue
                    seen_keys.add(str(pkey))
                    eligible.append((rssi_val, free, str(pkey), cand_atype))

    # Fallback: include connected proxies even before RSSI affinity is recorded.
    if not eligible:
        for pkey, cl in clients.items():
            if str(pkey) in seen_keys or not getattr(cl, "connected", False):
                continue
            free = int(getattr(cl, "connections_free", 0) or 0)
            if free <= 0:
                continue
            eligible.append((-999, free, str(pkey), cand_atype))

    eligible.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [(pkey, rssi_val, atype) for rssi_val, _free, pkey, atype in eligible]


__all__ = [
    "BleakGattSession",
    "CTRL_PROV_FAILED",
    "CTRL_PROV_SUCCESS",
    "CTRL_START_BIND",
    "CTRL_START_REG",
    "EspHomeGattSession",
    "MI_CONTROL_UUID",
    "MI_SECURE_AUTH_UUID",
    "MI_SERVICE_UUID",
    "MibleRdtChannel",
    "ProvisionResult",
    "RDT_ACK",
    "RDT_ACK_BUSY",
    "RDT_ACK_CANCEL",
    "RDT_ACK_LOST",
    "RDT_ACK_READY",
    "RDT_ACK_SINGLE",
    "RDT_ACK_SUCCESS",
    "RDT_ACK_TIMEOUT",
    "RDT_CMD",
    "RDT_CMD_SINGLE",
    "RDT_TYPE_CLOUD_CERT",
    "RDT_TYPE_DEV_CERT",
    "RDT_TYPE_DEV_SIGN",
    "RDT_TYPE_PROV_DATA",
    "RDT_TYPE_PUBKEY",
    "RDT_TYPE_SERVER_SIGN",
    "RDT_TYPE_SIGN",
    "RouterMiioCloudRpc",
    "TLV_APP_KEY",
    "TLV_DEVICE_KEY",
    "TLV_MODEL_BIND",
    "TLV_NET_INFO",
    "async_provision_mesh_secure",
    "b64url_decode",
    "b64url_encode",
    "compose_provision_tlv",
    "compute_provision_auth",
    "decrypt_provision_data",
    "derive_device_key",
    "encrypt_provision_data",
    "pack_model_bind_list",
    "parse_provision_tlv",
    "rdt_encode_ack",
    "rdt_encode_cmd",
    "rdt_encode_seg",
    "select_best_esphome_proxies",
    "split_dev_mesh_pub",
]
