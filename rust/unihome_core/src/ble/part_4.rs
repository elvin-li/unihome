#![allow(unused_imports)]
use super::*;


#[pymethods]
impl PyMeshHealthEngine {
    #[new]
    #[pyo3(signature = (
        min_silence_timeout_s = 15.0,
        max_silence_timeout_s = 180.0,
        fallback_silence_timeout_s = 60.0,
        unknown_silence_timeout_s = 180.0,
        ema_alpha = 0.25,
        ema_min_interval_s = 5.0,
        ema_max_interval_s = 90.0,
        silence_multiplier = 3.0,
        direct_jitter_max_s = 5.0,
        fallback_jitter_max_s = 15.0,
        probe_timeout_s = 2.5,
        min_probe_timeout_s = 1.2,
        max_probe_timeout_s = 4.5,
        probe_max_retries = 2,
        retry_backoff_base_s = 0.6,
        offline_backoff_s = 180.0,
        unverified_offline_timeout_s = 900.0,
        battery_timeout_s = 86400.0
    ))]
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        min_silence_timeout_s: f64,
        max_silence_timeout_s: f64,
        fallback_silence_timeout_s: f64,
        unknown_silence_timeout_s: f64,
        ema_alpha: f64,
        ema_min_interval_s: f64,
        ema_max_interval_s: f64,
        silence_multiplier: f64,
        direct_jitter_max_s: f64,
        fallback_jitter_max_s: f64,
        probe_timeout_s: f64,
        min_probe_timeout_s: f64,
        max_probe_timeout_s: f64,
        probe_max_retries: u32,
        retry_backoff_base_s: f64,
        offline_backoff_s: f64,
        unverified_offline_timeout_s: f64,
        battery_timeout_s: f64,
    ) -> Self {
        let cfg = mesh_core::health::HealthEngineConfig {
            min_silence_timeout_s,
            max_silence_timeout_s,
            fallback_silence_timeout_s,
            unknown_silence_timeout_s,
            ema_alpha,
            ema_min_interval_s,
            ema_max_interval_s,
            silence_multiplier,
            direct_jitter_max_s,
            fallback_jitter_max_s,
            probe_timeout_s,
            min_probe_timeout_s,
            max_probe_timeout_s,
            probe_max_retries,
            retry_backoff_base_s,
            offline_backoff_s,
            unverified_offline_timeout_s,
            battery_timeout_s,
        };
        Self {
            inner: Mutex::new(mesh_core::health::MeshHealthEngine::new(cfg)),
        }
    }

    pub fn len(&self) -> usize {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).len()
    }

    #[pyo3(signature = (did, power_source, now, grace_until = 0.0, jitter_s = 0.0, initial_online = true))]
    pub fn register(
        &self,
        did: &str,
        power_source: &str,
        now: f64,
        grace_until: f64,
        jitter_s: f64,
        initial_online: bool,
    ) {
        let ps = mesh_core::health::MeshPowerSource::from_str_code(power_source);
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .register(did, ps, now, grace_until, jitter_s, initial_online);
    }

    pub fn unregister(&self, did: &str) -> bool {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).unregister(did)
    }

    pub fn state_of(&self, did: &str) -> Option<&'static str> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .get(did)
            .map(|r| r.state.as_str())
    }

    #[pyo3(signature = (did, siid, piid, verified = false))]
    pub fn register_probe_candidate(&self, did: &str, siid: u32, piid: u32, verified: bool) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .register_probe_candidate(did, siid, piid, verified);
    }

    pub fn select_probe_command(&self, did: &str) -> Option<(u32, u32, bool, u32, u32)> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .select_probe_command(did)
            .map(|c| (c.siid, c.piid, c.verified, c.success_count, c.fail_count))
    }

    pub fn record_beacon(&self, did: &str, now: f64) -> bool {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).record_beacon(did, now)
    }

    #[pyo3(signature = (did, now, rtt_ms = None, cmd = None))]
    pub fn record_trusted(
        &self,
        did: &str,
        now: f64,
        rtt_ms: Option<f64>,
        cmd: Option<(u32, u32)>,
    ) -> bool {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record_trusted(did, now, rtt_ms, cmd)
    }

    #[pyo3(signature = (did, now, cmd = None))]
    pub fn record_probe_no_response(
        &self,
        did: &str,
        now: f64,
        cmd: Option<(u32, u32, bool)>,
    ) -> Option<bool> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record_probe_no_response(did, now, cmd)
    }

    pub fn evaluate_due(&self, now: f64) -> (Vec<String>, Vec<String>) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).evaluate_due(now)
    }
}

