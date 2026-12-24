#![allow(unused_imports)]
use super::*;


#[pyfunction]
pub fn aes_cmac<'py>(py: Python<'py>, key: BytesLike, msg: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    if key.len() != 16 {
        return Err(PyValueError::new_err("AES-CMAC key must be 16 bytes"));
    }
    let key16: &[u8; 16] = key.as_slice().try_into().unwrap();
    let tag = maybe_allow_threads!(py, msg.len(), aes128_cmac(key16, &msg));
    Ok(PyBytes::new_bound(py, &tag))
}

#[pyfunction]
#[pyo3(signature = (key, nonce, aad, plaintext, tag_len = 4))]
pub fn aes_ccm_encrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    nonce: BytesLike,
    aad: BytesLike,
    plaintext: BytesLike,
    tag_len: usize,
) -> PyResult<(Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
    if key.len() != 16 {
        return Err(PyValueError::new_err("AES key must be 16 bytes"));
    }
    let key16: &[u8; 16] = key.as_slice().try_into().unwrap();
    let (ct, tag) = maybe_allow_threads!(
        py,
        plaintext.len(),
        aes128_ccm_encrypt(key16, &nonce, &aad, &plaintext, tag_len)
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok((PyBytes::new_bound(py, &ct), PyBytes::new_bound(py, &tag)))
}

#[pyfunction]
pub fn aes_ccm_decrypt<'py>(
    py: Python<'py>,
    key: BytesLike,
    nonce: BytesLike,
    aad: BytesLike,
    ciphertext: BytesLike,
    tag: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    if key.len() != 16 {
        return Err(PyValueError::new_err("AES key must be 16 bytes"));
    }
    let key16: &[u8; 16] = key.as_slice().try_into().unwrap();
    let pt = maybe_allow_threads!(
        py,
        ciphertext.len(),
        aes128_ccm_decrypt(key16, &nonce, &aad, &ciphertext, &tag)
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &pt))
}

#[pyfunction]
pub fn py_mesh_s1<'py>(py: Python<'py>, m: BytesLike) -> Bound<'py, PyBytes> {
    PyBytes::new_bound(py, &mesh_s1(&m))
}

#[pyfunction]
pub fn py_mesh_k1<'py>(py: Python<'py>, n: BytesLike, salt: BytesLike, p: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    if salt.len() != 16 {
        return Err(PyValueError::new_err("salt must be 16 bytes"));
    }
    let s16: &[u8; 16] = salt.as_slice().try_into().unwrap();
    Ok(PyBytes::new_bound(py, &mesh_k1(&n, s16, &p)))
}

#[pyfunction]
#[pyo3(signature = (netkey, p = None))]
pub fn py_mesh_k2<'py>(
    py: Python<'py>,
    netkey: BytesLike,
    p: Option<BytesLike>,
) -> PyResult<(u8, Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
    if netkey.len() != 16 {
        return Err(PyValueError::new_err("netkey must be 16 bytes"));
    }
    let k16: &[u8; 16] = netkey.as_slice().try_into().unwrap();
    let p_bytes = p.as_deref().unwrap_or(b"\x00");
    let (nid, enc, privk) = mesh_k2(k16, p_bytes);
    Ok((nid, PyBytes::new_bound(py, &enc), PyBytes::new_bound(py, &privk)))
}

#[pyfunction]
pub fn py_mesh_k3<'py>(py: Python<'py>, netkey: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    if netkey.len() != 16 {
        return Err(PyValueError::new_err("netkey must be 16 bytes"));
    }
    Ok(PyBytes::new_bound(py, &mesh_k3(netkey.as_slice().try_into().unwrap())))
}

#[pyfunction]
pub fn py_mesh_k4(appkey: BytesLike) -> PyResult<u8> {
    if appkey.len() != 16 {
        return Err(PyValueError::new_err("appkey must be 16 bytes"));
    }
    Ok(mesh_k4(appkey.as_slice().try_into().unwrap()))
}

