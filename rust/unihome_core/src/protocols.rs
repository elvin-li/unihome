//! Unified PyO3 bindings for `protocols_core` multi-brand LAN & Cloud wire kernels:
//! MiIO, Xiaomi Cloud RC4, Tuya (`0x55AA`/`0x6699`), Midea (`V2`/`V3`/`0xAA`/`0xAC`/`0xCC`),
//! Gree (`V1`/`V2`), Broadlink, Aqara, ZhongHong VRF, Haier (`uSS v2`/`EPP`/`CAE`/`UDISCOVERY`/
//! China `uSDK`/`uHome 0xAA55`/Cloud Sign), TP-Link (`Kasa` + `Tapo KLAP v2`),
//! BSH Home Connect (`AES-256-CBC` + chained `HMAC-SHA256`), UPnP IGD, and generic crypto primitives.

use std::sync::Mutex;

use crate::py_util::{dict_set, maybe_allow_threads, BytesLike};
use mesh_core::crypto::{rc4_drop as rust_rc4_drop, Rc4Keystream};
use protocols_core::upnp_igd::{
    discover_igd_ssdp as rust_discover_igd_ssdp,
    fetch_igd_description as rust_fetch_igd_description,
    fetch_miwifi_init_info as rust_fetch_miwifi_init_info,
    poll_igd_status as rust_poll_igd_status,
};
use protocols_core::{
    aqara, broadlink, cloud_rc4, gree, haier, homeconnect, midea,
    miio::MiioCrypto as InnerMiioCrypto, tplink, tuya, zhonghong,
};
use pyo3::exceptions::{PyNotImplementedError, PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString};

// ============================================================================
// 1. Stateful Cipher & Stream Codec PyClasses
// ============================================================================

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

#[pyclass(name = "ZhongHongFrameReader")]
pub struct PyZhongHongFrameReader {
    inner: Mutex<zhonghong::ZhongHongFrameReader>,
}

#[pyclass(name = "HomeConnectAesCipher")]
pub struct PyHomeConnectAesCipher {
    inner: Mutex<homeconnect::HcAesCipher>,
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

    pub fn decrypt<'py>(
        &self,
        py: Python<'py>,
        ciphertext: BytesLike,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let out = maybe_allow_threads!(py, ciphertext.len(), self.inner.decrypt(&ciphertext))
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &out))
    }

    pub fn pack<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] did: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] stamp: u32,
        plaintext: BytesLike,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let out = maybe_allow_threads!(
            py,
            plaintext.len(),
            self.inner.pack(did, stamp, &plaintext)
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &out))
    }

    pub fn unpack<'py>(
        &self,
        py: Python<'py>,
        frame: BytesLike,
    ) -> PyResult<(u64, u32, Bound<'py, PyBytes>)> {
        let (did, stamp, plain) =
            maybe_allow_threads!(py, frame.len(), self.inner.unpack(&frame))
                .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok((did, stamp, PyBytes::new_bound(py, &plain)))
    }
}

#[pymethods]
impl Rc4Cipher {
    #[new]
    pub fn new(key: BytesLike) -> PyResult<Self> {
        let ks =
            Rc4Keystream::new(&key, 0).ok_or_else(|| PyValueError::new_err("empty RC4 key"))?;
        Ok(Self {
            state: Mutex::new(Rc4State { ks }),
        })
    }

    pub fn drop(
        &self,
        py: Python<'_>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] n: usize,
    ) -> PyResult<()> {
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
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_frame: usize,
    ) -> Self {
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
            self.inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .feed_bytes(&chunk)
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
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] seqno: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] cmd: u32,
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
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] seqno: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] cmd: u32,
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
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] seqno: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] cmd: u32,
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

#[pymethods]
impl PyZhongHongFrameReader {
    #[new]
    #[pyo3(signature = (gateway = None))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u8>")] gateway: Option<u8>,
    ) -> Self {
        Self {
            inner: Mutex::new(zhonghong::ZhongHongFrameReader::new(gateway)),
        }
    }

    #[getter]
    pub fn pending(&self) -> usize {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .pending()
    }

    #[getter]
    pub fn dropped(&self) -> usize {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .dropped
    }

    #[getter]
    pub fn heartbeats(&self) -> usize {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .heartbeats
    }

    #[getter]
    pub fn gateway(&self) -> Option<u8> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .gateway
    }

    #[setter]
    pub fn set_gateway(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u8>")] gw: Option<u8>,
    ) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .gateway = gw;
    }

    pub fn feed<'py>(&self, py: Python<'py>, data: BytesLike) -> PyResult<Bound<'py, PyList>> {
        let frames = maybe_allow_threads!(py, data.len(), {
            self.inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .feed(&data)
        });
        zhonghong_frames_to_pylist(py, &frames)
    }

    pub fn resync<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let frames = self
            .inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .resync();
        zhonghong_frames_to_pylist(py, &frames)
    }
}

#[pymethods]
impl PyHomeConnectAesCipher {
    #[new]
    pub fn new(psk64: &str, iv64: &str) -> PyResult<Self> {
        let inner = homeconnect::HcAesCipher::new(psk64, iv64).map_err(|e| match e {
            homeconnect::HomeConnectError::Auth(msg) => {
                PyValueError::new_err(format!("HC_AUTH:{msg}"))
            }
            homeconnect::HomeConnectError::Protocol(msg) => PyValueError::new_err(msg),
        })?;
        Ok(Self {
            inner: Mutex::new(inner),
        })
    }

