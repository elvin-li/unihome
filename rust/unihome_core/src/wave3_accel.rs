//! Wave 3 PyO3 native accelerators for UniHome All-in-Rust architecture:
//! - `NativePathStats`: maintained-sorted sliding-window p50/p95/p99, EWMA & fail_rate (`protocols_core::path_stats`)
//! - `NativeEventGate` & `parse_miot_urn_py`: bounded cross-path event deduplication & zero-alloc URN parser (`mesh_core`)
//! - `has_cloud_wifi_evidence` & `sanitize_cloud_local_ip`: PR #12 cloud BLE/Wi-Fi WAN IP dedup (`mesh_core::classify`)
//! - Midea `0xAA` UART CRC8-854 & frame builder/validator (`protocols_core::midea`)
//! - SGCC tiered slice cost, daily period split & 2x2 least-squares peak/valley calibration (`energy_core::tariff`)
//! - Local automation rule comparator, time-window, DFS cycle detector & zero-LLM fast command parser (`smartcore_gemini`)

use crate::py_util::{maybe_allow_threads, py_any_to_serde_val, BytesLike};
use energy_core::tariff::{day_cost_parts, solve_peak_valley_lsq, tier_slice_cost};
use mesh_core::{
    has_cloud_wifi_evidence as rust_has_wifi_evidence, parse_miot_urn,
    sanitize_cloud_local_ip as rust_sanitize_cloud_ip, EventGateCore,
};
use protocols_core::midea::{
    build_uart_frame as rust_midea_build_uart, crc8_854, uart_frame_checksum,
    validate_uart_frame as rust_midea_validate_uart,
};
use protocols_core::path_stats::PathStatsCore;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use std::sync::Mutex;

// ---------------------------------------------------------------------------
// 1. NativePathStats (`unihome.router.metrics.PathStats`)
// ---------------------------------------------------------------------------

#[pyclass(name = "NativePathStats")]
pub struct PyNativePathStats {
    inner: Mutex<PathStatsCore>,
}

#[pymethods]
impl PyNativePathStats {
    #[new]
    #[pyo3(signature = (window=512, fast_window=16, half_life_s=30.0, track_ewma=true, outcomes_window=32))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] window: usize,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] fast_window: usize,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] half_life_s: f64,
        track_ewma: bool,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] outcomes_window: usize,
    ) -> Self {
        Self {
            inner: Mutex::new(PathStatsCore::new(
                window,
                fast_window,
                half_life_s,
                track_ewma,
                outcomes_window,
            )),
        }
    }

    pub fn add_latency(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] ms: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
    ) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .add_latency(ms, now);
    }

    pub fn clear(&self) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).clear();
    }

    pub fn clear_outcomes(&self) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clear_outcomes();
    }

    pub fn samples(&self) -> usize {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .samples()
    }

    pub fn p50(&self) -> Option<f64> {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).p50()
    }

    pub fn p95(&self) -> Option<f64> {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).p95()
    }

    pub fn p99(&self) -> Option<f64> {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).p99()
    }

    pub fn percentile(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] q: f64,
    ) -> Option<f64> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .percentile(q)
    }

    pub fn fast_p50(&self) -> Option<f64> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .fast_p50()
    }

    #[getter]
    pub fn ewma_ms(&self) -> Option<f64> {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).ewma_ms
    }

    #[setter]
    pub fn set_ewma_ms(&self, #[pyo3(from_py_with = "crate::py_util::extract_opt_finite_f64_strict")] val: Option<f64>) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).ewma_ms = val;
    }

    #[getter]
    pub fn last_ok(&self) -> Option<f64> {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).last_ok
    }

    #[setter]
    pub fn set_last_ok(&self, #[pyo3(from_py_with = "crate::py_util::extract_opt_finite_f64_strict")] val: Option<f64>) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).last_ok = val;
    }

    #[getter]
    pub fn last_fail(&self) -> Option<f64> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .last_fail
    }

    #[setter]
    pub fn set_last_fail(&self, #[pyo3(from_py_with = "crate::py_util::extract_opt_finite_f64_strict")] val: Option<f64>) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .last_fail = val;
    }

    #[getter]
    pub fn gen(&self) -> u64 {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).gen
    }

    #[setter]
    pub fn set_gen(&self, #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] val: u64) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).gen = val;
    }

    pub fn add_outcome(
        &self,
        ok: bool,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
    ) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .add_outcome(ok, now);
    }

    pub fn fail_rate(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] memory: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] min_n: usize,
    ) -> Option<f64> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .fail_rate(now, memory, min_n)
    }

    pub fn lat_samples(&self) -> Vec<f64> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .lat_samples()
    }

    pub fn fast_samples(&self) -> Vec<f64> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .fast_samples()
    }

    pub fn outcome_samples(&self) -> Vec<(f64, bool)> {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .outcome_samples()
    }
}

