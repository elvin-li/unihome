#![allow(unused_imports)]
use crate::py_util::{dict_set, maybe_allow_threads, BytesLike};
use std::sync::Mutex;
use mesh_core::crypto::{rc4_drop as rust_rc4_drop, Rc4Keystream};
use protocols_core::upnp_igd::{
    discover_igd_ssdp as rust_discover_igd_ssdp,
    fetch_igd_description as rust_fetch_igd_description,
    fetch_miwifi_init_info as rust_fetch_miwifi_init_info,
    poll_igd_status as rust_poll_igd_status,
};
use protocols_core::{
    aqara, broadlink, cloud_rc4, gree, haier, midea, miio::MiioCrypto as InnerMiioCrypto,
    tplink, tuya, zhonghong,
};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

#[pyclass]
pub struct MiioCrypto {
    inner: InnerMiioCrypto,
}

pub const MAX_RC4_DROP_BYTES: usize = 1_048_576;

struct Rc4State {
    ks: Rc4Keystream,
}

#[pyclass]
pub struct Rc4Cipher {
    state: Mutex<Rc4State>,
}

#[pyclass(name = "TuyaStreamCodec")]
pub struct PyTuyaStreamCodec {
    inner: Mutex<tuya::TuyaStreamCodec>,
}

#[pymethods]
impl MiioCrypto {
    #[new]
    pub fn new(token: BytesLike) -> PyResult<Self> {
        let inner =
            InnerMiioCrypto::new(&token).map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(Self { inner })
    }

    pub fn encrypt<'py>(&self, py: Python<'py>, plaintext: BytesLike) -> Bound<'py, PyBytes> {
        let out = maybe_allow_threads!(py, plaintext.len(), self.inner.encrypt(&plaintext));
        PyBytes::new_bound(py, &out)
    }

    pub fn decrypt<'py>(&self, py: Python<'py>, ciphertext: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
        let out = maybe_allow_threads!(py, ciphertext.len(), self.inner.decrypt(&ciphertext))
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &out))
    }

    pub fn pack<'py>(
        &self,
        py: Python<'py>,
        did: u64,
        stamp: u32,
        plaintext: BytesLike,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let out =
            maybe_allow_threads!(py, plaintext.len(), self.inner.pack(did, stamp, &plaintext))
                .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &out))
    }

    pub fn unpack<'py>(&self, py: Python<'py>, frame: BytesLike) -> PyResult<(u64, u32, Bound<'py, PyBytes>)> {
        let (did, stamp, plain) = maybe_allow_threads!(py, frame.len(), self.inner.unpack(&frame))
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok((did, stamp, PyBytes::new_bound(py, &plain)))
    }
}

#[pymethods]
impl Rc4Cipher {
    #[new]
    pub fn new(key: BytesLike) -> PyResult<Self> {
        let ks = Rc4Keystream::new(&key, 0)
            .ok_or_else(|| PyValueError::new_err("empty RC4 key"))?;
        Ok(Self {
            state: Mutex::new(Rc4State { ks }),
        })
    }

    pub fn drop(&self, py: Python<'_>, n: usize) -> PyResult<()> {
        if n == 0 {
            return Ok(());
        }
        if n > MAX_RC4_DROP_BYTES {
            return Err(PyValueError::new_err(format!(
                "RC4 drop_bytes ({n}) exceeds maximum ({MAX_RC4_DROP_BYTES})"
            )));
        }
        maybe_allow_threads!(py, n, {
            let mut guard = self.state.lock().unwrap_or_else(|e| e.into_inner());
            let zeros = [0u8; 4096];
            let mut rem = n;
            while rem > 0 {
                let take = rem.min(zeros.len());
                let _ = guard.ks.apply_advance(&zeros[..take]);
                rem -= take;
            }
        });
        Ok(())
    }