    #[staticmethod]
    pub fn next_random_pad_len(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] clear_len: usize,
    ) -> usize {
        homeconnect::HcAesCipher::next_random_pad_len(clear_len)
    }

    pub fn encrypt<'py>(
        &self,
        py: Python<'py>,
        clear_msg: BytesLike,
        random_pad: BytesLike,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let out = maybe_allow_threads!(py, clear_msg.len(), {
            self.inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .encrypt(&clear_msg, &random_pad)
        })
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &out))
    }

    pub fn decrypt(&self, py: Python<'_>, buf: BytesLike) -> PyResult<String> {
        maybe_allow_threads!(py, buf.len(), {
            self.inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .decrypt(&buf)
        })
        .map_err(|e| match e {
            homeconnect::HomeConnectError::Auth(msg) => {
                PyValueError::new_err(format!("HC_AUTH:{msg}"))
            }
            homeconnect::HomeConnectError::Protocol(msg) => PyValueError::new_err(msg),
        })
    }
}

// ============================================================================
// 2. Xiaomi Cloud RC4 & Tuya Protocol Functions
// ============================================================================

#[pyfunction]
pub fn rc4_drop<'py>(
    py: Python<'py>,
    key: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] drop_bytes: usize,
    data: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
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
pub fn rc4_signature(
    method: &str,
    path: &str,
    signed_nonce: &str,
    params: Vec<(String, String)>,
) -> String {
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
    let out = maybe_allow_threads!(
        py,
        data_b64.len(),
        cloud_rc4::decrypt_b64(signed_nonce, &data_b64)
    )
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
    let out = maybe_allow_threads!(
        py,
        ciphertext.len(),
        tuya::aes_ecb_decrypt(&key, &ciphertext, unpad)
    )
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
    let (ct, tag) = maybe_allow_threads!(
        py,
        plain.len(),
        tuya::aes_gcm_encrypt(&key, &plain, &iv, aad_bytes)
    )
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
pub fn tuya_hmac_sha256<'py>(
    py: Python<'py>,
    key: BytesLike,
    data: BytesLike,
) -> Bound<'py, PyBytes> {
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

// ============================================================================
// 3. Midea V2/V3 + 0xAA UART + 0xAC / 0xCC Appliance Codecs
// ============================================================================

#[pyfunction]
pub fn midea_sign_v2<'py>(py: Python<'py>, data: BytesLike) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &midea::sign_v2(&data))
}

#[pyfunction]
pub fn midea_aes_ecb_encrypt<'py>(
    py: Python<'py>,
    data: BytesLike,
    key: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, data.len(), midea::encrypt_aes_ecb(&data, &key))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn midea_aes_ecb_decrypt<'py>(
    py: Python<'py>,
    data: BytesLike,
    key: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, data.len(), midea::decrypt_aes_ecb(&data, &key))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn midea_aes_cbc_encrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    data: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, data.len(), midea::encrypt_aes_cbc(&key, &data))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn midea_aes_cbc_decrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    data: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, data.len(), midea::decrypt_aes_cbc(&key, &data))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn midea_encode_v2_packet<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] device_id: u64,
    command: BytesLike,
    message_type: BytesLike,
    magic: BytesLike,
    message_id: BytesLike,
    timestamp: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    if message_type.len() != 2 || magic.len() != 2 || message_id.len() != 4 || timestamp.len() != 8
    {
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
pub fn midea_decode_v2_packet<'py>(
    py: Python<'py>,
    data: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, data.len(), midea::decode_v2_packet(&data))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn midea_encode_v3_encrypted<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] packet_id: u16,
    data: BytesLike,
    local_key: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] packet_type: u8,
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
pub fn midea_crc8(data: BytesLike) -> u8 {
    midea::crc8_854(&data)
}

#[pyfunction]
pub fn midea_uart_checksum(data: BytesLike) -> u8 {
    midea::uart_frame_checksum(&data)
}

#[pyfunction]
#[pyo3(signature = (device_type, frame_type, body, protocol_version = 0x00, append_crc8 = true))]
pub fn midea_build_uart_frame<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] device_type: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] frame_type: u8,
    body: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] protocol_version: u8,
    append_crc8: bool,
) -> Bound<'py, PyBytes> {
    let out = midea::build_uart_frame(
        device_type,
        frame_type,
        &body,
        protocol_version,
        append_crc8,
    );
    PyBytes::new_bound(py, &out)
}

#[pyfunction]
#[pyo3(signature = (frame, expected_device_type = None))]
pub fn midea_validate_uart_frame<'py>(
    py: Python<'py>,
    frame: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u8>")] expected_device_type: Option<u8>,
) -> PyResult<(u8, u8, Bound<'py, PyBytes>)> {
    let (dt, ft, body) = midea::validate_uart_frame(&frame, expected_device_type)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok((dt, ft, PyBytes::new_bound(py, &body)))
}

#[pyfunction]
pub fn midea_build_ac_query<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] msg_id: u8,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &midea::build_ac_query(msg_id))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(signature = (
    power_on = false,
    mode = 1,
    target_temperature = 25.0,
    fan_speed = 102,
    swing_vertical = false,
    swing_horizontal = false,
    swing_mode = None,
    eco = false,
    turbo = false,
    sleep = false,
    aux_heat = false,
    independent_aux_heat = false,
    purifier = false,
    follow_me = false,
    fahrenheit = false,
    freeze_protection = false,
    target_humidity = 40,
    beep_on = true,
    msg_id = 1,
))]
pub fn midea_build_ac_set<'py>(
    py: Python<'py>,
    power_on: bool,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] mode: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] target_temperature: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] fan_speed: u8,
    swing_vertical: bool,
    swing_horizontal: bool,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u8>")] swing_mode: Option<u8>,
    eco: bool,
    turbo: bool,
    sleep: bool,
    aux_heat: bool,
    independent_aux_heat: bool,
    purifier: bool,
    follow_me: bool,
    fahrenheit: bool,
    freeze_protection: bool,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] target_humidity: u8,
    beep_on: bool,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] msg_id: u8,
) -> Bound<'py, PyBytes> {
    let out = midea::build_ac_set(&midea::MideaAcSetParams {
        power_on,
        mode,
        target_temperature,
        fan_speed,
        swing_vertical,
        swing_horizontal,
        swing_mode,
        eco,
        turbo,
        sleep,
        aux_heat,
        independent_aux_heat,
        purifier,
        follow_me,
        fahrenheit,
        freeze_protection,
        target_humidity,
        beep_on,
        msg_id,
    });
    PyBytes::new_bound(py, &out)
}

