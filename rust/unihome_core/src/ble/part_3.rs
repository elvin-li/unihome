#![allow(unused_imports)]
use super::*;


#[pymethods]
impl MacosBleScanner {
    #[new]
    #[pyo3(signature = (timeout_ms = 5000))]
    pub fn new(py: Python<'_>, timeout_ms: u64) -> PyResult<Self> {
        let inner = py
            .allow_threads(|| InnerMacosBleScanner::start(timeout_ms))
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
        Ok(Self { inner })
    }

    pub fn wakeup_fd(&self) -> i32 {
        self.inner.wakeup_fd()
    }

    pub fn state(&self) -> u8 {
        self.inner.state()
    }

    pub fn stop(&self, py: Python<'_>) {
        py.allow_threads(|| self.inner.stop());
    }

    pub fn stats<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let st = py.allow_threads(|| self.inner.stats());
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "state", st.state);
        dict_set!(py, d, "scanning", st.scanning);
        dict_set!(py, d, "callbacks_total", st.callbacks_total);
        dict_set!(py, d, "matched_total", st.matched_total);
        dict_set!(py, d, "dropped_filter", st.dropped_filter);
        dict_set!(py, d, "dropped_overflow", st.dropped_overflow);
        dict_set!(py, d, "corr_cache_len", st.corr_cache_len);
        Ok(d)
    }

    pub fn drain<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let batch = py.allow_threads(|| self.inner.drain());
        let out = PyList::empty_bound(py);
        for adv in batch {
            let sd_list = PyList::empty_bound(py);
            for (uuid16, raw) in adv.service_data {
                sd_list.append((uuid16, PyBytes::new_bound(py, &raw)))?;
            }
            let mfr_list = PyList::empty_bound(py);
            for (cid, raw) in adv.manufacturer_data {
                mfr_list.append((cid, PyBytes::new_bound(py, &raw)))?;
            }
            let mesh_list = PyList::empty_bound(py);
            for raw in adv.synthesized_mesh_beacons {
                mesh_list.append(PyBytes::new_bound(py, &raw))?;
            }
            let uuid_tup = PyTuple::new_bound(py, adv.service_uuids);
            out.append((
                adv.address,
                adv.mac_u64,
                adv.rssi,
                adv.local_name,
                uuid_tup,
                sd_list,
                mfr_list,
                mesh_list,
            ))?;
        }
        Ok(out)
    }
}

