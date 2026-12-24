#![allow(unused_imports)]
use super::*;


#[pyfunction]
pub fn haier_biz_decrypt<'py>(
    py: Python<'py>,
    ciphertext: BytesLike,
    local_key: &str,
) -> PyResult<(u32, Bound<'py, PyBytes>)> {
    let (sn, body) = maybe_allow_threads!(py, ciphertext.len(), haier::biz_decrypt(&ciphertext, local_key))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok((sn, PyBytes::new_bound(py, &body)))
}

#[pyfunction]
pub fn aqara_lan_key(password: BytesLike, token: BytesLike) -> PyResult<String> {
    aqara::lan_key(&password, &token).map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
pub fn tplink_xor_encrypt<'py>(py: Python<'py>, plain: BytesLike) -> Bound<'py, PyBytes> {
    let out = maybe_allow_threads!(py, plain.len(), tplink::xor_encrypt(&plain));
    PyBytes::new_bound(py, &out)
}

#[pyfunction]
pub fn tplink_xor_decrypt<'py>(py: Python<'py>, cipher: BytesLike) -> Bound<'py, PyBytes> {
    let out = maybe_allow_threads!(py, cipher.len(), tplink::xor_decrypt(&cipher));
    PyBytes::new_bound(py, &out)
}

#[pyfunction]
pub fn tplink_pack_tcp_frame<'py>(py: Python<'py>, plain: BytesLike) -> Bound<'py, PyBytes> {
    let out = maybe_allow_threads!(py, plain.len(), tplink::pack_tcp_frame(&plain));
    PyBytes::new_bound(py, &out)
}

#[pyfunction]
pub fn tplink_klap_auth_hash<'py>(py: Python<'py>, username: &str, password: &str) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &tplink::klap_auth_hash(username, password))
}

#[pyfunction]
#[pyo3(signature = (timeout_ms = 1500, target_host = None))]
pub fn upnp_igd_discover(
    py: Python<'_>,
    timeout_ms: u64,
    target_host: Option<&str>,
) -> PyResult<Vec<String>> {
    py.allow_threads(|| rust_discover_igd_ssdp(timeout_ms, target_host))
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))
}

#[pyfunction]
#[pyo3(signature = (location_url, timeout_ms = 3000))]
pub fn upnp_igd_fetch_description<'py>(
    py: Python<'py>,
    location_url: &str,
    timeout_ms: u64,
) -> PyResult<Bound<'py, PyDict>> {
    let desc = py
        .allow_threads(|| rust_fetch_igd_description(location_url, timeout_ms))
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "friendly_name", desc.friendly_name);
    dict_set!(py, d, "manufacturer", desc.manufacturer);
    dict_set!(py, d, "model_name", desc.model_name);
    dict_set!(py, d, "udn", desc.udn);
    dict_set!(py, d, "wan_conn_service_type", desc.wan_conn_service_type);
    dict_set!(py, d, "wan_conn_control_url", desc.wan_conn_control_url);
    dict_set!(py, d, "wan_cfg_control_url", desc.wan_cfg_control_url);
    Ok(d)
}

#[pyfunction]
#[pyo3(signature = (wan_conn_control_url, wan_conn_service_type, wan_cfg_control_url = None, timeout_ms = 3000))]
pub fn upnp_igd_poll_status<'py>(
    py: Python<'py>,
    wan_conn_control_url: &str,
    wan_conn_service_type: &str,
    wan_cfg_control_url: Option<&str>,
    timeout_ms: u64,
) -> PyResult<Bound<'py, PyDict>> {
    let st = py
        .allow_threads(|| {
            rust_poll_igd_status(
                wan_conn_control_url,
                wan_conn_service_type,
                wan_cfg_control_url,
                timeout_ms,
            )
        })
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "connected", st.connected);
    dict_set!(py, d, "connection_status", st.connection_status);
    dict_set!(py, d, "last_connection_error", st.last_connection_error);
    dict_set!(py, d, "uptime_s", st.uptime_s);
    dict_set!(py, d, "external_ip", st.external_ip);
    dict_set!(py, d, "physical_link_status", st.physical_link_status);
    dict_set!(py, d, "bytes_received", st.bytes_received);
    dict_set!(py, d, "bytes_sent", st.bytes_sent);
    Ok(d)
}

#[pyfunction]
#[pyo3(signature = (host, timeout_ms = 2000))]
pub fn miwifi_fetch_init_info(py: Python<'_>, host: &str, timeout_ms: u64) -> PyResult<String> {
    py.allow_threads(|| rust_fetch_miwifi_init_info(host, timeout_ms))
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))
}