#[pyfunction]
pub fn midea_decode_ac_state<'py>(
    py: Python<'py>,
    frame: BytesLike,
) -> PyResult<Bound<'py, PyDict>> {
    let st = midea::decode_ac_state(&frame).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "power_on", st.power_on);
    dict_set!(py, d, "mode", st.mode);
    dict_set!(py, d, "target_temperature", st.target_temperature);
    dict_set!(py, d, "fan_speed", st.fan_speed);
    dict_set!(py, d, "swing_vertical", st.swing_vertical);
    dict_set!(py, d, "swing_horizontal", st.swing_horizontal);
    dict_set!(py, d, "swing_mode", st.swing_mode);
    dict_set!(py, d, "eco", st.eco);
    dict_set!(py, d, "turbo", st.turbo);
    dict_set!(py, d, "sleep", st.sleep);
    dict_set!(py, d, "aux_heat", st.aux_heat);
    dict_set!(py, d, "independent_aux_heat", st.independent_aux_heat);
    dict_set!(py, d, "purifier", st.purifier);
    dict_set!(py, d, "follow_me", st.follow_me);
    dict_set!(py, d, "fahrenheit", st.fahrenheit);
    dict_set!(py, d, "freeze_protection", st.freeze_protection);
    dict_set!(py, d, "display_on", st.display_on);
    dict_set!(py, d, "filter_alert", st.filter_alert);
    dict_set!(py, d, "indoor_temperature", st.indoor_temperature);
    dict_set!(py, d, "outdoor_temperature", st.outdoor_temperature);
    dict_set!(py, d, "target_humidity", st.target_humidity);
    dict_set!(py, d, "error_code", st.error_code);
    Ok(d)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(signature = (
    power = false,
    mode = 4,
    fan_speed = 0x80,
    target_temperature = 26.0,
    eco = false,
    sleep = false,
    swing = false,
    night_light = false,
    ventilation = false,
    aux_heat_status = 0,
))]
pub fn midea_build_cc_legacy_set<'py>(
    py: Python<'py>,
    power: bool,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] mode: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] fan_speed: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] target_temperature: f64,
    eco: bool,
    sleep: bool,
    swing: bool,
    night_light: bool,
    ventilation: bool,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] aux_heat_status: u8,
) -> Bound<'py, PyBytes> {
    let out = midea::build_cc_legacy_set(
        power,
        mode,
        fan_speed,
        target_temperature,
        eco,
        sleep,
        swing,
        night_light,
        ventilation,
        aux_heat_status,
    );
    PyBytes::new_bound(py, &out)
}

#[pyfunction]
pub fn midea_build_cc_fe_set<'py>(
    py: Python<'py>,
    controls: Vec<(u16, i64)>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] msg_id: u8,
) -> Bound<'py, PyBytes> {
    let pairs: Vec<(u16, u8)> = controls
        .into_iter()
        .map(|(cid, val)| (cid, (val & 0xFF) as u8))
        .collect();
    PyBytes::new_bound(py, &midea::build_cc_fe_set(&pairs, msg_id))
}

#[pyfunction]
pub fn midea_decode_cc_state<'py>(
    py: Python<'py>,
    frame: BytesLike,
) -> PyResult<Bound<'py, PyDict>> {
    let st = midea::decode_cc_state(&frame).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "is_fe_format", st.is_fe_format);
    dict_set!(py, d, "power", st.power);
    dict_set!(py, d, "mode", st.mode);
    dict_set!(py, d, "fan_speed", st.fan_speed);
    dict_set!(py, d, "fan_level", st.fan_level);
    dict_set!(py, d, "target_temperature", st.target_temperature);
    dict_set!(py, d, "indoor_temperature", st.indoor_temperature);
    dict_set!(py, d, "eco", st.eco);
    dict_set!(py, d, "sleep", st.sleep);
    dict_set!(py, d, "swing", st.swing);
    dict_set!(py, d, "night_light", st.night_light);
    dict_set!(py, d, "ventilation", st.ventilation);
    dict_set!(py, d, "aux_heat_status", st.aux_heat_status);
    dict_set!(py, d, "auto_aux_heat_running", st.auto_aux_heat_running);
    dict_set!(py, d, "fan_speed_level", st.fan_speed_level);
    dict_set!(py, d, "temperature_precision", st.temperature_precision);
    dict_set!(py, d, "fahrenheit", st.fahrenheit);
    Ok(d)
}

// ============================================================================
// 4. Gree, Broadlink & Aqara Protocol Functions
// ============================================================================

#[pyfunction]
pub fn gree_v1_encrypt(py: Python<'_>, key: BytesLike, payload: BytesLike) -> PyResult<String> {
    maybe_allow_threads!(py, payload.len(), gree::v1_encrypt(&key, &payload))
        .map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
pub fn gree_v1_decrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    pack_b64: &str,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, pack_b64.len(), gree::v1_decrypt(&key, pack_b64))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn gree_v2_encrypt(
    py: Python<'_>,
    key: BytesLike,
    payload: BytesLike,
) -> PyResult<(String, String)> {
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
    let out = maybe_allow_threads!(
        py,
        pack_b64.len(),
        gree::v2_decrypt(&key, pack_b64, tag_b64)
    )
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
    let out = maybe_allow_threads!(
        py,
        ciphertext.len(),
        broadlink::aes_decrypt(&ciphertext, &key, &iv)
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn broadlink_pack_packet<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] devtype: u16,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] packet_type: u16,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] count: u16,
    mac_be: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] device_id: u32,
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
) -> PyResult<(
    u16,
    u16,
    u16,
    Bound<'py, PyBytes>,
    u32,
    i16,
    Bound<'py, PyBytes>,
)> {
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
pub fn aqara_lan_key(password: BytesLike, token: BytesLike) -> PyResult<String> {
    aqara::lan_key(&password, &token).map_err(|e| PyValueError::new_err(e.to_string()))
}

// ============================================================================
// 5. ZhongHong VRF Gateway Codec Functions
// ============================================================================

fn zhonghong_frames_to_pylist<'py>(
    py: Python<'py>,
    frames: &[zhonghong::ZhongHongFrame],
) -> PyResult<Bound<'py, PyList>> {
    let list = PyList::empty_bound(py);
    for f in frames {
        list.append((
            f.gateway,
            f.function,
            f.control,
            f.count,
            PyBytes::new_bound(py, &f.payload),
            PyBytes::new_bound(py, &f.raw),
        ))?;
    }
    Ok(list)
}

