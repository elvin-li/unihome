#![allow(unused_imports)]
use super::*;


#[pymethods]
impl BleMeshEngine {
    #[new]
    #[pyo3(signature = (capacity = 2048))]
    pub fn new(capacity: usize) -> Self {
        Self {
            state: Mutex::new(BleEngineState {
                inner: InnerBleEngine::new(capacity),
                mibeacon_keys: FxHashMap::default(),
                tracked_set: Arc::new(FxHashSet::default()),
                tracked_enabled: false,
            }),
        }
    }

    pub fn set_tracked_macs(&self, macs: &Bound<'_, PyAny>) -> PyResult<()> {
        let cap = macs.len().unwrap_or(0).min(MAX_TRACKED_MACS);
        let mut new_set = FxHashSet::with_capacity_and_hasher(cap, Default::default());
        for item in macs.iter()? {
            let m = extract_mac_u64(&item?)?;
            if m != 0 {
                new_set.insert(m);
            }
        }
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        st.tracked_set = Arc::new(new_set);
        st.tracked_enabled = true;
        Ok(())
    }

    pub fn add_tracked_mac(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        st.tracked_enabled = true;
        if mac != 0 {
            Arc::make_mut(&mut st.tracked_set).insert(mac);
        }
    }

    pub fn remove_tracked_mac(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) -> bool {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        if !st.tracked_set.contains(&mac) {
            return false;
        }
        Arc::make_mut(&mut st.tracked_set).remove(&mac)
    }

