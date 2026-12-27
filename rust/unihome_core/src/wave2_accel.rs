//! Wave 2 PyO3 native accelerators for UniHome v1.0.0:
//! - Log scrubbing, IP/middle masking, firmware `version_key`, spoken Chinese numerals (`mesh_core::redact`)
//! - O(1) compiled device import filters & MIoT value coercion (`mesh_core::filter_engine`)
//! - Complete MiBeacon EID & smart lock decoder (`mesh_core::mibeacon_obj`)
//! - Circuit breaker state machine & reconnect backoff math (`protocols_core::breaker`)
//! - Panasonic ECHONET Lite, TaiSEIA 101 & Daikin LAN wire codecs (`protocols_core::lan_frames`)
//! - Single-buffer wire JSON encoder/decoder (`serde_json`)

use crate::py_util::{
    dict_set, extract_u8_strict, maybe_allow_threads, serde_map_to_py_dict, serde_val_to_py,
    BytesLike,
};
use mesh_core::filter_engine::{category_code, CompiledDeviceFilter};
use mesh_core::mibeacon_obj::{decode_mibeacon_object as rust_decode_mibeacon, DecodedReadingVal, EventArgVal};
use protocols_core::breaker::CircuitBreakerCore;
use protocols_core::lan_frames;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{
    PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple,
};
use serde_json::Value;
use std::borrow::Cow;
use std::io::Write;
use std::sync::Mutex;

// ---------------------------------------------------------------------------
// 1. Redact, Masking, Firmware Version Key & Spoken Chinese Numerals
// ---------------------------------------------------------------------------

#[pyfunction]
pub fn scrub_log_line(py: Python<'_>, text: &str) -> String {
    maybe_allow_threads!(py, text.len(), mesh_core::redact::scrub_log_line(text))
}

#[pyfunction]
pub fn mask_ip(v: &str) -> String {
    mesh_core::redact::mask_ip(v)
}

#[pyfunction]
pub fn mask_middle(
    value: &str,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<isize>")] keep: isize,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<usize>")] min_stars: usize,
) -> String {
    mesh_core::redact::mask_middle(value, keep, min_stars)
}

#[pyfunction]
pub fn parse_version_key<'py>(py: Python<'py>, v: &str) -> Bound<'py, PyTuple> {
    let nums = mesh_core::redact::parse_version_key(v);
    PyTuple::new_bound(py, nums)
}

#[pyfunction]
pub fn parse_zh_int(s: &str) -> Option<u64> {
    mesh_core::redact::parse_zh_int(s)
}

#[pyfunction]
pub fn replace_zh_numerals(py: Python<'_>, s: &str) -> String {
    maybe_allow_threads!(py, s.len(), mesh_core::redact::replace_zh_numerals(s))
}

// ---------------------------------------------------------------------------
// 2. Compiled Device Filter Engine & MIoT Value Coercion
// ---------------------------------------------------------------------------

#[pyclass(name = "NativeCompiledFilter")]
pub struct PyNativeCompiledFilter {
    inner: CompiledDeviceFilter,
}

#[pymethods]
impl PyNativeCompiledFilter {
    #[new]
    #[pyo3(signature = (homes = Vec::new(), is_and = false, rules = Vec::new()))]
    pub fn new(
        homes: Vec<String>,
        is_and: bool,
        rules: Vec<(String, bool, Vec<String>)>,
    ) -> PyResult<Self> {
        let mut raw_rules = Vec::with_capacity(rules.len());
        for (cat_name, is_inc, items) in rules {
            let code = category_code(&cat_name).ok_or_else(|| {
                PyValueError::new_err(format!("unknown filter category: {cat_name}"))
            })?;
            raw_rules.push((code, is_inc, items));
        }
        Ok(Self {
            inner: CompiledDeviceFilter::new(homes, is_and, raw_rules),
        })
    }

    #[getter]
    pub fn default(&self) -> bool {
        self.inner.is_default()
    }