#[pyfunction]
pub fn zhonghong_checksum(data: BytesLike) -> u8 {
    zhonghong::checksum(&data)
}

#[pyfunction]
pub fn zhonghong_build_frame<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] gateway: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] function: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] control: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] count: u8,
    payload: BytesLike,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(
        py,
        &zhonghong::build_frame(gateway, function, control, count, &payload),
    )
}

#[pyfunction]
#[pyo3(signature = (data, gateway = None))]
pub fn zhonghong_is_empty_status_frame(
    data: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u8>")] gateway: Option<u8>,
) -> Option<u8> {
    zhonghong::is_empty_status_frame(&data, gateway)
}

#[pyfunction]
#[pyo3(signature = (data, gateway = None))]
pub fn zhonghong_scan_frames<'py>(
    py: Python<'py>,
    data: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u8>")] gateway: Option<u8>,
) -> PyResult<(Bound<'py, PyList>, usize, usize, usize)> {
    let (frames, consumed, dropped, hbs) = maybe_allow_threads!(py, data.len(), {
        let mut out = Vec::new();
        let (c, d, h) = zhonghong::scan_frames(&data, gateway, &mut out);
        (out, c, d, h)
    });
    Ok((zhonghong_frames_to_pylist(py, &frames)?, consumed, dropped, hbs))
}

#[pyfunction]
#[pyo3(signature = (data, gateway = None, expect_uid = true))]
pub fn zhonghong_decode_datagram<'py>(
    py: Python<'py>,
    data: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u8>")] gateway: Option<u8>,
    expect_uid: bool,
) -> PyResult<(Bound<'py, PyList>, Option<String>, usize)> {
    let (frames, uid, dropped) = maybe_allow_threads!(
        py,
        data.len(),
        zhonghong::decode_datagram(&data, gateway, expect_uid)
    );
    Ok((zhonghong_frames_to_pylist(py, &frames)?, uid, dropped))
}

#[pyfunction]
pub fn zhonghong_decode_statuses<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] function: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] control: u8,
    payload: BytesLike,
) -> PyResult<Bound<'py, PyList>> {
    let recs = zhonghong::decode_statuses(function, control, &payload);
    let out = PyList::empty_bound(py);
    for r in recs {
        out.append((
            r.outdoor, r.indoor, r.on, r.target, r.mode, r.fan, r.room, r.error, r.swing,
        ))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn zhonghong_decode_presence<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] function: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] control: u8,
    payload: BytesLike,
) -> PyResult<Bound<'py, PyList>> {
    let recs = zhonghong::decode_presence(function, control, &payload);
    let out = PyList::empty_bound(py);
    for r in recs {
        out.append((r.outdoor, r.indoor, r.online))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn zhonghong_decode_faults<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] function: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] control: u8,
    payload: BytesLike,
) -> PyResult<Bound<'py, PyList>> {
    let recs = zhonghong::decode_faults(function, control, &payload);
    let out = PyList::empty_bound(py);
    for r in recs {
        out.append((r.outdoor, r.indoor, r.code))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn zhonghong_decode_addresses<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] function: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] count: u8,
    payload: BytesLike,
) -> PyResult<Bound<'py, PyList>> {
    let recs = zhonghong::decode_addresses(function, count, &payload);
    let out = PyList::empty_bound(py);
    for r in recs {
        out.append(r)?;
    }
    Ok(out)
}

// ============================================================================
// 6. Consolidated Haier Smart Home Protocol Functions
// ============================================================================

fn map_haier_err(err: haier::HaierError) -> PyErr {
    match err {
        haier::HaierError::NotSupported(msg) => PyNotImplementedError::new_err(msg),
        haier::HaierError::LocalKeyRotated {
            device_version,
            held_version,
        } => PyValueError::new_err(format!("LOCALKEY_ROTATED:{device_version}:{held_version}")),
        other => PyValueError::new_err(other.to_string()),
    }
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
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] sn: u32,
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

#[pyfunction]
pub fn haier_biz_decrypt<'py>(
    py: Python<'py>,
    ciphertext: BytesLike,
    local_key: &str,
) -> PyResult<(u32, Bound<'py, PyBytes>)> {
    let (sn, body) = maybe_allow_threads!(
        py,
        ciphertext.len(),
        haier::biz_decrypt(&ciphertext, local_key)
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok((sn, PyBytes::new_bound(py, &body)))
}

#[pyfunction]
#[pyo3(signature = (info_type, sn, payload, type_byte = 0x01, flag = 0, session = 0))]
pub fn haier_encode_uss<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] info_type: u32,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] sn: u32,
    payload: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] type_byte: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] flag: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] session: u16,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = haier::encode_uss(info_type, sn, &payload, type_byte, flag, session)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn haier_decode_uss<'py>(
    py: Python<'py>,
    buf: BytesLike,
) -> PyResult<((u32, u32, u8, u8, u32, u16, Bound<'py, PyBytes>), usize)> {
    let (msg, consumed) = haier::decode_uss(&buf).map_err(map_haier_err)?;
    Ok((
        (
            msg.info_type,
            msg.info_code,
            msg.type_byte,
            msg.flag,
            msg.sn,
            msg.session,
            PyBytes::new_bound(py, &msg.payload),
        ),
        consumed,
    ))
}

#[pyfunction]
#[pyo3(signature = (buf, stop_type = None))]
pub fn haier_drain_uss_frames<'py>(
    py: Python<'py>,
    buf: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u32>")] stop_type: Option<u32>,
) -> PyResult<(Bound<'py, PyList>, usize)> {
    let (msgs, consumed) =
        maybe_allow_threads!(py, buf.len(), haier::drain_uss_frames(&buf, stop_type))
            .map_err(map_haier_err)?;
    let list = PyList::empty_bound(py);
    for m in msgs {
        list.append((
            m.info_type,
            m.info_code,
            m.type_byte,
            m.flag,
            m.sn,
            m.session,
            PyBytes::new_bound(py, &m.payload),
        ))?;
    }
    Ok((list, consumed))
}