    pub fn crypt<'py>(&self, py: Python<'py>, data: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
        let out = maybe_allow_threads!(py, data.len(), {
            let mut guard = self.state.lock().unwrap_or_else(|e| e.into_inner());
            guard.ks.apply_advance(&data)
        });
        Ok(PyBytes::new_bound(py, &out))
    }
}

#[pymethods]
impl PyTuyaStreamCodec {
    #[new]
    #[pyo3(signature = (max_frame = 65536))]
    pub fn new(max_frame: usize) -> Self {
        Self {
            inner: Mutex::new(tuya::TuyaStreamCodec::new(max_frame)),
        }
    }

    pub fn feed_bytes<'py>(
        &self,
        py: Python<'py>,
        chunk: BytesLike,
    ) -> PyResult<Bound<'py, PyList>> {
        let frames = maybe_allow_threads!(
            py,
            chunk.len(),
            self.inner.lock().unwrap_or_else(|e| e.into_inner()).feed_bytes(&chunk)
        )
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        let out = PyList::empty_bound(py);
        for f in frames {
            out.append((f.prefix, f.seqno, f.cmd, PyBytes::new_bound(py, &f.raw)))?;
        }
        Ok(out)
    }

    #[staticmethod]
    pub fn build_55aa_crc<'py>(
        py: Python<'py>,
        seqno: u32,
        cmd: u32,
        body: BytesLike,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let out = maybe_allow_threads!(
            py,
            body.len(),
            tuya::TuyaStreamCodec::build_55aa_crc(seqno, cmd, &body)
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &out))
    }

    #[staticmethod]
    pub fn build_55aa_hmac<'py>(
        py: Python<'py>,
        seqno: u32,
        cmd: u32,
        body: BytesLike,
        hmac_key: BytesLike,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let out = maybe_allow_threads!(
            py,
            body.len(),
            tuya::TuyaStreamCodec::build_55aa_hmac(seqno, cmd, &body, &hmac_key)
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &out))
    }

    #[staticmethod]
    pub fn build_6699_gcm<'py>(
        py: Python<'py>,
        seqno: u32,
        cmd: u32,
        iv12: BytesLike,
        plain_body: BytesLike,
        session_key: BytesLike,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let iv: &[u8; 12] = iv12
            .as_slice()
            .try_into()
            .map_err(|_| PyValueError::new_err("iv12 must be 12 bytes"))?;
        let key: &[u8; 16] = session_key
            .as_slice()
            .try_into()
            .map_err(|_| PyValueError::new_err("session_key must be 16 bytes"))?;
        let out = maybe_allow_threads!(
            py,
            plain_body.len(),
            tuya::TuyaStreamCodec::build_6699_gcm(seqno, cmd, iv, &plain_body, key)
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &out))
    }
}

#[pyfunction]
pub fn rc4_drop<'py>(py: Python<'py>, key: BytesLike, drop_bytes: usize, data: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    if key.is_empty() {
        return Err(PyValueError::new_err("empty RC4 key"));
    }
    if drop_bytes > MAX_RC4_DROP_BYTES {
        return Err(PyValueError::new_err(format!(
            "RC4 drop_bytes ({drop_bytes}) exceeds maximum ({MAX_RC4_DROP_BYTES})"
        )));
    }
    let work_len = drop_bytes.saturating_add(data.len());
    let out = maybe_allow_threads!(py, work_len, rust_rc4_drop(&key, drop_bytes, &data));
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn rc4_sign_nonce(ssecurity: &str, nonce: &str) -> PyResult<String> {
    cloud_rc4::sign_nonce(ssecurity, nonce).map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
pub fn rc4_signature(method: &str, path: &str, signed_nonce: &str, params: Vec<(String, String)>) -> String {
    cloud_rc4::signature(method, path, signed_nonce, &params)
}

#[pyfunction]
pub fn rc4_encrypt_b64(py: Python<'_>, signed_nonce: &str, text: BytesLike) -> PyResult<String> {
    maybe_allow_threads!(py, text.len(), cloud_rc4::encrypt_b64(signed_nonce, &text))
        .map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
pub fn rc4_decrypt_b64<'py>(
    py: Python<'py>,
    signed_nonce: &str,
    data_b64: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, data_b64.len(), cloud_rc4::decrypt_b64(signed_nonce, &data_b64))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn rc4_encrypt_params(
    py: Python<'_>,
    method: &str,
    path: &str,
    ssecurity: &str,
    nonce: &str,
    params: Vec<(String, String)>,
) -> PyResult<(Vec<(String, String)>, String)> {
    let total_bytes: usize = params.iter().map(|(k, v)| k.len() + v.len()).sum();
    maybe_allow_threads!(
        py,
        total_bytes,
        cloud_rc4::encrypt_params(method, path, ssecurity, nonce, &params)
    )
        .map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
#[pyo3(signature = (key, plain, pad = true))]
pub fn tuya_aes_ecb_encrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    plain: BytesLike,
    pad: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, plain.len(), tuya::aes_ecb_encrypt(&key, &plain, pad))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
#[pyo3(signature = (key, ciphertext, unpad = true))]
pub fn tuya_aes_ecb_decrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    ciphertext: BytesLike,
    unpad: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, ciphertext.len(), tuya::aes_ecb_decrypt(&key, &ciphertext, unpad))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