#[cfg(feature = "mesh-runtime")]
pub(super) fn mutation_value_to_py(py: Python<'_>, val: &MutationValue) -> PyResult<PyObject> {
    Ok(match val {
        MutationValue::Bool(b) => b.into_py(py),
        MutationValue::UInt(u) => u.into_py(py),
        MutationValue::Int(i) => i.into_py(py),
        MutationValue::Float(f) => f.into_py(py),
        MutationValue::Str(s) => s.as_ref().into_py(py),
        MutationValue::Bytes(bs) => PyBytes::new_bound(py, bs).into_py(py),
        MutationValue::SigLight {
            lightness,
            temp_k,
            hue,
            sat,
            rgb24,
            level,
            on,
            extra,
        } => {
            let d = PyDict::new_bound(py);
            dict_set!(py, d, "lightness", *lightness);
            dict_set!(py, d, "temp_k", *temp_k);
            dict_set!(py, d, "hue", *hue);
            dict_set!(py, d, "sat", *sat);
            dict_set!(py, d, "rgb24", *rgb24);
            dict_set!(py, d, "level", *level);
            dict_set!(py, d, "on", *on);
            if let Some(ex) = extra {
                dict_set!(py, d, "src", ex.src);
                dict_set!(py, d, "dst", ex.dst);
                dict_set!(py, d, "present_onoff", ex.present_onoff);
                dict_set!(py, d, "target_onoff", ex.target_onoff);
                dict_set!(py, d, "present_lightness", ex.present_lightness);
                dict_set!(py, d, "target_lightness", ex.target_lightness);
                dict_set!(py, d, "present_temperature", ex.present_temperature);
                dict_set!(py, d, "target_temperature", ex.target_temperature);
                dict_set!(py, d, "present_level", ex.present_level);
                dict_set!(py, d, "target_level", ex.target_level);
                dict_set!(py, d, "delta_uv", ex.delta_uv);
                dict_set!(py, d, "target_delta_uv", ex.target_delta_uv);
                dict_set!(py, d, "remaining_time", ex.remaining_time);
            }
            d.into_py(py)
        }
        MutationValue::AccessMessage(msg) => {
            let d = PyDict::new_bound(py);
            dict_set!(py, d, "kind", &msg.kind);
            dict_set!(py, d, "notify", &msg.notify);
            dict_set!(py, d, "src", msg.src);
            dict_set!(py, d, "dst", msg.dst);
            dict_set!(py, d, "siid", msg.siid);
            dict_set!(py, d, "piid", msg.piid);
            dict_set!(py, d, "aiid", msg.aiid);
            dict_set!(py, d, "eiid", msg.eiid);
            dict_set!(py, d, "tid", msg.tid);
            dict_set!(py, d, "miot_type", msg.miot_type);
            dict_set!(py, d, "indication", msg.indication);
            dict_set!(py, d, "opcode", &msg.opcode);
            dict_set!(py, d, "data_hex", &msg.data_hex);
            dict_set!(py, d, "present_onoff", msg.present_onoff);
            dict_set!(py, d, "target_onoff", msg.target_onoff);
            dict_set!(py, d, "remaining_time", msg.remaining_time);
            dict_set!(py, d, "present_level", msg.present_level);
            dict_set!(py, d, "target_level", msg.target_level);
            dict_set!(py, d, "present_lightness", msg.present_lightness);
            dict_set!(py, d, "target_lightness", msg.target_lightness);
            dict_set!(py, d, "present_temperature", msg.present_temperature);
            dict_set!(py, d, "target_temperature", msg.target_temperature);
            dict_set!(py, d, "delta_uv", msg.delta_uv);
            dict_set!(py, d, "target_delta_uv", msg.target_delta_uv);
            dict_set!(py, d, "present_hue", msg.present_hue);
            dict_set!(py, d, "present_saturation", msg.present_saturation);
            dict_set!(py, d, "rgb24", msg.rgb24);
            d.into_py(py)
        }
    })
}

#[cfg(feature = "mesh-runtime")]
pub(super) fn mutations_to_py_list<'py>(
    py: Python<'py>,
    items: &[NativeMutation],
) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty_bound(py);
    for m in items {
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "source", m.source);
        dict_set!(py, d, "did", m.did.as_ref());
        dict_set!(py, d, "mac", m.mac.as_ref());
        dict_set!(py, d, "kind", m.kind.as_ref());
        dict_set!(py, d, "siid", m.siid);
        dict_set!(py, d, "piid", m.piid);
        dict_set!(py, d, "eiid", m.eiid);
        dict_set!(py, d, "key", m.key.as_ref());
        dict_set!(py, d, "value", mutation_value_to_py(py, &m.value)?);
        dict_set!(py, d, "component", m.component);
        dict_set!(py, d, "rssi", m.rssi);
        dict_set!(py, d, "proxy_id", m.proxy_id.as_ref());
        dict_set!(py, d, "nearest_proxy", m.nearest_proxy.as_deref());
        out.append(d)?;
    }
    Ok(out)
}

#[cfg(feature = "mesh-runtime")]
#[pymethods]
impl PyMeshRuntimeCore {
    #[new]
    #[pyo3(signature = (dedup_capacity = 2048))]
    pub fn new(dedup_capacity: usize) -> Self {
        Self {
            inner: InnerMeshRuntimeCore::new(dedup_capacity),
        }
    }

    pub fn last_ingest_status(&self) -> u8 {
        self.inner.last_ingest_status()
    }

    pub fn network_generation(&self) -> u64 {
        self.inner.network_generation()
    }