    pub fn clear_tracked_macs(&self) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        if !st.tracked_set.is_empty() {
            st.tracked_set = Arc::new(FxHashSet::default());
        }
        st.tracked_enabled = false;
    }

    pub fn tracked_macs_len(&self) -> usize {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .tracked_set
            .len()
    }

    #[pyo3(signature = (payload, relevant_only = false))]
    pub fn decode_esphome_raw_advs<'py>(
        &self,
        py: Python<'py>,
        payload: BytesLike,
        relevant_only: bool,
    ) -> PyResult<Bound<'py, PyList>> {
        let out = PyList::empty_bound(py);
        let tracked = {
            let st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            if !st.tracked_enabled || st.tracked_set.is_empty() {
                None
            } else {
                Some(TrackedFilter::SharedSet(Arc::clone(&st.tracked_set)))
            }
        };
        decode_esphome_advs_into_list(py, &payload, relevant_only, tracked.as_ref(), &out)?;
        Ok(out)
    }

    pub fn pin_device(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .pin_device(mac);
    }

    pub fn unpin_device(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .unpin_device(mac);
    }

    pub fn invalidate_device(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        st.inner.invalidate_device(mac);
        if let Some(kentry) = st.mibeacon_keys.get_mut(&mac) {
            kentry.max_cnt = None;
            kentry.cnt_mask = 0;
            kentry.last_seen_ms = 0;
            kentry.reboot_cnt = None;
            kentry.reboot_hits = 0;
            kentry.auth_payloads.clear();
        }
    }

    #[pyo3(signature = (mac, key, dedup_window = 8))]
    pub fn register_mibeacon_key(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
        key: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] dedup_window: usize,
    ) -> bool {
        if mac == 0 || rust_is_ph_bkey(&key) {
            return false;
        }
        let is_legacy_12 = key.len() == 12;
        let key16: [u8; 16] = if key.len() == 16 {
            key.as_slice().try_into().unwrap()
        } else if is_legacy_12 {
            let Ok(exp) = rust_expand_bkey(&key, true) else {
                return false;
            };
            let Ok(k16) = exp.as_slice().try_into() else {
                return false;
            };
            k16
        } else {
            return false;
        };
        let dedup_cap = dedup_window.clamp(2, MAX_DEDUP_WINDOW);
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(existing) = st.mibeacon_keys.get(&mac) {
            if existing.raw_key == key16
                && existing.dedup_window == dedup_cap
                && existing.is_legacy_12 == is_legacy_12
            {
                return true;
            }
        }
        let cipher = Aes128Enc::new((&key16).into());
        st.mibeacon_keys
            .insert(mac, CachedBleKey::new(cipher, key16, dedup_cap, is_legacy_12));
        st.inner.pin_device(mac);
        st.inner.invalidate_device(mac);
        true
    }

    pub fn seed_mibeacon_v4_state(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] cnt: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_ms: u64,
        payload: BytesLike,
    ) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(kentry) = st.mibeacon_keys.get_mut(&mac) {
            if kentry.is_legacy_12 {
                return;
            }
            if kentry.max_cnt.is_none() {
                kentry.seed(cnt, now_ms, &payload);
            } else {
                let (accepted, _) = kentry.accept_v4_counter(cnt, now_ms);
                if accepted && !kentry.auth_payloads.iter().any(|p| p.as_slice() == &*payload) {
                    kentry.record_payload(&payload);
                }
            }
        }
    }

    pub fn unregister_mibeacon_key(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        if st.mibeacon_keys.remove(&mac).is_some() {
            st.inner.unpin_device(mac);
            st.inner.invalidate_device(mac);
        }
    }

    pub fn clear_mibeacon_keys(&self) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        let macs: Vec<u64> = st.mibeacon_keys.keys().copied().collect();
        st.mibeacon_keys.clear();
        for mac in macs {
            st.inner.unpin_device(mac);
            st.inner.invalidate_device(mac);
        }
    }

    /// Single-FFI fused MiBeacon v4/v5 ingest (pre-decrypt payload check + ARMv8 AES-CCM + exact UniHome replay + TLV split).
    /// Returns `Some((status, mac_u64, pdid, cnt, objs_opt, registered))`:
    /// - `status == 0`: duplicate/replay (RSSI observed)
    /// - `status == 1`: authenticated & decrypted (`objs` is list of `(eid, bytes)`)
    /// - `status == 2`: bad/malformed frame
    /// - `None`: fallback to Python path (unknown/unregistered/plain/v2/mesh/auth-error).
    #[allow(clippy::type_complexity)]
    #[pyo3(signature = (proxy_id, raw, fallback_mac_u64 = 0, rssi = -75, now_ms = 0))]
    pub fn ingest_mibeacon_fast<'py>(
        &self,
        py: Python<'py>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] proxy_id: u16,
        raw: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] fallback_mac_u64: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] rssi: i16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_ms: u64,
    ) -> PyResult<Option<(u8, u64, u16, u32, Option<Bound<'py, PyList>>, bool)>> {
        let fb_ml = (fallback_mac_u64 != 0).then(|| u64_to_mac_le(fallback_mac_u64));
        let Ok(fr) = parse_mibeacon_ref(&raw, fb_ml) else {
            return Ok(Some((2, 0, 0, 0, None, false)));
        };
        if !fr.has_object || !fr.encrypted || fr.version < 4 || fr.is_mesh {
            return Ok(None);
        }
        enum PlainBuf {
            Inline([u8; 32], u8),
            Heap(Vec<u8>),
        }
        enum FastOut {
            Fallback,
            Dup(u8, u64, u16, u32, bool),
            Decrypted(u64, u16, u32, PlainBuf, bool),
        }
        let res = {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            let BleEngineState {
                ref mut inner,
                ref mut mibeacon_keys,
                ..
            } = *st;
            let Some(kentry) = mibeacon_keys.get_mut(&fr.mac_u64) else {
                if fr.mac_u64 != 0 && proxy_id != 0 {
                    inner.observe_rssi(proxy_id, fr.mac_u64, rssi);
                }
                return Ok(None);
            };
            if kentry.is_legacy_12 {
                if fr.mac_u64 != 0 && proxy_id != 0 {
                    inner.observe_rssi(proxy_id, fr.mac_u64, rssi);
                }
                return Ok(None);
            }
            let full_cnt = extract_mibeacon_full_counter_ref(&fr);
            if kentry.reboot_cnt.is_none()
                && kentry
                    .auth_payloads
                    .iter()
                    .any(|p| p.as_slice() == fr.payload)
            {
                if proxy_id != 0 {
                    inner.ingest_frame_and_check_new(proxy_id, fr.mac_u64, &raw, rssi, now_ms);
                }
                FastOut::Dup(0, fr.mac_u64, fr.product_id, full_cnt, fr.registered)
            } else if let Ok((plain, cnt)) =
                decrypt_mibeacon_ref_with_cipher(&fr, Some(&kentry.cipher), &kentry.raw_key)
            {
                let (accepted, reset_ok) = kentry.accept_v4_counter(cnt, now_ms);
                if !accepted {
                    if proxy_id != 0 {
                        inner.observe_rssi(proxy_id, fr.mac_u64, rssi);
                    }
                    FastOut::Dup(0, fr.mac_u64, fr.product_id, cnt, fr.registered)
                } else {
                    if reset_ok {
                        inner.invalidate_device(fr.mac_u64);
                    }
                    kentry.record_payload(fr.payload);
                    if proxy_id != 0 {
                        inner.ingest_frame_and_check_new(proxy_id, fr.mac_u64, &raw, rssi, now_ms);
                    }
                    let pbuf = if plain.len() <= 32 {
                        let mut arr = [0u8; 32];
                        arr[..plain.len()].copy_from_slice(&plain);
                        PlainBuf::Inline(arr, plain.len() as u8)
                    } else {
                        PlainBuf::Heap(plain.into_vec())
                    };
                    FastOut::Decrypted(fr.mac_u64, fr.product_id, cnt, pbuf, fr.registered)
                }
            } else {
                FastOut::Fallback
            }
        };
        match res {
            FastOut::Fallback => Ok(None),
            FastOut::Dup(s, mac_u64, pdid, cnt, reg) => Ok(Some((s, mac_u64, pdid, cnt, None, reg))),
            FastOut::Decrypted(mac_u64, pdid, cnt, plain, reg) => {
                let plain_slice = match &plain {
                    PlainBuf::Inline(arr, len) => &arr[..*len as usize],
                    PlainBuf::Heap(v) => v.as_slice(),
                };
                let objs = parse_mibeacon_objects_ref(plain_slice, true);
                let out = PyList::empty_bound(py);
                for (eid, edata) in objs {
                    out.append((eid, PyBytes::new_bound(py, edata)))?;
                }
                Ok(Some((1, mac_u64, pdid, cnt, Some(out), reg)))
            }
        }
    }

    pub fn ingest_frame_and_check_new(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] proxy_id: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
        frame_bytes: BytesLike,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] rssi: i16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_ms: u64,
    ) -> bool {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .ingest_frame_and_check_new(proxy_id, mac, &frame_bytes, rssi, now_ms)
    }

    pub fn ingest_and_check_new(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] proxy_id: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] pkt_id: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] rssi: i16,
    ) -> bool {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .ingest_and_check_new(proxy_id, mac, pkt_id, rssi)
    }

    pub fn observe_rssi(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] proxy_id: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] rssi: i16,
    ) {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .observe_rssi(proxy_id, mac, rssi);
    }

    #[pyo3(signature = (mac, current_proxy = None, hysteresis_db = 5))]
    pub fn resolve_nearest_proxy(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u16>")] current_proxy: Option<u16>,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] hysteresis_db: i16,
    ) -> Option<u16> {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .resolve_nearest_proxy(mac, current_proxy, hysteresis_db)
    }

    pub fn proxy_rssi_map(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) -> Vec<(u16, i32)> {
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .proxy_rssi_map(mac)
    }

    #[pyo3(signature = (current_proxies = None, hysteresis_db = 5))]
    pub fn resolve_nearest_proxies(
        &self,
        current_proxies: Option<HashMap<u64, u16>>,
        hysteresis_db: i16,
    ) -> Vec<(u64, u16, i32)> {
        let fx: Option<FxHashMap<u64, u16>> = current_proxies.map(|m| m.into_iter().collect());
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .resolve_nearest_proxies(fx.as_ref(), hysteresis_db)
    }

    #[pyo3(signature = (hysteresis_db = 5, current_proxies = None))]
    pub fn all_nearest_proxies(
        &self,
        hysteresis_db: i16,
        current_proxies: Option<HashMap<u64, u16>>,
    ) -> Vec<(u64, u16, i32)> {
        let fx: Option<FxHashMap<u64, u16>> = current_proxies.map(|m| m.into_iter().collect());
        self.state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .resolve_nearest_proxies(fx.as_ref(), hysteresis_db)
    }

    pub fn decrypt_mibeacon<'py>(
        &self,
        py: Python<'py>,
        key: BytesLike,
        nonce: BytesLike,
        aad: BytesLike,
        ciphertext: BytesLike,
        tag: BytesLike,
    ) -> PyResult<Option<Bound<'py, PyBytes>>> {
        if key.len() != 16 || nonce.len() != 12 || tag.len() != 4 {
            return Ok(None);
        }
        let key16: &[u8; 16] = key.as_slice().try_into().unwrap();
        let out = maybe_allow_threads!(
            py,
            ciphertext.len(),
            aes128_ccm_decrypt(key16, &nonce, &aad, &ciphertext, &tag).ok()
        );
        Ok(out.map(|b| PyBytes::new_bound(py, &b)))
    }

    pub fn stats<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let st = self
            .state
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .inner
            .stats();
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "total_packets", st.total_packets);
        dict_set!(py, d, "duplicate_packets", st.duplicate_packets);
        dict_set!(py, d, "unique_packets", st.unique_packets);
        dict_set!(py, d, "tracked_devices", st.tracked_devices);
        dict_set!(py, d, "capacity", st.capacity);
        dict_set!(py, d, "pinned_devices", st.pinned_devices);
        dict_set!(py, d, "evicted_devices", st.evicted_devices);
        let rate = if st.total_packets > 0 {
            ((st.duplicate_packets as f64) * 1000.0 / (st.total_packets as f64)).round() / 10.0
        } else {
            0.0
        };
        dict_set!(py, d, "duplicate_intercept_rate_pct", rate);
        Ok(d)
    }

    pub fn reset(&self) {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        st.inner.reset();
        st.mibeacon_keys.clear();
        if !st.tracked_set.is_empty() {
            st.tracked_set = Arc::new(FxHashSet::default());
        }
        st.tracked_enabled = false;
    }
}