#[pyo3(signature = (key, plain, iv, aad = None))]
pub fn tuya_aes_gcm_encrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    plain: BytesLike,
    iv: BytesLike,
    aad: Option<BytesLike>,
) -> PyResult<(Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
    let aad_bytes = aad.as_deref().unwrap_or(b"");
    let (ct, tag) = maybe_allow_threads!(py, plain.len(), tuya::aes_gcm_encrypt(&key, &plain, &iv, aad_bytes))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok((PyBytes::new_bound(py, &ct), PyBytes::new_bound(py, &tag)))
}

#[pyfunction]
#[pyo3(signature = (key, ciphertext, iv, tag, aad = None))]
pub fn tuya_aes_gcm_decrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    ciphertext: BytesLike,
    iv: BytesLike,
    tag: BytesLike,
    aad: Option<BytesLike>,
) -> PyResult<Bound<'py, PyBytes>> {
    let aad_bytes = aad.as_deref().unwrap_or(b"");
    let out = maybe_allow_threads!(
        py,
        ciphertext.len(),
        tuya::aes_gcm_decrypt(&key, &ciphertext, &iv, &tag, aad_bytes)
    )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn tuya_hmac_sha256<'py>(py: Python<'py>, key: BytesLike, data: BytesLike) -> Bound<'py, PyBytes> {
    let out = maybe_allow_threads!(py, data.len(), tuya::tuya_hmac_sha256(&key, &data));
    PyBytes::new_bound(py, &out)
}

#[pyfunction]
pub fn tuya_crc32(data: BytesLike) -> u32 {
    tuya::crc32_u32(&data)
}

#[pyfunction]
pub fn tuya_derive_session_key<'py>(
    py: Python<'py>,
    local_key: BytesLike,
    client_nonce: BytesLike,
    device_nonce: BytesLike,
    version: &str,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = tuya::derive_session_key(&local_key, &client_nonce, &device_nonce, version)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn midea_sign_v2<'py>(py: Python<'py>, data: BytesLike) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &midea::sign_v2(&data))
}