    pub fn match_facts(&self, did: &str, home: &str, room: &str, conn: &str, model: &str) -> bool {
        self.inner.matches(did, home, room, conn, model)
    }
}

#[pyfunction]
#[pyo3(signature = (raw, lenient = false))]
pub fn parse_miot_bool_str(raw: &str, lenient: bool) -> Option<bool> {
    mesh_core::filter_engine::parse_miot_bool_str(raw, lenient)
}

#[pyfunction]
#[pyo3(signature = (f, range = None, is_float = false, clamp = false))]
pub fn coerce_miot_number(
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] f: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_opt_finite_f64_tuple3")] range: Option<(f64, f64, f64)>,
    is_float: bool,
    clamp: bool,
) -> PyResult<f64> {
    mesh_core::filter_engine::coerce_miot_number(f, range, is_float, clamp)
        .map_err(PyValueError::new_err)
}

// ---------------------------------------------------------------------------
// 3. Complete MiBeacon EID & Smart Lock Native Decoder
// ---------------------------------------------------------------------------

#[pyfunction]
#[pyo3(signature = (eid, data, model = ""))]
pub fn decode_mibeacon_eid<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i64>")] eid: i64,
    data: BytesLike,
    model: &str,
) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty_bound(py);
    if !(0..=0xFFFF).contains(&eid) {
        return Ok(out);
    }
    let readings = rust_decode_mibeacon(eid as u16, &data, model);
    if readings.is_empty() {
        return Ok(out);
    }
    let prop_s = pyo3::intern!(py, "prop");
    let event_s = pyo3::intern!(py, "event");
    for r in readings {
        let val_py: PyObject = match r.val {
            DecodedReadingVal::Bool(b) => b.into_py(py),
            DecodedReadingVal::Int(i) => i.into_py(py),
            DecodedReadingVal::Float(f) => f.into_py(py),
            DecodedReadingVal::Str(s) => s.into_py(py),
            DecodedReadingVal::EventArgs(pairs) => {
                let d = PyDict::new_bound(py);
                for (k, av) in pairs {
                    match av {
                        EventArgVal::Int(iv) => d.set_item(k, iv)?,
                        EventArgVal::Str(sv) => d.set_item(k, sv)?,
                    }
                }
                d.into_py(py)
            }
        };
        let kind_py = if r.is_event { event_s } else { prop_s };
        out.append((r.key, val_py, kind_py))?;
    }
    Ok(out)
}

// ---------------------------------------------------------------------------
// 4. Circuit Breaker State Machine & Reconnect Backoff Math
// ---------------------------------------------------------------------------

#[pyclass(name = "NativeCircuitBreaker")]
pub struct PyNativeCircuitBreaker {
    inner: Mutex<CircuitBreakerCore>,
}

#[pymethods]
impl PyNativeCircuitBreaker {
    #[new]
    pub fn new(
        #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i64>")] failures: i64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] cooldown: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] max_cooldown: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] jitter: f64,
    ) -> Self {
        Self {
            inner: Mutex::new(CircuitBreakerCore::new(
                failures,
                cooldown,
                max_cooldown,
                jitter,
            )),
        }
    }