#[pyfunction]
#[pyo3(signature = (device_id, sn = 1))]
pub fn haier_hello_frame<'py>(
    py: Python<'py>,
    device_id: &str,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] sn: u32,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = haier::hello_frame(device_id, sn).map_err(map_haier_err)?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
#[pyo3(signature = (info_type, info_code, session, payload, expected_version = None))]
pub fn haier_parse_hello_resp(
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] info_type: u32,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] info_code: u32,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] session: u16,
    payload: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u32>")] expected_version: Option<u32>,
) -> PyResult<(u16, u32)> {
    haier::parse_hello_resp_raw(info_type, info_code, session, &payload, expected_version)
        .map_err(map_haier_err)
}

#[pyfunction]
#[pyo3(signature = (frame_type, cmd, data = None))]
pub fn haier_build_epp_frame<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] frame_type: u8,
    cmd: BytesLike,
    data: Option<BytesLike>,
) -> PyResult<Bound<'py, PyBytes>> {
    let body = data.as_deref().unwrap_or(b"");
    let out = haier::build_epp_frame(frame_type, &cmd, body).map_err(map_haier_err)?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
#[pyo3(signature = (epp_frame, device_id, counter = 1))]
pub fn haier_build_cae_op_request<'py>(
    py: Python<'py>,
    epp_frame: BytesLike,
    device_id: &str,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] counter: u32,
) -> PyResult<Bound<'py, PyBytes>> {
    let out =
        haier::build_cae_op_request(&epp_frame, device_id, counter).map_err(map_haier_err)?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn haier_epp_frame_parts<'py>(
    py: Python<'py>,
    blob: BytesLike,
) -> Option<(u8, Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
    let (ft, cmd, data) = haier::epp_frame_parts(&blob)?;
    Some((
        ft,
        PyBytes::new_bound(py, &cmd),
        PyBytes::new_bound(py, data),
    ))
}

#[pyfunction]
pub fn haier_read_epp_field(
    data: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i64>")] start_word: i64,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i64>")] start_bit: i64,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i64>")] length: i64,
) -> Option<u128> {
    haier::read_epp_field(&data, start_word, start_bit, length)
}

#[pyfunction]
pub fn haier_decode_lhpa200_status<'py>(
    py: Python<'py>,
    blob: BytesLike,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let Some(st) = haier::decode_lhpa200_status(&blob) else {
        return Ok(None);
    };
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "power", st.power);
    dict_set!(py, d, "mode", st.mode);
    dict_set!(py, d, "target_temp", st.target_temp);
    dict_set!(py, d, "current_temp", st.current_temp);
    dict_set!(py, d, "ambient_temp", st.ambient_temp);
    dict_set!(py, d, "heating", st.heating);
    dict_set!(py, d, "work_status", st.work_status);
    dict_set!(py, d, "defrost", st.defrost);
    dict_set!(py, d, "power_w", st.power_w);
    dict_set!(py, d, "energy_kwh", st.energy_kwh);
    dict_set!(py, d, "dual_heater", st.dual_heater);
    dict_set!(py, d, "odd_hot_water", st.odd_hot_water);
    Ok(Some(d))
}

#[pyfunction]
pub fn haier_decode_ac_status<'py>(
    py: Python<'py>,
    blob: BytesLike,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let Some(st) = haier::decode_ac_status(&blob) else {
        return Ok(None);
    };
    let d = PyDict::new_bound(py);
    dict_set!(py, d, "power", st.power);
    dict_set!(py, d, "mode", st.mode);
    dict_set!(py, d, "target_temp", st.target_temp);
    dict_set!(py, d, "current_temp", st.current_temp);
    dict_set!(py, d, "fan_speed", st.fan_speed);
    dict_set!(py, d, "vertical_swing", st.vertical_swing);
    dict_set!(py, d, "horizontal_swing", st.horizontal_swing);
    dict_set!(py, d, "swing", st.swing);
    Ok(Some(d))
}

fn extract_haier_cmd_val<'a>(
    value: &'a Bound<'_, PyAny>,
    scratch: &'a mut Option<String>,
) -> Option<haier::HaierCmdValue<'a>> {
    if value.is_instance_of::<PyBool>() {
        return value.extract::<bool>().ok().map(haier::HaierCmdValue::Bool);
    }
    if value.is_instance_of::<PyInt>() {
        return value.extract::<i64>().ok().map(haier::HaierCmdValue::Int);
    }
    if value.is_instance_of::<PyFloat>() {
        return value
            .extract::<f64>()
            .ok()
            .filter(|f| f.is_finite())
            .map(haier::HaierCmdValue::Float);
    }
    if value.is_instance_of::<PyString>() {
        if let Ok(s) = value.extract::<String>() {
            *scratch = Some(s);
            return scratch.as_deref().map(haier::HaierCmdValue::Str);
        }
    }
    None
}