#[pyfunction]
pub fn midea_aes_ecb_encrypt<'py>(py: Python<'py>, data: BytesLike, key: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, data.len(), midea::encrypt_aes_ecb(&data, &key))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn midea_aes_ecb_decrypt<'py>(py: Python<'py>, data: BytesLike, key: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, data.len(), midea::decrypt_aes_ecb(&data, &key))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn midea_aes_cbc_encrypt<'py>(py: Python<'py>, key: BytesLike, data: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, data.len(), midea::encrypt_aes_cbc(&key, &data))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn midea_aes_cbc_decrypt<'py>(py: Python<'py>, key: BytesLike, data: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, data.len(), midea::decrypt_aes_cbc(&key, &data))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn midea_encode_v2_packet<'py>(
    py: Python<'py>,
    device_id: u64,
    command: BytesLike,
    message_type: BytesLike,
    magic: BytesLike,
    message_id: BytesLike,
    timestamp: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    if message_type.len() != 2 || magic.len() != 2 || message_id.len() != 4 || timestamp.len() != 8 {
        return Err(PyValueError::new_err("invalid V2 header slice lengths"));
    }
    let out = midea::encode_v2_packet(
        device_id,
        &command,
        message_type.as_slice().try_into().unwrap(),
        magic.as_slice().try_into().unwrap(),
        message_id.as_slice().try_into().unwrap(),
        timestamp.as_slice().try_into().unwrap(),
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn midea_decode_v2_packet<'py>(py: Python<'py>, data: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, data.len(), midea::decode_v2_packet(&data))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn midea_encode_v3_encrypted<'py>(
    py: Python<'py>,
    packet_id: u16,
    data: BytesLike,
    local_key: BytesLike,
    packet_type: u8,
    padding_bytes: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(
        py,
        data.len(),
        midea::encode_v3_encrypted(packet_id, &data, &local_key, packet_type, &padding_bytes)
    )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
#[pyo3(signature = (packet, local_key = None))]
pub fn midea_decode_v3_packet<'py>(
    py: Python<'py>,
    packet: BytesLike,
    local_key: Option<BytesLike>,
) -> PyResult<(u8, Bound<'py, PyBytes>)> {
    let lk = local_key.as_deref();
    let (ptype, out) = maybe_allow_threads!(py, packet.len(), midea::decode_v3_packet(&packet, lk))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok((ptype, PyBytes::new_bound(py, &out)))
}

#[pyfunction]
pub fn midea_derive_local_key<'py>(
    py: Python<'py>,
    key: BytesLike,
    handshake_payload: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = midea::derive_local_key(&key, &handshake_payload)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn midea_udpid_bytes<'py>(py: Python<'py>, device_id: BytesLike) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &midea::udpid_bytes(&device_id))
}

#[pyfunction]
pub fn gree_v1_encrypt(py: Python<'_>, key: BytesLike, payload: BytesLike) -> PyResult<String> {
    maybe_allow_threads!(py, payload.len(), gree::v1_encrypt(&key, &payload))
        .map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
pub fn gree_v1_decrypt<'py>(py: Python<'py>, key: BytesLike, pack_b64: &str) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, pack_b64.len(), gree::v1_decrypt(&key, pack_b64))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn gree_v2_encrypt(py: Python<'_>, key: BytesLike, payload: BytesLike) -> PyResult<(String, String)> {
    maybe_allow_threads!(py, payload.len(), gree::v2_encrypt(&key, &payload))
        .map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
pub fn gree_v2_decrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    pack_b64: &str,
    tag_b64: &str,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, pack_b64.len(), gree::v2_decrypt(&key, pack_b64, tag_b64))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn broadlink_aes_encrypt<'py>(
    py: Python<'py>,
    payload: BytesLike,
    key: BytesLike,
    iv: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, payload.len(), broadlink::aes_encrypt(&payload, &key, &iv))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn broadlink_aes_decrypt<'py>(
    py: Python<'py>,
    ciphertext: BytesLike,
    key: BytesLike,
    iv: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, ciphertext.len(), broadlink::aes_decrypt(&ciphertext, &key, &iv))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn broadlink_pack_packet<'py>(
    py: Python<'py>,
    devtype: u16,
    packet_type: u16,
    count: u16,
    mac_be: BytesLike,
    device_id: u32,
    payload: BytesLike,
    key: BytesLike,
    iv: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    if mac_be.len() != 6 {
        return Err(PyValueError::new_err("mac must be 6 bytes"));
    }
    let out = maybe_allow_threads!(
        py,
        payload.len(),
        broadlink::pack_packet(
            devtype,
            packet_type,
            count,
            mac_be.as_slice().try_into().unwrap(),
            device_id,
            &payload,
            &key,
            &iv,
        )
    )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