    pub fn state_at(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
    ) -> &'static str {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .state_at(now)
            .as_str()
    }

    pub fn peek_raw_state(&self) -> &'static str {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .peek_raw_state()
            .as_str()
    }

    pub fn consecutive_failures(&self) -> u32 {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .consecutive_failures()
    }

    #[getter]
    pub fn failures(&self) -> u32 {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).failures
    }

    #[setter]
    pub fn set_failures(&self, #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i64>")] v: i64) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).failures =
            v.clamp(1, i64::from(u32::MAX)) as u32;
    }

    #[getter]
    pub fn cooldown(&self) -> f64 {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).cooldown
    }

    #[setter]
    pub fn set_cooldown(&self, #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] v: f64) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).cooldown = v;
    }

    #[getter]
    pub fn max_cooldown(&self) -> f64 {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .max_cooldown
    }

    #[setter]
    pub fn set_max_cooldown(&self, #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] v: f64) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .max_cooldown = v;
    }

    #[getter]
    pub fn jitter(&self) -> f64 {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).jitter
    }

    #[setter]
    pub fn set_jitter(&self, #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] v: f64) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).jitter = v.clamp(0.0, 0.95);
    }

    #[getter]
    pub fn trips(&self) -> u64 {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).trips
    }

    #[setter]
    pub fn set_trips(&self, #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u64>")] v: u64) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).trips = v;
    }

    #[getter]
    pub fn cur_cooldown(&self) -> f64 {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).cur_cooldown
    }

    #[setter]
    pub fn set_cur_cooldown(&self, #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] v: f64) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).cur_cooldown = v;
    }

    #[getter]
    pub fn open_wait(&self) -> f64 {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).open_wait
    }

    #[setter]
    pub fn set_open_wait(&self, #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] v: f64) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).open_wait = v;
    }

    #[getter]
    pub fn opened_at(&self) -> f64 {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).opened_at
    }

    #[setter]
    pub fn set_opened_at(&self, #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] v: f64) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).opened_at = v;
    }

    #[getter]
    pub fn probe_in_flight(&self) -> bool {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).probe_in_flight
    }

    #[setter]
    pub fn set_probe_in_flight(&self, v: bool) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).probe_in_flight = v;
    }

    pub fn set_consecutive(&self, #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u32>")] v: u32) {
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).consecutive = v;
    }

    pub fn set_raw_state(&self, name: &str) -> PyResult<()> {
        let st = match name {
            "closed" => protocols_core::breaker::BreakerState::Closed,
            "open" => protocols_core::breaker::BreakerState::Open,
            "half_open" => protocols_core::breaker::BreakerState::HalfOpen,
            _ => return Err(PyValueError::new_err(format!("invalid breaker state: {name}"))),
        };
        self.inner.lock().unwrap_or_else(|e| e.into_inner()).state = st;
        Ok(())
    }

    pub fn healthy(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
    ) -> bool {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .healthy(now)
    }

    pub fn acquire_slot(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
    ) -> (bool, bool) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .acquire_slot(now)
    }

    #[pyo3(signature = (is_probe = true))]
    pub fn release(&self, is_probe: bool) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .release(is_probe);
    }

    pub fn record_success(&self) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record_success();
    }

    pub fn needs_rng_on_failure(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
    ) -> bool {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .needs_rng_on_failure(now)
    }

    #[pyo3(signature = (now, rand01 = 0.5))]
    pub fn record_failure(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] rand01: f64,
    ) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .record_failure(now, rand01);
    }

    #[pyo3(signature = (now, rand01 = 0.5))]
    pub fn force_open(
        &self,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] now: f64,
        #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] rand01: f64,
    ) {
        self.inner
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .force_open(now, rand01);
    }
}

#[pyfunction]
#[pyo3(signature = (min_s, max_s, attempt, factor = 2.0))]
pub fn backoff_capped_doubling(
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] min_s: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] max_s: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] attempt: i32,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] factor: f64,
) -> f64 {
    protocols_core::breaker::capped_doubling(min_s, max_s, attempt, factor)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(signature = (current_wait, max_s, fails, escalate_min_max = 10.0, threshold = 5, max_scale = 5.0, abs_cap = 300.0, max_exp = 3))]
pub fn backoff_extended_delay(
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] current_wait: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] max_s: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] fails: i32,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] escalate_min_max: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] threshold: i32,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] max_scale: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] abs_cap: f64,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<i32>")] max_exp: i32,
) -> f64 {
    protocols_core::breaker::extended_delay(
        current_wait,
        max_s,
        fails,
        escalate_min_max,
        threshold,
        max_scale,
        abs_cap,
        max_exp,
    )
}

#[pyfunction]
pub fn backoff_stable_after(
    #[pyo3(from_py_with = "crate::py_util::extract_finite_f64_strict")] max_s: f64,
) -> f64 {
    protocols_core::breaker::stable_after(max_s)
}