#[pyfunction]
pub fn haier_encode_lhpa200_command<'py>(
    py: Python<'py>,
    attr: &str,
    value: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyBytes>> {
    let mut scratch = None;
    let cmd_val = if matches!(attr, "power" | "dual_heater") {
        haier::HaierCmdValue::Bool(value.is_truthy()?)
    } else {
        extract_haier_cmd_val(value, &mut scratch)
            .ok_or_else(|| PyValueError::new_err(format!("unsupported haier command value for {attr}")))?
    };
    let out = haier::encode_lhpa200_command(attr, cmd_val).map_err(map_haier_err)?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn haier_encode_ac_command<'py>(
    py: Python<'py>,
    attr: &str,
    value: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyBytes>> {
    let mut scratch = None;
    let cmd_val = if matches!(attr, "power" | "vertical_swing" | "horizontal_swing") {
        haier::HaierCmdValue::Bool(value.is_truthy()?)
    } else {
        extract_haier_cmd_val(value, &mut scratch)
            .ok_or_else(|| PyValueError::new_err(format!("unsupported haier AC value for {attr}")))?
    };
    let out = haier::encode_ac_command(attr, cmd_val).map_err(map_haier_err)?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn haier_split_ac_swing(mode: &Bound<'_, PyAny>) -> PyResult<(bool, bool)> {
    if mode.is_instance_of::<PyBool>() {
        let b = mode.extract::<bool>()?;
        return Ok((b, b));
    }
    let s = if mode.is_none() {
        String::new()
    } else {
        mode.str()?.to_string()
    };
    haier::split_ac_swing_str(&s).map_err(map_haier_err)
}

#[pyfunction]
pub fn haier_build_udiscovery_query<'py>(py: Python<'py>) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &haier::build_udiscovery_query())
}

#[pyfunction]
pub fn haier_parse_udiscovery_reply(
    data: BytesLike,
) -> Option<(
    String,
    String,
    String,
    u16,
    String,
    Vec<String>,
    String,
    Option<u32>,
)> {
    let info = haier::parse_udiscovery_reply(&data)?;
    Some((
        info.device_id,
        info.host,
        info.uplus_id,
        info.port,
        info.sdk_version,
        info.firmware,
        info.protocol_tag,
        info.cloud_state,
    ))
}

#[pyfunction]
pub fn haier_derive_gateway_auth(username_body: &str) -> (String, String) {
    haier::derive_gateway_auth(username_body)
}

#[pyfunction]
pub fn haier_localkey_request_payload(device_id: &str, access_token: &str, sn: &str) -> String {
    haier::localkey_request_payload(device_id, access_token, sn)
}

#[pyfunction]
pub fn haier_parse_localkey_response(
    py: Python<'_>,
    payload: BytesLike,
) -> (Option<String>, Option<i64>, Option<i64>) {
    py.allow_threads(|| haier::parse_localkey_response(&payload))
}

#[pyfunction]
pub fn haier_crc16_ccitt(data: BytesLike) -> u16 {
    haier::crc16_ccitt(&data)
}

#[pyfunction]
pub fn haier_derive_uhome_key<'py>(
    py: Python<'py>,
    key: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyBytes>>> {
    if key.is_none() {
        return Ok(None);
    }
    if let Ok(b) = key.extract::<BytesLike>() {
        return Ok(haier::derive_uhome_aes_key_bytes(&b).map(|k| PyBytes::new_bound(py, &k)));
    }
    if let Ok(s) = key.extract::<&str>() {
        return Ok(haier::derive_uhome_aes_key_str(s).map(|k| PyBytes::new_bound(py, &k)));
    }
    Err(PyValueError::new_err("uhome key must be str, bytes, or None"))
}

#[pyfunction]
#[pyo3(signature = (seq, msg_type, payload, aes_key = None, iv = None))]
pub fn haier_pack_uhome_frame<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] seq: u16,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] msg_type: u8,
    payload: BytesLike,
    aes_key: Option<BytesLike>,
    iv: Option<BytesLike>,
) -> PyResult<Bound<'py, PyBytes>> {
    let k_ref = aes_key
        .as_deref()
        .map(|b| crate::py_util::expect_16_bytes(b, "AES key"))
        .transpose()?;
    let iv_ref = iv
        .as_deref()
        .map(|b| crate::py_util::expect_16_bytes(b, "AES IV"))
        .transpose()?;
    let out = maybe_allow_threads!(
        py,
        payload.len(),
        haier::pack_uhome_frame(seq, msg_type, &payload, k_ref, iv_ref)
    )
    .map_err(map_haier_err)?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
#[pyo3(signature = (buf, aes_key = None))]
pub fn haier_unpack_uhome_frame<'py>(
    py: Python<'py>,
    buf: BytesLike,
    aes_key: Option<BytesLike>,
) -> PyResult<((u8, u8, u16, bool, Bound<'py, PyBytes>), usize)> {
    let k_ref = aes_key
        .as_deref()
        .map(|b| crate::py_util::expect_16_bytes(b, "AES key"))
        .transpose()?;
    let (frame, consumed) = maybe_allow_threads!(
        py,
        buf.len(),
        haier::unpack_uhome_frame(&buf, k_ref)
    )
    .map_err(map_haier_err)?;
    Ok((
        (
            frame.version,
            frame.msg_type,
            frame.seq,
            frame.encrypted,
            PyBytes::new_bound(py, &frame.payload),
        ),
        consumed,
    ))
}

#[pyfunction]
#[pyo3(signature = (app_id, app_key, timestamp, url, body = ""))]
pub fn haier_sign_cloud_request(
    app_id: &str,
    app_key: &str,
    timestamp: &str,
    url: &str,
    body: &str,
) -> String {
    haier::sign_haier_cloud_request(app_id, app_key, timestamp, url, body)
}

// ============================================================================
// 7. TP-Link (Kasa + Tapo KLAP v2), HomeConnect, UPnP IGD & Generic Crypto
// ============================================================================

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
#[pyo3(signature = (frame, max_bytes = 1_048_576))]
pub fn tplink_unpack_tcp_frame<'py>(
    py: Python<'py>,
    frame: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_bytes: usize,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(py, frame.len(), tplink::unpack_tcp_frame(&frame, max_bytes))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn tplink_klap_auth_hash<'py>(
    py: Python<'py>,
    username: &str,
    password: &str,
) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &tplink::klap_auth_hash(username, password))
}