    pub fn set_tracked_macs(&mut self, macs: &Bound<'_, PyAny>) -> PyResult<()> {
        let cap = macs.len().unwrap_or(0).min(MAX_TRACKED_MACS);
        let mut buf = Vec::with_capacity(cap);
        for item in macs.iter()? {
            buf.push(extract_mac_u64(&item?)?);
        }
        self.inner.set_tracked_macs(&buf);
        Ok(())
    }

    pub fn add_tracked_mac(
        &mut self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) {
        self.inner.add_tracked_mac(mac);
    }

    pub fn remove_tracked_mac(
        &mut self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) -> bool {
        self.inner.remove_tracked_mac(mac)
    }

    pub fn clear_tracked_macs(&mut self) {
        self.inner.clear_tracked_macs();
    }

    pub fn tracked_macs_len(&self) -> usize {
        self.inner.tracked_macs_len()
    }

    pub fn is_tracked_mac(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac: u64,
    ) -> bool {
        self.inner.is_tracked_mac(mac)
    }

    #[pyo3(signature = (net_key, app_key, iv_index, unicast_address, seq, committed_watermark = None))]
    pub fn configure(
        &mut self,
        net_key: &[u8],
        app_key: &[u8],
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] iv_index: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] unicast_address: u16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] seq: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u32>")] committed_watermark: Option<u32>,
    ) -> PyResult<()> {
        self.inner
            .configure(
                net_key,
                app_key,
                iv_index,
                unicast_address,
                seq,
                committed_watermark,
            )
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    pub fn reserve_seq_block(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] block_size: u32,
    ) -> (u32, u32) {
        self.inner.reserve_seq_block(block_size)
    }

    pub fn commit_seq_watermark(
        &mut self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] persisted_ceiling: u32,
    ) -> PyResult<u32> {
        self.inner
            .commit_seq_watermark(persisted_ceiling)
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    #[pyo3(signature = (persisted_ceiling, expected_gen = None))]
    pub fn commit_seq_watermark_if_gen(
        &mut self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] persisted_ceiling: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] expected_gen: Option<u64>,
    ) -> PyResult<u32> {
        self.inner
            .commit_seq_watermark_if_gen(persisted_ceiling, expected_gen)
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    #[pyo3(signature = (did, pri_address, mac, dev_key = None, rules = None))]
    pub fn register_mesh_device(
        &mut self,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] pri_address: u16,
        mac: &str,
        dev_key: Option<&[u8]>,
        rules: Option<Vec<(u8, u8, String, String)>>,
    ) {
        self.inner
            .register_mesh_device(did, pri_address, mac, dev_key, rules);
    }

    pub fn unregister_mesh_device(&mut self, did: &str) -> bool {
        self.inner.unregister_mesh_device(did)
    }

    pub fn register_mibeacon_key(&mut self, mac: &str, bindkey: &[u8], model: &str) -> PyResult<()> {
        self.inner
            .register_mibeacon_key(mac, bindkey, model)
            .map_err(|e| PyValueError::new_err(e.to_string()))
    }

    pub fn unregister_mibeacon_key(&mut self, mac: &str) -> bool {
        self.inner.unregister_mibeacon_key(mac)
    }

    pub fn set_proxy_gatt_state(&mut self, proxy_id: &str, gatt_online: bool, adv_tx_capable: bool) {
        self.inner
            .set_proxy_gatt_state(proxy_id, gatt_online, adv_tx_capable);
    }

    #[pyo3(signature = (proxy_id, online, gatt_online, adv_tx_capable = None))]
    pub fn set_proxy_state(
        &mut self,
        proxy_id: &str,
        online: bool,
        gatt_online: bool,
        adv_tx_capable: Option<bool>,
    ) {
        self.inner
            .set_proxy_state(proxy_id, online, gatt_online, adv_tx_capable);
    }

    pub fn remove_proxy(&mut self, proxy_id: &str) -> bool {
        self.inner.remove_proxy(proxy_id)
    }

    #[allow(clippy::too_many_arguments)]
    pub fn ingest_ble_adv<'py>(
        &mut self,
        py: Python<'py>,
        proxy_name: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac_u64: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] rssi: i16,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] service_uuid: u16,
        raw_payload: &[u8],
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_ms: u64,
    ) -> PyResult<Bound<'py, PyList>> {
        let muts = maybe_allow_threads!(
            py,
            raw_payload.len(),
            self.inner
                .ingest_ble_adv_inner(proxy_name, mac_u64, rssi, service_uuid, raw_payload, now_ms)
        );
        mutations_to_py_list(py, &muts)
    }

    pub fn ingest_raw_ad<'py>(
        &mut self,
        py: Python<'py>,
        proxy_name: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_mac_u64")] mac_u64: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i16>")] rssi: i16,
        raw_ad: &[u8],
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_ms: u64,
    ) -> PyResult<Bound<'py, PyList>> {
        let muts = maybe_allow_threads!(
            py,
            raw_ad.len(),
            self.inner
                .ingest_raw_ad(proxy_name, mac_u64, rssi, raw_ad, now_ms)
        );
        mutations_to_py_list(py, &muts)
    }

    pub fn ingest_esphome_raw_advs<'py>(
        &mut self,
        py: Python<'py>,
        proxy_name: &str,
        payload: &[u8],
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_ms: u64,
    ) -> PyResult<Bound<'py, PyList>> {
        let muts = maybe_allow_threads!(
            py,
            payload.len(),
            self.inner
                .ingest_esphome_raw_advs(proxy_name, payload, now_ms)
        );
        mutations_to_py_list(py, &muts)
    }

    #[pyo3(signature = (mac_or_did, current_proxy = None, hysteresis_db = 5))]
    pub fn resolve_nearest_proxy(
        &self,
        mac_or_did: &str,
        current_proxy: Option<&str>,
        hysteresis_db: i16,
    ) -> Option<String> {
        self.inner
            .resolve_nearest_proxy(mac_or_did, current_proxy, hysteresis_db)
    }

    pub fn proxy_rssi_map<'py>(
        &self,
        py: Python<'py>,
        mac_or_did: &str,
    ) -> PyResult<Bound<'py, PyDict>> {
        let map = self.inner.proxy_rssi_map(mac_or_did);
        let d = PyDict::new_bound(py);
        for (k, v) in map {
            d.set_item(k, v)?;
        }
        Ok(d)
    }

    pub fn diagnostics<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let diag = self.inner.diagnostics();
        let d = PyDict::new_bound(py);
        dict_set!(py, d, "total_adv_in", diag.total_adv_in);
        dict_set!(py, d, "ble_engine_total", diag.ble_engine_total);
        dict_set!(py, d, "ble_engine_duplicates", diag.ble_engine_duplicates);
        dict_set!(py, d, "ble_engine_unique", diag.ble_engine_unique);
        dict_set!(py, d, "foreign_nid_drops", diag.foreign_nid_drops);
        dict_set!(py, d, "dirty_filtered", diag.dirty_filtered);
        dict_set!(py, d, "mesh_ok", diag.mesh_ok);
        dict_set!(py, d, "sar_reassembled", diag.sar_reassembled);
        dict_set!(py, d, "sar_active_sessions", diag.sar_active_sessions);
        dict_set!(py, d, "mibeacon_ok", diag.mibeacon_ok);
        dict_set!(py, d, "unique_events", diag.unique_events);
        dict_set!(py, d, "emitted_total", diag.emitted_total);
        dict_set!(py, d, "tracked_devices", diag.tracked_devices);
        dict_set!(py, d, "registered_mesh_devices", diag.registered_mesh_devices);
        dict_set!(
            py,
            d,
            "registered_mibeacon_devices",
            diag.registered_mibeacon_devices
        );
        dict_set!(py, d, "seq_current", diag.seq_current);
        dict_set!(py, d, "seq_watermark", diag.seq_watermark);
        dict_set!(py, d, "network_generation", diag.network_generation);
        dict_set!(py, d, "coalesce_queue_len", diag.coalesce_queue_len);
        Ok(d)
    }
}