// ---------------------------------------------------------------------------
// 5. Panasonic ECHONET Lite, TaiSEIA 101 & Daikin LAN Wire Codecs
// ---------------------------------------------------------------------------

#[pyfunction]
pub fn echonet_encode_frame<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_u16_strict")] tid: u16,
    #[pyo3(from_py_with = "crate::py_util::extract_u8_tuple3_strict")] seoj: (u8, u8, u8),
    #[pyo3(from_py_with = "crate::py_util::extract_u8_tuple3_strict")] deoj: (u8, u8, u8),
    #[pyo3(from_py_with = "crate::py_util::extract_u8_strict")] esv: u8,
    props: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyBytes>> {
    let mut owned_props: Vec<(u8, BytesLike)> = Vec::with_capacity(props.len().unwrap_or(0).min(65_536));
    for item in props.iter()? {
        let (epc, edt): (Bound<'py, PyAny>, BytesLike) = item?.extract()?;
        owned_props.push((extract_u8_strict(&epc)?, edt));
    }
    let borrowed: Vec<(u8, &[u8])> = owned_props.iter().map(|(epc, b)| (*epc, b.as_slice())).collect();
    let raw = lan_frames::echonet_encode_frame(tid, [seoj.0, seoj.1, seoj.2], [deoj.0, deoj.1, deoj.2], esv, &borrowed);
    Ok(PyBytes::new_bound(py, &raw))
}

#[allow(clippy::type_complexity)]
#[pyfunction]
pub fn echonet_decode_frame<'py>(
    py: Python<'py>,
    data: BytesLike,
) -> Option<(
    u16,
    (u8, u8, u8),
    (u8, u8, u8),
    u8,
    Bound<'py, PyTuple>,
)> {
    let frame = lan_frames::echonet_decode_frame(&data)?;
    let mut items = Vec::with_capacity(frame.props.len());
    for (epc, edt) in &frame.props {
        items.push((*epc, PyBytes::new_bound(py, edt)));
    }
    let props_tup = PyTuple::new_bound(py, items);
    Some((
        frame.tid,
        (frame.seoj[0], frame.seoj[1], frame.seoj[2]),
        (frame.deoj[0], frame.deoj[1], frame.deoj[2]),
        frame.esv,
        props_tup,
    ))
}

#[pyfunction]
pub fn echonet_parse_instance_list(edt: BytesLike) -> Vec<(u8, u8, u8)> {
    lan_frames::echonet_parse_instance_list(&edt)
        .into_iter()
        .map(|e| (e[0], e[1], e[2]))
        .collect()
}

#[pyfunction]
#[pyo3(signature = (type_id, service_id, value, write = false))]
pub fn taiseia_make_pdu<'py>(
    py: Python<'py>,
    #[pyo3(from_py_with = "crate::py_util::extract_u8_strict")] type_id: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_u8_strict")] service_id: u8,
    #[pyo3(from_py_with = "crate::py_util::extract_u16_strict")] value: u16,
    write: bool,
) -> Bound<'py, PyBytes> {
    let raw = lan_frames::taiseia_make_pdu(type_id, service_id, value, write);
    PyBytes::new_bound(py, &raw)
}

#[pyfunction]
pub fn taiseia_parse_pdu_hex<'py>(py: Python<'py>, hex_str: &str) -> Option<Bound<'py, PyBytes>> {
    let raw = lan_frames::taiseia_parse_pdu_hex(hex_str)?;
    Some(PyBytes::new_bound(py, &raw))
}

#[pyfunction]
pub fn taiseia_parse_all_states<'py>(
    py: Python<'py>,
    resp: BytesLike,
) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new_bound(py);
    for (sid, val) in lan_frames::taiseia_parse_all_states(&resp) {
        d.set_item(sid, val)?;
    }
    Ok(d)
}