#[pyfunction]
#[pyo3(signature = (data_type, payload, att_mtu = 23))]
pub fn rdt_pack_frames<'py>(
    py: Python<'py>,
    data_type: u8,
    payload: BytesLike,
    att_mtu: usize,
) -> PyResult<Bound<'py, PyList>> {
    let frames = mesh_core::mesh_provision::rdt_pack_frames(data_type, &payload, att_mtu);
    let out = PyList::empty_bound(py);
    for f in frames {
        out.append(PyBytes::new_bound(py, &f))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn rdt_encode_ack<'py>(py: Python<'py>, ack_code: u8) -> Bound<'py, PyBytes> {
    let ack = mesh_core::mesh_provision::rdt_encode_ack(ack_code);
    PyBytes::new_bound(py, &ack)
}

#[pymethods]
impl PyRdtReassembler {
    #[new]
    pub fn new() -> Self {
        Self {
            inner: Mutex::new(mesh_core::mesh_provision::RdtReassembler::default()),
        }
    }

    pub fn reset(&self) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).reset();
    }

    pub fn feed<'py>(
        &self,
        py: Python<'py>,
        pkt: BytesLike,
    ) -> Option<(u8, Bound<'py, PyBytes>)> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .feed(&pkt)
            .map(|(dt, buf)| (dt, PyBytes::new_bound(py, &buf)))
    }
}

#[pyfunction]
pub fn encrypt_provision_data<'py>(
    py: Python<'py>,
    static_oob: BytesLike,
    plaintext: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    let oob: &[u8; 16] = static_oob
        .as_slice()
        .try_into()
        .map_err(|_| PyValueError::new_err("static_oob must be 16 bytes"))?;
    let out = maybe_allow_threads!(
        py,
        plaintext.len(),
        mesh_core::mesh_provision::encrypt_provision_data(oob, &plaintext)
    )
    .map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok(PyBytes::new_bound(py, &out))
}

#[pyfunction]
pub fn decrypt_provision_data<'py>(
    py: Python<'py>,
    static_oob: BytesLike,
    ciphertext: BytesLike,
) -> Option<Bound<'py, PyBytes>> {
    let oob: &[u8; 16] = static_oob.as_slice().try_into().ok()?;
    maybe_allow_threads!(
        py,
        ciphertext.len(),
        mesh_core::mesh_provision::decrypt_provision_data(oob, &ciphertext)
    )
    .ok()
    .map(|pt| PyBytes::new_bound(py, &pt))
}

#[pyfunction]
pub fn compute_provision_auth(static_oob: BytesLike) -> PyResult<String> {
    if static_oob.len() != 16 {
        return Err(PyValueError::new_err("static_oob must be 16 bytes"));
    }
    let digest = mesh_core::crypto::sha256_bytes(&static_oob);
    let mut out = String::with_capacity(32);
    for &b in &digest[..16] {
        use std::fmt::Write as _;
        let _ = write!(&mut out, "{b:02x}");
    }
    Ok(out)
}

#[pyfunction]
pub fn derive_provision_device_key<'py>(
    py: Python<'py>,
    static_oob: BytesLike,
    seed: BytesLike,
) -> PyResult<Bound<'py, PyBytes>> {
    if static_oob.len() != 16 {
        return Err(PyValueError::new_err("static_oob must be 16 bytes"));
    }
    if seed.len() != 16 {
        return Err(PyValueError::new_err("seed must be 16 bytes"));
    }
    let mut buf = [0u8; 32];
    buf[..16].copy_from_slice(&seed);
    buf[16..32].copy_from_slice(&static_oob);
    let digest = mesh_core::crypto::sha256_bytes(&buf);
    let mut dk = [0u8; 16];
    for i in 0..16 {
        dk[i] = digest[i] ^ digest[31 - i];
    }
    Ok(PyBytes::new_bound(py, &dk))
}