#[pyfunction]
pub fn py_derive_identity_key<'py>(py: Python<'py>, netkey: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    if netkey.len() != 16 {
        return Err(PyValueError::new_err("netkey must be 16 bytes"));
    }
    Ok(PyBytes::new_bound(py, &derive_identity_key(netkey.as_slice().try_into().unwrap())))
}

#[pyfunction]
pub fn py_derive_beacon_key<'py>(py: Python<'py>, netkey: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    if netkey.len() != 16 {
        return Err(PyValueError::new_err("netkey must be 16 bytes"));
    }
    Ok(PyBytes::new_bound(py, &derive_beacon_key(netkey.as_slice().try_into().unwrap())))
}

#[pyfunction]
pub fn verify_secure_network_beacon(
    beacon: BytesLike,
    network_id: BytesLike,
    beacon_key: BytesLike,
) -> Option<(u8, u32)> {
    if network_id.len() != 8 || beacon_key.len() != 16 {
        return None;
    }
    rust_verify_beacon(
        &beacon,
        network_id.as_slice().try_into().ok()?,
        beacon_key.as_slice().try_into().ok()?,
    )
}

#[pyfunction]
#[pyo3(signature = (msg_type, payload, mtu = 23))]
pub fn sar_encode<'py>(py: Python<'py>, msg_type: u8, payload: BytesLike, mtu: usize) -> PyResult<Bound<'py, PyList>> {
    let chunks = rust_sar_encode(msg_type, &payload, mtu);
    let out = PyList::empty_bound(py);
    for c in chunks {
        out.append(PyBytes::new_bound(py, &c))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn rgb_to_hsl16(r: u8, g: u8, b: u8) -> (u16, u16, u16) {
    rust_rgb_to_hsl16(r, g, b)
}

#[pyfunction]
#[pyo3(signature = (key, strict = false))]
pub fn expand_legacy_beaconkey<'py>(
    py: Python<'py>,
    key: BytesLike,
    strict: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = rust_expand_bkey(&key, strict).map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn is_placeholder_beaconkey(raw: BytesLike) -> bool {
    rust_is_ph_bkey(&raw)
}

#[inline]
pub(super) fn format_mac_upper(mac: &[u8; 6]) -> String {
    const HEX: &[u8; 16] = b"0123456789ABCDEF";
    let mut buf = [b':'; 17];
    for i in 0..6 {
        let b = mac[i];
        buf[i * 3] = HEX[(b >> 4) as usize];
        buf[i * 3 + 1] = HEX[(b & 0x0F) as usize];
    }
    std::str::from_utf8(&buf).unwrap().to_owned()
}

#[inline]
pub(super) fn mac6_to_u64(mac: &[u8; 6]) -> u64 {
    u64::from_be_bytes([0, 0, mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]])
}

#[inline]
pub(crate) fn adv_is_empty(adv: &ParsedHciAdv) -> bool {
    adv.local_name.is_none()
        && adv.service_data_16.is_empty()
        && adv.manufacturer_data.is_empty()
        && adv.service_uuids_16.is_empty()
        && adv.mesh_message.is_none()
        && adv.mesh_beacon.is_none()
        && adv.mesh_pb_adv.is_none()
}

pub(crate) fn parsed_hci_adv_to_py<'py>(
    py: Python<'py>,
    adv: &ParsedHciAdv,
) -> PyResult<(
    String,
    i16,
    u8,
    String,
    Bound<'py, PyDict>,
    Bound<'py, PyDict>,
    Bound<'py, PyList>,
    Bound<'py, PyList>,
)> {
    let svc = PyDict::new_bound(py);
    for (u16v, data) in &adv.service_data_16 {
        svc.set_item(*u16v, PyBytes::new_bound(py, data))?;
    }
    let mfr = PyDict::new_bound(py);
    for (cid, data) in &adv.manufacturer_data {
        mfr.set_item(*cid, PyBytes::new_bound(py, data))?;
    }
    let mesh_msgs = PyList::empty_bound(py);
    if let Some(ref mm) = adv.mesh_message {
        if mm.len() >= 14 {
            mesh_msgs.append(PyBytes::new_bound(py, mm))?;
        }
    }
    let mesh_bcns = PyList::empty_bound(py);
    if let Some(ref mb) = adv.mesh_beacon {
        if mb.len() >= 2 {
            mesh_bcns.append(PyBytes::new_bound(py, mb))?;
        }
    }
    let name = adv
        .local_name
        .as_deref()
        .map(|s| s.trim_matches(|c| c == '\0' || c == ' ').to_string())
        .unwrap_or_default();
    Ok((
        format_mac_upper(&adv.mac),
        adv.rssi as i16,
        adv.addr_type & 1,
        name,
        svc,
        mfr,
        mesh_msgs,
        mesh_bcns,
    ))
}