#[pyfunction]
#[pyo3(signature = (body, strict = true))]
pub fn daikin_parse_response<'py>(
    py: Python<'py>,
    body: BytesLike,
    strict: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let pairs = lan_frames::daikin_parse_response(&body, strict).map_err(PyValueError::new_err)?;
    let d = PyDict::new_bound(py);
    for (k, v) in pairs {
        d.set_item(k, v)?;
    }
    Ok(d)
}

// ---------------------------------------------------------------------------
// 6. Native Wire JSON (`serde_json` fallback accelerator when `orjson` is absent)
// ---------------------------------------------------------------------------

#[inline]
fn write_u16_hex_escape(buf: &mut Vec<u8>, unit: u16) {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    buf.extend_from_slice(&[
        b'\\',
        b'u',
        HEX[((unit >> 12) & 0x0F) as usize],
        HEX[((unit >> 8) & 0x0F) as usize],
        HEX[((unit >> 4) & 0x0F) as usize],
        HEX[(unit & 0x0F) as usize],
    ]);
}

fn write_json_escaped_str(buf: &mut Vec<u8>, s: &str, ensure_ascii: bool) {
    buf.push(b'"');
    for ch in s.chars() {
        match ch {
            '"' => buf.extend_from_slice(b"\\\""),
            '\\' => buf.extend_from_slice(b"\\\\"),
            '\x08' => buf.extend_from_slice(b"\\b"),
            '\x0C' => buf.extend_from_slice(b"\\f"),
            '\n' => buf.extend_from_slice(b"\\n"),
            '\r' => buf.extend_from_slice(b"\\r"),
            '\t' => buf.extend_from_slice(b"\\t"),
            c if (c as u32) < 0x20 => {
                write_u16_hex_escape(buf, c as u16);
            }
            c if ensure_ascii && !c.is_ascii() => {
                let mut u16_buf = [0u16; 2];
                for &unit in c.encode_utf16(&mut u16_buf).iter() {
                    write_u16_hex_escape(buf, unit);
                }
            }
            c => {
                let mut u8_buf = [0u8; 4];
                buf.extend_from_slice(c.encode_utf8(&mut u8_buf).as_bytes());
            }
        }
    }
    buf.push(b'"');
}

fn encode_py_seq_json_into<'py, I>(
    iter: I,
    buf: &mut Vec<u8>,
    allow_nan: bool,
    ensure_ascii: bool,
    depth: usize,
) -> PyResult<bool>
where
    I: IntoIterator<Item = Bound<'py, PyAny>>,
{
    buf.push(b'[');
    for (idx, item) in iter.into_iter().enumerate() {
        if idx > 0 {
            buf.push(b',');
        }
        if !encode_py_json_into(&item, buf, allow_nan, ensure_ascii, depth + 1)? {
            return Ok(false);
        }
    }
    buf.push(b']');
    Ok(true)
}