#[cfg(feature = "mesh-runtime")]
#[pyfunction]
#[pyo3(signature = (eid, edata, model = ""))]
pub fn decode_mibeacon_eid<'py>(
    py: Python<'py>,
    eid: u16,
    edata: BytesLike,
    model: &str,
) -> PyResult<Bound<'py, PyList>> {
    let items = mesh_proto::mibeacon::decode_mibeacon_eid(eid, &edata, model);
    let out = PyList::empty_bound(py);
    for it in items {
        let py_v: PyObject = match it.val {
            mesh_proto::mibeacon::EidVal::Str(s) => s.as_ref().into_py(py),
            mesh_proto::mibeacon::EidVal::Int(i) => i.into_py(py),
            mesh_proto::mibeacon::EidVal::Float(f) => f.into_py(py),
        };
        out.append(PyTuple::new_bound(
            py,
            [
                it.key.into_py(py),
                py_v,
                it.component.into_py(py),
                it.meta_kind.into_py(py),
            ],
        ))?;
    }
    Ok(out)
}

#[cfg(feature = "mesh-runtime")]
#[pyfunction]
pub fn proximity_normalize_proxy_key(raw: &str) -> String {
    mesh_proto::proximity::normalize_proxy_key(raw)
}

#[cfg(feature = "mesh-runtime")]
#[pyfunction]
pub fn proximity_normalize_room_key(name: &str) -> String {
    mesh_proto::proximity::normalize_room_key(name)
}

#[cfg(feature = "mesh-runtime")]
#[pyfunction]
pub fn proximity_canonicalize_room_name(candidate: &str, known_rooms: Vec<String>) -> String {
    mesh_proto::proximity::canonicalize_room_name(candidate, &known_rooms)
}

#[cfg(feature = "mesh-runtime")]
#[pyfunction]
pub fn proximity_infer_nearest_room(
    target_key: &str,
    proxy_scores: Vec<(String, f64)>,
    proxy_rooms: Vec<(String, String)>,
    peers: Vec<(String, String, Vec<(String, f64)>)>,
    known_rooms: Vec<String>,
) -> Option<(String, String)> {
    let samples: Vec<mesh_proto::proximity::PeerRoomSample> = peers
        .into_iter()
        .map(|(key, room, proxy_rssi)| mesh_proto::proximity::PeerRoomSample {
            key,
            room,
            proxy_rssi,
        })
        .collect();
    mesh_proto::proximity::infer_nearest_room(
        target_key,
        &proxy_scores,
        &proxy_rooms,
        &samples,
        &known_rooms,
    )
}

#[cfg(feature = "mesh-runtime")]
#[pyfunction]
pub fn proximity_infer_proxy_room(
    proxy_aliases: Vec<String>,
    peers: Vec<(String, String, Vec<(String, f64)>)>,
    forward_hits: Vec<(String, f64)>,
    known_rooms: Vec<String>,
) -> Option<(String, String)> {
    let samples: Vec<mesh_proto::proximity::PeerRoomSample> = peers
        .into_iter()
        .map(|(key, room, proxy_rssi)| mesh_proto::proximity::PeerRoomSample {
            key,
            room,
            proxy_rssi,
        })
        .collect();
    mesh_proto::proximity::infer_proxy_room_from_peers(
        &proxy_aliases,
        &samples,
        &forward_hits,
        &known_rooms,
    )
}

#[pymethods]
impl PyProxyLinkScorer {
    #[new]
    #[pyo3(signature = (ewma_alpha = 0.30, stale_after_s = 300.0))]
    pub fn new(ewma_alpha: f64, stale_after_s: f64) -> Self {
        Self {
            inner: Mutex::new(mesh_core::health::ProxyLinkScorer::new(ewma_alpha, stale_after_s)),
        }
    }