#[pyfunction]
#[allow(clippy::type_complexity)]
pub fn parse_ble_ad_ltv<'py>(
    py: Python<'py>,
    raw_ad: BytesLike,
) -> PyResult<(
    String,
    Bound<'py, PyDict>,
    Bound<'py, PyDict>,
    Bound<'py, PyList>,
    Bound<'py, PyList>,
    Vec<u16>,
)> {
    let parsed = rust_parse_ble_ad_ltv(&raw_ad);
    let svc = PyDict::new_bound(py);
    for (u16v, data) in &parsed.service_data_16 {
        svc.set_item(*u16v, PyBytes::new_bound(py, data))?;
    }
    let mfr = PyDict::new_bound(py);
    for (cid, data) in &parsed.manufacturer_data {
        mfr.set_item(*cid, PyBytes::new_bound(py, data))?;
    }
    let mesh_msgs = PyList::empty_bound(py);
    if let Some(ref mm) = parsed.mesh_message {
        if mm.len() >= 14 {
            mesh_msgs.append(PyBytes::new_bound(py, mm))?;
        }
    }
    let mesh_bcns = PyList::empty_bound(py);
    if let Some(ref mb) = parsed.mesh_beacon {
        if mb.len() >= 2 {
            mesh_bcns.append(PyBytes::new_bound(py, mb))?;
        }
    }
    let name = parsed
        .local_name
        .as_deref()
        .map(|s| s.trim_matches(|c| c == '\0' || c == ' ').to_string())
        .unwrap_or_default();
    Ok((name, svc, mfr, mesh_msgs, mesh_bcns, parsed.service_uuids_16))
}

#[pyfunction]
#[pyo3(signature = (payload, filter_relevant = true))]
pub fn parse_hci_le_adv_reports<'py>(
    py: Python<'py>,
    payload: BytesLike,
    filter_relevant: bool,
) -> PyResult<Bound<'py, PyList>> {
    let items = maybe_allow_threads!(
        py,
        payload.len(),
        rust_parse_hci_le_adv_reports(&payload, filter_relevant)
    );
    let out = PyList::empty_bound(py);
    for adv in items {
        if adv.rssi == 127 || adv_is_empty(&adv) {
            continue;
        }
        out.append(parsed_hci_adv_to_py(py, &adv)?)?;
    }
    Ok(out)
}

#[pymethods]
impl PyHciTapDecoder {
    #[new]
    pub fn new() -> Self {
        Self {
            inner: Mutex::new(InnerHciTapDecoder::new()),
        }
    }