#[pyo3(signature = (resp, key = None, iv = None, check_error = true))]
pub fn broadlink_unpack_packet<'py>(
    py: Python<'py>,
    resp: BytesLike,
    key: Option<BytesLike>,
    iv: Option<BytesLike>,
    check_error: bool,
) -> PyResult<(u16, u16, u16, Bound<'py, PyBytes>, u32, i16, Bound<'py, PyBytes>)> {
    let iv_bytes = iv.as_deref().unwrap_or(&broadlink::INIT_IV);
    let key_bytes = key.as_deref();
    let (devtype, ptype, count, mac, did, err, payload) = maybe_allow_threads!(
        py,
        resp.len(),
        broadlink::unpack_packet(&resp, key_bytes, iv_bytes, check_error)
    )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok((
        devtype,
        ptype,
        count,
        PyBytes::new_bound(py, &mac),
        did,
        err,
        PyBytes::new_bound(py, &payload),
    ))
}

#[pyfunction]
pub fn zhonghong_checksum(data: BytesLike) -> u8 {
    zhonghong::checksum(&data)
}

#[pyfunction]
pub fn zhonghong_build_frame<'py>(
    py: Python<'py>,
    gateway: u8,
    function: u8,
    control: u8,
    count: u8,
    payload: BytesLike,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &zhonghong::build_frame(gateway, function, control, count, &payload))
}

#[pyfunction]
pub fn haier_uss_aes_key<'py>(py: Python<'py>, local_key: &str) -> PyResult<Bound<'py, PyBytes>> {
    let out = haier::uss_aes_key(local_key).map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn haier_destuff_epp<'py>(py: Python<'py>, blob: BytesLike) -> Bound<'py, PyBytes> {
    let out = maybe_allow_threads!(py, blob.len(), haier::destuff_epp(&blob));
    PyBytes::new_bound(py, &out)
}

#[pyfunction]
pub fn haier_stuff_epp<'py>(py: Python<'py>, frame: BytesLike) -> Bound<'py, PyBytes> {
    let out = maybe_allow_threads!(py, frame.len(), haier::stuff_epp(&frame));
    PyBytes::new_bound(py, &out)
}

#[pyfunction]
pub fn haier_biz_encrypt<'py>(
    py: Python<'py>,
    sn: u32,
    data: BytesLike,
    local_key: &str,
    nonce5: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    if nonce5.len() < 5 {
        return Err(PyValueError::new_err("nonce5 must be at least 5 bytes"));
    }
    let n5: &[u8; 5] = nonce5[..5].try_into().unwrap();
    let out = maybe_allow_threads!(py, data.len(), haier::biz_encrypt(sn, &data, local_key, n5))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

mod part_1;
#[allow(unused_imports)]
use self::part_1::*;
pub use self::part_1::haier_biz_decrypt;
pub use self::part_1::aqara_lan_key;
pub use self::part_1::tplink_xor_encrypt;
pub use self::part_1::tplink_xor_decrypt;
pub use self::part_1::tplink_pack_tcp_frame;
pub use self::part_1::tplink_klap_auth_hash;
pub use self::part_1::upnp_igd_discover;
pub use self::part_1::upnp_igd_fetch_description;
pub use self::part_1::upnp_igd_poll_status;
pub use self::part_1::miwifi_fetch_init_info;
pub use self::part_1::aes_cbc_encrypt;
pub use self::part_1::aes_cbc_decrypt;
pub use self::part_1::sha256_bytes;
pub use self::part_1::hmac_sha256;
pub use self::part_1::hkdf_sha256;
pub use self::part_1::tplink_klap_encrypt;
pub use self::part_1::tplink_klap_decrypt;
pub use self::part_1::register;