#[pyfunction]
#[pyo3(signature = (key, iv, plaintext, pkcs7 = true))]
pub fn aes_cbc_encrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    iv: BytesLike,
    plaintext: BytesLike,
    pkcs7: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    let k: &[u8; 16] = key
        .as_slice()
        .try_into()
        .map_err(|_| PyValueError::new_err(format!("AES-128 key must be 16 bytes, got {}", key.len())))?;
    let iv_arr: &[u8; 16] = iv
        .as_slice()
        .try_into()
        .map_err(|_| PyValueError::new_err(format!("AES-128 IV must be 16 bytes, got {}", iv.len())))?;
    let out = maybe_allow_threads!(py, plaintext.len(), {
        if pkcs7 {
            Ok(mesh_core::crypto::aes128_cbc_encrypt(k, iv_arr, &plaintext))
        } else {
            mesh_core::crypto::aes128_cbc_encrypt_raw(k, iv_arr, &plaintext)
        }
    })
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
#[pyo3(signature = (key, iv, ciphertext, pkcs7 = true))]
pub fn aes_cbc_decrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    iv: BytesLike,
    ciphertext: BytesLike,
    pkcs7: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    let k: &[u8; 16] = key
        .as_slice()
        .try_into()
        .map_err(|_| PyValueError::new_err(format!("AES-128 key must be 16 bytes, got {}", key.len())))?;
    let iv_arr: &[u8; 16] = iv
        .as_slice()
        .try_into()
        .map_err(|_| PyValueError::new_err(format!("AES-128 IV must be 16 bytes, got {}", iv.len())))?;
    let out = maybe_allow_threads!(py, ciphertext.len(), {
        if pkcs7 {
            mesh_core::crypto::aes128_cbc_decrypt(k, iv_arr, &ciphertext)
        } else {
            mesh_core::crypto::aes128_cbc_decrypt_raw(k, iv_arr, &ciphertext)
        }
    })
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn sha256_bytes<'py>(py: Python<'py>, data: BytesLike) -> Bound<'py, PyBytes> {
    let out = maybe_allow_threads!(py, data.len(), mesh_core::crypto::sha256_bytes(&data));
    PyBytes::new_bound(py, &out)
}

#[pyfunction]
pub fn hmac_sha256<'py>(py: Python<'py>, key: BytesLike, msg: BytesLike) -> Bound<'py, PyBytes> {
    let out = maybe_allow_threads!(
        py,
        msg.len(),
        mesh_core::crypto::hmac_sha256(&key, &msg)
    );
    PyBytes::new_bound(py, &out)
}