    pub fn feed<'py>(&self, py: Python<'py>, chunk: BytesLike) -> PyResult<Bound<'py, PyList>> {
        let frames = maybe_allow_threads!(
            py,
            chunk.len(),
            self.inner.lock().unwrap_or_else(|e| e.into_inner()).feed(&chunk)
        );
        let out = PyList::empty_bound(py);
        for f in frames {
            out.append(PyBytes::new_bound(py, &f))?;
        }
        Ok(out)
    }

    #[pyo3(signature = (chunk, filter_relevant = true))]
    pub fn feed_adv_reports<'py>(
        &self,
        py: Python<'py>,
        chunk: BytesLike,
        filter_relevant: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        let advs = maybe_allow_threads!(
            py,
            chunk.len(),
            self.inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .feed_adv_reports(&chunk, filter_relevant)
        );
        let out = PyList::empty_bound(py);
        for adv in advs {
            if adv.rssi == 127 || adv_is_empty(&adv) {
                continue;
            }
            out.append(parsed_hci_adv_to_py(py, &adv)?)?;
        }
        Ok(out)
    }

    #[pyo3(signature = (chunk, engine, proxy_id = 0, filter_relevant = true))]
    pub fn feed_to_engine<'py>(
        &self,
        py: Python<'py>,
        chunk: BytesLike,
        engine: &BleMeshEngine,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] proxy_id: u16,
        filter_relevant: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        let advs = py.allow_threads(|| {
            let advs = self
                .inner
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .feed_adv_reports(&chunk, filter_relevant);
            if proxy_id != 0 {
                let mut eng_st = engine.state.lock().unwrap_or_else(|e| e.into_inner());
                for adv in &advs {
                    if adv.rssi != 127 && !adv_is_empty(adv) {
                        eng_st
                            .inner
                            .observe_rssi(proxy_id, mac6_to_u64(&adv.mac), adv.rssi as i16);
                    }
                }
            }
            advs
        });
        let out = PyList::empty_bound(py);
        for adv in advs {
            if adv.rssi == 127 || adv_is_empty(&adv) {
                continue;
            }
            out.append(parsed_hci_adv_to_py(py, &adv)?)?;
        }
        Ok(out)
    }
}