// ---------------------------------------------------------------------------
// 2. NativeEventGate (`custom_components.unihome.core.supervisor.EventGate`) & URN / Cloud Dedup
// ---------------------------------------------------------------------------

#[pyclass(name = "NativeEventGate")]
pub struct PyNativeEventGate {
    inner: Mutex<EventGateCore>,
}

#[pymethods]
impl PyNativeEventGate {
    #[new]
    #[pyo3(signature = (event_keep=512, event_ttl_s=300.0, cross_path_window_s=3.0))]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] event_keep: usize,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] event_ttl_s: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] cross_path_window_s: f64,
    ) -> Self {
        Self {
            inner: Mutex::new(EventGateCore::new(
                event_keep,
                event_ttl_s,
                cross_path_window_s,
            )),
        }
    }

    #[pyo3(signature = (now, src, ident_key, sig_key, ts=None, replay_bound=None))]
    pub fn admit(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
        src: &str,
        ident_key: &str,
        sig_key: &str,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_finite_f64_strict")] ts: Option<f64>,
        #[pyo3(from_py_with = "crate::py_util::extract_opt_finite_f64_strict")] replay_bound: Option<f64>,
    ) -> u8 {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .admit(now, src, ts, replay_bound, ident_key, sig_key)
    }

    pub fn dropped_counts(&self) -> (u64, u64, u64) {
        let g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        (g.dropped_replay, g.dropped_duplicate, g.dropped_other_path)
    }

    pub fn seen_len(&self) -> usize {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .seen_len()
    }

    pub fn recent_len(&self) -> usize {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .recent_len()
    }

    pub fn clear(&self) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).clear();
    }
}

#[pyfunction]
pub fn parse_miot_urn_py(
    raw: &str,
) -> Option<(String, String, String, String, String, Option<u32>)> {
    let u = parse_miot_urn(raw)?;
    Some((
        u.namespace.to_string(),
        u.kind.to_string(),
        u.name.to_string(),
        u.value.to_string(),
        u.vendor.to_string(),
        u.version,
    ))
}

#[pyfunction]
#[pyo3(signature = (local_ip="", internet_ip="", ssid="", bssid="", pid=""))]
pub fn has_cloud_wifi_evidence(
    local_ip: &str,
    internet_ip: &str,
    ssid: &str,
    bssid: &str,
    pid: &str,
) -> bool {
    rust_has_wifi_evidence(local_ip, internet_ip, ssid, bssid, pid)
}

#[pyfunction]
#[pyo3(signature = (local_ip="", internet_ip="", pid="", did=""))]
pub fn sanitize_cloud_local_ip(local_ip: &str, internet_ip: &str, pid: &str, did: &str) -> String {
    rust_sanitize_cloud_ip(local_ip, internet_ip, pid, did).to_string()
}

// ---------------------------------------------------------------------------
// 3. Midea 0xAA UART CRC8-854 & Framing
// ---------------------------------------------------------------------------

#[pyfunction]
pub fn midea_crc8(py: Python<'_>, data: BytesLike) -> u8 {
    maybe_allow_threads!(py, data.len(), crc8_854(&data))
}

#[pyfunction]
pub fn midea_uart_checksum(py: Python<'_>, data: BytesLike) -> u8 {
    maybe_allow_threads!(py, data.len(), uart_frame_checksum(&data))
}

#[pyfunction]
#[pyo3(signature = (device_type, frame_type, body, protocol_version=0, append_crc8=true))]
pub fn midea_build_uart_frame<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_u8_strict")] device_type: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_u8_strict")] frame_type: u8,
    body: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_u8_strict")] protocol_version: u8,
    append_crc8: bool,
) -> Bound<'py, PyBytes> {
    let raw = rust_midea_build_uart(device_type, frame_type, &body, protocol_version, append_crc8);
    PyBytes::new_bound(py, &raw)
}

#[pyfunction]
#[pyo3(signature = (frame, expected_device_type=None))]
pub fn midea_validate_uart_frame<'py>(
    py: Python<'py>,
    frame: BytesLike,
    expected_device_type: Option<&Bound<'py, PyAny>>,
) -> PyResult<(u8, u8, Bound<'py, PyBytes>)> {
    let exp = expected_device_type
        .map(crate::py_util::extract_u8_strict)
        .transpose()?;
    let (dt, ft, body) =
        rust_midea_validate_uart(&frame, exp).map_err(|e| PyValueError::new_err(e.to_string()))?;
    Ok((dt, ft, PyBytes::new_bound(py, &body)))
}

// ---------------------------------------------------------------------------
// 4. SGCC Tiered/TOU Tariff Slice & Least-Squares Calibration
// ---------------------------------------------------------------------------

#[pyfunction]
pub fn tariff_tier_slice_cost(
    #[pyo3(from_py_with = "crate::py_util::extract_f64_vec_no_bool")] tier_limits: Vec<f64>,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_vec")] tier_prices: Vec<f64>,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] start_kwh: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] end_kwh: f64,
) -> f64 {
    tier_slice_cost(&tier_limits, &tier_prices, start_kwh, end_kwh)
}