#[pyfunction]
pub fn tplink_klap_derive_keys<'py>(
    py: Python<'py>,
    local_seed: BytesLike,
    remote_seed: BytesLike,
    auth_hash: BytesLike,
) -> PyResult<(
    Bound<'py, PyBytes>,
    Bound<'py, PyBytes>,
    Bound<'py, PyBytes>,
    i32,
)> {
    let dk = tplink::klap_derive_keys(&local_seed, &remote_seed, &auth_hash).map_err(|e| match e {
        tplink::KlapError::Auth(s) => PyValueError::new_err(format!("KLAP_AUTH:{s}")),
        tplink::KlapError::Protocol(s) => PyValueError::new_err(s),
    })?;
    Ok((
        PyBytes::new_bound(py, &dk.key),
        PyBytes::new_bound(py, &dk.iv_prefix),
        PyBytes::new_bound(py, &dk.sig_key),
        dk.seq,
    ))
}

#[pyfunction]
pub fn tplink_klap_verify_handshake1<'py>(
    py: Python<'py>,
    local_seed: BytesLike,
    auth_hash: BytesLike,
    body: BytesLike,
) -> PyResult<(
    Bound<'py, PyBytes>,
    Bound<'py, PyBytes>,
    Bound<'py, PyBytes>,
    Bound<'py, PyBytes>,
    i32,
    Bound<'py, PyBytes>,
)> {
    let (rs, dk, hs2) =
        tplink::klap_verify_handshake1(&local_seed, &auth_hash, &body).map_err(|e| match e {
            tplink::KlapError::Auth(s) => PyValueError::new_err(format!("KLAP_AUTH:{s}")),
            tplink::KlapError::Protocol(s) => PyValueError::new_err(s),
        })?;
    Ok((
        PyBytes::new_bound(py, &rs),
        PyBytes::new_bound(py, &dk.key),
        PyBytes::new_bound(py, &dk.iv_prefix),
        PyBytes::new_bound(py, &dk.sig_key),
        dk.seq,
        PyBytes::new_bound(py, &hs2),
    ))
}

#[pyfunction]
pub fn tplink_klap_handshake2_payload<'py>(
    py: Python<'py>,
    local_seed: BytesLike,
    remote_seed: BytesLike,
    auth_hash: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let hs2 = tplink::klap_handshake2_payload(&local_seed, &remote_seed, &auth_hash)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &hs2))
}

#[inline]
fn extract_klap_keys<'a>(
    key: &'a [u8],
    iv_prefix: &'a [u8],
    sig_key: &'a [u8],
) -> PyResult<(&'a [u8; 16], &'a [u8; 12], &'a [u8; 28])> {
    let k = crate::py_util::expect_16_bytes(key, "KLAP key")?;
    let ivp: &[u8; 12] = iv_prefix
        .try_into()
        .map_err(|_| PyValueError::new_err("KLAP session keys are not initialized"))?;
    let sk: &[u8; 28] = sig_key
        .try_into()
        .map_err(|_| PyValueError::new_err("KLAP session keys are not initialized"))?;
    Ok((k, ivp, sk))
}

#[pyfunction]
pub fn tplink_klap_encrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    iv_prefix: BytesLike,
    sig_key: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] seq: i32,
    plaintext: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let (k, ivp, sk) = extract_klap_keys(&key, &iv_prefix, &sig_key)?;
    let out = maybe_allow_threads!(
        py,
        plaintext.len(),
        tplink::klap_encrypt(k, ivp, sk, seq, &plaintext)
    );
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn tplink_klap_decrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    iv_prefix: BytesLike,
    sig_key: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] seq: i32,
    payload: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let (k, ivp, sk) = extract_klap_keys(&key, &iv_prefix, &sig_key)?;
    let pt = maybe_allow_threads!(
        py,
        payload.len(),
        tplink::klap_decrypt(k, ivp, sk, seq, &payload)
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &pt))
}

#[pyfunction]
pub fn homeconnect_decode_b64_key<'py>(
    py: Python<'py>,
    raw: &str,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = homeconnect::decode_b64_key(raw)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
#[pyo3(signature = (timeout_ms = 1500, target_host = None))]
pub fn upnp_igd_discover(
    py: Python<'_>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] timeout_ms: u64,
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
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] timeout_ms: u64,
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
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] timeout_ms: u64,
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
pub fn miwifi_fetch_init_info(
    py: Python<'_>,
    host: &str,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] timeout_ms: u64,
) -> PyResult<String> {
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
    let k = crate::py_util::expect_16_bytes(&key, "AES-128 key")?;
    let iv_arr = crate::py_util::expect_16_bytes(&iv, "AES-128 IV")?;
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
    let k = crate::py_util::expect_16_bytes(&key, "AES-128 key")?;
    let iv_arr = crate::py_util::expect_16_bytes(&iv, "AES-128 IV")?;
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
    let out = maybe_allow_threads!(py, msg.len(), mesh_core::crypto::hmac_sha256(&key, &msg));
    PyBytes::new_bound(py, &out)
}