#[pyfunction]
#[pyo3(signature = (raw, fallback_mac_u64 = 0))]
pub fn extract_fe95_dedup_fields(
    raw: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] fallback_mac_u64: u64,
) -> Option<(u16, u8, u16, u8, u64, u16, bool, bool, bool, bool, u16)> {
    rust_extract_fe95(&raw, fallback_mac_u64).map(|f| {
        (
            f.frame_ctrl,
            f.version,
            f.product_id,
            f.frame_cnt,
            f.mac_u64,
            f.pkt_id,
            f.encrypted,
            f.has_object,
            f.is_mesh,
            f.registered,
            f.mesh_info,
        )
    })
}

#[pyfunction]
#[pyo3(signature = (raw, bindkey, fallback_mac = None))]
pub fn parse_and_decrypt_mibeacon<'py>(
    py: Python<'py>,
    raw: BytesLike,
    bindkey: BytesLike,
    fallback_mac: Option<&str>,
) -> PyResult<Bound<'py, PyTuple>> {
    let (frame, plain, cnt) = maybe_allow_threads!(py, raw.len(), {
        (|| -> Result<_, String> {
            let f = parse_mibeacon(&raw, fallback_mac).map_err(|e| e.to_string())?;
            let (p, c) = decrypt_mibeacon_frame(&f, &bindkey).map_err(|e| e.to_string())?;
            Ok((f, p, c))
        })()
    })
    .map_err(PyValueError::new_err)?;
    let elems: [PyObject; 14] = [
        frame.version.into_py(py),
        frame.frame_ctrl.into_py(py),
        frame.product_id.into_py(py),
        frame.frame_cnt.into_py(py),
        frame.mac.into_py(py),
        frame.encrypted.into_py(py),
        frame.has_object.into_py(py),
        frame.is_mesh.into_py(py),
        frame.registered.into_py(py),
        frame.auth_mode.into_py(py),
        frame.capability.into_py(py),
        frame.mesh_info.into_py(py),
        PyBytes::new_bound(py, &plain).into_py(py),
        cnt.into_py(py),
    ];
    Ok(PyTuple::new_bound(py, elems))
}