#[pyfunction]
pub fn tariff_day_cost_parts(
    #[pyo3(from_py_with = "crate::py_util::extract_f64_vec_no_bool")] tier_limits: Vec<f64>,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_vec")] tier_prices: Vec<f64>,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_tuple4")] adjs: (f64, f64, f64, f64),
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] total_kwh: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_tuple4")] period_kwh: (f64, f64, f64, f64),
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] month_kwh_before: f64,
) -> (f64, (f64, f64, f64, f64)) {
    let (dc, parts) = day_cost_parts(
        &tier_limits,
        &tier_prices,
        [adjs.0, adjs.1, adjs.2, adjs.3],
        total_kwh,
        [period_kwh.0, period_kwh.1, period_kwh.2, period_kwh.3],
        month_kwh_before,
    );
    (dc, (parts[0], parts[1], parts[2], parts[3]))
}

#[pyfunction]
pub fn tariff_solve_peak_valley_lsq(
    py: Python<'_>,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_tuple3_vec")] samples: Vec<(f64, f64, f64)>,
) -> Option<(f64, f64)> {
    if samples.len() >= 64 {
        py.allow_threads(|| solve_peak_valley_lsq(&samples))
    } else {
        solve_peak_valley_lsq(&samples)
    }
}

// ---------------------------------------------------------------------------
// 5. Local Automation Rule Eval & Zero-LLM Fast Command Parser
// ---------------------------------------------------------------------------

#[cfg(feature = "smartcore-gemini")]
#[pyfunction]
pub fn rule_eval_cmp_py(
    op: &str,
    cur: &Bound<'_, PyAny>,
    want: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    if cur.is_none() {
        return Ok(false);
    }
    let Ok(cv) = py_any_to_serde_val(cur, 0) else {
        return Ok(false);
    };
    let Ok(wv) = py_any_to_serde_val(want, 0) else {
        return Ok(false);
    };
    Ok(smartcore_gemini::rule_eval_cmp(op, &cv, &wv))
}

#[cfg(feature = "smartcore-gemini")]
#[pyfunction]
pub fn rule_in_window_py(
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] now_min: i32,
    after_hhmm: &str,
    before_hhmm: &str,
) -> Option<bool> {
    smartcore_gemini::rule_in_window(now_min, after_hhmm, before_hhmm)
}

#[cfg(feature = "smartcore-gemini")]
#[pyfunction]
pub fn rule_find_cycle_py(
    py: Python<'_>,
    rules: Vec<smartcore_gemini::RuleGraphNode>,
) -> Option<Vec<String>> {
    py.allow_threads(|| smartcore_gemini::rule_find_cycle(&rules))
}

#[cfg(feature = "smartcore-gemini")]
#[pyfunction]
pub fn fast_clean_fillers_py(text: &str) -> String {
    smartcore_gemini::clean_fast_command_fillers(text)
}

#[cfg(feature = "smartcore-gemini")]
#[pyfunction]
pub fn fast_parse_intent_py(rest: &str) -> Option<(String, Option<f64>, String, String)> {
    smartcore_gemini::parse_fast_command_intent(rest)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PyNativePathStats>()?;
    m.add_class::<PyNativeEventGate>()?;
    m.add_function(wrap_pyfunction!(parse_miot_urn_py, m)?)?;
    m.add_function(wrap_pyfunction!(has_cloud_wifi_evidence, m)?)?;
    m.add_function(wrap_pyfunction!(sanitize_cloud_local_ip, m)?)?;
    m.add_function(wrap_pyfunction!(midea_crc8, m)?)?;
    m.add_function(wrap_pyfunction!(midea_uart_checksum, m)?)?;
    m.add_function(wrap_pyfunction!(midea_build_uart_frame, m)?)?;
    m.add_function(wrap_pyfunction!(midea_validate_uart_frame, m)?)?;
    m.add_function(wrap_pyfunction!(tariff_tier_slice_cost, m)?)?;
    m.add_function(wrap_pyfunction!(tariff_day_cost_parts, m)?)?;
    m.add_function(wrap_pyfunction!(tariff_solve_peak_valley_lsq, m)?)?;
    #[cfg(feature = "smartcore-gemini")]
    {
        m.add_function(wrap_pyfunction!(rule_eval_cmp_py, m)?)?;
        m.add_function(wrap_pyfunction!(rule_in_window_py, m)?)?;
        m.add_function(wrap_pyfunction!(rule_find_cycle_py, m)?)?;
        m.add_function(wrap_pyfunction!(fast_clean_fillers_py, m)?)?;
        m.add_function(wrap_pyfunction!(fast_parse_intent_py, m)?)?;
    }
    Ok(())
}