    #[pyo3(signature = (device_id, proxy_id, rssi_dbm, room_hint = "", now_s = 0.0))]
    pub fn record_rx(&self, device_id: &str, proxy_id: &str, rssi_dbm: i16, room_hint: &str, now_s: f64) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record_rx(device_id, proxy_id, rssi_dbm, room_hint, now_s);
    }

    pub fn record_tx_ack(&self, device_id: &str, proxy_id: &str, ack_ok: bool) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record_tx_ack(device_id, proxy_id, ack_ok);
    }

    #[pyo3(signature = (device_id, now_s, usable_proxies = None))]
    pub fn select_best_proxies(
        &self,
        device_id: &str,
        now_s: f64,
        usable_proxies: Option<Vec<String>>,
    ) -> (Option<String>, Option<String>) {
        let guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        match usable_proxies {
            Some(ref allow) if allow.len() > 8 => {
                let set: FxHashSet<&str> = allow.iter().map(String::as_str).collect();
                guard.select_best_proxies(device_id, now_s, |p| set.contains(p))
            }
            Some(ref allow) => guard.select_best_proxies(device_id, now_s, |p| allow.iter().any(|x| x == p)),
            None => guard.select_best_proxies(device_id, now_s, |_| true),
        }
    }

    #[pyo3(signature = (now_s, weak_rssi_dbm = -85.0))]
    pub fn detect_blindspots<'py>(
        &self,
        py: Python<'py>,
        now_s: f64,
        weak_rssi_dbm: f64,
    ) -> PyResult<Bound<'py, PyList>> {
        let spots = self
            .inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .detect_blindspots(now_s, weak_rssi_dbm);
        let mut items = Vec::with_capacity(spots.len());
        for s in spots {
            let d = PyDict::new_bound(py);
            crate::py_util::dict_set!(py, d, "device_id", s.device_id);
            crate::py_util::dict_set!(py, d, "room_hint", s.room_hint);
            crate::py_util::dict_set!(py, d, "sole_proxy_id", s.sole_proxy_id);
            crate::py_util::dict_set!(py, d, "best_rssi_dbm", s.best_rssi_dbm);
            crate::py_util::dict_set!(py, d, "proxy_count", s.proxy_count);
            items.push(d.into_py(py));
        }
        Ok(PyList::new_bound(py, items))
    }
}

#[pyfunction]
#[pyo3(signature = (reported_pct, voltage_mv = None, ambient_temp_c = None, drain_pct_per_day = None))]
pub fn evaluate_coin_cell_health_py<'py>(
    py: Python<'py>,
    reported_pct: u8,
    voltage_mv: Option<u16>,
    ambient_temp_c: Option<f32>,
    drain_pct_per_day: Option<f32>,
) -> PyResult<Bound<'py, PyDict>> {
    let rep = mesh_core::health::evaluate_coin_cell_health(
        reported_pct,
        voltage_mv,
        ambient_temp_c,
        drain_pct_per_day,
    );
    let status_str = match rep.status {
        mesh_core::health::BatteryHealthStatus::Healthy => "healthy",
        mesh_core::health::BatteryHealthStatus::ColdSag => "cold_sag",
        mesh_core::health::BatteryHealthStatus::LowSoon => "low_soon",
        mesh_core::health::BatteryHealthStatus::ReplaceNow => "replace_now",
    };
    let d = PyDict::new_bound(py);
    crate::py_util::dict_set!(py, d, "status", status_str);
    crate::py_util::dict_set!(py, d, "compensated_pct", rep.compensated_pct);
    crate::py_util::dict_set!(py, d, "estimated_days_left", rep.estimated_days_left);
    Ok(d)
}

fn passive_frame_to_py<'py>(
    py: Python<'py>,
    f: mesh_core::PassiveBleFrame,
) -> PyResult<Bound<'py, PyTuple>> {
    let mut rd_items: Vec<PyObject> = Vec::with_capacity(f.readings.len());
    for r in f.readings {
        let v_py: PyObject = match r.value {
            mesh_core::PassiveBleVal::Bool(b) => b.into_py(py),
            mesh_core::PassiveBleVal::Int(i) => i.into_py(py),
            mesh_core::PassiveBleVal::Float(fv) => fv.into_py(py),
        };
        let pair = PyTuple::new_bound(py, &[r.key.into_py(py), v_py]);
        rd_items.push(pair.into_py(py));
    }
    let readings_py = PyTuple::new_bound(py, rd_items);
    Ok(PyTuple::new_bound(
        py,
        &[
            f.mac.into_py(py),
            f.brand.into_py(py),
            f.model.into_py(py),
            f.protocol.into_py(py),
            f.frame_cnt.into_py(py),
            readings_py.into_py(py),
            f.encrypted.into_py(py),
        ],
    ))
}