fn encode_py_json_into(
    obj: &Bound<'_, PyAny>,
    buf: &mut Vec<u8>,
    allow_nan: bool,
    ensure_ascii: bool,
    depth: usize,
) -> PyResult<bool> {
    if depth > 64 {
        return Ok(false);
    }
    if obj.is_none() {
        buf.extend_from_slice(b"null");
        return Ok(true);
    }
    if obj.is_exact_instance_of::<PyBool>() {
        if obj.extract::<bool>()? {
            buf.extend_from_slice(b"true");
        } else {
            buf.extend_from_slice(b"false");
        }
        return Ok(true);
    }
    if obj.is_exact_instance_of::<PyInt>() {
        if let Ok(iv) = obj.extract::<i64>() {
            let _ = write!(buf, "{iv}");
            return Ok(true);
        }
        if let Ok(uv) = obj.extract::<u64>() {
            let _ = write!(buf, "{uv}");
            return Ok(true);
        }
        return Ok(false);
    }
    if obj.is_exact_instance_of::<PyFloat>() {
        let fv = obj.extract::<f64>()?;
        if !fv.is_finite() {
            if !allow_nan {
                return Err(PyValueError::new_err(
                    "Out of range float values are not JSON compliant",
                ));
            }
            if fv.is_nan() {
                buf.extend_from_slice(b"NaN");
            } else if fv.is_sign_positive() {
                buf.extend_from_slice(b"Infinity");
            } else {
                buf.extend_from_slice(b"-Infinity");
            }
            return Ok(true);
        }
        return Ok(serde_json::Number::from_f64(fv)
            .is_some_and(|num| serde_json::to_writer(&mut *buf, &num).is_ok()));
    }
    if obj.is_exact_instance_of::<PyString>() {
        let pystr = obj.downcast::<PyString>()?;
        let Ok(s) = pystr.to_str() else {
            return Ok(false);
        };
        write_json_escaped_str(buf, s, ensure_ascii);
        return Ok(true);
    }
    if obj.is_exact_instance_of::<PyList>() {
        let lst = obj.downcast::<PyList>()?;
        return encode_py_seq_json_into(lst.iter(), buf, allow_nan, ensure_ascii, depth);
    }
    if obj.is_exact_instance_of::<PyTuple>() {
        let tup = obj.downcast::<PyTuple>()?;
        return encode_py_seq_json_into(tup.iter(), buf, allow_nan, ensure_ascii, depth);
    }
    if obj.is_exact_instance_of::<PyDict>() {
        let dct = obj.downcast::<PyDict>()?;
        buf.push(b'{');
        let mut first = true;
        for (k, v) in dct.iter() {
            if !k.is_exact_instance_of::<PyString>() {
                return Ok(false);
            }
            let pystr = k.downcast::<PyString>()?;
            let Ok(ks) = pystr.to_str() else {
                return Ok(false);
            };
            if !first {
                buf.push(b',');
            }
            first = false;
            write_json_escaped_str(buf, ks, ensure_ascii);
            buf.push(b':');
            if !encode_py_json_into(&v, buf, allow_nan, ensure_ascii, depth + 1)? {
                return Ok(false);
            }
        }
        buf.push(b'}');
        return Ok(true);
    }
    Ok(false)
}

#[pyfunction]
#[pyo3(signature = (obj, allow_nan = true, ensure_ascii = true))]
pub fn json_dumps_compact_opt(
    obj: &Bound<'_, PyAny>,
    allow_nan: bool,
    ensure_ascii: bool,
) -> PyResult<Option<String>> {
    let mut buf = Vec::with_capacity(128);
    if !encode_py_json_into(obj, &mut buf, allow_nan, ensure_ascii, 0)? {
        return Ok(None);
    }
    // SAFETY: `encode_py_json_into` only appends valid UTF-8 / ASCII JSON tokens.
    Ok(Some(
        String::from_utf8(buf).unwrap_or_default(),
    ))
}

#[pyfunction]
#[pyo3(signature = (obj, allow_nan = true, ensure_ascii = true))]
pub fn json_dumps_bytes_opt<'py>(
    py: Python<'py>,
    obj: &Bound<'py, PyAny>,
    allow_nan: bool,
    ensure_ascii: bool,
) -> PyResult<Option<Bound<'py, PyBytes>>> {
    let mut buf = Vec::with_capacity(128);
    if !encode_py_json_into(obj, &mut buf, allow_nan, ensure_ascii, 0)? {
        return Ok(None);
    }
    Ok(Some(PyBytes::new_bound(py, &buf)))
}

#[pyfunction]
pub fn json_loads_any(py: Python<'_>, raw: &Bound<'_, PyAny>) -> PyResult<PyObject> {
    let val: Value = if let Ok(pystr) = raw.downcast::<PyString>() {
        let s = pystr
            .to_str()
            .map_err(|e| PyValueError::new_err(e.to_string()))?;
        maybe_allow_threads!(py, s.len(), serde_json::from_str(s))
            .map_err(|e| PyValueError::new_err(e.to_string()))?
    } else {
        let bytes = raw.extract::<BytesLike>()?;
        maybe_allow_threads!(py, bytes.len(), {
            std::str::from_utf8(&bytes).map_err(|e| e.to_string()).and_then(|t| serde_json::from_str(t).map_err(|e| e.to_string()))
        })
        .map_err(PyValueError::new_err)?
    };
    serde_val_to_py(py, &val)
}

