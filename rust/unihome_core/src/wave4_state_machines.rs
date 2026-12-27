//! PyO3 bindings for `MiioSessionCore`, `MqttSessionStateCore`, and `RouteOrderCore`
//! (`smarthome-core::protocols_core::{miio_session, mqtt_state, route_arbiter}`).

use std::sync::{Mutex, MutexGuard};

use protocols_core::miio_session::{
    build_miio_probe, parse_miio_hello_reply, sanitize_miio_json_bytes, MiioSessionCore,
};
use protocols_core::mqtt_state::{mqtt_topic_matches, MqttSessionStateCore};
use crate::py_util::{dict_set, maybe_allow_threads, serde_val_to_py, BytesLike};
use protocols_core::route_arbiter::{rank_route_candidates, RouteOrderCore};
use protocols_core::zigbee_lumi::{
    format_lumi_res_name, parse_lumi_res_key, parse_zigbee_report_json, ZigbeeTelemetryGate,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

#[inline]
fn lock_inner<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

#[pyclass(name = "NativeMiioSession")]
pub struct PyNativeMiioSession {
    inner: Mutex<MiioSessionCore>,
}

#[pymethods]
impl PyNativeMiioSession {
    #[new]
    #[pyo3(signature = (did=0, max_batch_props=14, stamp_max_age_ms=120_000, base_backoff_ms=500, max_backoff_ms=30_000))]
    fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] did: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_batch_props: usize,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] stamp_max_age_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] base_backoff_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] max_backoff_ms: u64,
    ) -> Self {
        Self {
            inner: Mutex::new(MiioSessionCore::new(
                did,
                max_batch_props,
                stamp_max_age_ms,
                base_backoff_ms,
                max_backoff_ms,
            )),
        }
    }

    fn did(&self) -> u64 {
        lock_inner(&self.inner).did()
    }

    fn current_batch_size(&self) -> usize {
        lock_inner(&self.inner).current_batch_size()
    }

    fn fail_streak(&self) -> u32 {
        lock_inner(&self.inner).fail_streak()
    }

    fn calibrate_hello(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] did: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] device_stamp: u32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_mono_ms: u64,
    ) {
        lock_inner(&self.inner).calibrate_hello(did, device_stamp, now_mono_ms);
    }

    fn invalidate_stamp(&self) {
        lock_inner(&self.inner).invalidate_stamp();
    }

    fn stamp_at(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_mono_ms: u64,
    ) -> Option<u32> {
        lock_inner(&self.inner).stamp_at(now_mono_ms)
    }

    fn next_id(&self) -> u32 {
        lock_inner(&self.inner).next_id()
    }

    fn backoff_remaining_ms(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_mono_ms: u64,
    ) -> u64 {
        lock_inner(&self.inner).backoff_remaining_ms(now_mono_ms)
    }

    fn record_ok(&self) {
        lock_inner(&self.inner).record_ok();
    }

    #[pyo3(signature = (now_mono_ms, is_stamp_error=false))]
    fn record_failure_ms(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_mono_ms: u64,
        is_stamp_error: bool,
    ) -> u64 {
        lock_inner(&self.inner)
            .record_failure(now_mono_ms, is_stamp_error)
            .as_millis() as u64
    }

    fn shrink_batch_on_overflow(&self) -> usize {
        lock_inner(&self.inner).shrink_batch_on_overflow()
    }

    fn batch_ranges(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] total_items: usize,
    ) -> Vec<(usize, usize)> {
        lock_inner(&self.inner).batch_ranges(total_items)
    }
}

#[pyfunction]
pub fn mqtt_topic_matches_py(filter: &str, topic: &str) -> bool {
    mqtt_topic_matches(filter, topic)
}

#[pyclass(name = "NativeMqttSessionState")]
pub struct PyNativeMqttSessionState {
    inner: Mutex<MqttSessionStateCore>,
}

