# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'uss' == '__init__' else _il.import_module('.uss', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

def decode_ac_status(
    blob: bytes,
    _parts: tuple[int, bytes, bytes] | None = None,
) -> dict[str, Any] | None:
    """Decode a decrypted CAE/EPP ``6D01`` blob for Haier AC models with 4-way swing."""
    if _parts is None:
        return get_native_core().haier_decode_ac_status(blob)
    parts = _parts
    if parts is None:
        return None
    frame_type, cmd, data = parts
    if frame_type == EPP_FRAME_TYPE_REFUSED or cmd == EPP_RPT_ALARM:
        return None
    if cmd != EPP_RPT_STATUS or len(data) < 12:
        return None

    tgt_temp = float(data[1] + 16)
    mode_name = _AC_MODE_EPP_TO_NAME.get(data[2], "auto")
    fan_name = _AC_FAN_EPP_TO_NAME.get(data[3], "auto")
    swing_bits = data[4]
    vert = bool(swing_bits & 0x01)
    horiz = bool(swing_bits & 0x02)
    power = bool(data[5] & 0x01)
    cur_temp = float(data[21] if len(data) >= 22 else data[11])
    return {
        "power": power,
        "mode": mode_name,
        "target_temp": tgt_temp,
        "current_temp": cur_temp,
        "fan_speed": fan_name,
        "vertical_swing": vert,
        "horizontal_swing": horiz,
        "swing": unify_ac_swing(vert, horiz),
    }