#[pyfunction]
#[pyo3(signature = (raw, lossy = true))]
pub fn json_loads_object_opt<'py>(
    py: Python<'py>,
    raw: &Bound<'py, PyAny>,
    lossy: bool,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let val: Value = if let Ok(pystr) = raw.downcast::<PyString>() {
        let Ok(s) = pystr.to_str() else {
            return Ok(None);
        };
        maybe_allow_threads!(py, s.len(), serde_json::from_str(s))
            .map_err(|e| PyValueError::new_err(e.to_string()))?
    } else if let Ok(bytes) = raw.extract::<BytesLike>() {
        maybe_allow_threads!(py, bytes.len(), {
            let text_res: Result<Cow<'_, str>, String> = if lossy { Ok(String::from_utf8_lossy(&bytes)) } else { std::str::from_utf8(&bytes).map(Cow::Borrowed).map_err(|e| e.to_string()) };
            text_res.and_then(|t| serde_json::from_str(&t).map_err(|e| e.to_string()))
        })
        .map_err(PyValueError::new_err)?
    } else {
        return Ok(None);
    };
    match val {
        Value::Object(map) => Ok(Some(serde_map_to_py_dict(py, &map)?)),
        _ => Ok(None),
    }
}

#[pyfunction]
#[pyo3(signature = (data, polynomial = 0xA001, init_val = 0xFFFF))]
pub fn crc16_ansi_py(
    data: BytesLike,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] polynomial: u16,
    #[pyo3(from_py_with = "crate::py_util::extract_int_strict::<u16>")] init_val: u16,
) -> u16 {
    protocols_core::lan_frames::crc16_ansi(&data, polynomial, init_val)
}

fn parsed_devices_to_py_list<'py>(
    py: Python<'py>,
    parsed: Vec<protocols_core::cloud_inventory::ParsedCloudDevice>,
) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty_bound(py);
    for d in parsed {
        let row = PyDict::new_bound(py);
        dict_set!(py, row, "did", d.did);
        dict_set!(py, row, "model", d.model);
        dict_set!(py, row, "name", d.name);
        dict_set!(py, row, "urn", d.urn);
        dict_set!(py, row, "protocol", d.protocol);
        dict_set!(py, row, "mac", d.mac);
        dict_set!(py, row, "ip", d.ip);
        dict_set!(py, row, "token", d.token);
        dict_set!(py, row, "online", d.raw_online);
        dict_set!(py, row, "parent_did", d.parent_did);
        dict_set!(py, row, "fw_version", d.fw_version);
        dict_set!(py, row, "bssid", d.bssid);
        dict_set!(py, row, "ssid", d.ssid);
        dict_set!(py, row, "pid", d.pid);
        dict_set!(py, row, "rssi", d.rssi);
        dict_set!(py, row, "pdid", d.pdid);
        dict_set!(py, row, "beaconkey", d.beaconkey);
        dict_set!(py, row, "voice_ctrl", d.voice_ctrl);
        dict_set!(py, row, "uid", d.uid);
        dict_set!(py, row, "subclass_id", d.subclass_id);
        if let Some(pt) = d.extra_passthrough {
            dict_set!(py, row, "extra_passthrough", serde_map_to_py_dict(py, &pt)?);
        }
        out.append(row)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn parse_cloud_device_list_json_py<'py>(
    py: Python<'py>,
    raw_json: BytesLike,
) -> PyResult<Bound<'py, PyList>> {
    let bytes = raw_json.as_slice();
    let parsed = py
        .allow_threads(|| protocols_core::cloud_inventory::parse_cloud_device_list_json(bytes))
        .map_err(PyValueError::new_err)?;
    parsed_devices_to_py_list(py, parsed)
}