#[pyfunction]
pub fn hkdf_sha256<'py>(
    py: Python<'py>,
    salt: BytesLike,
    ikm: BytesLike,
    info: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] out_len: usize,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = maybe_allow_threads!(
        py,
        out_len.max(ikm.len()),
        mesh_core::crypto::hkdf_sha256(&salt, &ikm, &info, out_len)
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<MiioCrypto>()?;
    m.add_class::<Rc4Cipher>()?;
    m.add_class::<PyTuyaStreamCodec>()?;
    m.add_class::<PyZhongHongFrameReader>()?;
    m.add_class::<PyHomeConnectAesCipher>()?;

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
    m.add_function(wrap_pyfunction!(midea_crc8, m)?)?;
    m.add_function(wrap_pyfunction!(midea_uart_checksum, m)?)?;
    m.add_function(wrap_pyfunction!(midea_build_uart_frame, m)?)?;
    m.add_function(wrap_pyfunction!(midea_validate_uart_frame, m)?)?;
    m.add_function(wrap_pyfunction!(midea_build_ac_query, m)?)?;
    m.add_function(wrap_pyfunction!(midea_build_ac_set, m)?)?;
    m.add_function(wrap_pyfunction!(midea_decode_ac_state, m)?)?;
    m.add_function(wrap_pyfunction!(midea_build_cc_legacy_set, m)?)?;
    m.add_function(wrap_pyfunction!(midea_build_cc_fe_set, m)?)?;
    m.add_function(wrap_pyfunction!(midea_decode_cc_state, m)?)?;

    m.add_function(wrap_pyfunction!(gree_v1_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(gree_v1_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(gree_v2_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(gree_v2_decrypt, m)?)?;

    m.add_function(wrap_pyfunction!(broadlink_aes_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(broadlink_aes_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(broadlink_pack_packet, m)?)?;
    m.add_function(wrap_pyfunction!(broadlink_unpack_packet, m)?)?;
    m.add_function(wrap_pyfunction!(aqara_lan_key, m)?)?;

    m.add_function(wrap_pyfunction!(zhonghong_checksum, m)?)?;
    m.add_function(wrap_pyfunction!(zhonghong_build_frame, m)?)?;
    m.add_function(wrap_pyfunction!(zhonghong_is_empty_status_frame, m)?)?;
    m.add_function(wrap_pyfunction!(zhonghong_scan_frames, m)?)?;
    m.add_function(wrap_pyfunction!(zhonghong_decode_datagram, m)?)?;
    m.add_function(wrap_pyfunction!(zhonghong_decode_statuses, m)?)?;
    m.add_function(wrap_pyfunction!(zhonghong_decode_presence, m)?)?;
    m.add_function(wrap_pyfunction!(zhonghong_decode_faults, m)?)?;
    m.add_function(wrap_pyfunction!(zhonghong_decode_addresses, m)?)?;

    m.add_function(wrap_pyfunction!(haier_uss_aes_key, m)?)?;
    m.add_function(wrap_pyfunction!(haier_destuff_epp, m)?)?;
    m.add_function(wrap_pyfunction!(haier_stuff_epp, m)?)?;
    m.add_function(wrap_pyfunction!(haier_biz_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(haier_biz_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(haier_encode_uss, m)?)?;
    m.add_function(wrap_pyfunction!(haier_decode_uss, m)?)?;
    m.add_function(wrap_pyfunction!(haier_drain_uss_frames, m)?)?;
    m.add_function(wrap_pyfunction!(haier_hello_frame, m)?)?;
    m.add_function(wrap_pyfunction!(haier_parse_hello_resp, m)?)?;
    m.add_function(wrap_pyfunction!(haier_build_epp_frame, m)?)?;
    m.add_function(wrap_pyfunction!(haier_build_cae_op_request, m)?)?;
    m.add_function(wrap_pyfunction!(haier_epp_frame_parts, m)?)?;
    m.add_function(wrap_pyfunction!(haier_read_epp_field, m)?)?;
    m.add_function(wrap_pyfunction!(haier_decode_lhpa200_status, m)?)?;
    m.add_function(wrap_pyfunction!(haier_decode_ac_status, m)?)?;
    m.add_function(wrap_pyfunction!(haier_encode_lhpa200_command, m)?)?;
    m.add_function(wrap_pyfunction!(haier_encode_ac_command, m)?)?;
    m.add_function(wrap_pyfunction!(haier_split_ac_swing, m)?)?;
    m.add_function(wrap_pyfunction!(haier_build_udiscovery_query, m)?)?;
    m.add_function(wrap_pyfunction!(haier_parse_udiscovery_reply, m)?)?;
    m.add_function(wrap_pyfunction!(haier_derive_gateway_auth, m)?)?;
    m.add_function(wrap_pyfunction!(haier_localkey_request_payload, m)?)?;
    m.add_function(wrap_pyfunction!(haier_parse_localkey_response, m)?)?;
    m.add_function(wrap_pyfunction!(haier_crc16_ccitt, m)?)?;
    m.add_function(wrap_pyfunction!(haier_derive_uhome_key, m)?)?;
    m.add_function(wrap_pyfunction!(haier_pack_uhome_frame, m)?)?;
    m.add_function(wrap_pyfunction!(haier_unpack_uhome_frame, m)?)?;
    m.add_function(wrap_pyfunction!(haier_sign_cloud_request, m)?)?;

    m.add_function(wrap_pyfunction!(tplink_xor_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(tplink_xor_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(tplink_pack_tcp_frame, m)?)?;
    m.add_function(wrap_pyfunction!(tplink_unpack_tcp_frame, m)?)?;
    m.add_function(wrap_pyfunction!(tplink_klap_auth_hash, m)?)?;
    m.add_function(wrap_pyfunction!(tplink_klap_derive_keys, m)?)?;
    m.add_function(wrap_pyfunction!(tplink_klap_verify_handshake1, m)?)?;
    m.add_function(wrap_pyfunction!(tplink_klap_handshake2_payload, m)?)?;
    m.add_function(wrap_pyfunction!(tplink_klap_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(tplink_klap_decrypt, m)?)?;

    m.add_function(wrap_pyfunction!(homeconnect_decode_b64_key, m)?)?;

    m.add_function(wrap_pyfunction!(upnp_igd_discover, m)?)?;
    m.add_function(wrap_pyfunction!(upnp_igd_fetch_description, m)?)?;
    m.add_function(wrap_pyfunction!(upnp_igd_poll_status, m)?)?;
    m.add_function(wrap_pyfunction!(miwifi_fetch_init_info, m)?)?;
    m.add_function(wrap_pyfunction!(aes_cbc_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(aes_cbc_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(sha256_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(hmac_sha256, m)?)?;
    m.add_function(wrap_pyfunction!(hkdf_sha256, m)?)?;
    Ok(())
}