#[pyfunction]
pub fn decrypt_mibeacon_v2_ctr<'py>(
    py: Python<'py>,
    key: BytesLike,
    nonce13: BytesLike,
    data: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    if key.len() != 16 || nonce13.len() != 13 {
        return Err(PyValueError::new_err("expected 16-byte key and 13-byte nonce"));
    }
    if data.len() > 65535 * 16 {
        return Err(PyValueError::new_err("MiBeacon v2 CTR payload exceeds 65535 AES blocks"));
    }
    let key16: &[u8; 16] = key.as_slice().try_into().unwrap();
    let n13: &[u8; 13] = nonce13.as_slice().try_into().unwrap();
    let plain = maybe_allow_threads!(py, data.len(), ccm_keystream_xor(key16, n13, &data));
    Ok(PyBytes::new_bound(py, &plain))
}

#[pyfunction]
#[pyo3(signature = (plain, stop_on_zero_len = true))]
pub fn parse_mibeacon_objects<'py>(
    py: Python<'py>,
    plain: BytesLike,
    stop_on_zero_len: bool,
) -> PyResult<Bound<'py, PyList>> {
    let items = rust_parse_objs(&plain, stop_on_zero_len);
    let out = PyList::empty_bound(py);
    for (eid, data) in items {
        out.append((eid, PyBytes::new_bound(py, &data)))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn has_relevant_ble_ad(raw: BytesLike) -> bool {
    rust_has_rel(&raw)
}

impl TrackedFilter {
    #[inline]
    pub(super) fn contains(&self, addr: u64) -> bool {
        match self {
            Self::Small(v) => v.contains(&addr),
            Self::Set(s) => s.contains(&addr),
            Self::SharedSet(s) => s.contains(&addr),
        }
    }
}

pub(super) fn extract_tracked_filter(obj: &Bound<'_, PyAny>) -> PyResult<Option<TrackedFilter>> {
    let hint = obj.len().unwrap_or(0).min(MAX_TRACKED_MACS);
    if hint > 16 {
        let mut set = FxHashSet::with_capacity_and_hasher(hint, Default::default());
        for item in obj.iter()? {
            set.insert(extract_mac_u64(&item?)?);
        }
        return Ok(if set.is_empty() { None } else { Some(TrackedFilter::Set(set)) });
    }
    let mut vec = Vec::with_capacity(hint);
    for item in obj.iter()? {
        vec.push(extract_mac_u64(&item?)?);
    }
    Ok(if vec.is_empty() {
        None
    } else if vec.len() > 16 {
        Some(TrackedFilter::Set(vec.into_iter().collect()))
    } else {
        Some(TrackedFilter::Small(vec))
    })
}

pub(super) fn decode_esphome_advs_into_list<'py>(
    py: Python<'py>,
    payload: &[u8],
    relevant_only: bool,
    tracked: Option<&TrackedFilter>,
    out: &Bound<'py, PyList>,
) -> PyResult<()> {
    match tracked {
        None => {
            if payload.len() >= crate::py_util::GIL_RELEASE_MIN_BYTES {
                let items = py.allow_threads(|| decode_esphome_raw_advs_ref(payload, relevant_only));
                for adv in items {
                    out.append((
                        adv.address,
                        adv.rssi,
                        adv.address_type,
                        PyBytes::new_bound(py, adv.data),
                    ))?;
                }
            } else {
                let mut err: PyResult<()> = Ok(());
                for_each_esphome_raw_adv(payload, relevant_only, |adv| {
                    if err.is_ok() {
                        if let Err(e) = out.append((
                            adv.address,
                            adv.rssi,
                            adv.address_type,
                            PyBytes::new_bound(py, adv.data),
                        )) {
                            err = Err(e);
                        }
                    }
                });
                err?;
            }
        }
        Some(filter) => {
            if payload.len() >= crate::py_util::GIL_RELEASE_MIN_BYTES {
                let items = py.allow_threads(|| {
                    let mut kept = Vec::new();
                    for_each_esphome_raw_adv(payload, false, |adv| {
                        let keep = filter.contains(adv.address)
                            || (!relevant_only || (!adv.data.is_empty() && rust_has_rel(adv.data)));
                        if keep {
                            kept.push(adv);
                        }
                    });
                    kept
                });
                for adv in items {
                    out.append((
                        adv.address,
                        adv.rssi,
                        adv.address_type,
                        PyBytes::new_bound(py, adv.data),
                    ))?;
                }
            } else {
                let mut err: PyResult<()> = Ok(());
                for_each_esphome_raw_adv(payload, false, |adv| {
                    if err.is_ok() {
                        let keep = filter.contains(adv.address)
                            || (!relevant_only || (!adv.data.is_empty() && rust_has_rel(adv.data)));
                        if keep {
                            if let Err(e) = out.append((
                                adv.address,
                                adv.rssi,
                                adv.address_type,
                                PyBytes::new_bound(py, adv.data),
                            )) {
                                err = Err(e);
                            }
                        }
                    }
                });
                err?;
            }
        }
    }
    Ok(())
}