#[pyfunction]
pub fn parse_cloud_device_list_page_json_py<'py>(
    py: Python<'py>,
    raw_json: BytesLike,
) -> PyResult<(Bound<'py, PyList>, bool, Option<String>)> {
    let bytes = raw_json.as_slice();
    let page = py
        .allow_threads(|| protocols_core::cloud_inventory::parse_cloud_device_list_page_json(bytes))
        .map_err(PyValueError::new_err)?;
    let list_py = parsed_devices_to_py_list(py, page.devices)?;
    Ok((list_py, page.has_more, page.next_start_did))
}

#[pyfunction]
pub fn parse_cloud_prop_rows_json_py<'py>(
    py: Python<'py>,
    raw_json: BytesLike,
) -> PyResult<Bound<'py, PyDict>> {
    let bytes = raw_json.as_slice();
    let parsed = py
        .allow_threads(|| protocols_core::cloud_inventory::parse_cloud_prop_rows_json(bytes))
        .map_err(PyValueError::new_err)?;
    let by_key = PyDict::new_bound(py);
    for r in parsed {
        let py_val = serde_val_to_py(py, &r.value)?;
        by_key.set_item((r.did, r.siid, r.piid), (py_val, r.code, r.update_time))?;
    }
    Ok(by_key)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PyNativeCompiledFilter>()?;
    m.add_class::<PyNativeCircuitBreaker>()?;
    m.add_function(wrap_pyfunction!(scrub_log_line, m)?)?;
    m.add_function(wrap_pyfunction!(mask_ip, m)?)?;
    m.add_function(wrap_pyfunction!(mask_middle, m)?)?;
    m.add_function(wrap_pyfunction!(parse_version_key, m)?)?;
    m.add_function(wrap_pyfunction!(parse_zh_int, m)?)?;
    m.add_function(wrap_pyfunction!(replace_zh_numerals, m)?)?;
    m.add_function(wrap_pyfunction!(parse_miot_bool_str, m)?)?;
    m.add_function(wrap_pyfunction!(coerce_miot_number, m)?)?;
    m.add_function(wrap_pyfunction!(decode_mibeacon_eid, m)?)?;
    m.add_function(wrap_pyfunction!(backoff_capped_doubling, m)?)?;
    m.add_function(wrap_pyfunction!(backoff_extended_delay, m)?)?;
    m.add_function(wrap_pyfunction!(backoff_stable_after, m)?)?;
    m.add_function(wrap_pyfunction!(echonet_encode_frame, m)?)?;
    m.add_function(wrap_pyfunction!(echonet_decode_frame, m)?)?;
    m.add_function(wrap_pyfunction!(echonet_parse_instance_list, m)?)?;
    m.add_function(wrap_pyfunction!(taiseia_make_pdu, m)?)?;
    m.add_function(wrap_pyfunction!(taiseia_parse_pdu_hex, m)?)?;
    m.add_function(wrap_pyfunction!(taiseia_parse_all_states, m)?)?;
    m.add_function(wrap_pyfunction!(daikin_parse_response, m)?)?;
    m.add_function(wrap_pyfunction!(json_dumps_compact_opt, m)?)?;
    m.add_function(wrap_pyfunction!(json_dumps_bytes_opt, m)?)?;
    m.add_function(wrap_pyfunction!(json_loads_any, m)?)?;
    m.add_function(wrap_pyfunction!(json_loads_object_opt, m)?)?;
    m.add_function(wrap_pyfunction!(crc16_ansi_py, m)?)?;
    m.add_function(wrap_pyfunction!(parse_cloud_device_list_json_py, m)?)?;
    m.add_function(wrap_pyfunction!(parse_cloud_device_list_page_json_py, m)?)?;
    m.add_function(wrap_pyfunction!(parse_cloud_prop_rows_json_py, m)?)?;
    Ok(())
}