#[pyfunction]
pub fn normalize_passive_mac_py(mac: &str) -> Option<String> {
    mesh_core::normalize_passive_mac(mac)
}

#[pyfunction]
#[pyo3(signature = (raw, fallback_mac = ""))]
pub fn decode_qingping_py<'py>(
    py: Python<'py>,
    raw: BytesLike,
    fallback_mac: &str,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    match mesh_core::decode_qingping(&raw, fallback_mac) {
        Some(f) => Ok(Some(passive_frame_to_py(py, f)?)),
        None => Ok(None),
    }
}

#[pyfunction]
#[pyo3(signature = (raw, fallback_mac = ""))]
pub fn decode_atc_pvvx_py<'py>(
    py: Python<'py>,
    raw: BytesLike,
    fallback_mac: &str,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    match mesh_core::decode_atc_pvvx(&raw, fallback_mac) {
        Some(f) => Ok(Some(passive_frame_to_py(py, f)?)),
        None => Ok(None),
    }
}

#[pyfunction]
#[pyo3(signature = (service_data = None, manufacturer_data = None, mac = ""))]
pub fn decode_switchbot_py<'py>(
    py: Python<'py>,
    service_data: Option<BytesLike>,
    manufacturer_data: Option<BytesLike>,
    mac: &str,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let svc_ref = service_data.as_deref();
    let mfr_ref = manufacturer_data.as_deref();
    match mesh_core::decode_switchbot(svc_ref, mfr_ref, mac) {
        Some(f) => Ok(Some(passive_frame_to_py(py, f)?)),
        None => Ok(None),
    }
}