#[pyfunction]
#[pyo3(signature = (payload, relevant_only = false, tracked_u64s = None))]
pub fn decode_esphome_raw_advs<'py>(
    py: Python<'py>,
    payload: BytesLike,
    relevant_only: bool,
    tracked_u64s: Option<Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty_bound(py);
    let tracked = match tracked_u64s {
        Some(obj) if !obj.is_none() => extract_tracked_filter(&obj)?,
        _ => None,
    };
    decode_esphome_advs_into_list(py, &payload, relevant_only, tracked.as_ref(), &out)?;
    Ok(out)
}

#[pyfunction]
pub fn aes_ecb<'py>(py: Python<'py>, key: BytesLike, data: BytesLike) -> PyResult<Bound<'py, PyBytes>> {
    if key.len() != 16 {
        return Err(PyValueError::new_err("AES-128-ECB key must be 16 bytes"));
    }
    let key16: &[u8; 16] = key.as_slice().try_into().unwrap();
    if data.len() == 16 {
        let b16: &[u8; 16] = data.as_slice().try_into().unwrap();
        let out = aes128_ecb_encrypt(key16, b16);
        return Ok(PyBytes::new_bound(py, &out));
    }
    let out = maybe_allow_threads!(py, data.len(), aes128_ecb_encrypt_raw(key16, &data))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}