#[pyfunction]
#[pyo3(signature = (uuid16, payload, mac = "", bindkey = None))]
pub fn bthome_parse_service_data<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] uuid16: u16,
    payload: BytesLike,
    mac: &str,
    bindkey: Option<BytesLike>,
) -> PyResult<(
    u8,
    String,
    bool,
    bool,
    Option<i64>,
    Option<u32>,
    Bound<'py, PyList>,
)> {
    let bk_ref = bindkey.as_ref().map(|b| b.as_slice());
    let frame = mesh_core::bthome::parse_bthome_service_data(uuid16, &payload, mac, bk_ref)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    let meas_list = PyList::empty_bound(py);
    for m in frame.measurements {
        let py_val: PyObject = match m.value {
            mesh_core::bthome::BthomeVal::Bool(b) => b.into_py(py),
            mesh_core::bthome::BthomeVal::Int(i) => i.into_py(py),
            mesh_core::bthome::BthomeVal::Float(f) => f.into_py(py),
            mesh_core::bthome::BthomeVal::Str(s) => s.into_py(py),
        };
        let tup = PyTuple::new_bound(
            py,
            [
                m.obj_id.into_py(py),
                m.name.into_py(py),
                m.kind.into_py(py),
                py_val,
                m.unit.into_py(py),
                m.event_steps.into_py(py),
            ],
        );
        meas_list.append(tup)?;
    }
    Ok((
        frame.version,
        frame.mac,
        frame.encrypted,
        frame.trigger_based,
        frame.packet_id,
        frame.counter,
        meas_list,
    ))
}