#[pymethods]
impl PyNativeMqttSessionState {
    #[new]
    #[pyo3(signature = (max_inflight=256, inbound_qos2_cap=1024))]
    fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_inflight: usize,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] inbound_qos2_cap: usize,
    ) -> Self {
        Self {
            inner: Mutex::new(MqttSessionStateCore::new(max_inflight, inbound_qos2_cap)),
        }
    }

    fn inflight_len(&self) -> usize {
        lock_inner(&self.inner).inflight_len()
    }

    fn can_send_qos(&self) -> bool {
        lock_inner(&self.inner).can_send_qos()
    }

    fn alloc_packet_id(&self) -> Option<u16> {
        lock_inner(&self.inner).alloc_packet_id()
    }

    fn ack_packet_id(&self, #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] pid: u16) -> bool {
        lock_inner(&self.inner).ack_packet_id(pid)
    }

    fn pending_outbound_ids(&self) -> Vec<u16> {
        lock_inner(&self.inner).pending_outbound_ids()
    }

    fn accept_inbound_qos2(&self, #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] pid: u16) -> bool {
        lock_inner(&self.inner).accept_inbound_qos2(pid)
    }

    fn release_inbound_qos2(&self, #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] pid: u16) -> bool {
        lock_inner(&self.inner).release_inbound_qos2(pid)
    }

    fn reset(&self) {
        lock_inner(&self.inner).reset();
    }
}

#[pyfunction]
pub fn rank_route_candidates_py(
    #[pyo3(from_py_with = "crate::py_util::extract_route_candidates")]
    candidates: Vec<(usize, f64, bool, f64)>,
) -> Vec<usize> {
    rank_route_candidates(&candidates)
}

#[pyclass(name = "NativeRouteOrderEngine")]
pub struct PyNativeRouteOrderEngine {
    inner: Mutex<RouteOrderCore>,
}

#[pymethods]
impl PyNativeRouteOrderEngine {
    #[new]
    #[pyo3(signature = (max_holds=4096))]
    fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_holds: usize,
    ) -> Self {
        Self {
            inner: Mutex::new(RouteOrderCore::new(max_holds)),
        }
    }

    fn issue_ticket(&self, did: &str) -> u64 {
        lock_inner(&self.inner).issue_ticket(did)
    }

    fn is_latest_ticket(
        &self,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] seq: u64,
    ) -> bool {
        lock_inner(&self.inner).is_latest_ticket(did, seq)
    }

    fn record_optimistic_write(
        &self,
        did: &str,
        prop_key: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] value_hash: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_mono_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] hold_window_ms: u64,
    ) -> u64 {
        lock_inner(&self.inner).record_optimistic_write(
            did,
            prop_key,
            value_hash,
            now_mono_ms,
            hold_window_ms,
        )
    }

    fn should_suppress_readback(
        &self,
        did: &str,
        prop_key: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] observed_value_hash: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_mono_ms: u64,
    ) -> bool {
        lock_inner(&self.inner).should_suppress_readback(
            did,
            prop_key,
            observed_value_hash,
            now_mono_ms,
        )
    }

    fn clear_device(&self, did: &str) {
        lock_inner(&self.inner).clear_device(did);
    }
}


#[pyfunction]
pub fn parse_lumi_res_key_py(res_name: &str) -> Option<(i32, i32)> {
    parse_lumi_res_key(res_name)
}

#[pyfunction]
pub fn format_lumi_res_name_py(
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] siid: i32,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] piid: i32,
) -> Option<String> {
    format_lumi_res_name(siid, piid)
}

#[pyfunction]
pub fn parse_zigbee_report_py<'py>(
    py: Python<'py>,
    payload: BytesLike,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let parsed = maybe_allow_threads!(py, payload.len(), parse_zigbee_report_json(&payload))
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    let Some(env) = parsed else {
        return Ok(None);
    };
    let out = PyDict::new_bound(py);
    dict_set!(py, out, "cmd", env.cmd);
    dict_set!(py, out, "top_did", env.top_did);
    dict_set!(py, out, "top_model", env.top_model);
    let top_tpl = match env.top_template_id {
        Some(ref v) => serde_val_to_py(py, v)?,
        None => py.None(),
    };
    dict_set!(py, out, "top_template_id", top_tpl);

    let dev_list = PyList::empty_bound(py);
    for dev in env.devices {
        let dd = PyDict::new_bound(py);
        dict_set!(py, dd, "did", dev.did);
        dict_set!(py, dd, "model", dev.model);
        let tpl = match dev.template_id {
            Some(ref v) => serde_val_to_py(py, v)?,
            None => py.None(),
        };
        dict_set!(py, dd, "template_id", tpl);
        dict_set!(py, dd, "status_online", dev.status_online);

        let props_py = PyList::empty_bound(py);
        for p in dev.mi_spec_props {
            props_py.append((p.siid, p.piid, serde_val_to_py(py, &p.value)?, p.code))?;
        }
        dict_set!(py, dd, "mi_spec_props", props_py);

        let evs_py = PyList::empty_bound(py);
        for ev in dev.mi_spec_events {
            let args_py = PyList::empty_bound(py);
            for a in ev.arguments {
                args_py.append(serde_val_to_py(py, &a)?)?;
            }
            evs_py.append((ev.siid, ev.eiid, args_py))?;
        }
        dict_set!(py, dd, "mi_spec_events", evs_py);

        let lumi_py = PyList::empty_bound(py);
        for li in dev.lumi_items {
            lumi_py.append((li.res_name, li.lumi_key, serde_val_to_py(py, &li.value)?))?;
        }
        dict_set!(py, dd, "lumi_items", lumi_py);
        dev_list.append(dd)?;
    }
    dict_set!(py, out, "devices", dev_list);
    Ok(Some(out))
}