#[pyfunction]
pub fn hkdf_sha256<'py>(
    py: Python<'py>,
    salt: BytesLike,
    ikm: BytesLike,
    info: BytesLike,
    out_len: usize,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(
        py,
        out_len.max(ikm.len()),
        mesh_core::crypto::hkdf_sha256(&salt, &ikm, &info, out_len)
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn tplink_klap_encrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    iv_prefix: BytesLike,
    sig_key: BytesLike,
    seq: i32,
    plaintext: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let k: &[u8; 16] = key
        .as_slice()
        .try_into()
        .map_err(|_| PyValueError::new_err("KLAP key must be 16 bytes"))?;
    if iv_prefix.len() != 12 || sig_key.len() != 28 {
        return Err(PyValueError::new_err("KLAP session keys are not initialized"));
    }
    let seq_bytes = seq.to_be_bytes();
    let mut iv = [0u8; 16];
    iv[..12].copy_from_slice(&iv_prefix);
    iv[12..16].copy_from_slice(&seq_bytes);

    let cipher = <mesh_core::crypto::Aes128Enc as mesh_core::crypto::AesKeyInit>::new(k.into());
    let out = maybe_allow_threads!(py, plaintext.len(), {
        let pad_len = 16 - (plaintext.len() % 16);
        let mut frame = Vec::with_capacity(32 + plaintext.len() + pad_len);
        frame.extend_from_slice(&sig_key);
        frame.extend_from_slice(&seq_bytes);
        mesh_core::crypto::aes128_cbc_encrypt_into(&cipher, &iv, &plaintext, &mut frame);
        let sig = mesh_core::crypto::sha256_bytes(&frame);
        frame[..32].copy_from_slice(&sig);
        frame
    });
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn tplink_klap_decrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    iv_prefix: BytesLike,
    sig_key: BytesLike,
    seq: i32,
    payload: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let k: &[u8; 16] = key
        .as_slice()
        .try_into()
        .map_err(|_| PyValueError::new_err("KLAP key must be 16 bytes"))?;
    if iv_prefix.len() != 12 || sig_key.len() != 28 {
        return Err(PyValueError::new_err("KLAP session keys are not initialized"));
    }
    if payload.len() < 48 || !(payload.len() - 32).is_multiple_of(16) {
        return Err(PyValueError::new_err(format!(
            "invalid KLAP encrypted payload length: {}",
            payload.len()
        )));
    }
    let seq_bytes = seq.to_be_bytes();
    let mut iv = [0u8; 16];
    iv[..12].copy_from_slice(&iv_prefix);
    iv[12..16].copy_from_slice(&seq_bytes);

    let pt = maybe_allow_threads!(py, payload.len(), {
        let sig = &payload[..32];
        let ct = &payload[32..];
        let mut sig_in = Vec::with_capacity(28 + 4 + ct.len());
        sig_in.extend_from_slice(&sig_key);
        sig_in.extend_from_slice(&seq_bytes);
        sig_in.extend_from_slice(ct);
        let expected = mesh_core::crypto::sha256_bytes(&sig_in);
        if !mesh_core::crypto::ct_eq(sig, &expected) {
            Err("KLAP response signature mismatch")
        } else {
            mesh_core::crypto::aes128_cbc_decrypt(k, &iv, ct)
                .map_err(|_| "invalid KLAP PKCS7 padding")
        }
    })
    .map_err(PyValueError::new_err)?;
    Ok(PyBytes::new_bound(py, &pt))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<MiioCrypto>()?;
    m.add_class::<Rc4Cipher>()?;
    m.add_class::<PyTuyaStreamCodec>()?;
    m.add_function(wrap_pyfunction!(rc4_drop, m)?)?;
    m.add_function(wrap_pyfunction!(rc4_sign_nonce, m)?)?;
    m.add_function(wrap_pyfunction!(rc4_signature, m)?)?;
    m.add_function(wrap_pyfunction!(rc4_encrypt_b64, m)?)?;
    m.add_function(wrap_pyfunction!(rc4_decrypt_b64, m)?)?;
    m.add_function(wrap_pyfunction!(rc4_encrypt_params, m)?)?;
    m.add_function(wrap_pyfunction!(tuya_aes_ecb_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(tuya_aes_ecb_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(tuya_aes_gcm_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(tuya_aes_gcm_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(tuya_hmac_sha256, m)?)?;
    m.add_function(wrap_pyfunction!(tuya_crc32, m)?)?;
    m.add_function(wrap_pyfunction!(tuya_derive_session_key, m)?)?;
    m.add_function(wrap_pyfunction!(midea_sign_v2, m)?)?;
    m.add_function(wrap_pyfunction!(midea_aes_ecb_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(midea_aes_ecb_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(midea_aes_cbc_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(midea_aes_cbc_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(midea_encode_v2_packet, m)?)?;
    m.add_function(wrap_pyfunction!(midea_decode_v2_packet, m)?)?;
    m.add_function(wrap_pyfunction!(midea_encode_v3_encrypted, m)?)?;
    m.add_function(wrap_pyfunction!(midea_decode_v3_packet, m)?)?;
    m.add_function(wrap_pyfunction!(midea_derive_local_key, m)?)?;
    m.add_function(wrap_pyfunction!(midea_udpid_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(gree_v1_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(gree_v1_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(gree_v2_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(gree_v2_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(broadlink_aes_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(broadlink_aes_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(broadlink_pack_packet, m)?)?;
    m.add_function(wrap_pyfunction!(broadlink_unpack_packet, m)?)?;
    m.add_function(wrap_pyfunction!(zhonghong_checksum, m)?)?;
    m.add_function(wrap_pyfunction!(zhonghong_build_frame, m)?)?;
    m.add_function(wrap_pyfunction!(haier_uss_aes_key, m)?)?;
    m.add_function(wrap_pyfunction!(haier_destuff_epp, m)?)?;
    m.add_function(wrap_pyfunction!(haier_stuff_epp, m)?)?;
    m.add_function(wrap_pyfunction!(haier_biz_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(haier_biz_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(aqara_lan_key, m)?)?;
    m.add_function(wrap_pyfunction!(tplink_xor_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(tplink_xor_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(tplink_pack_tcp_frame, m)?)?;
    m.add_function(wrap_pyfunction!(tplink_klap_auth_hash, m)?)?;
    m.add_function(wrap_pyfunction!(upnp_igd_discover, m)?)?;
    m.add_function(wrap_pyfunction!(upnp_igd_fetch_description, m)?)?;
    m.add_function(wrap_pyfunction!(upnp_igd_poll_status, m)?)?;
    m.add_function(wrap_pyfunction!(miwifi_fetch_init_info, m)?)?;
    m.add_function(wrap_pyfunction!(aes_cbc_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(aes_cbc_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(sha256_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(hmac_sha256, m)?)?;
    m.add_function(wrap_pyfunction!(hkdf_sha256, m)?)?;
    m.add_function(wrap_pyfunction!(tplink_klap_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(tplink_klap_decrypt, m)?)?;
    Ok(())
}