#[pymethods]
impl PyMeshPduCodec {
    #[new]
    #[pyo3(signature = (net_key, app_key, iv_index = 0, uni_address = 1))]
    pub fn new(
        net_key: BytesLike,
        app_key: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] iv_index: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] uni_address: u16,
    ) -> PyResult<Self> {
        let nk: [u8; 16] = net_key
            .as_slice()
            .try_into()
            .map_err(|_| PyValueError::new_err("net_key must be 16 bytes"))?;
        let ak: [u8; 16] = app_key
            .as_slice()
            .try_into()
            .map_err(|_| PyValueError::new_err("app_key must be 16 bytes"))?;
        Ok(Self {
            keys: MeshKeySet::new(nk, ak, iv_index, uni_address),
            app_cipher: Aes128Enc::new((&ak).into()),
        })
    }

    pub fn set_iv_index(
        &mut self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] iv_index: u32,
    ) {
        self.keys.iv_index = iv_index;
    }

    #[getter]
    pub fn iv_index(&self) -> u32 {
        self.keys.iv_index
    }

    #[getter]
    pub fn nid(&self) -> u8 {
        self.keys.nid
    }

    #[getter]
    pub fn aid(&self) -> u8 {
        self.keys.aid
    }

    #[getter]
    pub fn network_id<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new_bound(py, &self.keys.network_id)
    }

    #[getter]
    pub fn beacon_key<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new_bound(py, &self.keys.beacon_key)
    }

    #[getter]
    pub fn enc_key<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new_bound(py, &self.keys.enc_key)
    }

    #[getter]
    pub fn priv_key<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        PyBytes::new_bound(py, &self.keys.priv_key)
    }

    #[pyo3(signature = (ctl, ttl, seq, src, dst, transport_pdu, is_proxy_config = false, iv_index = None))]
    #[allow(clippy::too_many_arguments)]
    pub fn encrypt_network_pdu<'py>(
        &self,
        py: Python<'py>,
        ctl: bool,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] ttl: u8,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] seq: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] src: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] dst: u16,
        transport_pdu: BytesLike,
        is_proxy_config: bool,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u32>")] iv_index: Option<u32>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let pdu = if let Some(iv) = iv_index.filter(|&v| v != self.keys.iv_index) {
            let mut k = self.keys.clone();
            k.iv_index = iv;
            rust_encrypt_network_pdu(&k, ctl, ttl, seq, src, dst, &transport_pdu, is_proxy_config)
        } else {
            rust_encrypt_network_pdu(
                &self.keys,
                ctl,
                ttl,
                seq,
                src,
                dst,
                &transport_pdu,
                is_proxy_config,
            )
        }
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &pdu))
    }

    #[pyo3(signature = (pdu, is_proxy_config = false, iv_index = None))]
    #[allow(clippy::type_complexity)]
    pub fn decrypt_network_pdu<'py>(
        &self,
        py: Python<'py>,
        pdu: BytesLike,
        is_proxy_config: bool,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u32>")] iv_index: Option<u32>,
    ) -> Option<(u32, bool, u8, u32, u16, u16, Bound<'py, PyBytes>)> {
        let dec = if let Some(iv) = iv_index.filter(|&v| v != self.keys.iv_index) {
            let mut k = self.keys.clone();
            k.iv_index = iv;
            rust_decrypt_network_pdu(&k, &pdu, is_proxy_config)
        } else {
            rust_decrypt_network_pdu(&self.keys, &pdu, is_proxy_config)
        }?;
        Some((
            dec.iv_index,
            dec.ctl,
            dec.ttl,
            dec.seq,
            dec.src,
            dec.dst,
            PyBytes::new_bound(py, &dec.transport_pdu),
        ))
    }

    #[pyo3(signature = (iv_index, seq, src, dst, access, aszmic = 0, dev_key = None))]
    #[allow(clippy::too_many_arguments)]
    pub fn encrypt_access<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] iv_index: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] seq: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] src: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] dst: u16,
        access: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] aszmic: u8,
        dev_key: Option<BytesLike>,
    ) -> PyResult<Bound<'py, PyBytes>> {
        if let Some(dk_raw) = dev_key {
            let dk: &[u8; 16] = dk_raw
                .as_slice()
                .try_into()
                .map_err(|_| PyValueError::new_err("dev_key must be 16 bytes"))?;
            let nonce = build_device_nonce(aszmic, seq, src, dst, iv_index);
            let tag_len = if aszmic != 0 { 8 } else { 4 };
            let (mut ct, tag) = maybe_allow_threads!(
                py,
                access.len(),
                aes128_ccm_encrypt(dk, &nonce, &[], &access, tag_len)
            )
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
            ct.extend_from_slice(&tag);
            return Ok(PyBytes::new_bound(py, &ct));
        }
        let ct = maybe_allow_threads!(
            py,
            access.len(),
            rust_encrypt_access_with_cipher(
                &self.app_cipher,
                iv_index,
                seq,
                src,
                dst,
                &access,
                aszmic,
            )
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok(PyBytes::new_bound(py, &ct))
    }

    #[pyo3(signature = (iv_index, seq, src, dst, enc_access, aszmic = 0, dev_key = None))]
    #[allow(clippy::too_many_arguments)]
    pub fn decrypt_access<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] iv_index: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] seq: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] src: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] dst: u16,
        enc_access: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u8>")] aszmic: u8,
        dev_key: Option<BytesLike>,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        if let Some(dk_raw) = dev_key {
            let dk: &[u8; 16] = dk_raw
                .as_slice()
                .try_into()
                .map_err(|_| PyValueError::new_err("dev_key must be 16 bytes"))?;
            let tag_len = if aszmic != 0 { 8 } else { 4 };
            if enc_access.len() <= tag_len {
                return Ok(None);
            }
            let nonce = build_device_nonce(aszmic, seq, src, dst, iv_index);
            let split = enc_access.len() - tag_len;
            return Ok(maybe_allow_threads!(
                py,
                enc_access.len(),
                aes128_ccm_decrypt(
                    dk,
                    &nonce,
                    &[],
                    &enc_access[..split],
                    &enc_access[split..],
                )
            )
            .ok()
            .map(|pt| PyBytes::new_bound(py, &pt)));
        }
        Ok(maybe_allow_threads!(
            py,
            enc_access.len(),
            rust_decrypt_access_with_cipher(
                &self.app_cipher,
                iv_index,
                seq,
                src,
                dst,
                &enc_access,
                aszmic,
            )
        )
        .map(|pt| PyBytes::new_bound(py, &pt)))
    }

    pub fn verify_beacon(&mut self, beacon: BytesLike) -> Option<u32> {
        self.keys.verify_and_apply_beacon(&beacon)
    }

    pub fn matches_proxy_service_data(&self, service_data: BytesLike) -> bool {
        self.keys.matches_proxy_service_data(&service_data)
    }
}

#[pyfunction]
pub fn has_macos_ble() -> bool {
    cfg!(target_os = "macos")
}
