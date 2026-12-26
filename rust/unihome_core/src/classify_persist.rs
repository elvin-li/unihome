//! PyO3 bindings for `mesh_core::classify`, `mesh_core::telemetry`, and `mesh_core::persist`.

use crate::py_util::BytesLike;
use pyo3::exceptions::PyOSError;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::path::PathBuf;
use std::sync::Mutex;

#[pyclass(name = "TelemetryGate")]
pub struct PyTelemetryGate {
    inner: Mutex<mesh_core::telemetry::TelemetryGate>,
}

#[pymethods]
impl PyTelemetryGate {
    #[new]
    #[pyo3(signature = (min_capacity = 1024, window_s = 60.0))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] min_capacity: usize,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] window_s: f64,
    ) -> Self {
        Self {
            inner: Mutex::new(mesh_core::telemetry::TelemetryGate::new(min_capacity, window_s)),
        }
    }

    #[getter]
    pub fn window_s(&self) -> f64 {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).window_s()
    }

    #[setter]
    pub fn set_window_s(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] window_s: f64,
    ) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).set_window_s(window_s);
    }

    pub fn should_emit(
        &self,
        key: &str,
        device_class: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] new_val: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now_s: f64,
    ) -> bool {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .should_emit(key, device_class, new_val, now_s)
    }

    pub fn invalidate(&self, key: &str) -> bool {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).invalidate(key)
    }

    pub fn clear(&self) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).clear();
    }

    pub fn stats<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let st = self.inner.lock().unwrap_or_else(|e| e.into_inner()).stats();
        let d = PyDict::new_bound(py);
        d.set_item(intern!(py, "total_checks"), st.total_checks)?;
        d.set_item(intern!(py, "emitted_writes"), st.emitted_writes)?;
        d.set_item(intern!(py, "suppressed_writes"), st.suppressed_writes)?;
        d.set_item(intern!(py, "active_slots"), st.active_slots)?;
        d.set_item(intern!(py, "capacity"), st.capacity)?;
        Ok(d)
    }
}

#[pyfunction]
pub fn is_mains_occupancy_model(model: &str) -> bool {
    mesh_core::classify::is_mains_occupancy_model(model)
}

#[pyfunction]
pub fn is_wifi_override_model(model: &str) -> bool {
    mesh_core::classify::is_wifi_override_model(model)
}

#[pyfunction]
pub fn is_lumi_presence_model(model: &str) -> bool {
    mesh_core::classify::is_lumi_presence_model(model)
}

#[pyfunction]
pub fn is_lumi_motion_model(model: &str) -> bool {
    mesh_core::classify::is_lumi_motion_model(model)
}

#[pyfunction]
pub fn is_camera_model(model: &str) -> bool {
    mesh_core::classify::is_camera_model(model)
}

#[pyfunction]
pub fn is_battery_p2p_model(model: &str) -> bool {
    mesh_core::classify::is_battery_p2p_model(model)
}

#[pyfunction]
pub fn is_non_miot_did(did: &str) -> bool {
    mesh_core::classify::is_non_miot_did(did)
}

#[pyfunction]
#[pyo3(signature = (did, model = "", urn = ""))]
pub fn is_stateless_event_or_presence_blt(did: &str, model: &str, urn: &str) -> bool {
    mesh_core::classify::is_stateless_event_or_presence_blt(did, model, urn)
}

#[pyfunction]
#[pyo3(signature = (model = "", category = "", urn = "", has_battery_service = false, has_ac_service = false, is_event_only = false))]
pub fn classify_mesh_power_source(
    model: &str,
    category: &str,
    urn: &str,
    has_battery_service: bool,
    has_ac_service: bool,
    is_event_only: bool,
) -> &'static str {
    mesh_core::classify::classify_mesh_power_source(
        model,
        category,
        urn,
        has_battery_service,
        has_ac_service,
        is_event_only,
    )
    .as_str()
}

#[pyfunction]
#[pyo3(signature = (model = "", category = "", urn = "", has_battery_only = false))]
pub fn is_sleepy_mesh_device(
    model: &str,
    category: &str,
    urn: &str,
    has_battery_only: bool,
) -> bool {
    mesh_core::classify::is_sleepy_mesh_device(model, category, urn, has_battery_only)
}

#[pyfunction]
#[pyo3(signature = (did = "", model = "", protocol = "", urn = "", extra_sleepy = false))]
pub fn is_sleepy_device_meta(
    did: &str,
    model: &str,
    protocol: &str,
    urn: &str,
    extra_sleepy: bool,
) -> bool {
    mesh_core::classify::is_sleepy_device_meta(did, model, protocol, urn, extra_sleepy)
}

#[pyfunction]
#[pyo3(signature = (device_class, prev_val = 0.0))]
pub fn deadband_threshold_for_class(
    device_class: &str,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] prev_val: f64,
) -> Option<f64> {
    mesh_core::classify::deadband_threshold_for_class(device_class, prev_val)
}

#[pyfunction]
#[pyo3(signature = (device_class, prev_val, new_val, elapsed_s, window_s = 60.0))]
pub fn should_suppress_jitter(
    device_class: &str,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] prev_val: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] new_val: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] elapsed_s: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] window_s: f64,
) -> bool {
    mesh_core::classify::should_suppress_jitter(device_class, prev_val, new_val, elapsed_s, window_s)
}

#[pyfunction]
pub fn fast_content_fingerprint(data: BytesLike) -> u128 {
    mesh_core::persist::fast_content_fingerprint(&data)
}

#[pyfunction]
pub fn content_fingerprint_hex(data: BytesLike) -> String {
    mesh_core::persist::content_fingerprint_hex(&data)
}

#[pyfunction]
#[pyo3(signature = (path, data, mode = None, fsync = false))]
pub fn atomic_write_if_changed(
    py: Python<'_>,
    path: PathBuf,
    data: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_int_strict::<u32>")] mode: Option<u32>,
    fsync: bool,
) -> PyResult<bool> {
    py.allow_threads(|| mesh_core::persist::atomic_write_if_changed(&path, &data, mode, fsync))
        .map_err(|e| PyOSError::new_err(e.to_string()))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PyTelemetryGate>()?;
    m.add_function(wrap_pyfunction!(is_mains_occupancy_model, m)?)?;
    m.add_function(wrap_pyfunction!(is_wifi_override_model, m)?)?;
    m.add_function(wrap_pyfunction!(is_lumi_presence_model, m)?)?;
    m.add_function(wrap_pyfunction!(is_lumi_motion_model, m)?)?;
    m.add_function(wrap_pyfunction!(is_camera_model, m)?)?;
    m.add_function(wrap_pyfunction!(is_battery_p2p_model, m)?)?;
    m.add_function(wrap_pyfunction!(is_non_miot_did, m)?)?;
    m.add_function(wrap_pyfunction!(is_stateless_event_or_presence_blt, m)?)?;
    m.add_function(wrap_pyfunction!(classify_mesh_power_source, m)?)?;
    m.add_function(wrap_pyfunction!(is_sleepy_mesh_device, m)?)?;
    m.add_function(wrap_pyfunction!(is_sleepy_device_meta, m)?)?;
    m.add_function(wrap_pyfunction!(deadband_threshold_for_class, m)?)?;
    m.add_function(wrap_pyfunction!(should_suppress_jitter, m)?)?;
    m.add_function(wrap_pyfunction!(fast_content_fingerprint, m)?)?;
    m.add_function(wrap_pyfunction!(content_fingerprint_hex, m)?)?;
    m.add_function(wrap_pyfunction!(atomic_write_if_changed, m)?)?;
    Ok(())
}