#[pyfunction]
#[pyo3(signature = (mac, qp = None, atc = None, sb_svc = None, sb_mfr = None))]
pub fn decode_passive_ble_adv_py<'py>(
    py: Python<'py>,
    mac: &str,
    qp: Option<BytesLike>,
    atc: Option<BytesLike>,
    sb_svc: Option<BytesLike>,
    sb_mfr: Option<BytesLike>,
) -> PyResult<Bound<'py, PyList>> {
    let mut svc_vec: Vec<(u16, &[u8])> = Vec::with_capacity(3);
    if let Some(ref b) = qp {
        svc_vec.push((mesh_core::QINGPING_UUID16, b.as_slice()));
    }
    if let Some(ref b) = atc {
        svc_vec.push((mesh_core::ATC_PVVX_UUID16, b.as_slice()));
    }
    if let Some(ref b) = sb_svc {
        svc_vec.push((mesh_core::SWITCHBOT_UUID16, b.as_slice()));
    }
    let mut mfr_vec: Vec<(u16, &[u8])> = Vec::with_capacity(1);
    if let Some(ref b) = sb_mfr {
        mfr_vec.push((mesh_core::SWITCHBOT_MFR_ID, b.as_slice()));
    }
    let frames = mesh_core::decode_passive_ble_adv(mac, &svc_vec, &mfr_vec);
    let out = PyList::empty_bound(py);
    for f in frames {
        out.append(passive_frame_to_py(py, f)?)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn decode_passive_ble_raw_ad_py<'py>(
    py: Python<'py>,
    mac: &str,
    raw_ad: BytesLike,
) -> PyResult<Bound<'py, PyList>> {
    let frames = mesh_core::decode_passive_ble_raw_ad(mac, &raw_ad);
    let out = PyList::empty_bound(py);
    for f in frames {
        out.append(passive_frame_to_py(py, f)?)?;
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<BleMeshEngine>()?;
    m.add_class::<PyHciTapDecoder>()?;
    m.add_class::<PyMeshPduCodec>()?;
    #[cfg(feature = "mesh-runtime")]
    m.add_class::<PyMeshRuntimeCore>()?;
    m.add_class::<MacosBleScanner>()?;
    m.add_function(wrap_pyfunction!(has_macos_ble, m)?)?;
    m.add_function(wrap_pyfunction!(extract_fe95_dedup_fields, m)?)?;
    m.add_function(wrap_pyfunction!(parse_and_decrypt_mibeacon, m)?)?;
    m.add_function(wrap_pyfunction!(decrypt_mibeacon_v2_ctr, m)?)?;
    m.add_function(wrap_pyfunction!(parse_mibeacon_objects, m)?)?;
    m.add_function(wrap_pyfunction!(has_relevant_ble_ad, m)?)?;
    m.add_function(wrap_pyfunction!(parse_ble_ad_ltv, m)?)?;
    m.add_function(wrap_pyfunction!(parse_hci_le_adv_reports, m)?)?;
    m.add_function(wrap_pyfunction!(decode_esphome_raw_advs, m)?)?;
    m.add_function(wrap_pyfunction!(aes_ecb, m)?)?;
    m.add_function(wrap_pyfunction!(aes_cmac, m)?)?;
    m.add_function(wrap_pyfunction!(aes_ccm_encrypt, m)?)?;
    m.add_function(wrap_pyfunction!(aes_ccm_decrypt, m)?)?;
    m.add_function(wrap_pyfunction!(py_mesh_s1, m)?)?;
    m.add_function(wrap_pyfunction!(py_mesh_k1, m)?)?;
    m.add_function(wrap_pyfunction!(py_mesh_k2, m)?)?;
    m.add_function(wrap_pyfunction!(py_mesh_k3, m)?)?;
    m.add_function(wrap_pyfunction!(py_mesh_k4, m)?)?;
    m.add_function(wrap_pyfunction!(py_derive_identity_key, m)?)?;
    m.add_function(wrap_pyfunction!(py_derive_beacon_key, m)?)?;
    m.add_function(wrap_pyfunction!(verify_secure_network_beacon, m)?)?;
    m.add_function(wrap_pyfunction!(sar_encode, m)?)?;
    m.add_function(wrap_pyfunction!(rgb_to_hsl16, m)?)?;
    m.add_function(wrap_pyfunction!(expand_legacy_beaconkey, m)?)?;
    m.add_function(wrap_pyfunction!(is_placeholder_beaconkey, m)?)?;
    m.add_class::<PyMeshHealthEngine>()?;
    m.add_class::<PyRdtReassembler>()?;
    m.add_class::<PyProxyLinkScorer>()?;
    m.add_function(wrap_pyfunction!(evaluate_coin_cell_health_py, m)?)?;
    m.add_function(wrap_pyfunction!(normalize_passive_mac_py, m)?)?;
    m.add_function(wrap_pyfunction!(decode_qingping_py, m)?)?;
    m.add_function(wrap_pyfunction!(decode_atc_pvvx_py, m)?)?;
    m.add_function(wrap_pyfunction!(decode_switchbot_py, m)?)?;
    m.add_function(wrap_pyfunction!(decode_passive_ble_adv_py, m)?)?;
    m.add_function(wrap_pyfunction!(decode_passive_ble_raw_ad_py, m)?)?;
    m.add_function(wrap_pyfunction!(bthome_parse_service_data, m)?)?;
    m.add_function(wrap_pyfunction!(bthome_resolve_mac_be, m)?)?;
    m.add_function(wrap_pyfunction!(mesh_health_percentile, m)?)?;
    m.add_function(wrap_pyfunction!(mesh_health_silence_timeout, m)?)?;
    m.add_function(wrap_pyfunction!(mesh_health_probe_timeout, m)?)?;
    m.add_function(wrap_pyfunction!(rdt_pack_frames, m)?)?;
    m.add_function(wrap_pyfunction!(rdt_encode_ack, m)?)?;
    m.add_function(wrap_pyfunction!(encrypt_provision_data, m)?)?;
    m.add_function(wrap_pyfunction!(decrypt_provision_data, m)?)?;
    m.add_function(wrap_pyfunction!(compute_provision_auth, m)?)?;
    m.add_function(wrap_pyfunction!(derive_provision_device_key, m)?)?;
    #[cfg(feature = "mesh-runtime")]
    {
        m.add_function(wrap_pyfunction!(decode_mibeacon_eid, m)?)?;
        m.add_function(wrap_pyfunction!(proximity_normalize_proxy_key, m)?)?;
        m.add_function(wrap_pyfunction!(proximity_normalize_room_key, m)?)?;
        m.add_function(wrap_pyfunction!(proximity_canonicalize_room_name, m)?)?;
        m.add_function(wrap_pyfunction!(proximity_infer_nearest_room, m)?)?;
        m.add_function(wrap_pyfunction!(proximity_infer_proxy_room, m)?)?;
    }
    Ok(())
}