#[pyclass(name = "NativeZigbeeTelemetryGate")]
pub struct PyNativeZigbeeTelemetryGate {
    inner: Mutex<ZigbeeTelemetryGate>,
}

#[pymethods]
impl PyNativeZigbeeTelemetryGate {
    #[new]
    #[pyo3(signature = (max_entries=16384))]
    fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] max_entries: usize,
    ) -> Self {
        Self {
            inner: Mutex::new(ZigbeeTelemetryGate::new(max_entries)),
        }
    }

    fn should_emit_numeric(
        &self,
        did: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] siid: i32,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] piid: i32,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] value: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] now_ms: u64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] deadband: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] force_interval_ms: u64,
    ) -> bool {
        lock_inner(&self.inner).should_emit_numeric(
            did,
            siid,
            piid,
            value,
            now_ms,
            deadband,
            force_interval_ms,
        )
    }

    fn invalidate_device(&self, did: &str) {
        lock_inner(&self.inner).invalidate_device(did);
    }

    fn clear(&self) {
        lock_inner(&self.inner).clear();
    }
}

#[pyfunction]
#[pyo3(signature = (subscriber = None))]
pub fn build_miio_probe_py<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u64>")] subscriber: Option<u64>,
) -> Bound<'py, PyBytes> {
    let pkt = build_miio_probe(subscriber);
    PyBytes::new_bound(py, &pkt)
}

#[pyfunction]
pub fn parse_miio_hello_reply_py<'py>(
    py: Python<'py>,
    data: BytesLike,
) -> PyResult<Option<(u64, u32, bool, Option<(u32, u8, bool)>)>> {
    let _ = py;
    Ok(parse_miio_hello_reply(&data).map(|r| {
        let sub = r.sub_status.map(|s| (s.update_ts, s.state, s.wildcard));
        (r.did, r.stamp, r.token_present, sub)
    }))
}

#[pyfunction]
pub fn sanitize_miio_json_py<'py>(
    py: Python<'py>,
    plain: BytesLike,
) -> Bound<'py, PyBytes> {
    let cleaned = maybe_allow_threads!(py, plain.len(), sanitize_miio_json_bytes(&plain));
    PyBytes::new_bound(py, &cleaned)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PyNativeMiioSession>()?;
    m.add_class::<PyNativeMqttSessionState>()?;
    m.add_class::<PyNativeRouteOrderEngine>()?;
    m.add_function(wrap_pyfunction!(mqtt_topic_matches_py, m)?)?;
    m.add_function(wrap_pyfunction!(rank_route_candidates_py, m)?)?;
    m.add_class::<PyNativeZigbeeTelemetryGate>()?;
    m.add_function(wrap_pyfunction!(parse_lumi_res_key_py, m)?)?;
    m.add_function(wrap_pyfunction!(format_lumi_res_name_py, m)?)?;
    m.add_function(wrap_pyfunction!(parse_zigbee_report_py, m)?)?;
    m.add_function(wrap_pyfunction!(build_miio_probe_py, m)?)?;
    m.add_function(wrap_pyfunction!(parse_miio_hello_reply_py, m)?)?;
    m.add_function(wrap_pyfunction!(sanitize_miio_json_py, m)?)?;
    Ok(())
}