#[pyfunction]
pub fn bthome_resolve_mac_be<'py>(
    py: Python<'py>,
    mac: &str,
) -> (String, Bound<'py, PyBytes>) {
    let (clean, be_opt) = mesh_core::bthome::resolve_bthome_mac_be(mac);
    match be_opt {
        Some(be) => (clean, PyBytes::new_bound(py, &be)),
        None => (clean, PyBytes::new_bound(py, &[])),
    }
}

#[pyfunction]
pub fn mesh_health_percentile(samples: Vec<f64>, pct: f64) -> Option<f64> {
    mesh_core::health::percentile_slice(&samples, pct)
}

#[pyfunction]
#[pyo3(signature = (
    has_periodic_traffic,
    ema_interval,
    passive_intervals,
    is_unknown_power,
    packet_loss_rate,
    jitter_s,
    min_silence_timeout_s,
    max_silence_timeout_s,
    fallback_silence_timeout_s,
    unknown_silence_timeout_s,
    silence_multiplier,
    direct_jitter_max_s,
    fallback_jitter_max_s
))]
#[allow(clippy::too_many_arguments)]
pub fn mesh_health_silence_timeout(
    has_periodic_traffic: bool,
    ema_interval: Option<f64>,
    passive_intervals: Vec<f64>,
    is_unknown_power: bool,
    packet_loss_rate: f64,
    jitter_s: f64,
    min_silence_timeout_s: f64,
    max_silence_timeout_s: f64,
    fallback_silence_timeout_s: f64,
    unknown_silence_timeout_s: f64,
    silence_multiplier: f64,
    direct_jitter_max_s: f64,
    fallback_jitter_max_s: f64,
) -> f64 {
    let p75 = mesh_core::health::percentile_slice(&passive_intervals, 0.75);
    mesh_core::health::compute_silence_timeout(
        has_periodic_traffic,
        ema_interval,
        p75,
        is_unknown_power,
        packet_loss_rate,
        jitter_s,
        min_silence_timeout_s,
        max_silence_timeout_s,
        fallback_silence_timeout_s,
        unknown_silence_timeout_s,
        silence_multiplier,
        direct_jitter_max_s,
        fallback_jitter_max_s,
    )
}

#[pyfunction]
pub fn mesh_health_probe_timeout(
    rtt_samples_ms: Vec<f64>,
    packet_loss_rate: f64,
    probe_timeout_s: f64,
    min_probe_timeout_s: f64,
    max_probe_timeout_s: f64,
) -> f64 {
    let p90 = mesh_core::health::percentile_slice(&rtt_samples_ms, 0.90);
    mesh_core::health::compute_probe_timeout(
        p90,
        packet_loss_rate,
        probe_timeout_s,
        min_probe_timeout_s,
        max_probe_timeout_s,
    )
}