def _clamp_target_temp(value: Any, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HaierProtocolError(f"invalid target_temp value: {value!r}")
    return max(lo, min(hi, round(float(value))))
_LHPA200_MODE_EPP: dict[str, int] = {
    "eco": 0,
    "smart": 1,
    "fast_heat": 2,
    "vacation": 3,
}
def _epp_ctrl_u16(cmd: bytes, val: int) -> bytes:
    return build_epp_frame(EPP_FRAME_TYPE_CTRL, cmd, _U16_BE.pack(val))
def encode_lhpa200_command(attr: str, value: Any) -> bytes:
    """Build an outbound EPP ``5Dxx`` control frame for writable ``LHPA200-1.0HU1`` attributes via Rust."""
    try:
        return get_native_core().haier_encode_lhpa200_command(str(attr), value)
    except NotImplementedError as exc:
        raise NotSupported(str(exc)) from exc
    except ValueError as exc:
        raise HaierProtocolError(str(exc)) from exc
def encode_ac_command(attr: str, value: Any) -> bytes:
    """Build an outbound EPP ``5Dxx`` control frame for Haier AC models via Rust."""
    try:
        return get_native_core().haier_encode_ac_command(str(attr), value)
    except NotImplementedError as exc:
        raise NotSupported(str(exc)) from exc
    except ValueError as exc:
        raise HaierProtocolError(str(exc)) from exc
def _decode_status_for_target(
    blob: bytes,
    *,
    model: str = "",
    category: str = "",
    _parts: tuple[int, bytes, bytes] | None = None,
) -> dict[str, Any] | None:
    if _is_ac_target(model, category):
        return decode_ac_status(blob, _parts=_parts)
    if _is_lhpa200_target(model, category):
        return decode_lhpa200_status(blob, _parts=_parts)
    return None
def _encode_command_for_target(
    attr: str,
    value: Any,
    *,
    model: str = "",
    category: str = "",
) -> bytes:
    if _is_ac_target(model, category):
        return encode_ac_command(attr, value)
    if _is_lhpa200_target(model, category):
        return encode_lhpa200_command(attr, value)
    raise NotSupported(f"haier uSS attribute not writable: {attr}")
def _drain_uss_frames(buf: bytearray, *, stop_type: int | None = None) -> list[UssMessage]:
    out: list[UssMessage] = []
    if not buf:
        return out
    pos = 0
    mv = memoryview(buf)
    try:
        while pos < len(mv):
            sub = mv[pos:]
            try:
                msg, consumed = decode_uss(sub)
            except HaierProtocolError as err:
                if "incomplete" in str(err):
                    break
                raise
            finally:
                sub.release()
            pos += consumed
            out.append(msg)
            if stop_type is not None and msg.info_type == stop_type:
                break
    finally:
        mv.release()
        if pos:
            del buf[:pos]
    return out
async def _read_uss_until(
    reader: asyncio.StreamReader,
    buf: bytearray,
    timeout: float,
    *,
    expect_type: int,
) -> UssMessage:
    deadline = time.monotonic() + max(0.1, float(timeout))
    while True:
        for msg in _drain_uss_frames(buf, stop_type=expect_type):
            if msg.info_type == expect_type:
                return msg
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError(f"timed out waiting for uSS info_type={expect_type}")
        chunk = await asyncio.wait_for(reader.read(4096), timeout=rem)
        if not chunk:
            raise HaierProtocolError(f"peer closed before uSS info_type={expect_type}")
        buf.extend(chunk)
        if len(buf) > _MAX_USS_BUF:
            raise HaierProtocolError("uSS receive buffer exceeded limit")
async def _perform_uss_handshake(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    buf: bytearray,
    device_id: str,
    local_key: str,
    timeout: float,
    *,
    expected_version: int | None = None,
) -> tuple[int, int, int, int]:
    """Run uSS v2 HELLO / HELLO_DONE handshake, returning ``(session, speak, biz_sn, kv)``."""
    writer.write(hello_frame(device_id, sn=1))
    await asyncio.wait_for(writer.drain(), timeout=timeout)

    resp = await _read_uss_until(reader, buf, timeout, expect_type=INFO_HELLO_RESP)
    session, kv = parse_hello_resp(resp, expected_version=expected_version)
    speak = resp.type_byte or TYPE_BYTE_V2

    writer.write(encode_uss(INFO_HELLO_DONE, 2, b"", type_byte=speak, session=session))
    await asyncio.wait_for(writer.drain(), timeout=timeout)

    done = await _read_uss_until(reader, buf, timeout, expect_type=INFO_HELLO_DONE_RESP)
    _, done_body = biz_decrypt(done.payload, local_key)
    if len(done_body) < 4:
        raise HaierProtocolError("uSS HELLO_DONE_RESP missing session sequence base")
    (biz_sn,) = _U32_BE.unpack_from(done_body, 0)
    return session, speak, biz_sn, kv
async def _uss_session(
    host: str,
    device_id: str,
    local_key: str,
    *,
    port: int = USS_PORT,
    timeout: float = 4.0,
    expected_version: int | None = None,
    outbound_epp: bytes | None = None,
    op_counter: int = 1,
    raise_on_refusal: bool = False,
    model: str = "",
    category: str = "",
) -> tuple[dict[str, Any], int]:
    resolved_did = norm_mac_compact(device_id)
    if not resolved_did:
        uinfo = await async_udiscovery_query(host, timeout=min(float(timeout), 2.0))
        if uinfo is not None and uinfo.device_id:
            resolved_did = norm_mac_compact(uinfo.device_id)
    if not resolved_did:
        raise HaierProtocolError("haier uSS requires mac/device_id (UDISCOVERY returned none)")
    if not local_key or not local_key.strip():
        raise HaierProtocolError("haier uSS requires localKey")

    async with _endpoint_lock(host, port):
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
        except Exception as err:
            _reraise_redacted(err, host)
        configure_tcp_socket(writer)
        buf = bytearray()
        try:
            session, speak, biz_sn, kv = await _perform_uss_handshake(
                reader,
                writer,
                buf,
                resolved_did,
                local_key,
                timeout,
                expected_version=expected_version,
            )

            if outbound_epp is not None:
                cae = build_cae_op_request(outbound_epp, resolved_did, counter=op_counter)
                ct = biz_encrypt(biz_sn, cae, local_key)
                writer.write(
                    encode_uss(INFO_BIZ, 0, ct, type_byte=speak, flag=FLAG_BIZ_ENCRYPTED, session=session)
                )
                await asyncio.wait_for(writer.drain(), timeout=timeout)

            cached_attrs: dict[str, Any] | None = None
            live_attrs: dict[str, Any] | None = None
            refused = False
            auto_queried = outbound_epp is not None
            deadline = time.monotonic() + max(0.2, float(timeout))
            passive_wait_until = min(deadline, time.monotonic() + 0.5)

            while True:
                for msg in _drain_uss_frames(buf):
                    if len(msg.payload) < 48:
                        continue
                    _, body = biz_decrypt(msg.payload, local_key)
                    parts = _epp_frame_parts(body)
                    if parts is not None and parts[0] == EPP_FRAME_TYPE_REFUSED:
                        refused = True
                        continue
                    decoded = _decode_status_for_target(
                        body, model=model, category=category, _parts=parts
                    )
                    if decoded is not None:
                        ft = parts[0] if parts is not None else 0
                        if ft == 0x02 or (ft != 0x06 and cached_attrs is not None):
                            live_attrs = decoded
                        elif cached_attrs is None:
                            cached_attrs = decoded

                if live_attrs is not None or (not auto_queried and cached_attrs is not None):
                    break
                now = time.monotonic()
                rem = deadline - now
                if rem <= 0:
                    break
                if not auto_queried and now >= passive_wait_until:
                    cae = build_cae_op_request(
                        _EPP_GET_ALL_FRAME,
                        resolved_did,
                        counter=op_counter,
                    )
                    ct = biz_encrypt(biz_sn, cae, local_key)
                    writer.write(
                        encode_uss(
                            INFO_BIZ, 0, ct, type_byte=speak, flag=FLAG_BIZ_ENCRYPTED, session=session
                        )
                    )
                    await asyncio.wait_for(writer.drain(), timeout=rem)
                    auto_queried = True
                    continue
                wait_s = rem if auto_queried else max(0.02, passive_wait_until - now)
                try:
                    chunk = await asyncio.wait_for(reader.read(4096), timeout=wait_s)
                except TimeoutError:
                    if not auto_queried:
                        continue
                    break
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > _MAX_USS_BUF:
                    break

            best = live_attrs if live_attrs is not None else cached_attrs
            if raise_on_refusal and refused and live_attrs is None:
                raise HaierProtocolError("haier appliance refused outbound command")
            if best is None:
                if outbound_epp is not None:
                    return {}, kv
                raise HaierProtocolError("no decodable uSS 6D01 status frame received")
            return best, kv
        except Exception as err:
            _reraise_redacted(err, host)
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
async def uss_read_status(
    host: str,
    device_id: str,
    local_key: str,
    *,
    port: int = USS_PORT,
    timeout: float = 4.0,
    expected_version: int | None = None,
    active_query: bool = False,
    model: str = "",
    category: str = "",
) -> tuple[dict[str, Any], int]:
    """Read live appliance attributes over Haier uSS v2 TCP 56800."""
    epp = _EPP_GET_ALL_FRAME if active_query else None
    return await _uss_session(
        host,
        device_id,
        local_key,
        port=port,
        timeout=timeout,
        expected_version=expected_version,
        outbound_epp=epp,
        model=model,
        category=category,
    )
async def uss_set_property(
    host: str,
    device_id: str,
    local_key: str,
    attr: str,
    value: Any,
    *,
    port: int = USS_PORT,
    timeout: float = 4.0,
    expected_version: int | None = None,
    model: str = "",
    category: str = "",
) -> tuple[dict[str, Any], int]:
    """Send an EPP control command over Haier uSS v2 and return updated state and key version."""
    epp = _encode_command_for_target(attr, value, model=model, category=category)
    try:
        attrs, kv = await _uss_session(
            host,
            device_id,
            local_key,
            port=port,
            timeout=timeout,
            expected_version=expected_version,
            outbound_epp=epp,
            raise_on_refusal=True,
            model=model,
            category=category,
        )
    except Exception as err:
        _reraise_redacted(err, host)
    if not attrs:
        attrs = {attr: value}
    return attrs, kv
def _is_transient_peer_drop(err: Exception | None) -> bool:
    if err is None:
        return False
    if isinstance(err, (ConnectionResetError, BrokenPipeError, EOFError, TimeoutError)):
        return True
    if isinstance(err, LocalKeyRotatedError):
        return False
    return "peer closed connection" in str(err).lower()
